"""逐页原始文字的字形修复：错编码的连字、行尾连字符前的多余空格（managers 层，纯函数）。

为什么在这里做：有些期刊字体把 fi / fl / ff 连字放在别的字符的位置上（Abbate 1999 的
「ªrst」「ºow」、Dædalus 的「½rst」、Crossley 的「¢eld」），字体的 ToUnicode 与字形名都照着
错的写，PDF 里没有任何地方记着它其实是 fi。能认出来的只有用法：整篇里这个符号总是夹在英文单词
中间，换成某个连字后恰好都是常见词。证据按整篇统计，所以放在逐页文字合拢之后（分片解析的长文档
也只在汇总时做一次），也因此不需要原 PDF：从 provenance 的原始页重洗同样生效。
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

# 含各连字的常见英文词（按词首比较）；要覆盖的是「任何一篇英文论文都会出现几个」，不求全。
_LIGATURE_WORDS = {
    "ffi": ("office", "offici", "effici", "suffici", "difficult", "coeffici", "affili", "traffic"),
    "ffl": ("affluen", "offline", "baffle", "shuffle", "raffle"),
    "ff": ("effect", "differ", "offer", "affect", "effort", "staff", "suffer", "affair", "afford"),
    "fi": ("first", "find", "final", "field", "figure", "file", "film", "five", "fifth", "fit",
           "fix", "fine", "finish", "fight", "fire", "firm", "specific", "scientific", "signific",
           "defin", "identif", "benefi", "confid", "configur", "profi", "artifici", "justifi",
           "classifi", "effici", "suffici", "difficult", "offici", "office", "modifi"),
    "fl": ("flow", "flat", "flex", "influen", "reflect", "conflict", "fluid", "flag", "float",
           "fly", "inflat", "flood", "flight", "fluctu", "flourish", "affluen", "offline"),
}
_MIN_LIGATURE_HITS = 3
_MIN_LIGATURE_WORDS = 2
_MAX_RIVAL_SHARE = 0.25
# 不会是连字替身的字符类别：真正的字母、组合符、标点（引号、破折号）、空白与控制符。
_NOT_SUSPECT = frozenset({"Ll", "Lu", "Lt", "Lm", "Mn", "Mc", "Me", "Zs", "Zl", "Zp", "Cc", "Cf",
                          "Pd", "Pi", "Pf", "Po", "Ps", "Pe", "Pc"})
_SPACED_HYPHEN_RE = re.compile(r"(?P<left>[A-Za-z]{2,}) -\n(?P<right>[a-z]{2,})")
_WORD_RE = re.compile(r"[A-Za-z]{2,}")


def _suspects(text: str) -> set[str]:
    """紧贴小写英文字母的非字母符号（ª º ½ ¢ £ 等；西语的「nº」「Mª」随后因凑不出常见词而排除）。"""
    return {
        ch for ch in set(re.findall(r"[^\x00-\x7f](?=[a-z])", text))
        # ª º 的类别是 Lo，中日韩文字也是 Lo：后者的码位都在 0x2E80 以上
        if unicodedata.category(ch) not in _NOT_SUSPECT
        and (unicodedata.category(ch) != "Lo" or ord(ch) < 0x100)
    }


def _ligature_for(char: str, text: str) -> str | None:
    """按整篇用法给一个可疑符号选连字：换上后命中的常见词最多、种类够、且远多于第二名。"""
    words = Counter(w.lower() for w in re.findall(rf"[A-Za-z]*{re.escape(char)}[A-Za-z]+", text))
    hits: dict[str, tuple[int, int]] = {}
    for ligature, known in _LIGATURE_WORDS.items():
        found = Counter[str]()
        for word, count in words.items():
            candidate = word.replace(char, ligature)
            stem = next((k for k in known if k in candidate and ligature in k), None)
            if stem is not None:
                found[stem] += count
        hits[ligature] = (sum(found.values()), len(found))
    ranked = sorted(hits, key=lambda lig: hits[lig], reverse=True)
    total, kinds = hits[ranked[0]]
    if total < _MIN_LIGATURE_HITS or kinds < _MIN_LIGATURE_WORDS:
        return None
    if hits[ranked[1]][0] > _MAX_RIVAL_SHARE * total:
        return None
    return ranked[0]


def _repair_ligatures(pages: list[str]) -> list[str]:
    text = "\n".join(pages)
    for char in sorted(_suspects(text)):
        ligature = _ligature_for(char, text)
        if ligature is None:
            continue
        # 只换紧贴英文字母（或在行尾被连字符隔开）的；独立出现的「½」「£5」保持原样。
        mark = re.escape(char)
        pattern = re.compile(rf"(?<=[a-z]){mark}|{mark}(?=[a-z]| ?-\n[a-z])")
        pages = [pattern.sub(ligature, page) for page in pages]
    return pages


def _repair_spaced_hyphens(pages: list[str]) -> list[str]:
    """「pro -⏎cess」→「pro-⏎cess」，交给后面的断词修复接成一个词。

    只在接起来的词本篇别处出现过、或左半截本身不是本篇用过的词时才接；
    「the system -⏎which」这种当破折号用的保持原样。
    """
    if not any(" -\n" in page for page in pages):
        return pages
    vocabulary = {w.lower() for page in pages
                  for w in _WORD_RE.findall(_SPACED_HYPHEN_RE.sub(" ", page))}

    def join(match: re.Match[str]) -> str:
        left, right = match["left"], match["right"]
        if (left + right).lower() in vocabulary or left.lower() not in vocabulary:
            return f"{left}-\n{right}"
        return match[0]

    return [_SPACED_HYPHEN_RE.sub(join, page) for page in pages]


def repair_raw_pages(pages: list[str]) -> list[str]:
    """修复逐页原始文字；没有可疑字形时原样返回。幂等。"""
    return _repair_spaced_hyphens(_repair_ligatures(list(pages)))


__all__ = ["repair_raw_pages"]
