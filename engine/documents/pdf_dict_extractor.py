"""基于 PyMuPDF C 层 `get_text("dict")` 的原生 PDF → Markdown 抽取内核（P39）。

为什么替代 pymupdf4llm：pymupdf4llm 0.0.27 对每页做纯 Python 字符级 `find_tables` 与
复杂矩形合并，实测 12 篇 406 页单核耗时 ~97s（占本地总耗时 81%）。而 PyMuPDF C 层
`get_text("dict")` 仅需 ~4.7s 即可返回全部行、span 坐标、字号与粗斜体标志。

本模块仅依赖 PyMuPDF（无 pymupdf4llm、无新增依赖、不复制上游源码）：
  1. 全篇/分片字号统计确定正文基准字号与 `#` 标题等级（`compute_pdf_header_map`）。
  2. 同行片段合并与 XY-cut 递归分栏阅读顺序（兼容通栏标题/摘要/居中短标题/跨栏表）。
  3. 表格复用 `figure_detection` 已抽出的结果，未查页仅在含表标题时调一次 `find_tables`。
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from typing import Any

from engine.documents.pdf_lines import (
    ROW_Y_TOLERANCE_PT,
    LineTuple,
    merge_adjacent_runs,
    split_margin_text,
)
from engine.documents.pdf_reading_order import (
    TABLE_CAPTION_MAX_GAP,
    TABLE_CAPTION_RE,
    OrderItem,
    order_page,
)
from engine.domain.figures import BBox

# 真表格判定（找图与正文抽取共用）：单元格有字的最低比例；离表标题的距离见 pdf_reading_order。
TABLE_MIN_FILLED_RATIO = 0.5

# 逐页的 PDF 页码标签随元数据一起交出去（分片解析时只有第一片带元数据）。
PDF_LABELS_KEY = "page_labels"

_BODY_MIN_FONT_SIZE = 12
_MAX_HEADER_LEVELS = 6
_BOLD_LINE_MAX_CHARS = 120
_RUN_SPACE = 0.15
_RUN_SPACE_BEFORE_LETTER = 0.085
# 空格与下一个字母起笔处相距不到这么多字宽：空格没有占位置（实测 0.000；最窄的真空格 0.027）。
_GHOST_SPACE_MAX_ADVANCE = 0.01
_HEADER_LINE_MAX_CHARS = 180

# LaTeX 等排版系统把重音画成独立字形叠在字母上（抽出来是「M¨uller」「Doll´ar」「Gonc¸alves」）。
# 间距型重音 → 对应的组合用重音；只在重音字形压在相邻字母字框上时合成
# （见 `_compose_line_accents`）。
_SPACING_ACCENTS = {
    "\u00a8": "\u0308",  # ¨
    "\u00b4": "\u0301",  # ´
    "\u0060": "\u0300",  # `
    "\u02c6": "\u0302",  # ˆ
    "\u02dc": "\u0303",  # ˜
    "\u00af": "\u0304",  # ¯
    "\u02d8": "\u0306",  # ˘
    "\u02d9": "\u0307",  # ˙
    "\u02da": "\u030a",  # ˚
    "\u02dd": "\u030b",  # ˝
    "\u02c7": "\u030c",  # ˇ
    "\u00b8": "\u0327",  # ¸
    "\u02db": "\u0328",  # ˛
}
# 无点 i / j 加重音时排版系统用无点字形，合成前换回普通字母（´ı → í）。
_DOTLESS_BASES = {"\u0131": "i", "\u0237": "j"}


def text_flags() -> int:
    """抽字用的 PyMuPDF 标志：裁到 MediaBox，并对无 Unicode 映射的字形回退到字形编号。

    不带 `TEXT_CID_FOR_UNKNOWN_UNICODE` 时，缺 ToUnicode 表的老式 Type1/CFF 字体（如早年
    Acrobat Distiller 生成的期刊 PDF）整页文字都变成 U+FFFD；带上后与 PyMuPDF 默认的
    `get_text("text")` 读法一致。
    """
    import pymupdf

    return int(pymupdf.TEXT_MEDIABOX_CLIP | pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE)


def format_table_rows(rows: Sequence[Sequence[str | None]]) -> str:
    """把二维单元格矩阵转为 GFM Markdown 表格；不足 2x2 或全空返回空串。"""
    if len(rows) < 2:
        return ""
    col_count = max((len(r) for r in rows), default=0)
    if col_count < 2:
        return ""

    cleaned_rows: list[list[str]] = []
    has_content = False
    for row in rows:
        cells: list[str] = []
        for idx in range(col_count):
            raw = row[idx] if idx < len(row) and row[idx] is not None else ""
            cell = re.sub(r"\s*\n+\s*", "<br>", str(raw).strip())
            cell = cell.replace("|", "\\|")
            if cell:
                has_content = True
            cells.append(cell)
        cleaned_rows.append(cells)

    if not has_content:
        return ""

    header = "| " + " | ".join(cleaned_rows[0]) + " |"
    separator = "| " + " | ".join("---" for _ in range(col_count)) + " |"
    body = ["| " + " | ".join(row) + " |" for row in cleaned_rows[1:]]
    return "\n".join([header, separator, *body])


def _compose_line_accents(spans: list[dict[str, Any]]) -> None:
    """把一行里叠在字母上的独立重音字形并入该字母，原地写回各 span 的 `text`。

    判据只看位置：重音字形的水平中心落在相邻字母的字框内才合成（排版系统把重音叠画在字母
    正上 / 正下方）；独占一格的同形符号（当撇号用的「it´s」）不动。合成结果须是单个预组字符，
    否则保留原样。
    """
    chars = [(si, ch) for si, span in enumerate(spans) for ch in span.get("chars", ())]
    texts = [ch["c"] for _, ch in chars]
    dropped: set[int] = set()
    for idx, (_, ch) in enumerate(chars):
        mark = _SPACING_ACCENTS.get(ch["c"])
        if mark is None:
            continue
        ax = (ch["bbox"][0] + ch["bbox"][2]) / 2.0
        for nb in (idx + 1, idx - 1):
            if not 0 <= nb < len(chars) or nb in dropped or not texts[nb].isalpha():
                continue
            bx0, _, bx1, _ = chars[nb][1]["bbox"]
            if not bx0 <= ax <= bx1:
                continue
            base = _DOTLESS_BASES.get(texts[nb], texts[nb])
            composed = unicodedata.normalize("NFC", base + mark)
            if len(composed) == 1:
                texts[nb] = composed
                dropped.add(idx)
                break
    for si, span in enumerate(spans):
        span["text"] = "".join(
            texts[idx] for idx, (owner, _) in enumerate(chars)
            if owner == si and idx not in dropped
        )
        span.pop("chars", None)


def _drop_ghost_spaces(spans: list[dict[str, Any]]) -> None:
    """删掉一行里不占宽度的空格，原地改各 span 的 `chars`。

    排版软件在可断词处留下的空格：下一个字母就从空格的起笔处画起，纸面上看不见，
    读出来却是「coun try」「tor tured」。真空格再窄也有几个百分点的字宽。
    """
    chars = [(span, ch) for span in spans for ch in span.get("chars", ())]
    ghosts = {
        id(ch)
        for (_, before), (span, ch), (_, after) in zip(chars, chars[1:], chars[2:])
        if ch["c"] == " " and before["c"].isalpha() and after["c"].isalpha()
        and abs(after["origin"][0] - ch["origin"][0]) < _GHOST_SPACE_MAX_ADVANCE * span["size"]
    }
    if ghosts:
        for span in spans:
            span["chars"] = [ch for ch in span["chars"] if id(ch) not in ghosts]


def _page_text_dict(page: Any, flags: int) -> dict[str, Any]:
    """本页的 dict 结构（取自带逐字坐标的 rawdict）：去掉不占宽度的空格，合成独立的重音字形。"""
    raw: dict[str, Any] = page.get_text("rawdict", flags=flags)
    for block in raw["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", ()):
            spans = line.get("spans", [])
            _drop_ghost_spaces(spans)
            if any(ch["c"] in _SPACING_ACCENTS for span in spans for ch in span["chars"]):
                _compose_line_accents(spans)
                continue
            for span in spans:
                span["text"] = "".join(ch["c"] for ch in span.pop("chars"))
    return raw


def compute_pdf_header_map(doc: Any, *, pages: Sequence[int] | None = None) -> dict[int, str]:
    """统计水平文本字号分布，将高于正文字号的最多 6 档字号映射为 `# `..`###### `。"""
    counts: Counter[int] = Counter()
    page_iter = doc if pages is None else (doc[p] for p in pages)
    flags = text_flags()
    for page in page_iter:
        for block in page.get_text("dict", flags=flags)["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block.get("lines", ()):
                if abs(1.0 - line["dir"][0]) > 1e-3:
                    continue
                for span in line.get("spans", ()):
                    stripped = span["text"].strip()
                    if stripped:
                        counts[round(span["size"])] += len(stripped)

    body_limit = _BODY_MIN_FONT_SIZE
    if counts:
        most_freq = max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]
        body_limit = max(_BODY_MIN_FONT_SIZE, most_freq)

    header_sizes = sorted((sz for sz in counts if sz > body_limit), reverse=True)[
        :_MAX_HEADER_LEVELS
    ]
    return {size: "#" * idx + " " for idx, size in enumerate(header_sizes, start=1)}


def _format_line(spans: list[dict[str, Any]], body_size: int) -> tuple[str, int, bool]:
    ordered = sorted(spans, key=lambda s: s["bbox"][0])
    size_counts: Counter[int] = Counter()
    parts: list[str] = []
    prev_x1: float | None = None
    for span in ordered:
        txt = span["text"]
        stripped = txt.strip()
        if stripped:
            size_counts[round(span["size"])] += len(stripped)
        # 换字体处（斜体、上标、小型大写）的空格常只有 0.1–0.14 字宽，且后面接的是字母；
        # 数学式里的紧排（后接数字、符号）仍按 0.15。
        ratio = _RUN_SPACE_BEFORE_LETTER if txt[:1].isalpha() else _RUN_SPACE
        if prev_x1 is not None and span["bbox"][0] - prev_x1 > span["size"] * ratio:
            if parts and not parts[-1].endswith((" ", "\t")) and not txt.startswith((" ", "\t")):
                parts.append(" ")
        parts.append(txt)
        prev_x1 = span["bbox"][2]

    text = "".join(parts).strip()
    dom_size = size_counts.most_common(1)[0][0] if size_counts else body_size
    all_bold = bool(text) and all(
        bool(s["flags"] & 16) for s in ordered if s["text"].strip()
    )
    return text, dom_size, all_bold


def _assemble_page_markdown(
    ordered: list[OrderItem], hdr_map: dict[int, str], body_size: int
) -> str:
    """把排好序的行与表格拼成单页原始 Markdown（段内折行用 `\n`，段落间用 `\n\n`）。"""
    blocks: list[str] = []
    cur_para: list[str] = []
    prev_y0: float | None = None
    prev_y1: float | None = None
    prev_h: float | None = None
    prev_x0: float | None = None
    prev_x1: float | None = None
    prev_hdr_prefix = ""
    prev_was_bold_heading = False

    def flush() -> None:
        if cur_para:
            blocks.append("\n".join(cur_para))
            cur_para.clear()

    for x0, y0, x1, y1, (kind, payload) in ordered:
        if kind == "table":
            flush()
            blocks.append(payload)
            prev_y0 = y0
            prev_y1 = y1
            prev_h = None
            prev_x0 = None
            prev_x1 = None
            prev_hdr_prefix = ""
            prev_was_bold_heading = False
            continue

        txt, dom_size, all_bold = _format_line(payload, body_size)
        if not txt:
            continue
        # 行首的竖线（多为扫描件 OCR 把栏线、装订阴影读成「|」）会被当成 Markdown 表格行；
        # 真表格只由 `format_table_rows` 产出，正文行首的竖线一律转义。
        if txt.startswith("|"):
            txt = "\\" + txt

        line_h = max(6.0, y1 - y0)
        hdr_prefix = hdr_map.get(dom_size, "")
        if hdr_prefix and len(txt) <= _HEADER_LINE_MAX_CHARS:
            if (
                not cur_para
                and blocks
                and prev_hdr_prefix == hdr_prefix
                and prev_y1 is not None
                and -2.0 <= y0 - prev_y1 <= max(line_h, prev_h or line_h) * 0.8
                and len(blocks[-1]) + 1 + len(txt) <= _HEADER_LINE_MAX_CHARS + len(hdr_prefix)
            ):
                blocks[-1] = f"{blocks[-1]} {txt}"
            else:
                flush()
                blocks.append(f"{hdr_prefix}{txt}")
            prev_y0 = y0
            prev_y1 = y1
            prev_h = line_h
            prev_x0 = x0
            prev_x1 = x1
            prev_hdr_prefix = hdr_prefix
            prev_was_bold_heading = False
            continue

        prev_hdr_prefix = ""
        if (
            cur_para
            and prev_y0 is not None
            and abs(y0 - prev_y0) <= ROW_Y_TOLERANCE_PT
            and prev_x1 is not None
            and x0 >= prev_x1 - 2.0
        ):
            if (
                prev_was_bold_heading
                and cur_para[-1].endswith("**")
                and all_bold
                and "*" not in txt
            ):
                cur_para[-1] = f"{cur_para[-1][:-2]} {txt}**"
            else:
                cur_para[-1] = f"{cur_para[-1]} {txt}"
                prev_was_bold_heading = False
            prev_y1 = max(prev_y1 or y1, y1)
            prev_h = max(prev_h or line_h, line_h)
            prev_x1 = max(prev_x1, x1)
            continue

        new_para = prev_was_bold_heading
        if not new_para and prev_y1 is not None:
            vgap = y0 - prev_y1
            ref_h = max(line_h, prev_h or line_h)
            if vgap < -line_h * 0.5 or vgap > ref_h * 0.65:
                new_para = True
            elif prev_x0 is not None and abs(x0 - prev_x0) > 60.0:
                new_para = True
        if new_para:
            flush()

        # 独立的粗体小节标题（如 **1.2 Methods**）包裹星号供 chunker 识别；不破坏已有星号行。
        is_bold_heading = (
            all_bold and not cur_para and len(txt) <= _BOLD_LINE_MAX_CHARS and "*" not in txt
        )
        if is_bold_heading:
            cur_para.append(f"**{txt}**")
        else:
            cur_para.append(txt)
        prev_was_bold_heading = is_bold_heading
        prev_y0 = y0
        prev_y1 = y1
        prev_h = line_h
        prev_x0 = x0
        prev_x1 = x1

    flush()
    return "\n\n".join(blocks)


def _box_gap(a: BBox, b: BBox) -> float:
    dx = max(0.0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0.0, max(a[1], b[1]) - min(a[3], b[3]))
    return float((dx * dx + dy * dy) ** 0.5)


def find_captioned_tables(
    page: Any, caption_boxes: Sequence[BBox]
) -> tuple[list[BBox], list[tuple[BBox, str]]]:
    """本页的真表格：离表标题不远、单元格大多有字的线框表；顺带给出 ≥2×2 表的 GFM 文本。

    找图（`figure_detection`）与正文抽取共用这一个判定，同一页无论哪边先看都得到同样的表格。
    图表的网格线也会被 find_tables 认成表格（ResNet 图 4），但那些「单元格」几乎是空的。
    返回 `(全部真表格区域, [(区域, GFM 文本)])`。
    """
    if not caption_boxes:
        return [], []
    try:
        tables = page.find_tables(strategy="lines_strict").tables
    except Exception:  # find_tables 对个别畸形页会抛错：当作没有表格
        return [], []
    regions: list[BBox] = []
    markdown_tables: list[tuple[BBox, str]] = []
    for table in tables:
        box = (float(table.bbox[0]), float(table.bbox[1]), float(table.bbox[2]),
               float(table.bbox[3]))
        if min(_box_gap(box, cap) for cap in caption_boxes) > TABLE_CAPTION_MAX_GAP:
            continue
        try:
            rows = table.extract()
        except Exception:
            continue
        cells = [cell for row in rows for cell in row]
        filled = sum(1 for cell in cells if cell and str(cell).strip())
        if not cells or filled / len(cells) < TABLE_MIN_FILLED_RATIO:
            continue
        regions.append(box)
        if table.row_count >= 2 and table.col_count >= 2:
            md = format_table_rows(rows)
            if md:
                markdown_tables.append((box, md))
    return regions, markdown_tables


def _pdf_page_labels(doc: Any) -> list[str]:
    """逐页的 PDF 页码标签；没有标签返回空列表。

    标签表常有毛病（如不从第一页开始，PyMuPDF 会越界报错）：读不出的页记空串，绝不能让抽取失败。
    """
    try:
        if not doc.get_page_labels():
            return []
    except Exception:  # noqa: BLE001 - 标签只是补充信息
        return []
    labels: list[str] = []
    for index in range(len(doc)):
        try:
            labels.append(str(doc[index].get_label() or ""))
        except Exception:  # noqa: BLE001
            labels.append("")
    return labels


def extract_pages_from_doc(
    doc: Any,
    *,
    pages: Sequence[int] | None = None,
    hdr_info: dict[int, str] | None = None,
    precomputed_tables: dict[int, list[tuple[BBox, str]]] | None = None,
    table_checked_pages: set[int] | None = None,
) -> tuple[list[int], list[str], dict[str, Any]]:
    """从已打开且完成图遮罩的 pymupdf.Document 抽取指定页（或全篇）原始 Markdown。"""
    page_list = list(range(len(doc))) if pages is None else list(pages)
    hdr_map = compute_pdf_header_map(doc) if hdr_info is None else hdr_info
    body_size = max(_BODY_MIN_FONT_SIZE, min(hdr_map) - 1) if hdr_map else _BODY_MIN_FONT_SIZE

    pdf_metadata: dict[str, Any] = {}
    if page_list and page_list[0] == 0:
        raw_meta = doc.metadata or {}
        pdf_metadata = {k: v for k, v in raw_meta.items() if v}
        pdf_metadata["page_count"] = len(doc)
        pdf_metadata[PDF_LABELS_KEY] = _pdf_page_labels(doc)

    flags = text_flags()
    checked = table_checked_pages or set()
    known_tables = precomputed_tables or {}

    page_numbers: list[int] = []
    raw_pages: list[str] = []

    for page_idx in page_list:
        page = doc[page_idx]
        page_no = page_idx + 1
        page_dict = _page_text_dict(page, flags)

        raw_lines: list[LineTuple] = []
        caption_boxes: list[BBox] = []
        for block in page_dict["blocks"]:
            if block.get("type") != 0:
                continue
            block_texts: list[str] = []
            for line in block.get("lines", ()):
                if abs(1.0 - line["dir"][0]) > 1e-3:
                    continue
                spans = [s for s in line.get("spans", ()) if s["text"].strip()]
                if not spans:
                    continue
                x0 = min(s["bbox"][0] for s in spans)
                y0 = min(s["bbox"][1] for s in spans)
                x1 = max(s["bbox"][2] for s in spans)
                y1 = max(s["bbox"][3] for s in spans)
                raw_lines.append((x0, y0, x1, y1, spans))
                block_texts.extend(s["text"] for s in spans)
            if block_texts and TABLE_CAPTION_RE.match(" ".join(block_texts).strip()):
                bx = block["bbox"]
                caption_boxes.append((float(bx[0]), float(bx[1]), float(bx[2]), float(bx[3])))

        tables_on_page = known_tables.get(page_no)
        if tables_on_page is None:
            if page_no not in checked and caption_boxes:
                tables_on_page = find_captioned_tables(page, caption_boxes)[1]
            else:
                tables_on_page = []

        if tables_on_page:
            filtered: list[LineTuple] = []
            for ln in raw_lines:
                cx = (ln[0] + ln[2]) / 2.0
                cy = (ln[1] + ln[3]) / 2.0
                if not any(
                    tb[0] - 2.0 <= cx <= tb[2] + 2.0 and tb[1] - 2.0 <= cy <= tb[3] + 2.0
                    for tb, _ in tables_on_page
                ):
                    filtered.append(ln)
            raw_lines = filtered

        page_w, page_h = float(page.rect.width), float(page.rect.height)
        body_lines, margin_notes = (
            split_margin_text(raw_lines, page_w) if page_w <= page_h else (raw_lines, [])
        )
        merged = merge_adjacent_runs(body_lines)
        items: list[OrderItem] = [(ln[0], ln[1], ln[2], ln[3], ("line", ln[4])) for ln in merged]
        for tb, md_tab in tables_on_page:
            items.append((tb[0], tb[1], tb[2], tb[3], ("table", md_tab)))

        ordered = order_page(items, page_w, page_h)
        ordered.extend((n[0], n[1], n[2], n[3], ("line", n[4])) for n in margin_notes)
        page_numbers.append(page_no)
        raw_pages.append(_assemble_page_markdown(ordered, hdr_map, body_size))

    return page_numbers, raw_pages, pdf_metadata


__all__ = [
    "TABLE_CAPTION_MAX_GAP",
    "TABLE_CAPTION_RE",
    "TABLE_MIN_FILLED_RATIO",
    "compute_pdf_header_map",
    "PDF_LABELS_KEY",
    "extract_pages_from_doc",
    "find_captioned_tables",
    "format_table_rows",
    "text_flags",
]
