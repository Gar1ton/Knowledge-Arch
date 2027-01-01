"""能力与可选依赖管理 API 子门面。

本 mixin 只暴露系统能力查询、依赖列表、组件安装 / 卸载与重检能力；运行时依赖由
KnowledgeRepositoryApi 通过构造器注入。组件经 ExtrasManager 用 uv 装进数据目录的
`extras/<pack>/`（安装包内的 Python 只读，不能再往运行时里 pip install）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from engine.answers.retrieval_modes import MODES
from engine.capabilities.pipeline import (
    STATUS_DEGRADED,
    STATUS_READY,
    dependency_statuses,
    detect_capabilities,
    milvus_lock_error_hint,
    milvus_runtime_status,
    resolve_dependency,
    resolve_install_spec,
)
from engine.search.milvus_build import (
    MILVUS_BUILD_RUNNING,
    MILVUS_BUILD_STAGE_CLEANING,
    MILVUS_BUILD_STAGE_FINALIZING,
    MILVUS_BUILD_STAGE_INDEXING,
)

if TYPE_CHECKING:
    from engine.extras.manager import ExtrasManager
    from engine.search.embedding.base import EmbeddingProvider
    from engine.search.embedding.probe import EmbeddingProbeState
    from engine.search.index_compatibility import IndexCompatibilityStore
    from engine.search.milvus_build import MilvusBuildJob
    from engine.search.vector_store.base import VectorStore
    from engine.settings.config import Config
    from engine.storage.base import SourceDocumentStore
    from engine.zotero.zotero_sync_pipeline import ZoteroSyncPipeline

logger = logging.getLogger("KnowledgeRepositoryApi")

# Milvus 的安装规格（取自白名单，唯一真相源），用于识别「这次装的是 Milvus」。
_MILVUS_INSTALL_SPEC = resolve_install_spec("milvus")


class CapabilitiesApiMixin:
    """系统能力查询与可选依赖安装/重检；组合进 KnowledgeRepositoryApi 使用。"""

    _config: Config | None
    _source_store: SourceDocumentStore
    _vector_store: VectorStore | None
    _vector_store_init_error: str | None
    _embedding_provider: EmbeddingProvider | None
    _embedding_probe_state: EmbeddingProbeState | None
    _index_compatibility: IndexCompatibilityStore | None
    _embedding_fingerprint: str | None
    _zotero_pipeline: ZoteroSyncPipeline | None
    _milvus_build_job: MilvusBuildJob | None
    _extras_manager: ExtrasManager | None

    async def get_capabilities(self) -> dict[str, Any]:
        """返回数据流各环节、依赖状态与运行态诊断。"""
        if self._config is None:
            raise NotImplementedError("get_capabilities: config unavailable")
        data = detect_capabilities(self._config)
        # 检索模式能力表（retrieval_modes.MODES）：对话栏据此决定可选项与联网补充是否适用。
        data["ask_modes"] = [spec.public() for spec in MODES.values()]
        await self._overlay_milvus_runtime_health(data)
        self._overlay_embedding_runtime_status(data)
        self._overlay_zotero_config_state(data)
        self._overlay_reranker_runtime_status(data)
        return data

    def list_dependencies(self) -> list[dict[str, Any]]:
        """列出可选依赖及其安装版本状态。"""
        return dependency_statuses()

    def list_components(self) -> dict[str, Any]:
        """偏好设置 › 运行与组件：安装器是否可用 + 每个组件的安装状态。"""
        if self._extras_manager is None:
            return {
                "installer_available": False,
                "installer": "",
                "extras_dir": "",
                "components": [],
            }
        return self._extras_manager.status()

    def uninstall_component(self, package: str) -> dict[str, Any]:
        """删除一个已装组件（白名单校验同安装；重启服务后生效）。"""
        if self._extras_manager is None:
            raise RuntimeError("This environment cannot manage components in the app.")
        result = self._extras_manager.uninstall(package)
        logger.info("component uninstall: %s → %s", package, result.get("status"))
        return result

    async def recheck_dependencies(self) -> dict[str, Any]:
        """清除 import 缓存后重新探测，并返回最新能力快照。"""
        import importlib

        importlib.invalidate_caches()
        if self._config is None:
            return {"dependencies": dependency_statuses()}
        data = detect_capabilities(self._config)
        # 检索模式能力表（retrieval_modes.MODES）：对话栏据此决定可选项与联网补充是否适用。
        data["ask_modes"] = [spec.public() for spec in MODES.values()]
        await self._overlay_milvus_runtime_health(data)
        self._overlay_embedding_runtime_status(data)
        self._overlay_zotero_config_state(data)
        self._overlay_reranker_runtime_status(data)
        return data

    def _overlay_embedding_runtime_status(self, data: dict[str, Any]) -> None:
        """把启动期 Embedding 探针运行态叠加到 embedding 与 vector_store 节点。"""
        state = getattr(self, "_embedding_probe_state", None)
        snapshot: dict[str, Any] | None = state.to_dict() if state is not None else None
        probe_status = ""
        for stage in data.get("pipeline", []):
            if not isinstance(stage, dict) or stage.get("id") != "embedding":
                continue
            detail = stage.setdefault("detail", {})
            if not isinstance(detail, dict):
                detail = {}
                stage["detail"] = detail
            if snapshot is not None:
                detail.update(snapshot)
                probe_status = str(snapshot.get("probe_status") or "")
            else:
                dim = detail.get("actual_dimension")
                probe_status = (
                    "ready"
                    if isinstance(dim, int) and dim > 0
                    else ("unconfigured" if not stage.get("configured") else "failed")
                )
                detail["probe_status"] = probe_status
                detail.setdefault("reason", "")
                detail.setdefault("background_active", False)
            break

        if not probe_status:
            return
        for stage in data.get("pipeline", []):
            if not isinstance(stage, dict) or stage.get("id") != "vector_store":
                continue
            detail = stage.setdefault("detail", {})
            if isinstance(detail, dict):
                detail["embedding_probe_status"] = probe_status
            break

    def _overlay_reranker_runtime_status(self, data: dict[str, Any]) -> None:
        orchestrator = getattr(self, "_deep_thinking_orchestrator", None)
        if orchestrator is None:
            return
        status = getattr(orchestrator, "reranker_status", None)
        if status is None:
            return
        for stage in data.get("pipeline", []):
            if not isinstance(stage, dict) or stage.get("id") != "ask":
                continue
            detail = stage.setdefault("detail", {})
            if not isinstance(detail, dict):
                detail = {}
                stage["detail"] = detail
            detail["rerank_runtime"] = status
            detail["rerank_status"] = status.get("status", detail.get("rerank_status"))
            if status.get("model"):
                detail["rerank_model"] = status.get("model")
            if status.get("provider"):
                detail["rerank_provider"] = status.get("provider")
            if status.get("status") == "failed":
                stage["status"] = "degraded"
            return

    def _overlay_zotero_config_state(self, data: dict[str, Any]) -> None:
        """Apply non-blocking Zotero config state to the capabilities snapshot.

        在线模式还没有 API key 时同步必然失败：就绪态降为 degraded，界面据此把同步按钮变灰、
        点击时提示去数据流页填 key（只查本地存储，不访问 Zotero 服务器）。
        """
        from engine.settings.config import ZOTERO_ACCESS_SERVER

        if self._config is None or getattr(self, "_zotero_pipeline", None) is None:
            return
        cfg = self._config.get_zotero_sync_config()
        for stage in data.get("pipeline", []):
            if not isinstance(stage, dict) or stage.get("id") != "zotero":
                continue
            detail = stage.setdefault("detail", {})
            if not isinstance(detail, dict):
                detail = {}
                stage["detail"] = detail
            detail["availability_probe"] = "deferred"
            detail["access_mode"] = cfg.access_mode
            if cfg.access_mode == ZOTERO_ACCESS_SERVER:
                key_provider = getattr(self, "_zotero_server_key", None)
                key_present = bool(key_provider and key_provider())
                detail["server_key_present"] = key_present
                if not key_present and stage.get("status") == STATUS_READY:
                    stage["status"] = STATUS_DEGRADED
                    detail["reason"] = "Zotero API key is not set"
            return

    async def _overlay_milvus_runtime_health(self, data: dict[str, Any]) -> None:
        """把 Milvus 的真实可检索状态叠加到静态能力快照。"""
        if self._config is None or self._config.get_vector_db_config().backend != "milvus":
            return

        health = await self._milvus_runtime_health()
        for stage in data.get("pipeline", []):
            if not isinstance(stage, dict):
                continue
            detail = stage.setdefault("detail", {})
            if not isinstance(detail, dict):
                detail = {}
                stage["detail"] = detail

            if stage.get("id") == "vector_store":
                detail.update(health)
                if health["rebuild_required"]:
                    stage["status"] = "degraded"
            elif stage.get("id") == "retrieval":
                detail["milvus_reason"] = health["reason"]
                detail["milvus_rebuild_required"] = health["rebuild_required"]
                if health["rebuild_required"]:
                    engines = detail.get("engines")
                    if isinstance(engines, list):
                        detail["engines"] = [engine for engine in engines if engine != "milvus"]
                    stage["status"] = "degraded"
            elif stage.get("id") == "ask" and health["rebuild_required"]:
                detail["fallback_reason"] = health["reason"]

    def vector_store_unavailable_reason(self) -> str:
        """向量库不可用时的确切原因 + 下一步；可用时返回空串。

        为何存在：旧文案对所有情况都说「请安装 Milvus 并重启服务，或配置 embedding provider」，
        而真实原因可能是①后端根本没选 milvus ②milvus-lite 缺失（装了 pymilvus 也没用）
        ③embedding 探针失败/超时 ④依赖齐全但装配报错。用户照着一句话去装，往往完全无效。
        判断顺序即排查顺序：先看配置，再看依赖，最后看运行态。
        """
        if self._config is not None and self._config.get_vector_db_config().backend != "milvus":
            return (
                "The vector store backend is lexical (SQLite keyword recall only); there is no "
                "Milvus index to rebuild."
            )

        runtime = milvus_runtime_status()
        if not runtime["ready"]:
            return f"The local Milvus vector store is unavailable: {runtime['hint']}"

        if self._config is not None:
            emb = self._config.get_embedding_config()
            if emb.provider == "external" and not emb.base_url:
                return (
                    "No online embedding connection is chosen yet: pick one in the Embedding "
                    "node of the data flow, then restart the service."
                )

        if self._embedding_provider is None:
            return (
                "The embedding provider is not ready (startup probe failed or timed out), so "
                "the vector index cannot be rebuilt: check the diagnostics on the data flow "
                "page, fix the embedding settings, or wait for the local model download to "
                "finish and restart the service."
            )

        if self._vector_store is None:
            if self._vector_store_init_error:
                lock_hint = milvus_lock_error_hint(self._vector_store_init_error)
                if lock_hint:
                    return (
                            "Milvus dependencies are ready, but the vector store failed to start: "
                            f"{self._vector_store_init_error}. {lock_hint}"
                        
                    )
                return (
                        "Milvus dependencies are ready, but the vector store failed to start: "
                        f"{self._vector_store_init_error}. Fix it and restart the service."
                    
                )
            return (
                "Milvus dependencies are ready, but the vector store failed to start: check "
                "the Milvus error in the terminal log, fix it and restart the service."
            )

        return ""

    async def _milvus_runtime_health(self) -> dict[str, Any]:
        stats = await self._source_store.get_corpus_stats()
        pending_count = int(stats.get("pending_reindex_count", 0))
        document_count = int(stats.get("document_count", 0))
        chunk_count = int(stats.get("chunk_count", 0))

        compatible = bool(
            self._vector_store
            and self._embedding_provider
            and self._index_compatibility
            and self._embedding_fingerprint
            and self._index_compatibility.is_milvus_compatible(self._embedding_fingerprint)
        )
        reason = ""
        lock_hint: str | None = None
        if self._vector_store is None:
            reason = self._vector_store_init_error or "Milvus vector store is not initialized."
            lock_hint = milvus_lock_error_hint(self._vector_store_init_error or "")
            if lock_hint:
                reason = f"{reason}\n{lock_hint}"
        elif self._embedding_provider is None:
            reason = "Embedding provider is not initialized."
        elif self._index_compatibility is None or not self._embedding_fingerprint:
            reason = "Milvus index compatibility state is unavailable."
        elif not compatible:
            reason = (
                self._index_compatibility.reason("milvus")
                or "Milvus index is not compatible with the active embedding."
            )
        elif pending_count:
            reason = f"{pending_count} document(s) still require Milvus reindex."

        # 构建进行中强制保持 degraded（黄）：避免最后一个文档清除 needs_reindex 后过早变绿。
        build_job = getattr(self, "_milvus_build_job", None)
        building = bool(build_job is not None and build_job.status == MILVUS_BUILD_RUNNING)
        build_stage = ""
        build_progress_percent = 0
        if building and build_job is not None:
            snapshot = build_job.to_dict()
            build_stage = str(snapshot.get("stage") or "")
            build_progress_percent = int(snapshot.get("progress_percent") or 0)
            if build_stage == MILVUS_BUILD_STAGE_CLEANING:
                done = build_job.processed_clean_docs + build_job.failed_docs
                total = build_job.total_clean_docs or build_job.total_docs
                reason = f"Cleaning data… ({done}/{total}, {build_progress_percent}%)"
            elif build_stage == MILVUS_BUILD_STAGE_INDEXING:
                done = build_job.processed_index_docs
                total = build_job.total_index_docs or build_job.total_docs
                reason = f"Building the vector index… ({done}/{total}, {build_progress_percent}%)"
            elif build_stage == MILVUS_BUILD_STAGE_FINALIZING:
                reason = f"Finishing the vector index build… ({build_progress_percent}%)"
            else:
                done = build_job.processed_docs + build_job.failed_docs
                reason = f"Building the vector index… ({done}/{build_job.total_docs})"

        return {
            "compatible": compatible,
            "rebuild_required": bool(reason or pending_count or building),
            "pending_reindex_count": pending_count,
            "document_count": document_count,
            "chunk_count": chunk_count,
            "reason": reason,
            "lock_detected": bool(lock_hint),
            "building": building,
            "build_stage": build_stage,
            "build_progress_percent": build_progress_percent,
        }

    async def install_dependency(self, package: str) -> dict[str, Any]:
        """安装白名单内的组件（经 ExtrasManager 用 uv 装进数据目录），输出转发到 logger。

        milvus 会同时装上 `milvus-lite`：pymilvus 的 `milvus_lite` extra 仍带着 2.x C++ wheel
        时代的 `sys_platform != "win32"` 标记，Windows 上会被静默跳过（退出码仍是 0）。
        白名单外的包名抛 ValueError（HTTP 层转 400）。
        """
        dep = resolve_dependency(package)
        specs = dep.install_specs
        operation_id = self._runtime_events.start(
            category="system",
            operation="dependency_install",
            msg="optional component install started",
            metadata={"package": dep.key, "spec_count": len(specs)},
        )
        result = await self._run_extras_install(dep.key, specs)
        verified = self._verify_install_runtime(specs, result)
        if verified.get("status") == "ok":
            self._runtime_events.finish(
                operation_id=operation_id,
                category="system",
                operation="dependency_install",
                msg="optional component install finished",
                metadata={"package": dep.key, "returncode": verified.get("returncode")},
            )
        else:
            self._runtime_events.fail(
                operation_id=operation_id,
                category="system",
                operation="dependency_install",
                msg="optional component install failed",
                error=str(verified.get("message") or "unknown error"),
                metadata={"package": dep.key, "returncode": verified.get("returncode")},
            )
        return verified

    def _verify_install_runtime(
        self, specs: tuple[str, ...], result: dict[str, Any]
    ) -> dict[str, Any]:
        """安装器退出码为 0 不等于功能可用：装完再验一次真实 import 名。

        典型反例：`pip install pymilvus[milvus_lite]` 在 Windows 上跳过 milvus-lite 仍返回 0，
        依赖面板于是显示「已安装」，而任何本地向量库操作都会抛
        `ConnectionConfigException: milvus-lite is required for local database connections`。
        """
        if result.get("status") != "ok" or _MILVUS_INSTALL_SPEC not in specs:
            return result
        import importlib

        importlib.invalidate_caches()
        runtime = milvus_runtime_status()
        if runtime["ready"]:
            return result
        logger.error((
            "Component installed, but the Milvus runtime is still unavailable: %s"
        ), runtime["hint"])
        return {
            **result,
            "status": "error",
            "restart_required": False,
            "message": f"Installed, but Milvus is still unavailable: {runtime['hint']}",
        }

    async def _run_extras_install(self, key: str, specs: tuple[str, ...]) -> dict[str, Any]:
        """委派 ExtrasManager 安装（失败回滚由它保证）；uv 输出逐行写进日志页。"""
        spec = " ".join(specs)
        if self._extras_manager is None:
            return {
                "status": "error",
                "package": spec,
                "returncode": None,
                "restart_required": False,
                "message": "This environment cannot install components in the app.",
            }
        logger.info("Installing component %s: %s", key, spec)
        result = await self._extras_manager.install(
            key, on_line=lambda line: logger.info("[uv] %s", line)
        )
        if result.get("status") == "ok":
            logger.info("component install succeeded: %s (restart service to load)", key)
        else:
            logger.error("component install failed: %s — %s", key, result.get("message"))
        return result


__all__ = ["CapabilitiesApiMixin"]
