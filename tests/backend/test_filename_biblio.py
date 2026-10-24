"""domain 层文件名书目解析的契约测试（纯函数，无 I/O）。"""
from __future__ import annotations

import pytest

from kacore.domain.filename_biblio import FilenameBiblio, parse_filename_biblio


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
        ("Keller (1894) - Harbour Ledgers Volume III.pdf", ("Keller",), "1894", "Harbour Ledgers Volume III"),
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
