"""Semantic Scholar 检索工具（adapters 层）：书目数据与开放获取 PDF。

只取书目字段；不取 TLDR、推荐等模型产出（用户要求 KA 不依赖外部模型）。需要用户填 key
（以 `x-api-key` 请求头发送，不写进账本）。

按计划检索走 `/paper/search/bulk`：只有它支持布尔与短语（`+` 且、`|` 或、`"…"` 短语），在标题与
摘要里匹配；它不按相关度排，所以按被引量取前面的。普通的 `/paper/search` 不支持任何语法，带连
字符的词还会查不到，单独调用时把连字符换成空格。
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine.domain.literature import KIND_BOOK, KIND_REVIEW, Ranking, SearchPlan
from engine.domain.tool_calls import Block, ToolResult
from engine.domain.tool_specs import SEMANTIC_SCHOLAR_SPEC
from engine.papers.tools.base import (
    HttpClient,
    LiteratureSource,
    Opener,
    boolean_query,
    fetch_json,
    no_results,
    query_args,
    record_block,
    record_of,
    year_of,
)

API = "https://api.semanticscholar.org/graph/v1/paper/search"
FIELDS = ",".join([
    "title", "year", "authors", "externalIds", "venue", "abstract", "openAccessPdf",
    "publicationTypes", "citationCount", "url",
])
_ROWS = 25
_TYPES = {KIND_REVIEW: "Review,MetaAnalysis", KIND_BOOK: "Book,BookSection"}


class SemanticScholarSearch(LiteratureSource):
    spec = SEMANTIC_SCHOLAR_SPEC
    label = "Semantic Scholar"

    def __init__(self, *, api_key: str, opener: Opener | None = None) -> None:
        self._http = HttpClient("semantic_scholar", opener=opener, min_interval=1.0,
                                headers={"x-api-key": api_key.strip()})

    async def call(self, arguments: Mapping[str, Any]) -> ToolResult:
        query, limit = query_args(arguments)
        payload = await fetch_json(self._http, API,
                                   {"query": query.replace("-", " "), "limit": limit,
                                    "fields": FIELDS})
        papers = payload.get("data") or []
        return ToolResult([to_block(p) for p in papers]) if papers else no_results(query)

    async def search(self, plan: SearchPlan) -> list[Ranking]:
        if plan.title:
            params = {"query": plan.title.replace("-", " "), "limit": 5}
            payload = await fetch_json(self._http, API, {**params, "fields": FIELDS})
            return [Ranking([record_of(_lines(p)) for p in payload.get("data") or []], 2.0)]
        if not plan.concepts:            # 这个接口不能只按作者查
            return []
        params = {"query": boolean_query(plan.concepts, and_=" + ", or_=" | "),
                  "sort": "citationCount:desc", "fields": FIELDS}
        if plan.year_from or plan.year_to:
            params["year"] = f"{plan.year_from or ''}-{plan.year_to or ''}"
        if plan.kind in _TYPES:
            params["publicationTypes"] = _TYPES[plan.kind]
        payload = await fetch_json(self._http, f"{API}/bulk", params)
        papers = (payload.get("data") or [])[:_ROWS]
        return [Ranking([record_of(_lines(p)) for p in papers])]


def to_block(paper: dict[str, Any]) -> Block:
    """一条 Semantic Scholar paper → 一块文本（纯映射）。"""
    return record_block(_lines(paper))


def _lines(paper: dict[str, Any]) -> list[tuple[str, Any]]:
    ext = paper.get("externalIds") or {}
    return [
        ("Title", paper.get("title") or ""),
        ("Authors", [a.get("name") or "" for a in paper.get("authors") or []]),
        ("Year", year_of(paper.get("year"))),
        ("Venue", paper.get("venue") or ""),
        ("Type", paper.get("publicationTypes") or []),
        ("DOI", ext.get("DOI") or ""),
        ("arXiv", ext.get("ArXiv") or ""),
        ("PubMed", ext.get("PubMed") or ""),
        ("URL", paper.get("url") or ""),
        ("Open-access PDF", (paper.get("openAccessPdf") or {}).get("url") or ""),
        ("Cited by", paper.get("citationCount") or ""),
        ("Abstract", paper.get("abstract") or ""),
    ]


__all__ = ["SemanticScholarSearch", "to_block"]
