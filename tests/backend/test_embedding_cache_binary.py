"""向量缓存的二进制存储：读出与写入逐位相同、旧 JSON 行可读、后台转换（P36 P2）。"""
from __future__ import annotations

import json
import random
import sqlite3
import struct
from pathlib import Path

import pytest

from engine.search.embedding.base import EmbeddingProvider
from engine.search.embedding.cached import CachedEmbeddingProvider
from engine.search.embedding.vector_codec import decode_vector, encode_vector


def _float32_values(rng: random.Random, n: int) -> list[float]:
    """模型输出的典型形态：float32 值以 Python float 给出。"""
    return [struct.unpack("<f", struct.pack("<f", rng.uniform(-0.2, 0.2)))[0] for _ in range(n)]


class _Inner(EmbeddingProvider):
    def __init__(self, vectors: dict[str, list[float]]) -> None:
        self._vectors = vectors
        self.calls = 0

    async def embed_query(self, text: str) -> list[float]:
        return self._vectors[text]

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [self._vectors[t] for t in texts]

    def get_dimension(self) -> int:
        return len(next(iter(self._vectors.values())))


# ── Codec ───────────────────────────────────────────────────────

def test_float32_values_round_trip_bit_exact_in_a_quarter_of_the_json_size() -> None:
    vector = _float32_values(random.Random(1), 2048)
    encoded = encode_vector(vector)
    assert encoded[:1] == b"f"
    assert len(encoded) == 1 + 4 * 2048
    assert len(encoded) * 4 < len(json.dumps(vector))
    decoded = decode_vector(encoded)
    assert [struct.pack("<d", v) for v in decoded] == [struct.pack("<d", v) for v in vector]


@pytest.mark.parametrize("vector", [
    [0.1, 0.2, 0.3],          # 不是 float32 值
    [1e-50, 1.0],             # float32 下溢
    [1e300, -1.0],            # float32 上溢
])
def test_values_float32_cannot_hold_are_stored_as_float64(vector: list[float]) -> None:
    encoded = encode_vector(vector)
    assert encoded[:1] == b"d"
    assert decode_vector(encoded) == vector


def test_negative_zero_keeps_its_sign() -> None:
    decoded = decode_vector(encode_vector([-0.0, 0.5]))
    assert struct.pack("<f", decoded[0]) == struct.pack("<f", -0.0)


def test_legacy_json_text_still_decodes() -> None:
    vector = _float32_values(random.Random(2), 8)
    assert decode_vector(json.dumps(vector)) == vector


@pytest.mark.parametrize("bad", [b"", b"x\x00\x00\x00\x00", b"f\x00\x00\x00", "{}", 3])
def test_malformed_values_raise_value_error(bad) -> None:
    with pytest.raises(ValueError):
        decode_vector(bad)


# ── Cache ───────────────────────────────────────────────────────

async def test_cache_writes_binary_and_returns_the_same_values(tmp_path: Path) -> None:
    rng = random.Random(3)
    vectors = {t: _float32_values(rng, 16) for t in ("a", "b")}
    inner = _Inner(vectors)
    db_path = str(tmp_path / "cache.db")
    cache = CachedEmbeddingProvider(inner, db_path=db_path)
    first = await cache.embed_documents(["a", "b"])
    second = await cache.embed_documents(["a", "b"])
    assert inner.calls == 1
    assert first == second == [vectors["a"], vectors["b"]]
    types = {row[0] for row in sqlite3.connect(db_path).execute(
        "SELECT typeof(vector) FROM embedding_cache")}
    assert types == {"blob"}


def _legacy_cache(tmp_path: Path, cache: CachedEmbeddingProvider, vectors: dict) -> str:
    """按旧格式（JSON 文本）预先写好缓存行，key 与 CachedEmbeddingProvider 的算法一致。"""
    db_path = str(tmp_path / "cache.db")
    db = sqlite3.connect(db_path)
    db.execute("CREATE TABLE embedding_cache (content_hash TEXT PRIMARY KEY, vector TEXT NOT NULL)")
    namespace = cache._current_namespace()
    db.executemany(
        "INSERT INTO embedding_cache VALUES (?, ?)",
        [(cache._hash(namespace, t), json.dumps(v)) for t, v in vectors.items()],
    )
    db.commit()
    db.close()
    return db_path


async def test_legacy_rows_hit_and_convert_without_changing_values(tmp_path: Path) -> None:
    rng = random.Random(4)
    vectors = {f"t{i}": _float32_values(rng, 32) for i in range(1203)}
    vectors["odd"] = [0.1] * 32  # 不是 float32 值：转成 float64
    inner = _Inner(vectors)
    db_path = str(tmp_path / "cache.db")
    cache = CachedEmbeddingProvider(inner, db_path=db_path)
    _legacy_cache(tmp_path, cache, vectors)
    db = sqlite3.connect(db_path)
    db.execute("INSERT INTO embedding_cache VALUES ('broken', 'not json')")
    db.commit()
    order_before = [r[0] for r in db.execute(
        "SELECT content_hash FROM embedding_cache ORDER BY rowid")]
    size_before = Path(db_path).stat().st_size

    texts = list(vectors)
    before = await cache.embed_documents(texts)  # 旧行照常命中
    assert inner.calls == 0
    assert await cache.convert_legacy_rows() == len(vectors) + 1
    after = await cache.embed_documents(texts)
    assert inner.calls == 0
    assert [[struct.pack("<d", v) for v in vec] for vec in after] == [
        [struct.pack("<d", v) for v in vec] for vec in before
    ]
    rows = db.execute("SELECT typeof(vector), count(*) FROM embedding_cache GROUP BY 1").fetchall()
    assert rows == [("blob", len(vectors))]  # 坏行删掉
    order_after = [r[0] for r in db.execute(
        "SELECT content_hash FROM embedding_cache ORDER BY rowid")]
    assert order_after == [h for h in order_before if h != "broken"]  # 淘汰顺序不变
    assert Path(db_path).stat().st_size < size_before / 2  # VACUUM 收回空间
    assert await cache.convert_legacy_rows() == 0  # 只转一次


async def test_convert_without_cache_file_creates_nothing(tmp_path: Path) -> None:
    db_path = tmp_path / "cache.db"
    cache = CachedEmbeddingProvider(_Inner({"a": [1.0]}), db_path=str(db_path))
    assert await cache.convert_legacy_rows() == 0
    assert not db_path.exists()


# ── Composition root ────────────────────────────────────────────

async def test_teardown_stops_the_cache_conversion(tmp_path: Path, monkeypatch) -> None:
    import asyncio

    from engine.app_initializer import AppInitializer
    from engine.settings.store import SettingsStore

    started = asyncio.Event()
    stopped: list[bool] = []

    async def convert(self) -> int:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(True)
        return 0

    monkeypatch.setattr(CachedEmbeddingProvider, "convert_legacy_rows", convert)
    initializer = AppInitializer(SettingsStore.in_memory(), tmp_path)
    initializer.embedding_provider = CachedEmbeddingProvider(
        _Inner({"a": [1.0]}), db_path=str(tmp_path / "cache.db"))
    initializer._embedding_cache_task = asyncio.create_task(
        initializer._convert_embedding_cache())
    await started.wait()
    await initializer.teardown()
    assert stopped == [True]
    assert initializer._embedding_cache_task is None


async def test_conversion_failure_is_only_logged(tmp_path: Path, monkeypatch, caplog) -> None:
    from engine.app_initializer import AppInitializer
    from engine.settings.store import SettingsStore

    async def convert(self) -> int:
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(CachedEmbeddingProvider, "convert_legacy_rows", convert)
    initializer = AppInitializer(SettingsStore.in_memory(), tmp_path)
    initializer.embedding_provider = CachedEmbeddingProvider(
        _Inner({"a": [1.0]}), db_path=str(tmp_path / "cache.db"))
    await initializer._convert_embedding_cache()
    assert "Embedding cache conversion failed" in caplog.text
