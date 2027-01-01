"""外部来源读全文作证据（P72）：挑段、找副本、先选后读、标明依据。全部离线。"""
from __future__ import annotations

import io
import json
import os
import urllib.error
from pathlib import Path
from typing import Any

import pytest
from test_ask_external import _api, _Model, _SynthLLM

from engine.domain.literature import Copies, PdfCopy
from engine.domain.passages import (
    Passage,
    is_prose,
    is_reference_list,
    pick_passages,
    same_work,
    split_passages,
)
from engine.domain.tool_calls import Block, ToolResult, ToolSpec
from engine.papers.tool_distributor import ToolDistributor
from engine.papers.tools.arxiv import ArxivSearch
from engine.papers.tools.base import LiteratureSource, ToolEnv
from engine.papers.tools.openalex import OpenAlexSearch
from engine.papers.tools.read_open_pdf import ReadOpenPdf
from engine.papers.tools.registry import ToolBox
from engine.settings.config import ToolsConfig
from engine.storage.memory import InMemorySourceDocumentStore

FILLER = "Ordinary sentences about several unrelated matters continue here for a while. " * 4
METHOD = ("We recruited 361 participants who watched the statistical model make errors before "
          "choosing between the forecaster and the model for an incentive bonus. " * 2)
ABSTRACT = "Drift grows over long dialogue."
TITLE = "Persona Drift in Conversational Agents"


# ── 挑段 ────────────────────────────────────────────────────


def test_passages_keep_their_page_and_stop_at_the_reference_list() -> None:
    pages = [[FILLER], [METHOD, "12"], ["References", "Dietvorst participants errors " * 20]]
    found = split_passages(pages)
    assert {p.page for p in found} == {1, 2}
    assert all("Dietvorst" not in p.text and not p.text.endswith("12") for p in found)


def test_long_blocks_are_cut_at_a_sentence_and_hyphenation_is_undone() -> None:
    [first, *_] = split_passages([["An experi-\nment ran. " + "This is one sentence. " * 100]])
    assert first.text.startswith("An experiment ran.") and first.text.endswith("sentence.")
    assert len(first.text) <= 1200


def test_picking_prefers_the_matching_passage_and_skips_noise() -> None:
    refs = "Logg, J. M. (2019) participants model errors. Yeomans, M. (2018) participants. " * 6
    formula = "k1 = (2.5) x 3 + 4 / 5 [ 6 ] { 7 } participants errors " * 6
    passages = [Passage(1, FILLER), Passage(2, METHOD), Passage(8, formula), Passage(9, refs)]
    assert is_reference_list(refs) and not is_reference_list(METHOD)
    assert is_prose(METHOD) and not is_prose(formula)
    picked = pick_passages("participants model errors", passages, 2)
    assert [p.page for p in picked] == [2]
    assert pick_passages("算法 厌恶", passages, 2) == []            # 一个词都对不上：不硬给


def test_a_passage_repeating_the_abstract_is_not_picked() -> None:
    passages = [Passage(1, METHOD), Passage(4, FILLER + " participants")]
    assert [p.page for p in pick_passages("participants", passages, 2, abstract=METHOD)] == [4]


def test_same_work_needs_most_title_words() -> None:
    assert same_work(TITLE, "PERSONA DRIFT IN CONVERSATIONAL AGENTS  A. Gao")
    assert not same_work(TITLE, "A study of harbour traffic and its agents")
    assert same_work("Affect", "anything")                        # 题目太短，不判断


# ── 读一篇 ──────────────────────────────────────────────────


def _pdf(*pages: str) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    for text in pages:
        doc.new_page().insert_textbox(pymupdf.Rect(36, 36, 560, 800), text)
    return bytes(doc.tobytes())


class _Web:
    """网址 → PDF 字节，或要抛的 HTTP 状态码；记下问过哪些网址与请求头。"""

    def __init__(self, pages: dict[str, bytes | int]) -> None:
        self.pages, self.seen, self.agents = pages, [], set()

    def __call__(self, request: Any, timeout: float = 0) -> Any:
        self.seen.append(request.full_url)
        self.agents.add(request.headers["User-agent"])
        got = self.pages[request.full_url]
        if isinstance(got, int):
            raise urllib.error.HTTPError(request.full_url, got, "no", {}, None)  # type: ignore[arg-type]
        return io.BytesIO(got)


def _pool(copies: Copies | None) -> Any:
    async def pool(ask: Any, _timeout: float) -> list[tuple[Any, Any]]:
        return [(None, copies)]
    return pool


PAPER = _pdf(f"{TITLE}\n\n{FILLER}", METHOD)
ASK = {"identifier": "10.1/x", "title": TITLE, "query": "participants errors", "passages": 2}


async def test_a_refusing_publisher_is_followed_by_the_next_open_copy(tmp_path: Path) -> None:
    web = _Web({"https://pub/a.pdf": 403, "https://repo/a.pdf": PAPER})
    tool = ReadOpenPdf(cache_dir=tmp_path, opener=web, pool=_pool(Copies(
        ABSTRACT, (PdfCopy("https://pub/a.pdf", True), PdfCopy("https://repo/a.pdf")))))
    blocks = (await tool.call(ASK)).blocks
    assert web.seen == ["https://pub/a.pdf", "https://repo/a.pdf"]
    assert all("Mozilla" not in a for a in web.agents)             # 不伪装浏览器
    assert blocks[0] == Block(f"Abstract: {ABSTRACT}", "abstract")
    assert (blocks[1].page, blocks[1].label) == (2, "") and "361 participants" in blocks[1].text
    assert "not of the published version" in blocks[-1].text


async def test_printed_page_numbers_come_only_from_the_published_version(tmp_path: Path) -> None:
    bodies = (f"{TITLE}\n\n{FILLER}", FILLER, METHOD, FILLER, FILLER, FILLER)
    pages = [f"{n}\n\n{body}" for n, body in enumerate(bodies, start=141)]
    for published, label in ((True, "143"), (False, "")):
        tool = ReadOpenPdf(cache_dir=tmp_path, opener=_Web({"https://x/a.pdf": _pdf(*pages)}),
                           pool=_pool(Copies("", (PdfCopy("https://x/a.pdf", published),))))
        block = (await tool.call({**ASK, "passages": 1})).blocks[0]
        assert (block.page, block.label) == (3, label)


async def test_without_a_readable_copy_the_whole_abstract_comes_back(tmp_path: Path) -> None:
    other = _pdf("A completely different harbour traffic paper\n\n" + FILLER)
    web = _Web({"https://pub/a.pdf": b"<html>login", "https://repo/a.pdf": other})
    tool = ReadOpenPdf(cache_dir=tmp_path, opener=web, pool=_pool(Copies(
        ABSTRACT, (PdfCopy("https://pub/a.pdf"), PdfCopy("https://repo/a.pdf")))))
    result = await tool.call(ASK)
    assert not result.is_error and [b.page for b in result.blocks] == [None, None]
    assert "abstract only" in result.blocks[-1].text
    assert "probably a web page" in result.blocks[-1].text
    assert "a different work" in result.blocks[-1].text
    nothing = ReadOpenPdf(cache_dir=tmp_path, opener=web, pool=_pool(None))
    assert (await nothing.call(ASK)).is_error


async def test_downloads_never_pile_up(tmp_path: Path) -> None:
    """用户 2027-01-01：不能在本机持续累积 PDF。读成、读不成、太大，都不留文件；旧的也清掉。"""
    old, recent = tmp_path / ("a" * 64 + ".pdf"), tmp_path / "importing.pdf"
    old.write_bytes(PAPER)
    recent.write_bytes(PAPER)                                      # 入库正在用：不到一小时不动
    os.utime(old, (1, 1))
    for got in (PAPER, b"%PDF-broken", b"<html>", 403, b"%PDF-" + b"0" * (2 * 2**20)):
        tool = ReadOpenPdf(cache_dir=tmp_path, max_pdf_mb=1, opener=_Web({"https://x": got}))
        await tool.call({"url": "https://x", "query": "participants"})
        assert [p.name for p in tmp_path.iterdir()] == ["importing.pdf"]


# ── 各库给出的副本 ──────────────────────────────────────────


async def test_openalex_lists_open_copies_with_the_published_one_first() -> None:
    work = {"abstract_inverted_index": {"Drift": [0], "grows": [1]}, "locations": [
        {"is_oa": True, "version": "submittedVersion", "pdf_url": "https://repo/a.pdf"},
        {"is_oa": False, "version": "publishedVersion", "pdf_url": "https://closed/a.pdf"},
        {"is_oa": True, "version": "publishedVersion", "pdf_url": "https://pub/a.pdf"},
        {"is_oa": True, "version": None, "pdf_url": None,
         "landing_page_url": "https://dash/bitstream/17-086.pdf"},
        {"is_oa": True, "version": None, "pdf_url": None, "landing_page_url": "https://dash/1"}]}
    seen: list[str] = []

    def opener(request: Any, timeout: float = 0) -> Any:
        seen.append(request.full_url)
        return io.BytesIO(json.dumps(work).encode())

    tool = OpenAlexSearch(opener=opener)
    found = await tool.copies("https://doi.org/10.1037/XGE0000033")
    assert found == Copies("Drift grows", (
        PdfCopy("https://pub/a.pdf", True), PdfCopy("https://repo/a.pdf"),
        PdfCopy("https://dash/bitstream/17-086.pdf")))
    assert "/works/doi:10.1037/xge0000033?" in seen[0]
    assert await tool.copies("2305.14627") is None and len(seen) == 1


@pytest.mark.parametrize(("identifier", "expected"), [
    ("2305.14627v2", "2305.14627"), ("arXiv:2305.14627", "2305.14627"),
    ("10.48550/arXiv.2305.14627", "2305.14627"), ("cs/0112017", "cs/0112017"),
    ("10.1037/xge0000033", None), ("10.1000/2305.14627", None)])
async def test_arxiv_recognises_its_own_ids(identifier: str, expected: str | None) -> None:
    found = await ArxivSearch().copies(identifier)
    assert (found.pdfs[0].url if found else None) == (
        f"https://arxiv.org/pdf/{expected}" if expected else None)


# ── 先选后读：整条问答 ──────────────────────────────────────


class _Index(LiteratureSource):
    spec = ToolSpec("fake_search", "Search.", {"type": "object"})
    label = "Fake"

    async def call(self, arguments: Any) -> ToolResult:
        return ToolResult([Block(f"Title: Persona Drift\nAuthors: Gao, Li\nYear: 2025\n"
                                 f"DOI: 10.1234/drift\nAbstract: {ABSTRACT}")])

    async def search(self, plan: Any) -> list[Any]:
        return []

    async def copies(self, identifier: str) -> Copies:
        return Copies(f"{ABSTRACT} It is strongest after turn fifty.",
                      (PdfCopy("https://pub/a.pdf", True),))


async def _ask(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
               pdf: bytes | int) -> tuple[Any, dict[str, Any], str]:
    monkeypatch.setattr("urllib.request.urlopen", _Web({"https://pub/a.pdf": pdf}))
    store, llm, cfg = InMemorySourceDocumentStore(), _SynthLLM(), ToolsConfig()
    api = await _api(store, llm)
    box = ToolBox(config_provider=lambda: cfg, read_secret=lambda _r: "",
                  env=ToolEnv(cache_dir=tmp_path), tools=(_Index, ReadOpenPdf))
    model = _Model()
    model.script[1][0][1]["look_for"] = "participants errors"
    api.attach_tool_distributor(ToolDistributor(
        toolbox=box, store=store, client=model, config_provider=lambda: cfg))
    return api, await api.ask(question="alpha", collection="c1", external=True), llm.prompts[-1]


async def test_registered_papers_are_read_and_both_kinds_of_evidence_are_used(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api, result, prompt = await _ask(tmp_path, monkeypatch, _pdf("Persona Drift", METHOD))
    assert f"[external, abstract]\n{ABSTRACT} It is strongest after turn fifty." in prompt
    assert "(Page 2) [external, full text]\nWe recruited 361 participants" in prompt
    _local, abstract, passage = result["sources"]
    assert (abstract["basis"], passage["basis"]) == ("abstract", "full_text")
    assert abstract["doc_id"] == passage["doc_id"] and passage["pages"] == [2]
    assert passage["harvard_in_text"] == "Gao, 2025, PDF p. 2"    # 没推出印刷页码就写明是 PDF 页序
    assert "(Gao, 2025)" in result["answer"] and "2025a" not in result["answer"]
    summary = result["external"]
    assert (summary["used"], summary["full_text"], summary["cited"]) == (1, 1, 1)
    detail = await api.get_external_capture(summary["capture_id"])
    [source] = detail["sources"]                                   # 一篇仍是一条来源
    assert [e["basis"] for e in source["evidence"]] == ["abstract", "full_text"]
    reading = next(c for c in detail["calls"] if c["call_id"] == source["reading_call_id"])
    assert reading["tool"] == "read_open_pdf" and reading["arguments"]["for"] == "E1"


async def test_an_unreadable_paper_is_marked_abstract_only(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _api_, result, prompt = await _ask(tmp_path, monkeypatch, 403)
    assert "[external, abstract only]" in prompt and "turn fifty" in prompt
    assert [s.get("basis") for s in result["sources"]] == [None, "abstract_only"]
    assert (result["external"]["used"], result["external"]["full_text"]) == (1, 0)


async def test_answers_from_before_full_text_reading_claim_no_evidence() -> None:
    """更早的回答只给了模型登记的那一两句，来源栏不能说成给了整段摘要。"""
    store, cfg = InMemorySourceDocumentStore(), ToolsConfig()
    api = await _api(store, _SynthLLM())
    box = ToolBox(config_provider=lambda: cfg, read_secret=lambda _r: "",
                  env=ToolEnv(cache_dir=Path("/nonexistent")), tools=(_Index,))
    api.attach_tool_distributor(ToolDistributor(
        toolbox=box, store=store, client=_Model(), config_provider=lambda: cfg))
    result = await api.ask(question="alpha", collection="c1", external=True)
    [source] = (await api.get_external_capture(result["external"]["capture_id"]))["sources"]
    assert source["evidence"] == [] and source["reading_call_id"] == ""


def test_the_abstract_only_rule_is_added_only_when_needed() -> None:
    from engine.answers.answer_synthesis import external_rule
    from engine.domain.models import DocumentChunk

    def chunk(**meta: Any) -> DocumentChunk:
        return DocumentChunk("c", "d", 0, "text", "", metadata=meta)

    assert external_rule([chunk(), chunk(basis="full_text"), chunk(basis="abstract")], "en") == ""
    assert "never infer" in external_rule([chunk(basis="abstract_only")], "en")
    assert "不得据此推断" in external_rule([chunk(basis="abstract_only")], "zh")
