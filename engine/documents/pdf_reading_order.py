"""PDF 一页的阅读顺序：页眉页脚、水平带、分栏（XY-cut）。managers 层，纯几何，不碰 PDF 对象。

为什么单独成文件：`pdf_dict_extractor` 只管「取字、拼 Markdown」，哪一行在前全部在这里判定；
行本身怎么合并见 `pdf_lines`。输入输出都是带坐标的排序项（`OrderItem`：一行文字或一张表格）。

分栏有两条判据：
  1. `_find_gutter_x`：没有任何一行跨过的竖直空白沟（投影法）。表格、短页都靠它。
  2. `_find_facing_band`：投影法找不到时，看有多少行「左右并排」。真双栏页常有一行页脚、
     居中标题、图注或摘要横跨栏沟，一行就足以让投影法失效；这里允许跨沟行，跨沟行随后
     由 `xy_order` 当作水平带切开。
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from statistics import median
from typing import Any

from engine.documents.pdf_lines import (
    MIN_COLUMN_LINE_WIDTH_RATIO,
    ROW_X_GAP_MAX_PT,
    ROW_Y_TOLERANCE_PT,
    LineTuple,
    center_y,
    line_text,
    merge_same_row,
    overlaps,
)

_MIN_COLUMN_GUTTER_PT = 8.0
_FULL_WIDTH_RATIO = 0.55
_MAX_DEPTH = 10

# 并排判据：左右两侧各至少这么多行连续并排；行够宽且大多写满栏宽（表格单元格、幻灯片短句写不满）。
_FACING_MIN_ROWS = 5
# 横向页多是幻灯片：几行长的文本框并排不等于分栏；一张纸印两页书的扫描件有几十行并排。
_FACING_MIN_ROWS_LANDSCAPE = 15
_FACING_MIN_WIDTH_RATIO = 0.1
_FACING_MIN_FILL = 0.7
# 紧接在表标题下面的并排行多半是没有框线的表格：要写得像正文那么满才算分栏。
_FACING_MIN_FILL_UNDER_CAPTION = 0.85
_FACING_MAX_INDENT = 0.35
# 正文以文字为主；一列「0.0,0.1,0.3」是表格。
_MIN_LETTER_SHARE = 0.6
_FACING_MAX_STRAY = 0.1
# 连续并排的行之间最多夹着这么多跨沟行（居中小标题）；再多就是另一段版面。
_FACING_MAX_CROSSING = 2
# 沟宽按边缘的第 90 百分位量（行尾标点、行尾空格会伸进栏沟一两磅）。别的条件已足够严，
# 沟可以很窄：扫描的双栏书目两栏几乎贴着。
_FACING_MIN_GUTTER_PT = 3.0

# 页眉页脚：整页最上 / 最下、与其余内容隔开至少一行高的至多这么多项。
_FURNITURE_MAX_ITEMS = 3
_FURNITURE_ZONE_RATIO = 0.14
TABLE_CAPTION_RE = re.compile(r"^\s*(?:(?i:Table|Tab\.?)|表)\s*(?:(?i:S)?\d+|[IVXLCDM]+)\b")
# 真表格判定（找图、正文抽取与分栏共用）：离表标题的最大距离。
TABLE_CAPTION_MAX_GAP = 40.0

OrderItem = tuple[float, float, float, float, tuple[str, Any]]


def _finalize_leaf(items: list[OrderItem]) -> list[OrderItem]:
    """对不再继续分栏的叶节点放宽同行阈值合并碎词（两端对齐与节号标题），再按坐标排序。"""
    leaf_lines: list[LineTuple] = []
    tables: list[OrderItem] = []
    for item in items:
        if item[4][0] == "line":
            leaf_lines.append((item[0], item[1], item[2], item[3], item[4][1]))
        else:
            tables.append(item)
    if len(leaf_lines) > 1:
        merged_lines = merge_same_row(leaf_lines, max_gap_pt=ROW_X_GAP_MAX_PT)
        combined: list[OrderItem] = [
            (ln[0], ln[1], ln[2], ln[3], ("line", ln[4])) for ln in merged_lines
        ] + tables
    else:
        combined = list(items)
    return sorted(combined, key=lambda it: (it[1], it[0]))


def _find_gutter_x(subset: list[OrderItem], page_w: float) -> float | None:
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
    min_col_width = page_w * MIN_COLUMN_LINE_WIDTH_RATIO
    if (
        max(it[2] - it[0] for it in left_items) < min_col_width
        or max(it[2] - it[0] for it in right_items) < min_col_width
    ) or not (_is_mostly_letters(left_items) and _is_mostly_letters(right_items)):
        return None
    return split_x


def order_page(items: list[OrderItem], page_w: float, page_h: float) -> list[OrderItem]:
    """一页的阅读顺序：页眉、正文（`xy_order`）、页脚。

    页眉页脚常只占左栏或右栏那一侧（「145 (1) Winter 2016」在左、页码在右）。跟着分栏走，它会落在
    左栏末尾与右栏开头之间，正好插进跨栏的那句话里；先取出来放在页首 / 页末，也才落进
    页眉页脚清洗检查的首尾几行。横向页（幻灯片）没有这种版式，只排正文。
    """
    if page_w > page_h:
        return xy_order(items, page_w, min_rows=_FACING_MIN_ROWS_LANDSCAPE)
    top, body = _peel_edge(items, page_h, bottom=False)
    foot, body = _peel_edge(body, page_h, bottom=True)
    return _finalize_leaf(top) + xy_order(body, page_w) + _finalize_leaf(foot)


def _peel_edge(
    items: list[OrderItem], page_h: float, *, bottom: bool
) -> tuple[list[OrderItem], list[OrderItem]]:
    """取出页面最上 / 最下、与其余内容至少隔开一行高的几项；没有则返回空表。"""
    ordered = sorted(items, key=lambda it: -it[3] if bottom else it[1])
    limit = page_h * (1.0 - _FURNITURE_ZONE_RATIO if bottom else _FURNITURE_ZONE_RATIO)
    for count in range(min(_FURNITURE_MAX_ITEMS, len(ordered) - 1), 0, -1):
        edge, rest = ordered[:count], ordered[count:]
        if any(it[4][0] != "line" for it in edge):
            continue
        height = max(it[3] - it[1] for it in edge)
        if bottom:
            inner = min(it[1] for it in edge)
            clear = inner >= limit and inner - max(it[3] for it in rest) >= height
        else:
            inner = max(it[3] for it in edge)
            clear = inner <= limit and min(it[1] for it in rest) - inner >= height
        if clear:
            return edge, rest
    return [], items


@dataclass(frozen=True)
class _FacingBand:
    """一段左右并排的正文：竖线位置，以及这一段的上下边界（之外另成水平带）。"""

    split_x: float
    start: float
    end: float


def _find_facing_band(
    items: list[OrderItem], page_w: float, min_rows: int = _FACING_MIN_ROWS
) -> _FacingBand | None:
    """允许跨沟行的分栏判据：找左右连续并排行最多的竖线；不像正文栏时返回 None。

    候选位置取各行左边缘（右栏总是左对齐的）。一行「并排」= 紧邻竖线的左侧行与右侧行同高、
    不都是单元格那样的窄条、中间没有跨沟行。取连续并排（中间至多夹两行别的）最长的一段，要求
    段内左右各 ≥ `min_rows` 行、像正文栏（`_is_text_column`）、沟宽够。段外的跨沟行再多也不影响：
    摘要、表格、图、页脚和版式不同的下半页由 `xy_order` 切成另外的水平带。
    """
    if len(items) < 2 * min_rows:
        return None
    starts = Counter(round(it[0]) for it in items)
    best: tuple[int, float, float] | None = None  # (并排行数, 沟宽, 竖线)
    band: _FacingBand | None = None
    captions = [it for it in items
                if it[4][0] == "line" and TABLE_CAPTION_RE.match(line_text((*it[:4], it[4][1])))]
    for start, count in starts.items():
        if count < 3 or not page_w * 0.2 <= start <= page_w * 0.85:
            continue
        edge = start - 1.0
        right = [it for it in items if it[0] >= edge]
        left = [it for it in items if it[2] <= edge - 2.0]
        if len(left) < min_rows or len(right) < min_rows:
            continue
        crossing = [it for it in items if it[0] < edge and it[2] > edge - 2.0]
        rows, cells = _facing_rows(left, right, crossing, page_w * _FACING_MIN_WIDTH_RATIO)
        for run in _split_runs(rows, [*crossing, *(it for it, _ in cells)]):
            run_left = [it for it, _ in run]
            run_right = list({id(o): o for _, partners in run for o in partners}.values())
            if min(len(run_left), len(run_right)) < min_rows:
                continue
            left_end = _percentile([it[2] for it in run_left], 0.9)
            gap = _percentile([it[0] for it in run_right], 0.1) - left_end
            # 起笔处已在左栏行尾之外的，是右边另一列的东西（参考文献编号、表格第一列）：竖线划错了。
            stray = sum(it[0] >= median(o[2] for o in run_left) for it in run_left)
            if stray > max(1, _FACING_MAX_STRAY * len(run_left)):
                continue
            top = min(it[1] for it in run_left)
            under_caption = any(0 <= top - c[3] + ROW_Y_TOLERANCE_PT <= TABLE_CAPTION_MAX_GAP
                                for c in captions)
            fill = _FACING_MIN_FILL_UNDER_CAPTION if under_caption else _FACING_MIN_FILL
            if gap < _FACING_MIN_GUTTER_PT or not (
                _is_text_column(run_left, page_w, fill)
                and _is_text_column(run_right, page_w, fill)
            ):
                continue
            key = (len(run_left) - 2 * stray, gap, left_end + gap / 2.0)
            if best is None or key > best:
                best = key
                band = _band_around(run_left, run_right, key[2], items, cells)
    return band


_Row = tuple[OrderItem, list[OrderItem]]


def _facing_rows(
    left: list[OrderItem], right: list[OrderItem], crossing: list[OrderItem], min_width: float
) -> tuple[list[_Row], list[_Row]]:
    """紧邻竖线、同高且中间没有跨沟行的左右行；看起来是表格一行的另列一表。

    表格行：紧邻竖线的两侧都窄，或同一行上还有孤零零的窄单元格（正文栏一行只有一段文字，
    两端对齐断开的几段彼此挨着）。只有一侧窄的是短行、独立公式，仍是正文。
    """
    near_left = [it for it in left if not any(o[0] >= it[2] and overlaps(o, it) for o in left)]
    near_right = [it for it in right if not any(o[2] <= it[0] and overlaps(o, it) for o in right)]
    narrow = [it for it in (*left, *right) if it[2] - it[0] < min_width]
    rows: list[_Row] = []
    cells: list[_Row] = []
    for it in sorted(near_left, key=lambda q: q[1]):
        partners = [o for o in near_right if overlaps(o, it)]
        if not partners or any(overlaps(c, it) for c in crossing):
            continue
        near = {id(it), *map(id, partners)}
        lone = any(id(n) not in near and overlaps(n, it) and _is_apart(n, (*left, *right))
                   for n in narrow)
        if lone or max(it[2] - it[0], *(o[2] - o[0] for o in partners)) < min_width:
            cells.append((it, partners))
        else:
            rows.append((it, partners))
    return rows, cells


def _is_apart(item: OrderItem, others: Iterable[OrderItem]) -> bool:
    """同一行上没有别的东西挨着它（间隔都大于同行合并的上限）。"""
    return not any(
        o is not item and overlaps(o, item)
        and max(o[0] - item[2], item[0] - o[2]) <= ROW_X_GAP_MAX_PT
        for o in others
    )


def _split_runs(rows: list[_Row], others: list[OrderItem]) -> list[list[_Row]]:
    """相邻两行并排之间夹着超过 `_FACING_MAX_CROSSING` 行别的，就断开成两段。"""
    centers = sorted(center_y(it) for it in others)
    runs: list[list[_Row]] = []
    for row in rows:
        top = row[0][1]
        if not runs or sum(
            runs[-1][-1][0][1] < y < top for y in centers
        ) > _FACING_MAX_CROSSING:
            runs.append([])
        runs[-1].append(row)
    return runs


def _band_around(
    run_left: list[OrderItem], run_right: list[OrderItem], split_x: float,
    items: list[OrderItem], cells: list[_Row],
) -> _FacingBand:
    """并排段的上下边界：到最近一条跨沟行为止；挨着的是横跨两栏的表格就到表格为止。

    某一栏比另一栏长出来的几行、段落末尾偶尔一行短的，都仍算本段；只占一栏的缩略语表、
    图中文字也是：那几行的另一侧仍是写满的正文。
    """
    top, bottom = min(it[1] for it in run_left), max(it[3] for it in run_left)
    crossing = [it for it in items if it[0] < split_x < it[2]]
    start = max((it[3] for it in crossing if center_y(it) < top), default=float("-inf"))
    end = min((it[1] for it in crossing if center_y(it) > bottom), default=float("inf"))
    full_left, full_right = (
        _FACING_MIN_FILL * median(it[2] - it[0] for it in side) for side in (run_left, run_right)
    )
    table = [it for it, partners in cells
             if it[2] - it[0] < full_left and all(o[2] - o[0] < full_right for o in partners)]
    before = [it for it in table if start < center_y(it) < top]
    after = [it for it in table if bottom < center_y(it) < end]
    # 横跨两栏的表格另一头总有跨沟的标题或表注；一路到页边都没有，就是左右各一张小表
    if len(before) > _FACING_MAX_CROSSING and start != float("-inf"):
        start = max(it[3] for it in before)
    if len(after) > _FACING_MAX_CROSSING and end != float("inf"):
        end = min(it[1] for it in after)
    return _FacingBand(split_x, start, end)


def _percentile(values: list[float], share: float) -> float:
    return sorted(values)[min(len(values) - 1, int(share * len(values)))]


def _is_text_column(side: list[OrderItem], page_w: float, min_fill: float) -> bool:
    """一侧的并排行像一栏正文：行够宽，多数行写满这一栏，从差不多同一处起笔，且以文字为主。

    用百分位数而不是极值：两端对齐的行会断成几段（紧邻竖线的只是末段），页码也会混进来几个。
    """
    starts = [it[0] for it in side]
    extent = _percentile([it[2] for it in side], 0.9) - _percentile(starts, 0.1)
    width = float(median(it[2] - it[0] for it in side))
    # 一栏正文加旁边一列表格单元格也能凑出「写满」，但两者起笔处差得远
    indent = _percentile(starts, 0.8) - _percentile(starts, 0.1)
    return (
        _is_mostly_letters(side)
        and width >= page_w * _FACING_MIN_WIDTH_RATIO
        and width >= extent * min_fill
        and indent <= extent * _FACING_MAX_INDENT
    )


def _is_mostly_letters(side: list[OrderItem]) -> bool:
    """以文字为主（正文、参考文献），而不是一列数字。"""
    written = "".join(line_text((*it[:4], it[4][1])) for it in side if it[4][0] == "line")
    visible = sum(not ch.isspace() for ch in written)
    return sum(ch.isalpha() for ch in written) >= _MIN_LETTER_SHARE * visible


def _find_column_split(items: list[OrderItem], page_w: float) -> float | None:
    """在页面中段 [25%, 75%] 内寻找最宽垂直空白沟；忽略通栏块及少量跨中线块。"""
    narrow = [it for it in items if (it[2] - it[0]) < page_w * _FULL_WIDTH_RATIO]
    mid = page_w * 0.5
    off_center = [it for it in narrow if not (it[0] < mid < it[2])]
    if len(off_center) >= 4 and len(narrow) - len(off_center) <= max(2, len(narrow) // 5):
        center_split = _find_gutter_x(off_center, page_w)
        if center_split is not None:
            return center_split
    return _find_gutter_x(narrow, page_w)


def xy_order(
    items: list[OrderItem], page_w: float, depth: int = 0, *, min_rows: int = _FACING_MIN_ROWS
) -> list[OrderItem]:
    """递归 XY-cut 阅读序：先切水平带（并排段、通栏 / 跨栏块），纯多栏区域再按空白沟先左后右。"""
    if len(items) <= 1 or depth > _MAX_DEPTH:
        return _finalize_leaf(items)

    band = _find_facing_band(items, page_w, min_rows)
    if band is not None:
        split_x = band.split_x
        groups = [group for group in (
            [it for it in items if center_y(it) < band.start],
            [it for it in items if band.start <= center_y(it) <= band.end],
            [it for it in items if center_y(it) > band.end],
        ) if group]
        if len(groups) > 1:
            return [it for group in groups
                    for it in xy_order(group, page_w, depth + 1, min_rows=min_rows)]
    else:
        gutter = _find_column_split(items, page_w)
        if gutter is None:
            return _finalize_leaf(items)
        split_x = gutter

    # 一栏本身就可能占页宽一半以上（PLOS 首页的正文栏）：只有真的跨过竖线才算跨栏块。
    crossers = [it for it in items if it[0] < split_x < it[2]]
    if not crossers:
        left = [it for it in items if (it[0] + it[2]) / 2.0 < split_x]
        right = [it for it in items if (it[0] + it[2]) / 2.0 >= split_x]
        if left and right and len(left) < len(items) and len(right) < len(items):
            return [
                *xy_order(left, page_w, depth + 1, min_rows=min_rows),
                *xy_order(right, page_w, depth + 1, min_rows=min_rows),
            ]
        return _finalize_leaf(items)

    # 合并跨栏块的纵向区间，只在整块上下边界切带。间隔不到半行就算同一块：否则多行通栏摘要
    # 每行各成一带，旁边并排的另一栏就被逐行穿插进来。
    sorted_cross = sorted((cr[1], cr[3]) for cr in crossers)
    merged_spans: list[tuple[float, float]] = [sorted_cross[0]]
    for y0, y1 in sorted_cross[1:]:
        py0, py1 = merged_spans[-1]
        if y0 <= py1 + max(2.0, 0.5 * (y1 - y0)):
            merged_spans[-1] = (py0, max(py1, y1))
        else:
            merged_spans.append((y0, y1))

    cuts = sorted({y for sy0, sy1 in merged_spans for y in (sy0 - 0.5, sy1 + 0.5)})
    groups = []
    rem = list(items)
    for cut in cuts:
        above = [it for it in rem if (it[1] + it[3]) / 2.0 < cut]
        rem = [it for it in rem if (it[1] + it[3]) / 2.0 >= cut]
        if above:
            groups.append(above)
    if rem:
        groups.append(rem)
    if len(groups) > 1:
        out: list[OrderItem] = []
        for grp in groups:
            out.extend(xy_order(grp, page_w, depth + 1, min_rows=min_rows))
        return out

    return _finalize_leaf(items)


__all__ = [
    "TABLE_CAPTION_MAX_GAP",
    "TABLE_CAPTION_RE",
    "OrderItem",
    "order_page",
    "xy_order",
]
