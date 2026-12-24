"""请求内证据会话：复用候选、按方面选取、受控展开和可序列化来源关系。

ContextVar 只传递当前请求的容器；每次模式 run 新建，finally 释放，不在编排器实例上
保留可变请求状态。普通模式和外部 agent 不建立会话，沿用现有行为。
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Iterable
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from functools import wraps
from typing import TYPE_CHECKING, Any, ParamSpec

from kacore.managers.token_budget import TokenBudgetConfig, default_tokenizer
from kacore.pipelines.answer_synthesis import rerank_passage_text
from kacore.pipelines.evidence_cache import EvidenceSessionCache
from kacore.pipelines.evidence_selection import (
    AspectCandidates,
    EvidenceCandidate,
    select_evidence,
)
from kacore.pipelines.evidence_views import (
    build_evidence_views,
    prefix_within_budget,
    with_table_header,
)
from kacore.utils.search_text import query_terms

if TYPE_CHECKING:
    from kacore.domain.deep_thinking import DeepThinkingOutcome
    from kacore.domain.models import DocumentChunk
    from kacore.pipelines.retrieval_orchestrator import RetrievalOutcome
    from kacore.repository.reranker.base import Reranker
    from kacore.repository.source_store.base import SourceDocumentStore

from kacore.utils.usage_ledger import current_usage, usage_request

P = ParamSpec("P")
# 补候选后每个 query 池的候选上限（与原实现一致）。
_POOL_PAD_LIMIT = 32


@dataclass
class EvidenceSession:
    """有界轮次内共享原文；seen 是发现排除集，selected 不是排除依据。

    absorb 在 gather 完成后调用，整轮子查询共用前一轮的 seen 快照。所有已见正文保留到
    请求结束（总量受编排的轮数与 candidate_k 限制），不会排除后无处复用。
    """

    cache: EvidenceSessionCache = field(default_factory=EvidenceSessionCache)
    seen: set[str] = field(default_factory=set)
    chunks: dict[str, DocumentChunk] = field(default_factory=dict)
    outcomes: list[tuple[str, RetrievalOutcome]] = field(default_factory=list)
    edges: list[dict[str, Any]] = field(default_factory=list)
    selections: list[dict[str, Any]] = field(default_factory=list)
    actions: set[tuple[str, str]] = field(default_factory=set)
    requested_reads: dict[str, set[str]] = field(default_factory=dict)
    doc_search_requests: list[tuple[str, str, str]] = field(default_factory=list)
    executed_doc_searches: set[tuple[str, str]] = field(default_factory=set)
    documents: dict[str, list[DocumentChunk]] = field(default_factory=dict)
    raw_scores: dict[tuple[str, str, int], float] = field(default_factory=dict)
    # 每个 query 首次参与选择时补进来的已见候选（固定下来，之后各轮沿用；见 select）。
    padding: dict[str, list[str]] = field(default_factory=dict)
    verify_rounds: list[dict[str, Any]] = field(default_factory=list)
    rerank_fallbacks: int = 0
    rank_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def absorb(self, outcomes: list[tuple[str, RetrievalOutcome]]) -> None:
        """合并并行结果，保留同一证据支持多个查询的关系。"""
        for query, outcome in outcomes:
            self.outcomes.append((query, outcome))
            aspect = self.aspect_id(query)
            for chunk in outcome.chunks:
                self.seen.add(chunk.chunk_id)
                self.chunks.setdefault(chunk.chunk_id, chunk)
                edge = {"source": aspect, "target": chunk.chunk_id, "kind": "retrieved"}
                if edge not in self.edges:
                    self.edges.append(edge)

    @staticmethod
    def aspect_id(query: str) -> str:
        return "a-" + hashlib.sha256(query.encode()).hexdigest()[:16]

    async def select(
        self,
        reranker: Reranker,
        *,
        limit: int,
        weight: float,
        eligible: set[str] | None = None,
        pinned: set[str] | None = None,
        preferred: set[str] | None = None,
        queries: Iterable[str] | None = None,
        prioritize_recent: bool = False,
        doc_labels: dict[str, str] | None = None,
        source_store: SourceDocumentStore | None = None,
    ) -> list[DocumentChunk]:
        """每个查询内部校准融合，跨查询池用全局重排范围压制低相关噪声。"""
        allowed_queries = set(queries) if queries is not None else None
        pools: dict[str, dict[str, float]] = {}
        for query, outcome in self.outcomes:
            if allowed_queries is not None and query not in allowed_queries:
                continue
            pool = pools.setdefault(query, {})
            for rank, chunk in enumerate(outcome.chunks):
                cid = chunk.chunk_id
                if eligible is not None and cid not in eligible:
                    continue
                signal = outcome.per_chunk_signals.get(cid)
                score = signal.rrf_score if signal else 1 / (60 + rank + 1)
                pool[cid] = max(pool.get(cid, score), score)
        if prioritize_recent and len(pools) > 1:
            ordered_keys = list(pools.keys())
            primary = self.outcomes[0][0] if self.outcomes else ordered_keys[0]
            rest = [q for q in reversed(ordered_keys) if q != primary]
            reordered = ([primary] if primary in pools else []) + rest
            pools = {q: pools[q] for q in reordered}
        # 新方面先复用已有候选中包含查询词（去停用词）的段落，补到有界候选数，不新增模型规划。
        # 每个 query 只在首次出现时补一次并固定下来：以前每轮都按新进来的块重补，旧方面的池不断变、
        # 新进的块又要逐个重打分（P32 P1：deep_thinking 每题 23–34 次重排）。
        for query, pool in pools.items():
            for cid in self._padding_for(query, pool):
                if cid not in pool and (eligible is None or cid in eligible):
                    pool[cid] = 0.0
        aspects: list[AspectCandidates] = []
        async with self.rank_lock:
            if weight > 0 and not reranker.is_passthrough:
                # 各池互相独立：先收集缺分的候选，再并发重排（以前在锁内逐池串行等待）。
                await asyncio.gather(
                    *(
                        self._rerank_missing(
                            reranker,
                            query,
                            pool,
                            doc_labels=doc_labels,
                            source_store=source_store,
                        )
                        for query, pool in pools.items()
                    )
                )
            raw_by_pool: dict[str, dict[str, float]] = {}
            global_raw_vals: list[float] = []
            for query, pool in pools.items():
                raw = {
                    cid: self.raw_scores[query, self.chunks[cid].content_hash or cid, id(reranker)]
                    for cid in pool
                    if (query, self.chunks[cid].content_hash or cid, id(reranker))
                    in self.raw_scores
                }
                raw_by_pool[query] = raw
                global_raw_vals.extend(raw.values())
            global_lo = min(global_raw_vals) if global_raw_vals else 0.0
            global_hi = max(global_raw_vals) if global_raw_vals else 0.0
            has_global_spread = bool(global_raw_vals) and global_hi > global_lo
            for query, pool in pools.items():
                if not pool:
                    aspects.append(AspectCandidates(self.aspect_id(query), {}))
                    continue
                rrf = self._normalize(pool)
                raw = raw_by_pool[query]
                if has_global_spread:
                    rr = {
                        cid: (score - global_lo) / (global_hi - global_lo)
                        for cid, score in raw.items()
                    }
                else:
                    rr = {cid: 1.0 for cid in raw}
                scores: dict[str, float] = {}
                for cid in pool:
                    if cid in rr:
                        eff_rrf = rrf[cid]
                        # 多池真实重排有区分度时，压制底部 25% 噪声块仅靠单池 RRF 名次虚高抢位。
                        if has_global_spread and len(pools) > 1 and weight > 0 and rr[cid] < 0.25:
                            eff_rrf = eff_rrf * (rr[cid] / 0.25)
                        scores[cid] = (1 - weight) * eff_rrf + weight * rr[cid]
                    else:
                        scores[cid] = rrf[cid]
                guarantee_slot = True
                if has_global_spread and len(pools) > 1 and weight > 0 and rr:
                    guarantee_slot = max(rr.values()) >= 0.25
                aspects.append(
                    AspectCandidates(
                        self.aspect_id(query), scores, guarantee_slot=guarantee_slot
                    )
                )
        candidates = {
            cid: EvidenceCandidate(
                cid,
                c.doc_id,
                str(c.metadata.get("revision_id", "")),
                c.ordinal,
                c.content_hash or cid,
                cid in (pinned or set()),
            )
            for cid, c in self.chunks.items()
            if eligible is None or cid in eligible
        }
        selected = select_evidence(
            aspects,
            candidates,
            max_evidence=max(0, limit),
            preferred_ids=preferred,
        )
        self.selections.append(asdict(selected))
        return [self.chunks[cid] for cid in selected.selected_ids]

    def _padding_for(self, query: str, pool: dict[str, float]) -> list[str]:
        """该 query 的补位候选：首次调用时按当时已见的块算出并缓存，之后原样返回。"""
        if query not in self.padding:
            terms = query_terms(query)
            room = max(0, _POOL_PAD_LIMIT - len(pool))
            picked: list[str] = []
            for cid, chunk in self.chunks.items():
                if len(picked) >= room:
                    break
                text = chunk.text.casefold()
                if cid not in pool and terms and any(t in text for t in terms):
                    picked.append(cid)
            self.padding[query] = picked
        return self.padding[query]

    async def _rerank_missing(
        self,
        reranker: Reranker,
        query: str,
        pool: dict[str, float],
        *,
        doc_labels: dict[str, str] | None = None,
        source_store: SourceDocumentStore | None = None,
    ) -> None:
        """给池里还没有原始重排分的候选打分并缓存；失败不缓存，当前保留 RRF 基线。"""
        missing = [
            self.chunks[cid]
            for cid in pool
            if (query, self.chunks[cid].content_hash or cid, id(reranker)) not in self.raw_scores
        ]
        missing = list({c.content_hash or c.chunk_id: c for c in missing}.values())
        if not missing:
            return
        try:
            pair_query = prefix_within_budget(query, 128)
            allowance = max(
                1,
                TokenBudgetConfig().rerank_pair_limit - default_tokenizer().count(pair_query) - 32,
            )
            labels = doc_labels or {}
            windows: list[DocumentChunk] = []
            for c in missing:
                passage = c
                if source_store is not None:
                    enriched = await with_table_header(c, source_store, self.documents)
                    if enriched != c.text:
                        passage = replace(c, text=enriched)
                windows.append(
                    replace(
                        c,
                        text=prefix_within_budget(
                            rerank_passage_text(passage, labels.get(c.doc_id, "")), allowance
                        ),
                    )
                )
            scored_list = await reranker.rerank(pair_query, windows)
            if not scored_list or any(item.fallback for item in scored_list):
                self.rerank_fallbacks += 1
                return
            for scored in scored_list:
                original = self.chunks[scored.chunk.chunk_id]
                key = (query, original.content_hash or original.chunk_id, id(reranker))
                self.raw_scores[key] = scored.score
        except Exception:
            # 不缓存失败；下一次可重试，当前保留 RRF 基线。
            pass

    @staticmethod
    def _normalize(scores: dict[str, float]) -> dict[str, float]:
        if not scores:
            return {}
        lo, hi = min(scores.values()), max(scores.values())
        return {cid: (score - lo) / (hi - lo) if hi > lo else 1.0 for cid, score in scores.items()}

    def request_actions(self, actions: list[dict[str, str]]) -> bool:
        """只允许已在当前 scope 中读到的证据；重复动作复用视图，不再次触发纠偏。"""
        changed = False
        for action in actions:
            cid, kind = action["source_id"], action["kind"]
            if cid not in self.chunks:
                continue
            if kind == "search_in_doc":
                doc_id = self.chunks[cid].doc_id
                q = (action.get("query") or action.get("reason") or "").strip()
                if not doc_id or not q:
                    continue
                dedup_key = (doc_id, q.casefold())
                if dedup_key in self.executed_doc_searches or any(
                    d == doc_id and req_q.casefold() == dedup_key[1]
                    for _cid, d, req_q in self.doc_search_requests
                ):
                    continue
                self.doc_search_requests.append((cid, doc_id, q))
                self.edges.append(
                    {
                        "source": cid,
                        "kind": kind,
                        "query": q,
                        "reason": action.get("reason", ""),
                    }
                )
                changed = True
                continue
            if (cid, kind) in self.actions:
                continue
            self.actions.add((cid, kind))
            self.requested_reads.setdefault(cid, set()).add(kind)
            self.edges.append({"source": cid, "kind": kind, "reason": action.get("reason", "")})
            changed = True
        return changed

    def drain_doc_searches(self, limit: int = 4) -> list[tuple[str, str, str]]:
        """取出至多 limit 条待执行的文内检索请求，并登记到已执行去重集合。"""
        taken = self.doc_search_requests[:limit]
        del self.doc_search_requests[:limit]
        for _cid, doc_id, q in taken:
            self.executed_doc_searches.add((doc_id, q.casefold()))
        return taken

    async def select_and_expand(
        self,
        retrieval: Any,
        reranker: Reranker,
        *,
        limit: int,
        weight: float,
        eligible: set[str] | None = None,
        pinned: set[str] | None = None,
        preferred: set[str] | None = None,
        queries: Iterable[str] | None = None,
        prioritize_recent: bool = False,
        labels_cache: dict[str, str] | None = None,
    ) -> list[DocumentChunk]:
        """缓存文档书目标签 → 按查询池重排选块 → 按需展开局部视图（deep / enhanced 共用）。"""
        cache = labels_cache if labels_cache is not None else {}
        doc_labels = await cached_document_labels(
            retrieval, (c.doc_id for c in self.chunks.values()), cache
        )
        store = getattr(retrieval, "_source_store", None)
        selected = await self.select(
            reranker,
            limit=limit,
            weight=weight,
            eligible=eligible,
            pinned=pinned,
            preferred=preferred,
            queries=queries,
            prioritize_recent=prioritize_recent,
            doc_labels=doc_labels,
            source_store=store,
        )
        if store is not None:
            return await self.expand(selected, store, limit=limit)
        return selected

    async def expand(
        self,
        roots: list[DocumentChunk],
        store: SourceDocumentStore,
        *,
        limit: int,
        token_budget: int = 800,
        max_depth: int = 2,
    ) -> list[DocumentChunk]:
        """条数限制 canonical 根证据；局部阅读使用独立视图，不占额外召回名额。"""
        return await build_evidence_views(
            roots[:limit],
            store,
            self.documents,
            self.edges,
            token_budget=token_budget,
            max_depth=max_depth,
            requested_reads=self.requested_reads,
        )

    def trace(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema_version": 1,
            "cache_entries": {
                "retrieval": len(self.cache.retrieval),
                "embedding": len(self.cache.embedding),
                "rerank": len(self.raw_scores),
            },
            "rerank_fallbacks": self.rerank_fallbacks,
            "retrieval_diagnostics": [
                {"aspect_id": self.aspect_id(q), "reason": o.fallback_reason}
                for q, o in self.outcomes
                if o.fallback_reason
            ],
            "seen_chunk_ids": sorted(self.seen),
            "edges": self.edges,
            "selections": self.selections,
            "nodes": [
                {
                    "id": c.chunk_id,
                    "doc_id": c.doc_id,
                    "revision_id": c.metadata.get("revision_id", ""),
                    "ordinal": c.ordinal,
                }
                for c in self.chunks.values()
            ],
        }
        if self.verify_rounds:
            data["verify_rounds"] = list(self.verify_rounds)
        return data


current_evidence_session: ContextVar[EvidenceSession | None] = ContextVar(
    "evidence_session", default=None
)


def evidence_request(
    fn: Callable[P, Awaitable[DeepThinkingOutcome]],
) -> Callable[P, Awaitable[DeepThinkingOutcome]]:
    """在模式 run 边界创建并释放请求会话，结果携带后端诊断。"""

    @wraps(fn)
    @usage_request
    async def wrapped(*args: P.args, **kwargs: P.kwargs) -> DeepThinkingOutcome:
        session = EvidenceSession()
        token = current_evidence_session.set(session)
        try:
            outcome = await fn(*args, **kwargs)
            outcome.evidence_trace = session.trace()
            ledger = current_usage.get()
            if ledger is not None:
                outcome.evidence_trace["usage"] = ledger.summary()
                if ledger.calls:
                    outcome.est_total_tokens = ledger.summary()["known_tokens"]
            outcome.evidence_trace["answer_selected_ids"] = [c.chunk_id for c in outcome.evidence]
            outcome.evidence_trace["views"] = [
                {k: v for k, v in c.metadata.get("evidence_view", {}).items() if k != "text"}
                for c in outcome.evidence
            ]
            return outcome
        finally:
            current_evidence_session.reset(token)

    return wrapped


async def cached_document_labels(
    retrieval: Any, doc_ids: Iterable[str], cache: dict[str, str]
) -> dict[str, str]:
    """跨轮缓存文档书目标签：只对缓存缺失的 doc_id 查库，返回整个缓存映射。"""
    missing = [d for d in {x for x in doc_ids if x} if d not in cache]
    if missing:
        cache.update(await retrieval.document_labels(missing))
    return cache


__all__ = [
    "EvidenceSession",
    "cached_document_labels",
    "current_evidence_session",
    "evidence_request",
]
