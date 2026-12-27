"""从逐页原文推断「纸面上印着的页码」。

为什么存在：chunk 的 `pages` 是 PDF 页序（第几张），阅读器跳转要用它；但引用写的应是印刷页码。
期刊抽印本从第 141 页开始、书有二三十页前言，两者可以差几十到几千页。

怎么推：页眉页脚里的数字减去 PDF 页序得到一个偏移，真正的页码在相邻各页给出同一个偏移，年份、
章节号、脚注号则不会。对全篇做一次动态规划：每页选一个偏移，命中加一分，换偏移要扣分，
于是书里少数几张没编号的插页只会让偏移在那里换一次，不影响前后。

什么数字算候选：独占一行的，或同一种写法在别的页也给出同一个偏移的（「Moorings 173」「175」）。
参考文献行尾的年份、注释编号每行写法都不同，凑巧连上三页也不算。前言的罗马页码用同一套办法推断；
排版软件在裁切线外留下的流水号与它冲突时，以罗马页码为准。平台插进来的封面页不编页码。

PDF 自带的页码标签只作补充：不少出版社把标签填成 1..n，或与纸面差一页（封面没算）。
推断出的页码与标签大面积冲突时，以纸面为准，不再采信标签里的数字。
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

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
# 每个数字都隔开的「1 5 2」是一个数，不能再把其中的 1 或 2 单独当页码。
_LETTERSPACED_RE = re.compile(r"(?<![\w.,:/–-])\d(?: \d){1,4}(?![\w:/–-]|[.,]\d)")
_HEAD_RE = re.compile(r"^\W*(?:[A-Z]{1,2})?(\d{1,5})\b(?![.,:/–-]?\d)")
_TAIL_RE = re.compile(r"(?<![\d.,:/–-])(\d{1,5})\W*$")
_INNER_RE = re.compile(r"(?<![\w.,:/–-])\d{1,5}(?![\w:/–-]|[.,]\d)")
_RANGE_RE = re.compile(r"(?<![\w.])(\d{1,5})\s?[-‐-―−\xad]{1,2}\s?\d{1,5}(?!\w)")
# 紧贴在页码前的字母属于页码：增刊的「S110」。
_PREFIX_RE = re.compile(r"(?<!\w)([A-Z]{1,2})$")
# 前言页码只认小写：大写的多是「TABLE VI」「Chapter IX」；
# 后面带点的是列表编号或脚注（「at xii.」）。
_ROMAN_HEAD_RE = re.compile(r"^\W*([ivxlc]+)\b(?!\.)")
_ROMAN_TAIL_RE = re.compile(r"\b([ivxlc]+)[^\w.]*$")
_ROMAN_RE = re.compile(r"^(?=[ivxlc])c{0,3}(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})$", re.I)
_LABEL_RE = re.compile(r"^[A-Za-z]{0,3}-?\d{1,5}$")
_LABEL_PREFIX_RE = re.compile(r"^(?:pp?\.|page)\s*(?=\w)", re.I)
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
_ROMAN_DIGITS = ((100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"),
                 (4, "iv"), (1, "i"))
# 封面页的套话至少这么多行、占到全页文字的三分之一，且在别的封面上逐字重复。
_MIN_SHEET_LINES = 3
_MIN_SHEET_RATIO = 1 / 3
# 下一页有一整行（至少这么多词）也印在它上面，说明它是把标题或作者又印了一遍的封面。
_MIN_TITLE_LINE_WORDS = 4


@dataclass(frozen=True)
class _Folio:
    """页眉页脚里一个可能是页码的数字；`form` 是抹掉数字后的整行，相同即写法相同。"""

    value: int
    form: str
    prefix: str = ""
    outermost: bool = False  # 在全页第一行或最后一行

    @property
    def alone(self) -> bool:
        return self.form.count("#") == 1 and not re.search(r"\w", self.form)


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


def _folio(line: str, start: int, end: int, value: int, outermost: bool) -> _Folio:
    prefix = _PREFIX_RE.search(line[:start])
    before = line[:prefix.start()] if prefix else line[:start]
    # 「§」标出页码的位置：同一行里还有别的数字时，位置不同就是另一种写法。
    marked = re.sub(r"\d+", "#", before) + "§#" + re.sub(r"\d+", "#", line[end:])
    parts = re.findall(r"\w+|§?#", marked.casefold())
    if marked.count("#") == 1:  # 左右页的页码分居两侧，仍是同一种写法
        parts = [part for part in parts if part != "§#"] + ["§#"]
    form = " ".join(parts)
    return _Folio(value, form, prefix.group(1) if prefix else "", outermost)


def _arabic_folios(lines: Sequence[str]) -> list[_Folio]:
    found: list[_Folio] = []
    for idx, line in enumerate(lines):
        outermost = idx in (0, len(lines) - 1)
        patterns: tuple[re.Pattern[str], ...] = (_SPACED_HEAD_RE, _SPACED_TAIL_RE)
        if not _LETTERSPACED_RE.search(line):
            patterns += (_HEAD_RE, _TAIL_RE)
        for pattern in patterns:
            match = pattern.search(line)
            if match:
                value = int(match.group(1).replace(" ", ""))
                found.append(_folio(line, *match.span(1), value, outermost))
        # 夹在行中的：「Frontiers in Harbours 05 harbours.example」「5 of 24」。
        spaced = _LETTERSPACED_RE.search(line)
        found += [
            _folio(line, *m.span(), int(m.group()), False) for m in _INNER_RE.finditer(line)
            if not spaced or not spaced.start() <= m.start() < spaced.end()
        ]
    return [folio for folio in dict.fromkeys(found) if folio.value > 0]


def _roman_folios(lines: Sequence[str]) -> list[_Folio]:
    found: list[_Folio] = []
    for idx, line in enumerate(lines):
        for pattern in (_ROMAN_HEAD_RE, _ROMAN_TAIL_RE):
            match = pattern.search(line)
            if match and _ROMAN_RE.match(match.group(1)):
                found.append(_folio(line, *match.span(1), _roman_value(match.group(1)),
                                    idx in (0, len(lines) - 1)))
    return list(dict.fromkeys(found))


def _roman_value(text: str) -> int:
    values = [_ROMAN_VALUES[ch] for ch in text.lower()]
    return sum(-v if v < max(values[i:]) else v for i, v in enumerate(values))


def _to_roman(number: int) -> str:
    text = ""
    for value, digits in _ROMAN_DIGITS:
        text += digits * (number // value)
        number %= value
    return text


def _consistent(
    pages: Sequence[int], folios: Sequence[list[_Folio]], *, outermost: bool
) -> list[list[_Folio]]:
    """只留独占一行的数字，和同一写法在至少两页给出同一偏移的数字。

    同一页里以不同数字出现两次的写法是编号列表，不是页眉页脚。
    `outermost` 时放宽为：印在全页第一行或最后一行的也算。很短的文章左右页眉可能各只出现一次；
    前言各节只有一两页，而小写罗马数字极少凑巧连号。
    """
    folios = [
        [f for f in found if f.alone or all(o.form != f.form or o.value == f.value for o in found)]
        for found in folios
    ]
    seen: Counter[tuple[str, int]] = Counter()
    for page, found in zip(pages, folios):
        seen.update({(folio.form, folio.value - page) for folio in found})
    return [
        [f for f in found
         if f.alone or seen[f.form, f.value - page] >= 2 or (outermost and f.outermost)]
        for page, found in zip(pages, folios)
    ]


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


def _printed_numbers(
    pages: Sequence[int],
    candidates: Sequence[set[int]],
    sheets: set[int],
    starts: Mapping[int, set[int]],
) -> list[int | None]:
    """推断出的印刷页码；没有把握的页为 None。

    段内没印页码的页（插图页、章首页）按同一偏移补上；段外只向两端各补一页——文章首页常不印页码，
    再往外就可能是下载平台加的封面或没编号的前言。补出来的页码必须与前后已知页码保持递增：
    JSTOR 在每章前插入的封面因此不会占用下一章首页的页码。`sheets` 里的封面页不补，除非它
    自己写着从这个页码开始（`starts`：「37(3) 250–265」），那就是文章首页。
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
                    if i not in sheets or i in hits:
                        numbers[i] = pages[i] + offset
        start = end
    for offset, first, _ in segments:  # 先补段首：没印页码的章首页比段尾的插页常见得多
        i = first - 1
        if i < 0 or (i in sheets and i not in starts.get(pages[i] + offset, ())):
            continue
        if numbers[i] is None and pages[i] + offset > 0:
            before = numbers[i - 1] if i else None
            if before is None or before < pages[i] + offset:
                numbers[i] = pages[i] + offset
    for offset, _, last in segments:
        i = last + 1
        if i < len(pages) and i not in sheets and numbers[i] is None:
            after = numbers[i + 1] if i + 1 < len(pages) else None
            if after is None or after > pages[i] + offset:
                numbers[i] = pages[i] + offset
    return numbers


def _inserted_sheets(raw_pages: Sequence[str]) -> set[int]:
    """下载平台插进来的封面页（列表下标）。

    两种认法，都不依赖平台名字：整本书每章前各插一张的，几张封面上有好几行套话逐字相同；
    单篇文章前只有一张的，把下一页的标题或作者又印了一遍。每页都有的下载戳、页眉不算套话。
    """
    lines = [
        [" ".join(re.findall(r"[^\W\d_]+", line.casefold())) for line in page.split("\n")]
        for page in raw_pages
    ]
    lines = [[line for line in page if line] for page in lines]
    where: dict[str, set[int]] = {}
    for idx, page in enumerate(lines):
        for line in page:
            where.setdefault(line, set()).add(idx)
    common = {line for line, found in where.items() if len(found) > len(lines) / 4}
    sheets: set[int] = set()
    for idx, page in enumerate(lines):
        own = [line for line in page if line not in common]
        shared: dict[int, list[str]] = {}
        for line in own:
            if len(line.split()) >= _MIN_TITLE_LINE_WORDS:
                for other in where[line]:
                    if abs(other - idx) > 1:  # 相邻两页相同的是跨页表头
                        shared.setdefault(other, []).append(line)
        size = sum(len(line.split()) for line in own)
        if any(
            len(stock) >= _MIN_SHEET_LINES
            and sum(len(line.split()) for line in stock) >= size * _MIN_SHEET_RATIO
            for stock in shared.values()
        ):
            sheets.add(idx)
    if len(lines) > 1:
        first = f" {' '.join(lines[0])} "
        # 后面各页还在重复的是页眉，不说明问题。
        if any(len(line.split()) >= _MIN_TITLE_LINE_WORDS and not where[line] - {0, 1}
               and f" {line} " in first for line in lines[1]):
            sheets.add(0)
    return sheets


def _stated_starts(raw_pages: Sequence[str]) -> dict[int, set[int]]:
    """各页文字里写着的起始页码「250–265」→ 写着它的页（列表下标）。第 1 页不必写出来。"""
    starts: dict[int, set[int]] = {1: {0}}
    for idx, text in enumerate(raw_pages[:_MIN_HITS]):
        for first in _RANGE_RE.findall(text):
            starts.setdefault(int(first), set()).add(idx)
    return starts


def _drop_production_counter(
    numbers: list[int | None], pages: Sequence[int], roman_hits: Sequence[int]
) -> None:
    """页面上印着罗马页码，同一页的阿拉伯数字就是排版流水号：连同它前面的一起作废。

    `roman_hits` 是印着罗马页码、阿拉伯数字又没有独占一行的页。
    """
    for hit in roman_hits:
        number = numbers[hit]
        if number is None:
            continue
        offset = number - pages[hit]
        start = end = hit
        while start > 0 and numbers[start - 1] == pages[start - 1] + offset:
            start -= 1
        while end + 1 < len(pages) and numbers[end + 1] == pages[end + 1] + offset:
            end += 1
        last_roman = max(i for i in roman_hits if i <= end)
        if end - last_roman > last_roman - start:  # 后面还有更长的一段：那才是正文页码
            end = last_roman
        numbers[start:end + 1] = [None] * (end + 1 - start)


def _with_prefix(
    numbers: Sequence[int | None], pages: Sequence[int], folios: Sequence[list[_Folio]]
) -> list[str]:
    """数字 → 页码文字；一段里多数页都印着同一个字母前缀（S110）时补上前缀。"""
    prefixes: dict[int, Counter[str]] = {}
    for number, page, found in zip(numbers, pages, folios):
        printed = {f.prefix for f in found if f.value == number}
        if number is not None and printed:
            counts = prefixes.setdefault(number - page, Counter())
            counts["" if "" in printed else min(printed)] += 1
    labels: list[str] = []
    for number, page in zip(numbers, pages):
        counts = prefixes.get(number - page, Counter()) if number is not None else Counter()
        prefix = next((p for p, n in counts.items() if n * 2 > counts.total()), "")
        labels.append("" if number is None else f"{prefix}{number}")
    return labels


def _usable_pdf_labels(
    pages: Sequence[int],
    numbers: Sequence[int | None],
    romans: Sequence[int | None],
    pdf_labels: Sequence[str],
) -> list[str]:
    """PDF 标签里可以拿来补空的部分；填成 1..n 或与纸面冲突的标签一律不用。

    罗马数字标签与纸面上的罗马页码对照；纸面上没印罗马页码时，随数字标签一起取舍。
    """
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
    roman_agrees = [
        _roman_value(label) == n
        for n, label in zip(romans, cleaned) if n is not None and _ROMAN_RE.match(label)
    ]
    trust_roman = sum(roman_agrees) * 2 >= len(roman_agrees) if roman_agrees else trust_digits
    usable: list[str] = []
    for idx, plain in enumerate(cleaned):
        if plain.isdigit():
            before = numbers[idx - 1] if idx else None
            after = numbers[idx + 1] if idx + 1 < len(numbers) else None
            # 插进来的封面常被标成与下一页同号：标签必须夹在前后印刷页码之间。
            fits = (before is None or before < int(plain)) and (after is None or int(plain) < after)
            usable.append(plain if trust_digits and fits and int(plain) > 0 else "")
        else:
            roman = _ROMAN_RE.match(plain) is not None
            usable.append(plain if (trust_roman if roman else _LABEL_RE.match(plain)) else "")
    return usable


def infer_page_labels(
    page_numbers: Sequence[int], raw_pages: Sequence[str], pdf_labels: Sequence[str] = ()
) -> list[str]:
    """逐页给出印刷页码（与 `page_numbers` 同序等长）；推不出的页为空串，由引用标明「PDF p. X」。

    `pdf_labels` 是同样逐页对齐的 PDF 页码标签（没有就不传）。
    """
    edges = [_edge_lines(text) for text in raw_pages]
    sheets, starts = _inserted_sheets(raw_pages), _stated_starts(raw_pages)
    folios = _consistent(page_numbers, [_arabic_folios(lines) for lines in edges],
                         outermost=len(page_numbers) <= _SHORT_DOC_PAGES)
    numbers = _printed_numbers(page_numbers, [{f.value for f in found} for found in folios],
                               sheets, starts)
    roman_values = [
        {f.value for f in found}
        for found in _consistent(
            page_numbers, [_roman_folios(lines) for lines in edges], outermost=True)
    ]
    romans = _printed_numbers(page_numbers, roman_values, sheets, {})
    _drop_production_counter(
        numbers, page_numbers,
        [i for i, n in enumerate(romans) if n is not None and n in roman_values[i]
         and not any(f.alone and f.value == numbers[i] for f in folios[i])],
    )
    romans = [n if numbers[i] is None else None for i, n in enumerate(romans)]
    fallback = _usable_pdf_labels(page_numbers, numbers, romans, pdf_labels)
    return [
        arabic or (_to_roman(roman) if roman is not None else "" if idx in sheets else label)
        for idx, (arabic, roman, label) in enumerate(
            zip(_with_prefix(numbers, page_numbers, folios), romans, fallback)
        )
    ]


__all__ = ["infer_page_labels"]
