"""解析放进子进程、上传在锁外解析（P38 I2）。"""
from __future__ import annotations

import asyncio
import os
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

import fitz
import pytest

from kacore.config import SourceStoreConfig
from kacore.managers import extraction_pool
from kacore.managers.ingest_manager import IngestManager, extract_artifact
from kacore.repository.source_store.memory import InMemorySourceDocumentStore


def _pdf(path: Path) -> Path:
    doc = fitz.open()
    for text in ("1 Introduction\n\nFirst page body text.", "2 Method\n\nSecond page body."):
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=11)
    doc.save(path)
    doc.close()
    return path


async def test_subprocess_extraction_matches_in_process(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path / "paper.pdf")
    here = extract_artifact(pdf, "doc-1")
    there = await extraction_pool.run_in_subprocess(extract_artifact, pdf, "doc-1")
    assert there == here
    assert "First page body text." in there.clean_markdown


async def test_runs_in_another_process() -> None:
    assert await extraction_pool.run_in_subprocess(os.getpid) != os.getpid()


async def test_a_crashed_worker_fails_one_call_and_the_next_gets_a_new_pool() -> None:
    with pytest.raises(BrokenProcessPool):
        await extraction_pool.run_in_subprocess(os._exit, 3)
    assert await extraction_pool.run_in_subprocess(os.getpid) != os.getpid()


def test_worker_count_leaves_a_core_and_caps_at_three(monkeypatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 20)
    assert extraction_pool.worker_count() == 3
    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    assert extraction_pool.worker_count() == 1
    monkeypatch.setattr(os, "cpu_count", lambda: None)
    assert extraction_pool.worker_count() == 1


async def test_upload_parses_before_taking_the_processing_lock(tmp_path: Path) -> None:
    """另一项处理持锁时，上传照样先解析；拿到锁后才写库。"""
    store = InMemorySourceDocumentStore()
    manager = IngestManager(
        source_store=store, config=SourceStoreConfig(), data_dir=tmp_path / "data"
    )
    pdf = _pdf(tmp_path / "paper.pdf")
    parsed_while_locked: list[bool] = []

    async def extraction(path: Path, doc_id: str = ""):
        parsed_while_locked.append(manager._processing_lock.locked())
        return extract_artifact(path, doc_id)

    manager._extract_artifact = extraction  # type: ignore[method-assign]
    holder_ready, release = asyncio.Event(), asyncio.Event()

    async def hold_lock() -> None:
        async with manager._processing_lock:
            holder_ready.set()
            await release.wait()

    holder = asyncio.create_task(hold_lock())
    await holder_ready.wait()
    upload = asyncio.create_task(manager.ingest(
        title="paper.pdf", file_path=str(pdf), content_type="application/pdf",
        size_bytes=pdf.stat().st_size, collection="default",
    ))
    for _ in range(100):
        if parsed_while_locked:
            break
        await asyncio.sleep(0.01)
    assert parsed_while_locked == [True]
    assert await store.list_documents() == []  # 写库仍在等锁
    release.set()
    await holder
    doc_id = await upload
    assert (await store.get_document(doc_id)) is not None
    assert await store.list_chunks(doc_id)
