"""扫描件 OCR 文字层、老式字体与书籍页眉的抽取回归（P46）。

起因：四份真实文献在上线版里分块出错——JSTOR / iLovePDF 扫描件（整页底图 + 不可见 OCR 文字层）
被找图当成一整张图、OCR 文字被当作图内文字删掉；缺 ToUnicode 的老式 Type1 字体整页变成 U+FFFD；
书的章页眉带着页码，逐字比较认不出来，混进正文；OCR 读出的行首竖线被当成表格行。
"""
from __future__ import annotations

from pathlib import Path

import fitz

from engine.documents.chunk_token_limits import limit_chunk_spans
from engine.documents.chunking import ChunkSpan
from engine.documents.figure_detection import detect_figures_in_file
from engine.documents.ingest_manager import extract_artifact
from engine.documents.markdown_extractor import (
    _detect_repeated_marginal_headers,
    _remove_marginal_noise,
    extract_pdf_markdown,
)
from engine.documents.pdf_dict_extractor import text_flags

_BODY = [
    "Consciousness is what makes the mind body problem really intractable today.",
    "Perhaps that is why current discussions of the problem give it little attention.",
    "The recent wave of reductionist euphoria has produced several analyses of mind.",
    "Every reductionist has his favorite analogy from modern science to offer here.",
]


def _gray_pixmap(width: int, height: int) -> fitz.Pixmap:
    pix = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, width, height), False)
    pix.set_rect(pix.irect, (200,))
    return pix


def _ocr_scan_pdf(path: Path, pages: int = 3) -> None:
    """每页铺满一张扫描底图，上面叠不可见（render_mode=3）的 OCR 文字层。"""
    doc = fitz.open()
    for page_idx in range(pages):
        page = doc.new_page(width=381, height=684)
        page.insert_image(page.rect, pixmap=_gray_pixmap(380, 680))
        for idx, line in enumerate(_BODY):
            text = line.replace(".", f" in part {page_idx + 1}.")
            page.insert_text((30, 80 + idx * 16), text, fontsize=8, render_mode=3)
    doc.save(path)
    doc.close()


def test_ocr_text_layer_over_page_scan_is_kept_as_body(tmp_path: Path) -> None:
    pdf = tmp_path / "ocr_scan.pdf"
    _ocr_scan_pdf(pdf)

    scan = detect_figures_in_file(str(pdf), "doc")
    assert scan.figures == []
    assert scan.masked_lines == {}
    assert scan.scanned_pages == []

    md = extract_artifact(pdf, "doc").clean_markdown
    for page_idx in range(3):
        for line in _BODY:
            assert line.replace(".", f" in part {page_idx + 1}.") in md


def test_image_only_scan_is_still_reported_as_scanned(tmp_path: Path) -> None:
    pdf = tmp_path / "image_only.pdf"
    doc = fitz.open()
    for _ in range(2):
        page = doc.new_page(width=381, height=684)
        page.insert_image(page.rect, pixmap=_gray_pixmap(380, 680))
    doc.save(pdf)
    doc.close()

    art = extract_artifact(pdf, "doc")
    assert art.scanned_pages == [1, 2]
    assert art.figures == []
    assert art.clean_markdown.strip() == ""


def test_large_photo_beside_body_text_is_still_a_figure(tmp_path: Path) -> None:
    """只有铺满页面且被文字覆盖的位图算底图；正文旁的大插图照旧是图。"""
    pdf = tmp_path / "photo.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    for idx, line in enumerate(_BODY):
        page.insert_text((60, 80 + idx * 16), line, fontsize=10)
    page.insert_image(fitz.Rect(60, 200, 535, 600), pixmap=_gray_pixmap(400, 340))
    page.insert_text((60, 620), "Figure 1. A grey test photograph.", fontsize=10)
    doc.save(pdf)
    doc.close()

    scan = detect_figures_in_file(str(pdf), "doc")
    assert [f.label for f in scan.figures] == ["Figure 1"]


def test_text_flags_fall_back_to_glyph_ids_for_unmapped_fonts() -> None:
    """缺 ToUnicode 的老字体：不带该标志时整页文字都是 U+FFFD。"""
    assert text_flags() & fitz.TEXT_CID_FOR_UNKNOWN_UNICODE
    assert text_flags() & fitz.TEXT_MEDIABOX_CLIP


def test_leading_vertical_bar_in_body_is_not_a_table_row(tmp_path: Path) -> None:
    pdf = tmp_path / "bar.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text(
        (60, 80), "The familiar and abstract province of others is described", fontsize=11
    )
    page.insert_text((60, 95), "| here as a lived space of the body and its own", fontsize=11)
    page.insert_text((60, 110), "orientation towards the world it inhabits daily.", fontsize=11)
    doc.save(pdf)
    doc.close()

    md = extract_pdf_markdown(str(pdf)).clean_markdown
    assert "\n|" not in md and not md.startswith("|")
    assert "\\| here as a lived space" in md


def test_running_heads_with_page_numbers_are_removed() -> None:
    pages = []
    for no in range(10, 18):
        head = f"{no} SENSIBLE SCENES" if no % 2 == 0 else f"BREADCRUMBS IN THE FOREST {no}"
        pages.append(f"{head}\n\nBody text of page {no} continues the argument.")
    pages[3] = pages[3].replace("BREADCRUMBS IN THE FOREST 13", "BREADCRUMBS IN THE FOREST ‘13")
    repeated = _detect_repeated_marginal_headers(pages)
    for text in pages:
        cleaned = _remove_marginal_noise(text, repeated)
        assert "SCENES" not in cleaned and "FOREST" not in cleaned
        assert "Body text of page" in cleaned


def test_running_heads_with_page_marks_and_single_words_are_removed() -> None:
    """「… Page 5 of 74」去掉页码再比；只有一个词的页眉要页码与页序同步、且只在隔页出现才算。"""
    marked = [
        f"Spahn et al. Critical Care (2019) 23:98 Page {no} of 74\n\nBody {no}." for no in (5, 6, 7)
    ]
    book = [
        f"{no} Introduction\n\nBody {no}." if no % 2 == 0 else f"Body {no}." for no in range(2, 9)
    ]
    journal = [
        f"{no} Diabetologia (2022) 65:1925-1966\n\nBody {no}." if no % 2 else f"Body {no}."
        for no in range(1925, 1932)
    ]
    footer = [f"Body {no}.\n\nPage {no} of 9" for no in range(1, 4)]
    for pages in (marked, book, journal, footer):
        repeated = _detect_repeated_marginal_headers(pages)
        cleaned = "\n".join(_remove_marginal_noise(page, repeated) for page in pages)
        for head in ("Spahn", "Introduction", "Diabetologia", "Page"):
            assert head not in cleaned
        assert cleaned.count("Body") == len(pages)


def test_numbered_headings_and_single_words_are_not_running_heads() -> None:
    pages = [f"{no} Introduction\n\nBody {no}." for no in range(1, 6)]
    pages += [f"{no} Methods\n\nBody {no}." for no in range(6, 9)]
    repeated = _detect_repeated_marginal_headers(pages)
    assert all(_remove_marginal_noise(p, repeated) == p for p in pages)


def test_budget_split_does_not_cut_a_footnote_number_fragment() -> None:
    lead = "24."
    body = " ".join(
        f"Note {idx} cites Ricoeur, Rule of Metaphor, page {idx}, on metonymy and synecdoche."
        for idx in range(40)
    )
    text = f"{lead}\n\n{body}"
    result = limit_chunk_spans(text, [ChunkSpan(0, len(text), {})])
    assert len(result) > 1
    assert ''.join(text[s.start:s.end] for s in result) == text
    assert all(len(text[s.start:s.end].strip()) > 20 for s in result)


def test_full_page_figure_with_visible_labels_is_still_a_figure(tmp_path: Path) -> None:
    """铺满页面的真插图上叠着可见的标注文字（流程图、框图），照旧是图。"""
    pdf = tmp_path / "full_page_figure.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(fitz.Rect(40, 60, 555, 760), pixmap=_gray_pixmap(500, 680))
    for idx in range(6):
        label = f"Stage {idx + 1}: organisation of section {idx + 1}"
        page.insert_text((80, 120 + idx * 90), label, fontsize=10)
    page.insert_text((60, 790), "Figure 1. Organization of the paper.", fontsize=10)
    doc.save(pdf)
    doc.close()

    scan = detect_figures_in_file(str(pdf), "doc")
    assert [f.label for f in scan.figures] == ["Figure 1"]


def _write_runs(page: fitz.Page, runs: list[tuple[float, str]], y: float = 100) -> None:
    """按给定横坐标逐段写字（同一文字对象），模拟排版系统把重音单独叠画在字母上。"""
    writer = fitz.TextWriter(page.rect)
    font = fitz.Font("helv")
    for x, text in runs:
        writer.append((x, y), text, font=font, fontsize=12)
    writer.write_text(page)


def test_spacing_accent_drawn_over_a_letter_is_composed(tmp_path: Path) -> None:
    pdf = tmp_path / "accents.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    font = fitz.Font("helv")
    m_w = font.text_length("M", fontsize=12)
    u_w = font.text_length("u", fontsize=12)
    accent_w = font.text_length("¨", fontsize=12)
    x_u = 72 + m_w
    # 重音在字母之前画、横向居中压在 u 上（LaTeX 的 \"u），抽出来本是「M¨uller」。
    _write_runs(page, [(72, "M"), (x_u + (u_w - accent_w) / 2, "¨"), (x_u, "u"),
                       (x_u + u_w, "ller studied the bat question in detail.")])
    # 独占一格、不压字母的同形符号（当撇号用）保持原样。
    page.insert_text((72, 130), "The author´s argument stays as written.", fontsize=12)
    doc.save(pdf)
    doc.close()

    md = extract_pdf_markdown(str(pdf)).clean_markdown
    assert "Müller studied the bat question" in md
    assert "author´s argument" in md
