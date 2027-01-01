"""用论文自己的内容核对作者：文件名里的候选，或 PDF 自带的作者信息。

为什么存在：`作者 - 标题 (年份)` 与 `标题 - 副标题 (年份)` 写法完全一样，只看文件名分不出来，
猜错就会给引用编出一个不存在的作者。所以文件名只提出候选，至少有一条下面的证据才采信，
否则保持「未识别作者」：

- PDF 自带的作者信息里有这个名字；
- 版权行：前几页里的「© Mira Halden, 2004」。论文集每章首页各有一行版权，属于那一章的作者；
- 署名：前几页里标题之后单独成行的名字。标题要从行首开始：丛书目录里的「Tom Varnek, Platform
  Capitalism」旁边都是别的书的作者。这一段若曾紧挨着出现在标题前面，它就可能是主标题，
  署名不再作数，只看另外三条；
- 书目：姓在前的写法后面紧跟这个标题，「Halden, M. (2004) The Quiet Geometry of Rivers」，
  中间只能隔着合著者和年份，隔着别的书名就是另一条书目。

版权行和署名还要求它像人名：「Westhaven University」「Book Author」里有正文当普通词用的词
（university、book），除非论文别处把它写成「Green, E.」「E. Green」，否则不算。

刻意不用的证据：正文里出现过「Morvan, H.」。研究某人的书里到处都是那个人的名字，
《Henri Morvan: Key Ideas》并不是 Morvan 写的。

文件名里没有作者时改用 PDF 自带的作者信息（`confirm_pdf_author`）。它同样不能直接信：
常是制作者的电脑用户名（如 Usuario），分章 PDF 里则可能是整本书的编者。
所以第一位作者必须印在标题旁边或版权行里。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property

from engine.domain.filename_biblio import FilenameCandidate, parse_filename_candidate

# 比对标题时最多看前几个词：文件名常截短标题。少于两个词的标题（「Introduction」）认不出是哪一篇。
_TITLE_WORDS = 6
_MIN_TITLE_WORDS = 2
# 书名页、版权页、文章首页都在前几页里。
_FRONT_PAGES = 5
# 标题与署名之间可能隔着副标题、版次。
_BYLINE_LINES = 4
# 作者印在标题上方时紧挨着标题（中间至多一行系列名）。
_BYLINE_LINES_ABOVE = 2
# 书目里名字与标题之间隔着年份、合著者。
_CITATION_CHARS = 220

_WORD_RE = re.compile(r"[^\W\d_]+")
_METADATA_SPLIT_RE = re.compile(r"\s*(?:;|&|\band\b)\s*|,\s*(?=\S+\s+\S)", re.IGNORECASE)
_NAME_SPLIT_RE = re.compile(r"\s*(?:;|&|\band\b)\s*", re.IGNORECASE)
# 书目里名字与标题之间允许出现的：年份、合著者（「Doe, J.」「J. Doe」「and Jane Doe」）、et al.。
_INITIALS = r"(?:[^\W\d_a-z]\.[\s-]*)+"
_SURNAME = r"(?:[a-z]{2,3}\s+){0,2}[^\W\d_a-z][\w'’-]+(?:[\s-][^\W\d_a-z][\w'’-]+)?"
_CITATION_GAP_RE = re.compile(
    rf"(?:[\s.,;:&\"'“”‘’*_#]|\([^()]*\)|\d{{4}}[a-z]?\b|et\s+al\b|{_SURNAME},\s*{_INITIALS}"
    rf"|{_INITIALS}(?:{_SURNAME})?|(?:and|&)\s+(?:[^\W\d_a-z][\w.'’-]*\s*){{2,4}}|and\b)*"
)
_LINK_RE = re.compile(r"\S*(?:@|://|www\.)\S*")
# 以两到四个大写开头的词起头，后面到行尾或接合著者、角标：形状上像署名的行。
_NAME_SHAPE_RE = re.compile(
    r"(?:by\s+)?((?:[^\W\d_a-z][\w.'’-]*\s+){1,3}[^\W\d_a-z][\w'’-]+)(?=\s*(?:$|[,;&*†‡\d]|and\b))"
)
# 只有几个词的小写行是页眉（「zhu」），不能说明这个词是普通词。
_MIN_PROSE_WORDS = 5
# PDF 作者栏里混进的单位、邮箱、编者说明。
_NOT_A_NAME_RE = re.compile(r"[\d()\[\]:/@|_]|\bby\b", re.IGNORECASE)
_MAX_NAME_WORDS = 5


@dataclass(frozen=True)
class ConfirmedBiblio:
    """核对通过的书目：`creators` 用「姓, 名」写法，与 Zotero 一致。"""

    creators: tuple[str, ...]
    year: str
    title: str


class _Paper:
    """一篇论文的正文，和几条证据都要用到、每篇只算一次的东西。"""

    def __init__(self, pages: Sequence[str]) -> None:
        self.text = "\n".join(pages)
        self.front = [page for page in pages if page.strip()][:_FRONT_PAGES]

    @cached_property
    def common_words(self) -> frozenset[str]:
        """正文里以小写出现过的词；网址、邮箱和只有几个词的行（页眉）不算。"""
        lines = [line for line in _LINK_RE.sub(" ", self.text).split("\n")
                 if len(line.split()) >= _MIN_PROSE_WORDS]
        return frozenset(
            word for word in re.findall(r"[^\W\d_][\w'’-]*", "\n".join(lines)) if word.islower()
        )


def _words(text: str) -> list[str]:
    return [w.casefold() for w in _WORD_RE.findall(unicodedata.normalize("NFKC", text))]


def _spaced(name: str) -> str:
    return r"\s+".join(re.escape(part) for part in name.split())


def _find(haystack: Sequence[str], needle: Sequence[str]) -> int:
    for i in range(len(haystack) - len(needle) + 1):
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
            following = text[match.end():match.end() + _CITATION_CHARS]
            at = _find(_words(following), title)
            if at < 0:
                continue
            gap = following[:list(_WORD_RE.finditer(following))[at].start()]
            if _CITATION_GAP_RE.fullmatch(gap):
                return True
    return False


def _reads_as_name(name: str, paper: _Paper) -> bool:
    """名字里没有正文当普通词用的词；有的话（Ellen Green），论文别处得有
    「Green, E.」「E. Green」。
    """
    parts = name.split()
    if len(parts) < 2 or not name.isascii() and not any(ch.isupper() for ch in name):
        return True  # 中文名不分大小写，没有这种线索
    if not any(part.lower() in paper.common_words
               for part in parts if len(part.strip(".")) > 1 and not part.islower()):
        return True
    initial, last = re.escape(parts[0][0]), re.escape(parts[-1])
    return re.search(
        rf"\b{last},\s+{initial}\.|\b{initial}\.\s*(?:[^\W\d_a-z]\.\s*)*{last}\b", paper.text
    ) is not None


def _plain(line: str) -> str:
    return re.sub(r"[*_#`\\]", "", unicodedata.normalize("NFKC", line)).strip()


def _is_name_line(line: str, name: str) -> bool:
    """整行就是署名：名字后面到行尾，或接上角标、逗号、and（合著者）。以名字开头的句子不算。"""
    return re.match(
        rf"(?:by\s+)?{_spaced(name)}(?=\s*(?:$|[^\w\s.'’-]|\d|and\b))", _plain(line), re.IGNORECASE
    ) is not None


def _names_someone(line: str, paper: _Paper) -> bool:
    match = _NAME_SHAPE_RE.match(_plain(line))
    return match is not None and _reads_as_name(match.group(1), paper)


def _in_byline(
    names: Sequence[str], title: Sequence[str], paper: _Paper, *, above: bool = False
) -> bool:
    """标题之后几行内有 `names[0]` 单独成行；`above` 时标题上方紧挨着的也算。

    `names` 的其余各位是同一份名单里的合著者。

    标题下面第一个像人名的才是署名：再往下是单位、出版社，或者目录里下一本书的作者。
    标题从行首开始才算。上方的名字只在标题位于全页开头时算：丛书目录里标题上方是前一本书的作者。
    """
    for page in paper.front:
        lines = [line for line in page.split("\n") if _words(line)]
        words = [(word, idx) for idx, line in enumerate(lines) for word in _words(line)]
        plain = [word for word, _ in words]
        for start in range(len(plain) - len(title) + 1):
            if plain[start:start + len(title)] != title:
                continue
            first_line, end_line = words[start][1], words[start + len(title) - 1][1]
            if start and words[start - 1][1] == first_line:
                continue
            for line in lines[end_line + 1:end_line + 1 + _BYLINE_LINES]:
                if _is_name_line(line, names[0]):
                    return True
                if _names_someone(line, paper) and not any(
                    _is_name_line(line, fellow) for fellow in names[1:]
                ):
                    break
            if above and first_line <= _BYLINE_LINES and any(
                _is_name_line(line, names[0])
                for line in lines[max(0, first_line - _BYLINE_LINES_ABOVE):first_line]
            ):
                return True
    return False


def _is_main_title(segment: str, title: Sequence[str], front: Sequence[str]) -> bool:
    """这一段在前几页里紧接着标题出现过，如「Harbour Economies: Critical Perspectives」。"""
    return _find(_words("\n".join(front)), [*_words(segment), *title]) >= 0


def _is_author(name: str, candidate: FilenameCandidate, paper: _Paper, pdf_author: str) -> bool:
    if not _words(name) or any(ch.isdigit() for ch in name):
        return False  # 「04 - Chapter 4 …」的序号
    if _in_metadata(name, pdf_author):
        return True
    title = _words(candidate.title)[:_TITLE_WORDS]
    if len(title) >= _MIN_TITLE_WORDS and _cited_with_title(name, title, paper.text):
        return True
    if len(name.split()) == 1 and name.isascii():
        return False  # 只有一个拉丁词：正文里单独成行的词太多，不足为证
    if not _reads_as_name(name, paper):
        return False
    if _in_copyright_line(name, "\n".join(paper.front)):
        return True
    return (
        len(title) >= _MIN_TITLE_WORDS
        and not _is_main_title(candidate.authors, title, paper.front)
        and _in_byline([name, *_split_names(candidate.authors)], title, paper)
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


def confirm_pdf_author(
    pdf_author: str, titles: Sequence[str], pages: Sequence[str]
) -> tuple[str, ...] | None:
    """PDF 自带的作者信息，第一位作者经论文内容证实才返回「姓, 名」列表，否则返回 None。

    `titles` 是可能的标题（文件名、PDF 自带标题），用来找署名的位置，哪个对得上用哪个。
    只核对第一位：正文引用用的是他；书目里紧挨标题的往往是最后一位作者，所以不拿书目当证据。
    """
    names = [" ".join(name.split()) for name in _split_names(pdf_author)]
    if not names or any(
        not 2 <= len(name.split()) <= _MAX_NAME_WORDS or _NOT_A_NAME_RE.search(name)
        for name in names
    ):
        return None  # 单个词（用户名）、带单位或「Edited by」的，一律不用
    paper = _Paper(pages)
    confirmed = _reads_as_name(names[0], paper) and (
        _in_copyright_line(names[0], "\n".join(paper.front)) or any(
            len(title) >= _MIN_TITLE_WORDS and _in_byline(names, title, paper, above=True)
            for title in (_words(raw)[:_TITLE_WORDS] for raw in titles)
        )
    )
    return tuple(_surname_first(name, paper.text) for name in names) if confirmed else None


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
    paper = _Paper(pages)
    if not any(_is_author(name, candidate, paper, pdf_author) for name in names):
        return None
    return ConfirmedBiblio(
        creators=tuple(_surname_first(name, paper.text) for name in names),
        year=candidate.year,
        title=candidate.title,
    )


__all__ = ["ConfirmedBiblio", "confirm_filename_biblio", "confirm_pdf_author"]
