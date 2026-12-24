"""Default 与图谱混合 Ask 共用的统一证据召回。"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from engine.common.search_text import fts_match_expression, query_terms
from engine.documents.document_biblio import document_biblio
from engine.domain.citation import source_label
from engine.domain.models import DocumentChunk, DocumentLifecycle
from engine.search.evidence_cache import EmbeddingCacheKey, RetrievalCacheKey
from engine.search.evidence_session import current_evidence_session

if TYPE_CHECKING:
    from engine.search.embedding.base import EmbeddingProvider
    from engine.search.index_compatibility import IndexCompatibilityStore
    from engine.search.reranker.base import Reranker
    from engine.search.vector_store.base import VectorStore
    from engine.settings.config import Config
    from engine.storage.base import SourceDocumentStore


class _LightRAGRegistry(Protocol):
    def has_workspace(self, collection: str) -> bool: ...

    async def query(
        self, collection: str, query: str, *, only_need_context: bool = True
    ) -> dict[str, Any]: ...

logger = logging.getLogger("RetrievalOrchestrator")

# 作用域类型常量（杜绝魔法字面量）。
SCOPE_COLLECTION = "collection"
SCOPE_ITEM = "item"
SCOPE_TAG = "tag"
SCOPE_LIBRARY = "library"
# 单篇文档（按 doc_id，本地与 Zotero 文档通用；item 只认 Zotero 条目）。
SCOPE_DOCUMENT = "document"
# 子作用域（item/tag/document）窄于 collection workspace，禁用 LightRAG 图谱通道以防越界泄漏。
_GRAPH_BLOCKED_SCOPES = frozenset({SCOPE_ITEM, SCOPE_TAG, SCOPE_DOCUMENT})


@dataclass
class RetrievalScope:
    """检索作用域（Zotero item/collection/tag/library 与单篇 document 维度的硬过滤约束）。

    scope_type 为空表示「按 KB collection 检索」（无额外 doc 级硬过滤，沿用原行为）。
    其余类型经 zotero 镜像解析为 allowed_document_ids，在 RRF 前对所有通道强制过滤（review #3）。
    """

    scope_type: str = ""
    scope_key: str = ""
    library_id: str = ""

    @property
    def blocks_graph(self) -> bool:
        """item/tag/document 子作用域窄于 collection，应禁用 LightRAG 图谱通道。"""
        return self.scope_type in _GRAPH_BLOCKED_SCOPES


def build_scope(scope_type: str, scope_key: str, scope_library_id: str) -> RetrievalScope | None:
    """构造检索作用域；scope_type 为空返回 None（无 doc 级硬过滤）。"""
    if not scope_type:
        return None
    return RetrievalScope(
        scope_type=scope_type, scope_key=scope_key, library_id=scope_library_id
    )


@dataclass(frozen=True)
class ChunkSignal:
    """单个候选 chunk 的旁路检索信号（供上层 reranker / pinned 决策使用）。

    rrf_score 为该 chunk 的 RRF 融合累计分；anchor_hit 表示该 chunk 命中了结构锚点
    通道（_search_anchor_sqlite），是 deep thinking 判定 pinned（不被重排截断）的依据。
    """

    rrf_score: float
    anchor_hit: bool


@dataclass
class RetrievalOutcome:
    chunks: list[DocumentChunk]
    engines: list[str] = field(default_factory=list)
    fallback_reason: str | None = None
    # 旁路信号：chunk_id → ChunkSignal。仅对返回的 chunks 填充，不影响 chunks 排序与既有契约。
    per_chunk_signals: dict[str, ChunkSignal] = field(default_factory=dict)

    @property
    def actual_mode(self) -> str:
        if "milvus" in self.engines:
            return "milvus"
        if "sqlite_lexical" in self.engines:
            return "sqlite_lexical"
        return "none"


class RetrievalOrchestrator:
    """Retrieves chunk evidence and explicit LightRAG context."""

    def __init__(
        self,
        *,
        source_store: SourceDocumentStore,
        config: Config,
        vector_store: VectorStore | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        lightrag_registry: _LightRAGRegistry | None = None,
        index_compatibility: IndexCompatibilityStore | None = None,
        embedding_fingerprint: str | None = None,
    ) -> None:
        self._source_store = source_store
        self._config = config
        self._vector_store = vector_store
        self._embedding_provider = embedding_provider
        self._lightrag_registry = lightrag_registry
        self._index_compatibility = index_compatibility
        self._embedding_fingerprint = embedding_fingerprint

    async def retrieve(
        self,
        collection: str,
        query: str,
        top_k: int = 5,
        scope: RetrievalScope | None = None,
    ) -> list[DocumentChunk]:
        """Keep the existing chunk-only public contract."""
        return (await self.retrieve_with_outcome(collection, query, top_k, scope)).chunks

    async def document_labels(self, doc_ids: Iterable[str]) -> dict[str, str]:
        """批量把 doc_id 解析为来源标签：`标题 (作者, 年份; 出处)`，什么都没有时回退 doc_id。

        供 enhanced / deep thinking 合成与审计给每条证据标注来源文档、防跨文档知识串线：
        只有标题时，同名或无意义文件名的文档分不清，模型也看不出证据出自谁、哪年、哪里（P40）。
        DocumentChunk 只带 doc_id，故在调用点经 source_store 解析。
        """
        labels: dict[str, str] = {}
        for doc_id in {d for d in doc_ids if d}:
            doc = await self._source_store.get_document(doc_id)
            title = (doc.title or "") if doc else ""
            biblio = await document_biblio(self._source_store, doc) if doc else {}
            labels[doc_id] = source_label(title, biblio) or doc_id
        return labels

    async def resolve_scope(self, scope: RetrievalScope | None) -> set[str] | None:
        """把作用域解析为 allowed_document_ids（None 表示不施加 doc 级硬过滤）。

        item → 该 item_key 的文档；collection → 含后代集合的全部条目文档；
        tag → 带该标签的条目文档；library → 该库全部文档；document → 该 doc_id 本身。
        均仅取 ACTIVE（排除 detached）。
        """
        if scope is None or not scope.scope_type:
            return None
        store = self._source_store
        if scope.scope_type == SCOPE_DOCUMENT:
            doc = await store.get_document(scope.scope_key)
            active = doc is not None and doc.lifecycle_state == DocumentLifecycle.ACTIVE
            return {scope.scope_key} if active else set()
        lib = scope.library_id or "1"
        if scope.scope_type == SCOPE_LIBRARY:
            docs = await store.list_documents()
            return {
                d.doc_id
                for d in docs
                if d.library_id == lib and d.lifecycle_state == DocumentLifecycle.ACTIVE
            }
        if scope.scope_type == SCOPE_COLLECTION:
            # 统一 collections 树：含后代的全部归属文档（doc 级，天然支持 local + zotero 多归属）。
            docs = await store.list_documents_by_collection_key(scope.scope_key, descendants=True)
            return {d.doc_id for d in docs if d.lifecycle_state == DocumentLifecycle.ACTIVE}
        if scope.scope_type == SCOPE_ITEM:
            item_keys: set[str] = {scope.scope_key}
        elif scope.scope_type == SCOPE_TAG:
            item_keys = set(await store.get_items_with_tag(lib, scope.scope_key))
        else:
            return None
        docs = await store.list_documents()
        return {
            d.doc_id
            for d in docs
            if d.library_id == lib
            and d.zotero_item_key in item_keys
            and d.lifecycle_state == DocumentLifecycle.ACTIVE
        }

    async def retrieve_with_outcome(
        self,
        collection: str,
        query: str,
        top_k: int = 5,
        scope: RetrievalScope | None = None,
        candidate_k: int | None = None,
        reranker: Reranker | None = None,
        *,
        exclude_chunk_ids: frozenset[str] | None = None,
    ) -> RetrievalOutcome:
        """普通调用维持排序；证据会话缓存同键检索并下推发现排除集合。"""
        session = current_evidence_session.get()
        excluded = (exclude_chunk_ids if exclude_chunk_ids is not None
                    else frozenset(session.seen if session else ()))

        async def compute() -> RetrievalOutcome:
            return await self._retrieve_uncached(
                collection,
                query,
                top_k,
                scope,
                candidate_k,
                reranker,
                exclude_chunk_ids=excluded,
            )

        if session is None:
            return await compute()
        key = RetrievalCacheKey(
            query,
            repr((collection, scope)),
            "active",
            excluded,
            max(top_k * 2, candidate_k or 0),
            f"{self._embedding_fingerprint}:{id(reranker)}:{top_k}",
        )
        return await session.cache.retrieval.get_or_compute(key, compute)

    async def _retrieve_uncached(
        self,
        collection: str,
        query: str,
        top_k: int = 5,
        scope: RetrievalScope | None = None,
        candidate_k: int | None = None,
        reranker: Reranker | None = None,
        *,
        exclude_chunk_ids: frozenset[str] = frozenset(),
    ) -> RetrievalOutcome:
        """统一证据召回。

        candidate_k：候选池大小（默认 top_k*2）；> top_k*2 时各引擎宽召回更多候选。
        reranker：非 passthrough 时对融合后的候选池做 cross-encoder 重排再取 top_k
        （宽召回→重排→截断；为 None 或 passthrough 时退回 RRF 名次截断）。
        """
        if top_k <= 0:
            return RetrievalOutcome([])

        # 候选池：至少 top_k*2（保留既有行为）；研究路径可传更大 candidate_k 配合 reranker 宽召回。
        pool_k = max(top_k * 2, candidate_k or 0)

        allowed_doc_ids = await self.resolve_scope(scope)
        if allowed_doc_ids is not None and not allowed_doc_ids:
            return RetrievalOutcome([])  # 作用域内无文档，直接空。

        engines: list[str] = []
        dense_chunks, fallback_reason = await self._search_dense(
            collection, query, pool_k, allowed_doc_ids, exclude_chunk_ids, engines
        )

        anchor_chunks: list[DocumentChunk] = []
        lexical_chunks: list[DocumentChunk] = []
        try:
            anchor_chunks = await self._search_anchor_sqlite(
                collection, query, pool_k, allowed_doc_ids, exclude_chunk_ids
            )
            if anchor_chunks:
                engines.append("sqlite_anchor")
            lexical_chunks = await self._search_lexical_sqlite(
                collection, query, pool_k, allowed_doc_ids, exclude_chunk_ids
            )
            if lexical_chunks:
                engines.append("sqlite_lexical")
        except Exception as exc:
            logger.error("SQLite lexical search failed: %s", exc)

        # 硬过滤契约（review #3）：任何候选 chunk 必须先满足 allowed_doc_ids 才进入 RRF。
        if allowed_doc_ids is not None:
            dense_chunks = [c for c in dense_chunks if c.doc_id in allowed_doc_ids]
            anchor_chunks = [c for c in anchor_chunks if c.doc_id in allowed_doc_ids]
            lexical_chunks = [c for c in lexical_chunks if c.doc_id in allowed_doc_ids]

        rrf_scores: dict[str, tuple[DocumentChunk, float]] = {}
        rrf_k = 60

        def add_rank(chunks: list[DocumentChunk]) -> None:
            for rank, chunk in enumerate(chunks, start=1):
                score = 1.0 / (rrf_k + rank)
                existing = rrf_scores.get(chunk.chunk_id)
                rrf_scores[chunk.chunk_id] = (
                    chunk,
                    score + (existing[1] if existing else 0.0),
                )

        add_rank(dense_chunks)
        add_rank(anchor_chunks)
        add_rank(lexical_chunks)
        anchor_ids = {chunk.chunk_id for chunk in anchor_chunks}
        ordered = sorted(rrf_scores.values(), key=lambda item: item[1], reverse=True)
        # 内容去重：不同 chunk_id 但 content_hash 相同（同段落跨文献 / 分块重叠）只保留最高分项，
        # 避免重复内容冗余上下文、挤占覆盖并误导下游充分性判断。空 hash 不参与去重。
        seen_hashes: set[str] = set()
        deduped: list[tuple[DocumentChunk, float]] = []
        for chunk, score in ordered:
            content_hash = chunk.content_hash
            if content_hash and content_hash in seen_hashes:
                continue
            if content_hash:
                seen_hashes.add(content_hash)
            deduped.append((chunk, score))

        # 重排：有真实 cross-encoder 且候选多于 top_k 时，对候选池二次联合打分再取 top_k；
        # 否则退回 RRF 名次截断（保留既有行为）。candidate_k 已让候选池更宽，重排在此收口。
        candidates = deduped[:pool_k]
        if reranker is not None and not reranker.is_passthrough and len(candidates) > top_k:
            try:
                scored = await reranker.rerank(
                    query, [chunk for chunk, _ in candidates], top_n=top_k
                )
                top_chunks = [sc.chunk for sc in scored]
                engines.append("rerank")
            except Exception as exc:
                logger.warning("Reranker failed, falling back to RRF cut: %s", exc)
                top_chunks = [chunk for chunk, _ in candidates[:top_k]]
        else:
            top_chunks = [chunk for chunk, _ in candidates[:top_k]]

        per_chunk_signals = {
            chunk.chunk_id: ChunkSignal(
                rrf_score=rrf_scores.get(chunk.chunk_id, (chunk, 0.0))[1],
                anchor_hit=chunk.chunk_id in anchor_ids,
            )
            for chunk in top_chunks
        }
        return RetrievalOutcome(
            chunks=top_chunks,
            engines=list(dict.fromkeys(engines)),
            fallback_reason=fallback_reason,
            per_chunk_signals=per_chunk_signals,
        )

    async def retrieve_lightrag_context(
        self, collection: str, query: str, scope: RetrievalScope | None = None
    ) -> str:
        # item/tag/document 子作用域窄于 collection workspace，图谱上下文无法按 doc 硬过滤
        # → 拒绝以防泄漏。
        if scope is not None and scope.blocks_graph:
            raise RuntimeError("LightRAG graph context unavailable for item/tag/document scope")
        if self._lightrag_registry is None:
            raise RuntimeError("LightRAG Core registry is not configured")
        if not self._embedding_fingerprint or not self._index_compatibility:
            raise RuntimeError("LightRAG index compatibility state is unavailable")
        if not self._index_compatibility.is_lightrag_compatible(
            collection, self._embedding_fingerprint
        ):
            raise RuntimeError("LightRAG index is incompatible with the active embedding")
        if not self._lightrag_registry.has_workspace(collection):
            raise RuntimeError("LightRAG workspace has not been built")
        result = await self._lightrag_registry.query(
            collection,
            query,
            only_need_context=True,
        )
        context = str(result.get("context") or "").strip()
        if not context:
            raise RuntimeError("LightRAG returned empty context")
        return context

    async def _resolve_candidate_doc_ids(
        self, db_conn: object, collection: str, allowed_doc_ids: set[str] | None
    ) -> list[str]:
        """决定 SQLite 词法/锚点通道的候选文档集（统一覆盖单集合 / 子树 / 全局）。

        - allowed_doc_ids 非空（scope 已解析子树/item/tag/library）→ 直接用该集合（含后代）。
        - 否则有 collection → 按 primary collection 名取 active 文档（既有 default 行为）。
        - 否则（collection 为空 = 全局）→ 取全部 active 文档。
        """
        if allowed_doc_ids is not None:
            return list(allowed_doc_ids)
        if collection:
            sql = "SELECT doc_id FROM documents WHERE collection = ? AND lifecycle_state = 'active'"
            params: tuple[str, ...] = (collection,)
        else:
            sql = "SELECT doc_id FROM documents WHERE lifecycle_state = 'active'"
            params = ()
        out: list[str] = []
        async with db_conn.execute(sql, params) as cursor:  # type: ignore[attr-defined]
            async for row in cursor:
                out.append(row[0])
        return out

    async def _search_anchor_sqlite(
        self,
        collection: str,
        query: str,
        limit: int,
        allowed_doc_ids: set[str] | None = None,
        exclude_chunk_ids: frozenset[str] = frozenset(),
    ) -> list[DocumentChunk]:
        anchors = self._structural_anchors(query)
        if not anchors:
            return []
        db_conn = getattr(self._source_store, "_db", None)
        if db_conn is None:
            return []

        doc_ids = await self._resolve_candidate_doc_ids(db_conn, collection, allowed_doc_ids)
        if not doc_ids:
            return []

        doc_placeholders = ",".join("?" for _ in doc_ids)
        sql = (
            "SELECT chunk_id, doc_id, ordinal, text, content_hash, metadata FROM chunks "
            f"WHERE doc_id IN ({doc_placeholders}) ORDER BY ordinal ASC"
        )
        matched: list[DocumentChunk] = []
        async with db_conn.execute(sql, doc_ids) as cursor:
            async for row in cursor:
                if row[0] in exclude_chunk_ids:
                    continue
                metadata = _loads_metadata(row[5])
                if self._metadata_matches_anchor(metadata, anchors):
                    matched.append(DocumentChunk(row[0], row[1], row[2], row[3], row[4], metadata))
                    if len(matched) >= limit:
                        break
        return matched

    async def _search_lexical_sqlite(
        self,
        collection: str,
        query: str,
        limit: int,
        allowed_doc_ids: set[str] | None = None,
        exclude_chunk_ids: frozenset[str] = frozenset(),
    ) -> list[DocumentChunk]:
        """关键词通道：FTS5 全文索引按 BM25 取前 limit 条（迁移 028；派生文本见
        `utils/search_text`）。

        查询去停用词后各词 OR 起来；排序、截断都在 SQLite 里做，不把命中行全部拉进 Python。
        候选文档口径同锚点通道（`_resolve_candidate_doc_ids`，detached 不进候选）。
        """
        terms = query_terms(query)
        if not terms:
            return []

        db_conn = getattr(self._source_store, "_db", None)
        if db_conn is None:
            return []

        doc_ids = await self._resolve_candidate_doc_ids(db_conn, collection, allowed_doc_ids)
        if not doc_ids:
            return []

        excluded = sorted(exclude_chunk_ids)
        exclude_sql = (
            f"AND c.chunk_id NOT IN ({','.join('?' for _ in excluded)}) " if excluded else ""
        )
        sql = (
            "SELECT c.chunk_id, c.doc_id, c.ordinal, c.text, c.content_hash, c.metadata "
            "FROM chunks_fts JOIN chunk_search_rows s ON s.row = chunks_fts.rowid "
            "JOIN chunks c ON c.chunk_id = s.chunk_id "
            f"WHERE chunks_fts MATCH ? AND c.doc_id IN ({','.join('?' for _ in doc_ids)}) "
            f"{exclude_sql}ORDER BY bm25(chunks_fts), c.ordinal LIMIT ?"
        )
        params = [fts_match_expression(terms), *doc_ids, *excluded, limit]
        async with db_conn.execute(sql, params) as cursor:
            return [
                DocumentChunk(row[0], row[1], row[2], row[3], row[4], _loads_metadata(row[5]))
                async for row in cursor
            ]

    @staticmethod
    def _structural_anchors(query: str) -> dict[str, set[str]]:
        anchors: dict[str, set[str]] = {
            "section_label": set(),
            "subsection_label": set(),
            "section_path": set(),
            "anchor_label": set(),
        }
        for match in re.finditer(r"(?<![A-Za-z0-9])T\d{1,3}[A-Za-z]?", query, flags=re.I):
            value = match.group(0).upper()
            anchors["section_label"].add(value)
            anchors["anchor_label"].add(value)
        for match in re.finditer(
            r"\b(?:section|sec\.?|chapter|chap\.?)\s+"
            r"(?P<label>\d+(?:\.\d+){0,4}|[A-Z](?:\.\d+){0,4})\b",
            query,
            flags=re.I,
        ):
            value = match.group("label").upper()
            anchors["section_label"].add(value)
            anchors["section_path"].add(value)
        for match in re.finditer(r"第\s*(?P<label>\d+(?:\.\d+){0,4})\s*[章节]", query):
            value = match.group("label")
            anchors["section_label"].add(value)
            anchors["section_path"].add(value)
        for match in re.finditer(
            r"\bappendix\s+(?P<label>[A-Z](?:\.\d+){0,4})\b",
            query,
            flags=re.I,
        ):
            value = match.group("label").upper()
            if "." in value:
                anchors["section_label"].add(value)
                anchors["section_path"].add(value)
            else:
                anchors["section_label"].add(f"APPENDIX {value}")
                anchors["section_path"].add(f"APPENDIX {value}")
        for match in re.finditer(r"\b[A-Z]\.\d+(?:\.\d+){0,4}\b", query, flags=re.I):
            value = match.group(0).upper()
            anchors["section_label"].add(value)
            anchors["section_path"].add(value)
        for match in re.finditer(r"\b\d+(?:\.\d+){1,4}\b", query):
            anchors["section_label"].add(match.group(0))
            anchors["section_path"].add(match.group(0))
        for match in re.finditer(
            r"\b(?:Fig(?:ure)?|Table|Eq(?:uation)?)\.?\s*\d+[A-Za-z]?\b",
            query,
            flags=re.I,
        ):
            anchors["anchor_label"].add(_normalize_anchor(match.group(0)))
        for match in re.finditer(
            r"\b(?:Scholium(?:\s+[a-z])?|Lemma(?:\s+[a-z])?|Speculative strategy\s+[a-z])\b",
            query,
            flags=re.I,
        ):
            anchors["subsection_label"].add(_normalize_anchor(match.group(0)))
        return {key: value for key, value in anchors.items() if value}

    @staticmethod
    def _metadata_matches_anchor(metadata: dict[str, object], anchors: dict[str, set[str]]) -> bool:
        section_label = str(metadata.get("section_label") or "")
        section_labels = metadata.get("section_labels") or []
        subsection_label = str(metadata.get("subsection_label") or "")
        anchor_label = str(metadata.get("anchor_label") or "")
        anchor_labels = metadata.get("anchor_labels") or []
        section_path = metadata.get("section_path") or []
        section_paths = metadata.get("section_paths") or []
        if "section_label" in anchors and _normalize_anchor(section_label) in {
            _normalize_anchor(value) for value in anchors["section_label"]
        }:
            return True
        if isinstance(section_labels, list) and "section_label" in anchors:
            normalized_labels = {_normalize_anchor(str(value)) for value in section_labels}
            if normalized_labels & {_normalize_anchor(value) for value in anchors["section_label"]}:
                return True
        if "subsection_label" in anchors and _normalize_anchor(subsection_label) in {
            _normalize_anchor(value) for value in anchors["subsection_label"]
        }:
            return True
        if "anchor_label" in anchors and _normalize_anchor(anchor_label) in {
            _normalize_anchor(value) for value in anchors["anchor_label"]
        }:
            return True
        if isinstance(anchor_labels, list) and "anchor_label" in anchors:
            normalized_anchor_labels = {_normalize_anchor(str(value)) for value in anchor_labels}
            if normalized_anchor_labels & {
                _normalize_anchor(value) for value in anchors["anchor_label"]
            }:
                return True
        if isinstance(section_path, list) and "section_path" in anchors:
            normalized_path = {_normalize_anchor(str(value)) for value in section_path}
            if normalized_path & {_normalize_anchor(value) for value in anchors["section_path"]}:
                return True
        if isinstance(section_paths, list) and "section_path" in anchors:
            normalized_paths: set[str] = set()
            for path in section_paths:
                if isinstance(path, list):
                    normalized_paths.update(_normalize_anchor(str(value)) for value in path)
                else:
                    normalized_paths.add(_normalize_anchor(str(path)))
            if normalized_paths & {_normalize_anchor(value) for value in anchors["section_path"]}:
                return True
        return False

    async def _search_dense(
        self,
        collection: str,
        query: str,
        pool_k: int,
        allowed_doc_ids: set[str] | None,
        exclude_chunk_ids: frozenset[str],
        engines: list[str],
    ) -> tuple[list[DocumentChunk], str | None]:
        """向量通道：返回 ``(chunks, fallback_reason)``；查了 Milvus 时往 engines 追加 ``milvus``。

        向量库是单表 ``kb_chunks``，按 ``collection_tag``（文档主归属集合）区分集合。
        - 有 scope（allowed_doc_ids 非 None）：doc_id 白名单已精确到子树 / 条目 / 标签 / 文档，
          不再按 tag 过滤——否则主归属不是选中集合的文档（子集合、多归属）召不到。
        - 无 scope：按 collection 的 tag 过滤；collection 为空 = 全局，不按集合过滤。
          两者都没有 doc 白名单，命中后剔除非 ACTIVE 文档（与词法通道同口径）。
        """
        unavailable = self._dense_unavailable_reason()
        if unavailable is not None:
            return [], unavailable or None
        assert self._vector_store is not None and self._embedding_provider is not None
        engines.append("milvus")
        try:
            session = current_evidence_session.get()
            if session is None:
                query_vector = await self._embedding_provider.embed_query(query)
            else:
                query_vector = await session.cache.embedding.get_or_compute(
                    EmbeddingCacheKey(query, self._embedding_fingerprint or ""),
                    lambda: self._embedding_provider.embed_query(query),
                )
            # 集合覆盖整个库时按集合过滤不排除任何行，却让 Milvus Lite 逐行求过滤式
            # （FRAMES 9 万块：335 ms 对 76 ms），这时不带过滤。
            tag = "" if allowed_doc_ids is not None else collection
            if tag and not await self._library_has_other_collections(tag):
                tag = ""
            vec_results = await self._vector_store.search(
                collection=tag,
                query_vector=query_vector,
                top_k=pool_k,
                **({"exclude_chunk_ids": exclude_chunk_ids} if exclude_chunk_ids else {}),
                **(
                    {"allowed_doc_ids": frozenset(allowed_doc_ids)}
                    if allowed_doc_ids is not None
                    else {}
                ),
            )
            chunks = await self._find_local_chunks([chunk_id for chunk_id, _ in vec_results])
            if allowed_doc_ids is None:
                chunks = await self._keep_active_chunks(chunks)
        except Exception as exc:
            logger.error("Milvus dense search failed: %s", exc)
            return [], f"milvus_error: {exc}"
        return chunks, None if chunks else "milvus_no_hits"

    def _dense_unavailable_reason(self) -> str | None:
        """向量通道能否用：None = 能用；"" = 后端不是 Milvus；否则是回退原因。"""
        if self._config.get_vector_db_config().backend != "milvus":
            return ""
        if not self._vector_store or not self._embedding_provider:
            return "milvus_unavailable"
        if not (
            self._index_compatibility
            and self._embedding_fingerprint
            and self._index_compatibility.is_milvus_compatible(self._embedding_fingerprint)
        ):
            return "milvus_index_incompatible"
        return None

    async def prefetch_query_embeddings(self, queries: Iterable[str]) -> None:
        """同一轮的多个查询一次请求算向量，存进本次问答的会话缓存。

        之后各查询的检索从缓存取向量，不再各发一次请求。批量算失败时不缓存，
        各查询照旧自己算（会话缓存不缓存失败）。
        """
        session = current_evidence_session.get()
        if session is None or self._dense_unavailable_reason() is not None:
            return
        assert self._embedding_provider is not None
        cache = session.cache.embedding
        fingerprint = self._embedding_fingerprint or ""
        missing = [
            q for q in dict.fromkeys(queries) if EmbeddingCacheKey(q, fingerprint) not in cache
        ]
        if len(missing) < 2:
            return
        batch = asyncio.ensure_future(self._embedding_provider.embed_queries(missing))

        async def vector(index: int) -> list[float]:
            return (await batch)[index]

        await asyncio.gather(
            *(
                cache.get_or_compute(
                    EmbeddingCacheKey(q, fingerprint), functools.partial(vector, i)
                )
                for i, q in enumerate(missing)
            ),
            return_exceptions=True,
        )

    async def _library_has_other_collections(self, collection: str) -> bool:
        """库里是否有不属于该集合的文档（决定向量检索要不要按集合过滤）。"""
        db_conn = getattr(self._source_store, "_db", None)
        if db_conn is None:
            return True
        async with db_conn.execute(  # type: ignore[attr-defined]
            "SELECT 1 FROM documents WHERE collection IS NOT ? LIMIT 1", (collection,)
        ) as cursor:
            return await cursor.fetchone() is not None

    async def _keep_active_chunks(self, chunks: list[DocumentChunk]) -> list[DocumentChunk]:
        """只保留所属文档为 ACTIVE 的分块（detached 文档的向量仍在库里，检索时排除）。"""
        db_conn = getattr(self._source_store, "_db", None)
        doc_ids = sorted({c.doc_id for c in chunks})
        if db_conn is None or not doc_ids:
            return chunks
        placeholders = ",".join("?" for _ in doc_ids)
        async with db_conn.execute(  # type: ignore[attr-defined]
            f"SELECT doc_id FROM documents WHERE doc_id IN ({placeholders}) "
            "AND lifecycle_state = 'active'",
            tuple(doc_ids),
        ) as cursor:
            active = {row[0] async for row in cursor}
        return [c for c in chunks if c.doc_id in active]

    async def _find_local_chunks(self, chunk_ids: list[str]) -> list[DocumentChunk]:
        db_conn = getattr(self._source_store, "_db", None)
        ordered_ids = [cid for cid in chunk_ids if cid]
        if db_conn is None or not ordered_ids:
            return []
        try:
            placeholders = ",".join("?" for _ in ordered_ids)
            async with db_conn.execute(
                "SELECT chunk_id, doc_id, ordinal, text, content_hash, metadata "
                f"FROM chunks WHERE chunk_id IN ({placeholders})",
                tuple(ordered_ids),
            ) as cursor:
                by_id: dict[str, DocumentChunk] = {}
                async for row in cursor:
                    chunk_id = row[0]
                    metadata = _loads_metadata(row[5])
                    by_id[chunk_id] = DocumentChunk(
                        chunk_id, row[1], row[2], row[3], row[4], metadata
                    )
                return [by_id[cid] for cid in ordered_ids if cid in by_id]
        except Exception as exc:
            logger.error("Failed to find local chunks: %s", exc)
        return []


def _loads_metadata(raw: object) -> dict[str, object]:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        payload = json.loads(str(raw))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _normalize_anchor(value: str) -> str:
    normalized = re.sub(r"[*_`#]+", "", value)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    normalized = normalized.rstrip(".")
    figure = re.fullmatch(r"Fig(?:ure)?\.?\s*(\d+[A-Za-z]?)", normalized, flags=re.I)
    if figure:
        return f"FIGURE {figure.group(1).upper()}"
    table = re.fullmatch(r"Table\.?\s*(\d+[A-Za-z]?)", normalized, flags=re.I)
    if table:
        return f"TABLE {table.group(1).upper()}"
    equation = re.fullmatch(r"Eq(?:uation)?\.?\s*(\d+[A-Za-z]?)", normalized, flags=re.I)
    if equation:
        return f"EQUATION {equation.group(1).upper()}"
    appendix = re.fullmatch(r"Appendix\s+([A-Z])", normalized, flags=re.I)
    if appendix:
        return f"APPENDIX {appendix.group(1).upper()}"
    return normalized.upper()


__all__ = [
    "RetrievalOrchestrator",
    "RetrievalOutcome",
    "ChunkSignal",
    "RetrievalScope",
    "SCOPE_COLLECTION",
    "SCOPE_ITEM",
    "SCOPE_TAG",
    "SCOPE_LIBRARY",
]
