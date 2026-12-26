"""从逐页原文推断「纸面上印着的页码」。

为什么存在：chunk 的 `pages` 是 PDF 页序（第几张），阅读器跳转要用它；但引用写的应是印刷页码。
期刊抽印本从第 141 页开始、书有二三十页前言，两者可以差几十到几千页。

怎么推：页眉页脚里的数字减去 PDF 页序得到一个偏移，真正的页码在相邻各页给出同一个偏移，年份、
章节号、脚注号则不会。对全篇做一次动态规划：每页选一个偏移，命中加一分，换偏移要扣分，
于是书里少数几张没编号的插页只会让偏移在那里换一次，不影响前后。

PDF 自带的页码标签只作补充：不少出版社把标签填成 1..n，或与纸面差一页（封面没算）。
推断出的页码与标签大面积冲突时，以纸面为准，不再采信标签里的数字。
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence

from engine.documents.marginal_noise import access_stamp_indices

# 每页首尾各看几个非空行：与清洗页眉页脚的窗口一致。
_EDGE_LINES = 4
# 更长的行是正文，不是页眉页脚。
_MAX_EDGE_LINE_CHARS = 120
# 一段连续页至少这么多页命中同一偏移才可信；很短的文章放宽到 2。
_MIN_HITS = 3
_SHORT_DOC_PAGES = 5
_MIN_HITS_SHORT_DOC = 2
# 段内至少三分之一的页真的印着这个页码，避免零星巧合撑起一长段。
_MIN_HIT_RATIO = 1 / 3
# 换一次偏移的代价：要多命中这么多页才值得换。
_SWITCH_COST = 3
# 页码往回跳超过这么多才算「重新编号」；书里插入一两张封面、插页只会差一两页。
_RESTART_GAP = 10
# 参与规划的偏移最多这么多个（按命中页数取前列）：再多只是正文数字的巧合。
_MAX_OFFSETS = 40
# 去掉数字后相同的行至少出现在这么多页，才算带页码的固定页眉页脚。
_MIN_TEMPLATE_PAGES = 3

_MARKUP_RE = re.compile(r"[*_`#|\\<>{}\[\]\x00-\x1f]")
# 「第 5 页 / 共 17 页」多是下载平台或文件自己的计数，不是书刊页码。
_PAGE_OF_RE = re.compile(r"\bpage\s+\d+\s+of\s+\d+\b", re.I)
# 字间加空的页码：「1 3 1」「8 2 CHAPTER THREE」。
_SPACED_HEAD_RE = re.compile(r"^\W*(\d(?: ?\d){1,4})(?=\W|$)(?![.,:/–-]?\d)")
_SPACED_TAIL_RE = re.compile(r"(?<![\d.,:/–-])(\d(?: ?\d){1,4})\W*$")
_HEAD_RE = re.compile(r"^\W*(\d{1,5})\b(?![.,:/–-]?\d)")
_TAIL_RE = re.compile(r"(?<![\d.,:/–-])(\d{1,5})\W*$")
_INNER_RE = re.compile(r"(?<![\w.,:/–-])\d{1,5}(?![\w:/–-]|[.,]\d)")
_ROMAN_RE = re.compile(r"^(?=[ivxlc])c{0,3}(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})$", re.I)
_LABEL_RE = re.compile(r"^[A-Za-z]{0,3}-?\d{1,5}$")
_LABEL_PREFIX_RE = re.compile(r"^(?:pp?\.|page)\s*(?=\w)", re.I)


def _edge_lines(raw_page: str) -> list[str]:
    """首尾几行去掉 Markdown 记号后的文字；下载戳、过长的正文行、「Page 5 of 17」不要。"""
    lines = raw_page.split("\n")
    stamps = access_stamp_indices(lines)
    kept = [line for idx, line in enumerate(lines) if line.strip() and idx not in stamps]
    if len(kept) > 2 * _EDGE_LINES:
        kept = kept[:_EDGE_LINES] + kept[-_EDGE_LINES:]
    plain = [re.sub(r"\s+", " ", _MARKUP_RE.sub(" ", line)).strip() for line in kept]
    return [
        line for line in plain
        if line and len(line) <= _MAX_EDGE_LINE_CHARS and not _PAGE_OF_RE.search(line)
    ]


def _folio_candidates(raw_pages: Sequence[str]) -> list[set[int]]:
    """每一页的页眉页脚里可能是页码的数字。

    行首或行尾的整数直接算；夹在行中的（「Frontiers in Harbours 05 harbours.example」「5 of 24」）
    要求把数字都抹掉后，同样的行在多页重复出现。
    """
    edges = [_edge_lines(text) for text in raw_pages]
    inner: list[list[tuple[tuple[str, int], int]]] = []
    seen_on: dict[tuple[str, int], set[int]] = {}
    for idx, lines in enumerate(edges):
        found = [
            ((_INNER_RE.sub("#", line), nth), int(m.group()))
            for line in lines for nth, m in enumerate(_INNER_RE.finditer(line))
        ]
        # 同一页里出现两次的是编号列表，不是页眉页脚。
        repeats = Counter(template for template, _ in found)
        found = [item for item in found if repeats[item[0]] == 1]
        inner.append(found)
        for template, _ in found:
            seen_on.setdefault(template, set()).add(idx)
    result: list[set[int]] = []
    for lines, found in zip(edges, inner):
        numbers = {n for template, n in found if len(seen_on[template]) >= _MIN_TEMPLATE_PAGES}
        for line in lines:
            for pattern in (_HEAD_RE, _TAIL_RE, _SPACED_HEAD_RE, _SPACED_TAIL_RE):
                match = pattern.search(line)
                if match:
                    numbers.add(int(match.group(1).replace(" ", "")))
        numbers.discard(0)
        result.append(numbers)
    return result


def _best_offsets(pages: Sequence[int], candidates: Sequence[set[int]]) -> list[int | None]:
    """每页选一个「印刷页码 − PDF 页序」的偏移；None 表示这一页没有依据。

    同一页上可能并存两套编号（会议录页码「92」与单篇页码「4」、书页码与校样流水号）：
    与 PDF 页序相同的那套不含新信息，另一套也成规模时不给它计分；
    原来那套后面还在继续时，也不轻易跳去重新编号的另一套。
    """
    votes = Counter(v - page for page, found in zip(pages, candidates) for v in found)
    min_hits = _MIN_HITS if len(pages) > _SHORT_DOC_PAGES else _MIN_HITS_SHORT_DOC
    offsets = sorted((k for k, n in votes.items() if n >= min_hits),
                     key=lambda k: (-votes[k], -abs(k)))[:_MAX_OFFSETS]
    if not offsets:
        return [None] * len(pages)
    states: list[int | None] = [*offsets, None]
    remaining = {k: votes[k] for k in offsets}  # 这一页起，该偏移还会命中多少页
    rivals = {k for k in offsets if k != 0 and votes[k] * 2 >= votes[0]}
    score: dict[int | None, int] = dict.fromkeys(states, 0)
    came_from: list[dict[int | None, int | None]] = []
    for page, found in zip(pages, candidates):
        hits = {value - page for value in found}
        if hits & rivals:
            hits.discard(0)
        previous: dict[int | None, int | None] = {}
        current: dict[int | None, int] = {}
        for state in states:
            best, best_score = state, score[state]
            for other in states:
                value = score[other] - _SWITCH_COST
                if value <= best_score:
                    continue
                if other is not None and state is not None and state < other - _RESTART_GAP:
                    value -= remaining[other]
                    if value <= best_score:
                        continue
                best, best_score = other, value
            previous[state] = best
            current[state] = best_score + int(state in hits)
        for value in found:
            if value - page in remaining:
                remaining[value - page] -= 1
        score = current
        came_from.append(previous)
    path: list[int | None] = [None] * len(pages)
    state = max(states, key=lambda k: score[k])
    for idx in range(len(pages) - 1, -1, -1):
        path[idx] = state
        state = came_from[idx][state]
    return path


def _printed_numbers(pages: Sequence[int], candidates: Sequence[set[int]]) -> list[int | None]:
    """推断出的印刷页码；没有把握的页为 None。

    段内没印页码的页（插图页、章首页）按同一偏移补上；段外只向两端各补一页——文章首页常不印页码，
    再往外就可能是下载平台加的封面或没编号的前言。补出来的页码必须与前后已知页码保持递增：
    JSTOR 在每章前插入的封面因此不会占用下一章首页的页码。
    """
    offsets = _best_offsets(pages, candidates)
    min_hits = _MIN_HITS if len(pages) > _SHORT_DOC_PAGES else _MIN_HITS_SHORT_DOC
    numbers: list[int | None] = [None] * len(pages)
    segments: list[tuple[int, int, int]] = []  # (偏移, 首个命中页, 末个命中页)
    start = 0
    while start < len(pages):
        offset = offsets[start]
        end = start
        while end < len(pages) and offsets[end] == offset:
            end += 1
        if offset is not None:
            hits = [i for i in range(start, end) if pages[i] + offset in candidates[i]]
            if hits and len(hits) >= max(min_hits, (hits[-1] - hits[0] + 1) * _MIN_HIT_RATIO):
                segments.append((offset, hits[0], hits[-1]))
                for i in range(hits[0], hits[-1] + 1):
                    numbers[i] = pages[i] + offset
        start = end
    for offset, first, _ in segments:  # 先补段首：没印页码的章首页比段尾的插页常见得多
        i = first - 1
        if i >= 0 and numbers[i] is None and pages[i] + offset > 0:
            before = numbers[i - 1] if i else None
            if before is None or before < pages[i] + offset:
                numbers[i] = pages[i] + offset
    for offset, _, last in segments:
        i = last + 1
        if i < len(pages) and numbers[i] is None:
            after = numbers[i + 1] if i + 1 < len(pages) else None
            if after is None or after > pages[i] + offset:
                numbers[i] = pages[i] + offset
    return numbers


def _usable_pdf_labels(
    pages: Sequence[int], numbers: Sequence[int | None], pdf_labels: Sequence[str]
) -> list[str]:
    """PDF 标签里可以拿来补空的部分；填成 1..n 或与纸面冲突的数字标签一律不用。"""
    cleaned = [_LABEL_PREFIX_RE.sub("", label.strip()) for label in pdf_labels]
    if len(cleaned) != len(pages) or all(
        label == str(page) for page, label in zip(pages, cleaned)
    ):
        return [""] * len(pages)
    agrees = [
        int(label) == n
        for n, label in zip(numbers, cleaned) if n is not None and label.isdigit()
    ]
    trust_digits = sum(agrees) * 2 >= len(agrees)
    usable: list[str] = []
    for idx, plain in enumerate(cleaned):
        if plain.isdigit():
            before = numbers[idx - 1] if idx else None
            after = numbers[idx + 1] if idx + 1 < len(numbers) else None
            # 插进来的封面常被标成与下一页同号：标签必须夹在前后印刷页码之间。
            fits = (before is None or before < int(plain)) and (after is None or int(plain) < after)
            usable.append(plain if trust_digits and fits and int(plain) > 0 else "")
        else:
            usable.append(plain if _ROMAN_RE.match(plain) or _LABEL_RE.match(plain) else "")
    return usable


def infer_page_labels(
    page_numbers: Sequence[int], raw_pages: Sequence[str], pdf_labels: Sequence[str] = ()
) -> list[str]:
    """逐页给出印刷页码（与 `page_numbers` 同序等长）；推不出的页为空串，由引用标明「PDF p. X」。

    `pdf_labels` 是同样逐页对齐的 PDF 页码标签（没有就不传）。
    """
    numbers = _printed_numbers(page_numbers, _folio_candidates(raw_pages))
    fallback = _usable_pdf_labels(page_numbers, numbers, pdf_labels)
    return [str(n) if n is not None else label for n, label in zip(numbers, fallback)]


__all__ = ["infer_page_labels"]
