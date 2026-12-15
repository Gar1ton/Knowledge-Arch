"""HNSW 检索用上配置的 ef：Milvus Lite 3.1.1 漏传 efSearch，faiss 一直用默认 16（P37）。"""
from __future__ import annotations

import importlib.util
import random
from pathlib import Path
from types import SimpleNamespace

import pytest

from kacore.domain.models import DocumentChunk
from kacore.repository.vector_store import milvus_lite_compat as compat
from kacore.repository.vector_store.milvus_lite import MilvusIndexSpec, MilvusLiteVectorStore

_REAL_MILVUS = all(importlib.util.find_spec(name) is not None
                   for name in ("pymilvus", "milvus_lite", "faiss"))


class _Params:
    def __init__(self, **kwargs) -> None:
        self.efSearch = kwargs.get("efSearch", 16)


def test_proxy_fills_missing_ef_and_keeps_an_explicit_one(monkeypatch) -> None:
    monkeypatch.setitem(compat._configured, "ef", 99)
    proxy = compat._FaissPassingEf(SimpleNamespace(SearchParametersHNSW=_Params, other=7))
    assert proxy.other == 7  # 其余属性原样转发
    assert proxy.SearchParametersHNSW(sel="s").efSearch == 99
    assert proxy.SearchParametersHNSW(sel="s", efSearch=5).efSearch == 5  # 上游自己传了：不插手


@pytest.mark.skipif(not _REAL_MILVUS, reason="需要 Milvus Lite + faiss 集成依赖")
def test_install_is_idempotent_and_keeps_the_latest_ef() -> None:
    from milvus_lite.index import faiss_hnsw, faiss_hnsw_sq

    compat.use_hnsw_ef_search(80)
    proxy = faiss_hnsw.faiss
    compat.use_hnsw_ef_search(256)
    assert faiss_hnsw.faiss is proxy  # 不会一层套一层
    assert isinstance(faiss_hnsw_sq.faiss, compat._FaissPassingEf)
    assert proxy.SearchParametersHNSW().efSearch == 256


@pytest.mark.skipif(not _REAL_MILVUS, reason="需要 Milvus Lite + faiss 集成依赖")
@pytest.mark.parametrize("filtered", [False, True])
async def test_hnsw_search_hands_the_configured_ef_to_faiss(
    tmp_path: Path, monkeypatch, filtered: bool,
) -> None:
    import faiss

    passed: list[int] = []
    original = faiss.SearchParametersHNSW

    def recording(*args, **kwargs):
        params = original(*args, **kwargs)
        passed.append(params.efSearch)
        return params

    monkeypatch.setattr(faiss, "SearchParametersHNSW", recording)
    rng = random.Random(5)
    chunks = [DocumentChunk(f"c{i}", f"d{i % 10}", 0, "", f"h{i}") for i in range(60)]
    vectors = [[rng.uniform(-1.0, 1.0) for _ in range(8)] for _ in chunks]
    path = str(tmp_path / "v.db")
    spec = MilvusIndexSpec(hnsw_ef_search=123)
    writer = MilvusLiteVectorStore(path, dim=8, index=spec)
    try:
        await writer.upsert_chunks(chunks, vectors)
    finally:
        await writer.close()  # 刷盘成分段、建 HNSW；还在内存表里的行走暴力检索，测不到索引
    passed.clear()
    store = MilvusLiteVectorStore(path, dim=8, index=spec)
    allowed = {"d0", "d3"}
    try:
        scope = frozenset(allowed) if filtered else None
        results = await store.search("", vectors[0], 5, allowed_doc_ids=scope)
        assert results[0][0] == "c0"
        if filtered:
            assert {cid for cid, _ in results} <= {
                c.chunk_id for c in chunks if c.doc_id in allowed
            }
    finally:
        await store.close()
    # 改动前这里是 [16]：Milvus Lite 不传检索参数，faiss 用参数对象的默认值。
    assert passed and set(passed) == {123}
