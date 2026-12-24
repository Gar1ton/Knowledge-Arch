"""R2 完整备份、恢复与多目标同步服务（`engine/backup/`）。"""

from __future__ import annotations

import inspect
import logging
from typing import TYPE_CHECKING, Any

from engine.domain.models import SyncTargetKind

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from engine.backup.r2_backup_manager import R2BackupManager
    from engine.backup.sync_pipeline import SyncPipeline
    from engine.storage.base import SourceDocumentStore

logger = logging.getLogger("KnowledgeRepositoryApi")


class BackupService:
    """管理 R2 云备份、恢复与多目标同步操作。"""

    def __init__(
        self,
        *,
        source_store: SourceDocumentStore,
        sync_pipeline: SyncPipeline | None = None,
        r2_backup_manager: R2BackupManager | None = None,
        reload_callback: Callable[[], Awaitable[None]] | None = None,
        notion_push_all: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self._source_store = source_store
        self._sync_pipeline = sync_pipeline
        self._r2_backup_manager = r2_backup_manager
        self._reload_callback = reload_callback
        self._notion_push_all_cb = notion_push_all

    async def _notion_push_all(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if self._notion_push_all_cb is None:
            raise NotImplementedError("Notion sync pipeline is not configured")
        return await self._notion_push_all_cb(*args, **kwargs)

    async def sync_documents(
        self, target: str, doc_ids: list[str] | None = None, force: bool = False
    ) -> dict:
        """把文档同步到在线目标（target=r2|notion|all）。doc_ids=None 表示全量。

        R2 使用完整快照语义并忽略 doc_ids；Notion 保持逐文档同步。
        force=True：R2 重传全部 blob，其他目标跳过增量过滤。
        """
        if target == "r2" and self._r2_backup_manager is not None:
            return await self._r2_backup_manager.backup(force=force)
        if target == "notion":
            return await self._notion_push_all(force=force)
        if self._sync_pipeline:
            if target == "all":
                results: dict[str, dict[str, Any]] = {}
                for kind in SyncTargetKind:
                    if kind is SyncTargetKind.R2 and self._r2_backup_manager is not None:
                        results[kind.value] = await self._r2_backup_manager.backup(force=force)
                    elif kind is SyncTargetKind.NOTION:
                        results[kind.value] = await self._notion_push_all(force=force)
                    else:
                        results[kind.value] = await self._sync_pipeline.sync(
                            kind, doc_ids, force=force
                        )
                # Notion 现为后台单任务：其快照 status="running" 表示已成功启动，
                # 视为非失败（终态由进度条呈现），避免 all 汇总被误判为 error。
                return {
                    "status": (
                        "success"
                        if all(
                            result.get("status") in ("success", "running")
                            for result in results.values()
                        )
                        else "error"
                    ),
                    "targets": results,
                }
            try:
                kind = SyncTargetKind(target)
            except ValueError:
                return {"status": "error", "message": f"Unknown sync target: {target}"}
            return await self._sync_pipeline.sync(kind, doc_ids, force=force)

        raise NotImplementedError("sync_documents: available in v0.3.0 (r2) / v0.4.0 (notion)")


    async def get_sync_status(self) -> list[dict]:
        """按文档/目标列出真实状态；Notion 实体账本优先于冗余同步记录。"""
        from engine.notion.notion_status import sync_status

        return await sync_status(self._source_store)


    async def backup_now(self, force: bool = False, background: bool = False) -> dict:
        """创建 R2 v1 完整快照；background=True 时立即返回共享 job。"""
        if self._r2_backup_manager is not None:
            if background:
                return self._r2_backup_manager.start_backup(force=force)
            return await self._r2_backup_manager.backup(force=force)
        if self._sync_pipeline:
            return await self._sync_pipeline.sync(SyncTargetKind.R2)

        raise NotImplementedError("R2 backup manager is unavailable")


    async def restore_from_backup(
        self,
        snapshot: str | None = None,
        *,
        auto_restart: bool = False,
        background: bool = False,
    ) -> dict:
        """验证并暂存 latest 快照；force pull 可在完成后触发软重启应用。"""
        if self._r2_backup_manager is not None:
            if background:
                return self._r2_backup_manager.start_restore(auto_restart=auto_restart)
            result = await self._r2_backup_manager.prepare_restore(
                auto_restart=auto_restart
            )
            if (
                result.get("status") == "success"
                and auto_restart
                and self._reload_callback is not None
            ):
                value = self._reload_callback()
                if inspect.isawaitable(value):
                    await value
            return result
        if self._sync_pipeline:
            return await self._sync_pipeline.restore(SyncTargetKind.R2)

        raise NotImplementedError("R2 backup manager is unavailable")


    async def get_r2_status(self) -> dict[str, Any]:
        """返回 Bucket/插件双口径容量、latest 快照与当前任务。"""
        if self._r2_backup_manager is None:
            return {"status": "unavailable", "message": "The R2 backup manager is not set up"}
        try:
            return await self._r2_backup_manager.storage_status()
        except Exception as exc:
            return {
                "status": "error",
                "message": str(exc),
                "job": self._r2_backup_manager.active_job,
            }


    def get_r2_job(self) -> dict[str, Any] | None:
        """返回当前/最近一次 R2 job。"""
        if self._r2_backup_manager is None:
            return None
        return self._r2_backup_manager.active_job


__all__ = ["BackupService"]
