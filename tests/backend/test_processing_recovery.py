"""旧库升级的故障恢复与并发契约；真实 SQLite 使用临时目录，模型与向量使用替身。"""
from __future__ import annotations

import asyncio
import sqlite3
import threading
from types import SimpleNamespace

import aiosqlite
import pytest

from engine.api import KnowledgeRepositoryApi
from engine.common.processing_lock import ProcessingLock, complete_thread_call
from engine.documents.artifact_provenance import PROCESSING_VERSION
from engine.documents.ingest_manager import IngestManager
from engine.documents.markdown_extractor import MarkdownArtifact, PageSpan
from engine.domain.models import Collection, DocumentChunk, PageChunk, SourceDocument
from engine.search.vector_store.memory import InMemoryVectorStore
from engine.settings.config import SourceStoreConfig
from engine.storage.memory import InMemorySourceDocumentStore
from engine.storage.migration_runner import run_migrations
from engine.storage.sqlite import SQLiteSourceDocumentStore

NEW_TEXT = "New body is much longer."


def _async(fn):
    """解析改在子进程里异步跑（P38）：测试替身同样以协程形式替换 `_extract_artifact`。"""
    async def wrapper(*args):
        return fn(*args)
    return wrapper


def extraction(*args):
    return MarkdownArtifact(NEW_TEXT, [PageSpan(1, 0, len(NEW_TEXT))], raw_pages=[NEW_TEXT])


async def seed(store, directory):
    await store.upsert_collection(Collection(name="default"))
    bundle = directory / "library" / "legacy"
    bundle.mkdir(parents=True)
    (bundle / "original.pdf").write_bytes(b"original fixture; extraction stubbed")
    (bundle / "clean.md").write_text("Old body.")
    doc = SourceDocument(
        "legacy", "User title", str(bundle / "original.pdf"), "application/pdf", 9, "pdf-hash",
        "default", local_meta={"chunk_schema": "clean_md_structural_v3", "user_note": "keep"},
    )
    await store.add_document(doc)
    await store.replace_chunks("legacy", [DocumentChunk(
        "legacy_c0000", "legacy", 0, "Old body.", "oldhash",
        {"chunk_schema": "clean_md_structural_v3", "start_char": 0, "end_char": 9},
    )])
    await store.replace_page_chunks("legacy", [PageChunk("legacy", 1, 0, 9)])
    return bundle


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_processing_commit_preserves_user_fields_and_marks_index_pending(tmp_path, backend):
    async with aiosqlite.connect(tmp_path / "db") as db:
        await run_migrations(db)
        store = (SQLiteSourceDocumentStore(db) if backend == "sqlite"
                 else InMemorySourceDocumentStore())
        bundle = await seed(store, tmp_path)
        manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path)
        manager._extract_artifact = _async(extraction)
        await manager.reextract_document("legacy")
        doc = await store.get_document("legacy")
        assert doc.title == "User title"
        assert doc.local_meta["user_note"] == "keep"
        assert doc.local_meta["processing_version"] == PROCESSING_VERSION
        assert "processing_pending" not in doc.local_meta
        assert doc.needs_reindex
        assert (await store.list_chunks("legacy"))[0].text == NEW_TEXT
        assert (await store.list_page_chunks("legacy"))[0].markdown_end_char == len(NEW_TEXT)
        assert (bundle / "original.pdf").read_bytes() == b"original fixture; extraction stubbed"


async def test_page_insert_failure_rolls_back_and_recovers_after_reopen(tmp_path):
    db_path = tmp_path / "db"
    async with aiosqlite.connect(db_path) as db:
        await db.execute("PRAGMA foreign_keys=ON")
        await run_migrations(db)
        store = SQLiteSourceDocumentStore(db)
        await seed(store, tmp_path)
        manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path)
        manager._extract_artifact = _async(extraction)
        # 触发器在新 chunks 已 INSERT 后拒绝页映射，覆盖真实事务回滚。
        await db.execute(
            "CREATE TEMP TRIGGER fail_pages BEFORE INSERT ON page_chunks "
            "BEGIN SELECT RAISE(ABORT, 'page write failed'); END"
        )
        with pytest.raises(sqlite3.IntegrityError, match="page write failed"):
            await manager.reextract_document("legacy")
        assert (await store.list_chunks("legacy"))[0].text == "Old body."
        assert (await store.list_page_chunks("legacy"))[0].markdown_end_char == 9
        doc = await store.get_document("legacy")
        assert doc.needs_reindex and doc.local_meta["processing_pending"]
        assert "processing_version" not in doc.local_meta
        assert await (await db.execute("PRAGMA integrity_check")).fetchall() == [("ok",)]
        assert await (await db.execute("PRAGMA foreign_key_check")).fetchall() == []
        api = KnowledgeRepositoryApi(source_store=store, ingest_manager=manager)
        with pytest.raises(RuntimeError, match="recovery required"):
            await api.get_document_markdown_content("legacy")
        with pytest.raises(RuntimeError, match="recovery required"):
            await api.index._clear_document_needs_reindex("legacy")

    # 关闭再打开数据库，模拟进程重启；索引入口必须先恢复抽取再消费 chunks。
    async with aiosqlite.connect(db_path) as db:
        assert await run_migrations(db) == []
        store = SQLiteSourceDocumentStore(db)
        manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path)
        manager._extract_artifact = _async(extraction)
        vectors = InMemoryVectorStore()

        async def embed(texts):
            assert texts == [NEW_TEXT]
            return [[1.0, 0.0]]

        api = KnowledgeRepositoryApi(
            source_store=store, ingest_manager=manager, vector_store=vectors,
            embedding_provider=SimpleNamespace(embed_documents=embed),
        )
        await api.index._index_document_chunks_with_retry("legacy", "default", context="recovery")
        await api.index._clear_document_needs_reindex("legacy")
        doc = await store.get_document("legacy")
        assert not doc.needs_reindex and "processing_pending" not in doc.local_meta
        assert (await store.list_page_chunks("legacy"))[0].markdown_end_char == len(NEW_TEXT)
        assert len(await vectors.search("default", [1.0, 0.0], 5)) == 1


async def test_cancelled_processing_retains_recovery_marker(tmp_path):
    store = InMemorySourceDocumentStore()
    await seed(store, tmp_path)
    manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path)
    manager._extract_artifact = _async(extraction)
    original = store.commit_document_processing

    async def cancel(*args):
        raise asyncio.CancelledError()

    store.commit_document_processing = cancel
    with pytest.raises(asyncio.CancelledError):
        await manager.reextract_document("legacy")
    assert (await store.get_document("legacy")).local_meta["processing_pending"]
    store.commit_document_processing = original
    await asyncio.wait_for(manager.reextract_document("legacy"), 2)
    assert "processing_pending" not in (await store.get_document("legacy")).local_meta


async def test_failed_text_rechunk_recovers_from_original(tmp_path):
    store = InMemorySourceDocumentStore()
    bundle = await seed(store, tmp_path)
    (bundle / "original.pdf").write_text("Original plain text.")
    doc = await store.get_document("legacy")
    doc.content_type = "text/plain"
    await store.update_document(doc)
    manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path)
    original = store.commit_document_processing

    async def fail(*args):
        raise RuntimeError("commit failed")

    store.commit_document_processing = fail
    with pytest.raises(RuntimeError, match="commit failed"):
        await manager.rebuild_document_chunks_from_artifact("legacy")
    assert (await store.get_document("legacy")).local_meta["processing_pending"]
    store.commit_document_processing = original
    await manager.rebuild_document_chunks_from_artifact("legacy")
    assert (await store.list_chunks("legacy"))[0].text == "Original plain text."


async def test_missing_original_never_indexes_or_clears_pending(tmp_path):
    store = InMemorySourceDocumentStore()
    bundle = await seed(store, tmp_path)
    (bundle / "original.pdf").unlink()
    doc = await store.get_document("legacy")
    doc.needs_reindex = True
    doc.local_meta["processing_pending"] = True
    await store.update_document(doc)
    manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path)
    api = KnowledgeRepositoryApi(
        source_store=store, ingest_manager=manager,
        vector_store=InMemoryVectorStore(), embedding_provider=SimpleNamespace(),
    )
    with pytest.raises(FileNotFoundError, match="Original PDF"):
        await api.index._index_document_chunks_with_retry("legacy", "default", context="recovery")
    assert (await store.get_document("legacy")).needs_reindex


async def test_auto_rebuild_waits_for_manual_processing(tmp_path):
    store = InMemorySourceDocumentStore()
    await seed(store, tmp_path)
    manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path)
    manager._extract_artifact = _async(extraction)
    entered, release = asyncio.Event(), asyncio.Event()
    embedding_calls = []

    async def embed(texts):
        embedding_calls.append(texts)
        entered.set()
        await release.wait()
        return [[1.0, 0.0] for _ in texts]

    api = KnowledgeRepositoryApi(
        source_store=store, ingest_manager=manager,
        vector_store=InMemoryVectorStore(),
        embedding_provider=SimpleNamespace(embed_documents=embed),
    )
    scheduled = []

    def notify():
        scheduled.append(asyncio.create_task(api.run_milvus_rebuild_to_completion()))

    api.attach_auto_reindex_scheduler(SimpleNamespace(notify=notify))
    manual = asyncio.create_task(api.reprocess_documents_with_stale_cleaning())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        # 已唤醒自动任务；手动索引尚未结束。子任务不得继承维护锁所有权。
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert scheduled and not scheduled[0].done()
        assert len(embedding_calls) == 1
        release.set()
        result = await asyncio.wait_for(manual, 2)
        await asyncio.wait_for(asyncio.gather(*scheduled), 2)
        assert result["pending_reindex"] == []
        assert not (await store.get_document("legacy")).needs_reindex
        assert len(embedding_calls) == 1  # 自动任务进入后重读待索引集合，已无工作。
    finally:
        release.set()
        for task in [manual, *scheduled]:
            if not task.done():
                task.cancel()
        await asyncio.gather(manual, *scheduled, return_exceptions=True)


async def test_processing_lock_cancelled_waiter_does_not_unlock_owner():
    lock = ProcessingLock()
    entered = asyncio.Event()

    async def wait_for_lock():
        async with lock:
            entered.set()

    async with lock:
        async with lock:
            waiter = asyncio.create_task(wait_for_lock())
            await asyncio.sleep(0)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            assert not entered.is_set()
    await asyncio.wait_for(wait_for_lock(), 1)


async def test_cancelled_file_worker_finishes_before_unlocking():
    lock = ProcessingLock()
    started, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    events = []

    def write_file():
        loop.call_soon_threadsafe(started.set)
        assert release.wait(2)
        events.append("write_finished")

    async def processing():
        async with lock:
            await complete_thread_call(write_file)

    async def retry():
        async with lock:
            events.append("retry")

    task = asyncio.create_task(processing())
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    retry_task = asyncio.create_task(retry())
    try:
        await asyncio.sleep(0)
        assert not task.done() and not retry_task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        await asyncio.wait_for(retry_task, 1)
        assert events == ["write_finished", "retry"]
    finally:
        release.set()
        await asyncio.gather(task, retry_task, return_exceptions=True)


async def test_maintenance_without_vectors_reports_pending_and_retries_only_index(tmp_path):
    store = InMemorySourceDocumentStore()
    await seed(store, tmp_path)
    manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path)
    manager._extract_artifact = _async(extraction)
    api = KnowledgeRepositoryApi(source_store=store, ingest_manager=manager)
    result = await api.reprocess_documents_with_stale_cleaning()
    assert result["pending_reindex"] == ["legacy"]

    def no_more_extraction(*args):
        raise AssertionError("already processed PDF must not be extracted again")

    manager._extract_artifact = _async(no_more_extraction)
    result = await api.reprocess_documents_with_stale_cleaning()
    assert not result["failed"] and result["pending_reindex"] == ["legacy"]


async def test_missing_pdf_reclean_does_not_falsely_advance_version_and_recovers(tmp_path):
    """原 PDF 暂时缺失时降级重洗旧文本：不得虚标为当前 processing_version，文件回来后自动重抽。"""
    import json

    from engine.documents.artifact_provenance import PROCESSING_VERSION, PROVENANCE_FILE

    store = InMemorySourceDocumentStore()
    bundle = await seed(store, tmp_path)
    (bundle / "original.pdf").unlink()
    (bundle / PROVENANCE_FILE).write_text(
        json.dumps(
            {"processing_version": "cleaning-v4", "raw_pages": ["\ufffd" * 30], "footnotes": []}
        ),
        encoding="utf-8",
    )
    doc = await store.get_document("legacy")
    doc.file_path = str(tmp_path / "linked.pdf")  # 尚不存在
    doc.local_meta = {"processing_version": "cleaning-v4"}
    await store.update_document(doc)

    manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path)
    manager._extract_artifact = _async(extraction)
    api = KnowledgeRepositoryApi(source_store=store, ingest_manager=manager)

    await manager.rebuild_document_chunks_from_artifact("legacy")
    after_missing = await store.get_document("legacy")
    assert after_missing.local_meta.get("processing_version") == PROCESSING_VERSION
    assert json.loads((bundle / PROVENANCE_FILE).read_text(encoding="utf-8"))[
        "processing_version"
    ] == "cleaning-v4"

    # 文件仍缺失：清掉 needs_reindex 后启动扫描不会空转死循环。
    after_missing.needs_reindex = False
    await store.update_document(after_missing)
    assert await api.mark_stale_processing_documents_needs_reindex() == 0

    # 原 PDF 放回路径：启动扫描按 provenance 自动识别并触发真正重抽取。
    (tmp_path / "linked.pdf").write_bytes(b"%PDF-1.4 restored")
    assert await api.mark_stale_processing_documents_needs_reindex() == 1
    # 走后台重建队列实际走的入口（直接调 manager 会绕过「要不要重做」的判断）。
    await api.index._ensure_document_chunks_current("legacy")
    restored = await store.get_document("legacy")
    assert restored.local_meta.get("processing_version") == PROCESSING_VERSION
    assert json.loads((bundle / PROVENANCE_FILE).read_text(encoding="utf-8"))[
        "processing_version"
    ] == PROCESSING_VERSION
    assert (await store.list_chunks("legacy"))[0].text == NEW_TEXT


async def test_stale_provenance_self_heals_previously_false_upgraded_pdf(tmp_path):
    """历史已被假升级标成 cleaning-v6 但 provenance 仍是 v4 的文档：原 PDF 恢复后自动自愈。"""
    import json

    from engine.documents.artifact_provenance import PROCESSING_VERSION, PROVENANCE_FILE

    store = InMemorySourceDocumentStore()
    bundle = await seed(store, tmp_path)
    (bundle / "original.pdf").unlink()
    (bundle / PROVENANCE_FILE).write_text(
        json.dumps(
            {"processing_version": "cleaning-v4", "raw_pages": ["\ufffd" * 30], "footnotes": []}
        ),
        encoding="utf-8",
    )
    doc = await store.get_document("legacy")
    doc.file_path = str(tmp_path / "restored.pdf")
    doc.needs_reindex = False
    doc.local_meta = {"processing_version": PROCESSING_VERSION}  # 历史假升级现场
    await store.update_document(doc)

    manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path)
    manager._extract_artifact = _async(extraction)
    api = KnowledgeRepositoryApi(source_store=store, ingest_manager=manager)

    # 原 PDF 未放回前不误标。
    assert await api.mark_stale_processing_documents_needs_reindex() == 0

    # 原 PDF 放回后：立即标进待重抽队列，重建时走真正 PDF 抽取并覆写 provenance。
    (tmp_path / "restored.pdf").write_bytes(b"%PDF-1.4 restored")
    assert await api.mark_stale_processing_documents_needs_reindex() == 1
    # 走后台重建队列实际走的入口（直接调 manager 会绕过「要不要重做」的判断）。
    await api.index._ensure_document_chunks_current("legacy")
    assert (await store.list_chunks("legacy"))[0].text == NEW_TEXT
    assert json.loads((bundle / PROVENANCE_FILE).read_text(encoding="utf-8"))[
        "processing_version"
    ] == PROCESSING_VERSION


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_reextraction_refreshes_scan_facts_and_keeps_user_fields(tmp_path, backend):
    """重抽后扫描页、是否有字等结论必须更新：旧值不改的话，扫描件永远排不进后台 OCR。"""
    async with aiosqlite.connect(tmp_path / "db") as db:
        await run_migrations(db)
        store = InMemorySourceDocumentStore() if backend == "memory" else (
            SQLiteSourceDocumentStore(db))
        await seed(store, tmp_path)
        manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path)

        def scanned(*_args):
            return MarkdownArtifact("", [PageSpan(1, 0, 0)], raw_pages=[""], scanned_pages=[1])

        manager._extract_artifact = _async(scanned)
        await manager.reextract_document("legacy")
        meta = (await store.get_document("legacy")).local_meta
        assert meta["scanned_pages"] == [1] and meta["ocr_pages"] == []
        assert meta["text_empty"] is True and meta["page_count"] == 1
        assert meta["user_note"] == "keep"

        manager._extract_artifact = _async(extraction)
        await manager.reextract_document("legacy")
        meta = (await store.get_document("legacy")).local_meta
        assert meta["scanned_pages"] == [] and meta["text_empty"] is False
