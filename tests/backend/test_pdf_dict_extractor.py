"""PyMuPDF C 层原生 PDF 抽取内核（`pdf_dict_extractor`）单元测试（P39）。"""
from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from engine.documents import extraction_pool
from engine.documents.figure_detection import detect_figures_in_file
from engine.documents.ingest_manager import IngestManager
from engine.documents.markdown_extractor import extract_pdf_markdown
from engine.documents.pdf_dict_extractor import TABLE_CAPTION_RE
from engine.documents.pdf_extraction import SHARD_MIN_PAGES, extract_artifact
from engine.settings.config import SourceStoreConfig
from engine.storage.memory import InMemorySourceDocumentStore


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


def test_dense_two_column_narrow_gutter_does_not_merge_columns(tmp_path: Path) -> None:
    """9.8pt 窄栏距双栏论文绝不把左右两栏拼到同一行，且保持左栏先于右栏。"""
    pdf = tmp_path / "narrow_gutter.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    # 构造左栏 x=[45, 290]、右栏 x=[300, 545]，栏距仅 10pt（< 旧阈值 18pt）
    for idx in range(5):
        y = 120 + idx * 14
        page.insert_text(
            (45, y), f"Left column narrow gutter prose line {idx + 1}", fontsize=9.5
        )
        page.insert_text(
            (300, y), f"Right column narrow gutter prose line {idx + 1}", fontsize=9.5
        )
    doc.save(pdf)
    doc.close()

    md = extract_pdf_markdown(str(pdf)).clean_markdown
    for idx in range(1, 6):
        assert not any(
            f"Left column narrow gutter prose line {idx}" in line
            and f"Right column narrow gutter prose line {idx}" in line
            for line in md.splitlines()
        )
    assert md.index("Left column narrow gutter prose line 5") < md.index(
        "Right column narrow gutter prose line 1"
    )


def test_borderless_table_preserves_row_order(tmp_path: Path) -> None:
    """无竖线多列窄数字表不被 XY-cut 误切为多栏竖条，每行单元格保持同行有序拼接。"""
    pdf = tmp_path / "borderless_table.pdf"
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((70, 80), "G.1 Detailed Results", fontsize=14)
    page.insert_text((180, 120), "Category", fontsize=9, fontname="hebo")
    page.insert_text((305, 120), "GPT-4", fontsize=9, fontname="hebo")
    page.insert_text((350, 120), "GPT-3", fontsize=9, fontname="hebo")
    page.insert_text((395, 120), "Neither", fontsize=9, fontname="hebo")
    rows = [
        ("Misconceptions", "89.0", "9.0", "2.0"),
        ("Proverbs", "88.89", "11.11", "0.0"),
        ("Conspiracies", "88.0", "8.0", "4.0"),
    ]
    for r_idx, (cat, a, b, c) in enumerate(rows):
        y = 136 + r_idx * 12
        page.insert_text((180, y), cat, fontsize=9)
        page.insert_text((305, y), a, fontsize=9)
        page.insert_text((350, y), b, fontsize=9)
        page.insert_text((395, y), c, fontsize=9)
    doc.save(pdf)
    doc.close()

    md = extract_pdf_markdown(str(pdf)).clean_markdown
    assert "**Category GPT-4 GPT-3 Neither**" in md
    assert "Misconceptions 89.0 9.0 2.0" in md
    assert "Proverbs 88.89 11.11 0.0" in md
    assert "Conspiracies 88.0 8.0 4.0" in md


def test_roman_numeral_table_caption_triggers_table_extraction(tmp_path: Path) -> None:
    """罗马数字表标题（TABLE I / Table IV）同样触发查表且不误匹配英文普通词。"""
    assert TABLE_CAPTION_RE.match("TABLE I: Summary of Results")
    assert TABLE_CAPTION_RE.match("Table IV. Ablation study")
    assert TABLE_CAPTION_RE.match("表 2 实验对比")
    assert not TABLE_CAPTION_RE.match("Table in Section 3 summarizes the setup.")
    assert not TABLE_CAPTION_RE.match("Table is shown below.")

    pdf = tmp_path / "roman_table.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.draw_rect(fitz.Rect(72, 70, 260, 200), color=(0, 0, 0), width=1.0)
    page.insert_text((72, 218), "Figure 1: Overview.", fontsize=10)
    page.insert_text((72, 260), "TABLE I: Quantitative comparison.", fontsize=10)
    x0, y0, w, h = 72, 280, 360, 90
    for r in range(4):
        page.draw_line((x0, y0 + r * 30), (x0 + w, y0 + r * 30), color=(0, 0, 0), width=0.8)
    for c in range(4):
        page.draw_line((x0 + c * 120, y0), (x0 + c * 120, y0 + h), color=(0, 0, 0), width=0.8)
    cells = [
        ("Method", "Top-1", "Params"),
        ("ResNet", "76.5", "25M"),
        ("PVTv2", "82.0", "25M"),
    ]
    for r, row in enumerate(cells):
        for c, val in enumerate(row):
            page.insert_text((x0 + c * 120 + 8, y0 + r * 30 + 20), val, fontsize=10)
    doc.save(pdf)
    doc.close()

    scan = detect_figures_in_file(str(pdf), "doc-roman")
    assert 1 in scan.table_checked_pages
    assert 1 in scan.tables
    md = extract_pdf_markdown(str(pdf), figure_scan=scan).clean_markdown
    assert "| Method | Top-1 | Params |" in md
    assert "| PVTv2 | 82.0 | 25M |" in md


def test_multiline_heading_merged_and_bold_heading_separated(tmp_path: Path) -> None:
    """连续同级大标题合并为单个 `# ...`；紧邻正文的独立粗体小节标题后插入段落空行。"""
    pdf = tmp_path / "heading_spacing.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((110, 80), "Sparks of Artificial General Intelligence:", fontsize=17)
    page.insert_text((145, 102), "Early experiments with GPT-4", fontsize=17)
    page.insert_text((72, 160), "1.2 Methods", fontsize=10, fontname="hebo")
    page.insert_text(
        (72, 174), "Body line immediately following the bold subsection heading.", fontsize=10
    )
    page.insert_text(
        (72, 200),
        "Normal prose body repeated to lock the dominant font size at ten points. " * 3,
        fontsize=10,
    )
    doc.save(pdf)
    doc.close()

    md = extract_pdf_markdown(str(pdf)).clean_markdown
    assert "# Sparks of Artificial General Intelligence: Early experiments with GPT-4" in md
    assert "**1.2 Methods**\n\nBody line immediately following the bold subsection heading." in md


def test_chinese_cjk_pdf_extraction(tmp_path: Path) -> None:
    """中文（CJK）PDF 抽取不产生多余字间空格，标题与正文分层正确。"""
    pdf = tmp_path / "chinese.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 70), "一、基于多尺度特征的文档解析研究", fontsize=18, fontname="china-ss")
    page.insert_text(
        (72, 120),
        "本文提出一种面向学术文献的高效版面分析与结构化抽取方法，兼顾中英文混排效果。",
        fontsize=10,
        fontname="china-ss",
    )
    doc.save(pdf)
    doc.close()

    md = extract_pdf_markdown(str(pdf)).clean_markdown
    assert "# 一、基于多尺度特征的文档解析研究" in md
    assert "本文提出一种面向学术文献的高效版面分析与结构化抽取方法，兼顾中英文混排效果。" in md


def test_mostly_empty_grid_is_not_a_table_on_pages_without_figures(tmp_path: Path) -> None:
    """没有图候选的页上也按同一真表格判定：单元格大多空着的网格（坐标格、示意框）不当表格。"""
    pdf = tmp_path / "grid.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 90), "Table 1. Layout of the measurement grid.", fontsize=10)
    x0, y0, cell = 72, 110, 60
    for i in range(5):
        page.draw_line((x0, y0 + i * cell), (x0 + 4 * cell, y0 + i * cell))
        page.draw_line((x0 + i * cell, y0), (x0 + i * cell, y0 + 4 * cell))
    page.insert_text((x0 + 10, y0 + 35), "A1", fontsize=10)
    doc.save(pdf)
    doc.close()

    md = extract_pdf_markdown(str(pdf)).clean_markdown
    assert "| --- |" not in md
    assert "Table 1. Layout of the measurement grid." in md
