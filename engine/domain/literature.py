"""文献检索的共用数据与纯函数：检索计划、书目记录、跨库合并（domain 层·零 IO）。

为何存在：各文献库的查询语法差别很大（有的支持布尔与短语，有的把空格当「或」，有的只适合查引文），
让模型直接写查询就只能写出对谁都不合适的一串词。所以模型只给 `SearchPlan`（几组概念，组内是同义
写法），由每个来源的工具文件把它编译成自己的查询；各库返回的 `Record` 在这里去重、合并、排序。
本文件不认识任何具体来源：名次列表的权重由来源自己给出（`Ranking.weight`）。
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.domain.paper_import import doi_key

MAX_CONCEPTS = 3
# 每组最多几个同义写法（再多会撞上布尔操作符的限速，且多半是离题的词）。
MAX_TERMS = 4
MAX_AUTHORS = 3
# 这么多个词以内按短语匹配；更长的说法很少原样出现，改成「每个词都要有」。
PHRASE_WORDS = 3

KIND_REVIEW = "review"
KIND_BOOK = "book"
KINDS = (KIND_REVIEW, KIND_BOOK)

PLAN_EXAMPLE = '{"concepts": [["algorithm aversion", "algorithmic advice"], ["trust"]]}'

# 名次换分数时的平滑项：越小越偏向各库的头几名；一组概念都没提到的文献分数打对折
# （都在 4 题 24 篇的调参集上定，2027-01-01：前 20 条命中 16 篇，不打折 15、打到 0.25 为 14）。
_RANK_SMOOTHING = 20
_OFF_TOPIC = 0.5
# 短标题（Introduction、Online Communities）不能只凭标题相同就当同一篇，还要年份相同。
_DISTINCT_TITLE_CHARS = 25
_PREPRINT_TYPES = frozenset({"preprint", "posted-content"})
_ARXIV_DOI = "10.48550/arxiv."
# 合并同一篇的几条记录时，可以从别的记录补进来的字段；作者、年份、出处只用主记录的，不拼凑。
_FILLABLE = ("DOI", "arXiv", "ISBN", "URL", "Open-access PDF", "Cited by", "Retracted", "Abstract")

_SYNTAX_RE = re.compile(r'["“”()\[\]{}:*?~|+\\]')
_SPLIT_RE = re.compile(r"\s*\|\s*|\s+OR\s+")
_WORD_RE = re.compile(r"\w+")


# ── 检索计划 ────────────────────────────────────────────────


@dataclass(frozen=True)
class SearchPlan:
    """concepts：组间是「且」，组内是「或」，最具体的一组在最前。title 用于找已知的某一篇。"""

    concepts: tuple[tuple[str, ...], ...] = ()
    title: str = ""
    authors: tuple[str, ...] = ()
    year_from: int | None = None
    year_to: int | None = None
    kind: str = ""

    def relaxed(self) -> SearchPlan | None:
        """结果太少时放宽：去掉最后一组概念；只剩一组时不再放宽（返回 None）。"""
        if len(self.concepts) < 2:
            return None
        return SearchPlan(self.concepts[:-1], self.title, self.authors,
                          self.year_from, self.year_to, self.kind)


def parse_plan(arguments: Mapping[str, Any]) -> SearchPlan:
    """工具参数 → 检索计划。写法宽松（一组可以写成 "a | b"），内容为空时抛 ValueError。"""
    raw = arguments.get("concepts")
    groups = []
    for item in [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []:
        terms = _terms(item)
        if terms:
            groups.append(terms)
    plan = SearchPlan(
        concepts=tuple(groups[:MAX_CONCEPTS]),
        title=_clean(arguments.get("title")),
        authors=_terms(arguments.get("authors"))[:MAX_AUTHORS],
        year_from=_year(arguments.get("year_from")),
        year_to=_year(arguments.get("year_to")),
        kind=str(arguments.get("kind") or "").strip().lower(),
    )
    if not (plan.concepts or plan.title or plan.authors):
        raise ValueError(f"concepts, title or authors is required, for example {PLAN_EXAMPLE}")
    if plan.kind not in KINDS:
        return SearchPlan(plan.concepts, plan.title, plan.authors, plan.year_from, plan.year_to)
    return plan


def _terms(value: object) -> tuple[str, ...]:
    parts = value if isinstance(value, list) else [value]
    out: dict[str, str] = {}
    for part in parts:
        for piece in _SPLIT_RE.split(str(part or "")):
            term = _clean(piece)
            if term:
                out.setdefault(term.casefold(), term)
    return tuple(list(out.values())[:MAX_TERMS])


def _clean(value: object) -> str:
    """去掉各库的查询语法字符，免得模型写的引号、括号改变查询结构。"""
    return " ".join(_SYNTAX_RE.sub(" ", str(value or "")).split())


def _year(value: object) -> int | None:
    text = str(value or "").strip()[:4]
    return int(text) if len(text) == 4 and text.isdigit() else None


def words_of(term: str) -> list[str]:
    return _WORD_RE.findall(term)


def is_phrase(term: str) -> bool:
    return len(words_of(term)) <= PHRASE_WORDS


# ── 书目记录 ────────────────────────────────────────────────


@dataclass
class Record:
    """一条书目。fields 是「标签 → 值」（标签即交给模型的写法，如 Title / Authors / DOI）；
    key 与 refs 是来源自己的编号与它引用的文献编号，只有同一来源看得懂。"""

    fields: dict[str, Any]
    key: str = ""
    refs: tuple[str, ...] = ()

    def text(self, label: str) -> str:
        value = self.fields.get(label)
        if isinstance(value, (list, tuple)):
            return "; ".join(str(v) for v in value if str(v).strip())
        return str(value or "")


@dataclass(frozen=True)
class PdfCopy:
    """published：出版社的正式版。只有它的印刷页码能写进引用，作者稿与预印本的页码对不上。"""

    url: str
    published: bool = False


@dataclass(frozen=True)
class Copies:
    """一篇文献的完整摘要与公开可读的 PDF（最该先试的在前）。"""

    abstract: str = ""
    pdfs: tuple[PdfCopy, ...] = ()


@dataclass
class Ranking:
    """一个来源的一份名次列表；weight 由来源按自己的特性给出（1 为普通相关度排序）。"""

    records: list[Record]
    weight: float = 1.0


@dataclass
class Merged:
    """合并后的一篇：found_in 是找到它的来源名（按先后）。"""

    record: Record
    score: float = 0.0
    found_in: list[str] = field(default_factory=list)


def title_key(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text or "").casefold()
    return " ".join(_WORD_RE.findall(folded))


def identity_keys(record: Record) -> list[str]:
    """同一篇文献的比对键：DOI、arXiv 编号（不计版本）、标题（短标题要连年份）。"""
    keys = []
    doi = doi_key(record.text("DOI"))
    arxiv = record.text("arXiv").casefold()
    if doi.startswith(_ARXIV_DOI):
        arxiv = arxiv or doi.removeprefix(_ARXIV_DOI)
    elif doi:
        keys.append(f"doi:{doi}")
    if arxiv:
        keys.append("arxiv:" + re.sub(r"v\d+$", "", arxiv))
    title = title_key(record.text("Title"))
    if len(title) >= _DISTINCT_TITLE_CHARS:
        keys.append(f"title:{title}")
    elif title:
        keys.append(f"title:{title}|{record.text('Year')}")
    return keys


def coverage(plan: SearchPlan, record: Record) -> float:
    """标题与摘要提到了几组概念（0 到 1）。按词干前缀比，affect 能对上 affective。"""
    if not plan.concepts:
        return 1.0
    words = title_key(f"{record.text('Title')} {record.text('Abstract')}").split()
    hit = sum(1 for group in plan.concepts if any(_mentions(words, term) for term in group))
    return hit / len(plan.concepts)


def _mentions(words: Sequence[str], term: str) -> bool:
    stems = [w[:-1] if len(w) > 4 and w.endswith("s") else w for w in title_key(term).split()]
    return bool(stems) and all(any(w.startswith(s) for w in words) for s in stems)


def merge(plan: SearchPlan, rankings: Iterable[tuple[str, Ranking]]) -> list[Merged]:
    """(来源名, 名次列表) → 去重后按分数排序的文献。

    分数 = 各列表的 weight / (平滑项 + 名次) 之和，再按提到几组概念打折：被一起引用的通用名著
    （与主题无关的大模型论文之类）不会因为人人都引就排到前面。按题目找某一篇时，题目对得上的
    一律在最前。"""
    entries: list[Merged] = []
    owner: dict[str, Merged] = {}
    for source, ranking in rankings:
        for place, record in enumerate(ranking.records):
            keys = identity_keys(record)
            if not keys:
                continue
            entry = next((owner[k] for k in keys if k in owner), None)
            if entry is None:
                entry = Merged(record)
                entries.append(entry)
            else:
                entry.record = _combine(entry.record, record)
            for key in keys:
                owner.setdefault(key, entry)
            entry.score += ranking.weight / (_RANK_SMOOTHING + place)
            if source not in entry.found_in:
                entry.found_in.append(source)
    for entry in entries:
        entry.score *= _OFF_TOPIC + (1 - _OFF_TOPIC) * coverage(plan, entry.record)
    wanted = title_key(plan.title)
    return sorted(entries, key=lambda e: (
        not (wanted and title_key(e.record.text("Title")).startswith(wanted)), -e.score))


def _combine(a: Record, b: Record) -> Record:
    """同一篇的两条记录：正式发表的那条作主记录，缺的字段从另一条补（只补 `_FILLABLE`）。"""
    main, other = (b, a) if _is_preprint(a) and not _is_preprint(b) else (a, b)
    fields = dict(main.fields)
    for label in _FILLABLE:
        if not main.text(label) and other.text(label):
            fields[label] = other.fields[label]
    return Record(fields, main.key or other.key, main.refs or other.refs)


def _is_preprint(record: Record) -> bool:
    doi = doi_key(record.text("DOI"))
    return (record.text("Type").casefold() in _PREPRINT_TYPES or doi.startswith(_ARXIV_DOI)
            or not (doi or record.text("ISBN") or record.text("Venue")))


__all__ = [
    "KINDS",
    "KIND_BOOK",
    "KIND_REVIEW",
    "MAX_CONCEPTS",
    "MAX_TERMS",
    "Copies",
    "Merged",
    "PdfCopy",
    "Ranking",
    "Record",
    "SearchPlan",
    "coverage",
    "identity_keys",
    "is_phrase",
    "merge",
    "parse_plan",
    "title_key",
    "words_of",
]
