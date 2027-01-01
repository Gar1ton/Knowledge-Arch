"""一篇论文的正文 → 带页码的段落，并按词挑出与问题最相关的几段（domain 层·零 IO）。

为何存在：外部论文读完全文后，只把最相关的几段交给回答模型。以前挑段要用 Rerank 模型，没配的人
就读不了全文；这里改用 BM25，只在这一篇的段落之间比较，不需要任何模型。

挑之前先去掉三种不是正文的段落：参考文献（满是题目里的词），与摘要重复的那段（摘要已经整段
给了），公式、表格与图里的数字堆成的段落。
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

# 段落长度：与库内分块的量级相当（假设值）；过短的残段（图注、页眉）丢弃。
PASSAGE_CHARS = 1200
_MIN_PASSAGE_CHARS = 200
# 参考文献标题至少在全文这么靠后才算（目录里也会出现这个词）。
_REFERENCES_AFTER = 0.4
# 参考文献的样子：每这么多字里至少一个年份，且有一个「姓, 首字母.」。
_CHARS_PER_ENTRY = 260
# 正文里字母（含汉字）占非空白字符的比例；公式、表格与图里的数字堆成的段落低于它。
_LETTERS_IN_PROSE = 0.72
# 与摘要的用词重合到这个比例就当作同一段。
_SAME_AS_ABSTRACT = 0.7
_K1, _B = 1.5, 0.75

_HEADING_RE = re.compile(
    r"^[\s\d.]*(?:references(?: cited)?|bibliography|works cited|literature cited|参考文献)"
    r"\s*:?\s*$", re.I)
_YEAR_RE = re.compile(r"\b(?:18|19|20)\d{2}[a-z]?\b")
_INITIAL_RE = re.compile(r"\b[A-Z][\w'’-]+,? (?:[A-Z]\.[ ,-]?)+|\bet al\b|doi\.org")
_HYPHEN_BREAK_RE = re.compile(r"(?<=[a-z])[-\u00ad]\n(?=[a-z])")
_SENTENCE_END_RE = re.compile(r"[.!?。！？][\"'”’)\]]*\s")
_BARE_NUMBER_RE = re.compile(r"^[\s\d–-]+$")
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")


@dataclass(frozen=True)
class Passage:
    page: int      # PDF 里的第几页，从 1 起
    text: str


def split_passages(pages: Sequence[Sequence[str]], *,
                   max_chars: int = PASSAGE_CHARS) -> list[Passage]:
    """逐页的文字块 → 段落。相邻短块合并，长块在句末切开；不跨页，页码才准。"""
    out: list[Passage] = []
    for number, blocks in enumerate(_body_pages(pages), start=1):
        buf = ""
        pieces: list[str] = []
        for block in blocks:
            if _BARE_NUMBER_RE.match(block):        # 单独成块的页码
                continue
            text = " ".join(_HYPHEN_BREAK_RE.sub("", block).split())
            if buf and len(buf) + 1 + len(text) > max_chars:
                pieces.append(buf)
                buf = ""
            buf = f"{buf} {text}".strip()
            while len(buf) > max_chars:
                cut = _sentence_cut(buf, max_chars)
                pieces.append(buf[:cut].strip())
                buf = buf[cut:].strip()
        pieces.append(buf)
        out += [Passage(number, p) for p in pieces if len(p) >= _MIN_PASSAGE_CHARS]
    return out


def _body_pages(pages: Sequence[Sequence[str]]) -> list[list[str]]:
    """去掉参考文献标题之后的全部文字块。"""
    heads = [(p, b) for p, blocks in enumerate(pages) for b, text in enumerate(blocks)
             if _HEADING_RE.match(text.split("\n", 1)[0]) and p >= len(pages) * _REFERENCES_AFTER]
    if not heads:
        return [list(blocks) for blocks in pages]
    page, block = heads[0]
    return [list(blocks) for blocks in pages[:page]] + [list(pages[page][:block])]


def _sentence_cut(text: str, max_chars: int) -> int:
    ends = [m.end() for m in _SENTENCE_END_RE.finditer(text[:max_chars])]
    return ends[-1] if ends and ends[-1] >= max_chars // 2 else max_chars


def is_reference_list(text: str) -> bool:
    entries = len(text) / _CHARS_PER_ENTRY
    return len(_YEAR_RE.findall(text)) >= entries and len(_INITIAL_RE.findall(text)) >= entries


def is_prose(text: str) -> bool:
    shown = [c for c in text if not c.isspace()]
    return sum(c.isalpha() for c in shown) >= _LETTERS_IN_PROSE * len(shown)


def pick_passages(query: str, passages: Sequence[Passage], top_n: int, *,
                  abstract: str = "") -> list[Passage]:
    """BM25 前 top_n 段，按页码排好交回。一个词都对不上的段不要；全都对不上时返回空列表。"""
    known = set(tokens(abstract))
    pool = [(p, Counter(tokens(p.text))) for p in passages
            if is_prose(p.text) and not is_reference_list(p.text)]
    pool = [(p, c) for p, c in pool if not (known and _overlap(c, known) >= _SAME_AS_ABSTRACT)]
    wanted = set(tokens(query))
    if not pool or not wanted:
        return []
    average = sum(sum(c.values()) for _, c in pool) / len(pool)
    weight = {}
    for word in wanted:
        seen = sum(1 for _, c in pool if word in c)
        weight[word] = math.log(1 + (len(pool) - seen + 0.5) / (seen + 0.5))

    def score(counts: Counter[str]) -> float:
        norm = _K1 * (1 - _B + _B * sum(counts.values()) / average)
        return sum(w * counts[t] * (_K1 + 1) / (counts[t] + norm)
                   for t, w in weight.items() if counts[t])

    ranked = sorted(((score(c), i) for i, (_, c) in enumerate(pool)), key=lambda s: (-s[0], s[1]))
    return [pool[i][0] for i in sorted(i for value, i in ranked[:top_n] if value > 0)]


def _overlap(counts: Counter[str], known: set[str]) -> float:
    total = sum(counts.values())
    return sum(n for t, n in counts.items() if t in known) / total if total else 0.0


def tokens(text: str) -> list[str]:
    """英文按词（去掉单复数），中文按两字一组；两个字母以内的英文词不要。"""
    out: list[str] = []
    for run in _TOKEN_RE.findall(unicodedata.normalize("NFKC", text).casefold()):
        if run[0] > "\u3000":
            out += [run[i:i + 2] for i in range(len(run) - 1)] or [run]
        elif len(run) > 2 and run not in _STOPWORDS:
            out.append(run[:-1] if run.endswith("s") and not run.endswith("ss") else run)
    return out


_STOPWORDS = frozenset(
    "the and for that this with from are was were have has had not but they their which who what "
    "how than then can could may might will would should does did been being its into such also "
    "more most other some these those there when where while about between".split())


def same_work(title: str, first_pages: str) -> bool:
    """下载到的是不是这一篇：题目里的实词大多出现在前几页。题目太短时不判断。"""
    words = set(tokens(title))
    return len(words) < 3 or len(words & set(tokens(first_pages))) >= 0.6 * len(words)


__all__ = ["PASSAGE_CHARS", "Passage", "is_prose", "is_reference_list", "pick_passages",
           "same_work", "split_passages", "tokens"]
