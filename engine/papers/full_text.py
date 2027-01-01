"""登记通过的外部来源 → 交给回答模型的证据（managers 层）。

为何存在：以前回答模型只看到登记时抄下的一到三句，判断不了方法和条件。现在先选后读：模型登记了要引用
哪几篇，代码才去读这几篇的开放全文（不多调用模型），把整段摘要与最相关的几段正文交给它；读不到的
标明「仅摘要」，合成提示据此不许推断方法与细节。

读全文走 `read_open_pdf` 工具并记进账本（参数 `for` 写明是为哪条来源读的），所以证据同样能回到
原文。同一篇的几份证据共用一个来源编号（E1），来源栏里仍是一篇。
"""
from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from engine.domain.tool_calls import Block, Citation, ToolCall, normalize_text, source_id
from engine.domain.tool_specs import READ_OPEN_PDF_SPEC

if TYPE_CHECKING:
    from engine.papers.tool_distributor import ToolSession

READ_TOOL = READ_OPEN_PDF_SPEC.name
# 一次回答最多读几篇、每篇取几段（控制上下文长度与等待时间的假设值）。
MAX_READ = 6
PASSAGES = 2
# 来源的依据：正文段落 / 摘要（同一篇另有正文段落）/ 只有摘要。
FULL_TEXT = "full_text"
ABSTRACT = "abstract"
ABSTRACT_ONLY = "abstract_only"

_ABSTRACT_RE = re.compile(r"^Abstract: (.+)", re.M | re.S)
_PDF_RE = re.compile(r"^Open-access PDF: (\S+)", re.M)


@dataclass(frozen=True)
class Evidence:
    """交给回答模型的一份证据。page 是 PDF 页序，label 是印刷页码（不确定时为空）。"""

    citation: Citation
    text: str
    basis: str
    page: int | None = None
    label: str = ""


def reading_for(calls: Sequence[ToolCall], ord_: int) -> ToolCall | None:
    """为这条来源读全文的那次调用。"""
    return next((c for c in calls if c.tool == READ_TOOL
                 and c.arguments.get("for") == source_id(ord_)), None)


async def gather_evidence(session: ToolSession, citations: Sequence[Citation],
                          question: str) -> list[Evidence]:
    """读这些来源的全文（并行），按登记顺序交回证据。读不到不算失败。"""
    if session.offers(READ_TOOL):
        todo = [(c, args) for c in citations
                if (args := _reading_arguments(session, c, question)) is not None][:MAX_READ]
        await asyncio.gather(*(session.call(READ_TOOL, args) for _c, args in todo))
    return [e for c in citations for e in evidence_of(list(session.calls.values()), c)]


def _reading_arguments(session: ToolSession, citation: Citation,
                       question: str) -> dict[str, object] | None:
    source = _source_call(list(session.calls.values()), citation)
    if source is None or source.tool == READ_TOOL:      # 模型自己已经读过这一篇
        return None
    identifier = str(citation.fields.get("identifier") or "")
    found = _PDF_RE.search(source.blocks[citation.block].text)
    if not identifier and found is None:
        return None
    wanted = session.look_for.get(citation.ord, "")
    return {"for": source_id(citation.ord), "identifier": identifier,
            "url": found[1] if found else "", "title": str(citation.fields.get("title") or ""),
            "query": " ".join(t for t in (wanted or question, citation.passage) if t),
            "passages": PASSAGES}


def evidence_of(calls: Sequence[ToolCall], citation: Citation) -> list[Evidence]:
    """一条来源的全部证据：摘要在前，正文段落按页排在后。只读账本，随时可以重算。"""
    source = _source_call(calls, citation)
    origin = source.blocks[citation.block] if source else Block(citation.passage)
    if source is not None and source.tool == READ_TOOL:
        if citation.page is None:
            return [Evidence(citation, _with_quote(_abstract(origin), citation), ABSTRACT_ONLY)]
        return [Evidence(citation, origin.text, FULL_TEXT, origin.page, origin.label)]
    reading = reading_for(calls, citation.ord)
    blocks = reading.blocks if reading is not None and not reading.is_error else []
    passages = [b for b in blocks if b.page is not None]
    abstract = max((_abstract(b) for b in (*blocks, origin) if b.page is None), key=len)
    return [
        Evidence(citation, _with_quote(abstract, citation),
                 ABSTRACT if passages else ABSTRACT_ONLY),
        *(Evidence(citation, b.text, FULL_TEXT, b.page, b.label) for b in passages),
    ]


def _source_call(calls: Sequence[ToolCall], citation: Citation) -> ToolCall | None:
    return next((c for c in calls if c.call_id == citation.call_id
                 and citation.block < len(c.blocks)), None)


def _abstract(block: Block) -> str:
    found = _ABSTRACT_RE.search(block.text)
    return found[1].strip() if found else ""


def _with_quote(abstract: str, citation: Citation) -> str:
    """登记的那句不在摘要里时补上（它可能抄自题录的别处，或来自另一个库的摘要）。"""
    if normalize_text(citation.passage) in normalize_text(abstract):
        return abstract
    return f"{citation.passage}\n{abstract}".strip()


__all__ = ["ABSTRACT", "ABSTRACT_ONLY", "FULL_TEXT", "MAX_READ", "READ_TOOL", "Evidence",
           "evidence_of", "gather_evidence", "reading_for"]
