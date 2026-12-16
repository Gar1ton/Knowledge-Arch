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

from kacore.domain.figures import BBox

TABLE_CAPTION_RE = re.compile(r"^\s*(?:(?i:Table|Tab\.?)|表)\s*(?:(?i:S)?\d+|[IVXLCDM]+)\b")
# 真表格判定（找图与正文抽取共用）：离表标题的最大距离、单元格有字的最低比例。
TABLE_CAPTION_MAX_GAP = 40.0
TABLE_MIN_FILLED_RATIO = 0.5

_BODY_MIN_FONT_SIZE = 12
_MAX_HEADER_LEVELS = 6
_MIN_COLUMN_GUTTER_PT = 8.0
_PRE_MERGE_MAX_GAP_PT = 7.0
_PRE_MERGE_FONT_GAP_RATIO = 0.65
_MIN_COLUMN_LINE_WIDTH_RATIO = 0.15
_ROW_Y_TOLERANCE_PT = 3.0
_ROW_X_GAP_MAX_PT = 18.0
_BOLD_LINE_MAX_CHARS = 120
_HEADER_LINE_MAX_CHARS = 180
_FULL_WIDTH_RATIO = 0.55

_LineTuple = tuple[float, float, float, float, list[dict[str, Any]]]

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
_OrderItem = tuple[float, float, float, float, tuple[str, Any]]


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


def _page_text_dict(page: Any, flags: int) -> dict[str, Any]:
    """本页的 dict 结构；出现独立重音字形时改取带逐字坐标的 rawdict 并合成重音。"""
    page_dict: dict[str, Any] = page.get_text("dict", flags=flags)
    has_accent = any(
        mark in span["text"]
        for block in page_dict["blocks"] if block.get("type") == 0
        for line in block.get("lines", ())
        for span in line.get("spans", ())
        for mark in _SPACING_ACCENTS
    )
    if not has_accent:
        return page_dict
    raw: dict[str, Any] = page.get_text("rawdict", flags=flags)
    for block in raw["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", ()):
            _compose_line_accents(line.get("spans", []))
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


def _merge_same_row(
    lines: list[_LineTuple],
    *,
    max_gap_pt: float = _ROW_X_GAP_MAX_PT,
    font_gap_ratio: float | None = None,
) -> list[_LineTuple]:
    """把基线接近且水平邻近的碎行合并；预合并阶段用紧阈值防止跨栏粘连。"""
    if not lines:
        return []
    ordered = sorted(lines, key=lambda ln: (ln[1], ln[0]))
    merged: list[_LineTuple] = []
    for x0, y0, x1, y1, spans in ordered:
        placed = False
        for idx in range(len(merged) - 1, max(-1, len(merged) - 6), -1):
            mx0, my0, mx1, my1, mspans = merged[idx]
            if abs(y0 - my0) <= _ROW_Y_TOLERANCE_PT or abs(y1 - my1) <= _ROW_Y_TOLERANCE_PT:
                gap = max(x0 - mx1, mx0 - x1)
                eff_gap = max_gap_pt
                if font_gap_ratio is not None:
                    ref_size = max(
                        6.0, max((s["size"] for s in mspans + spans), default=10.0)
                    )
                    eff_gap = min(max_gap_pt, ref_size * font_gap_ratio)
                if gap <= eff_gap:
                    merged[idx] = (
                        min(mx0, x0),
                        min(my0, y0),
                        max(mx1, x1),
                        max(my1, y1),
                        mspans + spans,
                    )
                    placed = True
                    break
        if not placed:
            merged.append((x0, y0, x1, y1, list(spans)))
    return merged


def _finalize_leaf(items: list[_OrderItem]) -> list[_OrderItem]:
    """对不再继续分栏的叶节点放宽同行阈值合并碎词（两端对齐与节号标题），再按坐标排序。"""
    leaf_lines: list[_LineTuple] = []
    tables: list[_OrderItem] = []
    for item in items:
        if item[4][0] == "line":
            leaf_lines.append((item[0], item[1], item[2], item[3], item[4][1]))
        else:
            tables.append(item)
    if len(leaf_lines) > 1:
        merged_lines = _merge_same_row(leaf_lines, max_gap_pt=_ROW_X_GAP_MAX_PT)
        combined: list[_OrderItem] = [
            (ln[0], ln[1], ln[2], ln[3], ("line", ln[4])) for ln in merged_lines
        ] + tables
    else:
        combined = list(items)
    return sorted(combined, key=lambda it: (it[1], it[0]))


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
        if prev_x1 is not None and span["bbox"][0] - prev_x1 > span["size"] * 0.15:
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


def _find_gutter_x(subset: list[_OrderItem], page_w: float) -> float | None:
    if len(subset) < 4:
        return None
    intervals = sorted((it[0], it[2]) for it in subset)
    cur_r = intervals[0][1]
    best_gap = 0.0
    split_x: float | None = None
    for left, right in intervals[1:]:
        if left > cur_r:
            if cur_r >= page_w * 0.25 and left <= page_w * 0.75:
                gap = left - cur_r
                if gap > best_gap:
                    best_gap = gap
                    split_x = (cur_r + left) / 2.0
            cur_r = right
        elif right > cur_r:
            cur_r = right
    if split_x is None or best_gap < _MIN_COLUMN_GUTTER_PT:
        return None
    left_items = [it for it in subset if it[2] <= split_x]
    right_items = [it for it in subset if it[0] >= split_x]
    if len(left_items) < 2 or len(right_items) < 2:
        return None
    min_col_width = page_w * _MIN_COLUMN_LINE_WIDTH_RATIO
    if (
        max(it[2] - it[0] for it in left_items) < min_col_width
        or max(it[2] - it[0] for it in right_items) < min_col_width
    ):
        return None
    return split_x


def _find_column_split(items: list[_OrderItem], page_w: float) -> float | None:
    """在页面中段 [25%, 75%] 内寻找最宽垂直空白沟；忽略通栏块及少量跨中线块。"""
    narrow = [it for it in items if (it[2] - it[0]) < page_w * _FULL_WIDTH_RATIO]
    mid = page_w * 0.5
    off_center = [it for it in narrow if not (it[0] < mid < it[2])]
    if len(off_center) >= 4 and len(narrow) - len(off_center) <= max(2, len(narrow) // 5):
        center_split = _find_gutter_x(off_center, page_w)
        if center_split is not None:
            return center_split
    return _find_gutter_x(narrow, page_w)


def _xy_order(items: list[_OrderItem], page_w: float, depth: int = 0) -> list[_OrderItem]:
    """递归 XY-cut 阅读序：先按通栏/跨栏块切出水平带，纯多栏区域再按空白沟先左后右。"""
    if len(items) <= 1 or depth > 6:
        return _finalize_leaf(items)

    split_x = _find_column_split(items, page_w)
    if split_x is None:
        return _finalize_leaf(items)

    crossers = [
        it for it in items
        if (it[2] - it[0]) >= page_w * _FULL_WIDTH_RATIO or (it[0] < split_x < it[2])
    ]
    if not crossers:
        left = [it for it in items if (it[0] + it[2]) / 2.0 < split_x]
        right = [it for it in items if (it[0] + it[2]) / 2.0 >= split_x]
        if left and right and len(left) < len(items) and len(right) < len(items):
            return _xy_order(left, page_w, depth + 1) + _xy_order(right, page_w, depth + 1)
        return _finalize_leaf(items)

    # 合并跨栏块的纵向区间（避免紧邻的多行通栏摘要被切成碎块），只在整块上下边界切带。
    sorted_cross = sorted((cr[1], cr[3]) for cr in crossers)
    merged_spans: list[tuple[float, float]] = [sorted_cross[0]]
    for y0, y1 in sorted_cross[1:]:
        py0, py1 = merged_spans[-1]
        if y0 <= py1 + 2.0:
            merged_spans[-1] = (py0, max(py1, y1))
        else:
            merged_spans.append((y0, y1))

    cuts = sorted({y for sy0, sy1 in merged_spans for y in (sy0 - 0.5, sy1 + 0.5)})
    groups: list[list[_OrderItem]] = []
    rem = list(items)
    for cut in cuts:
        above = [it for it in rem if (it[1] + it[3]) / 2.0 < cut]
        rem = [it for it in rem if (it[1] + it[3]) / 2.0 >= cut]
        if above:
            groups.append(above)
    if rem:
        groups.append(rem)
    if len(groups) > 1:
        out: list[_OrderItem] = []
        for grp in groups:
            out.extend(_xy_order(grp, page_w, depth + 1))
        return out

    return _finalize_leaf(items)


def _assemble_page_markdown(
    ordered: list[_OrderItem], hdr_map: dict[int, str], body_size: int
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
            and abs(y0 - prev_y0) <= _ROW_Y_TOLERANCE_PT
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

    flags = text_flags()
    checked = table_checked_pages or set()
    known_tables = precomputed_tables or {}

    page_numbers: list[int] = []
    raw_pages: list[str] = []

    for page_idx in page_list:
        page = doc[page_idx]
        page_no = page_idx + 1
        page_dict = _page_text_dict(page, flags)

        raw_lines: list[_LineTuple] = []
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
            filtered: list[_LineTuple] = []
            for ln in raw_lines:
                cx = (ln[0] + ln[2]) / 2.0
                cy = (ln[1] + ln[3]) / 2.0
                if not any(
                    tb[0] - 2.0 <= cx <= tb[2] + 2.0 and tb[1] - 2.0 <= cy <= tb[3] + 2.0
                    for tb, _ in tables_on_page
                ):
                    filtered.append(ln)
            raw_lines = filtered

        merged = _merge_same_row(
            raw_lines,
            max_gap_pt=_PRE_MERGE_MAX_GAP_PT,
            font_gap_ratio=_PRE_MERGE_FONT_GAP_RATIO,
        )
        items: list[_OrderItem] = [(ln[0], ln[1], ln[2], ln[3], ("line", ln[4])) for ln in merged]
        for tb, md_tab in tables_on_page:
            items.append((tb[0], tb[1], tb[2], tb[3], ("table", md_tab)))

        ordered = _xy_order(items, float(page.rect.width))
        page_numbers.append(page_no)
        raw_pages.append(_assemble_page_markdown(ordered, hdr_map, body_size))

    return page_numbers, raw_pages, pdf_metadata


__all__ = [
    "TABLE_CAPTION_MAX_GAP",
    "TABLE_CAPTION_RE",
    "TABLE_MIN_FILLED_RATIO",
    "compute_pdf_header_map",
    "extract_pages_from_doc",
    "find_captioned_tables",
    "format_table_rows",
    "text_flags",
]
