"""向量索引重建、Milvus 维护、关键词/向量检索与本地模型管理服务（`engine/search/`）。"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from engine.common.processing_lock import ProcessingLock, serialized_processing
from engine.common.time_utils import utc_now_iso as _now_iso
from engine.domain.models import DocumentChunk, SourceDocument
from engine.search.milvus_build import (
    MILVUS_BUILD_ERROR,
    MILVUS_BUILD_PARTIAL,
    MILVUS_BUILD_RUNNING,
    MILVUS_BUILD_STAGE_CLEANING,
    MILVUS_BUILD_STAGE_FINALIZING,
    MILVUS_BUILD_STAGE_INDEXING,
    MILVUS_BUILD_SUCCESS,
    MilvusBuildJob,
)
from engine.search.retrieval_orchestrator import build_scope as _build_scope

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from engine.documents.base import BaseIngestManager
    from engine.search.auto_reindex import AutoReindexScheduler
    from engine.search.embedding.base import EmbeddingProvider
    from engine.search.index_compatibility import IndexCompatibilityStore
    from engine.search.retrieval_orchestrator import RetrievalOrchestrator
    from engine.search.vector_store.base import VectorStore
    from engine.settings.config import Config
    from engine.storage.base import SourceDocumentStore

logger = logging.getLogger("KnowledgeRepositoryApi")
_T = TypeVar("_T")
MILVUS_INDEX_MAX_ATTEMPTS = 3
MILVUS_INDEX_RETRY_DELAYS = (0.5, 1.5)


def _map_doc_collections(store: Any, chunks: list[DocumentChunk], collection: str) -> None:
    """写向量前登记这些分块所属文档的集合（向量库按集合过滤检索时用）。"""
    if hasattr(store, "set_doc_collection_mapping"):
        for doc_id in sorted({chunk.doc_id for chunk in chunks}):
            store.set_doc_collection_mapping(doc_id, collection)



class IndexService:
    """管理 Milvus 向量索引构建/清理/重试、知识库检索与本地嵌入模型缓存。"""

    def __init__(
        self,
        *,
        source_store: SourceDocumentStore,
        ingest_manager: BaseIngestManager | None = None,
        config: Config | None = None,
        vector_store: VectorStore | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        retrieval_orchestrator: RetrievalOrchestrator | None = None,
        index_compatibility: IndexCompatibilityStore | None = None,
        embedding_fingerprint: str | None = None,
        processing_lock: ProcessingLock | None = None,
        runtime_events: Any | None = None,
        vector_store_unavailable_reason: Callable[[], str] | None = None,
        mark_lightrag_pending: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._source_store = source_store
        self._ingest_manager = ingest_manager
        self._config = config
        self._vector_store = vector_store
        self._embedding_provider = embedding_provider
        self._retrieval_orchestrator = retrieval_orchestrator
        self._index_compatibility = index_compatibility
        self._embedding_fingerprint = embedding_fingerprint
        self._processing_lock = processing_lock or ProcessingLock()
        self._runtime_events = runtime_events
        self._vector_store_unavailable_reason_cb = vector_store_unavailable_reason
        self._mark_lightrag_pending_cb = mark_lightrag_pending
        self._milvus_build_job: MilvusBuildJob | None = None
        self._milvus_build_task: asyncio.Task[None] | None = None
        self._auto_reindex: AutoReindexScheduler | None = None

    def attach_auto_reindex_scheduler(self, scheduler: AutoReindexScheduler) -> None:
        self._auto_reindex = scheduler

    async def cancel_milvus_build_task(self) -> None:
        if self._milvus_build_task is not None:
            self._milvus_build_task.cancel()
            await asyncio.gather(self._milvus_build_task, return_exceptions=True)
            self._milvus_build_task = None

    def vector_store_unavailable_reason(self, *args: Any, **kwargs: Any) -> str:
        if self._vector_store_unavailable_reason_cb is None:
            return "Vector store is not configured"
        return self._vector_store_unavailable_reason_cb(*args, **kwargs)

    async def _mark_lightrag_pending(self, *args: Any, **kwargs: Any) -> None:
        if self._mark_lightrag_pending_cb is not None:
            await self._mark_lightrag_pending_cb(*args, **kwargs)

    def _doc_needs_pdf_reextract(self, doc: SourceDocument) -> bool:
        checker = getattr(self._ingest_manager, "needs_pdf_reextract", None)
        return bool(callable(checker) and checker(doc))

    async def list_kb_collections(self) -> list[str]:
        """列出可检索的集合名（按名称排序）。"""
        return sorted(item.name for item in await self._source_store.list_collections())


    async def search_kb(
        self,
        collection: str,
        query: str,
        top_k: int,
        scope_type: str = "",
        scope_key: str = "",
        scope_library_id: str = "",
    ) -> list[DocumentChunk]:
        """在某集合内检索，可选 item/collection/tag/library 作用域硬过滤。

        未装配检索编排器时返回空列表（组合根总会装配；仅极简测试场景会缺）。
        """
        t0 = time.monotonic()
        logger.info("search_kb: collection=%r top_k=%d query=%r", collection, top_k, query[:80])
        if self._retrieval_orchestrator is not None:
            scope = _build_scope(scope_type, scope_key, scope_library_id)
            result = await self._retrieval_orchestrator.retrieve(collection, query, top_k, scope)
        else:
            result = []
        logger.info(
            "search_kb done: collection=%r hits=%d elapsed=%.0fms",
            collection,
            len(result),
            (time.monotonic() - t0) * 1000,
        )
        return result


    async def get_chunk_context(
        self, doc_id: str, chunk_id: str, window: int = 2
    ) -> dict:
        """返回指定 chunk 及其前后 window 个相邻 chunk（按 ordinal 排序）。

        与 `list_document_chunks()` 一致：只读、不取处理锁、不在读时重切旧分块（P38）。
        """
        all_chunks = await self._source_store.list_chunks(doc_id)
        all_chunks.sort(key=lambda c: c.ordinal)
        matched_idx = next(
            (i for i, c in enumerate(all_chunks) if c.chunk_id == chunk_id), None
        )
        if matched_idx is None:
            return {"context_before": [], "context_after": [], "matched_chunk_id": chunk_id}
        before = all_chunks[max(0, matched_idx - window):matched_idx]
        after = all_chunks[matched_idx + 1:min(len(all_chunks), matched_idx + window + 1)]
        return {
            "context_before": [
                {"chunk_id": c.chunk_id, "doc_id": c.doc_id, "ordinal": c.ordinal, "text": c.text}
                for c in before
            ],
            "context_after": [
                {"chunk_id": c.chunk_id, "doc_id": c.doc_id, "ordinal": c.ordinal, "text": c.text}
                for c in after
            ],
            "matched_chunk_id": chunk_id,
        }


    @serialized_processing
    async def rebuild_vector_store(self, job: MilvusBuildJob | None = None) -> dict[str, Any]:
        """清除并从 SQLite 事实源全量 rebuild 本地向量数据库。

        可选 `job`：传入则在 data cleaning 与 indexing 两个阶段更新进度供轮询；
        不传则返回值/签名兼容，但仍会在索引前修复 legacy chunks。
        """
        if not self._config or not self._vector_store or not self._embedding_provider:
            raise RuntimeError("VectorStore or EmbeddingProvider is not configured.")

        self._mark_milvus_incompatible("Milvus full rebuild is in progress.")

        # 1. 清空向量库
        await self._vector_store.clear()

        # 2. 从 SQLite 中读取所有的文档
        docs = await self._source_store.list_documents()
        if job is not None:
            job.mode = "full"
            job.total_docs = len(docs)
        failed_doc_ids, errors = await self._run_milvus_data_cleaning(
            docs, job, context="full rebuild"
        )
        index_docs = [doc for doc in docs if doc.doc_id not in failed_doc_ids]
        if job is not None:
            job.stage = MILVUS_BUILD_STAGE_INDEXING
            job.total_index_docs = len(index_docs)
            self._record_milvus_progress(job, force=True)
        total_chunks = 0

        # 3. 逐个文档批量进行 Embedding 计算与 upsert
        for doc in index_docs:
            try:
                chunks = await self._index_document_chunks_with_retry(
                    doc.doc_id, doc.collection, context="full rebuild"
                )
                total_chunks += chunks
                if job is not None:
                    job.processed_docs += 1
                    job.processed_index_docs += 1
                    job.total_chunks += chunks
                    self._record_milvus_progress(job)
            except Exception as exc:
                logger.error(
                    "Milvus indexing failed after retries for %s during full rebuild: %s",
                    doc.doc_id,
                    exc,
                )
                await self._mark_document_needs_reindex(doc.doc_id)
                failed_doc_ids.add(doc.doc_id)
                errors.append(
                    {
                        "doc_id": doc.doc_id,
                        "stage": MILVUS_BUILD_STAGE_INDEXING,
                        "error": str(exc),
                    }
                )
                if job is not None:
                    job.failed_docs += 1
                    job.errors.append(
                        {
                            "doc_id": doc.doc_id,
                            "stage": MILVUS_BUILD_STAGE_INDEXING,
                            "error": str(exc),
                        }
                    )

        if job is not None:
            job.stage = MILVUS_BUILD_STAGE_FINALIZING
            self._record_milvus_progress(job, force=True)

        if errors:
            failed_ids = {e["doc_id"] for e in errors}
            for doc in docs:
                if doc.doc_id not in failed_ids:
                    await self._clear_document_needs_reindex(doc.doc_id)
            if self._index_compatibility and self._embedding_fingerprint:
                self._index_compatibility.mark_milvus_compatible(self._embedding_fingerprint)
            logger.error(
                "Milvus rebuild partial failure: %d doc(s) failed, marking compatible "
                "for incremental retry",
                len(errors),
            )
            return {
                "rebuilt_chunks": total_chunks,
                "failed_docs": len(errors),
                "errors": errors[:5],
            }

        logger.info("Successfully rebuilt vector store index: %d chunks", total_chunks)
        if self._index_compatibility and self._embedding_fingerprint:
            self._index_compatibility.mark_milvus_compatible(self._embedding_fingerprint)
        for doc in docs:
            await self._clear_document_needs_reindex(doc.doc_id)
        return {"rebuilt_chunks": total_chunks, "failed_docs": 0, "errors": []}


    @serialized_processing
    async def rebuild_index_pending(self, job: MilvusBuildJob | None = None) -> dict[str, Any]:
        """仅对 needs_reindex=True 的文档进行增量索引重建，完成后清除标记。

        可选 `job`：传入则在 data cleaning 与 indexing 两个阶段更新进度供轮询；不兼容触发的全量
        rebuild 分支会把同一 `job` 透传给 `rebuild_vector_store`。
        """
        if not self._vector_store or not self._embedding_provider:
            raise RuntimeError(
                self.vector_store_unavailable_reason() or "VectorStore is not configured"
            )

        if (
            self._config
            and self._config.get_vector_db_config().backend == "milvus"
            and self._index_compatibility
            and self._embedding_fingerprint
            and not self._index_compatibility.is_milvus_compatible(
                self._embedding_fingerprint
            )
        ):
            docs = await self._source_store.list_documents()
            result = await self.rebuild_vector_store(job)
            return {"rebuilt_docs": len(docs), **result}

        docs = await self._source_store.list_pending_reindex_documents()
        if job is not None:
            job.mode = "pending"
            job.total_docs = len(docs)
        failed_doc_ids, errors = await self._run_milvus_data_cleaning(
            docs, job, context="pending rebuild"
        )
        index_docs = [doc for doc in docs if doc.doc_id not in failed_doc_ids]
        if job is not None:
            job.stage = MILVUS_BUILD_STAGE_INDEXING
            job.total_index_docs = len(index_docs)
            self._record_milvus_progress(job, force=True)
        total_chunks = 0
        rebuilt_docs = 0
        logger.info("rebuild_index_pending: %d document(s) to rebuild", len(docs))

        for doc in index_docs:
            try:
                chunks = await self._index_document_chunks_with_retry(
                    doc.doc_id, doc.collection, context="pending rebuild"
                )
                total_chunks += chunks
                await self._clear_document_needs_reindex(doc.doc_id)
                rebuilt_docs += 1
                if job is not None:
                    job.processed_docs += 1
                    job.processed_index_docs += 1
                    job.total_chunks += chunks
                    self._record_milvus_progress(job)
            except Exception as exc:
                logger.error(
                    "Milvus indexing failed after retries for %s during pending rebuild: %s",
                    doc.doc_id,
                    exc,
                )
                await self._mark_document_needs_reindex(doc.doc_id)
                failed_doc_ids.add(doc.doc_id)
                errors.append(
                    {
                        "doc_id": doc.doc_id,
                        "stage": MILVUS_BUILD_STAGE_INDEXING,
                        "error": str(exc),
                    }
                )
                if job is not None:
                    job.failed_docs += 1
                    job.errors.append(
                        {
                            "doc_id": doc.doc_id,
                            "stage": MILVUS_BUILD_STAGE_INDEXING,
                            "error": str(exc),
                        }
                    )

        if job is not None:
            job.stage = MILVUS_BUILD_STAGE_FINALIZING
            self._record_milvus_progress(job, force=True)

        logger.info(
            "rebuild_index_pending done: %d docs, %d chunks, %d failed",
            rebuilt_docs,
            total_chunks,
            len(errors),
        )
        return {
            "rebuilt_docs": rebuilt_docs,
            "rebuilt_chunks": total_chunks,
            "failed_docs": len(errors),
            "errors": errors[:5],
        }


    async def get_pending_reindex_count(self) -> int:
        """返回待重建索引的文档数量。"""
        docs = await self._source_store.list_pending_reindex_documents()
        return len(docs)


    async def mark_stale_processing_documents_needs_reindex(self) -> int:
        """把清洗/分块逻辑升级前处理的文档一次性推进 `needs_reindex` 队列并唤醒调度器。

        触发点：插件启动、每次 Zotero 拉取结束（本地上传与 Zotero 同步是同一设计目的，
        用户从任一入口「同步」都应把旧数据带上来）。轻量：只做一次 `list_documents()`、
        只比对 local_meta 里的 `processing_version`，不读 chunk、不读制品。重建成功后
        IngestManager 会写回当前版本，之后再扫都为空，因此是事实上的一次性迁移。
        返回本次新标记的文档数。
        """
        from engine.documents.artifact_provenance import PROCESSING_VERSION

        marked = 0
        for doc in await self._source_store.list_documents():
            if doc.needs_reindex:
                continue
            if (
                doc.local_meta.get("processing_version") == PROCESSING_VERSION
                and not self._doc_needs_pdf_reextract(doc)
            ):
                continue
            doc.needs_reindex = True
            try:
                await self._source_store.update_document(doc)
                marked += 1
            except Exception as exc:  # noqa: BLE001 - 单文档失败不阻断整批扫描
                logger.error("Failed to mark stale document %s for reindex: %s", doc.doc_id, exc)
        if marked:
            logger.info(
                "%d document(s) were processed by an older cleaning/chunking version "
            "(processing_version != %s) and are marked for rebuild.",
                marked, PROCESSING_VERSION,
            )
            self._notify_auto_reindex()
        return marked


    async def start_milvus_rebuild(self) -> dict[str, Any]:
        """在后台启动一次 Milvus 增量重建并立即返回任务快照。

        全局单任务：已有 running 任务时直接返回当前任务（防并发）。进度由后台任务在
        `rebuild_index_pending` 的逐文档循环中更新，前端经 `get_active_milvus_build_job`
        轮询。终态（success/partial_failure/error）由 `_run_milvus_rebuild` 写回。
        """
        if not self._vector_store or not self._embedding_provider:
            raise RuntimeError(
                self.vector_store_unavailable_reason() or "VectorStore is not configured"
            )
        current = self._milvus_build_job
        if current is not None and current.status == MILVUS_BUILD_RUNNING:
            return current.to_dict()

        job = MilvusBuildJob(
            mode="pending",
            stage=MILVUS_BUILD_STAGE_CLEANING,
            started_at_iso=_now_iso(),
        )
        self._milvus_build_job = job
        self._runtime_events.start(
            category="retrieval",
            operation="milvus_rebuild",
            operation_id=job.job_id,
            msg="Milvus index rebuild started",
            metadata={"mode": job.mode},
        )
        self._record_milvus_progress(job, force=True)
        self._milvus_build_task = asyncio.create_task(self._run_milvus_rebuild(job))
        return job.to_dict()


    async def run_milvus_rebuild_to_completion(self) -> dict[str, Any]:
        """启动（或复用）一次 Milvus 重建并等到它结束，返回终态快照。

        供自动重建调度器使用：借 `start_milvus_rebuild` 的全局单飞语义，**手动重建正在跑时
        直接搭上同一个 job**，不会并发起第二次；因此自动与手动共用同一条进度条与 runtime events。
        重建任务自身已吞掉一切异常并写终态，这里只在拿不到任务时兜底。
        """
        await self.start_milvus_rebuild()
        task = self._milvus_build_task
        if task is not None:
            # 用 `asyncio.wait` 而非 `await task`：重建任务被取消时不该把 CancelledError
            # 灌给调度循环（终态已由 `_run_milvus_rebuild` 写回快照）；而调度器自身被取消时，
            # `asyncio.wait` 仍会正常抛 CancelledError 向上传播。
            await asyncio.wait({task})
        job = self._milvus_build_job
        return job.to_dict() if job is not None else {}


    def _record_milvus_progress(self, job: MilvusBuildJob, *, force: bool = False) -> None:
        snapshot = job.to_dict()
        self._runtime_events.progress(
            operation_id=job.job_id,
            category="retrieval",
            operation="milvus_rebuild",
            phase=str(snapshot["stage"]),
            percent=int(snapshot["progress_percent"]),
            msg=f"Milvus rebuild progress: {snapshot['stage_label']}",
            force=force,
            metadata={
                "mode": snapshot["mode"],
                "processed_docs": snapshot["processed_docs"],
                "total_docs": snapshot["total_docs"],
                "failed_docs": snapshot["failed_docs"],
                "chunks": snapshot["total_chunks"],
            },
        )


    async def _run_milvus_rebuild(self, job: MilvusBuildJob) -> None:
        """后台执行 rebuild_index_pending，并把终态写回 job（不打崩任务循环）。"""
        try:
            await self.rebuild_index_pending(job)
            job.status = MILVUS_BUILD_PARTIAL if job.failed_docs > 0 else MILVUS_BUILD_SUCCESS
            if job.errors:
                job.recent_error = job.errors[0].get("error", "")
        except asyncio.CancelledError:
            job.status = MILVUS_BUILD_ERROR
            job.recent_error = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001 - 终态统一兜底，后台任务不应抛出
            logger.error("Milvus background rebuild failed: %s", exc, exc_info=True)
            job.status = MILVUS_BUILD_ERROR
            job.recent_error = str(exc)
        finally:
            job.finished_at = time.monotonic()
            job.finished_at_iso = _now_iso()
            self._record_milvus_progress(job, force=True)
            metadata = {
                "mode": job.mode,
                "processed_docs": job.processed_docs,
                "total_docs": job.total_docs,
                "failed_docs": job.failed_docs,
                "chunks": job.total_chunks,
            }
            if job.status == MILVUS_BUILD_ERROR:
                self._runtime_events.fail(
                    operation_id=job.job_id,
                    category="retrieval",
                    operation="milvus_rebuild",
                    msg="Milvus index rebuild failed",
                    error=job.recent_error or "unknown error",
                    metadata=metadata,
                )
            else:
                self._runtime_events.finish(
                    operation_id=job.job_id,
                    category="retrieval",
                    operation="milvus_rebuild",
                    msg="Milvus index rebuild finished",
                    status="warning" if job.failed_docs else "ok",
                    level="WARNING" if job.failed_docs else "INFO",
                    metadata=metadata,
                )


    def get_active_milvus_build_job(self) -> dict[str, Any] | None:
        """返回当前需展示的 Milvus 构建任务快照（无则 None）。

        running / partial_failure / error → 返回（后两者供前端显示「重试」）；
        success 或无任务 → 返回 None（前端隐藏进度条）。
        """
        job = self._milvus_build_job
        if job is None or job.status == MILVUS_BUILD_SUCCESS:
            return None
        return job.to_dict()


    def list_local_embedding_models(self) -> list[dict]:
        """列出 HuggingFace hub 缓存中的本地 embedding 模型目录。"""
        import os

        hf_cache = (
            Path(os.environ.get("HF_HOME", os.path.expanduser("~/.cache/huggingface"))) / "hub"
        )
        if not hf_cache.is_dir():
            return []
        models = []
        for entry in sorted(hf_cache.iterdir()):
            if not entry.is_dir() or not entry.name.startswith("models--"):
                continue
            raw_name = entry.name[len("models--") :]
            display_name = raw_name.replace("--", "/")
            size_bytes = sum(f.stat().st_size for f in entry.rglob("*") if f.is_file())
            try:
                mtime = max(f.stat().st_mtime for f in entry.rglob("*") if f.is_file())
                last_modified = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
            except ValueError:
                last_modified = None
            models.append(
                {
                    "name": display_name,
                    "dir_name": entry.name,
                    "size_bytes": size_bytes,
                    "last_modified": last_modified,
                    "path": str(entry),
                }
            )
        return models


    def delete_local_embedding_model(self, model_name: str) -> dict:
        """删除指定本地 embedding 模型缓存目录（不可逆）。

        model_name 格式为 org/model 或 model，只允许字母/数字/-/_/./ 。
        """
        import os
        import re
        import shutil

        if not re.fullmatch(r"[A-Za-z0-9\-_./]+", model_name) or ".." in model_name:
            raise ValueError("Invalid model name")
        hf_cache = (
            Path(os.environ.get("HF_HOME", os.path.expanduser("~/.cache/huggingface"))) / "hub"
        )
        dir_name = "models--" + model_name.replace("/", "--")
        target = hf_cache / dir_name
        if not target.exists():
            raise FileNotFoundError(f"Model not found: {model_name!r}")
        target.relative_to(hf_cache)  # 二次路径安全确认
        shutil.rmtree(target)
        return {"deleted": model_name}


    def _milvus_index_is_compatible(self) -> bool:
        if not self._config or self._config.get_vector_db_config().backend != "milvus":
            return False
        return bool(
            self._vector_store
            and self._embedding_provider
            and self._index_compatibility
            and self._embedding_fingerprint
            and self._index_compatibility.is_milvus_compatible(self._embedding_fingerprint)
        )


    async def _milvus_retrieval_fallback_reason(self) -> str | None:
        if not self._config or self._config.get_vector_db_config().backend != "milvus":
            return None
        pending_count = len(await self._source_store.list_pending_reindex_documents())
        if not self._milvus_index_is_compatible():
            reason = ""
            if self._index_compatibility is not None:
                reason = self._index_compatibility.reason("milvus")
            return reason or "Milvus index is not compatible; rebuild index required."
        if pending_count:
            return f"{pending_count} document(s) still require Milvus reindex."
        return None


    def _mark_milvus_incompatible(self, reason: str) -> None:
        if self._index_compatibility:
            self._index_compatibility.mark_milvus_incompatible(reason)


    async def _mark_document_needs_reindex(self, doc_id: str) -> None:
        """把文档排进待重建队列，并给自动重建调度器打一次信号。

        这是**全部**标记路径的唯一收口（上传自动索引失败、Zotero 同步遇不兼容、集合移动、
        reextract、删集合失败……），因此信号只需在这里打一次。
        例外：IngestManager 内部重切 / 重抽取直接写 needs_reindex，由
        `_ensure_document_chunks_current` 在其后补信号。
        """
        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            return
        doc.needs_reindex = True
        await self._source_store.update_document(doc)
        self._notify_auto_reindex()


    def _notify_auto_reindex(self) -> None:
        """通知自动重建调度器「队列里有活了」；未装配调度器时是空操作。"""
        if self._auto_reindex is None:
            return
        try:
            self._auto_reindex.notify()
        except Exception as exc:  # noqa: BLE001 - 打信号失败不得影响主流程
            logger.warning("Failed to send the auto-rebuild signal: %s", exc)


    async def _clear_document_needs_reindex(self, doc_id: str) -> None:
        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            return
        if doc.local_meta.get("processing_pending"):
            raise RuntimeError(f"Document processing recovery required: {doc_id}")
        if doc.needs_reindex:
            doc.needs_reindex = False
            await self._source_store.update_document(doc)


    async def _run_milvus_data_cleaning(
        self,
        docs: list[SourceDocument],
        job: MilvusBuildJob | None,
        *,
        context: str,
    ) -> tuple[set[str], list[dict[str, str]]]:
        """在 Milvus 索引前显式执行 legacy chunk data cleaning。

        cleaning 只基于现有 `clean.md/pages.json` 重建 structural chunks；失败文档保留
        `needs_reindex=True` 并跳过后续向量 upsert，避免旧 chunks 进入 Milvus。
        """
        failed_doc_ids: set[str] = set()
        errors: list[dict[str, str]] = []
        if job is not None:
            job.stage = MILVUS_BUILD_STAGE_CLEANING
            job.total_clean_docs = 0

        rebuilder = getattr(self._ingest_manager, "rebuild_document_chunks_from_artifact", None)
        needs_rebuild = getattr(self._ingest_manager, "chunk_needs_rebuild", None)
        if not docs or not (callable(rebuilder) and callable(needs_rebuild)):
            return failed_doc_ids, errors

        cleaning_docs: list[SourceDocument] = []
        scan_failures: list[tuple[SourceDocument, Exception]] = []
        for doc in docs:
            try:
                chunks = await self._source_store.list_chunks(doc.doc_id)
                needs = needs_rebuild(doc.doc_id, chunks, doc.local_meta)
                if inspect.isawaitable(needs):
                    needs = await needs
                if needs:
                    cleaning_docs.append(doc)
            except Exception as exc:  # noqa: BLE001 - 单文档失败不应打断整批 rebuild
                scan_failures.append((doc, exc))

        if job is not None:
            job.total_clean_docs = len(cleaning_docs) + len(scan_failures)

        async def record_failure(doc: SourceDocument, exc: Exception) -> None:
            logger.error(
                "Milvus data cleaning failed for %s during %s: %s",
                doc.doc_id,
                context,
                exc,
            )
            await self._mark_document_needs_reindex(doc.doc_id)
            failed_doc_ids.add(doc.doc_id)
            error = {
                "doc_id": doc.doc_id,
                "stage": MILVUS_BUILD_STAGE_CLEANING,
                "error": str(exc),
            }
            errors.append(error)
            if job is not None:
                job.failed_docs += 1
                job.errors.append(error)
                self._runtime_events.emit(
                    category="retrieval",
                    operation="milvus_rebuild",
                    status="error",
                    level="ERROR",
                    msg="Milvus data cleanup failed; skipped this document",
                    metadata={
                        "operation_id": job.job_id,
                        "doc_id": doc.doc_id,
                        "phase": MILVUS_BUILD_STAGE_CLEANING,
                        "error": str(exc),
                    },
                )
                self._record_milvus_progress(job)

        for doc, exc in scan_failures:
            await record_failure(doc, exc)

        for doc in cleaning_docs:
            try:
                rebuilt = rebuilder(doc.doc_id)
                if inspect.isawaitable(rebuilt):
                    await rebuilt
                if job is not None:
                    job.processed_clean_docs += 1
                    self._record_milvus_progress(job)
            except Exception as exc:  # noqa: BLE001 - 单文档失败转 partial_failure
                await record_failure(doc, exc)

        return failed_doc_ids, errors


    @serialized_processing
    async def _ensure_document_chunks_current(
        self, doc_id: str, chunks: list[DocumentChunk] | None = None
    ) -> list[DocumentChunk]:
        chunks = chunks if chunks is not None else await self._source_store.list_chunks(doc_id)
        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            return chunks
        # 隐式重切 / 重抽取会经 ingest_manager 把文档标成 needs_reindex，但不经过
        # `_mark_document_needs_reindex` 收口；这里补打信号，否则打开一篇旧文档后它就一直待重建。
        if doc.local_meta.get("processing_pending"):
            if self._ingest_manager is None:
                raise RuntimeError(f"Document processing recovery required: {doc_id}")
            await self._ingest_manager.reextract_document(doc_id)
            self._notify_auto_reindex()
            return await self._source_store.list_chunks(doc_id)
        rebuilder = getattr(self._ingest_manager, "rebuild_document_chunks_from_artifact", None)
        needs_rebuild = getattr(self._ingest_manager, "chunk_needs_rebuild", None)
        if not (callable(rebuilder) and callable(needs_rebuild)):
            return chunks
        try:
            # 升级时原 PDF 不在、之后又恢复的文档：local_meta 已是新版本，只有 provenance 仍是旧的
            if (needs_rebuild(doc.doc_id, chunks, doc.local_meta)
                    or self._doc_needs_pdf_reextract(doc)):
                await rebuilder(doc.doc_id)
                self._notify_auto_reindex()
                return await self._source_store.list_chunks(doc_id)
        except FileNotFoundError as exc:
            latest = await self._source_store.get_document(doc_id)
            if latest is not None and latest.local_meta.get("processing_pending"):
                raise
            logger.warning("Legacy chunk rebuild skipped for %s: %s", doc_id, exc)
        return chunks


    @serialized_processing
    async def _index_document_chunks_with_retry(
        self, doc_id: str, collection: str, *, context: str
    ) -> int:
        chunks = await self._ensure_document_chunks_current(doc_id)
        if not chunks:
            if self._vector_store is not None:
                await self._vector_store.retain_document_chunks(doc_id, frozenset())
            return 0
        count = await self._upsert_milvus_chunks_with_retry(
            chunks,
            collection=collection,
            context=f"{context}: doc={doc_id}",
        )
        await self._vector_store.retain_document_chunks(
            doc_id, frozenset(c.chunk_id for c in chunks),
        )
        return count


    async def _run_milvus_op_with_retry(
        self, op: Callable[[], Awaitable[_T]], *, context: str
    ) -> _T:
        last_exc: Exception | None = None
        for attempt in range(1, MILVUS_INDEX_MAX_ATTEMPTS + 1):
            try:
                result = await op()
                if attempt > 1:
                    logger.info(
                        "Milvus indexing retry succeeded on attempt %d/%d: %s",
                        attempt,
                        MILVUS_INDEX_MAX_ATTEMPTS,
                        context,
                    )
                return result
            except Exception as exc:
                last_exc = exc
                if attempt >= MILVUS_INDEX_MAX_ATTEMPTS:
                    break
                delay = MILVUS_INDEX_RETRY_DELAYS[
                    min(attempt - 1, len(MILVUS_INDEX_RETRY_DELAYS) - 1)
                ]
                logger.warning(
                    "Milvus indexing attempt %d/%d failed for %s: %s; retrying in %.1fs",
                    attempt,
                    MILVUS_INDEX_MAX_ATTEMPTS,
                    context,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        raise RuntimeError(f"Milvus indexing failed after retries ({context}): {last_exc}")


    async def _embed_chunks_with_retry(
        self, chunks: list[DocumentChunk], *, context: str
    ) -> list[list[float]]:
        if not self._embedding_provider:
            raise RuntimeError("EmbeddingProvider is not configured.")
        provider = self._embedding_provider
        texts = [chunk.text for chunk in chunks]
        return await self._run_milvus_op_with_retry(
            lambda: provider.embed_documents(texts),
            context=context,
        )


    async def _upsert_vectors_with_retry(
        self,
        chunks: list[DocumentChunk],
        embeddings: list[list[float]],
        *,
        collection: str,
        context: str,
    ) -> int:
        if not self._vector_store:
            raise RuntimeError("VectorStore is not configured.")
        store = self._vector_store
        _map_doc_collections(store, chunks, collection)

        async def _write() -> int:
            await store.upsert_chunks(chunks, embeddings)
            return len(chunks)

        return await self._run_milvus_op_with_retry(_write, context=context)


    async def _upsert_milvus_chunks_with_retry(
        self, chunks: list[DocumentChunk], *, collection: str, context: str
    ) -> int:
        if not self._vector_store or not self._embedding_provider:
            raise RuntimeError("VectorStore or EmbeddingProvider is not configured.")
        store = self._vector_store
        provider = self._embedding_provider
        _map_doc_collections(store, chunks, collection)

        async def _embed_and_upsert() -> int:
            embeddings = await provider.embed_documents([chunk.text for chunk in chunks])
            await store.upsert_chunks(chunks, embeddings)
            return len(chunks)

        return await self._run_milvus_op_with_retry(_embed_and_upsert, context=context)


    @serialized_processing
    async def _index_document(self, doc_id: str, collection: str) -> None:
        """把某文档的 chunk 嵌入并写入 Milvus（与 register_document 自动索引同语义）。"""
        if not (self._config and self._milvus_index_is_compatible()):
            await self._mark_document_needs_reindex(doc_id)
            return
        vdb = self._config.get_vector_db_config()
        if vdb.backend != "milvus" or not self._vector_store or not self._embedding_provider:
            return
        try:
            await self._index_document_chunks_with_retry(doc_id, collection, context="zotero")
            await self._clear_document_needs_reindex(doc_id)
        except Exception as exc:
            logger.error("Milvus indexing failed after retries for Zotero doc %s: %s", doc_id, exc)
            await self._mark_document_needs_reindex(doc_id)


    @serialized_processing
    async def _remove_document_index(self, doc_id: str) -> None:
        """从 Milvus 移除某文档的全部 chunk（conservative 脱管 / strict 删除时调用）。

        删除失败时把 Milvus 标为不兼容：strict 随后会删掉 SQLite 里的文档，残留向量再无文档
        可挂 `needs_reindex`，只有全量重建能清掉（同步不再无条件全量重建，见
        `ZoteroSyncPipeline.pull`）。
        """
        if not self._vector_store:
            return
        try:
            chunks = await self._source_store.list_chunks(doc_id)
            ids = [c.chunk_id for c in chunks]
            if ids:
                await self._vector_store.delete_chunks(ids)
        except Exception as exc:
            logger.warning("Zotero remove index failed for %s: %s", doc_id, exc)
            self._mark_milvus_incompatible(
                f"Milvus delete failed for {doc_id}: {exc}"
            )


    @serialized_processing
    async def _sync_milvus_collection_move(self, doc_id: str, collection: str) -> None:
        if not self._config or self._config.get_vector_db_config().backend != "milvus":
            return
        chunks = await self._source_store.list_chunks(doc_id)
        if not chunks:
            return
        if not self._milvus_index_is_compatible():
            await self._mark_document_needs_reindex(doc_id)
            return
        assert self._vector_store is not None
        assert self._embedding_provider is not None
        try:
            await self._vector_store.delete_chunks([chunk.chunk_id for chunk in chunks])
            await self._upsert_milvus_chunks_with_retry(
                chunks,
                collection=collection,
                context=f"collection move: doc={doc_id}",
            )
            await self._clear_document_needs_reindex(doc_id)
        except Exception as exc:
            logger.error("Milvus collection move sync failed for %s: %s", doc_id, exc)
            await self._mark_document_needs_reindex(doc_id)


    async def _invalidate_embedding_indexes(self, reason: str) -> None:
        if self._index_compatibility:
            self._index_compatibility.mark_all_incompatible(reason)
        for doc in await self._source_store.list_documents():
            doc.needs_reindex = True
            await self._source_store.update_document(doc)
            await self._mark_lightrag_pending(doc.doc_id, doc.collection)
        # 这里直接改 `doc.needs_reindex`（绕过 `_mark_document_needs_reindex`），故补一次信号。
        self._notify_auto_reindex()
        if self._config:
            self._config.add_diagnostic(
                "Embedding configuration changed; restart and rebuild Milvus/LightRAG indexes."
            )


    async def test_embedding_connection(self, base_url: str, model_name: str) -> dict:
        """临时创建一个 ExternalEmbeddingProvider 并发送测试请求，验证云端 API 可连通性。"""
        from engine.search.embedding.external import ExternalEmbeddingProvider

        if (
            not isinstance(base_url, str)
            or not isinstance(model_name, str)
            or not model_name.strip()
        ):
            return {
                "status": "error",
                "message": "Testing embedding needs a valid address and model name",
            }
        try:
            provider = ExternalEmbeddingProvider(base_url=base_url, model_name=model_name)
            vec = await provider.embed_query("ping")
            return {"status": "ok", "dimension": len(vec), "model": model_name}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}


__all__ = [
    "MILVUS_INDEX_MAX_ATTEMPTS",
    "MILVUS_INDEX_RETRY_DELAYS",
    "IndexService",
    "_map_doc_collections",
]
