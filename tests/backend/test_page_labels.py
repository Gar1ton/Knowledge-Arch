"""印刷页码推断（P60）：引用写纸面上的页码，推不出时不猜。"""
from __future__ import annotations

import json
from pathlib import Path

import fitz

from engine.documents.ingest_manager import IngestManager
from engine.documents.page_labels import infer_page_labels
from engine.documents.pdf_dict_extractor import PDF_LABELS_KEY, extract_pages_from_doc
from engine.settings.config import SourceStoreConfig
from engine.storage.memory import InMemorySourceDocumentStore

BODY = "\n".join(f"Body line {i} of ordinary running text without folios." for i in range(12))


def _pages(folios: list[str | None], *, foot: bool = True) -> list[str]:
    """逐页原文：给出的页码单独印在页脚或页眉；None 表示这一页没印。"""
    return [
        BODY if folio is None else (f"{BODY}\n{folio}" if foot else f"{folio}\n{BODY}")
        for folio in folios
    ]


def _infer(folios: list[str | None], pdf_labels: list[str] | None = None) -> list[str]:
    raw = _pages(folios)
    return infer_page_labels(list(range(1, len(raw) + 1)), raw, pdf_labels or [])


def test_journal_offprint_starts_at_the_printed_number() -> None:
    # 首页不印页码是期刊惯例：由后面各页的偏移补上。
    assert _infer([None, "142", "143", "144", "145", "146"]) == [
        "141", "142", "143", "144", "145", "146"]


def test_running_heads_carry_the_number_beside_the_title() -> None:
    raw = [
        f"{n} Rivers and Culture\n{BODY}" if n % 2 == 0 else f"文献乙 / Counting Stones {n}\n{BODY}"
        for n in range(141, 149)
    ]
    assert infer_page_labels(list(range(1, 9)), raw) == [str(n) for n in range(141, 149)]


def test_letterspaced_folio_is_read_as_one_number() -> None:
    raw = [f"{' '.join(str(n))} _ C H A P T E R T H R E E\n{BODY}" for n in range(128, 135)]
    assert infer_page_labels(list(range(1, 8)), raw) == [str(n) for n in range(128, 135)]


def test_folio_in_the_middle_of_a_fixed_footer() -> None:
    # Frontiers：「期刊名 05 harbours.example」；MDPI：「Harbours 2026, 4, 1001 5 of 24」。
    frontiers = [f"{BODY}\nFrontiers in Harbours {n:02d} harbours.example" for n in range(4, 12)]
    assert infer_page_labels(list(range(1, 9)), frontiers) == [str(n) for n in range(4, 12)]
    mdpi = [f"Harbours 2026, 4, 1001 {n} of 24\n{BODY}" for n in range(2, 10)]
    assert infer_page_labels(list(range(1, 9)), mdpi) == [str(n) for n in range(2, 10)]


def test_proceedings_number_beats_the_papers_own_counter() -> None:
    raw = [BODY + "\n1"] + [f"{BODY}\n**{88 + n}** {n}" for n in range(2, 13)]
    assert infer_page_labels(list(range(1, 13)), raw) == [str(88 + n) for n in range(1, 13)]


def test_inserted_chapter_cover_does_not_take_the_next_page_number() -> None:
    """JSTOR 整本下载在每章前插一张封面，章首页又不印页码。"""
    folios: list[str | None] = [str(n) for n in range(24, 31)] + [None, None]
    folios += [str(n) for n in range(32, 40)]
    expected = [str(n) for n in range(24, 31)] + ["", "31"] + [str(n) for n in range(32, 40)]
    assert _infer(folios) == expected
    # PDF 标签把封面也标成 31：同样不采信。
    labels = [*(str(n) for n in range(24, 31)), "31", *(str(n) for n in range(31, 40))]
    assert _infer(folios, labels) == expected


def test_broken_label_table_never_breaks_extraction() -> None:
    """真实案例（文献丙 1974）：标签表从第二页才开始，PyMuPDF 读第一页会越界报错。"""
    doc = fitz.open()
    for _ in range(4):
        doc.new_page().insert_text((72, 72), "Body text of the page.")
    doc.xref_set_key(
        doc.pdf_catalog(), "PageLabels",
        "<</Nums[1<</P(p. 435)>>2<</P(p. 436)>>3<</P(p. 437)>>]>>",
    )
    numbers, raw, meta = extract_pages_from_doc(doc)
    assert numbers == [1, 2, 3, 4] and len(raw) == 4
    assert meta[PDF_LABELS_KEY] == ["", "p. 435", "p. 436", "p. 437"]
    assert infer_page_labels(numbers, raw, meta[PDF_LABELS_KEY]) == ["", "435", "436", "437"]


def test_unnumbered_plates_shift_the_offset_only_from_there_on() -> None:
    folios = [str(n) for n in range(10, 16)] + [None, None] + [str(n) for n in range(16, 22)]
    labels = _infer(folios)
    assert labels[:6] == [str(n) for n in range(10, 16)]
    assert labels[8:] == [str(n) for n in range(16, 22)]


def test_front_matter_is_not_given_invented_numbers() -> None:
    labels = _infer([None] * 6 + [str(n) for n in range(1, 9)])
    assert labels[:6] == [""] * 6
    assert labels[6:] == [str(n) for n in range(1, 9)]


def test_years_section_numbers_and_download_counters_are_not_page_numbers() -> None:
    raw = [
        f"Journal of Examples 2024\n{i} Section heading\n{BODY}\nPage {i} of 8"
        if i in (2, 5) else f"Journal of Examples 2024\n{BODY}\nPage {i} of 8"
        for i in range(1, 9)
    ]
    assert infer_page_labels(list(range(1, 9)), raw) == [""] * 8


def test_pdf_labels_fill_what_the_paper_does_not_print() -> None:
    folios: list[str | None] = [None] * 4 + [str(n) for n in range(1, 9)]
    labels = _infer(folios, ["Cover", "i", "ii", "iii", *(str(n) for n in range(1, 9))])
    assert labels == ["", "i", "ii", "iii", *(str(n) for n in range(1, 9))]


def test_printed_number_wins_over_a_wrong_pdf_label() -> None:
    # 真实案例：标签整体多 1（出版社把封面算进去了），页面上印的才是引用要用的。
    printed = [str(n) for n in range(187, 195)]
    assert _infer(list(printed), [str(n) for n in range(188, 196)]) == printed


def test_labels_that_merely_count_pages_are_ignored() -> None:
    assert _infer([None] * 6, [str(n) for n in range(1, 7)]) == [""] * 6


def test_labels_alone_are_used_when_nothing_is_printed() -> None:
    assert _infer([None] * 4, ["45", "46", "47", "48"]) == ["45", "46", "47", "48"]


async def test_chunks_and_pages_json_carry_printed_and_pdf_pages(tmp_path: Path) -> None:
    pdf = tmp_path / "offprint.pdf"
    doc = fitz.open()
    for n in range(141, 149):
        page = doc.new_page()
        page.insert_textbox(fitz.Rect(72, 90, 520, 700), f"Paragraph on sheet {n}. " * 60)
        page.insert_text((300, 760), str(n))
    doc.save(str(pdf))
    doc.close()
    store = InMemorySourceDocumentStore()
    manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path / "d")
    doc_id = await manager.ingest(
        title="offprint", file_path=str(pdf), content_type="application/pdf",
        size_bytes=pdf.stat().st_size, collection="default",
    )
    chunks = await store.list_chunks(doc_id)
    first = chunks[0].metadata
    assert first["page_number"] == 1 and first["page_labels"][0] == "141"
    assert all(len(c.metadata["page_labels"]) == len(c.metadata["pages"]) for c in chunks)
    pages = json.loads((tmp_path / "d/library" / doc_id / "pages.json").read_text("utf-8"))
    assert [p["label"] for p in pages] == [str(n) for n in range(141, 149)]


async def test_plain_text_upload_still_cites_page_one(tmp_path: Path) -> None:
    note = tmp_path / "note.md"
    note.write_text("# Note\n\nPlain text has no sheets.", encoding="utf-8")
    store = InMemorySourceDocumentStore()
    manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path / "d")
    doc_id = await manager.ingest(
        title="note", file_path=str(note), content_type="text/markdown",
        size_bytes=note.stat().st_size, collection="default",
    )
    assert (await store.list_chunks(doc_id))[0].metadata["page_labels"] == ["1"]
