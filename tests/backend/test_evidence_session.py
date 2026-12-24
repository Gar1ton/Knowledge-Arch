"""证据会话行为回归：共享证据、隔离、缓存及有界来源展开。"""

from __future__ import annotations

import asyncio

import pytest

from engine.domain.deep_thinking import DeepThinkingOutcome
from engine.domain.models import DocumentChunk
from engine.pipelines.evidence_cache import SingleFlightCache
from engine.pipelines.evidence_session import (
    EvidenceSession,
    current_evidence_session,
    evidence_request,
)
from engine.pipelines.retrieval_orchestrator import ChunkSignal, RetrievalOutcome
from engine.repository.reranker.noop import NoopReranker


def chunk(cid, doc, ordinal=0, text=None):
    return DocumentChunk(cid, doc, ordinal, text or cid, cid, {"revision_id": "r1"})


@pytest.mark.asyncio
async def test_book_facets_and_paper_survive_without_document_quota():
    session = EvidenceSession()
    for q, c in [
        ("history", chunk("h", "book")),
        ("mechanism", chunk("m", "book", 50)),
        ("critique", chunk("c", "book", 200)),
        ("experiment", chunk("p", "paper")),
    ]:
        session.absorb(
            [(q, RetrievalOutcome([c], per_chunk_signals={c.chunk_id: ChunkSignal(1, False)}))]
        )
    final = await session.select(NoopReranker(), limit=4, weight=0)
    assert [c.chunk_id for c in final] == ["h", "m", "c", "p"]
    assert session.seen == {"h", "m", "c", "p"}
    assert len(session.selections[-1]["aspect_coverage"]) == 4


@pytest.mark.asyncio
async def test_shared_chunk_is_stored_once_and_has_two_aspect_edges():
    session = EvidenceSession()
    c = chunk("c", "book")
    session.absorb([("q1", RetrievalOutcome([c])), ("q2", RetrievalOutcome([c]))])
    assert len(session.chunks) == 1
    assert len(session.edges) == 2
    final = await session.select(NoopReranker(), limit=1, weight=0)
    assert final == [c]
    assert all(ids == ["c"] for ids in session.selections[-1]["aspect_coverage"].values())


@pytest.mark.asyncio
async def test_concurrent_requests_do_not_share_seen():
    @evidence_request
    async def run(cid):
        session = current_evidence_session.get()
        session.absorb([("q", RetrievalOutcome([chunk(cid, "doc")]))])
        await asyncio.sleep(0)
        return DeepThinkingOutcome()

    a, b = await asyncio.gather(run("a"), run("b"))
    assert a.evidence_trace["seen_chunk_ids"] == ["a"]
    assert b.evidence_trace["seen_chunk_ids"] == ["b"]
    assert current_evidence_session.get() is None


@pytest.mark.asyncio
async def test_cancel_waiter_does_not_cancel_singleflight_owner():
    cache = SingleFlightCache()
    ready, finish = asyncio.Event(), asyncio.Event()

    async def compute():
        ready.set()
        await finish.wait()
        return 42

    owner = asyncio.create_task(cache.get_or_compute("k", compute))
    await ready.wait()
    waiter = asyncio.create_task(cache.get_or_compute("k", compute))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    finish.set()
    assert await owner == 42
    assert await cache.get_or_compute("k", compute) == 42


@pytest.mark.asyncio
async def test_expansion_is_same_revision_bounded_and_not_causal():
    session = EvidenceSession()
    a, b, c = [chunk(str(i), "book", i, "unfinished text") for i in range(3)]
    wrong = chunk("wrong", "book", 3)
    wrong.metadata["revision_id"] = "other"

    class Store:
        async def list_chunks(self, doc):
            return [a, b, c, wrong]

    final = await session.expand([a], Store(), limit=8, max_depth=4)
    # 续接进入独立视图，保留 canonical 根的 ID、正文和 hash。
    assert len(final) == 1
    assert final[0].text == a.text and final[0].content_hash == a.content_hash
    assert [s["chunk_id"] for s in final[0].metadata["evidence_view"]["sources"]] == ["0", "1", "2"]
    assert [e["depth"] for e in session.edges] == [1, 2]
    assert all(e["kind"] == "adjacent_after" for e in session.edges)


class _CountingReranker:
    """记录每次 rerank 的 (query, 候选 id) 与同时在途的调用数。"""

    is_passthrough = False

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def rerank(self, query, candidates):
        from engine.repository.reranker.base import ScoredChunk

        self.calls.append((query, [c.chunk_id for c in candidates]))
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        await asyncio.sleep(0.01)
        self.in_flight -= 1
        return [ScoredChunk(chunk=c, score=1.0) for c in candidates]


def _outcome(*chunks):
    signals = {c.chunk_id: ChunkSignal(1, False) for c in chunks}
    return RetrievalOutcome(list(chunks), per_chunk_signals=signals)


@pytest.mark.asyncio
async def test_query_pools_are_reranked_concurrently():
    session = EvidenceSession()
    session.absorb([(f"q{i}", _outcome(chunk(f"c{i}", "d"))) for i in range(4)])
    reranker = _CountingReranker()
    await session.select(reranker, limit=4, weight=0.5)
    assert len(reranker.calls) == 4 and reranker.max_in_flight == 4


@pytest.mark.asyncio
async def test_padding_is_fixed_at_first_use_and_scores_are_not_recomputed():
    session = EvidenceSession()
    session.absorb([("attention limitation", _outcome(chunk("a", "d", text="attention head")))])
    reranker = _CountingReranker()
    await session.select(reranker, limit=4, weight=0.5)
    first = list(reranker.calls)
    # 下一轮进来一个也含查询词的新块：旧 query 的池不再补它，旧候选也不重打分。
    session.absorb([("other topic", _outcome(chunk("b", "d", text="the limitation of attention")))])
    await session.select(reranker, limit=4, weight=0.5)
    later = reranker.calls[len(first):]
    assert all(query != "attention limitation" for query, _ in later)
    assert session.padding["attention limitation"] == []


@pytest.mark.asyncio
async def test_padding_ignores_stopwords():
    session = EvidenceSession()
    session.absorb([("seen", _outcome(chunk("x", "d", text="the of and what is this")))])
    session.absorb([("what is the limitation", _outcome(chunk("y", "d", text="limitation found")))])
    await session.select(NoopReranker(), limit=4, weight=0)
    assert session.padding["what is the limitation"] == []          # "the/what/is" 不再命中 x
    assert session.padding["seen"] == []


@pytest.mark.asyncio
async def test_fallback_rerank_does_not_poison_raw_scores_and_retries():
    from engine.repository.reranker.base import ScoredChunk

    class _FlakyReranker:
        is_passthrough = False

        def __init__(self) -> None:
            self.attempt = 0

        async def rerank(self, query, candidates):
            self.attempt += 1
            if self.attempt == 1:
                return [
                    ScoredChunk(chunk=c, score=1.0 / (i + 1), fallback=True)
                    for i, c in enumerate(candidates)
                ]
            return [
                ScoredChunk(chunk=c, score=float(i + 1), fallback=False)
                for i, c in enumerate(candidates)
            ]

    session = EvidenceSession()
    session.absorb([("q1", _outcome(chunk("c1", "d"), chunk("c2", "d")))])
    reranker = _FlakyReranker()

    first = await session.select(reranker, limit=2, weight=0.5)
    assert [c.chunk_id for c in first] == ["c1", "c2"]  # 退回 RRF 顺序
    assert session.raw_scores == {}
    assert session.rerank_fallbacks == 1

    second = await session.select(reranker, limit=2, weight=0.8)
    assert reranker.attempt == 2
    assert len(session.raw_scores) == 2
    assert [c.chunk_id for c in second] == ["c2", "c1"]  # 第 2 次重排生效


@pytest.mark.asyncio
async def test_global_rerank_normalization_prevents_noise_pool_from_stealing_slot():
    from engine.repository.reranker.base import ScoredChunk

    class _MapReranker:
        is_passthrough = False

        def __init__(self, scores: dict[tuple[str, str], float]) -> None:
            self._scores = scores

        async def rerank(self, query, candidates):
            return sorted(
                [
                    ScoredChunk(chunk=c, score=self._scores[(query, c.chunk_id)], fallback=False)
                    for c in candidates
                ],
                key=lambda s: s.score,
                reverse=True,
            )

    session = EvidenceSession()
    session.absorb([
        ("good", _outcome(chunk("g1", "d1"), chunk("g2", "d1"))),
        ("noise", _outcome(chunk("n1", "d2"))),
    ])
    reranker = _MapReranker({
        ("good", "g1"): 0.90,
        ("good", "g2"): 0.85,
        ("noise", "n1"): 0.05,
    })
    # 即使 rerank_weight=0.2，低相关 noise 池也不得靠池内拉满 1.0 抢走 g2 的槽位。
    selected = await session.select(reranker, limit=2, weight=0.2)
    assert [c.chunk_id for c in selected] == ["g1", "g2"]


@pytest.mark.asyncio
async def test_prioritize_recent_keeps_primary_and_newest_queries_first():
    session = EvidenceSession()
    session.absorb([
        ("q0", _outcome(chunk("c0", "d0"))),
        ("q1", _outcome(chunk("c1", "d1"))),
        ("q2", _outcome(chunk("c2", "d2"))),
    ])
    selected = await session.select(
        NoopReranker(), limit=2, weight=0, prioritize_recent=True
    )
    assert [c.chunk_id for c in selected] == ["c0", "c2"]


@pytest.mark.asyncio
async def test_rerank_receives_doc_label_and_section_path_without_mutating_chunk():
    from engine.repository.reranker.base import ScoredChunk

    seen_texts: list[str] = []

    class _InspectReranker:
        is_passthrough = False

        async def rerank(self, query, candidates):
            seen_texts.extend(c.text for c in candidates)
            return [ScoredChunk(chunk=c, score=1.0, fallback=False) for c in candidates]

    c = DocumentChunk(
        "c1", "d1", 2, "Endowment was £559.8 million.", "orig-hash",
        {"revision_id": "r1", "section_path": ["University of Edinburgh", "Finances"]},
    )
    session = EvidenceSession()
    session.absorb([("endowment", _outcome(c))])
    selected = await session.select(
        _InspectReranker(),
        limit=1,
        weight=0.5,
        doc_labels={"d1": "University of Edinburgh (Wikipedia, 2024)"},
    )
    assert seen_texts == [
        "[University of Edinburgh (Wikipedia, 2024) | Finances]\nEndowment was £559.8 million."
    ]
    assert selected[0].text == "Endowment was £559.8 million."
    assert selected[0].content_hash == "orig-hash"


class _FakeStore:
    def __init__(self, chunks_by_doc: dict[str, list[DocumentChunk]]) -> None:
        self._docs = chunks_by_doc

    async def list_chunks(self, doc_id: str) -> list[DocumentChunk]:
        return list(self._docs.get(doc_id, []))


@pytest.mark.asyncio
async def test_table_header_completion_in_views_and_reranker():
    """P45 Phase 2：拆分表格块在阅读视图与重排窗口自动补全表头，不改原块，且不跨章节误拼。"""
    from engine.pipelines.evidence_views import (
        build_evidence_views,
        evidence_text,
        find_table_header,
    )
    from engine.repository.reranker.base import ScoredChunk

    hdr_chunk = DocumentChunk(
        "c0", "d1", 0,
        "| Year | Rate |\n| --- | --- |\n| 2019 | 1.50 |",
        "h0",
        {"revision_id": "r1", "section_path": ["Stats", "Rates"]},
    )
    row_chunk = DocumentChunk(
        "c1", "d1", 1,
        "| 2020 | 1.85 |\n| 2021 | 2.10 |",
        "h1",
        {"revision_id": "r1", "section_path": ["Stats", "Rates"]},
    )
    diff_sec_chunk = DocumentChunk(
        "c2", "d1", 2,
        "| 2022 | 9.99 |",
        "h2",
        {"revision_id": "r1", "section_path": ["Stats", "Other"]},
    )
    full_tbl_chunk = DocumentChunk(
        "c3", "d1", 3,
        "| A | B |\n| --- | --- |\n| 1 | 2 |",
        "h3",
        {"revision_id": "r1", "section_path": ["Stats", "Rates"]},
    )

    docs = [hdr_chunk, row_chunk, diff_sec_chunk, full_tbl_chunk]
    # 1) 不同 section_path 不串表头；已含分隔线保持原样
    assert find_table_header(diff_sec_chunk, docs) == ""
    assert find_table_header(full_tbl_chunk, docs) == ""

    # 2) 阅读视图补全表头但不改 canonical row_chunk.text
    edges: list[dict] = []
    store = _FakeStore({"d1": docs})
    views = await build_evidence_views(
        [row_chunk], store, {}, edges, token_budget=500, max_depth=1
    )
    assert row_chunk.text == "| 2020 | 1.85 |\n| 2021 | 2.10 |"
    view_txt = evidence_text(views[0])
    assert view_txt.startswith("| Year | Rate |\n| --- | --- |\n| 2020 | 1.85 |")
    assert any(e.get("kind") == "table_header_prepend" for e in edges)

    # 3) 重排窗口同样获得补全表头，不改 session.chunks 原文
    seen_texts: list[str] = []

    class _InspectReranker:
        is_passthrough = False

        async def rerank(self, query, candidates):
            seen_texts.extend(c.text for c in candidates)
            return [ScoredChunk(chunk=c, score=1.0, fallback=False) for c in candidates]

    session = EvidenceSession()
    session.absorb([("rate 2020", _outcome(row_chunk))])
    await session.select(_InspectReranker(), limit=1, weight=0.5, source_store=store)
    assert "| Year | Rate |" in seen_texts[0]
    assert "| 2020 | 1.85 |" in seen_texts[0]
    assert session.chunks["c1"].text == "| 2020 | 1.85 |\n| 2021 | 2.10 |"


def test_parse_and_queue_search_in_doc_action():
    """P45 Phase 3：search_in_doc 解析、防越界（未见 source_id 忽略）与 (doc_id, query) 去重。"""
    from engine.pipelines.evidence_actions import parse_actions

    parsed = parse_actions([
        {"kind": "search_in_doc", "source_id": "c1", "query": "2020 roster", "reason": "gap"},
        {"kind": "search_in_doc", "source_id": "c2", "reason": "only reason"},
        {"kind": "search_in_doc", "source_id": "c3"},  # query 和 reason 皆空 -> 丢弃
        {"kind": "unknown", "source_id": "c1", "query": "x"},
    ])
    assert len(parsed) == 2
    assert parsed[0]["query"] == "2020 roster"
    assert parsed[1]["query"] == "only reason"

    session = EvidenceSession()
    session.absorb([("q", _outcome(chunk("c1", "docA"), chunk("c2", "docA")))])
    # 未在 session.chunks 出现的 source_id 不入队
    assert session.request_actions([
        {"kind": "search_in_doc", "source_id": "stranger", "query": "secret", "reason": "x"}
    ]) is False
    # 同 doc_id + 同 query（大小写无关）去重
    assert session.request_actions([
        {"kind": "search_in_doc", "source_id": "c1", "query": "2020 Roster", "reason": "gap"},
        {"kind": "search_in_doc", "source_id": "c2", "query": "2020 roster", "reason": "dup"},
    ]) is True
    drained = session.drain_doc_searches(limit=4)
    assert drained == [("c1", "docA", "2020 Roster")]
    assert session.drain_doc_searches(limit=4) == []
    # 已执行过的 (docA, 2020 roster) 再次请求应被跳过
    assert session.request_actions([
        {"kind": "search_in_doc", "source_id": "c1", "query": "2020 ROSTER", "reason": "repeat"}
    ]) is False
