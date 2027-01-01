"""合并检索工具（adapters 层）：一次调用并行查所有开着的文献库，交回一份去重、排好序的清单。

为何存在：以前模型自己挑库、自己写查询，同一串词原样发给每个库，结果又各占一份、大量重复。现在
模型只给 `SearchPlan`；应用内的联网补充与 AI 助手（skill）调用的是同一个工具。

三步：
1. 并行检索（各来源按自己的语法编译计划，见 `LiteratureSource.search`）；
2. 取第一步结果共同引用的文献（`cited_together`），与检索结果一起合并；只找某一篇或某位作者时不取；
3. 对要交回的条目按 DOI 核对撤稿、作者写法并补缺字段（`verify`）。
哪一步里哪个来源失败或超时，都只少它那一份，最后一块「Search notes」写明。本文件不写任何来源名。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from engine.common.text_chunks import clip_at_sentence
from engine.domain.literature import Merged, Ranking, Record, merge, parse_plan
from engine.domain.paper_import import doi_key
from engine.domain.tool_calls import Block, ToolResult
from engine.domain.tool_specs import SEARCH_LITERATURE_SPEC
from engine.papers.tools.base import SourcePool, Tool, ToolEnv, no_results, record_block

# 交回几篇；每步最多等几秒（假设值：实测各库多在 2 秒内答复，arXiv 两次之间要隔 3 秒）。
RESULTS = 20
SEARCH_SECONDS = 9.0
FOLLOW_SECONDS = 5.0
VERIFY_SECONDS = 4.0
_NOTES_ROOM = 600
# 有这些字段就按这个顺序写；没列出的（来源自己的编号）不写，省下的字数留给摘要。
_SHOWN = ("Title", "Authors", "Year", "Venue", "Publisher", "Type", "DOI", "arXiv", "PubMed",
          "ISBN", "URL", "Open-access PDF", "Cited by", "Retracted", "Found in", "Abstract")
# 核对时补上的字段；作者则总以登记信息为准：那里姓与名分开，引用才能写成「Rasch and Born」。
_VERIFIED = ("Retracted", "Venue", "Abstract")


class SearchLiterature(Tool):
    spec = SEARCH_LITERATURE_SPEC

    def __init__(self, *, pool: SourcePool | None) -> None:
        self._pool = pool

    @classmethod
    def from_settings(cls, values: Mapping[str, Any], env: ToolEnv) -> SearchLiterature:
        return cls(pool=env.pool)

    async def call(self, arguments: Mapping[str, Any]) -> ToolResult:
        plan = parse_plan(arguments)
        if self._pool is None:
            return ToolResult.error("no literature index is switched on")
        rankings: list[tuple[str, Ranking]] = []
        found: dict[str, list[Record]] = {}
        notes: list[str] = []
        answers = await self._pool(lambda s: s.search(plan), SEARCH_SECONDS)
        for source, answer in answers:
            if isinstance(answer, Exception):
                notes.append(f"{source.label}: no answer ({answer})")
                continue
            rankings += [(source.label, ranking) for ranking in answer]
            found[source.label] = [r for ranking in answer for r in ranking.records]
            if answer:
                notes.append(f"{source.label}: {len(found[source.label])} records")
        if not any(found.values()):
            # 返回 [] 的来源是跳过了这次查询（如 Crossref 不查概念），不算回答过。
            answered = any(answer and not isinstance(answer, Exception) for _, answer in answers)
            if notes and not answered:
                return ToolResult.error("every index failed. " + "; ".join(notes))
            empty = no_results("; ".join(" | ".join(g) for g in plan.concepts) or plan.title)
            return ToolResult([*empty.blocks, *([_notes_block(notes)] if notes else [])])
        followed = await self._pool(
            lambda s: s.cited_together(plan, found.get(s.label, [])), FOLLOW_SECONDS
        ) if plan.concepts else []
        for source, answer in followed:
            if not isinstance(answer, Exception):
                rankings += [(f"{source.label} (cited together)", ranking) for ranking in answer]
        merged = merge(plan, rankings)
        shown = merged[:RESULTS]
        await self._verify(shown)
        notes.append(f"{len(merged)} works after merging, best {len(shown)} shown")
        return ToolResult([*render(shown, self.spec.max_chars or 0), _notes_block(notes)])

    async def _verify(self, shown: Sequence[Merged]) -> None:
        assert self._pool is not None
        dois = [d for d in (doi_key(m.record.text("DOI")) for m in shown) if d]
        for _source, answer in await self._pool(lambda s: s.verify(dois), VERIFY_SECONDS):
            if isinstance(answer, Exception):
                continue
            for item in shown:
                checked = answer.get(doi_key(item.record.text("DOI")))
                if checked is None:
                    continue
                for label in _VERIFIED:
                    if not item.record.text(label) and checked.text(label):
                        item.record.fields[label] = checked.fields[label]
                if checked.text("Authors"):
                    item.record.fields["Authors"] = checked.fields["Authors"]


def _notes_block(notes: Sequence[str]) -> Block:
    return Block("Search notes: " + "; ".join(notes))


def render(items: Sequence[Merged], max_chars: int) -> list[Block]:
    """每篇一块。书目字段完整保留，摘要平分剩下的字数：短摘要全给，长的在句末截断。"""
    heads, abstracts = [], []
    for item in items:
        fields = {**item.record.fields, "Found in": item.found_in}
        if item.record.text("DOI"):
            fields.pop("URL", None)
        heads.append(record_block([(k, fields.get(k)) for k in _SHOWN if k != "Abstract"]).text)
        abstracts.append(record_block([("Abstract", item.record.text("Abstract"))]).text)
    cap = _fair_cap([len(a) for a in abstracts],
                    max_chars - _NOTES_ROOM - sum(len(h) + 1 for h in heads))
    return [Block(f"{head}\n{clip_at_sentence(text, cap)}" if text and cap > 0 else head)
            for head, text in zip(heads, abstracts)]


def _fair_cap(lengths: Sequence[int], room: int) -> int:
    """每段最多给几个字，使总和不超过 room：短的用不完的份额分给长的。"""
    left, rest = max(room, 0), sorted(lengths)
    for i, length in enumerate(rest):
        share = left // (len(rest) - i)
        if length > share:
            return share
        left -= length
    return rest[-1] if rest else 0


__all__ = ["RESULTS", "SearchLiterature", "render"]
