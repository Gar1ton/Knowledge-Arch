"""用论文自己的内容核对「文件名里的这一段是不是作者」。

为什么存在：`作者 - 标题 (年份)` 与 `标题 - 副标题 (年份)` 写法完全一样，只看文件名分不出来，
猜错就会给引用编出一个不存在的作者。所以文件名只提出候选，至少有一条下面的证据才采信，
否则保持「未识别作者」：

- PDF 自带的作者信息里有这个名字；
- 版权行：「© Mira Halden, 2004」；
- 署名：前几页里标题之后单独成行的名字。这一段若曾紧挨着出现在标题前面，它就可能是主标题，
  署名不再作数，只看另外三条；
- 书目：姓在前的写法后面紧跟这个标题，「Halden, M. (2004) The Quiet Geometry of Rivers」。

刻意不用的证据：正文里出现过「Morvan, H.」。研究某人的书里到处都是那个人的名字，
《Henri Morvan: Key Ideas》并不是 Morvan 写的。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from engine.domain.filename_biblio import FilenameCandidate, parse_filename_candidate

# 比对标题时最多看前几个词：文件名常截短标题。少于两个词的标题（「Introduction」）认不出是哪一篇。
_TITLE_WORDS = 6
_MIN_TITLE_WORDS = 2
# 书名页、版权页、文章首页都在前几页里。
_FRONT_PAGES = 5
# 标题与署名之间可能隔着副标题、版次。
_BYLINE_LINES = 4
# 书目里名字与标题之间隔着年份、合著者。
_CITATION_CHARS = 220
_CITATION_GAP_WORDS = 14

_WORD_RE = re.compile(r"[^\W\d_]+")
_METADATA_SPLIT_RE = re.compile(r"\s*(?:;|&|\band\b)\s*|,\s*(?=\S+\s+\S)", re.IGNORECASE)
_NAME_SPLIT_RE = re.compile(r"\s*(?:;|&|\band\b)\s*", re.IGNORECASE)


@dataclass(frozen=True)
class ConfirmedBiblio:
    """核对通过的书目：`creators` 用「姓, 名」写法，与 Zotero 一致。"""

    creators: tuple[str, ...]
    year: str
    title: str


def _words(text: str) -> list[str]:
    return [w.casefold() for w in _WORD_RE.findall(unicodedata.normalize("NFKC", text))]


def _spaced(name: str) -> str:
    return r"\s+".join(re.escape(part) for part in name.split())


def _find(haystack: Sequence[str], needle: Sequence[str], limit: int | None = None) -> int:
    last = len(haystack) - len(needle)
    for i in range(min(last, limit if limit is not None else last) + 1):
        if haystack[i:i + len(needle)] == needle:
            return i
    return -1


def _in_metadata(name: str, pdf_author: str) -> bool:
    """PDF 作者信息里有同样的名字；「姓 名」「姓, 名」都认。只给了姓的，与某位作者的姓相同即可。"""
    wanted = _words(name)
    for part in [pdf_author, *_METADATA_SPLIT_RE.split(pdf_author)]:
        words = _words(part)
        if not words or len(words) > 6:
            continue
        if words == wanted or words == wanted[-1:] + wanted[:-1]:
            return True
        if len(wanted) == 1 and wanted[0] in (words[-1], words[0] if "," in part else ""):
            return True
    return False


def _in_copyright_line(name: str, text: str) -> bool:
    """「© 2004 Mira Halden」：名字必须紧跟在版权标记后，且到此为止。

    「© Media Ecology Association」不能证明「Media Ecology」是作者。
    """
    pattern = (
        r"(?:©|\(c\)|\bcopyright\b)(?:[\s,©]|\(c\)|\bcopyright\b|\bby\b|\d{4})*"
        + _spaced(name) + r"(?=[ \t]*(?:$|[,.;&]|\d{4}|and\b))"
    )
    return re.search(pattern, text, re.IGNORECASE | re.MULTILINE) is not None


def _cited_with_title(name: str, title: Sequence[str], text: str) -> bool:
    """「Halden, M.」后面不远处就是这个标题。只给了姓的，收任意首字母。

    必须是缩写形式：「Salt, Rope and Timber」这种带逗号的标题，全拼写法会和「姓, 名」混在一起。
    """
    parts = name.split()
    splits = [("", name)] if len(parts) == 1 else [
        (parts[0], " ".join(parts[k:])) for k in range(1, len(parts))
    ]
    for first, last in splits:
        given = rf"{re.escape(first[0])}\." if first else r"[^\W\d_]\."
        for match in re.finditer(rf"\b{_spaced(last)},\s+{given}", text):
            following = _words(text[match.end():match.end() + _CITATION_CHARS])
            if _find(following, title, _CITATION_GAP_WORDS) >= 0:
                return True
    return False


def _is_name_line(line: str, name: str) -> bool:
    """整行就是署名：名字后面到行尾，或接上角标、逗号、and（合著者）。以名字开头的句子不算。"""
    plain = re.sub(r"[*_#`\\]", "", unicodedata.normalize("NFKC", line)).strip()
    return re.match(
        rf"(?:by\s+)?{_spaced(name)}(?=\s*(?:$|[^\w\s.'’-]|\d|and\b))", plain, re.IGNORECASE
    ) is not None


def _in_byline(name: str, title: Sequence[str], pages: Sequence[str]) -> bool:
    for page in pages:
        lines = [line for line in page.split("\n") if _words(line)]
        words = [(word, idx) for idx, line in enumerate(lines) for word in _words(line)]
        plain = [word for word, _ in words]
        for start in range(len(plain) - len(title) + 1):
            if plain[start:start + len(title)] != title:
                continue
            end_line = words[start + len(title) - 1][1]
            if any(_is_name_line(line, name)
                   for line in lines[end_line + 1:end_line + 1 + _BYLINE_LINES]):
                return True
    return False


def _is_main_title(segment: str, title: Sequence[str], front: Sequence[str]) -> bool:
    """这一段在前几页里紧接着标题出现过，如「Harbour Economies: Critical Perspectives」。"""
    return _find(_words("\n".join(front)), [*_words(segment), *title]) >= 0


def _is_author(
    name: str, candidate: FilenameCandidate, pages: Sequence[str], text: str, pdf_author: str
) -> bool:
    if not _words(name) or any(ch.isdigit() for ch in name):
        return False  # 「04 - Chapter 4 …」的序号
    if _in_metadata(name, pdf_author):
        return True
    title = _words(candidate.title)[:_TITLE_WORDS]
    if len(title) >= _MIN_TITLE_WORDS and _cited_with_title(name, title, text):
        return True
    if len(name.split()) == 1 and name.isascii():
        return False  # 只有一个拉丁词：正文里单独成行的词太多，不足为证
    if _in_copyright_line(name, text):
        return True
    front = [page for page in pages if page.strip()][:_FRONT_PAGES]
    return (
        len(title) >= _MIN_TITLE_WORDS
        and not _is_main_title(candidate.authors, title, front)
        and _in_byline(name, title, front)
    )


def _split_names(raw: str) -> list[str]:
    """文件名里的作者段 → 按「名 姓」顺序的名字列表。

    「Halden, Mira」是一个人，「Mira Halden, Jane Doe」是两个人：逗号两边都不止一个词才当作两个人。
    """
    names: list[str] = []
    for segment in _NAME_SPLIT_RE.split(raw):
        pieces = [piece.strip() for piece in segment.split(",") if piece.strip()]
        if len(pieces) == 2 and any(len(piece.split()) == 1 for piece in pieces):
            pieces = [f"{pieces[1]} {pieces[0]}"]
        names.extend(pieces)
    return names


def _surname_first(name: str, text: str) -> str:
    """「Mira Halden」→「Halden, Mira」。复姓从哪里断开先看正文里姓在前的写法，没有就取最后一个词
    及其前面的小写介词（van der Berg）。只有一个词的（只写了姓，或中文名）原样返回。"""
    parts = name.split()
    if len(parts) == 1:
        return name
    split = len(parts) - 1
    while split > 1 and parts[split - 1][:1].islower():
        split -= 1
    for k in range(1, len(parts)):
        first, last = " ".join(parts[:k]), " ".join(parts[k:])
        given = rf"(?:{_spaced(first)}\b|{re.escape(first[0])}\.)"
        if re.search(rf"(?<![\w-]){_spaced(last)},\s+{given}", text):
            split = k
            break
    return f"{' '.join(parts[split:])}, {' '.join(parts[:split])}"


def confirm_filename_biblio(
    filename: str, pages: Sequence[str], pdf_author: str = ""
) -> ConfirmedBiblio | None:
    """`作者 - 标题 (年份)` 形式的文件名，作者经论文内容证实才返回；格式不符或没有证据返回 None。

    作者段里只要有一位被证实，这一段就是作者名单，其余的人一并采信。
    """
    candidate = parse_filename_candidate(filename)
    if candidate is None:
        return None
    names = _split_names(candidate.authors)
    text = "\n".join(pages)
    if not any(_is_author(name, candidate, pages, text, pdf_author) for name in names):
        return None
    return ConfirmedBiblio(
        creators=tuple(_surname_first(name, text) for name in names),
        year=candidate.year,
        title=candidate.title,
    )


__all__ = ["ConfirmedBiblio", "confirm_filename_biblio"]
