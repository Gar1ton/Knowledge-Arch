"""PDF 一页里的文字行：同行碎段合并、分出页边小字。managers 层，纯几何，不碰 PDF 对象。

为什么单独成文件：MuPDF 给出的「行」常是碎段，页边文字又紧挨着正文。这里只回答「哪些碎段属于
同一行、哪些根本不是正文」；行与行的先后（分栏）在 `pdf_reading_order`。
"""

from __future__ import annotations

import re
from collections import Counter
from statistics import median
from typing import Any

_PRE_MERGE_MAX_GAP_PT = 7.0
_PRE_MERGE_FONT_GAP_RATIO = 0.65
MIN_COLUMN_LINE_WIDTH_RATIO = 0.15
ROW_Y_TOLERANCE_PT = 3.0
ROW_X_GAP_MAX_PT = 18.0
_COLUMN_START_MIN_LINES = 8

# 页边小字：比正文小这么多磅、写在正文左右边缘之外的短行。
_MARGIN_SIZE_DROP_PT = 0.75
_MARGIN_MAX_WIDTH_RATIO = 0.2
_MARGIN_MIN_EDGE_LINES = 5
# 行号：页面外缘的一列纯数字，等距（校样）或一路加一（审稿；段间距不等，行号也就不等距）。
# 表格的序号列在正文版心里，落不到页面外缘这一条。
_LINE_NUMBER_MIN = 10
_LINE_NUMBER_OUTER_RATIO = 0.1
_NUMBER_RE = re.compile(r"\d{1,5}")
# 悬挂在正文左侧的列表 / 参考文献编号，与它后面那行是同一行（「275.」「[12]」「•」）。
_HANGING_LABEL_RE = re.compile(r"\d{1,3}\.|\[\d{1,3}\]|[•▪■●–]")
_HANGING_LABEL_MAX_GAP_PT = 20.0
_WORD_RE = re.compile(r"[^\W\d_]{3,}")

LineTuple = tuple[float, float, float, float, list[dict[str, Any]]]


def split_margin_text(
    lines: list[LineTuple], page_w: float
) -> tuple[list[LineTuple], list[LineTuple]]:
    """把写在正文边缘之外的小字从正文行里分出来，返回 `(正文行, 页边文字)`。

    必须在同行合并之前做：页边文字离正文常常只有 5–6pt，合并后就成了句子的一部分
    （Dædalus 的栏外标题、Technology and Culture 的期号、校样的行号）。
      - 行号（页边一列等距的纯数字，见 `_line_numbers`）不是内容，丢弃；
      - 字号小于正文、或基线与正文行对不齐的短行，按上下相邻并成一条，由调用方放到页末——
        跨页重复的随后被页眉页脚规则删掉，不重复的（边注）仍完整保留；
      - 与正文同字号且同基线的（对话的说话人、词条）是这一行的一部分，不动。
    """
    wide = [ln for ln in lines if ln[2] - ln[0] >= page_w * MIN_COLUMN_LINE_WIDTH_RATIO]
    lefts = [x for x, n in Counter(round(ln[0]) for ln in wide).items()
             if n >= _MARGIN_MIN_EDGE_LINES]
    rights = [x for x, n in Counter(round(ln[2]) for ln in wide).items()
              if n >= _MARGIN_MIN_EDGE_LINES]
    if not wide:
        return lines, []
    # 右边参差不齐的正文没有共同的右边缘，用最靠外的一行
    left_edge = (min(lefts) if lefts else min(ln[0] for ln in wide)) - 1.0
    right_edge = (max(rights) if rights else max(ln[2] for ln in wide)) + 1.0
    body_size = median(max(s["size"] for s in ln[4]) for ln in wide)

    outside = [ln for ln in lines
               if (ln[2] <= left_edge or ln[0] >= right_edge)
               and ln[2] - ln[0] <= page_w * _MARGIN_MAX_WIDTH_RATIO]
    if not outside:
        return lines, []

    numbers = _line_numbers([ln for ln in outside if _NUMBER_RE.fullmatch(line_text(ln))], page_w)
    number_ids = {id(ln) for ln in numbers}

    def beside_text(line: LineTuple) -> bool:
        """字号小于正文，或基线与旁边的正文行对不齐：是页边文字，不是这一行的开头。"""
        if max(s["size"] for s in line[4]) <= body_size - _MARGIN_SIZE_DROP_PT:
            return True
        return not any(abs(line[3] - w[3]) <= 1.0 for w in wide)

    # 在正文高度以内就算写在正文旁边：小字的行距不同，常落在正文两行之间
    top, bottom = min(ln[1] for ln in wide), max(ln[3] for ln in wide)
    small = [ln for ln in outside if id(ln) not in number_ids
             and top <= (ln[1] + ln[3]) / 2.0 <= bottom and beside_text(ln)]
    notes, taken = _join_notes(small, left_edge)
    gone = {id(ln) for ln in (*numbers, *taken)}
    return [ln for ln in lines if id(ln) not in gone], notes


def _join_notes(
    small: list[LineTuple], left_edge: float
) -> tuple[list[LineTuple], list[LineTuple]]:
    """页边小字按左右两侧、上下相邻并成一条条，返回 `(并好的条目, 用掉的行)`。"""
    notes: list[LineTuple] = []
    taken: list[LineTuple] = []
    for side in (True, False):
        group: list[LineTuple] = []
        ordered = sorted((ln for ln in small if (ln[2] <= left_edge) == side), key=lambda q: q[1])
        for idx, ln in enumerate(ordered):
            group.append(ln)
            following = ordered[idx + 1] if idx + 1 < len(ordered) else None
            if following is not None and following[1] - ln[3] <= 2.0 * (ln[3] - ln[1]):
                continue
            joined = " ".join(line_text(g) for g in group)
            if _WORD_RE.search(joined):  # 只有数字 / 符号的是注号、列表号，留在原行
                box = (min(g[0] for g in group), group[0][1],
                       max(g[2] for g in group), group[-1][3])
                span = {**group[0][4][0], "text": joined, "bbox": box}
                notes.append((*box, [span]))
                taken.extend(group)
            group = []
    return notes, taken


def _line_numbers(candidates: list[LineTuple], page_w: float) -> list[LineTuple]:
    """候选纯数字里的行号：在页面外缘左对齐或右对齐，且等距或一路加一。"""
    outer = page_w * _LINE_NUMBER_OUTER_RATIO
    margin = [ln for ln in candidates if ln[0] <= outer or ln[2] >= page_w - outer]
    if len(margin) < _LINE_NUMBER_MIN:
        return []
    for edges in ([ln[0] for ln in margin], [ln[2] for ln in margin]):
        ((x, _),) = Counter(map(round, edges)).most_common(1)
        column = sorted((ln for ln, at in zip(margin, edges) if abs(at - x) <= 1.5),
                        key=lambda ln: ln[1])
        if len(column) < _LINE_NUMBER_MIN:
            continue
        steps = [b[1] - a[1] for a, b in zip(column, column[1:])]
        even = sum(abs(step - median(steps)) <= 1.0 for step in steps)
        values = [int(line_text(ln)) for ln in column]
        counting = sum(b - a == 1 for a, b in zip(values, values[1:]))
        if max(even, counting) >= 0.8 * len(steps):
            return column
    return []


def merge_same_row(
    lines: list[LineTuple],
    *,
    max_gap_pt: float = ROW_X_GAP_MAX_PT,
    font_gap_ratio: float | None = None,
    column_starts: frozenset[int] = frozenset(),
) -> list[LineTuple]:
    """把基线接近且水平邻近的碎行合并；预合并阶段用紧阈值防止跨栏粘连。

    `column_starts` 是许多行共同的左边缘：从那里起笔的碎段是另一栏的行首，不接到左边的行尾上。
    """
    if not lines:
        return []
    ordered = sorted(lines, key=lambda ln: (ln[1], ln[0]))
    merged: list[LineTuple] = []
    for x0, y0, x1, y1, spans in ordered:
        placed = False
        for idx in range(len(merged) - 1, max(-1, len(merged) - 6), -1):
            mx0, my0, mx1, my1, mspans = merged[idx]
            if abs(y0 - my0) <= ROW_Y_TOLERANCE_PT or abs(y1 - my1) <= ROW_Y_TOLERANCE_PT:
                gap = max(x0 - mx1, mx0 - x1)
                eff_gap = max_gap_pt
                if font_gap_ratio is not None:
                    ref_size = max(
                        6.0, max((s["size"] for s in mspans + spans), default=10.0)
                    )
                    eff_gap = min(max_gap_pt, ref_size * font_gap_ratio)
                right_start = x0 if x0 >= mx1 else mx0 if mx0 >= x1 else None
                if gap <= eff_gap and not (
                    right_start is not None and round(right_start) in column_starts
                ):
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


def merge_adjacent_runs(lines: list[LineTuple]) -> list[LineTuple]:
    """分栏之前的同行合并：只接紧挨着的碎段（栏距再窄也不会接上），再把悬挂编号接到它的正文上。

    编号不先接上，分栏时编号与正文之间那条窄缝会被当成栏沟，编号落进左栏、正文留在右栏。
    """
    merged = merge_same_row(
        lines, max_gap_pt=_PRE_MERGE_MAX_GAP_PT, font_gap_ratio=_PRE_MERGE_FONT_GAP_RATIO,
        column_starts=_shared_starts(lines),
    )
    labels = [ln for ln in merged if _HANGING_LABEL_RE.fullmatch(line_text(ln))]
    for label in labels:
        following = [ln for ln in merged if ln is not label and overlaps(ln, label)
                     and 0.0 <= ln[0] - label[2] <= _HANGING_LABEL_MAX_GAP_PT]
        if not following:
            continue
        body = min(following, key=lambda ln: ln[0])
        merged[merged.index(body)] = (
            label[0], min(label[1], body[1]), body[2], max(label[3], body[3]), label[4] + body[4]
        )
        merged = [ln for ln in merged if ln is not label]
    return merged


def _shared_starts(lines: list[LineTuple]) -> frozenset[int]:
    """至少 `_COLUMN_START_MIN_LINES` 行共用的左边缘（取整，容许 ±1pt 抖动）。"""
    counts = Counter(round(ln[0]) for ln in lines)
    return frozenset(x for x in counts
                     if counts[x - 1] + counts[x] + counts[x + 1] >= _COLUMN_START_MIN_LINES)


def line_text(line: LineTuple) -> str:
    """一行的文字（按水平位置接起来，空白折叠）。"""
    return " ".join("".join(
        s["text"] for s in sorted(line[4], key=lambda s: s["bbox"][0])
    ).split())


def center_y(item: Any) -> float:
    return float(item[1] + item[3]) / 2.0


def overlaps(a: Any, b: Any) -> bool:
    """两项在竖直方向是否同处一行（重叠至少为较矮一项的一半）。"""
    shared = min(a[3], b[3]) - max(a[1], b[1])
    return bool(shared >= 0.5 * min(a[3] - a[1], b[3] - b[1]))


__all__ = [
    "MIN_COLUMN_LINE_WIDTH_RATIO",
    "ROW_X_GAP_MAX_PT",
    "ROW_Y_TOLERANCE_PT",
    "LineTuple",
    "center_y",
    "line_text",
    "merge_adjacent_runs",
    "merge_same_row",
    "overlaps",
    "split_margin_text",
]
