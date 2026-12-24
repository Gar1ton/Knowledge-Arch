"""Notion 推送、建库与笔记同步服务（`engine/notion/`）。"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import TYPE_CHECKING, Any

from engine.domain.models import (
    NOTION_ENTITY_DOCUMENT,
    NOTION_PUSH_ARCHIVED,
    NOTION_PUSH_DEGRADED,
    NOTION_PUSH_FAILED,
    NOTION_PUSH_PENDING,
    NOTION_PUSH_SYNCED,
)
from engine.notion.notion_sync_job import (
    NOTION_SYNC_ERROR,
    NOTION_SYNC_PARTIAL,
    NOTION_SYNC_RUNNING,
    NOTION_SYNC_SUCCESS,
    NotionSyncJob,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from engine.notion.notion_sync_pipeline import NotionSyncPipeline
    from engine.settings.config import Config
    from engine.storage.base import SourceDocumentStore

logger = logging.getLogger("KnowledgeRepositoryApi")
NOTION_SYNC_TERMINAL_VISIBLE_SECONDS = 30.0


class NotionService:
    """管理 Notion 单向增量推送、数据库初始化与笔记推送。"""

    def __init__(
        self,
        *,
        source_store: SourceDocumentStore,
        config: Config | None = None,
        runtime_events: Any | None = None,
        observe_runtime_job: Callable[..., None] | None = None,
        persist_config_value: Callable[[str, str, object], None] | None = None,
        create_collection_note: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self._source_store = source_store
        self._config = config
        self._runtime_events = runtime_events
        self._observe_runtime_job_cb = observe_runtime_job
        self._persist_config_value_cb = persist_config_value
        self._create_collection_note_cb = create_collection_note
        self._notion_sync_pipeline: NotionSyncPipeline | None = None
        self._notion_sync_job: NotionSyncJob | None = None
        self._notion_sync_task: asyncio.Task[None] | None = None

    def attach_pipeline(self, pipeline: NotionSyncPipeline) -> None:
        self._notion_sync_pipeline = pipeline

    async def _observe_runtime_job(self, *args: Any, **kwargs: Any) -> None:
        if self._observe_runtime_job_cb is not None:
            await self._observe_runtime_job_cb(*args, **kwargs)

    def _persist_config_value(self, *args: Any, **kwargs: Any) -> None:
        if self._persist_config_value_cb is not None:
            self._persist_config_value_cb(*args, **kwargs)

    async def create_collection_note(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if self._create_collection_note_cb is None:
            raise RuntimeError("create_collection_note callback is not configured")
        return await self._create_collection_note_cb(*args, **kwargs)

    async def _notion_push_all(self, *, force: bool) -> dict:
        """兼容入口：把 Notion 全量推送交给后台单任务执行并立即返回任务快照。

        历史上此处 `await push_all` 整段阻塞（大库时逐文档 upsert 数分钟易超时）；现改为
        与 Zotero Pull 同构的后台单任务，进度由 `get_active_notion_sync_job` 轮询呈现。
        """
        return await self.sync_notion_push(force=force)


    async def sync_notion_push(self, force: bool = False) -> dict[str, Any]:
        """在后台启动一次 Notion 全量推送并立即返回任务快照（不再阻塞 HTTP 请求）。

        全局单任务：已有 running 任务直接返回当前快照；否则建 job 后台执行，进度由
        `NotionSyncPipeline.push_all(progress=job)` 逐阶段/逐文档更新，终态与错误由
        `_run_notion_push` 写回。手动按钮与周期自动推送共用本入口，进而统一进度可视。
        """
        if self._notion_sync_pipeline is None:
            return {"status": "error", "message": "The Notion sync pipeline is not set up."}
        current = self._notion_sync_job
        if current is not None and current.status == NOTION_SYNC_RUNNING:
            return current.to_dict()

        job = NotionSyncJob(force=force)
        job.start()
        self._notion_sync_job = job
        self._notion_sync_task = asyncio.create_task(self._run_notion_push(job, force))
        return job.to_dict()


    async def _run_notion_push(self, job: NotionSyncJob, force: bool) -> None:
        """后台执行 push_all，把终态与错误写回 job（后台任务不应抛出）。"""
        self._runtime_events.start(
            category="sync",
            operation="notion_push",
            operation_id=job.job_id,
            msg="Notion push started",
            metadata={"force": force},
        )
        observer = asyncio.create_task(
            self._observe_runtime_job(
                job, category="sync", operation="notion_push", label="Notion push progress"
            )
        )
        try:
            assert self._notion_sync_pipeline is not None
            result = await self._notion_sync_pipeline.push_all(force=force, progress=job)
            raw_status = str(result.get("status", ""))
            if raw_status in ("disabled", "already_running", "error"):
                # 未启用/未初始化/重入/整体失败：直接落定为对应终态并带上原因。
                status = NOTION_SYNC_ERROR if raw_status == "error" else NOTION_SYNC_SUCCESS
                message = str(result.get("message", ""))
                if message and status == NOTION_SYNC_ERROR:
                    job.note_error(message)
            elif raw_status == "partial_failure":
                status = NOTION_SYNC_PARTIAL
            else:
                status = NOTION_SYNC_SUCCESS
            for warning in result.get("warnings", [])[:5]:
                if warning not in job.errors:
                    job.note_error(str(warning))
            job.finish(status)
            logger.info("Notion push job %s finished: status=%s", job.job_id, status)
        except asyncio.CancelledError:
            job.finish(NOTION_SYNC_ERROR)
            job.note_error("cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - 终态统一兜底，后台任务不应抛出
            logger.error("Notion push job failed: %s", exc, exc_info=True)
            job.finish(NOTION_SYNC_ERROR)
            job.note_error(str(exc))
        finally:
            observer.cancel()
            await asyncio.gather(observer, return_exceptions=True)
            snapshot = job.to_dict()
            metadata = {
                "job_id": job.job_id,
                "processed_docs": int(snapshot.get("docs_processed") or 0),
                "total_docs": int(snapshot.get("docs_total") or 0),
                "failed_docs": int(snapshot.get("docs_failed") or 0),
                "force": force,
            }
            if job.status == NOTION_SYNC_ERROR:
                self._runtime_events.fail(
                    operation_id=job.job_id,
                    category="sync",
                    operation="notion_push",
                    msg="Notion push failed",
                    error=job.errors[0] if job.errors else "unknown error",
                    metadata=metadata,
                )
            else:
                self._runtime_events.finish(
                    operation_id=job.job_id,
                    category="sync",
                    operation="notion_push",
                    msg="Notion push finished",
                    status="warning" if job.status == NOTION_SYNC_PARTIAL else "ok",
                    level="WARNING" if job.status == NOTION_SYNC_PARTIAL else "INFO",
                    metadata=metadata,
                )


    def get_active_notion_sync_job(self) -> dict[str, Any] | None:
        """返回当前需展示的 Notion 推送任务快照（无则 None）。

        running → 返回；success / partial_failure / error → 短暂返回，供前端捕获终态 notice；
        无任务或终态展示窗口过期 → 返回 None（完全镜像 get_active_zotero_sync_job）。
        """
        job = self._notion_sync_job
        if job is None:
            return None
        if job.status == NOTION_SYNC_RUNNING:
            return job.to_dict()
        if (
            job.finished_at is not None
            and time.monotonic() - job.finished_at <= NOTION_SYNC_TERMINAL_VISIBLE_SECONDS
        ):
            return job.to_dict()
        return None


    async def initialize_notion_database(
        self,
        parent_page_id: str | None = None,
        database_title: str | None = None,
    ) -> dict:
        """自动创建 Notion 两表（Articles + QA），并回写两个 database_id。"""
        if self._notion_sync_pipeline is None:
            return {
                "status": "unavailable",
                "message": (
                    "The Notion sync pipeline is not set up; "
                    "make sure the service finished starting."
                ),
            }

        result = await self._notion_sync_pipeline.initialize_databases(
            parent_page_id=parent_page_id,
            database_title=database_title,
        )
        if result.get("status") == "success":
            for key in (
                "database_id", "qa_database_id", "data_source_id", "qa_data_source_id",
                "parent_page_id", "database_title",
            ):
                value = result.get(key)
                if isinstance(value, str) and value:
                    self._persist_config_value("notion_sync", key, value)
        return result


    async def push_note_to_notion(
        self,
        content: str,
        *,
        title: str = "",
        tags: list[str] | None = None,
        citations: list[str] | None = None,
        source: str = "chat",
        keep_local: bool = False,
    ) -> dict:
        """把一段内容推送到 Notion QA 库；agent/Ask 按钮的统一入口。

        keep_local=True：先落地为本地 ScopedNote（挂默认集合，source 保留），再推 QA；
        Notion 失败时本地 note 保留、返回 status="partial"。
        默认（暂存直推）：写 notion_outbox(pending) → 立即推送 → 成功清正文留存根、
        失败保留全文记 failed，等下轮 push_all 补推。
        """
        if self._notion_sync_pipeline is None or self._config is None:
            return {
                "status": "unavailable",
                "message": (
                    "The Notion sync pipeline is not set up; "
                    "make sure the service finished starting."
                ),
            }
        notion_cfg = self._config.get_notion_sync_config()
        if not notion_cfg.enabled:
            return {
                "status": "disabled",
                "message": "Notion sync is turned off, so nothing can be pushed.",
            }

        body = (content or "").strip()
        if not body:
            return {"status": "error", "message": "There is nothing to push."}
        tag_list = [t.strip() for t in (tags or []) if t.strip()]
        citation_list = [c.strip() for c in (citations or []) if c.strip()]

        if keep_local:
            return await self._push_note_keep_local(
                body, title, tag_list, citation_list, source
            )
        return await self._push_note_outbox(body, title, tag_list, citation_list, source)


    async def _push_note_keep_local(
        self,
        body: str,
        title: str,
        tags: list[str],
        citations: list[str],
        source: str,
    ) -> dict:
        default_collection = self._config.get_source_store_config().default_collection
        note = await self.create_collection_note(
            default_collection, body, source=source or "research"
        )
        if note is None:
            return {
                "status": "error",
                "message": (
                    f"The default collection {default_collection} does not exist, "
                    "so the note cannot be saved."
                ),
            }
        note_id = note.get("id", "")
        push = await self._notion_sync_pipeline.push_qa_record(
            note_id=f"note:{note_id}",
            title=title,
            content=body,
            tags=tags,
            citations=citations,
            source=source or "research",
        )
        if push.get("status") != "success":
            return {
                "status": "partial",
                "note_id": note_id,
                "message": (
                    f"The local note was saved, but the Notion push failed: {push.get('message')}"
                ),
            }
        return {
            "status": "success",
            "note_id": note_id,
            "page_id": push.get("page_id"),
            "kept_local": True,
            "message": "Saved as a local note and pushed to Notion.",
        }


    async def _push_note_outbox(
        self,
        body: str,
        title: str,
        tags: list[str],
        citations: list[str],
        source: str,
    ) -> dict:
        from engine.domain.models import NotionOutboxItem

        item_id = uuid.uuid4().hex
        await self._source_store.add_notion_outbox(
            NotionOutboxItem(
                id=item_id,
                title=title,
                content=body,
                tags=tags,
                citations=citations,
                source=source or "chat",
            )
        )
        result = await self._notion_sync_pipeline.push_outbox_item(item_id)
        if result.get("status") == "success":
            return {
                "status": "success",
                "page_id": result.get("page_id"),
                "outbox_id": item_id,
                "message": "Pushed to the Notion Q&A database.",
            }
        return {
            "status": "partial",
            "outbox_id": item_id,
            "message": f"Queued; it will be pushed on the next sync: {result.get('message')}",
        }


    async def get_notion_push_status(self) -> dict:
        """汇总 Notion 推送账本状态（供 /ka notion status 与前端展示）。"""
        from engine.notion.notion_status import failure_summary

        if self._config is None:
            return {"status": "error", "message": "Settings are not loaded."}
        notion_cfg = self._config.get_notion_sync_config()
        entities = await self._source_store.list_notion_entities(
            NOTION_ENTITY_DOCUMENT
        )
        counts: dict[str, int] = {
            NOTION_PUSH_SYNCED: 0,
            NOTION_PUSH_DEGRADED: 0,
            NOTION_PUSH_FAILED: 0,
            NOTION_PUSH_ARCHIVED: 0,
        }
        for rec in entities:
            counts[rec.status] = counts.get(rec.status, 0) + 1
        pending = await self._source_store.list_notion_outbox(NOTION_PUSH_PENDING)
        failed_qa = await self._source_store.list_notion_outbox(NOTION_PUSH_FAILED)
        return {
            "status": "ok",
            "enabled": notion_cfg.enabled,
            "database_id": notion_cfg.database_id,
            "qa_database_id": notion_cfg.qa_database_id,
            "auto_sync_interval_sec": notion_cfg.auto_sync_interval_sec,
            "auto_sync_enabled": notion_cfg.auto_sync_enabled,
            "data_source_id": notion_cfg.data_source_id,
            "qa_data_source_id": notion_cfg.qa_data_source_id,
            "sync_mode": notion_cfg.sync_mode,
            "documents": counts,
            "outbox_pending": len(pending),
            "outbox_failed": len(failed_qa),
            "errors": await failure_summary(self._source_store),
        }


__all__ = ["NOTION_SYNC_TERMINAL_VISIBLE_SECONDS", "NotionService"]
