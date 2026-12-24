"""启动期 Embedding 维度探针与运行态快照。

设计边界：
- 桌面壳（Tauri sidecar）在 60s 内未收到 `KA_READY` 会直接强杀后端，因此启动期维度探针
  绝不能按本地权重下载的 180s 上限阻塞主启动链路。
- 外部 API（`external`）探针使用独立的短超时（默认 10s），超时后立即取消挂起的 HTTP 请求，
  不让 `aiohttp` 继续在后台拖 60s×2 次重试，并把结构化失败原因交给能力快照展示。
- 本地模型（`local`）首次使用可能需要下载权重：启动阻塞窗口收紧在 30s 以内（若用户配置更小
  则尊重更小值），超时后不取消底层下载任务，让后台继续写满缓存，并在完成后把状态切到
  `background_ready`，供界面提示用户重启服务启用向量检索。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from engine.search.embedding.base import EmbeddingProvider

logger = logging.getLogger("AppInitializer")

# 维度探针文本：内容无所谓，只为拿到一条真实向量的长度。
EMBEDDING_PROBE_TEXT = "knowledge-repository-dimension-probe"

# 必须远小于 Tauri 桌面壳的 READY_TIMEOUT（60s）与前端软重启轮询上限（60s）。
EXTERNAL_STARTUP_PROBE_TIMEOUT_SECONDS = 10.0
LOCAL_STARTUP_PROBE_BUDGET_SECONDS = 30.0

PROBE_STATUS_READY = "ready"
PROBE_STATUS_UNCONFIGURED = "unconfigured"
PROBE_STATUS_TIMEOUT = "timeout"
PROBE_STATUS_FAILED = "failed"
PROBE_STATUS_BACKGROUND_READY = "background_ready"


class EmbeddingProbeTimeoutError(RuntimeError):
    """启动期维度探针超时；消息面向用户，必要时附带继续在后台执行的本地下载任务。"""

    def __init__(
        self,
        message: str,
        *,
        pending_task: asyncio.Task[Any] | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        super().__init__(message)
        self.pending_task = pending_task
        self.timeout_seconds = timeout_seconds


@dataclass
class EmbeddingProbeState:
    """运行期 Embedding 探针状态（供 `/api/capabilities` 叠加到 `embedding` 节点）。"""

    status: str = PROBE_STATUS_UNCONFIGURED
    reason: str = ""
    background_active: bool = False
    timeout_seconds: float | None = None

    def mark_ready(self) -> None:
        self.status = PROBE_STATUS_READY
        self.reason = ""
        self.background_active = False
        self.timeout_seconds = None

    def mark_unconfigured(self, reason: str = "") -> None:
        self.status = PROBE_STATUS_UNCONFIGURED
        self.reason = reason
        self.background_active = False
        self.timeout_seconds = None

    def mark_timeout(
        self,
        reason: str,
        *,
        background_active: bool,
        timeout_seconds: float | None,
    ) -> None:
        self.status = PROBE_STATUS_TIMEOUT
        self.reason = reason
        self.background_active = background_active
        self.timeout_seconds = timeout_seconds

    def mark_failed(self, reason: str) -> None:
        self.status = PROBE_STATUS_FAILED
        self.reason = reason
        self.background_active = False
        self.timeout_seconds = None

    def mark_background_ready(self, reason: str) -> None:
        self.status = PROBE_STATUS_BACKGROUND_READY
        self.reason = reason
        self.background_active = False
        self.timeout_seconds = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "probe_status": self.status,
            "reason": self.reason,
            "background_active": self.background_active,
            "timeout_seconds": self.timeout_seconds,
        }


def startup_probe_timeout(provider_kind: str, configured_load_timeout: float) -> float:
    """计算本次启动期维度探针允许阻塞的最大秒数。"""
    kind = str(provider_kind or "").lower()
    if kind == "local":
        configured = float(configured_load_timeout or 0)
        if configured > 0:
            return min(configured, LOCAL_STARTUP_PROBE_BUDGET_SECONDS)
        return LOCAL_STARTUP_PROBE_BUDGET_SECONDS
    return EXTERNAL_STARTUP_PROBE_TIMEOUT_SECONDS


async def probe_embedding_dimension(
    provider: EmbeddingProvider,
    *,
    provider_kind: str,
    model_name: str,
    configured_load_timeout: float,
    on_late_done: Callable[[asyncio.Task[Any]], None] | None = None,
) -> list[float]:
    """在启动预算内探测一次真实向量维度；超时按 provider 类型取消或转后台。"""
    kind = str(provider_kind or "").lower()
    timeout_seconds = startup_probe_timeout(kind, configured_load_timeout)
    task = asyncio.create_task(provider.embed_query(EMBEDDING_PROBE_TEXT))
    done, _pending = await asyncio.wait({task}, timeout=timeout_seconds)
    if task in done:
        return list(task.result())

    if kind == "local":
        if on_late_done is not None:
            task.add_done_callback(on_late_done)
        raise EmbeddingProbeTimeoutError(
            f"Loading the local embedding model {model_name} timed out "
            f"({timeout_seconds:g}s): the first use downloads the weights from HuggingFace, "
            "and the download continues in the background. This start skipped vector search "
            "and the knowledge graph (keyword search still works); click “Restart service” "
            "again once it finishes.",
            pending_task=task,
            timeout_seconds=timeout_seconds,
        )

    # 外部 API：取消挂起的 HTTP 请求，避免 aiohttp 在后台继续重试 120s 占用连接。
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task
    raise EmbeddingProbeTimeoutError(
        f"Embedding API probe timed out ({timeout_seconds:g}s, model={model_name}): "
        "check the address, network and API key, then retry or restart the service. "
        "This start skipped vector search and the knowledge graph (keyword search still works).",
        pending_task=None,
        timeout_seconds=timeout_seconds,
    )


__all__ = [
    "EMBEDDING_PROBE_TEXT",
    "EXTERNAL_STARTUP_PROBE_TIMEOUT_SECONDS",
    "LOCAL_STARTUP_PROBE_BUDGET_SECONDS",
    "PROBE_STATUS_BACKGROUND_READY",
    "PROBE_STATUS_FAILED",
    "PROBE_STATUS_READY",
    "PROBE_STATUS_TIMEOUT",
    "PROBE_STATUS_UNCONFIGURED",
    "EmbeddingProbeState",
    "EmbeddingProbeTimeoutError",
    "probe_embedding_dimension",
    "startup_probe_timeout",
]
