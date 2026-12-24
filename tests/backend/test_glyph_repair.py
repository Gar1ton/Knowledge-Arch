"""逐页原始文字的字形修复（`glyph_repair`）：错编码连字、行尾连字符前的空格。"""
from __future__ import annotations

import pytest

from engine.documents.glyph_repair import repair_raw_pages
from engine.documents.markdown_extractor import build_pdf_artifact


@pytest.mark.parametrize("mark", ["ª", "½", "¢"])
def test_misencoded_fi_is_recognised_by_usage(mark: str) -> None:
    """同一个 fi 在不同字体里被存成不同符号；认的是整篇用法，不是某个固定符号。"""
    pages = [f"The {mark}rst de{mark}nition of the {mark}eld", f"was not ef{mark}cient enough"]
    assert repair_raw_pages(pages) == [
        "The first definition of the field", "was not efficient enough"
    ]


def test_two_ligatures_in_one_document_are_told_apart() -> None:
    pages = ["the ªrst ªnal deªnition", "a ºow of inºuence that reºects a ºexible conºict"]
    assert repair_raw_pages(pages) == [
        "the first final definition", "a flow of influence that reflects a flexible conflict"
    ]


@pytest.mark.parametrize("text", [
    "Véase el nº 5 y la 1ª edición de Mª Ángeles, nº 7, nº 8.",
    "½ cup of flour, 2½ hours, a ½inch gap and £5m",
    "第一½节 用中文写成，没有英文单词",
    "αx + βy, ∂f and ∑xi with ∆t",
])
def test_ordinary_uses_of_the_same_signs_are_left_alone(text: str) -> None:
    assert repair_raw_pages([text]) == [text]


def test_space_before_a_line_end_hyphen_is_removed_only_inside_a_word() -> None:
    pages = ["a quasi-democratic pro -\ncess of liking", "The system -\nwhich nobody liked",
             "another system came"]
    repaired = repair_raw_pages(pages)
    assert repaired[0] == "a quasi-democratic pro-\ncess of liking"
    assert repaired[1] == pages[1]


def test_repair_reaches_the_clean_text_and_the_stored_raw_pages() -> None:
    artifact = build_pdf_artifact([1], ["The ªrst deªnition of the ªeld was a pro -\ncess."], {})
    assert artifact.clean_markdown == "The first definition of the field was a process."
    assert artifact.raw_pages == ["The first definition of the field was a pro-\ncess."]
