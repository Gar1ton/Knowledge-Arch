"""Crossref 检索工具（adapters 层）：期刊、会议论文与图书的书目数据。

Crossref 是 DOI 的登记机构之一，作者带结构化的 family / given，撤稿记录在 `updated-by` 里。
不需要 key；联系邮箱（polite pool）只有用户在设置里填了才随请求发送。

它的检索是给「按书目信息找到那一篇」用的，不支持布尔与短语，按主题搜会混进无关条目。所以按计划
检索时只在给了标题或作者时才查；主题检索里它负责 `verify`：一次请求核对多个 DOI 的撤稿与缺字段。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from engine.domain.literature import KIND_BOOK, Ranking, Record, SearchPlan
from engine.domain.tool_calls import Block, ToolResult
from engine.domain.tool_specs import CROSSREF_SPEC
from engine.papers.tools.base import (
    HttpClient,
    LiteratureSource,
    Opener,
    fetch_json,
    no_results,
    query_args,
    record_block,
    record_of,
    year_of,
)

API = "https://api.crossref.org/works"
SELECT = ",".join([
    "DOI", "title", "author", "issued", "type", "container-title", "abstract",
    "is-referenced-by-count", "updated-by", "URL", "ISBN",
])
_ROWS = 5
_BOOKS = ("book", "monograph", "edited-book", "reference-book", "book-chapter")
_PAPERS = ("journal-article", "proceedings-article", "posted-content", "dissertation", "report")


class CrossrefSearch(LiteratureSource):
    spec = CROSSREF_SPEC
    label = "Crossref"

    def __init__(self, *, contact_email: str = "", opener: Opener | None = None) -> None:
        self._mailto = contact_email.strip()
        self._http = HttpClient("crossref", opener=opener, min_interval=0.1)

    async def call(self, arguments: Mapping[str, Any]) -> ToolResult:
        query, limit = query_args(arguments)
        items = await self._items({"query.bibliographic": query, "rows": limit})
        return ToolResult([to_block(i) for i in items]) if items else no_results(query)

    async def search(self, plan: SearchPlan) -> list[Ranking]:
        if not (plan.title or plan.authors):
            return []
        types = _BOOKS if plan.kind == KIND_BOOK else (*_PAPERS, *_BOOKS)
        filters = [f"type:{t}" for t in types]
        if plan.year_from:
            filters.append(f"from-pub-date:{plan.year_from}")
        if plan.year_to:
            filters.append(f"until-pub-date:{plan.year_to}")
        params: dict[str, Any] = {"rows": _ROWS, "filter": ",".join(filters)}
        topic = plan.title or " ".join(group[0] for group in plan.concepts)
        if topic:
            params["query.bibliographic"] = topic
        if plan.authors:
            params["query.author"] = " ".join(plan.authors)
        items = await self._items(params)
        return [Ranking([record_of(_lines(i)) for i in items], 2.0 if plan.title else 1.0)]

    async def verify(self, dois: Sequence[str]) -> dict[str, Record]:
        if not dois:
            return {}
        items = await self._items({"filter": ",".join(f"doi:{d}" for d in dois),
                                   "rows": len(dois)})
        return {str(i.get("DOI") or "").lower(): record_of(_lines(i)) for i in items}

    async def _items(self, params: Mapping[str, Any]) -> list[dict[str, Any]]:
        payload = await fetch_json(self._http, API, {
            **params, "select": SELECT, **({"mailto": self._mailto} if self._mailto else {})})
        return (payload.get("message") or {}).get("items") or []


def to_block(item: dict[str, Any]) -> Block:
    """一条 Crossref work → 一块文本（纯映射）。"""
    return record_block(_lines(item))


def _lines(item: dict[str, Any]) -> list[tuple[str, Any]]:
    authors = [f"{a['family']}, {a.get('given', '')}".strip().rstrip(",")
               for a in item.get("author") or [] if a.get("family")]
    parts = ((item.get("issued") or {}).get("date-parts") or [[None]])[0]
    retracted = any((u.get("type") or "").lower() == "retraction"
                    for u in item.get("updated-by") or [])
    return [
        ("Title", (item.get("title") or [""])[0]),
        ("Authors", authors),
        ("Year", year_of(parts[0] if parts else "")),
        ("Venue", (item.get("container-title") or [""])[0]),
        ("Type", item.get("type") or ""),
        ("DOI", item.get("DOI") or ""),
        ("ISBN", item.get("ISBN") or []),
        ("URL", item.get("URL") or ""),
        ("Cited by", item.get("is-referenced-by-count") or ""),
        ("Retracted", "yes" if retracted else ""),
        ("Abstract", item.get("abstract") or ""),
    ]


__all__ = ["CrossrefSearch", "to_block"]
