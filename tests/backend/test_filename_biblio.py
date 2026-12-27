"""domain 层文件名书目解析的契约测试（纯函数，无 I/O）。"""
from __future__ import annotations

import pytest

from engine.domain.filename_biblio import (
    FilenameBiblio,
    parse_filename_biblio,
    parse_filename_candidate,
)


@pytest.mark.parametrize(
    ("filename", "authors", "year", "title"),
    [
        # 主格式：Author(s) (Year) - Title
        (
            "Perrin, Holt, Zeller and Shaw (2026) - Modelling Tidal Networks for "
            "Harbour-Planning.pdf",
            ("Perrin", "Holt", "Zeller", "Shaw"),
            "2026",
            "Modelling Tidal Networks for Harbour-Planning",
        ),
        (
            "DeLorne (2015) - Rivers as Slow Machines.pdf",
            ("DeLorne",),
            "2015",
            "Rivers as Slow Machines",
        ),
        ("Keller (1894) - Harbour Ledgers Volume III.pdf", ("Keller",), "1894",
         "Harbour Ledgers Volume III"),
        # & 连接的多作者
        (
            "Keller & Brandt (1845-1846) - Alpine Botany.pdf",
            ("Keller", "Brandt"),
            "1845",  # 年份区间取首年
            "Alpine Botany",
        ),
        # 变体格式：Author(s) - Year - Title（et al. 应被截断，只保留已列出的姓氏）
        (
            "Green et al. - 2016 - Field recording principles and practice.pdf",
            ("Green",),
            "2016",
            "Field recording principles and practice",
        ),
        (
            "Altmann - 1994 - A Grammar of Signals.pdf",
            ("Altmann",),
            "1994",
            "A Grammar of Signals",
        ),
        # 字面 n.d.（括号与连字符两种变体，大小写/加点不敏感）
        (
            "Jordan (n.d.) - Mapping the winter coast.pdf",
            ("Jordan",),
            "",
            "Mapping the winter coast",
        ),
        ("Smith - N.D. - Untitled Manuscript.pdf", ("Smith",), "", "Untitled Manuscript"),
        # Zotero 去重数字前缀
        (
            "16_Norden Ch.37 (n.d.) - 诺登. 潮汐篇 第三十七章.pdf",
            ("Norden Ch.37",),
            "",
            "诺登. 潮汐篇 第三十七章",
        ),
        # 中文标题 + 逗号分隔多作者
        (
            "Keller, Brandt (1845) - 克勒，勃兰特. 高山植物志.pdf",
            ("Keller", "Brandt"),
            "1845",
            "克勒，勃兰特. 高山植物志",
        ),
    ],
)
def test_parses_recognized_filename_patterns(
    filename: str, authors: tuple[str, ...], year: str, title: str
) -> None:
    result = parse_filename_biblio(filename)
    assert result == FilenameBiblio(authors=authors, year=year, title=title)


@pytest.mark.parametrize(
    "filename",
    [
        "",
        "just-a-random-filename.pdf",
        "NoYearNoDash.pdf",
        "2024 Annual Report.pdf",  # 裸年份、无作者/标题分段
        "(2020) - Missing Authors.pdf",  # 作者段为空
        "Author (2020) - .pdf",  # 标题段为空
    ],
)
def test_returns_none_when_pattern_is_not_confidently_recognized(filename: str) -> None:
    assert parse_filename_biblio(filename) is None


# ── `X - Y (年份)`：只切分，不判断 X 是不是人名（P61）──────────


@pytest.mark.parametrize(("filename", "expected"), [
    ("Mira Halden - The Quiet Geometry of Rivers (2004).pdf",
     ("Mira Halden", "2004", "The Quiet Geometry of Rivers")),
    ("Harbour Economies - Critical Perspectives (2019).pdf",
     ("Harbour Economies", "2019", "Critical Perspectives")),
    ("Green, Horn et al. - Field Recording (n.d.).pdf",
     ("Green, Horn", "", "Field Recording")),
])
def test_candidate_only_splits_the_three_parts(filename: str, expected: tuple) -> None:
    found = parse_filename_candidate(filename)
    assert found is not None and (found.authors, found.year, found.title) == expected
    assert parse_filename_biblio(filename) is None  # 没有证据前不能当成已确定的书目


@pytest.mark.parametrize("filename", [
    "DeLorne (2015) - Rivers as Slow Machines.pdf",  # 已由确定格式认出
    "04 - Chapter 4 Delta Theory.pdf",
    "Harbour Economies.pdf",
    "Well-being in Small Harbours (2020).pdf",
])
def test_other_shapes_are_not_candidates(filename: str) -> None:
    assert parse_filename_candidate(filename) is None


def test_missing_year_placeholder_still_gives_the_author() -> None:
    found = parse_filename_biblio("Tarrant (----) - TideWork.pdf")
    assert found == FilenameBiblio(authors=("Tarrant",), year="", title="TideWork")


@pytest.mark.parametrize("filename", [
    "s99999-000-1234-5.pdf",  # Nature：曾被拆成作者「s99999-000」、年份 2649、标题「2」
    "978-1-4039-8765-4.pdf",  # ISBN
    "0162-2439-2019-44-3.pdf",  # ISSN + 年卷期
    "ssrn-1234-5678.pdf",
    "nihms-1234-suppl.pdf",
    "2020-1234-5678.pdf",
])
def test_publisher_file_numbers_are_not_author_and_year(filename: str) -> None:
    assert parse_filename_biblio(filename) is None


def test_tight_dashes_still_work_for_a_real_name_and_year() -> None:
    assert parse_filename_biblio("Halden-2004-The Quiet Geometry of Rivers.pdf") == (
        FilenameBiblio(("Halden",), "2004", "The Quiet Geometry of Rivers"))
