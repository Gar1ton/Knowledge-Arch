"""OpenAlex 检索工具（adapters 层）：跨学科的书目数据、开放获取 PDF 与撤稿标记。

只取书目字段；摘要以倒排索引给出，这里按位置还原成原文（格式还原，不是改写）。不取 OpenAlex 的
主题分类、相关作品等模型产出（用户要求 KA 不依赖外部模型）。

额度（用户 11-20：不默认关，走免费，用完拉倒）：2026-02-13 起没有 key 时每天约 0.1 美元，
一次检索约 0.001 美元（2026-11-20 实测响应头 X-RateLimit-*-USD）。额度用完后到重置时间前
不再请求，直接告诉模型；额度只在内存里，重启后从下一次响应重新得知。

按计划检索（`search`）：在标题与摘要里做布尔 + 短语匹配，相关度与被引量各排一次——前者找贴题的新
文献，后者找公认的核心文献。再由 `cited_together` 取这批论文共同引用的文献：奠基论文的用词常与
后来的说法不同，靠词找不到，靠引用找得到（只是计数，不是模型产出）。

找开放副本（`copies`）：按 DOI 取单篇不花额度（2027-01-01 实测 cost=0），一次给出全部副本与完整
摘要。出版社常拒绝程序下载，机构存本与预印本多半能下。
"""
from __future__ import annotations

import time
import urllib.parse
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from engine.domain.literature import (
    KIND_BOOK,
    KIND_REVIEW,
    Copies,
    PdfCopy,
    Ranking,
    Record,
    SearchPlan,
)
from engine.domain.paper_import import doi_key
from engine.domain.tool_calls import Block, ToolResult
from engine.domain.tool_specs import OPENALEX_SPEC
from engine.papers.tools.base import (
    HttpClient,
    LiteratureSource,
    Opener,
    ToolError,
    boolean_query,
    fetch_json,
    no_results,
    query_args,
    record_block,
    record_of,
    year_of,
)

API = "https://api.openalex.org/works"
SELECT = ",".join([
    "id", "doi", "ids", "title", "publication_year", "type", "authorships", "primary_location",
    "best_oa_location", "is_retracted", "abstract_inverted_index", "cited_by_count",
])
_ROWS = 25
# 超过 5 个布尔操作符的检索每秒只准 1 次（无 key，2027-01-01 实测第二次就 429）。
_MAX_OPERATORS = 5
# 至少被这么多篇共同引用才算（假设值）。
_MIN_SHARED = 3
# 默认只要这些类型：不限时会混进数据集、补充材料、评审意见、预注册。
_WORK_TYPES = ("article|conference-paper|review|preprint|book|book-chapter|dissertation|report")
# 综述常被标成 article / preprint，所以看标题用词，不看类型。
_REVIEW_TITLE = 'review OR survey OR "meta-analysis"'
# 副本先后：正式版的页码能引用，排最前。
_VERSIONS = ("publishedVersion", "acceptedVersion", "submittedVersion")
_H_LIMIT = "x-ratelimit-limit-usd"
_H_REMAINING = "x-ratelimit-remaining-usd"
_H_COST = "x-ratelimit-cost-usd"
_H_RESET = "x-ratelimit-reset"


class OpenAlexSearch(LiteratureSource):
    spec = OPENALEX_SPEC
    label = "OpenAlex"

    def __init__(self, *, api_key: str = "", opener: Opener | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._key = api_key.strip()
        self._http = HttpClient("openalex", opener=opener, min_interval=0.05)
        self._clock = clock
        self._limit: float | None = None
        self._remaining: float | None = None
        self._paused_until = 0.0

    async def call(self, arguments: Mapping[str, Any]) -> ToolResult:
        query, limit = query_args(arguments)
        payload = await self._get({"search": query, "per-page": limit, "select": SELECT})
        works = payload.get("results") or []
        return ToolResult([to_block(w) for w in works]) if works else no_results(query)

    async def search(self, plan: SearchPlan) -> list[Ranking]:
        out = []
        if plan.title:
            found, _ = await self._works({"search.title": plan.title}, SearchPlan())
            out.append(Ranking(found[:5], 3.0))
        if not plan.concepts and (plan.title or not plan.authors):
            return out                          # 找某一篇：不带出同一作者的其他作品
        relevant, total = await self._by_concepts(plan)
        out.append(Ranking(relevant))
        if total > len(relevant):
            cited, _ = await self._by_concepts(plan, sort="cited_by_count:desc")
        else:                                   # 已经全拿到了，本地排一次，不再花额度
            cited = sorted(relevant, key=lambda r: -int(r.text("Cited by") or 0))
        out.append(Ranking(cited, 1.5))
        wider = plan.relaxed() if len(relevant) < _ROWS else None     # 不满一页就放宽
        if wider is not None:
            out.append(Ranking((await self._by_concepts(wider))[0], 0.5))
        return out

    async def cited_together(self, plan: SearchPlan, found: Sequence[Record]) -> list[Ranking]:
        known = {r.key: r for r in found if r.key}
        shared = Counter(ref for r in known.values() for ref in set(r.refs))
        wanted = [ref for ref, n in shared.most_common(2 * _ROWS)
                  if n >= _MIN_SHARED and ref not in known][:_ROWS]
        if not wanted:
            return []
        records, _ = await self._works(
            {}, SearchPlan(year_from=plan.year_from, year_to=plan.year_to),
            f"openalex:{'|'.join(wanted)}")
        by_key = {r.key: r for r in records}
        return [Ranking([by_key[ref] for ref in wanted if ref in by_key], 2.0)]

    async def copies(self, identifier: str) -> Copies | None:
        doi = doi_key(identifier)
        if not doi:
            return None
        try:
            work = await fetch_json(
                self._http, f"{API}/doi:{urllib.parse.quote(doi, safe='/')}",
                {"select": "locations,abstract_inverted_index",
                 **({"api_key": self._key} if self._key else {})})
        except ToolError as exc:
            if exc.status == 404:
                return None
            raise
        return Copies(abstract_from_inverted(work.get("abstract_inverted_index")),
                      tuple(_pdf_copies(work.get("locations") or [])))

    async def _by_concepts(self, plan: SearchPlan, **params: str) -> tuple[list[Record], int]:
        review = plan.kind == KIND_REVIEW
        if plan.concepts:
            params["search.title_and_abstract"] = boolean_query(
                plan.concepts, max_operators=_MAX_OPERATORS - (2 if review else 0))
        if review:
            params["search.title"] = _REVIEW_TITLE
        return await self._works(params, plan, _author_filter(plan.authors))

    async def _works(self, params: Mapping[str, str], plan: SearchPlan,
                     *filters: str) -> tuple[list[Record], int]:
        kinds = "book|book-chapter" if plan.kind == KIND_BOOK else _WORK_TYPES
        parts = [f"type:{kinds}", *(f for f in filters if f)]
        if plan.year_from:
            parts.append(f"from_publication_date:{plan.year_from}-01-01")
        if plan.year_to:
            parts.append(f"to_publication_date:{plan.year_to}-12-31")
        payload = await self._get({**params, "filter": ",".join(parts), "per-page": _ROWS,
                                   "select": f"{SELECT},referenced_works"})
        total = int((payload.get("meta") or {}).get("count") or 0)
        return [to_record(w) for w in payload.get("results") or []], total

    async def _get(self, params: Mapping[str, Any]) -> Any:
        if self._clock() < self._paused_until:
            raise ToolError(f"free quota is used up until {_iso(self._paused_until)}")
        try:
            payload = await fetch_json(
                self._http, API, {**params, **({"api_key": self._key} if self._key else {})})
        except ToolError as exc:
            self._read_quota(exc.status)
            raise
        self._read_quota(200)
        return payload

    def status(self) -> dict[str, str]:
        out: dict[str, str] = {"key": "set" if self._key else "none"}
        if self._remaining is not None and self._limit is not None:
            out["quota"] = f"${self._remaining:.3f} / ${self._limit:.2f}"
        if self._clock() < self._paused_until:
            out["paused_until"] = _iso(self._paused_until)
        return out

    def _read_quota(self, status: int | None) -> None:
        headers = self._http.last_headers
        limit, remaining = _num(headers.get(_H_LIMIT)), _num(headers.get(_H_REMAINING))
        cost = _num(headers.get(_H_COST)) or 0.0
        self._limit = limit if limit is not None else self._limit
        self._remaining = remaining if remaining is not None else self._remaining
        spent = remaining is not None and remaining < max(cost, 1e-9)
        refused = status in (409, 429) and (remaining is None or remaining <= cost)
        if spent or refused:
            reset = _num(headers.get(_H_RESET))
            now = self._clock()
            self._paused_until = now + reset if reset and reset > 0 else _next_utc_midnight(now)


def abstract_from_inverted(index: dict[str, list[int]] | None) -> str:
    """abstract_inverted_index（词 → 位置列表）按位置还原成原文。"""
    if not index:
        return ""
    slots = {pos: word for word, positions in index.items() for pos in positions}
    return " ".join(slots[i] for i in sorted(slots))


def _pdf_copies(locations: Sequence[dict[str, Any]]) -> list[PdfCopy]:
    """公开的 PDF，正式版在前。PubMed Central 的副本不列：它与 Europe PMC 都拒绝程序下载。"""
    found: dict[str, PdfCopy] = {}
    ranked = sorted((loc for loc in locations if loc.get("is_oa")),
                    key=lambda loc: _VERSIONS.index(loc["version"])
                    if loc.get("version") in _VERSIONS else len(_VERSIONS))
    for loc in ranked:
        url, landing = str(loc.get("pdf_url") or ""), str(loc.get("landing_page_url") or "")
        if not url and landing.lower().endswith(".pdf"):     # 有的机构库把 PDF 地址登记成网页
            url = landing
        if url:
            found.setdefault(url, PdfCopy(url, loc.get("version") == _VERSIONS[0]))
    return list(found.values())


def _author_filter(authors: Sequence[str]) -> str:
    return f"raw_author_name.search:{'|'.join(authors)}" if authors else ""


def to_block(work: dict[str, Any]) -> Block:
    """一条 OpenAlex work → 一块文本（纯映射）。"""
    return record_block(_lines(work))


def to_record(work: dict[str, Any]) -> Record:
    return record_of(_lines(work), key=_short_id(work.get("id")),
                     refs=[_short_id(r) for r in work.get("referenced_works") or []])


def _short_id(value: object) -> str:
    return str(value or "").rsplit("/", 1)[-1]


def _lines(work: dict[str, Any]) -> list[tuple[str, Any]]:
    source = ((work.get("primary_location") or {}).get("source") or {})
    doi = str(work.get("doi") or "").removeprefix("https://doi.org/")
    return [
        ("Title", work.get("title") or ""),
        ("Authors", [(a.get("author") or {}).get("display_name") or ""
                     for a in work.get("authorships") or []]),
        ("Year", year_of(work.get("publication_year"))),
        ("Venue", source.get("display_name") or ""),
        ("Type", work.get("type") or ""),
        ("DOI", doi),
        ("OpenAlex", _short_id(work.get("id"))),
        ("Open-access PDF", (work.get("best_oa_location") or {}).get("pdf_url") or ""),
        ("Cited by", work.get("cited_by_count") or ""),
        ("Retracted", "yes" if work.get("is_retracted") else ""),
        ("Abstract", abstract_from_inverted(work.get("abstract_inverted_index"))),
    ]


def _num(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="minutes")


def _next_utc_midnight(now: float) -> float:
    day = datetime.fromtimestamp(now, timezone.utc).date() + timedelta(days=1)
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()


__all__ = ["OpenAlexSearch", "abstract_from_inverted", "to_block", "to_record"]
