"""装饰器风格的缓存 Embedding 计算实现。

使用 SQLite 对任何 EmbeddingProvider 进行包装，把计算出的 Vector 存进数据库，
再次遇到相同哈希的文本时 0 网耗、0 算力开销召回。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os

import aiosqlite

from engine.repository.embedding.base import EmbeddingProvider
from engine.repository.embedding.validation import validate_vectors
from engine.repository.embedding.vector_codec import decode_vector, encode_vector

logger = logging.getLogger("CachedEmbeddingProvider")

# 旧格式（JSON 文本）转二进制时每批的行数：一批一个事务，批间让出给正常写入。
_CONVERT_BATCH = 500


class CachedEmbeddingProvider(EmbeddingProvider):
    """保留历史 key/schema 的 SQLite 缓存；实测维度就绪后读取，整批校验后写入。"""

    def __init__(
        self,
        inner: EmbeddingProvider,
        db_path: str = "./data/embedding_cache.db",
        namespace: str = "default",
        max_bytes: int = 0,
    ) -> None:
        self._inner = inner
        self._db_path = db_path
        self._namespace = namespace
        # 缓存内容上限（向量编码的字节数近似），0 = 不限。
        self._max_bytes = max(0, int(max_bytes))
        self._initialized = False
        self._batch_lock = asyncio.Lock()
        self._inflight: dict[str, asyncio.Event] = {}

    async def _lazy_init_db(self) -> None:
        """异步延迟初始化缓存数据库及表。"""
        if self._initialized:
            return

        # 确保数据目录存在
        db_dir = os.path.dirname(self._db_path)
        if db_dir and not os.path.exists(db_dir):
            os.makedirs(db_dir, exist_ok=True)

        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS embedding_cache (
                    content_hash TEXT PRIMARY KEY,
                    vector TEXT NOT NULL
                )
                """
            )
            await db.commit()

        self._initialized = True
        logger.info(f"Initialized SQLite embedding cache at {self._db_path}")

    def _current_namespace(self) -> str:
        """静态 namespace + 被包装 provider 的运行时身份（若有）。

        local/external 的 `identity` 为空，namespace 与引入该机制前逐字节一致，既有缓存继续命中。
        声明了身份的 provider（如 provider ID / 模型 / 实测维度）任一变化即换一套 key，
        不会把旧模型的向量当成新模型的命中。每次现读：实测维度在首次嵌入后才确定。
        """
        identity = getattr(self._inner, "identity", None)
        if not identity:
            return self._namespace
        canonical = json.dumps(identity, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        return f"{self._namespace}\0{canonical}"

    @staticmethod
    def _hash(namespace: str, text: str) -> str:
        import hashlib

        return hashlib.sha256(f"{namespace}\0{text}".encode()).hexdigest()

    @property
    def identity(self) -> dict[str, str]:
        """透传被包装 provider 的身份：组合根拿到的是本装饰器，指纹要用里层的身份。"""
        return getattr(self._inner, "identity", None) or {}

    async def embed_query(self, text: str) -> list[float]:
        # 查询通常不缓存（因为高频提问且变动大，防止缓存无限膨胀），直接穿透
        return await self._inner.embed_query(text)

    async def embed_queries(self, texts: list[str]) -> list[list[float]]:
        # 与 embed_query 一样不进磁盘缓存。
        return await self._inner.embed_queries(texts)

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        # 仅在初始化、认领未命中 hash 与读写 SQLite 缓存时持锁；
        # 不同文本的内层请求在锁外并发执行（P38）。
        done = asyncio.Event()
        claimed: set[str] = set()
        while True:
            async with self._batch_lock:
                await self._ensure_dimension(texts[0])
                await self._lazy_init_db()
                namespace = self._current_namespace()
                dimension = self._inner.get_dimension()
                hashes = [self._hash(namespace, text) for text in texts]
                hits = await self._read_cache(hashes, dimension)
                missing = [index for index, key in enumerate(hashes) if key not in hits]
                if not missing:
                    return [hits[key] for key in hashes]
                waiting = {
                    self._inflight[hashes[index]]
                    for index in missing
                    if hashes[index] in self._inflight
                }
                if not waiting:
                    claimed = {hashes[index] for index in missing}
                    for key in claimed:
                        self._inflight[key] = done
                    break
            await asyncio.gather(*(ev.wait() for ev in waiting))

        try:
            logger.info("Embedding cache miss: %d texts", len(missing))
            calculated = await self._inner.embed_documents([texts[index] for index in missing])
            async with self._batch_lock:
                return await self._merge_and_write_cache(
                    texts, hashes, hits, missing, calculated, namespace, dimension
                )
        finally:
            for key in claimed:
                if self._inflight.get(key) is done:
                    self._inflight.pop(key, None)
            done.set()

    async def _ensure_dimension(self, probe_text: str) -> None:
        """external 的映射维度未经验证；未声明维度的 provider 也先走真实探针。"""
        verified = getattr(self._inner, "dimension_verified", True)
        try:
            dimension = self._inner.get_dimension()
        except RuntimeError:
            dimension = 0
        if not verified or dimension <= 0:
            vector = await self._inner.embed_query(probe_text)
            validate_vectors([vector], 1, self._inner.get_dimension())

    async def _read_cache(self, hashes: list[str], dimension: int) -> dict[str, list[float]]:
        """损坏/过期记录按 miss 处理，不让单条坏缓存阻断整批。"""
        hits: dict[str, list[float]] = {}
        async with aiosqlite.connect(self._db_path) as db:
            # 保持旧表结构；分批读取兼容 SQLite 的参数数量上限。
            for start in range(0, len(hashes), 900):
                batch = hashes[start:start + 900]
                placeholders = ",".join("?" for _ in batch)
                sql = (
                    "SELECT content_hash, vector FROM embedding_cache "
                    f"WHERE content_hash IN ({placeholders})"
                )
                async with db.execute(sql, batch) as cursor:
                    async for key, encoded in cursor:
                        try:
                            vector = decode_vector(encoded)
                            hits[key] = validate_vectors([vector], 1, dimension)[0]
                        except (TypeError, ValueError):
                            continue
        return hits

    async def _merge_and_write_cache(
        self,
        texts: list[str],
        hashes: list[str],
        hits: dict[str, list[float]],
        missing: list[int],
        calculated: list[list[float]],
        namespace: str,
        dimension: int,
    ) -> list[list[float]]:
        current_dim = self._inner.get_dimension()
        calculated = validate_vectors(calculated, len(missing), current_dim)
        current_namespace = self._current_namespace()
        if current_dim != dimension or current_namespace != namespace:
            # 本地模型可能在第一次 encode 后修正估计；旧命中不能混入新身份的批次。
            if hits:
                calculated = await self._inner.embed_documents(texts)
                missing = list(range(len(texts)))
                current_dim = self._inner.get_dimension()
                calculated = validate_vectors(calculated, len(texts), current_dim)
            hashes = [self._hash(self._current_namespace(), text) for text in texts]
            hits = {}

        resolved = {hashes[index]: vector for index, vector in zip(missing, calculated)}
        # 按位置合并，重复文本也保持数量；整个批次通过后才持久化。
        fresh = dict(zip(missing, calculated))
        result = [fresh[index] if index in fresh else hits[key]
                  for index, key in enumerate(hashes)]
        validate_vectors(result, len(texts), current_dim)
        await self._write_cache(resolved)
        return result

    async def _write_cache(self, vectors: dict[str, list[float]]) -> None:
        """单事务回填，网络/校验失败时不修改任何缓存记录。"""
        async with aiosqlite.connect(self._db_path) as db:
            await db.executemany(
                "INSERT OR REPLACE INTO embedding_cache (content_hash, vector) VALUES (?, ?)",
                [(key, encode_vector(vector)) for key, vector in vectors.items()],
            )
            await db.commit()
            if self._max_bytes:
                await self._prune(db)

    async def convert_legacy_rows(self) -> int:
        """把旧格式（JSON 文本）的缓存行改写成二进制，全部转完后 VACUUM 一次；返回转换行数。

        读出值与转换前逐位相同（见 `vector_codec`）；无法解析的旧行本来就按未命中处理，直接删掉。
        改写保留 rowid，`_prune` 的淘汰顺序不变。每批持 `_batch_lock`、一批一个事务，
        正常的嵌入写入只需等一批。缓存文件不存在时什么都不做（不创建空库）。
        """
        if not os.path.exists(self._db_path):
            return 0
        converted = 0
        while True:
            async with self._batch_lock:
                done = await self._convert_batch()
            if done < 0:
                break
            converted += done
            await asyncio.sleep(0)
        if converted:
            async with self._batch_lock, aiosqlite.connect(self._db_path) as db:
                await db.execute("VACUUM")
            logger.info("Embedding cache: %d rows converted to binary, file compacted", converted)
        return converted

    async def _convert_batch(self) -> int:
        """转换一批旧行；没有旧行时返回 -1。"""
        async with aiosqlite.connect(self._db_path) as db:
            async with db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'embedding_cache'"
            ) as cursor:
                if await cursor.fetchone() is None:
                    return -1
            async with db.execute(
                "SELECT rowid, vector FROM embedding_cache WHERE typeof(vector) = 'text' LIMIT ?",
                (_CONVERT_BATCH,),
            ) as cursor:
                rows = await cursor.fetchall()
            if not rows:
                return -1
            updates: list[tuple[bytes, int]] = []
            broken: list[tuple[int]] = []
            for rowid, encoded in rows:
                try:
                    updates.append((encode_vector(decode_vector(encoded)), rowid))
                except (TypeError, ValueError, OverflowError):
                    broken.append((rowid,))
            await db.executemany("UPDATE embedding_cache SET vector = ? WHERE rowid = ?", updates)
            await db.executemany("DELETE FROM embedding_cache WHERE rowid = ?", broken)
            await db.commit()
        return len(rows)

    async def _prune(self, db: aiosqlite.Connection) -> None:
        """超出上限时按 rowid（写入顺序，重写会刷新）淘汰最旧条目，降到上限的 90%。

        只删记录不 VACUUM：文件空间由 SQLite 复用，避免每批写入都整库重写。
        """
        async with db.execute(
            "SELECT COALESCE(SUM(LENGTH(vector) + LENGTH(content_hash)), 0), COUNT(*) "
            "FROM embedding_cache"
        ) as cursor:
            row = await cursor.fetchone()
        total, count = (int(row[0]), int(row[1])) if row else (0, 0)
        if total <= self._max_bytes or count == 0:
            return
        target = int(self._max_bytes * 0.9)
        average = max(1, total // count)
        evict = min(count, (total - target) // average + 1)
        await db.execute(
            "DELETE FROM embedding_cache WHERE rowid IN "
            "(SELECT rowid FROM embedding_cache ORDER BY rowid ASC LIMIT ?)",
            (evict,),
        )
        await db.commit()
        logger.info(
            "Embedding cache pruned %d oldest entries (cap %d bytes)", evict, self._max_bytes
        )

    def unload(self) -> None:
        """透传卸载给被包装的 provider。

        必须透传：组合根注入给上层的是本装饰器实例，不透传的话「卸载模型」会静默失效
        （向量缓存是磁盘 SQLite，与显存无关，这里无需清理）。
        """
        self._inner.unload()

    @property
    def runtime_status(self) -> dict:
        """透传被包装 provider 的运行态——真正持有模型的是它，不是缓存层。"""
        return self._inner.runtime_status

    def get_dimension(self) -> int:
        return self._inner.get_dimension()


__all__ = ["CachedEmbeddingProvider"]
