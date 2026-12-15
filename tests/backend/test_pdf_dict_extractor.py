"""PyMuPDF C 层原生 PDF 抽取内核（`pdf_dict_extractor`）单元测试（P39）。"""
from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from kacore.config import SourceStoreConfig
from kacore.managers import extraction_pool
from kacore.managers.figure_detection import detect_figures_in_file
from kacore.managers.ingest_manager import SHARD_MIN_PAGES, IngestManager, extract_artifact
from kacore.managers.markdown_extractor import extract_pdf_markdown
from kacore.repository.source_store.memory import InMemorySourceDocumentStore


def test_two_column_with_full_width_title_orders_left_before_right(tmp_path: Path) -> None:
    """通栏标题在最前，下面左右双栏按左栏先于右栏排序。"""
    pdf = tmp_path / "two_col.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 70), "Unified Transformer Architecture for Science", fontsize=18)
    for idx in range(4):
        page.insert_text(
            (60, 140 + idx * 24), f"Left column paragraph line {idx + 1}.", fontsize=11
        )
        page.insert_text(
            (320, 140 + idx * 24), f"Right column paragraph line {idx + 1}.", fontsize=11
        )
    doc.save(pdf)
    doc.close()

    art = extract_pdf_markdown(str(pdf))
    md = art.clean_markdown
    assert "# Unified Transformer Architecture for Science" in md
    assert md.index("Unified Transformer") < md.index("Left column paragraph line 4")
    assert md.index("Left column paragraph line 4") < md.index("Right column paragraph line 1")


def test_centered_section_between_columns_splits_horizontal_bands(tmp_path: Path) -> None:
    """双栏中间穿插跨越分栏中线的居中短标题时，按水平带先上双栏、再居中块、再下双栏。"""
    pdf = tmp_path / "mixed_band.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=842)
    page.insert_text((60, 100), "Top left band text one.", fontsize=11)
    page.insert_text((60, 125), "Top left band text two.", fontsize=11)
    page.insert_text((340, 100), "Top right band text one.", fontsize=11)
    page.insert_text((340, 125), "Top right band text two.", fontsize=11)
    page.insert_text((250, 200), "Centered Interlude Heading", fontsize=14)
    page.insert_text((60, 260), "Bottom left band text one.", fontsize=11)
    page.insert_text((60, 285), "Bottom left band text two.", fontsize=11)
    page.insert_text((340, 260), "Bottom right band text one.", fontsize=11)
    page.insert_text((340, 285), "Bottom right band text two.", fontsize=11)
    doc.save(pdf)
    doc.close()

    art = extract_pdf_markdown(str(pdf))
    md = art.clean_markdown
    assert md.index("Top left band text two.") < md.index("Top right band text one.")
    assert md.index("Top right band text two.") < md.index("Centered Interlude Heading")
    assert md.index("Centered Interlude Heading") < md.index("Bottom left band text one.")
    assert md.index("Bottom left band text two.") < md.index("Bottom right band text one.")


def test_bold_subsection_and_font_size_hierarchy(tmp_path: Path) -> None:
    """大字号转为 `#`/`##` 标题，10pt 纯粗体短行包裹为 `**...**` 小节标题。"""
    pdf = tmp_path / "headings.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 70), "Main Paper Title", fontsize=18)
    page.insert_text((72, 110), "1 Introduction", fontsize=14)
    page.insert_text((72, 140), "1.2 Methods", fontsize=10, fontname="helv")
    # Insert a bold line explicitly using Helvetica-Bold
    page.insert_text((72, 165), "1.3 Bold Subsection", fontsize=10, fontname="hebo")
    page.insert_text(
        (72, 195),
        "Ordinary body prose repeated enough times to dominate the body font size count " * 4,
        fontsize=10,
        fontname="helv",
    )
    doc.save(pdf)
    doc.close()

    art = extract_pdf_markdown(str(pdf))
    md = art.clean_markdown
    assert "# Main Paper Title" in md
    assert "## 1 Introduction" in md
    assert "**1.3 Bold Subsection**" in md


def test_table_reused_from_figure_scan_without_second_find_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """带 Table 标题的线框表只调一次 `find_tables`，输出 GFM 表格且正文不重复单元格文字。"""
    pdf = tmp_path / "table_paper.pdf"
    doc = fitz.open()
    page = doc.new_page()
    # 需要同时存在一个较大候选区域，确保 figure_detection 在本页跑 _real_tables。
    page.draw_rect(fitz.Rect(72, 70, 260, 220), color=(0, 0, 0), width=1.0)
    page.insert_text((72, 238), "Figure 1: Model diagram.", fontsize=10)
    page.insert_text((72, 280), "Table 1: Benchmark scores across splits.", fontsize=10)
    x0, y0, w, h = 72, 300, 360, 90
    for r in range(4):
        page.draw_line((x0, y0 + r * 30), (x0 + w, y0 + r * 30), color=(0, 0, 0), width=0.8)
    for c in range(4):
        page.draw_line((x0 + c * 120, y0), (x0 + c * 120, y0 + h), color=(0, 0, 0), width=0.8)
    cells = [
        ("Model", "Precision", "Recall"),
        ("Alpha", "0.91", "0.88"),
        ("Beta", "0.95", "0.92"),
    ]
    for r, row in enumerate(cells):
        for c, val in enumerate(row):
            page.insert_text((x0 + c * 120 + 8, y0 + r * 30 + 20), val, fontsize=10)
    doc.save(pdf)
    doc.close()

    scan = detect_figures_in_file(str(pdf), "doc-t")
    assert 1 in scan.table_checked_pages
    assert 1 in scan.tables

    def fail_find_tables(*args, **kwargs):
        raise AssertionError("extract_pdf_markdown must reuse tables from FigureScan")

    monkeypatch.setattr(fitz.Page, "find_tables", fail_find_tables)
    art = extract_pdf_markdown(str(pdf), figure_scan=scan)
    md = art.clean_markdown
    assert "| Model | Precision | Recall |" in md
    assert "| Alpha | 0.91 | 0.88 |" in md
    assert md.count("Alpha") == 1


async def test_native_sharded_long_pdf_matches_single_process(tmp_path: Path) -> None:
    """P39 原生抽取下，长文档分片并行与单进程结果逐字节完全一致。"""
    pdf = tmp_path / "long_native.pdf"
    doc = fitz.open()
    for page_idx in range(SHARD_MIN_PAGES + 6):
        page = doc.new_page()
        page.insert_text((72, 42), "Annual Conference Header", fontsize=9)
        if page_idx % 8 == 0:
            page.insert_text((72, 76), f"{page_idx // 8 + 1} Results", fontsize=16)
        page.insert_text(
            (72, 120),
            f"Page {page_idx + 1} prose body discussing native PyMuPDF extraction.",
            fontsize=11,
        )
    doc.save(pdf)
    doc.close()

    manager = IngestManager(
        source_store=InMemorySourceDocumentStore(),
        config=SourceStoreConfig(),
        data_dir=tmp_path / "data",
    )
    sharded = await manager._extract_artifact(pdf, "doc-long")
    single = await extraction_pool.run_in_subprocess(extract_artifact, pdf, "doc-long")
    assert sharded == single
