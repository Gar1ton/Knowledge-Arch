"""Open Library 检索工具（adapters 层）：图书的书目数据。免费、不需要 key。

只给书目：书名、作者（整名）、首次出版年、出版社、ISBN。Open Library 通常没有摘要。

它没有摘要可比，整串词都要对上就几乎查不到（2027-01-01 实测 7 次查询 6 次零结果）。所以按计划检索
时只拿最具体的那组概念去比书名与主题词。
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine.domain.literature import KIND_BOOK, KIND_REVIEW, Ranking, SearchPlan
from engine.domain.tool_calls import Block, ToolResult
from engine.domain.tool_specs import OPENLIBRARY_SPEC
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

API = "https://openlibrary.org/search.json"
FIELDS = "key,title,subtitle,author_name,first_publish_year,isbn,publisher"
# 一部作品常有上百个版次的 ISBN；给模型看前几个就够（假设值）。
_ISBNS_SHOWN = 5
_BOOK_ROWS = 20
_SIDE_ROWS = 5      # 没点名要书时只带几本


class OpenLibrarySearch(LiteratureSource):
    spec = OPENLIBRARY_SPEC
    label = "Open Library"

    def __init__(self, *, opener: Opener | None = None) -> None:
        self._http = HttpClient("openlibrary", opener=opener, min_interval=0.5)

    async def call(self, arguments: Mapping[str, Any]) -> ToolResult:
        query, limit = query_args(arguments)
        docs = await self._docs(query, limit)
        return ToolResult([to_block(d) for d in docs]) if docs else no_results(query)

    async def search(self, plan: SearchPlan) -> list[Ranking]:
        if plan.kind == KIND_REVIEW:
            return []
        parts = []
        if plan.title:
            parts.append(f'title:"{plan.title}"')
        elif plan.concepts:
            parts.append("(" + " OR ".join(f'title:"{t}" OR subject:"{t}"'
                                           for t in plan.concepts[0]) + ")")
        if plan.authors:
            parts.append("(" + " OR ".join(f'author:"{a}"' for a in plan.authors) + ")")
        if plan.year_from or plan.year_to:
            parts.append(f"first_publish_year:[{plan.year_from or '*'} TO {plan.year_to or '*'}]")
        book = plan.kind == KIND_BOOK
        docs = await self._docs(" AND ".join(parts), _BOOK_ROWS if book else _SIDE_ROWS)
        return [Ranking([record_of(_lines(d)) for d in docs], 1.0 if book else 0.7)]

    async def _docs(self, query: str, limit: int) -> list[dict[str, Any]]:
        payload = await fetch_json(self._http, API, {"q": query, "limit": limit, "fields": FIELDS})
        return payload.get("docs") or []


def to_block(doc: dict[str, Any]) -> Block:
    """search.json 的一条 doc → 一块文本（纯映射）。"""
    return record_block(_lines(doc))


def _lines(doc: dict[str, Any]) -> list[tuple[str, Any]]:
    title, subtitle = str(doc.get("title") or ""), str(doc.get("subtitle") or "")
    key = str(doc.get("key") or "")
    return [
        ("Title", f"{title}: {subtitle}" if title and subtitle else title),
        ("Authors", doc.get("author_name") or []),
        ("Year", year_of(doc.get("first_publish_year"))),
        ("Publisher", (doc.get("publisher") or [])[:2]),
        ("ISBN", (doc.get("isbn") or [])[:_ISBNS_SHOWN]),
        ("URL", f"https://openlibrary.org{key}" if key.startswith("/") else ""),
    ]


__all__ = ["OpenLibrarySearch", "to_block"]
