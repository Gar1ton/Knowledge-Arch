"""扫描页 OCR（P60）：真实 Tesseract 识别 + 后台服务的让路、断点、开关与失败处理。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import fitz
import pytest

from engine.documents import ocr, ocr_service
from engine.documents.extraction_pool import run_in_subprocess
from engine.documents.ingest_manager import IngestManager
from engine.documents.ocr import OCR_FILE, ocr_pdf_pages
from engine.documents.ocr_service import OcrApiMixin, OcrService, missing_ocr_pages
from engine.domain.processing_meta import META_OCR_PAGES, META_SCANNED_PAGES
from engine.settings.config import SourceStoreConfig
from engine.storage.memory import InMemorySourceDocumentStore

TEXT = "The quiet geometry of rivers begins with rain and moves through public maps."


WORDS = ("anger", "shame", "grief", "wonder", "disgust")


def _scan_pdf(
    path: Path, pages: int, *, upside_down: tuple[int, ...] = (), first: int = 13
) -> Path:
    """整页都是图、没有文字层的扫描件；`upside_down` 里的页倒着存、靠 /Rotate 180 摆正。"""
    out = fitz.open()
    for idx in range(pages):
        typed = fitz.open()
        page = typed.new_page(width=420, height=640)
        page.insert_text((50, 40), f"{first + idx}   EMOTION", fontsize=11)
        word = WORDS[idx % 5]  # 每页正文不同：逐页重复的行会被当成页眉清掉
        body = " ".join(f"Case {n}: {word} sticks to {word} bodies in {word}." for n in range(9))
        page.insert_textbox(fitz.Rect(50, 80, 370, 560), body, fontsize=12)
        turned = (idx + 1) in upside_down
        if turned:
            page.set_rotation(180)
        pix = page.get_pixmap(dpi=200)
        target = out.new_page(width=420, height=640)
        target.insert_image(target.rect, pixmap=pix)
        if turned:
            target.set_rotation(180)
        typed.close()
    out.save(str(path))
    out.close()
    return path


async def _import(manager: IngestManager, pdf: Path) -> str:
    return await manager.ingest(
        title=pdf.stem, file_path=str(pdf), content_type="application/pdf",
        size_bytes=pdf.stat().st_size, collection="default",
    )


class Harness:
    def __init__(self, tmp_path: Path, **config: Any) -> None:
        self.config = SourceStoreConfig(**config)
        self.store = InMemorySourceDocumentStore()
        self.manager = IngestManager(
            source_store=self.store, config=self.config, data_dir=tmp_path / "data"
        )
        self.reindexed = 0
        self.service = OcrService(
            source_store=self.store, ingest_manager=self.manager,
            config_provider=lambda: self.config, notify_reindex=self._count,
        )

    def _count(self) -> None:
        self.reindexed += 1


def _fake_ocr(monkeypatch: pytest.MonkeyPatch, calls: list[list[int]], *, on_batch=None) -> None:
    async def run(fn: Any, source: Path, batch: list[int], **_: Any) -> dict[int, str]:
        assert fn is ocr_pdf_pages
        calls.append(batch)
        if on_batch is not None:
            on_batch(batch)
        await asyncio.sleep(0)
        return {page: f"Recognized sheet {page}. {TEXT}" for page in batch}

    monkeypatch.setattr(ocr_service, "run_in_subprocess", run)


# ── 真实识别 ──────────────────────────────────────────────────


async def test_scanned_book_becomes_searchable_with_printed_pages(tmp_path: Path) -> None:
    """端到端：入库时没有字 → 后台识别 → 有分块、带印刷页码；倒着存的页同样认得出。"""
    h = Harness(tmp_path)
    doc_id = await _import(h.manager, _scan_pdf(tmp_path / "book.pdf", 4, upside_down=(2, 4)))
    before = await h.store.get_document(doc_id)
    assert before is not None and missing_ocr_pages(before) == [1, 2, 3, 4]
    assert await h.store.list_chunks(doc_id) == []

    await h.service._drain()

    doc = await h.store.get_document(doc_id)
    assert doc is not None and doc.local_meta[META_OCR_PAGES] == [1, 2, 3, 4]
    assert doc.needs_reindex and h.reindexed == 1
    chunks = await h.store.list_chunks(doc_id)
    text = " ".join(c.text for c in chunks)
    # 四页都认出来了，包括倒放的两页
    assert all(text.count(word) >= 20 for word in WORDS[:4]), text
    pages = json.loads((h.manager.bundle_dir(doc_id) / "pages.json").read_text("utf-8"))
    assert [p["label"] for p in pages] == ["13", "14", "15", "16"]
    state = h.service.document_state(doc)
    assert state == {"state": "done", "done": 4, "total": 4, "whole": True, "error": ""}


async def test_blank_scan_counts_as_done(tmp_path: Path) -> None:
    pdf = tmp_path / "blank.pdf"
    doc = fitz.open()
    white = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 600, 800))
    white.clear_with(255)
    page = doc.new_page(width=300, height=400)
    page.insert_image(page.rect, pixmap=white)
    doc.save(str(pdf))
    found = await run_in_subprocess(ocr_pdf_pages, pdf, [1])
    assert set(found) == {1} and not found[1].strip()


# ── 复用与失效 ────────────────────────────────────────────────


async def test_reextract_reuses_saved_text_until_the_pdf_changes(tmp_path, monkeypatch) -> None:
    calls: list[list[int]] = []
    _fake_ocr(monkeypatch, calls)
    h = Harness(tmp_path)
    doc_id = await _import(h.manager, _scan_pdf(tmp_path / "book.pdf", 2))
    await h.service._drain()
    assert calls == [[1, 2]]

    await h.manager.reextract_document(doc_id)  # 升级或手动重抽：不再识别
    doc = await h.store.get_document(doc_id)
    assert doc is not None and missing_ocr_pages(doc) == []
    assert "Recognized sheet 2" in " ".join(c.text for c in await h.store.list_chunks(doc_id))

    _scan_pdf(h.manager.bundle_dir(doc_id) / "original.pdf", 3)  # 换了原件：旧文字作废
    await h.manager.reextract_document(doc_id)
    doc = await h.store.get_document(doc_id)
    assert doc is not None and missing_ocr_pages(doc) == [1, 2, 3]


def test_pages_with_their_own_text_layer_are_never_overwritten() -> None:
    from engine.documents.markdown_extractor import build_pdf_artifact, with_ocr_pages

    artifact = build_pdf_artifact([1, 2], ["Real text layer.", ""], {}, scanned_pages=[2])
    merged = with_ocr_pages(artifact, {1: "WRONG", 2: "Recognized."})
    assert "Real text layer." in merged.clean_markdown and "WRONG" not in merged.clean_markdown
    assert merged.ocr_pages == [2]


# ── 开关、断点、让路、失败 ────────────────────────────────────


async def test_switch_off_skips_and_switch_on_catches_up(tmp_path, monkeypatch) -> None:
    calls: list[list[int]] = []
    _fake_ocr(monkeypatch, calls)
    h = Harness(tmp_path, ocr_enabled=False)
    doc_id = await _import(h.manager, _scan_pdf(tmp_path / "book.pdf", 2))
    await h.service._drain()
    doc = await h.store.get_document(doc_id)
    assert doc is not None and calls == []
    assert h.service.document_state(doc)["state"] == "off"
    assert h.service.active_job() is None

    h.config.ocr_enabled = True
    assert h.service.document_state(doc)["state"] == "queued"
    await h.service._drain()
    assert calls == [[1, 2]] and await h.store.list_chunks(doc_id)

    h.config.ocr_enabled = False  # 再关掉：已识别的文字保留
    await h.manager.reextract_document(doc_id)
    assert await h.store.list_chunks(doc_id)


async def test_switching_off_midway_keeps_progress_and_resumes(tmp_path, monkeypatch) -> None:
    calls: list[list[int]] = []
    h = Harness(tmp_path, import_concurrency=1)
    monkeypatch.setattr(ocr_service, "_BATCH_PAGES", 1)
    doc_id = await _import(h.manager, _scan_pdf(tmp_path / "book.pdf", 3))
    _fake_ocr(monkeypatch, calls, on_batch=lambda _b: setattr(h.config, "ocr_enabled", False))
    await h.service._drain()
    assert calls == [[1]]
    assert h.service.active_job()["status"] == "cancelled"
    saved = json.loads((h.manager.bundle_dir(doc_id) / OCR_FILE).read_text("utf-8"))
    assert set(saved["pages"]) == {"1"}

    h.config.ocr_enabled = True
    _fake_ocr(monkeypatch, calls)
    await h.service._drain()
    assert calls == [[1], [2], [3]]  # 第 1 页不重做


async def test_waits_while_ordinary_papers_are_being_processed(tmp_path, monkeypatch) -> None:
    calls: list[list[int]] = []
    _fake_ocr(monkeypatch, calls)
    monkeypatch.setattr(ocr_service, "_BUSY_POLL_SECONDS", 0.01)
    h = Harness(tmp_path)
    await _import(h.manager, _scan_pdf(tmp_path / "book.pdf", 2))
    async with h.manager._processing_lock:
        task = asyncio.create_task(h.service._drain())
        await asyncio.sleep(0.1)
        assert calls == []
    await task
    assert calls == [[1, 2]]


async def test_shorter_scans_go_first(tmp_path, monkeypatch) -> None:
    calls: list[list[int]] = []
    _fake_ocr(monkeypatch, calls)
    h = Harness(tmp_path)
    await _import(h.manager, _scan_pdf(tmp_path / "long.pdf", 5))
    await _import(h.manager, _scan_pdf(tmp_path / "short.pdf", 1))
    await h.service._drain()
    assert calls == [[1], [1, 2, 3, 4, 5]]


async def test_failure_is_reported_once_and_does_not_block_others(tmp_path, monkeypatch) -> None:
    h = Harness(tmp_path)
    bad = await _import(h.manager, _scan_pdf(tmp_path / "bad.pdf", 1))
    good = await _import(h.manager, _scan_pdf(tmp_path / "good.pdf", 2))
    attempts: list[int] = []

    async def run(_fn: Any, _source: Path, batch: list[int], **_: Any) -> dict[int, str]:
        attempts.append(len(batch))
        if len(batch) == 1:
            raise RuntimeError("engine crashed")
        return {page: f"Sheet {page}. {TEXT}" for page in batch}

    monkeypatch.setattr(ocr_service, "run_in_subprocess", run)
    await h.service._drain()
    job = h.service.active_job()
    assert job["status"] == "partial_failure" and job["failed_docs"] == 1
    assert "engine crashed" in job["recent_error"]
    assert await h.store.list_chunks(good)
    bad_doc = await h.store.get_document(bad)
    state = h.service.document_state(bad_doc)
    assert state["state"] == "failed" and state["error"] == "engine crashed"

    await h.service._drain()  # 不自动重试，不会一直空转
    assert attempts == [1, 2]
    h.service.notify(retry_failed=True)  # 重新打开开关才再试
    await h.service._drain()
    assert attempts == [1, 2, 1]


async def test_document_deleted_midway_is_not_an_error(tmp_path, monkeypatch) -> None:
    h = Harness(tmp_path)
    doc_id = await _import(h.manager, _scan_pdf(tmp_path / "book.pdf", 1))

    async def run(*_: Any, **__: Any) -> dict[int, str]:
        await h.store.delete_document(doc_id)
        return {1: TEXT}

    monkeypatch.setattr(ocr_service, "run_in_subprocess", run)
    await h.service._drain()
    assert h.service.active_job()["failed_docs"] == 0


# ── 接线 ──────────────────────────────────────────────────────


async def test_import_wakes_the_background_loop(tmp_path, monkeypatch) -> None:
    class Api(OcrApiMixin):
        def _notify_auto_reindex(self) -> None: ...

    calls: list[list[int]] = []
    _fake_ocr(monkeypatch, calls)
    h = Harness(tmp_path)
    api = Api()
    task = ocr_service.start_ocr(api, h.store, h.manager, lambda: h.config)
    try:
        await asyncio.sleep(0)
        doc_id = await _import(h.manager, _scan_pdf(tmp_path / "book.pdf", 2))
        # 分块先落库、任务后记数：等任务计数，不能一看到分块就检查。
        for _ in range(500):
            job = api.get_active_ocr_job()
            if job is not None and job["finished_docs"]:
                break
            await asyncio.sleep(0.02)
        assert await h.store.list_chunks(doc_id)
        assert api.document_ocr_state(await h.store.get_document(doc_id))["state"] == "done"
        assert api.get_active_ocr_job()["finished_docs"] == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_api_without_the_service_reports_no_ocr() -> None:
    api = OcrApiMixin()
    api.notify_ocr()
    assert api.get_active_ocr_job() is None and api.document_ocr_state(object()) is None  # type: ignore[arg-type]


def test_language_data_ships_with_the_backend_sources() -> None:
    assert ocr.ocr_available()
    assert ocr.TESSDATA_DIR.parent.name == "documents"


def test_only_the_cover_being_a_scan_does_not_mark_the_book(tmp_path: Path) -> None:
    from engine.domain.models import SourceDocument

    h = Harness(tmp_path)
    doc = SourceDocument("d", "t", "f.pdf", "application/pdf", 1, "h", "default", local_meta={
        META_SCANNED_PAGES: [1], META_OCR_PAGES: [1], "page_count": 200})
    assert h.service.document_state(doc)["whole"] is False
    assert META_SCANNED_PAGES in doc.local_meta
