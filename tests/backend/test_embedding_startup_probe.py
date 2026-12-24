"""回归测试：启动期 Embedding 探针在外部端点挂死或本地下载过慢时不得拖死应用启动。

覆盖真实场景：
1. 外部 openai_compatible 端点（如本地转发器）接受 TCP 连接但迟迟不返回响应：
   - 不受 180s 本地加载超时与 aiohttp 60s×2 重试拖累，在短启动超时内取消请求并降级；
   - `/api/capabilities` 在 embedding / vector_store 节点透出结构化 probe_status 与 reason。
2. 本地模型 load_timeout=180 或 0 时，启动阻塞窗口仍受 30s 预算约束（远低于桌面壳 60s 强杀线），
   同时保留后台下载任务，完成后状态自动切到 background_ready。
3. 探针异常失败时同样降级启动并在 `/api/capabilities` 透出 failed 与原因。
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from engine.app_initializer import AppInitializer
from engine.llm.base import ProviderProfile
from engine.search.embedding.probe import (
    EXTERNAL_STARTUP_PROBE_TIMEOUT_SECONDS,
    LOCAL_STARTUP_PROBE_BUDGET_SECONDS,
    PROBE_STATUS_BACKGROUND_READY,
    PROBE_STATUS_FAILED,
    PROBE_STATUS_TIMEOUT,
    startup_probe_timeout,
)
from engine.settings.store import SettingsStore


def _external_settings(base_url: str, *, model: str = "arc:embedvl") -> SettingsStore:
    store = SettingsStore.in_memory(
        {
            "flow.vector_store.backend": "milvus",
            "flow.graph.enabled": False,
            "prefs.local_models.load_timeout_sec": 180,
        }
    )
    store.set_providers(
        [
            ProviderProfile(
                "local-fwd",
                "openai_compatible",
                "Local Forwarder",
                base_url,
            ).to_dict()
        ]
    )
    store.set("flow.embedding.source", {"provider_id": "local-fwd", "model": model})
    return store


def test_startup_probe_timeout_bounds_external_and_local_below_sidecar_limit() -> None:
    assert startup_probe_timeout("external", 180) == EXTERNAL_STARTUP_PROBE_TIMEOUT_SECONDS
    assert startup_probe_timeout("external", 0) == EXTERNAL_STARTUP_PROBE_TIMEOUT_SECONDS
    assert EXTERNAL_STARTUP_PROBE_TIMEOUT_SECONDS < 30.0

    assert startup_probe_timeout("local", 180) == LOCAL_STARTUP_PROBE_BUDGET_SECONDS
    assert startup_probe_timeout("local", 0) == LOCAL_STARTUP_PROBE_BUDGET_SECONDS
    assert startup_probe_timeout("local", 12) == 12.0
    assert LOCAL_STARTUP_PROBE_BUDGET_SECONDS < 60.0


@pytest.mark.asyncio
async def test_hanging_external_tcp_endpoint_degrades_quickly_and_surfaces_reason(
    tmp_path: Path,
) -> None:
    """复现 127.0.0.1:8899 接受连接但不返回：启动在短超时内结束、取消挂起请求并透出原因。"""
    connected = asyncio.Event()
    release = asyncio.Event()

    async def _accept_and_hang(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        connected.set()
        try:
            await release.wait()
        finally:
            writer.close()

    server = await asyncio.start_server(_accept_and_hang, "127.0.0.1", 0)
    port = int(server.sockets[0].getsockname()[1])
    settings = _external_settings(f"http://127.0.0.1:{port}/v1")

    initializer = AppInitializer(settings, tmp_path)
    started = time.monotonic()
    try:
        with patch(
            "engine.search.embedding.probe.EXTERNAL_STARTUP_PROBE_TIMEOUT_SECONDS", 0.35
        ):
            await initializer.initialize()
        elapsed = time.monotonic() - started

        assert connected.is_set(), "测试应真实建连到挂起端点"
        assert elapsed < 3.0, f"外部端点挂起不应拖慢启动，实际耗时 {elapsed:.2f}s"
        assert initializer.api is not None
        assert initializer.embedding_provider is None
        assert initializer.vector_store is None
        assert initializer._pending_probe_task is None

        caps = await initializer.api.get_capabilities()
        stages = {stage["id"]: stage for stage in caps["pipeline"]}
        emb = stages["embedding"]
        vdb = stages["vector_store"]

        assert emb["status"] == "degraded"
        assert emb["configured"] is True
        assert emb["detail"]["probe_status"] == PROBE_STATUS_TIMEOUT
        assert "arc:embedvl" in emb["detail"]["reason"]
        assert "timed out" in emb["detail"]["reason"]
        assert emb["detail"]["background_active"] is False
        assert vdb["detail"]["embedding_probe_status"] == PROBE_STATUS_TIMEOUT
    finally:
        release.set()
        server.close()
        await server.wait_closed()
        await initializer.teardown()


@pytest.mark.asyncio
async def test_external_probe_error_surfaces_failed_status_and_reason(tmp_path: Path) -> None:
    class FailingProvider:
        async def embed_query(self, text: str) -> list[float]:
            raise RuntimeError("HTTP 502 Bad Gateway")

    settings = _external_settings("http://127.0.0.1:8899/v1")
    initializer = AppInitializer(settings, tmp_path)
    with patch(
        "engine.search.embedding.factory.EmbeddingProviderFactory.create_provider",
        return_value=FailingProvider(),
    ):
        await initializer.initialize()
        assert initializer.api is not None
        caps = await initializer.api.get_capabilities()
        stages = {stage["id"]: stage for stage in caps["pipeline"]}
        emb = stages["embedding"]
        assert emb["status"] == "degraded"
        assert emb["detail"]["probe_status"] == PROBE_STATUS_FAILED
        assert "HTTP 502 Bad Gateway" in emb["detail"]["reason"]
        assert stages["vector_store"]["detail"]["embedding_probe_status"] == PROBE_STATUS_FAILED
        await initializer.teardown()


@pytest.mark.asyncio
async def test_local_probe_timeout_transitions_to_background_ready_in_capabilities(
    tmp_path: Path,
) -> None:
    finish_download = asyncio.Event()

    class SlowLocalProvider:
        async def embed_query(self, text: str) -> list[float]:
            await finish_download.wait()
            return [0.25] * 8

    settings = SettingsStore.in_memory(
        {
            "flow.embedding.source": "local",
            "flow.vector_store.backend": "milvus",
            "flow.graph.enabled": False,
            "prefs.local_models.load_timeout_sec": 180,
        }
    )
    initializer = AppInitializer(settings, tmp_path)
    with (
        patch(
            "engine.search.embedding.factory.EmbeddingProviderFactory.create_provider",
            return_value=SlowLocalProvider(),
        ),
        patch("engine.app_initializer._module_available", return_value=True),
        patch("engine.search.embedding.probe.LOCAL_STARTUP_PROBE_BUDGET_SECONDS", 0.15),
    ):
        await initializer.initialize()
        assert initializer.api is not None
        assert initializer._pending_probe_task is not None

        caps_before = await initializer.api.get_capabilities()
        emb_before: dict[str, Any] = next(
            s for s in caps_before["pipeline"] if s["id"] == "embedding"
        )
        assert emb_before["detail"]["probe_status"] == PROBE_STATUS_TIMEOUT
        assert emb_before["detail"]["background_active"] is True

        finish_download.set()
        await asyncio.sleep(0.05)

        caps_after = await initializer.api.get_capabilities()
        emb_after: dict[str, Any] = next(
            s for s in caps_after["pipeline"] if s["id"] == "embedding"
        )
        assert emb_after["detail"]["probe_status"] == PROBE_STATUS_BACKGROUND_READY
        assert emb_after["detail"]["background_active"] is False
        assert "Restart service" in emb_after["detail"]["reason"]
        await initializer.teardown()
