"""合并检索（P67）的契约：模型只给概念，每个来源编译成自己的语法；结果去重合并；坏一个库不影响其余。
不联网：来源用假响应或假实现。"""
from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from engine.domain.literature import Ranking, Record, SearchPlan, merge, parse_plan
from engine.domain.tool_calls import CiteRequest, ToolCall, ToolResult, ToolSpec, trace_check
from engine.papers.tools.arxiv import ArxivSearch
from engine.papers.tools.base import LiteratureSource, ToolEnv, boolean_query
from engine.papers.tools.crossref import CrossrefSearch
from engine.papers.tools.openalex import OpenAlexSearch
from engine.papers.tools.openlibrary import OpenLibrarySearch
from engine.papers.tools.registry import BUILTIN, ToolBox
from engine.papers.tools.search_literature import RESULTS, SearchLiterature
from engine.papers.tools.semantic_scholar import SemanticScholarSearch
from engine.settings.config import ToolsConfig

PLAN = SearchPlan((("algorithm aversion", "algorithmic advice"), ("trust",)))


def _opener(*payloads: Any):
    """按顺序返回 JSON / bytes，记录每次请求的查询参数。"""
    queue, seen = list(payloads), []

    def opener(request, timeout=None):
        seen.append({k: v[0] for k, v in parse_qs(urlsplit(request.full_url).query).items()})
        body = queue.pop(0)
        resp = io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
        resp.headers = {}  # type: ignore[attr-defined]
        return resp

    opener.seen = seen  # type: ignore[attr-defined]
    return opener


def _work(key: str, title: str, *, refs: tuple[str, ...] = (), cited: int = 1) -> dict[str, Any]:
    return {"id": f"https://openalex.org/{key}", "title": title, "publication_year": 2020,
            "cited_by_count": cited, "doi": f"https://doi.org/10.1/{key}",
            "referenced_works": [f"https://openalex.org/{r}" for r in refs]}


def _page(*works: dict[str, Any], total: int | None = None) -> dict[str, Any]:
    return {"results": list(works), "meta": {"count": len(works) if total is None else total}}


# ── 检索计划 ────────────────────────────────────────────────


def test_plan_accepts_the_shapes_models_write_and_strips_query_syntax() -> None:
    plan = parse_plan({"concepts": ['"affect theory" | (affective turn)', ["social media", ""]],
                       "authors": "Massumi", "year_from": "2010", "kind": "anything"})
    assert plan.concepts == (("affect theory", "affective turn"), ("social media",))
    assert (plan.authors, plan.year_from, plan.kind) == (("Massumi",), 2010, "")


def test_plan_without_anything_to_search_shows_the_expected_shape() -> None:
    with pytest.raises(ValueError, match="concepts"):
        parse_plan({"query": "why do people distrust algorithms"})


def test_relaxing_drops_the_last_concept_and_stops_at_one() -> None:
    wider = PLAN.relaxed()
    assert wider is not None and wider.concepts == PLAN.concepts[:1]
    assert wider.relaxed() is None


# ── 各来源的查询 ────────────────────────────────────────────


def test_boolean_query_trims_synonyms_to_the_operator_limit() -> None:
    concepts = (("a", "b", "c", "d"), ("e", "f", "g", "h"))
    query = boolean_query(concepts, max_operators=5)
    assert query == '("a" OR "b" OR "c") AND ("e" OR "f" OR "g")'
    assert boolean_query((("one two three four",),)) == "((one two three four))"


async def test_arxiv_prefixes_every_term_because_a_space_means_or() -> None:
    feed = b'<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
    opener = _opener(feed, feed)
    tool = ArxivSearch(opener=opener)
    tool._http._min_interval = 0
    await tool.search(PLAN)
    await tool.call({"query": "algorithm aversion trust"})
    assert opener.seen[0]["search_query"] == (
        '(ti:"algorithm aversion" OR abs:"algorithm aversion" OR ti:"algorithmic advice" OR '
        'abs:"algorithmic advice") AND (ti:"trust" OR abs:"trust")')
    assert opener.seen[1]["search_query"] == "all:algorithm AND all:aversion AND all:trust"


async def test_openalex_ranks_by_relevance_and_by_citations_then_widens() -> None:
    opener = _opener(_page(_work("W1", "A"), total=90), _page(_work("W2", "B"), total=90),
                     _page(_work("W3", "C")))
    rankings = await OpenAlexSearch(opener=opener).search(PLAN)
    first, second, third = opener.seen
    assert first["search.title_and_abstract"] == second["search.title_and_abstract"]
    assert "sort" not in first and second["sort"] == "cited_by_count:desc"
    assert "trust" not in third["search.title_and_abstract"]          # 不满一页：去掉最后一组
    assert [r.records[0].key for r in rankings] == ["W1", "W2", "W3"]


async def test_openalex_does_not_ask_twice_when_one_page_holds_everything() -> None:
    opener = _opener(_page(_work("W1", "A", cited=1), _work("W2", "B", cited=9)))
    plan = SearchPlan((("algorithm aversion",),))
    _relevant, cited = await OpenAlexSearch(opener=opener).search(plan)
    assert len(opener.seen) == 1 and [r.key for r in cited.records] == ["W2", "W1"]


async def test_openalex_adds_works_that_several_results_cite() -> None:
    opener = _opener(_page(_work("C1", "Classic")))
    found = [Record({"Title": f"T{i}"}, key=f"W{i}", refs=("C1", "W0", f"X{i}"))
             for i in range(3)]
    [ranking] = await OpenAlexSearch(opener=opener).cited_together(PLAN, found)
    assert "openalex:C1" in opener.seen[0]["filter"] and "X1" not in opener.seen[0]["filter"]
    assert "W0" not in opener.seen[0]["filter"]                       # 已经找到的不再取
    assert [r.key for r in ranking.records] == ["C1"]


async def test_crossref_looks_up_known_works_only_and_verifies_in_one_request() -> None:
    item = {"DOI": "10.1/A", "title": ["A"], "updated-by": [{"type": "retraction"}]}
    opener = _opener({"message": {"items": [item]}})
    tool = CrossrefSearch(opener=opener)
    assert await tool.search(PLAN) == [] and opener.seen == []
    checked = await tool.verify(["10.1/a", "10.1/b"])
    assert opener.seen[0]["filter"] == "doi:10.1/a,doi:10.1/b"
    assert checked["10.1/a"].text("Retracted") == "yes"


async def test_open_library_compares_only_the_most_specific_concept() -> None:
    opener = _opener({"docs": []})
    await OpenLibrarySearch(opener=opener).search(PLAN)
    assert 'title:"algorithm aversion"' in opener.seen[0]["q"]
    assert "trust" not in opener.seen[0]["q"]


async def test_semantic_scholar_uses_the_boolean_endpoint() -> None:
    opener = _opener({"data": [{"title": "A"}]})
    await SemanticScholarSearch(api_key="k", opener=opener).search(PLAN)
    assert opener.seen[0]["query"] == (
        '("algorithm aversion" | "algorithmic advice") + ("trust")')


# ── 合并 ────────────────────────────────────────────────────


def test_merge_joins_the_same_work_and_keeps_the_published_record() -> None:
    preprint = Record({"Title": "Algorithm aversion in the wild", "Authors": ["A. Preprint"],
                       "Year": "2019", "arXiv": "1901.00001v2", "Abstract": "We study trust."})
    published = Record({"Title": "Algorithm Aversion in the Wild", "Authors": ["Author, Ann"],
                        "Year": "2021", "Venue": "Journal", "DOI": "10.1/x"})
    [item] = merge(PLAN, [("arXiv", Ranking([preprint])), ("OpenAlex", Ranking([published]))])
    assert item.found_in == ["arXiv", "OpenAlex"]
    assert (item.record.text("Year"), item.record.text("Authors")) == ("2021", "Author, Ann")
    assert item.record.text("arXiv") == "1901.00001v2"
    assert item.record.text("Abstract") == "We study trust."


def test_merge_does_not_join_short_titles_from_different_years() -> None:
    a, b = (Record({"Title": "Introduction", "Year": y}) for y in ("2001", "2015"))
    assert len(merge(PLAN, [("x", Ranking([a, b]))])) == 2


def test_merge_ranks_works_on_the_topic_above_generic_classics() -> None:
    generic = Record({"Title": "Language models are few-shot learners"})
    topical = Record({"Title": "Algorithm aversion and trust"})
    ranked = merge(PLAN, [("x", Ranking([generic, topical]))])
    assert ranked[0].record is topical


# ── 工具：两种模式调用的同一个入口 ──────────────────────────


def _source(name: str, answer: Any) -> type[LiteratureSource]:
    class _Fake(LiteratureSource):
        spec = ToolSpec(name, name, {"type": "object"}, offered=False)
        label = name.title()

        async def call(self, arguments):
            return ToolResult([])

        async def search(self, plan):
            if isinstance(answer, Exception):
                raise answer
            if answer == "slow":
                await asyncio.sleep(5)
            return [] if answer is None else [Ranking(list(answer))]     # None = 这次不查

    return _Fake


def _box(*sources: type[LiteratureSource], enabled: dict[str, bool] | None = None) -> ToolBox:
    cfg = ToolsConfig(enabled=enabled or {})
    return ToolBox(config_provider=lambda: cfg, read_secret=lambda _r: "",
                   env=ToolEnv(cache_dir=Path("/nonexistent")), tools=(SearchLiterature, *sources))


ARGS = {"concepts": [["algorithm aversion"], ["trust"]]}


async def test_one_failing_index_is_reported_and_does_not_lose_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("engine.papers.tools.search_literature.SEARCH_SECONDS", 0.05)
    box = _box(_source("good", [Record({"Title": "Algorithm aversion", "DOI": "10.1/a"})]),
               _source("broken", RuntimeError("HTTP 500")), _source("late", "slow"))
    result = await box.call("search_literature", ARGS)
    assert not result.is_error and result.blocks[0].text.startswith("Title: Algorithm aversion")
    notes = result.blocks[-1].text
    assert "Good: 1 records" in notes and "Broken: no answer (HTTP 500)" in notes
    assert "Late: no answer (no answer within" in notes
    status = {t["name"]: t for t in box.status()}
    assert status["broken"]["last_error"] == "HTTP 500" and status["good"]["last_ok_at"]


async def test_registered_names_replace_display_names_and_retractions_are_flagged() -> None:
    """OpenAlex 给整名，Crossref 分姓与名；引用要写成「Rasch and Born」就得用后者。"""
    class _Registry(_source("registry", [])):  # type: ignore[misc]
        async def verify(self, dois):
            assert list(dois) == ["10.1/a"]
            return {"10.1/a": Record({"Title": "x", "Authors": ["Rasch, Björn", "Born, Jan"],
                                      "Retracted": "yes"})}

    found = Record({"Title": "Algorithm aversion", "DOI": "10.1/A",
                    "Authors": ["Björn Rasch", "Jan Born"]})
    result = await _box(_source("good", [found]), _Registry).call("search_literature", ARGS)
    text = result.blocks[0].text
    assert "Authors: Rasch, Björn; Born, Jan" in text and "Retracted: yes" in text
    assert text.startswith("Title: Algorithm aversion\n")            # 其余字段不被覆盖


async def test_openalex_title_lookup_does_not_pull_in_the_authors_other_works() -> None:
    opener = _opener(_page(_work("W1", "Algorithm aversion")))
    plan = SearchPlan(title="Algorithm aversion", authors=("Dietvorst",))
    [ranking] = await OpenAlexSearch(opener=opener).search(plan)
    assert len(opener.seen) == 1 and [r.key for r in ranking.records] == ["W1"]


async def test_every_index_failing_is_an_error_not_an_empty_result() -> None:
    result = await _box(_source("broken", RuntimeError("down"))).call("search_literature", ARGS)
    assert result.is_error and "every index failed" in result.blocks[0].text


async def test_an_index_that_skips_the_query_does_not_hide_that_the_others_failed() -> None:
    """Crossref 只查已知的标题或作者，遇到概念查询返回 []：这是没查，不是查了没有。"""
    box = _box(_source("broken", RuntimeError("down")), _source("skips", None))
    result = await box.call("search_literature", ARGS)
    assert result.is_error and "Broken: no answer (down)" in result.blocks[0].text


async def test_an_empty_result_still_says_which_index_did_not_answer() -> None:
    box = _box(_source("empty", []), _source("broken", RuntimeError("down")))
    result = await box.call("search_literature", ARGS)
    assert not result.is_error and result.blocks[0].text.startswith("No results for")
    notes = result.blocks[-1].text
    assert "Empty: 0 records" in notes and "Broken: no answer (down)" in notes


async def test_all_shown_works_fit_and_their_passages_can_be_cited() -> None:
    sentence = "People distrust algorithms after seeing them err. "
    works = [Record({"Title": f"Algorithm aversion study number {i}", "DOI": f"10.1/{i}",
                     "Year": "2020", "Abstract": sentence * (4 if i % 2 else 80)})
             for i in range(40)]
    result = await _box(_source("good", works)).call("search_literature", ARGS)
    assert len(result.blocks) == RESULTS + 1 and result.blocks[-1].text.startswith("Search notes")
    assert sum(len(b.text) for b in result.blocks) <= (SearchLiterature.spec.max_chars or 0)
    assert all("Abstract: People distrust" in b.text for b in result.blocks[:-1])
    call = ToolCall("r.1", "r", 1, "search_literature", {}, result.blocks)
    cite = CiteRequest("c1", sentence.strip(), {"title": "Algorithm aversion study number 19",
                                                "identifier": "10.1/19", "year": "2020"})
    assert trace_check(cite, {"c1": call}).ok


def test_models_get_the_merged_search_and_never_the_single_indexes() -> None:
    cfg = ToolsConfig()
    box = ToolBox(config_provider=lambda: cfg, read_secret=lambda _r: "",
                  env=ToolEnv(cache_dir=Path("/nonexistent")))
    assert {s.name for s in box.specs()} == {"search_literature", "read_open_pdf"}
    singles = {c.spec.name for c in BUILTIN if issubclass(c, LiteratureSource)}
    assert {t["name"] for t in box.status() if not t["offered"]} == singles


def test_the_merged_search_is_not_offered_when_every_index_is_off() -> None:
    box = _box(_source("good", []), enabled={"good": False})
    assert box.specs() == []
    assert box.status()[0]["missing"] == ["a literature index"]


def test_looking_for_one_title_puts_the_exact_match_first() -> None:
    near = Record({"Title": "Affective Publics and Their Critics", "DOI": "10.1/near"})
    exact = Record({"Title": "Affective publics: Sentiment", "DOI": "10.1/exact"})
    other = Record({"Title": "A Study of Publics", "DOI": "10.1/other"})
    plan = SearchPlan(title="Affective Publics: Sentiment")
    found = merge(plan, [("A", Ranking([other, near], 3.0)), ("B", Ranking([exact]))])
    assert [m.record.text("DOI") for m in found] == ["10.1/exact", "10.1/other", "10.1/near"]
