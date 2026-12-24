"""Zotero 同步、账户切换、重复文档合并与配置服务（`engine/zotero/`）。"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import TYPE_CHECKING, Any

from engine.domain.models import DocumentOrigin, SourceDocument
from engine.zotero.zotero_sync_job import (
    ZOTERO_SYNC_ERROR,
    ZOTERO_SYNC_PARTIAL,
    ZOTERO_SYNC_RUNNING,
    ZOTERO_SYNC_SUCCESS,
    ZoteroSyncJob,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from engine.settings.base import SecretStore
    from engine.settings.config import Config
    from engine.storage.base import SourceDocumentStore

logger = logging.getLogger("KnowledgeRepositoryApi")
ZOTERO_SERVER_KEY_SECRET = "zotero.server_api_key"
ZOTERO_SYNC_TERMINAL_VISIBLE_SECONDS = 30.0


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 4:
        return "****"
    return f"{value[:2]}****{value[-2:]}"



class ZoteroService:
    """管理 Zotero 本地/Web API 同步、凭据、账户切换与跨源合并。"""

    def __init__(
        self,
        *,
        source_store: SourceDocumentStore,
        config: Config | None = None,
        secret_store: SecretStore | None = None,
        vector_store: Any | None = None,
        lightrag_registry: Any | None = None,
        index_compatibility: Any | None = None,
        runtime_events: Any | None = None,
        current_config_value: Callable[[str, str], object] | None = None,
        observe_runtime_job: Callable[..., None] | None = None,
        unlink_managed_document: Callable[[Any], None] | None = None,
        mark_stale_processing_documents_needs_reindex: Callable[[], Awaitable[int]] | None = None,
    ) -> None:
        self._source_store = source_store
        self._config = config
        self._secret_store = secret_store
        self._vector_store = vector_store
        self._lightrag_registry = lightrag_registry
        self._index_compatibility = index_compatibility
        self._runtime_events = runtime_events
        self._current_config_value_cb = current_config_value
        self._observe_runtime_job_cb = observe_runtime_job
        self._unlink_managed_document_cb = unlink_managed_document
        self._mark_stale_cb = mark_stale_processing_documents_needs_reindex
        self._zotero_pipeline: Any = None
        self._last_zotero_sync: dict[str, Any] = {}
        self._zotero_sync_job: ZoteroSyncJob | None = None
        self._zotero_sync_task: asyncio.Task[None] | None = None
        self._pending_zotero_account_change: dict[str, Any] | None = None

    def attach_pipeline(self, pipeline: Any) -> None:
        self._zotero_pipeline = pipeline

    def _current_config_value(self, *args: Any, **kwargs: Any) -> object:
        if self._current_config_value_cb is None:
            return None
        return self._current_config_value_cb(*args, **kwargs)

    async def _observe_runtime_job(self, *args: Any, **kwargs: Any) -> None:
        if self._observe_runtime_job_cb is not None:
            await self._observe_runtime_job_cb(*args, **kwargs)

    def _unlink_managed_document(self, *args: Any, **kwargs: Any) -> None:
        if self._unlink_managed_document_cb is not None:
            self._unlink_managed_document_cb(*args, **kwargs)

    async def mark_stale_processing_documents_needs_reindex(
        self, *args: Any, **kwargs: Any
    ) -> int:
        if self._mark_stale_cb is None:
            return 0
        return await self._mark_stale_cb(*args, **kwargs)

    async def list_document_annotations(self, doc_id: str) -> list[dict[str, Any]] | None:
        """经 Zotero Local API 只读列出某文档 PDF attachment 的 annotations。"""
        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            return None
        if doc.origin is not DocumentOrigin.ZOTERO or not doc.attachment_key:
            return []

        from engine.zotero import local_api

        port = local_api.DEFAULT_PORT
        if self._config is not None:
            port = self._config.get_zotero_sync_config().api_port
        client = local_api.ZoteroLocalApiClient(port=port)
        try:
            items = await asyncio.to_thread(
                client.list_items, item_type="annotation", include="data"
            )
        except local_api.ZoteroLocalApiError as exc:
            logger.info("Zotero Local API annotations unavailable for %s: %s", doc_id, exc)
            return []

        annotations: list[dict[str, Any]] = []
        for item in items:
            data = item.get("data") if isinstance(item.get("data"), dict) else {}
            if str(data.get("parentItem") or "") != doc.attachment_key:
                continue
            annotations.append(local_api.normalize_zotero_annotation(doc.doc_id, item))
        return annotations

    async def get_zotero_config(self) -> dict[str, Any]:
        """返回 Zotero 同步配置 + 连接/数据目录/linked/zotmoov 探针状态（供设置与 sync 页）。"""
        from engine.settings.config import (
            ZOTERO_ACCESS_SERVER,
            ZOTERO_STORAGE_LINKED,
            ZOTERO_STORAGE_ZOTMOOV,
        )
        from engine.zotero import local_api
        from engine.zotero import paths as zpaths

        if self._config is None:
            return {"enabled": False, "available": False}
        cfg = self._config.get_zotero_sync_config()
        resolved_dir = zpaths.resolve_data_dir(cfg.zotero_data_dir)
        out: dict[str, Any] = {
            "enabled": cfg.enabled,
            "access_mode": cfg.access_mode,
            "zotero_data_dir": cfg.zotero_data_dir,
            "resolved_data_dir": str(resolved_dir) if resolved_dir else "",
            "api_port": cfg.api_port,
            "storage_mode": cfg.storage_mode,
            "linked_root": cfg.linked_root,
            "zotmoov_root": cfg.zotmoov_root,
            "sync_mode": cfg.sync_mode,
            "auto_sync_enabled": cfg.auto_sync_enabled,
            "auto_sync_interval_sec": cfg.auto_sync_interval_sec,
            "server_key_present": bool(self._zotero_server_key()),
            "server_key_masked": _mask_secret(self._zotero_server_key()),
            "server_user_id": "",
            "server_username": "",
            "server_access": {},
        }
        if cfg.access_mode != ZOTERO_ACCESS_SERVER:
            out["connection"] = await asyncio.to_thread(local_api.probe_connection, cfg.api_port)
        if self._zotero_pipeline is not None:
            try:
                availability = await asyncio.wait_for(
                    asyncio.to_thread(self._zotero_pipeline.is_available),
                    timeout=5.0,
                )
            except TimeoutError:
                availability = {
                    "available": False,
                    "access_mode": cfg.access_mode,
                    "reason": "Zotero availability probe timed out",
                }
            out["availability"] = availability
            if cfg.access_mode == ZOTERO_ACCESS_SERVER:
                out["server_user_id"] = str(availability.get("server_user_id") or "")
                out["server_username"] = str(availability.get("server_username") or "")
                access = availability.get("server_access")
                out["server_access"] = access if isinstance(access, dict) else {}
        if cfg.storage_mode == ZOTERO_STORAGE_LINKED:
            out["linked_probe"] = zpaths.probe_linked_root(cfg.linked_root)
        if cfg.storage_mode == ZOTERO_STORAGE_ZOTMOOV:
            out["zotmoov_probe"] = zpaths.probe_zotmoov_root(cfg.zotmoov_root)
        return out


    async def probe_zotero_local(self) -> dict[str, Any]:
        """本地离线探针：合并端口连通性 + zotero.sqlite 干读计数（供数据流面板调试）。"""
        from engine.zotero import local_api

        if self._config is None:
            return {
                "connection": {"connected": False},
                "read": {"available": False, "reason": "not initialized"},
            }
        cfg = self._config.get_zotero_sync_config()
        connection = await asyncio.to_thread(local_api.probe_connection, cfg.api_port)
        if self._zotero_pipeline is None:
            read: dict[str, Any] = {
                "available": False,
                "reason": "Zotero sync is off or not set up",
            }
        else:
            read = await asyncio.to_thread(self._zotero_pipeline.probe_local_read)
        return {"connection": connection, "read": read}


    async def save_zotero_server_key(self, api_key: str) -> dict[str, Any]:
        """验证并保存 key；账号变化时先返回确认且不覆盖旧 token。"""
        from engine.zotero.web_api import (
            ZoteroWebApiClient,
            current_key_identity,
        )

        cleaned = api_key.strip()
        if not cleaned:
            raise ValueError("Zotero API key is required")
        if self._secret_store is None:
            raise RuntimeError("Secret store is unavailable")
        identity = await asyncio.to_thread(
            lambda: current_key_identity(ZoteroWebApiClient(cleaned).get_current_key())
        )
        binding = await self._source_store.get_source_account_binding("zotero_server")
        if binding is None:
            existing_ids = {
                doc.library_id
                for doc in await self._source_store.list_documents()
                if doc.origin is DocumentOrigin.ZOTERO and doc.library_id
            }
            if len(existing_ids) == 1 and identity["user_id"] in existing_ids:
                await self._source_store.set_source_account_binding(
                    "zotero_server", identity["user_id"], identity["username"]
                )
                binding = {
                    "account_id": identity["user_id"],
                    "account_name": identity["username"],
                }
            elif existing_ids and identity["user_id"] not in existing_ids:
                binding = {
                    "account_id": ",".join(sorted(existing_ids)),
                    "account_name": "existing Zotero mirror",
                }
        if binding and binding.get("account_id") != identity["user_id"]:
            return self._arm_zotero_account_change(cleaned, identity, binding)
        self._secret_store.set_secret(ZOTERO_SERVER_KEY_SECRET, cleaned)
        await self._source_store.set_source_account_binding(
            "zotero_server", identity["user_id"], identity["username"]
        )
        return await self.get_zotero_config()


    def _arm_zotero_account_change(
        self,
        api_key: str,
        identity: dict[str, Any],
        previous: dict[str, str],
    ) -> dict[str, Any]:
        change_id = uuid.uuid4().hex
        self._pending_zotero_account_change = {
            "change_id": change_id,
            "api_key": api_key,
            "identity": identity,
            "previous": previous,
            "expires_at": time.monotonic() + 600.0,
        }
        return {
            "status": "account_change_required",
            "change_id": change_id,
            "current_account": previous,
            "new_account": {
                "account_id": identity["user_id"],
                "account_name": identity["username"],
            },
            "actions": ["replace_local", "cancel"],
        }


    async def resolve_zotero_account_change(
        self, change_id: str, action: str
    ) -> dict[str, Any]:
        """处理换号确认；当前只允许覆盖本地镜像或取消。"""
        pending = self._pending_zotero_account_change
        if (
            pending is None
            or (change_id and pending.get("change_id") != change_id)
            or time.monotonic() > float(pending.get("expires_at") or 0)
        ):
            self._pending_zotero_account_change = None
            raise ValueError(
                "The Zotero account change confirmation has expired; save the token again"
            )
        if action == "cancel":
            self._pending_zotero_account_change = None
            return {"status": "cancelled", "config": await self.get_zotero_config()}
        if action != "replace_local":
            raise ValueError("action must be replace_local or cancel")
        if self._secret_store is None:
            raise RuntimeError("Secret store is unavailable")

        identity = dict(pending["identity"])
        api_key = str(pending["api_key"])
        await self._preflight_zotero_snapshot(api_key, identity)
        await self._reset_local_zotero_mirror()
        self._secret_store.set_secret(ZOTERO_SERVER_KEY_SECRET, api_key)
        await self._source_store.set_source_account_binding(
            "zotero_server", str(identity["user_id"]), str(identity["username"])
        )
        self._pending_zotero_account_change = None
        sync = await self.sync_zotero_pull(incremental=False, _skip_account_guard=True)
        return {
            "status": "replaced",
            "account": {
                "account_id": identity["user_id"],
                "account_name": identity["username"],
            },
            "sync": sync,
        }


    async def _preflight_zotero_snapshot(
        self, api_key: str, identity: dict[str, Any]
    ) -> None:
        from engine.zotero.web_api import ZoteroWebApiClient, ZoteroWebApiReader

        def _read() -> None:
            ZoteroWebApiReader(
                ZoteroWebApiClient(api_key),
                user_id=str(identity["user_id"]),
                username=str(identity["username"]),
            ).read_snapshot()

        await asyncio.to_thread(_read)


    async def _reset_local_zotero_mirror(self) -> None:
        docs = [
            doc
            for doc in await self._source_store.list_documents()
            if doc.origin is DocumentOrigin.ZOTERO
        ]
        collections = {doc.collection for doc in docs if doc.collection}
        cleanup_errors: list[str] = []
        for doc in docs:
            chunks = await self._source_store.list_chunks(doc.doc_id)
            if self._vector_store is not None and chunks:
                try:
                    await self._vector_store.delete_chunks([item.chunk_id for item in chunks])
                except Exception as exc:
                    cleanup_errors.append(f"Milvus {doc.doc_id}: {exc}")
            if self._lightrag_registry is not None:
                try:
                    await self._lightrag_registry.delete_doc(doc.collection, doc.doc_id)
                except Exception as exc:
                    cleanup_errors.append(f"LightRAG {doc.doc_id}: {exc}")
        if cleanup_errors:
            raise RuntimeError(
                "Failed to clean the local Zotero index; the account was not switched: "
                + "; ".join(cleanup_errors[:5])
            )
        for doc in docs:
            self._unlink_managed_document(doc.file_path, doc.doc_id)
        await self._source_store.purge_zotero_mirror()
        if self._index_compatibility is not None:
            for collection in collections:
                self._index_compatibility.remove_lightrag_collection(collection)


    async def detect_zotero_duplicate_documents(self) -> dict[str, Any]:
        """按 (item_key, attachment_key) 跨 library_id 找重复的 Zotero 文档。

        根因：本地 SQLite 与 Web API 对同一账号给出不同 library_id（local 通常为 '1'，
        server 为数字 user_id），`doc_id` 里编了 library_id，导致同一条 Zotero 条目在
        切换同步源后产生两份文档。这里不解析 doc_id 字符串（下划线拼接不可逆），直接用
        `SourceDocument.zotero_item_key`/`attachment_key` 字段分组。只读，不做任何修改。
        """
        docs = [
            doc
            for doc in await self._source_store.list_documents()
            if doc.origin is DocumentOrigin.ZOTERO and doc.zotero_item_key and doc.attachment_key
        ]
        groups: dict[tuple[str, str], list[SourceDocument]] = {}
        for doc in docs:
            groups.setdefault((doc.zotero_item_key, doc.attachment_key), []).append(doc)

        duplicate_groups: list[dict[str, Any]] = []
        for (item_key, attachment_key), group_docs in groups.items():
            library_ids = {doc.library_id for doc in group_docs}
            if len(library_ids) <= 1:
                continue
            entries = []
            for doc in group_docs:
                chunks = await self._source_store.list_chunks(doc.doc_id)
                entries.append(
                    {
                        "doc_id": doc.doc_id,
                        "library_id": doc.library_id,
                        "collection": doc.collection,
                        "title": doc.title,
                        "chunk_count": len(chunks),
                    }
                )
            duplicate_groups.append(
                {
                    "item_key": item_key,
                    "attachment_key": attachment_key,
                    "docs": entries,
                }
            )
        return {
            "groups": duplicate_groups,
            "total_duplicate_groups": len(duplicate_groups),
        }


    async def preview_zotero_account_merge(
        self, library_id_a: str, library_id_b: str
    ) -> dict[str, Any]:
        """只读预览：两个 library_id 之间的重复文档、受影响集合与 chunk/向量数量。

        供确认合并前展示统计，不做任何修改。
        """
        detection = await self.detect_zotero_duplicate_documents()
        pair = {library_id_a, library_id_b}
        matched_groups = [
            group
            for group in detection["groups"]
            if {doc["library_id"] for doc in group["docs"]} & pair == pair
        ]
        total_chunks = sum(
            doc["chunk_count"]
            for group in matched_groups
            for doc in group["docs"]
            if doc["library_id"] in pair
        )
        affected_collections = sorted(
            {
                doc["collection"]
                for group in matched_groups
                for doc in group["docs"]
                if doc["library_id"] in pair and doc["collection"]
            }
        )
        return {
            "library_id_a": library_id_a,
            "library_id_b": library_id_b,
            "matched_groups": len(matched_groups),
            "matched_docs": sum(len(group["docs"]) for group in matched_groups),
            "affected_collections": affected_collections,
            "total_chunks": total_chunks,
            "groups": matched_groups,
        }


    async def confirm_zotero_account_merge(
        self,
        library_id_a: str,
        library_id_b: str,
        *,
        keep: str,
        access_mode_a: str = "",
        access_mode_b: str = "",
    ) -> dict[str, Any]:
        """确认合并：保留 `keep` 一侧的 library_id，删除另一侧的重复文档。

        不做「原地重写 library_id/doc_id 并迁移 chunks/向量」——那需要跨表改主键、改
        Milvus payload key，出错半径更大。改为「确认哪份权威，删掉确认重复的那份」：
        复用既有单文档删除代码路径（chunks + 向量 + LightRAG 贡献 + source_store 行），
        保留侧如有缺失内容，交给正常 Zotero 同步 + build_graph() 增量补齐。
        合并完成后把两个命名空间链接到同一逻辑账号，供后续 access_mode 切换识别。
        """
        if keep not in ("a", "b"):
            raise ValueError("keep must be 'a' or 'b'")
        canonical_lib = library_id_a if keep == "a" else library_id_b
        losing_lib = library_id_b if keep == "a" else library_id_a

        preview = await self.preview_zotero_account_merge(library_id_a, library_id_b)
        removed_doc_ids: list[str] = []
        errors: list[str] = []
        for group in preview["groups"]:
            losing_doc = next(
                (doc for doc in group["docs"] if doc["library_id"] == losing_lib), None
            )
            if losing_doc is None:
                continue
            try:
                await self._delete_zotero_duplicate_document(losing_doc["doc_id"])
                removed_doc_ids.append(losing_doc["doc_id"])
            except Exception as exc:
                errors.append(f"{losing_doc['doc_id']}: {exc}")

        account_key = f"zotero-merge-{canonical_lib}-{uuid.uuid4().hex[:8]}"
        existing = await self._source_store.get_zotero_account_identity(
            f"{access_mode_a or 'local'}:{canonical_lib}"
        ) or await self._source_store.get_zotero_account_identity(
            f"{access_mode_b or 'server'}:{canonical_lib}"
        )
        if existing is not None:
            account_key = existing["account_key"]
        for lib_id, mode in (
            (library_id_a, access_mode_a or "local"),
            (library_id_b, access_mode_b or "server"),
        ):
            await self._source_store.link_zotero_account_identity(
                f"{mode}:{lib_id}", account_key, lib_id, mode
            )

        return {
            "status": "merged" if not errors else "partial_failure",
            "canonical_library_id": canonical_lib,
            "removed_document_ids": removed_doc_ids,
            "removed_count": len(removed_doc_ids),
            "errors": errors,
            "account_key": account_key,
        }


    async def _delete_zotero_duplicate_document(self, doc_id: str) -> None:
        """删除单个确认重复的 Zotero 文档（chunks/向量/LightRAG 贡献/source_store 行）。

        与 `delete_document()` 不同：本方法绕开 `_assert_doc_writable` 的用户侧只读保护
        ——这不是用户删内容，是系统在用户显式确认合并后清理确认重复的副本，语义与
        `_reset_local_zotero_mirror()` 里的单文档清理一致，只是把范围收窄到一份文档。
        """
        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            return
        chunks = await self._source_store.list_chunks(doc_id)
        if self._vector_store is not None and chunks:
            try:
                await self._vector_store.delete_chunks([c.chunk_id for c in chunks])
            except Exception as exc:
                logger.warning("Zotero merge: Milvus cleanup failed for %s: %s", doc_id, exc)
        if self._lightrag_registry is not None:
            try:
                await self._lightrag_registry.delete_doc(doc.collection, doc_id)
            except Exception as exc:
                logger.warning("Zotero merge: LightRAG cleanup failed for %s: %s", doc_id, exc)
        await self._source_store.delete_document(doc_id)
        self._unlink_managed_document(doc.file_path, doc.doc_id)


    async def delete_zotero_server_key(self) -> dict[str, Any]:
        """Remove stored Zotero Web API key."""
        if self._secret_store is not None:
            self._secret_store.delete_secret(ZOTERO_SERVER_KEY_SECRET)
        return await self.get_zotero_config()


    def _zotero_server_key(self) -> str:
        if self._secret_store is not None:
            key = self._secret_store.get_secret(ZOTERO_SERVER_KEY_SECRET)
            if key:
                return key
        if self._config is None:
            return ""
        return self._config.get_zotero_sync_config().cloud_api_key


    async def sync_zotero_pull(
        self, incremental: bool = True, *, _skip_account_guard: bool = False
    ) -> dict[str, Any]:
        """在后台启动一次 Zotero Pull 并立即返回任务快照（不再阻塞 HTTP 请求）。

        修复「失灵」：原实现 `await pull()` 整段阻塞（几十篇下载/清洗/embedding 数分钟易超时），
        且 `ZoteroSyncResult` 无 `status`、错误被静默吞掉。现改为全局单任务后台执行：已有 running
        任务直接返回当前快照；进度由 `ZoteroSyncPipeline.pull(progress=job)` 逐阶段/逐文档更新，
        前端经 `get_active_zotero_sync_job` 轮询；终态与错误由 `_run_zotero_pull` 写回。
        """
        if self._zotero_pipeline is None:
            return {"status": "error", "message": "Zotero sync is off or not set up"}
        if not _skip_account_guard and self._config is not None:
            from engine.settings.config import ZOTERO_ACCESS_SERVER

            cfg = self._config.get_zotero_sync_config()
            if cfg.access_mode == ZOTERO_ACCESS_SERVER:
                key = self._zotero_server_key()
                if key:
                    from engine.zotero.web_api import (
                        ZoteroWebApiClient,
                        current_key_identity,
                    )

                    identity = await asyncio.to_thread(
                        lambda: current_key_identity(
                            ZoteroWebApiClient(key).get_current_key()
                        )
                    )
                    binding = await self._source_store.get_source_account_binding(
                        "zotero_server"
                    )
                    if binding is None:
                        await self._source_store.set_source_account_binding(
                            "zotero_server", identity["user_id"], identity["username"]
                        )
                    elif binding.get("account_id") != identity["user_id"]:
                        return self._arm_zotero_account_change(key, identity, binding)
        current = self._zotero_sync_job
        if current is not None and current.status == ZOTERO_SYNC_RUNNING:
            return current.to_dict()

        job = ZoteroSyncJob(incremental=incremental)
        job.start()
        self._zotero_sync_job = job
        self._zotero_sync_task = asyncio.create_task(self._run_zotero_pull(job, incremental))
        return job.to_dict()


    async def _run_zotero_pull(self, job: ZoteroSyncJob, incremental: bool) -> None:
        """后台执行 pull，把终态与错误写回 job 及 `_last_zotero_sync`（后台任务不应抛出）。"""
        self._runtime_events.start(
            category="sync",
            operation="zotero_pull",
            operation_id=job.job_id,
            msg="Zotero pull started",
            metadata={"incremental": incremental},
        )
        observer = asyncio.create_task(
            self._observe_runtime_job(
                job, category="sync", operation="zotero_pull", label="Zotero pull progress"
            )
        )
        try:
            assert self._zotero_pipeline is not None
            result = await self._zotero_pipeline.pull(incremental=incremental, progress=job)
            if not result.errors:
                status = ZOTERO_SYNC_SUCCESS
            elif job.docs_processed > 0 or result.items_mirrored > 0:
                status = ZOTERO_SYNC_PARTIAL  # 有产出但部分失败（如个别文档未入向量库）。
            else:
                status = ZOTERO_SYNC_ERROR  # 整体失败（如快照不可用 / API key 缺失）。
            job.finish(status)
            # `_last_zotero_sync` 保持 ZoteroSyncResult 形状（供 /status 与前端摘要），仅补 status。
            payload = result.to_dict()
            payload["status"] = status
            if result.errors:
                payload["message"] = result.errors[0]
            # 增量同步会整篇跳过 Zotero 侧未变更的文档，旧分块逻辑处理过的库不会在这里被重切；
            # 同步结束补一次轻量扫描，把它们推进待重建队列（一次性，写回版本后不再命中）。
            try:
                payload["stale_marked"] = await self.mark_stale_processing_documents_needs_reindex()
            except Exception as exc:  # noqa: BLE001 - 扫描失败不应改变同步终态
                logger.warning("Stale document scan after Zotero pull failed: %s", exc)
            self._last_zotero_sync = payload
            logger.info("Zotero sync job %s finished: status=%s", job.job_id, status)
        except asyncio.CancelledError:
            job.finish(ZOTERO_SYNC_ERROR)
            job.note_error("cancelled")
            self._last_zotero_sync = {"status": ZOTERO_SYNC_ERROR, "message": "cancelled"}
            raise
        except Exception as exc:  # noqa: BLE001 - 终态统一兜底，后台任务不应抛出
            logger.error("Zotero sync job failed: %s", exc, exc_info=True)
            job.finish(ZOTERO_SYNC_ERROR)
            job.note_error(str(exc))
            self._last_zotero_sync = {"status": ZOTERO_SYNC_ERROR, "message": str(exc)}
        finally:
            observer.cancel()
            await asyncio.gather(observer, return_exceptions=True)
            snapshot = job.to_dict()
            metadata = {
                "job_id": job.job_id,
                "processed_docs": int(snapshot.get("docs_processed") or 0),
                "total_docs": int(snapshot.get("docs_total") or 0),
                "failed_docs": int(snapshot.get("docs_failed") or 0),
                "skipped_docs": int(snapshot.get("skipped_unchanged") or 0),
                "incremental": incremental,
            }
            if job.status == ZOTERO_SYNC_ERROR:
                self._runtime_events.fail(
                    operation_id=job.job_id,
                    category="sync",
                    operation="zotero_pull",
                    msg="Zotero pull failed",
                    error=job.errors[0] if job.errors else "unknown error",
                    metadata=metadata,
                )
            else:
                self._runtime_events.finish(
                    operation_id=job.job_id,
                    category="sync",
                    operation="zotero_pull",
                    msg="Zotero pull finished",
                    status="warning" if job.status == ZOTERO_SYNC_PARTIAL else "ok",
                    level="WARNING" if job.status == ZOTERO_SYNC_PARTIAL else "INFO",
                    metadata=metadata,
                )


    def get_active_zotero_sync_job(self) -> dict[str, Any] | None:
        """返回当前需展示的 Zotero 同步任务快照（无则 None）。

        running → 返回；success / partial_failure / error → 短暂返回，供前端捕获终态 notice；
        无任务或终态展示窗口过期 → 返回 None。
        """
        job = self._zotero_sync_job
        if job is None:
            return None
        if job.status == ZOTERO_SYNC_RUNNING:
            return job.to_dict()
        if (
            job.finished_at is not None
            and time.monotonic() - job.finished_at <= ZOTERO_SYNC_TERMINAL_VISIBLE_SECONDS
        ):
            return job.to_dict()
        return None


    async def get_zotero_sync_status(self) -> dict[str, Any]:
        """返回上一次 Zotero Pull 的结果摘要（含 status；无则空）。"""
        return dict(self._last_zotero_sync)


    async def _check_zotero_access_mode_switch(self, new_mode: str) -> None:
        """access_mode 切换前的守卫：已知未解决的跨命名空间重复时拦截切换。

        不在此处做「探测目标命名空间 library_id」这种前瞻性判断——那需要在切换前
        建立到目标源（本地 Zotero / Web API）的真实连接，误报/漏报都有代价。改为更
        可靠的事后信号：如果当前已经存在 `detect_zotero_duplicate_documents()` 能识别
        出的跨 library_id 重复，说明之前至少切换过一次且未清理，此时再切换只会让重复
        继续累积，直接拦截并指路到 preview/confirm_zotero_account_merge。

        必须抛 `ValueError`、不能返回一个「看起来正常」的 dict：`update_config_value()`
        的现有前端调用方（`SettingModal.tsx`/`FlowPageContent.tsx`）只检查
        `rebuild_required`/`restart_required` 或吞掉 catch 之外的返回值，不会检查一个
        新的 `status` 字段——返回 dict 会被两条既有前端路径都误报成「已保存」，而实际
        上配置根本没有被持久化。抛异常才能复用 `update_config_value()` 已有的、被两条
        前端路径正确处理的 `ValueError` → HTTP 400 → toast 报错路径。

        真正切换（值变化）时才检查：不能对「重新提交同一个值」也拦截——`SettingModal.tsx`
        的标签点击没有「已是当前值就不发请求」的前置判断（`ZoteroQuickConfig.tsx` 有），
        对已存在历史遗留重复的老实例来说，点一下当前已选中的 tab 就会莫名其妙报错，
        而用户实际上什么都没打算改。
        """
        if str(self._current_config_value("zotero_sync", "access_mode") or "") == new_mode:
            return
        duplicates = await self.detect_zotero_duplicate_documents()
        if duplicates["total_duplicate_groups"] <= 0:
            return
        raise ValueError(
            "Zotero items are duplicated across several library_id namespaces (usually from an "
            "earlier sync-source switch that was not cleaned up). Use "
            "preview_zotero_account_merge / confirm_zotero_account_merge to review and clean them "
            "up before switching the sync source, so the duplicates stop growing."
        )


__all__ = [
    "ZOTERO_SERVER_KEY_SECRET",
    "ZOTERO_SYNC_TERMINAL_VISIBLE_SECONDS",
    "ZoteroService",
    "_mask_secret",
]
