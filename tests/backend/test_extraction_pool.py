"""解析放进子进程、上传在锁外解析（P38 I2）。"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import textwrap
import time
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


def _alive(pid: int) -> bool:
    """进程是否还在（Linux 上把僵尸进程也算作已结束）。"""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as stat:
            return stat.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):  # 打开或读取时进程已经不在了
        return False


def _wait_until_gone(pids: list[int], timeout: float = 15.0) -> list[int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        alive = [pid for pid in pids if _alive(pid)]
        if not alive:
            return []
        time.sleep(0.1)
    return [pid for pid in pids if _alive(pid)]


async def test_shutdown_ends_worker_processes_and_the_next_call_gets_a_new_pool() -> None:
    """teardown 调 shutdown()：子进程（含正在解析的）全部结束；之后照常可用（P55）。"""
    busy = asyncio.ensure_future(extraction_pool.run_in_subprocess(time.sleep, 60))
    for _ in range(400):
        pool = extraction_pool._pool
        if pool is not None and pool._processes:
            break
        await asyncio.sleep(0.05)
    assert pool is not None
    processes = list(pool._processes.values())
    assert processes
    extraction_pool.shutdown()
    assert extraction_pool._pool is None
    assert extraction_pool._still_running(processes, 0) == []
    if sys.platform.startswith("linux"):
        assert _wait_until_gone([process.pid for process in processes if process.pid]) == []
    with pytest.raises((BrokenProcessPool, asyncio.CancelledError)):
        await asyncio.wait_for(busy, 10)
    assert await extraction_pool.run_in_subprocess(os.getpid) != os.getpid()
    extraction_pool.shutdown()
    extraction_pool.shutdown()  # 没有进程池时什么也不做


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_workers_exit_when_the_backend_is_killed(tmp_path: Path) -> None:
    """后端被直接结束（不跑 teardown 与 atexit）时，忙着的子进程也随之退出（P55）。"""
    script = tmp_path / "backend.py"
    script.write_text(
        textwrap.dedent(
            """
            import asyncio, os, sys, time
            from kacore.managers import extraction_pool

            async def main():
                asyncio.ensure_future(extraction_pool.run_in_subprocess(time.sleep, 60))
                while not extraction_pool._pool or not extraction_pool._pool._processes:
                    await asyncio.sleep(0.05)
                print(*extraction_pool._pool._processes, flush=True)
                await asyncio.sleep(1)  # 子进程已跑起来（看门线程已开）
                os._exit(0)

            if __name__ == "__main__":  # spawn 的子进程会以 __mp_main__ 重新导入本脚本
                asyncio.run(main())
            """
        ),
        encoding="utf-8",
    )
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(root)}
    result = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, env=env, timeout=60
    )
    assert result.returncode == 0, result.stderr
    pids = [int(pid) for pid in result.stdout.split()]
    assert pids
    assert _wait_until_gone(pids) == []


def test_worker_count_leaves_a_core_and_respects_configured_limit(monkeypatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 20)
    assert extraction_pool.worker_count() == 3
    assert extraction_pool.worker_count(6) == 6
    assert extraction_pool.worker_count(1) == 1
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    assert extraction_pool.worker_count(6) == 3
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


async def test_upload_embeds_outside_processing_lock(tmp_path: Path) -> None:
    """上传算向量时不持全局处理锁，写向量库与状态更新才取锁（P38 I3）。"""
    from types import SimpleNamespace

    from kacore.api import KnowledgeRepositoryApi
    from kacore.repository.vector_store.memory import InMemoryVectorStore

    store = InMemorySourceDocumentStore()
    manager = IngestManager(
        source_store=store, config=SourceStoreConfig(), data_dir=tmp_path / "data"
    )
    pdf = _pdf(tmp_path / "paper.pdf")
    vectors = InMemoryVectorStore()
    embed_started, release_embed = asyncio.Event(), asyncio.Event()
    embed_saw_locked: list[bool] = []

    async def embed(texts: list[str]) -> list[list[float]]:
        embed_saw_locked.append(api._processing_lock.locked())
        embed_started.set()
        await release_embed.wait()
        return [[1.0, 0.0] for _ in texts]

    api = KnowledgeRepositoryApi(
        source_store=store,
        ingest_manager=manager,
        config=SimpleNamespace(  # type: ignore[arg-type]
            get_vector_db_config=lambda: SimpleNamespace(backend="milvus", auto_index_enabled=True)
        ),
        vector_store=vectors,
        embedding_provider=SimpleNamespace(embed_documents=embed),  # type: ignore[arg-type]
        index_compatibility=SimpleNamespace(is_milvus_compatible=lambda _fp: True),  # type: ignore[arg-type]
        embedding_fingerprint="fp",
    )

    upload = asyncio.create_task(api.register_document(
        title="paper.pdf",
        file_path=str(pdf),
        content_type="application/pdf",
        size_bytes=pdf.stat().st_size,
        content_hash="h",
        collection="default",
    ))
    await asyncio.wait_for(embed_started.wait(), 10)
    assert embed_saw_locked == [False]

    # 算向量期间，其它任务可以立即拿到处理锁；且写向量库会等该锁释放后才执行。
    async with api._processing_lock:
        release_embed.set()
        await asyncio.sleep(0.05)
        assert await vectors.search("default", [1.0, 0.0], 5) == []

    doc_id = await asyncio.wait_for(upload, 10)
    doc = await store.get_document(doc_id)
    assert doc is not None and not doc.needs_reindex
    assert len(await vectors.search("default", [1.0, 0.0], 5)) >= 1


async def test_upload_skips_stale_vectors_if_document_deleted_during_embedding(
    tmp_path: Path,
) -> None:
    """锁外算向量期间文档若已被删除，拿锁后不写入孤儿向量与状态。"""
    from types import SimpleNamespace

    from kacore.api import KnowledgeRepositoryApi
    from kacore.repository.vector_store.memory import InMemoryVectorStore

    store = InMemorySourceDocumentStore()
    manager = IngestManager(
        source_store=store, config=SourceStoreConfig(), data_dir=tmp_path / "data"
    )
    pdf = _pdf(tmp_path / "paper.pdf")
    vectors = InMemoryVectorStore()
    embed_started, release_embed = asyncio.Event(), asyncio.Event()

    async def embed(texts: list[str]) -> list[list[float]]:
        embed_started.set()
        await release_embed.wait()
        return [[1.0, 0.0] for _ in texts]

    api = KnowledgeRepositoryApi(
        source_store=store,
        ingest_manager=manager,
        config=SimpleNamespace(  # type: ignore[arg-type]
            get_vector_db_config=lambda: SimpleNamespace(backend="milvus", auto_index_enabled=True)
        ),
        vector_store=vectors,
        embedding_provider=SimpleNamespace(embed_documents=embed),  # type: ignore[arg-type]
        index_compatibility=SimpleNamespace(is_milvus_compatible=lambda _fp: True),  # type: ignore[arg-type]
        embedding_fingerprint="fp",
    )

    upload = asyncio.create_task(api.register_document(
        title="paper.pdf",
        file_path=str(pdf),
        content_type="application/pdf",
        size_bytes=pdf.stat().st_size,
        content_hash="h",
        collection="default",
    ))
    await asyncio.wait_for(embed_started.wait(), 10)
    docs = await store.list_documents()
    assert len(docs) == 1
    doc_id = docs[0].doc_id
    await store.delete_document(doc_id)
    release_embed.set()

    await asyncio.wait_for(upload, 10)
    assert await vectors.search("default", [1.0, 0.0], 5) == []
    assert await store.get_lightrag_index_status(doc_id) is None


async def test_sharded_long_pdf_matches_single_process_extraction(tmp_path: Path) -> None:
    """达到分片页数阈值的长 PDF 经子进程池按页并行抽取，结果与单进程一致（P38 I4）。"""
    from kacore.managers.ingest_manager import SHARD_MIN_PAGES

    pdf = tmp_path / "long_paper.pdf"
    doc = fitz.open()
    for page_idx in range(SHARD_MIN_PAGES + 6):
        page = doc.new_page()
        page.insert_text((72, 42), "Journal Header", fontsize=9)
        if page_idx % 10 == 0:
            page.insert_text((72, 76), f"{page_idx // 10 + 1} Section Title", fontsize=16)
        page.insert_text(
            (72, 120),
            f"Paragraph on page {page_idx + 1} describing experimental observations.",
            fontsize=11,
        )
    doc.save(pdf)
    doc.close()

    store = InMemorySourceDocumentStore()
    manager = IngestManager(
        source_store=store, config=SourceStoreConfig(), data_dir=tmp_path / "data"
    )
    sharded = await manager._extract_artifact(pdf, "doc-long")
    single = await extraction_pool.run_in_subprocess(extract_artifact, pdf, "doc-long")
    assert sharded == single


def test_short_pdf_skips_sharding(tmp_path: Path) -> None:
    """低于页数阈值的短 PDF 一步返回完整制品，不拆成 _PdfShardPlan（P38 I4）。"""
    from kacore.managers.ingest_manager import (
        SHARD_MIN_PAGES,
        _extract_or_plan_artifact,
        _PdfShardPlan,
    )
    from kacore.managers.markdown_extractor import MarkdownArtifact

    short_pdf = _pdf(tmp_path / "short.pdf")
    short_result = _extract_or_plan_artifact(short_pdf, "doc-short", SHARD_MIN_PAGES)
    assert isinstance(short_result, MarkdownArtifact)

    long_pdf = tmp_path / "long.pdf"
    doc = fitz.open()
    for i in range(SHARD_MIN_PAGES):
        page = doc.new_page()
        page.insert_text((72, 72), f"Page {i + 1} content.", fontsize=11)
    doc.save(long_pdf)
    doc.close()

    plan_result = _extract_or_plan_artifact(long_pdf, "doc-long", SHARD_MIN_PAGES)
    assert isinstance(plan_result, _PdfShardPlan)
    assert plan_result.page_count == SHARD_MIN_PAGES


async def test_subprocess_pool_rebuilds_when_max_workers_changes() -> None:
    """调整并发上限后，进程池自动切换为新进程数且不影响子进程执行（P38 I5）。"""
    pid_a = await extraction_pool.run_in_subprocess(os.getpid, max_workers=2)
    assert pid_a != os.getpid()
    assert extraction_pool._pool_workers == extraction_pool.worker_count(2)
    pid_b = await extraction_pool.run_in_subprocess(os.getpid, max_workers=3)
    assert pid_b != os.getpid()
    assert extraction_pool._pool_workers == extraction_pool.worker_count(3)


async def test_import_concurrency_setting_updates_manager_live(tmp_path: Path) -> None:
    """修改 flow.import.max_concurrency 无需重启，热更新 IngestManager（P38 I5）。"""
    from kacore.api import KnowledgeRepositoryApi
    from kacore.config import Config
    from kacore.providers.registry import ProviderRegistry
    from kacore.settings.store import SettingsStore

    settings = SettingsStore.in_memory()
    config = Config(settings.to_config_raw())
    assert config.get_source_store_config().import_concurrency == 3

    store = InMemorySourceDocumentStore()
    manager = IngestManager(
        source_store=store,
        config=config.get_source_store_config(),
        data_dir=tmp_path / "data",
    )
    api = KnowledgeRepositoryApi(
        source_store=store,
        ingest_manager=manager,
        config=config,
        settings_store=settings,
        provider_registry=ProviderRegistry(settings),
    )

    result = await api.update_setting("flow.import.max_concurrency", 6)
    assert result["consequence"] == "none"
    assert not result["restart_required"]
    assert result["value"] == 6
    assert config.get_source_store_config().import_concurrency == 6
    assert manager._config.import_concurrency == 6
