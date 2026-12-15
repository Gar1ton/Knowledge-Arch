"""Deep Thinking 迭代检索编排（pipelines 层，FAIR-RAG 循环）。

在不重写混合召回内核的前提下，于其上层做：baseline 先行 → PLAN 分解 → 多轮
（检索 → pinned 结构保护 → 重排截断 → SEA 审计并给出下一轮补检 queries）→ 收敛或回退。
v0.30.0 起 REFINE 并入 SEA（每个未收敛轮省一次 LLM 调用）；SEA 未给补检 queries 时用
确定性 gap 链兜底，无需再调 LLM。verification 关闭时只产出证据/清单/轨迹，合成由
api.ask 负责；verification 开启时额外做「合成 draft → 校验 → 不合格则补检再合成」闭环
并产出 answer。LLM 调用异常一律优雅回退（baseline 或退回 api.ask 合成），绝不打崩请求；
JSON 不合格则按步降级。
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

from kacore.domain.deep_thinking import (
    Checklist,
    ChecklistItem,
    DeepThinkingOutcome,
    EvidenceItem,
    RoundTrace,
)
from kacore.pipelines.agent_evidence import retrieve_doc_searches
from kacore.pipelines.answer_synthesis import synthesize_answer
from kacore.pipelines.deep_thinking_evidence import rank_candidates, select_final_evidence
from kacore.pipelines.deep_thinking_prompts import (
    PLAN_SYSTEM,
    SEA_SYSTEM,
    VERIFY_SYSTEM,
    JsonContractError,
    SeaDiscoveredItem,
    SeaResult,
    build_plan_prompt,
    build_sea_prompt,
    build_verify_prompt,
    parse_plan,
    parse_sea,
    parse_verify,
)
from kacore.pipelines.deep_thinking_view import live_detail
from kacore.pipelines.evidence_session import current_evidence_session, evidence_request
from kacore.pipelines.llm_json import JSON_RETRY_SUFFIX, llm_json_call
from kacore.pipelines.llm_json import est_tokens as _est_tokens
from kacore.pipelines.prompt_language import PromptLang, prompt_lang
from kacore.utils.cutoff import adaptive_cutoff
from kacore.utils.search_text import query_terms

if TYPE_CHECKING:
    from kacore.adapters.llm import LLMAdapter
    from kacore.config import DeepThinkingConfig
    from kacore.domain.models import DocumentChunk
    from kacore.pipelines.retrieval_orchestrator import (
        RetrievalOrchestrator,
        RetrievalOutcome,
        RetrievalScope,
    )
    from kacore.repository.reranker.base import Reranker

logger = logging.getLogger("DeepThinking")

@dataclass(frozen=True)
class _Draft:
    """校验闭环里的一稿及其校验特征。"""

    answer: str
    status: str
    qualified: bool
    hard_missing: list[str]
    soft_notes: list[str]
    evidence: list[DocumentChunk]
    is_refusal: bool = False
    has_contradiction: bool = False

    def to_return(
        self,
    ) -> tuple[str, str, bool, list[str], list[str], list[DocumentChunk]]:
        """拆出 `_run_verification` 对外返回的前 6 项（与 `[n]` 编号绑定）。"""
        return (
            self.answer,
            self.status,
            self.qualified,
            self.hard_missing,
            self.soft_notes,
            self.evidence,
        )


def _worse_draft(new: _Draft, old: _Draft) -> bool:
    """new 是否明显比 old 差：

    1. 合格性不同：old 合格而 new 不合格 → 差；
    2. 同不合格时：非矛盾的正面作答（old）不应被空洞拒答（new）覆写（P44）；
    3. 其余按硬缺失数比较，打平算不差（补检后的一稿用了更多证据）。
    """
    if old.qualified != new.qualified:
        return old.qualified
    if not old.qualified and not new.qualified:
        if new.is_refusal and not old.is_refusal and not old.has_contradiction:
            return True
    return len(new.hard_missing) > len(old.hard_missing)

def _matched_doc_searches(
    final: list[DocumentChunk],
    source_labels: dict[str, str],
    gaps: list[str],
    executed: set[tuple[str, str]],
    *,
    limit: int = 2,
) -> list[tuple[str, str, str]]:
    """从 VERIFY 缺口中匹配标题高度重合的已命中文档，触发有界文内补检（不影响综述泛化缺口）。"""
    out: list[tuple[str, str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    by_doc: dict[str, str] = {}
    for chunk in final:
        if chunk.doc_id not in by_doc:
            by_doc[chunk.doc_id] = chunk.chunk_id
    for gap in gaps[:2]:
        gap_cf = gap.casefold()
        gap_terms = set(query_terms(gap))
        for doc_id, chunk_id in by_doc.items():
            title = (source_labels.get(doc_id) or "").split(" (", 1)[0].strip()
            if not title:
                continue
            title_terms = set(query_terms(title))
            matched = (len(gap_terms & title_terms) >= 2) or (
                len(title) >= 4 and title.casefold() in gap_cf
            )
            key = (doc_id, gap_cf)
            if not matched or key in executed or key in seen_pairs:
                continue
            seen_pairs.add(key)
            out.append((chunk_id, doc_id, gap))
            if len(out) >= limit:
                return out
    return out


T = TypeVar("T")

# baseline 保底证据条数：LLM 全挂或迭代失败时至少回退到这批单轮高分证据。
_BASELINE_FLOOR_N = 5

# actual_mode 三态（杜绝魔法字面量散落）。
MODE_MILVUS_DEEP = "milvus_deep"
MODE_LEXICAL_DEEP_FALLBACK = "lexical_deep_fallback"
MODE_DEGRADED = "deep_degraded_to_default"


class DeepThinkingOrchestrator:
    """FAIR-RAG 式迭代检索的编排器。构造器注入依赖，不读全局单例。"""

    def __init__(
        self,
        *,
        retrieval_orchestrator: RetrievalOrchestrator,
        reranker: Reranker,
        llm_adapter: LLMAdapter,
        dt_config: DeepThinkingConfig,
    ) -> None:
        self._retrieval = retrieval_orchestrator
        self._reranker = reranker
        self._llm = llm_adapter
        self._cfg = dt_config

    def update_reranker(self, reranker: Reranker) -> None:
        """热替换 reranker，供数据流 AB test 即时切换使用。"""
        self._reranker = reranker

    @property
    def reranker_status(self) -> dict[str, str | bool | None]:
        return self._reranker.status

    @evidence_request
    async def run(
        self,
        collection: str,
        query: str,
        scope: RetrievalScope | None = None,
        progress: Callable[[str, int, dict | None], None] | None = None,
        answer_language: str = "auto",
        answer_question: str | None = None,
    ) -> DeepThinkingOutcome:
        def _progress(stage: str, pct: int, detail: dict | None = None) -> None:
            if progress is not None:
                progress(stage, pct, detail)

        # 阶段0：baseline 先行（纯 embedding+SQL，无 LLM）——LLM 全挂也能据此回退。
        final_question = answer_question or query
        # 提示词语言跟回答语言（auto 跟随用户原问题，而不是英语召回翻译后的 query）。
        lang = prompt_lang(answer_language, final_question)
        _progress("deep_baseline", 10)
        baseline_outcome = await self._retrieval.retrieve_with_outcome(
            collection, query, self._cfg.wide_top_k, scope
        )
        baseline_floor = list(baseline_outcome.chunks[:_BASELINE_FLOOR_N])
        base_mode = (
            MODE_MILVUS_DEEP
            if "milvus" in baseline_outcome.engines
            else MODE_LEXICAL_DEEP_FALLBACK
        )

        est_tokens = 0
        # 全局 LLM 调用计数（PLAN+SEA，REFINE 已并入 SEA），call_budget 安全阀以此为准。
        calls_used = 0
        trace: list[RoundTrace] = []
        # document_labels 跨轮缓存：同一 run 内每篇文档只查一次库（SEA 与 verify 共享）。
        labels_cache: dict[str, str] = {}

        # 阶段1：PLAN（合并 checklist + sub_queries）。
        try:
            (items, sub_queries), plan_calls, tokens = await self._llm_json(
                build_plan_prompt(query, self._cfg.max_sub_queries, lang=lang),
                PLAN_SYSTEM[lang],
                parse_plan,
                lang,
            )
            est_tokens += tokens
            calls_used += plan_calls
        except JsonContractError as exc:
            items = [ChecklistItem(id="c0", text=query, critical=True)]
            sub_queries = [query]
            # 重试耗尽前的调用也真实消耗了 token，不能因解析失败就当作零消费。
            est_tokens += exc.tokens
            calls_used += exc.calls
        except Exception as exc:  # LLM 调用异常/不可用 → 回退 baseline。
            logger.warning("deep_thinking PLAN llm unavailable: %s", exc)
            return self._degraded(baseline_floor, trace, est_tokens, reason=str(exc))

        checklist = Checklist(items=items)
        queries = sub_queries[: self._cfg.max_sub_queries] or [query]
        # PLAN 完成 → 推送信息点清单，前端即可先看到「拆解出哪些信息点」。
        _progress("deep_plan", 25, live_detail("plan", checklist, trace))

        evidence: dict[str, EvidenceItem] = {}
        pinned_ids: set[str] = set()
        conflicting_ids: set[str] = set()
        sufficient = False
        # 软项：SEA 的非关键 gap，仅入「思考过程」展示，不进正文告警（不堆告警墙）。
        soft_gaps: list[str] = []
        # 已开放式发现并入 checklist 的 aspect 累计数（受 max_discovered_total 限）。
        discovered_total = 0

        for rnd in range(1, self._cfg.max_rounds + 1):
            round_pct = min(30 + rnd * 15, 80)
            session = current_evidence_session.get()
            doc_searches = session.drain_doc_searches(limit=4) if session is not None else []

            # 2a-2e 检索 → pinned 保护 → rerank+cutoff → 累积证据（round1 并入 baseline）。
            kept_ids = await self._gather_round(
                collection,
                query,
                queries,
                scope,
                baseline_floor,
                evidence,
                pinned_ids,
                include_baseline=baseline_outcome if rnd == 1 else None,
                labels_cache=labels_cache,
                doc_searches=doc_searches,
            )

            # 2f SEA。每条证据标注来源文档，防跨文档知识串线。
            ev_items = list(evidence.values())
            sea_labels = await self._labels(
                (it.chunk.doc_id for it in ev_items), labels_cache
            )
            try:
                sea, round_calls, round_tokens = await self._llm_json(
                    build_sea_prompt(
                        query,
                        checklist,
                        ev_items,
                        self._cfg.sea_evidence_clip,
                        sea_labels,
                        max_next_queries=self._cfg.max_sub_queries,
                        lang=lang,
                    ),
                    SEA_SYSTEM[lang],
                    parse_sea,
                    lang,
                )
            except JsonContractError as exc:
                # calls/tokens 来自异常上携带的重试耗尽前真实消费，不再硬编码为 1/0。
                sea, round_calls, round_tokens = SeaResult(sufficient=False), exc.calls, exc.tokens
            except Exception as exc:  # LLM 调用异常 → 回退 baseline。
                logger.warning("deep_thinking SEA llm unavailable: %s", exc)
                return self._degraded(baseline_floor, trace, est_tokens, reason=str(exc))

            session = current_evidence_session.get()
            if session:
                session.request_actions(sea.actions)
                for coverage in sea.coverage:
                    for cid in coverage.supporting_chunk_ids:
                        if cid in session.chunks:
                            session.edges.append({"source": coverage.checklist_id, "target": cid,
                                                  "kind": coverage.status,
                                                  "provenance": "SEA"})
            checklist.apply_satisfied(sea.satisfied_ids)
            self._apply_coverage(checklist, sea)
            conflicting_ids |= sea.conflicting_chunk_ids
            for gap in sea.gaps:
                if gap not in soft_gaps:
                    soft_gaps.append(gap)
            fallback_refine_gaps = self._checklist_refine_gaps(checklist)
            # 开放式发现：新 aspect 追加为非 critical checklist 项，**不进** soft_missing/告警。
            round_discovered = self._absorb_discovered(checklist, sea.discovered, discovered_total)
            discovered_total += len(round_discovered)
            sufficient = sea.sufficient
            est_tokens += round_tokens
            calls_used += round_calls
            trace.append(
                RoundTrace(
                    round=rnd,
                    queries=list(queries),
                    gaps=list(sea.gaps or fallback_refine_gaps),
                    discovered=round_discovered,
                    kept_chunk_ids=kept_ids,
                    llm_calls=round_calls,
                    est_tokens=round_tokens,
                )
            )
            # 本轮 SEA 审计完成 → 增量推送该轮 trace，前端逐轮可见推演过程。
            _progress(f"deep_round_{rnd}", round_pct, live_detail("round", checklist, trace))

            # 2g 收敛 / 预算安全阀。关键项都满足且 SEA 判充分即收敛；新发现的方面不再强制追一轮
            # （P32 P3：SEA 几乎每轮都有发现，以前因此多跑一轮）。发现项仍记入 checklist 与 trace。
            converged = sufficient and not self._has_unmet_critical(checklist)
            if converged or rnd == self._cfg.max_rounds or self._over_budget(
                calls_used, est_tokens
            ):
                break

            # 2h 下一轮补检 queries：SEA 已合并给出（较旧 REFINE 每轮省 1 次 LLM 调用）；
            # 若 SEA 已请求文内 search_in_doc 且未给全库 query，则只跑文内定向检索不硬拼全库兜底；
            # 两者皆空才终止循环。
            has_doc_searches = bool(session and session.doc_search_requests)
            queries = (
                []
                if has_doc_searches and not sea.next_queries
                else self._next_round_queries(sea, round_discovered, fallback_refine_gaps)
            )
            if not queries and not has_doc_searches:
                break

        # 阶段3：循环后一次性过滤非 pinned 的 conflicting；只有无证据才硬降级。
        _progress("deep_finalize", 90, live_detail("finalize", checklist, trace))
        supported_ids = self._supported_chunk_ids(checklist)
        final = await self._select_final(
            evidence,
            pinned_ids,
            conflicting_ids,
            self._cfg.max_final_evidence,
            supported_ids=supported_ids,
            labels_cache=labels_cache,
        )
        if not final:
            return self._degraded(
                baseline_floor, trace, est_tokens,
                checklist=checklist,
                reason="no final evidence",
            )
        # 关键检查项未满足是硬缺失（代表回答必需的信息点真缺）——计入正文告警。
        hard_notes: list[str] = []
        for item in checklist.items:
            if item.critical and not item.satisfied:
                text = item.why_missing or item.text
                msg = f"Critical checklist item not satisfied: {text}"
                if msg not in hard_notes:
                    hard_notes.append(msg)

        # 阶段4：答案级 verification 闭环（可选）。合成 draft → 校验 → 不合格补检再合成。
        # verify_missing=硬项（计入正文告警）；verify_notes=软项（仅入「思考过程」展示）。
        answer: str | None = None
        answer_generation_status = ""
        verified = False
        verify_missing: list[str] = list(hard_notes)
        verify_notes: list[str] = list(soft_gaps)
        if self._cfg.verify_enabled:
            try:
                (
                    answer, answer_generation_status, qualified, v_hard, v_soft, final, est_tokens
                ) = await self._run_verification(
                    collection,
                    query,
                    final_question,
                    answer_language,
                    scope,
                    final,
                    evidence,
                    pinned_ids,
                    conflicting_ids,
                    est_tokens,
                    labels_cache,
                    supported_ids=supported_ids,
                )
                verify_missing = self._merge_missing(hard_notes, v_hard)
                verify_notes = self._merge_missing(soft_gaps, v_soft)
                verified = qualified and not verify_missing
            except Exception as exc:  # 兜底：verify 任何异常都不打崩，退回 api.ask 合成。
                logger.warning("deep_thinking verification failed: %s", exc)
                answer, answer_generation_status, verified = None, "", False
                verify_missing, verify_notes = list(hard_notes), list(soft_gaps)

        return DeepThinkingOutcome(
            evidence=final,
            checklist=checklist,
            trace=trace,
            degraded=False,
            actual_mode=base_mode,
            est_total_tokens=est_tokens,
            answer=answer,
            answer_generation_status=answer_generation_status,
            verified=verified,
            verify_missing=verify_missing,
            verify_notes=verify_notes,
        )

    # ── 内部 helper ─────────────────────────────────────────
    async def _labels(
        self, doc_ids: Iterable[str], cache: dict[str, str]
    ) -> dict[str, str]:
        """document_labels 的跨轮缓存：只对缓存缺失的 doc_id 查库，返回整个缓存映射。

        返回值是 doc_id → 标签的超集映射，调用方按 doc_id 查找不受多余键影响。
        """
        missing = [d for d in {x for x in doc_ids if x} if d not in cache]
        if missing:
            cache.update(await self._retrieval.document_labels(missing))
        return cache

    def _next_round_queries(
        self,
        sea: SeaResult,
        round_discovered: list[str],
        fallback_refine_gaps: list[str],
    ) -> list[str]:
        """SEA 合并输出的补检 query 优先；缺失时用确定性 gap 链兜底（0 次 LLM）。

        兜底链与旧 REFINE 输入同源：discovered aspect 文本 → typed coverage 缺口
        （gap_query 本身即可检索）→ SEA gaps → checklist 反推。保序去重截断；
        全空返回空列表，由调用方终止循环（等价旧 REFINE JsonContractError break）。
        """
        if sea.next_queries:
            return sea.next_queries[: self._cfg.max_sub_queries]
        fallback = round_discovered + (
            self._refine_gaps(sea) or sea.gaps or fallback_refine_gaps
        )
        out: list[str] = []
        for q in fallback:
            if q and q not in out:
                out.append(q)
        return out[: self._cfg.max_sub_queries]

    @staticmethod
    def _merge_missing(first: list[str], second: list[str]) -> list[str]:
        merged: list[str] = []
        for item in first + second:
            if item and item not in merged:
                merged.append(item)
        return merged

    @staticmethod
    def _supported_chunk_ids(checklist: Checklist) -> set[str]:
        return {
            cid
            for item in checklist.items
            if item.status == "supported"
            for cid in item.supporting_chunk_ids
        }

    @staticmethod
    def _has_unmet_critical(checklist: Checklist) -> bool:
        """只要 critical 项未被 SEA/coverage 支持，就不能把本轮视为真正收敛。"""
        return any(item.critical and not item.satisfied for item in checklist.items)

    @staticmethod
    def _checklist_refine_gaps(checklist: Checklist) -> list[str]:
        """SEA 未给 gaps 时，从未满足的 critical/coverage 项反推可检索补检输入。"""
        gaps: list[str] = []
        for item in checklist.items:
            status = item.status.lower()
            needs_refine = status in {"partial", "missing", "contradicted"} or (
                item.critical and not item.satisfied
            )
            if not needs_refine:
                continue
            pieces = [
                " ".join(item.search_hints[:3]),
                item.evidence_type,
                item.why_missing or item.next_action,
                item.text,
            ]
            text = " | ".join(piece for piece in pieces if piece)
            if text and text not in gaps:
                gaps.append(text)
        return gaps

    @staticmethod
    def _apply_coverage(checklist: Checklist, sea: SeaResult) -> None:
        """把 SEA coverage matrix 回填到 checklist，供 trace/API 展示与关键项判定复用。"""
        by_id = {item.id: item for item in checklist.items}
        for coverage in sea.coverage:
            item = by_id.get(coverage.checklist_id)
            if item is None:
                continue
            item.status = coverage.status
            item.supporting_chunk_ids = list(coverage.supporting_chunk_ids)
            item.confidence = coverage.confidence
            item.why_missing = coverage.why_missing
            item.next_action = coverage.next_action
            if coverage.status == "supported":
                item.satisfied = True

    @staticmethod
    def _refine_gaps(sea: SeaResult) -> list[str]:
        """优先把 typed coverage 缺口转为 REFINE 输入；旧格式无 coverage 时返回空。"""
        gaps: list[str] = []
        for coverage in sea.coverage:
            if coverage.status not in {"partial", "missing", "contradicted"}:
                continue
            pieces = [
                coverage.gap_type or coverage.next_action,
                coverage.gap_query or coverage.why_missing,
            ]
            text = "：".join(piece for piece in pieces if piece)
            if text and text not in gaps:
                gaps.append(text)
        return gaps

    def _absorb_discovered(
        self,
        checklist: Checklist,
        discovered: list[SeaDiscoveredItem],
        total_so_far: int,
    ) -> list[str]:
        """把 SEA 新发现的 aspect 去重后追加为非 critical checklist 项（双重上限约束）。

        返回本轮真正新增的 aspect 文本（供 trace 与 REFINE 深挖）。这些项是探索性的，
        **不进** soft_missing/verify_missing/正文告警，避免开放式深挖重造告警墙。
        """
        existing = {item.text.strip() for item in checklist.items}
        added: list[str] = []
        remaining = self._cfg.max_discovered_total - total_so_far
        for item in discovered:
            if len(added) >= self._cfg.max_discovered_per_round or len(added) >= remaining:
                break
            text = item.text.strip()
            if not text or text in existing:
                continue
            existing.add(text)
            checklist.items.append(
                ChecklistItem(
                    id=f"d{total_so_far + len(added) + 1}",
                    text=text,
                    critical=False,
                    origin="discovered",
                    status="missing",
                    search_hints=list(item.search_hints),
                    why_missing=item.why_relevant,
                )
            )
            added.append(text)
        return added

    async def _gather_corpus(
        self,
        collection: str,
        queries: list[str],
        scope: RetrievalScope | None,
    ) -> list[tuple[str, RetrievalOutcome]]:
        """并发执行全库 sub_queries 检索；单条失败跳过，全失败上抛首个异常。"""
        await self._retrieval.prefetch_query_embeddings(queries)
        outcomes = await asyncio.gather(
            *(
                self._retrieval.retrieve_with_outcome(
                    collection, q, self._cfg.wide_top_k, scope
                )
                for q in queries
            ),
            # 单个 sub_query 瞬断（embedding 超时/向量库抖动）不应废掉整轮推演：
            # 失败的跳过并降级，全军覆没且无 baseline 时才向上抛。
            return_exceptions=True,
        )
        results: list[tuple[str, RetrievalOutcome]] = []
        for q, oc in zip(queries, outcomes):
            if isinstance(oc, asyncio.CancelledError):
                raise oc
            if isinstance(oc, BaseException):
                logger.warning("Sub-query retrieval failed, skipping %r: %s", q, oc)
            else:
                results.append((q, oc))
        if not results and outcomes:
            first_failure = next(oc for oc in outcomes if isinstance(oc, BaseException))
            raise first_failure
        return results

    async def _gather_round(
        self,
        collection: str,
        query: str,
        queries: list[str],
        scope: RetrievalScope | None,
        baseline_floor: list[DocumentChunk],
        evidence: dict[str, EvidenceItem],
        pinned_ids: set[str],
        *,
        include_baseline: RetrievalOutcome | None,
        labels_cache: dict[str, str] | None = None,
        doc_searches: list[tuple[str, str, str]] | None = None,
    ) -> list[str]:
        """一轮检索：sub_queries 与文内检索 → pinned 保护 → 排序+cutoff → 累积进 evidence。

        pinned（anchor_hit）与 baseline_floor 无条件保留；非 pinned 以「每个 sub_query 的
        rrf_score 取 max」为主排序信号（reranker 可缺席），再经 cutoff。返回本轮保留的
        chunk_id 列表（供 trace）。
        """
        # 多个 sub_query 与 doc_searches 彼此独立 → 并发执行（纯提速、不改语义；gather 保序）。
        query_outcomes: list[tuple[str, RetrievalOutcome]] = []
        if include_baseline is not None:
            query_outcomes.append((query, include_baseline))
        doc_outcomes: list[tuple[str, RetrievalOutcome]] = []
        top_doc_hits: list[str] = []
        if queries and doc_searches:
            corpus_task = self._gather_corpus(collection, queries, scope)
            doc_task = retrieve_doc_searches(
                self._retrieval, collection, doc_searches, top_k=6
            )
            corpus_outcomes, (doc_outcomes, top_doc_hits) = await asyncio.gather(
                corpus_task, doc_task
            )
            query_outcomes.extend(corpus_outcomes)
        elif queries:
            query_outcomes.extend(await self._gather_corpus(collection, queries, scope))
        elif doc_searches:
            doc_outcomes, top_doc_hits = await retrieve_doc_searches(
                self._retrieval, collection, doc_searches, top_k=6
            )
        for _dq, oc in doc_outcomes:
            query_outcomes.append((_dq, oc))
            for chunk in oc.chunks:
                evidence.setdefault(chunk.chunk_id, EvidenceItem(chunk, "doc_search"))
        session = current_evidence_session.get()
        if session is not None:
            if top_doc_hits:
                session.mark_doc_search_hits(top_doc_hits)
            session.absorb(query_outcomes)
            # 结构锚点（题目点名的表 / 节）无条件保留：以前会话路径从不填 pinned_ids，锚点保护失效。
            for _q, oc in query_outcomes:
                for chunk in oc.chunks:
                    sig = oc.per_chunk_signals.get(chunk.chunk_id)
                    if sig and sig.anchor_hit:
                        pinned_ids.add(chunk.chunk_id)
                        evidence.setdefault(
                            chunk.chunk_id, EvidenceItem(chunk, "structural_anchor")
                        )
            # 仅从本轮新增查询池选出新增候选并入 evidence，避免后续轮次被前几轮的 12+ 个旧查询饿死。
            round_queries = [q for q, _ in query_outcomes]
            cache = labels_cache if labels_cache is not None else {}
            doc_labels = await self._labels((c.doc_id for c in session.chunks.values()), cache)
            store = getattr(self._retrieval, "_source_store", None)
            selected = await session.select(
                self._reranker,
                limit=self._cfg.deep_keep,
                weight=self._cfg.rerank_weight,
                pinned=pinned_ids,
                preferred=session.doc_search_hits or None,
                queries=round_queries,
                doc_labels=doc_labels,
                source_store=store,
            )
            if store is not None:
                selected = await session.expand(selected, store, limit=self._cfg.deep_keep)
            for chunk in selected:
                evidence.setdefault(chunk.chunk_id, EvidenceItem(chunk, "aspect_coverage"))
            for chunk in baseline_floor:
                evidence.setdefault(chunk.chunk_id, EvidenceItem(chunk, "baseline_floor"))
            return [c.chunk_id for c in selected]
        candidates: dict[str, DocumentChunk] = {}
        anchor_ids: set[str] = set()
        for _q, oc in query_outcomes:
            for chunk in oc.chunks:
                candidates.setdefault(chunk.chunk_id, chunk)
                sig = oc.per_chunk_signals.get(chunk.chunk_id)
                if sig and sig.anchor_hit:
                    anchor_ids.add(chunk.chunk_id)
        non_pinned = [c for cid, c in candidates.items() if cid not in anchor_ids]
        scored = await rank_candidates(
            query_outcomes, non_pinned, anchor_ids, self._reranker, self._cfg.rerank_weight
        )
        kept = adaptive_cutoff(scored, keep_max=self._cfg.deep_keep)
        for cid in anchor_ids:
            evidence.setdefault(cid, EvidenceItem(candidates[cid], "structural_anchor"))
            pinned_ids.add(cid)
        for chunk in baseline_floor:
            evidence.setdefault(chunk.chunk_id, EvidenceItem(chunk, "baseline_floor"))
        for sc in kept:
            evidence.setdefault(
                sc.chunk.chunk_id, EvidenceItem(sc.chunk, "rerank_score", sc.score)
            )
        return list(anchor_ids) + [sc.chunk.chunk_id for sc in kept]

    async def _select_final(
        self,
        evidence: dict[str, EvidenceItem],
        pinned: set[str],
        conflicting: set[str],
        limit: int,
        supported_ids: set[str] | None = None,
        labels_cache: dict[str, str] | None = None,
    ) -> list[DocumentChunk]:
        session = current_evidence_session.get()
        if session is None:
            return select_final_evidence(evidence, pinned, conflicting, limit)
        effective_pinned = set(pinned) | set(session.requested_reads)
        eligible = set(evidence) - (conflicting - effective_pinned)
        preferred = ((supported_ids or set()) | session.doc_search_hits) & eligible
        cache = labels_cache if labels_cache is not None else {}
        doc_labels = await self._labels((c.doc_id for c in session.chunks.values()), cache)
        store = getattr(self._retrieval, "_source_store", None)
        selected = await session.select(
            self._reranker,
            limit=limit,
            weight=self._cfg.rerank_weight,
            eligible=eligible,
            pinned=effective_pinned,
            preferred=preferred,
            prioritize_recent=True,
            doc_labels=doc_labels,
            source_store=store,
        )
        return await session.expand(selected, store, limit=limit) if store else selected

    async def _run_verification(
        self,
        collection: str,
        retrieval_query: str,
        answer_question: str,
        answer_language: str,
        scope: RetrievalScope | None,
        final: list[DocumentChunk],
        evidence: dict[str, EvidenceItem],
        pinned_ids: set[str],
        conflicting_ids: set[str],
        est_tokens: int,
        labels_cache: dict[str, str] | None = None,
        supported_ids: set[str] | None = None,
    ) -> tuple[str | None, str, bool, list[str], list[str], list[DocumentChunk], int]:
        """合成 draft → 校验 → 不合格则用软项当 gap 补检再合成，受 max_verify_rounds 限。

        返回 (answer, answer_generation_status, qualified, hard_missing, soft_notes,
        final_evidence, est_tokens)。qualified = supported ∧ complete ∧ 无硬违规
        （partial/info_gap 不阻塞）。合成不可用 → answer=None（退回 api.ask）；
        校验不可用 → 用 draft、qualified=False。answer_generation_status 为最后一次
        合成的 GenerationResult.status，供 api.ask 决定是否给用户加提示
        （reasoning_only/length/content_filter 等）。
        """
        answer = ""
        status = ""
        hard: list[str] = []
        soft: list[str] = []
        # 已校验过的最好一稿。final 与答案的 [n] 编号绑定，必须与答案一起返回。
        best: _Draft | None = None
        cache = labels_cache if labels_cache is not None else {}
        lang = prompt_lang(answer_language, answer_question)
        session = current_evidence_session.get()
        for vround in range(self._cfg.max_verify_rounds + 1):
            # 每条证据标注来源文档，合成与校验同享，防跨文档知识串线（跨轮缓存）。
            source_labels = await self._labels((c.doc_id for c in final), cache)
            try:
                draft = await synthesize_answer(
                    self._llm,
                    answer_question,
                    final,
                    answer_language,
                    style="deep",
                    source_labels=source_labels,
                )
            except Exception as exc:  # 合成 LLM 不可用 → 有已校验的上一稿就用它，
                # 否则让 api.ask 兜底合成。
                logger.warning("deep_thinking synth-for-verify unavailable: %s", exc)
                if best is not None:
                    return (*best.to_return(), est_tokens)
                return None, "", False, hard, soft, final, est_tokens
            status = draft.status
            if not draft.text:
                if best is not None:
                    return (*best.to_return(), est_tokens)
                return None, status, False, hard, soft, final, est_tokens
            answer = draft.text
            est_tokens += _est_tokens(answer_question, answer, *(chunk.text for chunk in final))
            try:
                verify_result, _, vtokens = await self._llm_json(
                    build_verify_prompt(
                        answer_question,
                        answer,
                        final,
                        self._cfg.verify_evidence_clip,
                        source_labels,
                        lang=lang,
                    ),
                    VERIFY_SYSTEM[lang],
                    parse_verify,
                    lang,
                )
                est_tokens += vtokens
            except JsonContractError as exc:
                est_tokens += exc.tokens
                if session is not None:
                    session.verify_rounds.append({
                        "round": vround + 1,
                        "draft_chars": len(answer),
                        "draft_head": answer[:600],
                        "evidence_ids": [c.chunk_id for c in final],
                        "kept": best is None,
                        "verify_error": str(exc),
                    })
                if best is not None:
                    return (*best.to_return(), est_tokens)
                return answer, status, False, [], [], final, est_tokens
            except Exception as exc:  # 校验 LLM 不可用 → 有已校验的上一稿就用它，
                # 否则用 draft、标记未校验。
                logger.warning("deep_thinking VERIFY llm unavailable: %s", exc)
                if session is not None:
                    session.verify_rounds.append({
                        "round": vround + 1,
                        "draft_chars": len(answer),
                        "draft_head": answer[:600],
                        "evidence_ids": [c.chunk_id for c in final],
                        "kept": best is None,
                        "verify_error": str(exc),
                    })
                if best is not None:
                    return (*best.to_return(), est_tokens)
                return answer, status, False, [], [], final, est_tokens
            hard = verify_result.hard_missing
            soft = verify_result.soft_notes
            qualified = verify_result.supported and verify_result.complete and not hard
            current = _Draft(
                answer=answer,
                status=status,
                qualified=qualified,
                hard_missing=hard,
                soft_notes=soft,
                evidence=final,
                is_refusal=verify_result.is_refusal,
                has_contradiction=bool(verify_result.contradictions),
            )
            # 补检后的一稿只在不比上一稿差时替换它（P32 P4 / P44 防空洞拒答覆写）。
            kept_current = best is None or not _worse_draft(current, best)
            if kept_current:
                best = current
            # 补检词只用校验给出的信息缺口与硬缺失（P32 P4）：partial_claims 是答案里
            # 「部分有据」的断言句，不是检索词，以前也被拿去补检。
            recheck_gaps = list(dict.fromkeys(verify_result.info_gaps + hard))
            if session is not None:
                session.verify_rounds.append({
                    "round": vround + 1,
                    "draft_chars": len(answer),
                    "draft_head": answer[:600],
                    "evidence_ids": [c.chunk_id for c in final],
                    "supported": verify_result.supported,
                    "complete": verify_result.complete,
                    "is_refusal": verify_result.is_refusal,
                    "qualified": qualified,
                    "hard_missing": list(hard),
                    "info_gaps": list(verify_result.info_gaps),
                    "partial_claims": list(verify_result.partial_claims),
                    "kept": kept_current,
                    "recheck_queries": (
                        list(recheck_gaps[: self._cfg.max_sub_queries]) if not qualified else []
                    ),
                })
            if qualified or vround == self._cfg.max_verify_rounds or not recheck_gaps:
                return (*best.to_return(), est_tokens)
            # 不合格且有轮次 + 有补充方向：用 gap 补检（标题命中时同步做文内定向检索）。
            doc_searches = (
                _matched_doc_searches(
                    final, source_labels, recheck_gaps, session.executed_doc_searches, limit=2
                )
                if session is not None
                else []
            )
            if session is not None and doc_searches:
                for cid, doc_id, gap in doc_searches:
                    session.executed_doc_searches.add((doc_id, gap.casefold()))
                    session.edges.append({
                        "source": cid,
                        "kind": "search_in_doc",
                        "query": gap,
                        "reason": "verify_gap_match",
                    })
            await self._gather_round(
                collection,
                retrieval_query,
                recheck_gaps[: self._cfg.max_sub_queries],
                scope,
                [],
                evidence,
                pinned_ids,
                include_baseline=None,
                labels_cache=cache,
                doc_searches=doc_searches,
            )
            new_final = await self._select_final(
                evidence,
                pinned_ids,
                conflicting_ids,
                self._cfg.max_final_evidence,
                supported_ids=supported_ids,
                labels_cache=cache,
            )
            # 补检后最终入围证据与上一轮完全一致时，说明未捞到有效新证据：
            # 若上一轮已是无硬违规的资料不足拒答，直接返回 best，避免冗余再合成/再校验。
            if (
                {c.chunk_id for c in new_final} == {c.chunk_id for c in final}
                and verify_result.is_refusal
                and verify_result.supported
                and not hard
            ):
                return (*best.to_return(), est_tokens)
            final = new_final
        if best is not None:
            return (*best.to_return(), est_tokens)
        return answer, status, False, hard, soft, final, est_tokens

    async def _llm_json(
        self, prompt: str, system: str, parse_fn: Callable[[str], T], lang: PromptLang
    ) -> tuple[T, int, int]:
        """薄委派到公共 llm_json_call（与 enhanced_recall 共用调用纪律）。

        重试提醒与提示词同语言。
        """
        return await llm_json_call(
            self._llm, prompt, system, parse_fn, self._cfg.json_max_retries,
            retry_suffix=JSON_RETRY_SUFFIX[lang],
        )

    def _over_budget(self, calls_used: int, est_tokens: int) -> bool:
        """call_budget 以全局 calls_used（PLAN+SEA 真实调用数，REFINE 已并入 SEA）为准，
        替代旧的「仅 trace 内 SEA 调用」口径，避免安全阀名义与实际不一致。VERIFY/合成
        的调用另由 max_verify_rounds 限界，不计入本闸门。"""
        return calls_used >= self._cfg.call_budget or est_tokens >= self._cfg.token_budget

    def _degraded(
        self,
        baseline_floor: list[DocumentChunk],
        trace: list[RoundTrace],
        est_tokens: int,
        checklist: Checklist | None = None,
        reason: str = "",
    ) -> DeepThinkingOutcome:
        """统一回退：final_evidence 严格等于 baseline_floor（不带入探索证据）。"""
        return DeepThinkingOutcome(
            evidence=list(baseline_floor),
            checklist=checklist or Checklist(),
            trace=trace,
            degraded=True,
            actual_mode=MODE_DEGRADED,
            est_total_tokens=est_tokens,
            degraded_reason=reason,
        )


__all__ = ["DeepThinkingOrchestrator"]
