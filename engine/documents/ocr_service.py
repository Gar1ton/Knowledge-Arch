"""后台 OCR：把已入库文档里没有文字层的扫描页逐篇认出来（P60）。

为什么不在导入时当场做：一本 230 页的扫描书要认几分钟，而导入 / 同步持着处理锁，
会把后面的论文都堵住。所以文档先照常入库（扫描页暂时没有字），再由本服务在后台补：

- **普通论文优先**：处理锁被占着（同步、重抽、索引在跑）时不发新批次；多篇待识别时页数少的先做。
- **可中断**：每认完一批就写进 `ocr.json`；关掉开关、退出应用或崩溃后，下次从断点继续。
- **不空转**：待处理状态由 `local_meta` 的 `scanned_pages − ocr_pages` 推出，空白页认过也算做过；
  本次运行里失败的文档不再自动重试，等重启或重新打开开关。

文字进库只有一条路：写好 `ocr.json` 后调用 `reextract_document`，与升级重抽走同一段代码。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from engine.documents.extraction_pool import run_in_subprocess, worker_count
from engine.documents.ocr import (
    file_sha256,
    load_ocr_text,
    ocr_available,
    ocr_pdf_pages,
    save_ocr_text,
)
from engine.domain.models import DocumentLifecycle
from engine.domain.processing_meta import META_OCR_PAGES, META_PAGE_COUNT, META_SCANNED_PAGES

if TYPE_CHECKING:
    from pathlib import Path

    from engine.documents.ingest_manager import IngestManager
    from engine.domain.models import SourceDocument
    from engine.settings.config import SourceStoreConfig
    from engine.storage.base import SourceDocumentStore

logger = logging.getLogger("OcrService")

OCR_RUNNING = "running"
OCR_SUCCESS = "success"
OCR_PARTIAL = "partial_failure"
OCR_CANCELLED = "cancelled"  # 识别途中关掉了开关

# 每个子进程一次认几页：太小则起进程的开销占比高，太大则进度不动、让路不及时。
_BATCH_PAGES = 6
_BUSY_POLL_SECONDS = 0.5
_LINGER_SECONDS = 8.0
_LINGER_FAILED_SECONDS = 600.0


@dataclass
class OcrJob:
    """一轮后台识别的快照（进度栏轮询）。`done_pages / total_pages` 只算当前这一篇。"""

    job_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = OCR_RUNNING
    doc_id: str = ""
    title: str = ""
    done_pages: int = 0
    total_pages: int = 0
    waiting_docs: int = 0
    finished_docs: int = 0
    failed_docs: int = 0
    recognized_pages: int = 0
    recent_error: str = ""
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        percent = round(self.done_pages * 100 / self.total_pages) if self.total_pages else 0
        return {
            "job_id": self.job_id,
            "status": self.status,
            "doc_id": self.doc_id,
            "title": self.title,
            "done_pages": self.done_pages,
            "total_pages": self.total_pages,
            "waiting_docs": self.waiting_docs,
            "finished_docs": self.finished_docs,
            "failed_docs": self.failed_docs,
            "recognized_pages": self.recognized_pages,
            "progress_percent": percent if self.status == OCR_RUNNING else 100,
            "recent_error": self.recent_error,
        }


def missing_ocr_pages(doc: SourceDocument) -> list[int]:
    """还没认过字的扫描页（PDF 页序）。"""
    done = set(doc.local_meta.get(META_OCR_PAGES) or ())
    return [p for p in doc.local_meta.get(META_SCANNED_PAGES) or () if p not in done]


class OcrService:
    """后台识别循环；由组合根创建并持有任务，`notify()` 可在任意时刻调用。"""

    def __init__(
        self,
        *,
        source_store: SourceDocumentStore,
        ingest_manager: IngestManager,
        config_provider: Callable[[], SourceStoreConfig],
        notify_reindex: Callable[[], None],
    ) -> None:
        self._store = source_store
        self._ingest = ingest_manager
        self._config = config_provider
        self._notify_reindex = notify_reindex
        self._signal = asyncio.Event()
        self._job: OcrJob | None = None
        # (doc_id, 原件哈希) → 失败原因：换了原件自然会再试。
        self._failed: dict[tuple[str, str], str] = {}

    # ── 对外 ─────────────────────────────────────────────────────

    def enabled(self) -> bool:
        return self._config().ocr_enabled and ocr_available()

    def notify(self, *, retry_failed: bool = False) -> None:
        """可能有新的扫描页（入库、重抽、打开开关、启动）；没有就什么也不做。"""
        if retry_failed:
            self._failed.clear()
        self._signal.set()

    def active_job(self) -> dict[str, Any] | None:
        """进行中的任务；刚结束的短暂保留（失败的保留久一些），让界面看到结果。"""
        job = self._job
        if job is None or job.finished_at is None:
            return job.to_dict() if job is not None else None
        linger = _LINGER_FAILED_SECONDS if job.status == OCR_PARTIAL else _LINGER_SECONDS
        return job.to_dict() if time.monotonic() - job.finished_at <= linger else None

    def document_state(self, doc: SourceDocument) -> dict[str, Any] | None:
        """文档列表用：没有扫描页返回 None，否则给出识别状态与页数。

        `whole` 表示正文主要来自 OCR（至少一半的页），界面据此提醒引用前核对原文；
        只有封面是扫描图的书不标。
        """
        scanned = doc.local_meta.get(META_SCANNED_PAGES) or []
        if not scanned:
            return None
        missing = missing_ocr_pages(doc)
        job = self._job
        done = len(scanned) - len(missing)
        if not missing:
            state = "done"
        elif job is not None and job.status == OCR_RUNNING and job.doc_id == doc.doc_id:
            state, done = "running", job.done_pages
        elif (doc.doc_id, doc.content_hash) in self._failed:
            state = "failed"
        else:
            state = "queued" if self.enabled() else "off"
        page_count = int(doc.local_meta.get(META_PAGE_COUNT) or 0)
        return {
            "state": state,
            "done": done,
            "total": len(scanned),
            "whole": page_count > 0 and len(scanned) * 2 >= page_count,
            "error": self._failed.get((doc.doc_id, doc.content_hash), "") if missing else "",
        }

    async def run(self) -> None:
        """长驻循环：等信号 → 把待识别的文档逐篇做完。单轮出错只记日志。"""
        while True:
            await self._signal.wait()
            self._signal.clear()
            try:
                await self._drain()
            except Exception as exc:  # noqa: BLE001 - 后台循环不能因一轮失败退出
                logger.error("OCR round failed: %s", exc, exc_info=True)

    # ── 一轮 ─────────────────────────────────────────────────────

    async def _pending(self) -> list[SourceDocument]:
        docs = [
            doc for doc in await self._store.list_documents()
            if doc.lifecycle_state == DocumentLifecycle.ACTIVE
            and missing_ocr_pages(doc)
            and (doc.doc_id, doc.content_hash) not in self._failed
        ]
        return sorted(docs, key=lambda doc: (len(missing_ocr_pages(doc)), doc.doc_id))

    async def _drain(self) -> None:
        job: OcrJob | None = None
        try:
            while self.enabled() and (pending := await self._pending()):
                if job is None:
                    job = self._job = OcrJob()
                    logger.info("OCR started: %d document(s) with scanned pages.", len(pending))
                job.waiting_docs = len(pending) - 1
                await self._recognize(job, pending[0])
        finally:
            if job is not None:
                stopped = not self.enabled()
                job.status = (OCR_PARTIAL if job.failed_docs
                              else OCR_CANCELLED if stopped else OCR_SUCCESS)
                job.finished_at = time.monotonic()
                logger.info(
                    "OCR %s: %d document(s) done, %d failed, %d page(s) recognized.",
                    job.status, job.finished_docs, job.failed_docs, job.recognized_pages,
                )

    async def _recognize(self, job: OcrJob, doc: SourceDocument) -> None:
        """识别一篇并让它重新入库；失败记进 `_failed`，关掉开关则保留断点直接返回。"""
        try:
            source = self._ingest.source_pdf_path(doc)
            if source is None:
                raise FileNotFoundError("Original PDF not found")
            if not await self._recognize_pages(job, doc, source):
                return
            await self._ingest.reextract_document(doc.doc_id)
            latest = await self._store.get_document(doc.doc_id)
            if latest is not None and missing_ocr_pages(latest):
                raise RuntimeError("Recognized text does not match the current PDF")
        except Exception as exc:  # noqa: BLE001 - 一篇失败不影响后面的
            if await self._store.get_document(doc.doc_id) is None:
                return  # 识别途中文档被删了
            logger.error("OCR failed for %s: %s", doc.doc_id, exc, exc_info=True)
            self._failed[(doc.doc_id, doc.content_hash)] = str(exc)
            job.failed_docs += 1
            job.recent_error = f"{doc.title}: {exc}"
            return
        job.finished_docs += 1
        self._notify_reindex()

    async def _recognize_pages(self, job: OcrJob, doc: SourceDocument, source: Path) -> bool:
        """认完全部扫描页返回 True；途中开关被关掉返回 False（已认的留在 `ocr.json`）。"""
        bundle = self._ingest.bundle_dir(doc.doc_id)
        text = await asyncio.to_thread(load_ocr_text, bundle, source)
        source_sha256 = await asyncio.to_thread(file_sha256, source)
        scanned = list(doc.local_meta.get(META_SCANNED_PAGES) or ())
        todo = [page for page in scanned if page not in text]
        job.doc_id, job.title = doc.doc_id, doc.title
        job.done_pages, job.total_pages = len(scanned) - len(todo), len(scanned)

        workers = worker_count(self._config().import_concurrency)
        batches: Iterator[list[int]] = iter(
            [todo[i:i + _BATCH_PAGES] for i in range(0, len(todo), _BATCH_PAGES)]
        )

        async def consume() -> bool:
            while True:
                while self._ingest.busy():
                    await asyncio.sleep(_BUSY_POLL_SECONDS)
                if not self.enabled():
                    return False
                batch = next(batches, None)
                if batch is None:
                    return True
                found = await run_in_subprocess(ocr_pdf_pages, source, batch, max_workers=workers)
                text.update(found)
                # 同步写盘：几百 KB 的小文件，且必须按完成顺序写，不能让旧的盖掉新的。
                save_ocr_text(bundle, source_sha256, text)
                job.done_pages += len(batch)
                job.recognized_pages += len(batch)

        # 留一个解析进程给随时可能进来的普通论文。
        consumers = [asyncio.create_task(consume()) for _ in range(max(1, workers - 1))]
        try:
            return all(await asyncio.gather(*consumers))
        finally:
            for task in consumers:
                task.cancel()
            await asyncio.gather(*consumers, return_exceptions=True)


class OcrApiMixin:
    """组合进 KnowledgeRepositoryApi；没有接上服务时（测试、精简装配）一律表现为没有 OCR。"""

    _ocr_service: OcrService | None = None

    def attach_ocr_service(self, service: OcrService) -> None:
        self._ocr_service = service

    def get_active_ocr_job(self) -> dict[str, Any] | None:
        return self._ocr_service.active_job() if self._ocr_service is not None else None

    def document_ocr_state(self, doc: SourceDocument) -> dict[str, Any] | None:
        return self._ocr_service.document_state(doc) if self._ocr_service is not None else None

    def notify_ocr(self, *, retry_failed: bool = False) -> None:
        if self._ocr_service is not None:
            self._ocr_service.notify(retry_failed=retry_failed)


def start_ocr(
    api: OcrApiMixin,
    source_store: SourceDocumentStore,
    ingest_manager: IngestManager,
    config_provider: Callable[[], SourceStoreConfig],
) -> asyncio.Task[None]:
    """组合根调用：建服务、接上叫醒信号并启动后台循环；启动时先补一轮上次没做完的。"""
    service = OcrService(
        source_store=source_store,
        ingest_manager=ingest_manager,
        config_provider=config_provider,
        notify_reindex=api._notify_auto_reindex,  # type: ignore[attr-defined]  # 门面提供
    )
    api.attach_ocr_service(service)
    ingest_manager.on_scanned_pages = service.notify
    service.notify()
    return asyncio.create_task(service.run())


__all__ = [
    "OCR_CANCELLED",
    "OCR_PARTIAL",
    "OCR_RUNNING",
    "OCR_SUCCESS",
    "OcrApiMixin",
    "OcrJob",
    "OcrService",
    "missing_ocr_pages",
    "start_ocr",
]
