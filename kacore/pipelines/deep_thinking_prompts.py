"""Deep Thinking 各 LLM 步骤的 prompt 模板与严格 JSON 解析（pipelines 层）。

为何独立成文件：把 PLAN / SEA / VERIFY 各步的 prompt 与解析契约集中，使
orchestrator 只关心控制流。解析失败抛 JsonContractError（与「LLM 调用异常」区分）——
前者由 orchestrator 重试/按步降级，后者触发 baseline 回退。

v0.30.0 起 REFINE 并入 SEA：SEA 在 sufficient=false 时直接给出下一轮补检
next_sub_queries（每个未收敛轮省一次 LLM 调用），独立 REFINE 步骤已删除。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kacore.domain.deep_thinking import ChecklistItem
from kacore.pipelines.answer_synthesis import source_context_tag
from kacore.pipelines.evidence_actions import ACTION_GUIDANCE, parse_actions
from kacore.pipelines.evidence_views import evidence_text
from kacore.pipelines.prompt_language import PromptLang

if TYPE_CHECKING:
    from kacore.domain.deep_thinking import Checklist, EvidenceItem
    from kacore.domain.models import DocumentChunk

# 单条证据注入 prompt 时的文本截断长度，防止 prompt 体积随证据线性膨胀。
_EVIDENCE_TEXT_CLIP = 320


class JsonContractError(ValueError):
    """LLM 有响应但 JSON 不符合契约（缺字段/非对象/无法解析）。

    与 LLM 调用异常（generate 抛出）语义不同：本错误可重试/按步降级，调用异常则回退。

    calls/tokens/measurement 由 `llm_json.llm_json_call` 在重试耗尽后回填，记录本次
    调用（含全部失败重试）实际消耗的调用次数与 token 量，避免调用方在 except 分支里
    把「解析失败」误当作「零消费」（见 ingest-evidence-upgrade-plan.md 的重试丢失量契约
    差异）。parse_fn 内部直接抛出、不经 llm_json_call 包装时保持 0/'estimated' 默认值。
    """

    def __init__(
        self,
        message: str,
        *,
        calls: int = 0,
        tokens: int = 0,
        measurement: str = "estimated",
    ) -> None:
        super().__init__(message)
        self.calls = calls
        self.tokens = tokens
        self.measurement = measurement


def _str_list(value: Any) -> list[str]:
    """宽容解析 LLM 输出中的字符串列表；非列表按单个字符串处理。"""
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _dedup(items: list[str]) -> list[str]:
    """保序去重非空字符串。"""
    out: list[str] = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out


# ── 通用 JSON 抽取 ──────────────────────────────────────────
def extract_json_object(raw: str) -> dict[str, Any]:
    """从 LLM 原始输出中抽取首个 JSON 对象。

    容忍 ```json fence 包裹与前后说明文字：去 fence 后截取首个 '{' 到末个 '}'。
    无法定位或解析失败、根非对象 → JsonContractError。
    """
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise JsonContractError("no JSON object found")
    try:
        obj = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise JsonContractError(str(exc)) from exc
    if not isinstance(obj, dict):
        raise JsonContractError("JSON root is not an object")
    return obj


# ── PLAN：分解 + checklist（合并单次调用）──────────────────
PLAN_SYSTEM: dict[PromptLang, str] = {
    "zh": (
        "你是研究规划助手。把用户问题拆为可验证的信息点清单、检索子查询和证据计划。"
        "优先识别关键实体、时间范围、术语、章节/图表锚点和必须找到的证据类型。"
        "只输出 JSON，不要任何额外文字。"
    ),
    "en": (
        "You are a research-planning assistant. Break the user's question into a checklist of "
        "verifiable information points, retrieval sub-queries and an evidence plan. Prioritize "
        "identifying key entities, time ranges, terms, section/figure/table anchors and the types "
        "of evidence that must be found. Output JSON only, with no extra text."
    ),
}


def build_plan_prompt(query: str, max_sub_queries: int, *, lang: PromptLang) -> str:
    if lang == "en":
        return (
            f"User question: {query}\n\n"
            "Output JSON in this format:\n"
            '{"answer_outline":["key points of the answer structure"],'
            '"must_have_evidence":["types of evidence that must be found"],'
            '"search_hints":["key entities/terms/section anchors"],'
            '"checklist":[{"id":"c1","text":"one information point the answer needs",'
            '"critical":true,'
            '"evidence_type":"definition|direct_quote|comparison|timeline|section_anchor",'
            '"search_hints":["terms usable for retrieval"]}],'
            '"sub_queries":[{"query":"a retrieval query focused on one aspect, with keywords",'
            '"type":"semantic|keyword|anchor"}]}\n'
            "Requirements: give every checklist item a stable id (c1, c2, ...); critical=true "
            "means the question cannot be answered without it; "
            f"give 1-{max_sub_queries} sub_queries that each cover a different aspect; "
            "spread the sub_queries across definition/background, mechanism, comparison, "
            "timeline, section anchors and verbatim evidence; "
            "if the question compares several objects or asks about 'the X shared by A and B', "
            "lay out a mechanism probe for each object separately (e.g. 'the mechanism/design "
            "of A', 'the mechanism/design of B') plus a cross-object comparison probe, so the "
            "concrete mechanisms on both sides are recalled; "
            "if the question concerns 'this set of papers', 'several papers', 'what they discuss "
            "in common', 'a side-by-side comparison' or 'an overview of the literature', the "
            "sub_queries must cover candidate paper titles/years/arXiv ids, dataset names, model "
            "names, method names and table/figure/section anchors, rather than querying a single "
            "generic concept; "
            "do not write the answer, only plan which evidence is needed."
        )
    return (
        f"用户问题：{query}\n\n"
        "请输出 JSON，格式：\n"
        '{"answer_outline":["回答结构要点"],'
        '"must_have_evidence":["必须找到的证据类型"],'
        '"search_hints":["关键实体/术语/章节锚点"],'
        '"checklist":[{"id":"c1","text":"需要回答的一个信息点","critical":true,'
        '"evidence_type":"definition|direct_quote|comparison|timeline|section_anchor",'
        '"search_hints":["可用于检索的术语"]}],'
        '"sub_queries":[{"query":"聚焦某方面且含关键词的检索query","type":"semantic|keyword|anchor"}]}\n'
        f"要求：checklist 每项给稳定 id（c1,c2,...）；critical=true 表示缺它就无法回答；"
        f"sub_queries 给 1~{max_sub_queries} 个、彼此覆盖不同方面；"
        "优先让 sub_queries 分散覆盖：定义/背景、机制、对比、时间线、章节锚点、原文证据；"
        "若问题在比较多个对象或问『A 与 B 共享的 X』，必须为每个对象分别铺机制探针"
        "（如『A 的机制/设计』『B 的机制/设计』），再加跨对象对比探针，确保两侧的具体机制都被召回；"
        "若问题涉及「这批文献」「多篇论文」「共同探讨」「横向对比」「纵观文献」，"
        "sub_queries 必须覆盖候选论文名/年份/arXiv id、数据集名、模型名、"
        "方法名、表格/图/章节锚点，避免只查一个泛化概念；"
        "不要生成答案，只规划需要哪些证据。"
    )


def parse_plan(raw: str) -> tuple[list[ChecklistItem], list[str]]:
    """解析 PLAN 输出为 (checklist items, sub_queries)。两者缺失或空 → JsonContractError。"""
    obj = extract_json_object(raw)
    raw_items = obj.get("checklist")
    raw_queries = obj.get("sub_queries")
    if not isinstance(raw_items, list) or not isinstance(raw_queries, list):
        raise JsonContractError("checklist/sub_queries must be lists")
    items: list[ChecklistItem] = []
    global_hints = _str_list(obj.get("search_hints"))
    for index, entry in enumerate(raw_items):
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("text", "")).strip()
        if not text:
            continue
        item_hints = _str_list(entry.get("search_hints"))
        items.append(
            ChecklistItem(
                id=str(entry.get("id") or f"c{index + 1}"),
                text=text,
                critical=bool(entry.get("critical", False)),
                evidence_type=str(entry.get("evidence_type") or "").strip(),
                search_hints=item_hints or global_hints,
            )
        )
    sub_queries: list[str] = []
    for q in raw_queries:
        if isinstance(q, dict):
            text = str(q.get("query") or q.get("text") or q.get("q") or "").strip()
        else:
            text = str(q).strip()
        if text:
            sub_queries.append(text)
    if not items or not sub_queries:
        raise JsonContractError("empty checklist or sub_queries")
    return items, sub_queries


# ── SEA：结构化充分性审计 ───────────────────────────────────
_SEA_INTRO: dict[PromptLang, str] = {
    "zh": (
        "你是证据审计助手。依据信息点清单审计已收集证据，输出逐项 coverage matrix。"
        "必须区分 supported、partial、missing、contradicted，并指出支撑 chunk、缺口原因、"
        "下一步检索动作和整体是否足以回答。"
        "比较多篇论文或多个对象时，supported 必须满足来源约束："
        "不能用单篇/单来源证据支撑跨论文结论；"
        "若证据来源与断言对象不一致，标为 partial 或 contradicted。"
        "同时主动从已召回证据里发现 checklist 尚未覆盖、但与问题高度相关的新机制/新论点，"
        "列入 discovered_aspects 以供深挖。"
        "若整体不足以回答（sufficient=false），必须同时在 next_sub_queries 给出下一轮补检的"
        "精准检索子查询：query 要可检索，优先包含论文名、方法名、数据集名、模型名、表格名、"
        "图号、章节名或 arXiv id，避免只输出「缺少定义」「缺少对比」这类泛化短语。"
        "只输出 JSON，不要任何额外文字。"
    ),
    "en": (
        "You are an evidence-audit assistant. Audit the collected evidence against the checklist "
        "of information points and output a per-item coverage matrix. "
        "You must distinguish supported, partial, missing and contradicted, and point out the "
        "supporting chunks, the reason for each gap, the next retrieval action and whether the "
        "evidence as a whole is sufficient to answer. "
        "When comparing several papers or objects, supported must respect source constraints: "
        "evidence from a single paper or source cannot support a cross-paper conclusion; if the "
        "evidence's source does not match the object of the claim, mark it partial or "
        "contradicted. "
        "Also proactively discover, in the evidence already retrieved, new mechanisms or "
        "arguments that are highly relevant to the question but not yet covered by the "
        "checklist, and list them in discovered_aspects for deeper exploration. "
        "If the evidence as a whole is not sufficient to answer (sufficient=false), you must also "
        "give precise retrieval sub-queries for the next round in next_sub_queries: each query "
        "must be searchable, preferably containing a paper title, method name, dataset name, "
        "model name, table name, figure number, section name or arXiv id, rather than generic "
        "phrases such as 'missing definition' or 'missing comparison'. "
        "Output JSON only, with no extra text."
    ),
}


@dataclass
class SeaCoverageItem:
    checklist_id: str = ""
    status: str = ""
    supporting_chunk_ids: list[str] = field(default_factory=list)
    confidence: float | None = None
    why_missing: str = ""
    next_action: str = ""
    gap_type: str = ""
    gap_query: str = ""


@dataclass
class SeaDiscoveredItem:
    """SEA 从已召回证据里新发现、checklist 尚未覆盖的探索性 aspect。

    与「答案阻塞缺口」(gaps) 严格区分：discovered 只驱动 REFINE/trace 深挖，
    **不进** soft_missing/verify_missing/正文告警，避免开放式深挖重造告警墙。
    """

    text: str = ""
    why_relevant: str = ""
    search_hints: list[str] = field(default_factory=list)
    gap_type: str = ""


SEA_SYSTEM: dict[PromptLang, str] = {
    lang: _SEA_INTRO[lang] + ACTION_GUIDANCE[lang] for lang in ("zh", "en")
}


@dataclass
class SeaResult:
    satisfied_ids: set[str] = field(default_factory=set)
    gaps: list[str] = field(default_factory=list)
    conflicting_chunk_ids: set[str] = field(default_factory=set)
    sufficient: bool = False
    coverage: list[SeaCoverageItem] = field(default_factory=list)
    discovered: list[SeaDiscoveredItem] = field(default_factory=list)
    # sufficient=false 时 SEA 直接给出的下一轮补检 query（REFINE 已并入 SEA）。
    next_queries: list[str] = field(default_factory=list)
    actions: list[dict[str, str]] = field(default_factory=list)


def build_sea_prompt(
    query: str,
    checklist: Checklist,
    evidence: list[EvidenceItem],
    clip: int = _EVIDENCE_TEXT_CLIP,
    source_labels: dict[str, str] | None = None,
    max_next_queries: int = 4,
    *,
    lang: PromptLang,
) -> str:
    critical_mark = "[关键]" if lang == "zh" else "[critical]"
    empty = "（空）" if lang == "zh" else "(empty)"
    checklist_lines = "\n".join(
        f'- {item.id}{critical_mark if item.critical else ""}: {item.text}'
        for item in checklist.items
    )
    evidence_lines = "\n".join(
        f"[{item.chunk.chunk_id}]{source_context_tag(item.chunk, source_labels, lang)} "
        f"{evidence_text(item.chunk)[:clip]}"
        for item in evidence
    )
    if lang == "en":
        return (
            f"Original question: {query}\n\n"
            f"Checklist of information points:\n{checklist_lines or empty}\n\n"
            "Collected evidence (each line is prefixed with its chunk_id):\n"
            f"{evidence_lines or empty}\n\n"
            "Output JSON in this format:\n"
            '{"coverage":[{"checklist_id":"c1","status":"supported|partial|missing|contradicted",'
            '"supporting_chunk_ids":["chunk_id"],"confidence":0.8,"why_missing":"what is missing",'
            '"next_action":"definition|direct_quote|comparison|timeline|conflict_resolution|section_anchor",'
            '"gap_query":"query for the next retrieval round"}],'
            '"satisfied_ids":["c1"],"gaps":[{"checklist_id":"c2","text":"what is still missing"}],'
            '"discovered_aspects":[{"text":"a new mechanism or argument in the evidence that the '
            'checklist does not cover",'
            '"why_relevant":"why it matters for the question","search_hints":["searchable terms"],'
            '"gap_type":"definition|comparison|section_anchor"}],'
            '"conflicting_chunk_ids":["chunk_id"],"sufficient":false,'
            '"next_sub_queries":[{"query":"retrieval query for the next round",'
            '"type":"definition|direct_quote|comparison|timeline|conflict_resolution|'
            'section_anchor"}],'
            '"actions":[{"kind":"search_in_doc","source_id":"chunk_id",'
            '"query":"in-doc keywords","reason":"missing detail"}]}\n'
            "Use checklist ids for satisfied_ids and the chunk_ids above for "
            "conflicting_chunk_ids; "
            "gaps are blocking gaps that the answer requires but are still missing; "
            "discovered_aspects are new angles in the evidence worth exploring "
            "(do not mix the two; use an empty array when there are none); "
            "set sufficient to true only when the core information points are supported and no "
            "high-value unexplored aspect remains; "
            f"when sufficient=false, next_sub_queries must give 1-{max_next_queries} "
            "focused retrieval queries containing keywords or section/figure/table anchors "
            "(prioritize filling gaps and discovered_aspects, rewriting each gap as a short query "
            "containing a paper title, dataset name, model name, method name, or table or "
            "section anchor), "
            "and when a retrieved document clearly concerns the target entity or topic but lacks "
            "a specific number, date or table row, emit a search_in_doc action on that chunk's "
            "chunk_id (use [] for actions when no action is needed); "
            "when sufficient=true, give an empty array for next_sub_queries; "
            "in multi-source comparison questions, evidence from a single source must not "
            "support a cross-source conclusion; "
            "when the cited object and the source do not match, mark it partial or contradicted; "
            "do not mark as supported a passage that is merely on-topic but cannot support the "
            "claim."
        )
    return (
        f"原始问题：{query}\n\n"
        f"信息点清单：\n{checklist_lines or empty}\n\n"
        f"已收集证据（每条前缀为 chunk_id）：\n{evidence_lines or empty}\n\n"
        "请输出 JSON，格式：\n"
        '{"coverage":[{"checklist_id":"c1","status":"supported|partial|missing|contradicted",'
        '"supporting_chunk_ids":["chunk_id"],"confidence":0.8,"why_missing":"缺什么",'
        '"next_action":"definition|direct_quote|comparison|timeline|conflict_resolution|section_anchor",'
        '"gap_query":"下一轮补检 query"}],'
        '"satisfied_ids":["c1"],"gaps":[{"checklist_id":"c2","text":"还缺什么"}],'
        '"discovered_aspects":[{"text":"证据里出现、清单未覆盖的新机制/论点",'
        '"why_relevant":"为何与问题相关","search_hints":["可检索术语"],'
        '"gap_type":"definition|comparison|section_anchor"}],'
        '"conflicting_chunk_ids":["chunk_id"],"sufficient":false,'
        '"next_sub_queries":[{"query":"下一轮补检的检索query",'
        '"type":"definition|direct_quote|comparison|timeline|conflict_resolution|'
        'section_anchor"}],'
        '"actions":[{"kind":"search_in_doc","source_id":"chunk_id",'
        '"query":"文内关键词","reason":"缺少的细节"}]}\n'
        "satisfied_ids 用清单里的 id；conflicting_chunk_ids 用上面的 chunk_id；"
        "gaps 是「回答必需但仍缺」的阻塞缺口；discovered_aspects 是「证据里值得深挖的新角度」"
        "（两者不要混填，没有就给空数组）；"
        "sufficient 仅当核心信息点已 supported 且无高价值未探索 aspect 时才为 true；"
        f"sufficient=false 时 next_sub_queries 必须给 1~{max_next_queries} 个"
        "聚焦、含关键词或章节/图表锚点的检索 query（优先补 gaps 与 discovered_aspects，"
        "把缺口改写成包含论文名/数据集名/模型名/方法名/表格或章节锚点的短 query）；"
        "若某已检索文档明显对应目标实体/主题但缺精确数字、日期或表格行，应在 actions 中用 "
        "search_in_doc 指定该文档的 chunk_id（无需动作时 actions 给 []）；"
        "sufficient=true 时 next_sub_queries 给空数组；"
        "多来源对比题中，单一来源证据不得支撑跨来源结论；"
        "引用对象与来源不一致时必须标 partial 或 contradicted；"
        "不要把只有主题相关但不能支撑断言的片段标为 supported。"
    )


def parse_sea(raw: str) -> SeaResult:
    """解析 SEA 输出。缺 sufficient 字段 → JsonContractError（核心判据必须有）。"""
    obj = extract_json_object(raw)
    if "sufficient" not in obj:
        raise JsonContractError("missing 'sufficient'")
    coverage: list[SeaCoverageItem] = []
    coverage_satisfied: set[str] = set()
    coverage_conflicts: set[str] = set()
    coverage_gaps: list[str] = []
    for entry in obj.get("coverage", []) or []:
        if not isinstance(entry, dict):
            continue
        checklist_id = str(entry.get("checklist_id") or entry.get("id") or "").strip()
        status = str(entry.get("status") or "").strip().lower()
        supporting_ids = _str_list(entry.get("supporting_chunk_ids"))
        item = SeaCoverageItem(
            checklist_id=checklist_id,
            status=status,
            supporting_chunk_ids=supporting_ids,
            confidence=_float_or_none(entry.get("confidence")),
            why_missing=str(entry.get("why_missing") or "").strip(),
            next_action=str(entry.get("next_action") or "").strip(),
            gap_type=str(entry.get("gap_type") or entry.get("next_action") or "").strip(),
            gap_query=str(entry.get("gap_query") or "").strip(),
        )
        coverage.append(item)
        if checklist_id and status == "supported":
            coverage_satisfied.add(checklist_id)
        if status in {"partial", "missing", "contradicted"}:
            gap_text = item.gap_query or item.why_missing or item.next_action or checklist_id
            if gap_text:
                coverage_gaps.append(gap_text)
        if status == "contradicted":
            coverage_conflicts.update(supporting_ids)
        coverage_conflicts.update(_str_list(entry.get("conflicting_chunk_ids")))
    gaps: list[str] = []
    for entry in obj.get("gaps", []) or []:
        if isinstance(entry, dict):
            text = str(entry.get("text", "")).strip()
        else:
            text = str(entry).strip()
        if text:
            gaps.append(text)
    for gap in coverage_gaps:
        if gap not in gaps:
            gaps.append(gap)
    discovered: list[SeaDiscoveredItem] = []
    for entry in obj.get("discovered_aspects", []) or []:
        if isinstance(entry, dict):
            text = str(entry.get("text", "")).strip()
            if not text:
                continue
            discovered.append(
                SeaDiscoveredItem(
                    text=text,
                    why_relevant=str(entry.get("why_relevant") or "").strip(),
                    search_hints=_str_list(entry.get("search_hints")),
                    gap_type=str(entry.get("gap_type") or "").strip(),
                )
            )
        else:
            text = str(entry).strip()
            if text:
                discovered.append(SeaDiscoveredItem(text=text))
    next_queries: list[str] = []
    for entry in obj.get("next_sub_queries", []) or []:
        if isinstance(entry, dict):
            text = str(entry.get("query") or entry.get("text") or entry.get("q") or "").strip()
        else:
            text = str(entry).strip()
        if text and text not in next_queries:
            next_queries.append(text)
    return SeaResult(
        satisfied_ids={str(x) for x in (obj.get("satisfied_ids") or [])} | coverage_satisfied,
        gaps=gaps,
        conflicting_chunk_ids={str(x) for x in (obj.get("conflicting_chunk_ids") or [])}
        | coverage_conflicts,
        sufficient=bool(obj.get("sufficient", False)),
        coverage=coverage,
        discovered=discovered,
        next_queries=next_queries,
        actions=parse_actions(obj.get("actions")),
    )


# ── VERIFY：答案级 verification（三档支持度 response scoring）──
# 三档：supported（直接支撑）/ partial（部分支持·有据推断，软项不阻塞）/
# unsupported（臆造·矛盾·跨来源张冠李戴，硬违规）。只有硬违规计入告警与降级，
# partial/info_gap 仅供透明展示——根除「部分可支持→全盘否定 + 告警墙」。
VERIFY_SYSTEM: dict[PromptLang, str] = {
    "zh": (
        "你是答案校验助手。逐条审计答案中的断言，区分三档支持度："
        "supported（被证据直接支撑，或基于带 [n] 引用的底层原子事实所做的合法跨段落串联与正确"
        "算术/计数/日期计算）、"
        "partial（证据部分支持或可据证据合理推断、但未被直接断言；"
        "只要答案对其用了明确的 hedge 措辞即视为允许保留，不算违规）、"
        "unsupported（证据完全未触及的臆造、与证据矛盾、或跨来源张冠李戴）。"
        "每条证据都标注了来源文档（来源）：若某断言把某来源文档的发现/方法/局限归到了另一来源，"
        "一律计入 citation_mismatches。"
        "若答案存在算术、日期差、计数错误或自身前后矛盾，一律计入 contradictions 并将 "
        "supported 设为 false。"
        "supported 为整体判据：仅当不存在任何 "
        "unsupported_claims/contradictions/citation_mismatches 时才为 true"
        "（partial 不影响 supported）。"
        "另需判定 is_refusal：答案整体是否以「没有证据/无法确定/资料缺失」拒答而未给出正面答案"
        "（仅当证据直接反驳问题前提时，拒答才可判 complete=true；因资料不足而拒答一律令 "
        "complete=false）。"
        "只输出 JSON，不要任何额外文字。"
    ),
    "en": (
        "You are an answer-verification assistant. Audit the claims in the answer one by one and "
        "distinguish three levels of support: "
        "supported (directly supported by the evidence, including valid cross-passage chaining and "
        "accurate arithmetic, counting, or date calculations derived from [n]-cited atomic facts), "
        "partial (the evidence partly supports it, or it can reasonably be inferred from the "
        "evidence but is not directly stated; as long as the answer words it with clear hedging it "
        "may stay and is not a violation), "
        "unsupported (a fabrication the evidence does not touch at all, a contradiction of the "
        "evidence, or a mis-attribution across sources). "
        "Every evidence item is labeled with its source document (Source): if a claim attributes "
        "the findings, methods or limitations of one source document to another source, always "
        "count it in citation_mismatches. "
        "If the answer contains arithmetic, date-interval, or counting errors, or contradicts "
        "itself, list them in contradictions and set supported to false. "
        "supported is the overall verdict: it is true only when there are no "
        "unsupported_claims/contradictions/citation_mismatches at all "
        "(partial does not affect supported). "
        "Also judge is_refusal: whether the answer overall refuses ('no evidence', 'cannot "
        "determine', 'insufficient context') instead of giving a substantive answer (a refusal "
        "may be complete=true ONLY when the evidence directly contradicts a premise of the "
        "question; a missing-evidence refusal must set complete=false). "
        "Output JSON only, with no extra text."
    ),
}


@dataclass
class VerifyResult:
    """答案校验结果。硬项（违规，阻塞）与软项（透明展示，不阻塞）严格分离。

    hard_missing = 三类硬违规之和（计入告警/触发未通过）；
    soft_notes = partial_claims + info_gaps（仅入思考过程，不堆告警墙、不全盘否定）。
    is_refusal = 答案整体是否为拒答（用于校验闭环防空洞拒答覆写非矛盾作答与空补检短路）。
    """

    supported: bool = False
    complete: bool = False
    is_refusal: bool = False
    # 硬违规（阻塞）。
    unsupported_claims: list[str] = field(default_factory=list)
    citation_mismatches: list[str] = field(default_factory=list)
    contradictions: list[str] = field(default_factory=list)
    # 软项（不阻塞）：partial_claims=有据推断；info_gaps=仍缺、可作补检 query 的信息点。
    partial_claims: list[str] = field(default_factory=list)
    info_gaps: list[str] = field(default_factory=list)

    @property
    def hard_missing(self) -> list[str]:
        return _dedup(self.unsupported_claims + self.citation_mismatches + self.contradictions)

    @property
    def soft_notes(self) -> list[str]:
        return _dedup(self.partial_claims + self.info_gaps)


def build_verify_prompt(
    question: str,
    answer: str,
    evidence: list[DocumentChunk],
    clip: int = _EVIDENCE_TEXT_CLIP,
    source_labels: dict[str, str] | None = None,
    *,
    lang: PromptLang,
) -> str:
    evidence_lines = "\n".join(
        f"[{i + 1}]{source_context_tag(chunk, source_labels, lang)} "
        f"{evidence_text(chunk)[:clip]}"
        for i, chunk in enumerate(evidence)
    )
    schema = (
        '{"supported":true,"complete":true,"is_refusal":false,'
        '"unsupported_claims":[],"citation_mismatches":[],"contradictions":[],'
        '"partial_claims":[],"info_gaps":[]}\n'
    )
    if lang == "en":
        return (
            f"Question: {question}\n\n"
            f"Answer:\n{answer}\n\n"
            f"Evidence (each line is prefixed with its number):\n{evidence_lines or '(empty)'}\n\n"
            f"Output JSON: {schema}"
            "supported: whether there is no fabrication, contradiction, arithmetic/self-"
            "contradiction or cross-source mismatch at all (valid cross-passage synthesis and "
            "correct calculations from [n]-cited facts count as supported; partial does not "
            "affect supported); "
            "complete: whether the answer fully answers the question (a missing-evidence refusal "
            "must set complete=false); "
            "is_refusal: true when the answer overall refuses ('no evidence' / 'cannot "
            "determine') instead of giving a substantive answer; "
            "unsupported_claims: list each fabricated claim that the evidence does not support at "
            "all; "
            "contradictions: list claims conflicting with the evidence, arithmetic/date/counting "
            "errors or self-contradictions; "
            "citation_mismatches: list the claims whose citation number does not match the "
            "evidence, stating the claim, the citation number and the actual source of that "
            "number; "
            "partial_claims: list the claims that the evidence partly supports or that can "
            "reasonably be inferred from it and that the answer already words with hedging "
            "(they may stay; do not put them in unsupported_claims); "
            "info_gaps: list the information points still missing that can directly serve as "
            "next-round retrieval queries; "
            "put claims that are on-topic but not directly verifiable in partial_claims rather "
            "than unsupported_claims."
        )
    return (
        f"问题：{question}\n\n"
        f"答案：\n{answer}\n\n"
        f"证据（每条前缀为编号）：\n{evidence_lines or '（空）'}\n\n"
        f"请输出 JSON：{schema}"
        "supported：是否不存在任何臆造/矛盾/算术或前后自相矛盾/跨来源错配"
        "（基于 [n] 事实的合法跨段综合与正确计算算 supported；partial 不影响 supported）；"
        "complete：是否完整回答了问题（因资料不足而拒答必须设为 false）；"
        "is_refusal：答案整体是否以没有证据或无法确定拒答而非给出正面回答；"
        "unsupported_claims 逐条列出证据完全不支撑的臆造断言；"
        "contradictions 列出与证据冲突的断言、算术/日期/计数错误或自身前后矛盾；"
        "citation_mismatches 列出引用编号与证据不匹配的断言，"
        "格式应说明断言、引用编号和该编号实际来源；"
        "partial_claims 列出『证据部分支持/可据证据合理推断、答案已用 hedge 措辞』的断言"
        "（允许保留，不要塞进 unsupported_claims）；"
        "info_gaps 列出仍缺、可直接作为下一轮补检 query 的信息点；"
        "把『主题相关但不能直接证实』的断言归入 partial_claims 而非 unsupported_claims。"
    )


def parse_verify(raw: str) -> VerifyResult:
    """解析 VERIFY 输出。缺 supported/complete → JsonContractError（核心判据必须有）。

    向后兼容旧契约：旧字段 `missing` 视为 info_gaps，`missing_citations` 并入 citation_mismatches。
    """
    obj = extract_json_object(raw)
    if "supported" not in obj or "complete" not in obj:
        raise JsonContractError("missing 'supported'/'complete'")
    info_gaps: list[str] = []
    for entry in obj.get("info_gaps", obj.get("missing", [])) or []:
        text = str(entry.get("text", "")).strip() if isinstance(entry, dict) else str(entry).strip()
        if text:
            info_gaps.append(text)
    citation_mismatches = _dedup(
        _str_list(obj.get("citation_mismatches")) + _str_list(obj.get("missing_citations"))
    )
    return VerifyResult(
        supported=bool(obj.get("supported", False)),
        complete=bool(obj.get("complete", False)),
        is_refusal=bool(obj.get("is_refusal", False)),
        unsupported_claims=_str_list(obj.get("unsupported_claims")),
        citation_mismatches=citation_mismatches,
        contradictions=_str_list(obj.get("contradictions")),
        partial_claims=_str_list(obj.get("partial_claims")),
        info_gaps=_dedup(info_gaps),
    )


__all__ = [
    "JsonContractError",
    "extract_json_object",
    "PLAN_SYSTEM",
    "SEA_SYSTEM",
    "VERIFY_SYSTEM",
    "SeaCoverageItem",
    "SeaDiscoveredItem",
    "SeaResult",
    "VerifyResult",
    "build_plan_prompt",
    "parse_plan",
    "build_sea_prompt",
    "parse_sea",
    "build_verify_prompt",
    "parse_verify",
]
