"""arXiv 检索工具（adapters 层）：预印本的书目数据、摘要与 PDF 地址（开放获取）。

arXiv 的使用条款要求请求间隔不少于 3 秒。作者是整名，原样给出。

查询语法的坑：字段前缀只管紧跟的那个词，空格等于「或」——`all:a b c d` 会命中几十万篇（2027-01-01
实测 353,827 篇）。所以每个词、每个短语都单独带前缀，并写明 AND / OR。
"""
from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from typing import Any

from engine.domain.literature import (
    KIND_BOOK,
    KIND_REVIEW,
    Copies,
    PdfCopy,
    Ranking,
    SearchPlan,
    is_phrase,
    words_of,
)
from engine.domain.tool_calls import ToolResult
from engine.domain.tool_specs import ARXIV_SPEC
from engine.papers.tools.base import (
    HttpClient,
    LiteratureSource,
    Opener,
    ToolError,
    boolean_query,
    no_results,
    query_args,
    record_block,
    record_of,
    year_of,
)

API = "https://export.arxiv.org/api/query"
_NS = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
_ROWS = 20
_ID_RE = re.compile(
    r"(?:arxiv[:.]\s*)?(\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?$", re.I)


class ArxivSearch(LiteratureSource):
    spec = ARXIV_SPEC
    label = "arXiv"

    def __init__(self, *, opener: Opener | None = None) -> None:
        self._http = HttpClient("arxiv", opener=opener, min_interval=3.0)

    async def call(self, arguments: Mapping[str, Any]) -> ToolResult:
        query, limit = query_args(arguments)
        words = " AND ".join(f"all:{w}" for w in words_of(query))
        blocks = [record_block(lines) for lines in await self._entries(words, limit)]
        return ToolResult(blocks) if blocks else no_results(query)

    async def search(self, plan: SearchPlan) -> list[Ranking]:
        if plan.kind == KIND_BOOK:
            return []
        parts = []
        if plan.title:
            parts.append(" AND ".join(f"ti:{w}" for w in words_of(plan.title)))
        elif plan.concepts:
            parts.append(boolean_query(plan.concepts, term=_term))
        if plan.authors:
            parts.append("(" + " OR ".join(f'au:"{a}"' for a in plan.authors) + ")")
        if plan.kind == KIND_REVIEW:
            parts.append("(ti:review OR ti:survey)")
        if plan.year_from or plan.year_to:
            parts.append(f"submittedDate:[{plan.year_from or 1991}01010000 TO "
                         f"{plan.year_to or 2100}12312359]")
        entries = await self._entries(" AND ".join(parts), _ROWS)
        return [Ranking([record_of(lines) for lines in entries], 0.7)]

    async def copies(self, identifier: str) -> Copies | None:
        found = _ID_RE.search(identifier.strip())       # 也认 10.48550/arXiv.… 形式的 DOI
        if found is None or (identifier.startswith("10.") and "arxiv" not in identifier.lower()):
            return None
        return Copies(pdfs=(PdfCopy(f"https://arxiv.org/pdf/{found[1]}"),))

    async def _entries(self, query: str, limit: int) -> list[list[tuple[str, Any]]]:
        raw = await asyncio.to_thread(self._http.get_bytes, API,
                                      {"search_query": query, "max_results": limit})
        return parse_feed(raw)


def _term(term: str) -> str:
    """一个说法要出现在标题或摘要里：短的按短语，长的每个词都要有。"""
    if is_phrase(term):
        return f'ti:"{term}" OR abs:"{term}"'
    return "(" + " AND ".join(f"abs:{w}" for w in words_of(term)) + ")"


def parse_feed(raw: bytes) -> list[list[tuple[str, Any]]]:
    """Atom feed → 每条一份「标签, 值」列表（纯映射）。"""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ToolError(f"arxiv: invalid Atom ({exc})") from exc
    out: list[list[tuple[str, Any]]] = []
    for entry in root.findall("a:entry", _NS):
        title = entry.findtext("a:title", "", _NS)
        if not title.strip():
            continue
        abs_url = entry.findtext("a:id", "", _NS).strip()
        pdf = next((ln.get("href", "") for ln in entry.findall("a:link", _NS)
                    if ln.get("title") == "pdf"), "")
        out.append([
            ("Title", title),
            ("Authors", [a.findtext("a:name", "", _NS) for a in entry.findall("a:author", _NS)]),
            ("Year", year_of(entry.findtext("a:published", "", _NS))),
            ("arXiv", abs_url.rsplit("/abs/", 1)[-1]),
            ("DOI", entry.findtext("x:doi", "", _NS)),
            ("Journal reference", entry.findtext("x:journal_ref", "", _NS)),
            ("URL", abs_url),
            ("Open-access PDF", pdf),
            ("Abstract", entry.findtext("a:summary", "", _NS)),
        ])
    return out


__all__ = ["ArxivSearch", "parse_feed"]
