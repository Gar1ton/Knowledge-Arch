"""文件名里的作者必须由论文自己的内容证实（P61）：宁可认不出，也不给引用编作者。"""
from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from engine.documents.author_evidence import confirm_filename_biblio, confirm_pdf_author
from engine.documents.ingest_manager import IngestManager
from engine.settings.config import SourceStoreConfig
from engine.storage.memory import InMemorySourceDocumentStore

HALDEN = "Mira Halden - The Quiet Geometry of Rivers (2004).pdf"
TITLE = "The Quiet Geometry of Rivers"


def _creators(filename: str, *pages: str, author: str = "") -> tuple[str, ...] | None:
    found = confirm_filename_biblio(filename, pages, author)
    return found.creators if found else None


# ── 四种证据，各自单独就够 ────────────────────────────────────


@pytest.mark.parametrize("page", [
    f"{TITLE}\n\nMira Halden\n\nNorthgate University Press",  # 书名页署名
    "# THE QUIET GEOMETRY\n# OF RIVERS\n**MIRA HALDEN**1",  # 标题折行、带角标
    "© Mira Halden, 2004\nNorthgate University Press Ltd",  # 版权行
    "Copyright © 2004 by Mira Halden. All rights reserved.",
    f"Halden, M. (2004) {TITLE}. Northgate: NUP.",  # 书目
])
def test_one_piece_of_evidence_is_enough(page: str) -> None:
    found = confirm_filename_biblio(HALDEN, [page])
    assert found is not None
    assert (found.creators, found.year, found.title) == (("Halden, Mira",), "2004", TITLE)


@pytest.mark.parametrize("author", ["Mira Halden", "Halden, Mira", "Jane Doe; Mira Halden"])
def test_pdf_author_field_counts(author: str) -> None:
    assert _creators(HALDEN, "no text about it", author=author) == ("Halden, Mira",)


# ── 没有证据就不认 ────────────────────────────────────────────


@pytest.mark.parametrize("page", [
    "",
    "Mira Halden is mentioned here, and so are rivers.",
    "As Halden, M. (2010) argues in The Weight of Snow, water circulates.",
    f"{TITLE}\nMira Halden argues that rivers shape valleys.",  # 以名字开头的正文句子
])
def test_a_mere_mention_is_not_evidence(page: str) -> None:
    assert _creators(HALDEN, page) is None


def test_main_title_and_subtitle_are_not_taken_for_an_author() -> None:
    page = ("Harbour Economies\nCritical Perspectives\nEdited by Jane Doe\n"
            "© 2019 Harbour Economies Research Group\n"
            "Critical Perspectives\nHarbour Economies")
    assert _creators("Harbour Economies - Critical Perspectives (2019).pdf", page) is None


def test_the_person_a_book_is_about_is_not_its_author() -> None:
    page = ("Henri Morvan\nKey Ideas\nEdited by Martin Grell\n"
            "Morvan, H. (1984) Gradients. Morvan, Henri (1990) The Logic of Tides.")
    name = "Henri Morvan - Key Ideas (2014).pdf"
    assert _creators(name, page) is None
    assert _creators(name, page, author="Martin Grell") is None


def test_title_with_a_comma_is_not_read_as_surname_first() -> None:
    page = "Salt, Rope and Timber\nOtto Keller\nSalt, Rope and Timber was read in 1865."
    assert _creators("Salt, Rope - and Timber (1865).pdf", page) is None


def test_a_lone_word_needs_metadata_or_a_citation() -> None:
    name = "Berglund - What Do the Old Trees Remember (1974).pdf"
    assert _creators(name, "What Do the Old Trees Remember\nBerglund") is None
    entry = "Berglund, T. (1974). What do the old trees remember? 12(3)"
    assert _creators(name, entry) == ("Berglund",)
    assert _creators(name, "", author="Tove Berglund") == ("Berglund",)


def test_chapter_numbers_are_never_authors() -> None:
    assert _creators("04 - Delta Theory (2011).pdf", "Network Theory\n04", author="04") is None


# ── 名字的写法 ────────────────────────────────────────────────


@pytest.mark.parametrize(("raw", "creators"), [
    ("Halden, Mira", ("Halden, Mira",)),
    ("Mira Halden, Jane Doe", ("Halden, Mira", "Doe, Jane")),
    ("Mira Halden and Jane Doe", ("Halden, Mira", "Doe, Jane")),
    ("Mira Halden & Jan van der Berg", ("Halden, Mira", "van der Berg, Jan")),
])
def test_author_lists(raw: str, creators: tuple[str, ...]) -> None:
    assert _creators(f"{raw} - {TITLE} (2004).pdf", f"{TITLE}\nMira Halden") == creators


def test_compound_surname_follows_the_paper_itself() -> None:
    page = "Growing Up Coastal\nMaría García Márquez\nGarcía Márquez, M. (2020)."
    assert _creators("María García Márquez - Growing Up Coastal (2020).pdf", page) == (
        "García Márquez, María",)


def test_chinese_author_line() -> None:
    page = "情感的文化政治 导论\n汪民安\n北京大学出版社"
    assert _creators("汪民安 - 情感的文化政治 导论 (2012).pdf", page) == ("汪民安",)


# ── 文件名里没有作者：PDF 自带的作者信息（P62）──────────────────

HARBOURS = "Harbour Economies"


@pytest.mark.parametrize(("author", "page", "creators"), [
    ("Varnek, Tom;", f"{HARBOURS}\nTom Varnek\nnorthgate", ("Varnek, Tom",)),
    ("Tom Varnek", "Copyright © Tom Varnek 2017", ("Varnek, Tom",)),
    ("Otto Keller", f"##### Otto Keller\n# {HARBOURS}", ("Keller, Otto",)),  # 作者印在标题上方
    ("Mao Li; Frederick G. Conrad", f"{HARBOURS}\nMao Li1, Frederick G. Conrad2",
     ("Li, Mao", "Conrad, Frederick G.")),
])
def test_pdf_author_is_used_when_the_paper_prints_it(
    author: str, page: str, creators: tuple[str, ...]
) -> None:
    assert confirm_pdf_author(author, [HARBOURS], [page]) == creators


@pytest.mark.parametrize("author", [
    "Kiko", "Usuario", "Barnacle",  # 制作者的电脑用户名
    "", "Microsoft Office User", "user@example.com",
    "Edited by Ines Falkner and Glen Garrow",
    "Lidia Brandvold (Northgate University, Norway), Taro Kamiya (Tokyo)",
])
def test_account_names_and_notes_in_the_author_field_are_ignored(author: str) -> None:
    page = f"{HARBOURS}\nTom Varnek\n{author} opened this file."
    assert confirm_pdf_author(author, [HARBOURS], [page]) is None


def test_volume_editors_are_not_the_chapter_author() -> None:
    page = ("Performing Tidal Music\nStella Sund\nNorthgate University\n"
            "In: Norway's Contemporary Harbour Culture, edited by Martin Rask, Haruki Yonemura")
    assert confirm_pdf_author("Martin Rask; Haruki Yonemura",
                              ["Performing Tidal Music"], [page]) is None


def test_a_later_mention_in_the_front_pages_is_not_enough() -> None:
    page = f"{HARBOURS}\nAcknowledgements\nI thank Jane Doe for reading the draft."
    assert confirm_pdf_author("Jane Doe", [HARBOURS], [page]) is None


def test_the_pdf_title_locates_the_byline_when_the_file_name_is_meaningless() -> None:
    page = "Shared Boats and the Commons\nYara Benholt\nNorthgate University"
    titles = ["1-s2.0-S0000000000000001-main", "Shared Boats and the Commons"]
    assert confirm_pdf_author("Yara Benholt", titles, [page]) == ("Benholt, Yara",)
    assert confirm_pdf_author("Yara Benholt", titles[:1], [page]) is None


# ── 旁边印着的别人（P64，均为真实案例）───────────────────────────


def _pdf_author(author: str, title: str, *pages: str) -> tuple[str, ...] | None:
    return confirm_pdf_author(author, [title], pages)


def test_the_previous_bibliography_entry_is_not_the_author() -> None:
    """上一条书目的末尾碰上页眉里的本文标题。"""
    page = ("Hale, U. 2016. On the Making of Clay Objects. Northgate: NUP.\n"
            "The subject of tides: coastal 81")
    assert _creators("Una Hale - The Subject of Tides (2019).pdf", page) is None


@pytest.mark.parametrize("entry", [
    "Halden, M., Doe, J. and van Dijk, T. (2004) {}",
    "Halden, M., & Doe, J. (2004). {}",
    "Halden, M. and Jane Doe. 2004a. “{}",
    "Halden, M. et al. (2004, March) {}",
])
def test_coauthors_and_year_may_stand_between_name_and_title(entry: str) -> None:
    assert _creators(HALDEN, entry.format(TITLE)) == ("Halden, Mira",)


def test_chapter_contributors_are_not_the_author_of_the_book() -> None:
    front = ["Coastal Roots", "Edited by Livia Ferrante", "© 2021 Livia Ferrante", "Contents", "x"]
    chapter = "Open Access. © 2021 Marco Sella, published by Example Press."
    assert _pdf_author("Marco Sella", "Coastal Roots", *front, chapter) is None
    assert _pdf_author("Livia Ferrante", "Coastal Roots", *front, chapter) == ("Ferrante, Livia",)


@pytest.mark.parametrize("author", ["Gregor Hamm", "Selma Cole", "Leo Marsh"])
def test_other_authors_in_a_series_list_are_not_confirmed(author: str) -> None:
    same_line = ("Harbour Library\nRita Espinosa, Ports\nGregor Hamm, Driftwood\n"
                 f"Tom Varnek, {HARBOURS}\nLeo Marsh, Aesthetics")
    own_line = ("Studies in Media\nRopes and Knots\nHelga Stern\nWinter Moorings\nSelma Cole\n"
                f"{HARBOURS}\nTom Varnek\nCoastal Analytics\nLeo Marsh")
    assert _pdf_author(author, HARBOURS, same_line, own_line) is None
    assert _pdf_author("Tom Varnek", HARBOURS, own_line) == ("Varnek, Tom",)


def test_institutions_and_headings_beside_the_title_are_not_people() -> None:
    page = (f"{HARBOURS}\nWesthaven University\nBook Author\n"
            "Every university in the sample asked the author of the book for a copy.")
    assert _pdf_author("Westhaven University", HARBOURS, page) is None
    assert _pdf_author("Book Author", HARBOURS, page) is None


def test_affiliation_below_the_byline_is_not_the_author() -> None:
    page = f"{HARBOURS}\nTom Varnek\nEasthaven University"
    assert _pdf_author("Easthaven University", HARBOURS, page) is None


def test_a_coauthor_printed_first_does_not_hide_the_first_author() -> None:
    """分栏排版常把后面的合著者抽到前面（真实案例）。"""
    page = f"{HARBOURS}\nAn Qiao1\nBo Ren1\nCai Shen1"
    assert _pdf_author("Bo Ren; Cai Shen; An Qiao", HARBOURS, page) == (
        "Ren, Bo", "Shen, Cai", "Qiao, An")


def test_surname_that_is_also_a_common_word_needs_the_initial_form() -> None:
    page = "Field Recording\nEllen Green\nThe walls were painted green in every room."
    assert _pdf_author("Ellen Green", "Field Recording", page) is None
    assert _pdf_author("Ellen Green", "Field Recording", page, "Green, E. (2012) Home.") == (
        "Green, Ellen",)


# ── 接进入库与重抽 ────────────────────────────────────────────


def _pdf(path: Path, *lines: str, author: str = "") -> Path:
    doc = fitz.open()
    doc.set_metadata({"author": author})
    page = doc.new_page()
    for n, line in enumerate(lines):
        page.insert_text((72, 100 + 40 * n), line, fontsize=12)
    doc.save(str(path))
    doc.close()
    return path


async def _upload(tmp_path: Path, *lines: str, name: str = HALDEN, author: str = ""):
    store = InMemorySourceDocumentStore()
    manager = IngestManager(source_store=store, config=SourceStoreConfig(), data_dir=tmp_path / "d")
    pdf = _pdf(tmp_path / "book.pdf", *lines, author=author)
    doc_id = await manager.ingest(title=name, file_path=str(pdf), content_type="application/pdf",
                                  size_bytes=pdf.stat().st_size, collection="default")
    return store, manager, doc_id


async def test_import_fills_author_year_and_clean_title(tmp_path: Path) -> None:
    store, _, doc_id = await _upload(tmp_path, TITLE, "Mira Halden", "Northgate University Press")
    doc = await store.get_document(doc_id)
    assert doc.title == TITLE
    assert doc.local_meta["creators"] == ["Halden, Mira"] and doc.local_meta["year"] == "2004"


async def test_unconfirmed_name_stays_unknown_and_keeps_the_file_name(tmp_path: Path) -> None:
    store, _, doc_id = await _upload(tmp_path, "A page that says nothing about its author.")
    doc = await store.get_document(doc_id)
    assert doc.title == HALDEN and "creators" not in doc.local_meta


async def test_reextraction_confirms_later_but_never_replaces_user_edits(tmp_path: Path) -> None:
    """扫描件入库时没有字，OCR 之后重抽才有内容可核对；用户填过的不动。"""
    store, manager, doc_id = await _upload(tmp_path, "Nothing readable yet.")
    _pdf(manager.bundle_dir(doc_id) / "original.pdf", TITLE, "Mira Halden")
    await manager.reextract_document(doc_id)
    doc = await store.get_document(doc_id)
    assert doc.title == TITLE and doc.local_meta["creators"] == ["Halden, Mira"]
    assert doc.needs_reindex

    doc.title, doc.local_meta["creators"] = "My title", ["Halden, M. (ed.)"]
    await store.update_document(doc)
    await manager.reextract_document(doc_id)
    doc = await store.get_document(doc_id)
    assert doc.title == "My title" and doc.local_meta["creators"] == ["Halden, M. (ed.)"]


async def test_import_falls_back_to_the_pdf_author_field(tmp_path: Path) -> None:
    store, _, doc_id = await _upload(tmp_path, HARBOURS, "Tom Varnek",
                                     name="Harbour Economies.pdf", author="Varnek, Tom;")
    doc = await store.get_document(doc_id)
    assert doc.title == HARBOURS and doc.local_meta["creators"] == ["Varnek, Tom"]
    assert not doc.local_meta.get("year")  # PDF 的制作日期不是出版年份，不拿来充数


async def test_a_surname_from_the_file_name_is_not_replaced_by_the_pdf_field(
    tmp_path: Path,
) -> None:
    store, _, doc_id = await _upload(tmp_path, HARBOURS, "Tom Varnek",
                                     name="Smith (2017) - Harbour Economies.pdf",
                                     author="Tom Varnek")
    assert (await store.get_document(doc_id)).local_meta["creators"] == ["Smith"]
