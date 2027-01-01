"""PDF → 干净 Markdown 清洗内核（managers 层，PyMuPDF C 层原生抽取）。

本模块把「PDF → clean.md + 页面字符偏移」收口为一处（P39 由 `pdf_dict_extractor` 接替
pymupdf4llm 抽原始页，再统一走 `clean_raw_pages` 跨页去噪、分段与脚注分离），保证：

  - clean.md **无可见页码/页分隔符**，页码只进 pages.json/DB。
  - 偏移不变量（见 PageSpan 契约）：pages.json 的字符偏移是**写盘归一化（统一 LF）后**
    clean.md 的 Python str 偏移，可被下游 chunker 直接切片，杜绝 CRLF/局部偏移回推错误。

依赖方向：仅依赖 stdlib + `PyMuPDF`（懒加载，缺失时抛带安装指引的错误）。
"""
from __future__ import annotations

import importlib.metadata
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from engine.documents.artifact_cleaning import clean_page_structure
from engine.documents.figure_noise import mask_figure_text, strip_figure_noise
from engine.documents.footnote_linking import link_footnotes
from engine.documents.glyph_repair import repair_raw_pages
from engine.documents.marginal_noise import (
    access_stamp_indices,
    is_running_heading,
    publication_footer_indices,
    remove_inline_access_stamps,
)
from engine.documents.page_labels import infer_page_labels
from engine.documents.pdf_dict_extractor import PDF_LABELS_KEY, extract_pages_from_doc
from engine.documents.structural_protection import protected_line_mask
from engine.domain.figures import DocumentFigure
from engine.domain.footnotes import FootnoteBlock

if TYPE_CHECKING:
    from engine.documents.figure_detection import FigureScan

CONVERTER_NAME = "pymupdf"

# 页间拼接符：clean.md 中相邻页之间插入一个空行（属于「页区间」，保证字符全覆盖）。
_PAGE_JOINER = "\n\n"
_MIN_REPEATED_HEADER_PAGES = 3
_MARGINAL_LINE_WINDOW = 4
_PAGE_NUMBER_RE = re.compile(r"^\s*(?:\d{1,4}|page\s+\d{1,4}(?:\s+of\s+\d{1,4})?)\s*$", re.I)
# 页眉页脚里与标题文字同行的页码（首尾一个词，含数字；OCR 常把 1 读成 I / l / |，0 读成 O）。
_FOLIO_TOKEN = r"[0-9IlO|]*[0-9][0-9IlO|]*"
_EDGE_FOLIO_RE = re.compile(rf"^{_FOLIO_TOKEN}\s+(?P<a>.+)$|^(?P<b>.+?)\s+{_FOLIO_TOKEN}$")
# 带页码的页眉去掉页码后的词数范围（「2 Methods」这类编号标题不算）。
_MIN_FOLIO_HEADER_WORDS = 2
_MAX_FOLIO_HEADER_WORDS = 10
_FOLIO_KEY_PREFIX = "\x00folio:"
_STEPPED_HEAD_RES = (
    re.compile(r"^(?P<folio>\d{1,4}) (?P<rest>.+)$"),
    re.compile(r"^(?P<rest>.+) (?P<folio>\d{1,4})$"),
)
_HEAD_WORD_RE = re.compile(r"[^\W\d_]{4,}")
_PAGE_OF_RE = re.compile(r"\bPAGE \d{1,4}(?: OF \d{1,4})?\b")
_BLANK_PARAGRAPH_RE = re.compile(r"\n[ \t]*\n+")
_FALSE_PARAGRAPH_BREAK_RE = re.compile(
    r"(?P<left>[^\s。？！.!?:;])\n\n(?P<right>(?:[\"'“‘(\[])?[a-z])"
)
_CONTINUATION_START_RE = re.compile(r"^(?:[\"'“‘(\[])?[^\W_]", re.UNICODE)


@dataclass
class PageSpan:
    """clean.md 中某一页的字符区间（左闭右开，连续覆盖含页间拼接符）。

    契约：start/end 是写盘归一化（LF）后 clean.md 的 Python str 字符偏移；
    相邻页 end_i == start_{i+1}（连续半开区间），故任一字符都能映射回某一页。
    `page` 是 PDF 页序（从 1 起，阅读器跳转用）；`label` 是纸面上印的页码（引用用），推不出为空串。
    """

    page: int
    start: int
    end: int
    label: str = ""


@dataclass
class MarkdownArtifact:
    """一次 PDF 清洗的产物：干净 Markdown + 页面偏移 + PDF 文档级元数据。"""

    clean_markdown: str
    page_spans: list[PageSpan]
    pdf_metadata: dict[str, Any] = field(default_factory=dict)
    converter: str = CONVERTER_NAME
    converter_version: str = ""
    raw_pages: list[str] = field(default_factory=list)
    footnotes: list[FootnoteBlock] = field(default_factory=list)
    # 找图结果（仅 PDF）：图空位与没有文字层的扫描页页码。
    figures: list[DocumentFigure] = field(default_factory=list)
    scanned_pages: list[int] = field(default_factory=list)
    # 上述扫描页里已经做过 OCR 的（认不出字的空白页也算做过）；这些页的文字在 raw_pages 里。
    ocr_pages: list[int] = field(default_factory=list)
    # PDF 自带的页码标签，逐页对齐；OCR 补字后重新清洗时还要用。
    pdf_labels: list[str] = field(default_factory=list)


def installed_pymupdf_version() -> str:
    """返回实际安装的 PyMuPDF 版本。"""
    try:
        return importlib.metadata.version("PyMuPDF")
    except Exception:
        try:
            import pymupdf

            return str(getattr(pymupdf, "__version__", ""))
        except Exception:
            return ""


def _normalize_newlines(text: str) -> str:
    """统一换行为 LF（CRLF/CR → LF），保证字符偏移稳定可复现。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _normalize_marginal_line(line: str) -> str:
    """把候选页眉页脚行归一化，供跨页重复检测。"""
    line = re.sub(r"[*_`#>\[\](){}]", "", line)
    line = re.sub(r"\s+", " ", line).strip()
    return line.upper()


def _folio_key(normalized: str) -> str | None:
    """边缘行带页码时返回去掉页码后的比较键：同一页眉在每页的页码不同，逐字比较认不出来。

    页眉是短标签：以句末标点结尾、或超过 `_MAX_FOLIO_HEADER_WORDS` 个词的是正文句子
    （「…in part 1.」），不算。
    """
    if normalized.rstrip().endswith((".", "!", "?", "。", "！", "？")):
        return None
    # OCR 常在页码旁留下零星标点（「‘17」「118 |」），比较前一律当空格。
    plain = re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", normalized)).strip()
    rest, page_marks = _PAGE_OF_RE.subn(" ", plain)
    if page_marks:  # 「Sandvik et al. Tidal Care (2019) 23:98 Page 5 of 74」
        rest = re.sub(r"\s+", " ", rest).strip()
    else:
        match = _EDGE_FOLIO_RE.match(plain)
        if match is None:
            return None
        rest = (match.group("a") or match.group("b") or "").strip()
    words = len(re.findall(r"[^\W\d_]{2,}", rest))
    if not _MIN_FOLIO_HEADER_WORDS <= words <= _MAX_FOLIO_HEADER_WORDS:
        return None
    return _FOLIO_KEY_PREFIX + rest


def _stepped_heads(normalized: str) -> list[tuple[int, str]]:
    """首或尾是页码的行 → `(页码, 比较键)`，供「页码与页序同步」判据用。

    `_folio_key` 要求页眉至少两个词，漏掉「2 Introduction」「10 Chapter 1」
    「1966 Pelagica (2022) 65:1925–1966」。这类光凭重复认不准，调用方另外要求页码每翻一页加一，
    且只在书页的同一面（隔页）出现。
    """
    if normalized.rstrip().endswith((".", "!", "?", "。", "！", "？")):
        return []
    plain = re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", normalized)).strip()
    if len(plain.split()) > _MAX_FOLIO_HEADER_WORDS or not _HEAD_WORD_RE.search(plain):
        return []
    return [(int(match["folio"]), f"{_FOLIO_KEY_PREFIX}step:{match['rest']}")
            for match in (pattern.match(plain) for pattern in _STEPPED_HEAD_RES) if match]


def _is_repeated_marginal(line: str, repeated_headers: set[str]) -> bool:
    normalized = _normalize_marginal_line(line)
    if normalized in repeated_headers:
        return True
    if any(key in repeated_headers for _, key in _stepped_heads(normalized)):
        return True
    key = _folio_key(normalized)
    return key is not None and key in repeated_headers


def _marginal_line_indices(lines: list[str]) -> set[int]:
    nonempty = [idx for idx, line in enumerate(lines) if line.strip()]
    return set(nonempty[:_MARGINAL_LINE_WINDOW] + nonempty[-_MARGINAL_LINE_WINDOW:])


def _detect_repeated_marginal_headers(page_texts: list[str]) -> set[str]:
    """识别跨页重复的边缘文本（典型页眉 / 页脚），仅用于删除 marginal 行。

    逐字相同的行要在 ≥15% 的页上重复；带页码的行（「14 PATIENT SCENES」「RIVERS AND CULTURE 142」）
    去掉页码后比较，页码本身就是页眉的证据，所以 ≥3 页即可——书的章页眉只在本章出现，到不了全书 15%。
    """
    counts: dict[str, set[int]] = {}
    folio_counts: dict[str, set[int]] = {}
    # (比较键, 页码 - 页序) → 页；页码与页序同步的才是页眉
    in_step: dict[tuple[str, int], set[int]] = {}
    for page_idx, text in enumerate(page_texts):
        lines = text.split("\n")
        for line_idx in _marginal_line_indices(lines):
            raw = lines[line_idx].strip()
            if not raw or _PAGE_NUMBER_RE.match(raw):
                continue
            normalized = _normalize_marginal_line(raw)
            if len(normalized) < 3:
                continue
            counts.setdefault(normalized, set()).add(page_idx)
            key = _folio_key(normalized)
            if key is not None:
                folio_counts.setdefault(key, set()).add(page_idx)
            for folio, stepped in _stepped_heads(normalized):
                in_step.setdefault((stepped, folio - page_idx), set()).add(page_idx)

    if len(page_texts) < _MIN_REPEATED_HEADER_PAGES:
        return set()
    min_pages = max(_MIN_REPEATED_HEADER_PAGES, int(len(page_texts) * 0.15))
    repeated = {line for line, pages in counts.items() if len(pages) >= min_pages}
    repeated.update(
        key for key, pages in folio_counts.items() if len(pages) >= _MIN_REPEATED_HEADER_PAGES
    )
    repeated.update(
        key for (key, _), pages in in_step.items()
        if len(pages) >= _MIN_REPEATED_HEADER_PAGES and len({page % 2 for page in pages}) == 1
    )
    return repeated


def _remove_marginal_noise(
    text: str, repeated_headers: set[str], *, preserve_offsets: bool = False,
) -> str:
    lines = text.split("\n")
    marginal_indices = _marginal_line_indices(lines)
    protected = protected_line_mask(text)
    nonempty = [idx for idx, line in enumerate(lines) if line.strip()]
    edges = set(nonempty[:1] + nonempty[-1:])
    publication = publication_footer_indices(lines, marginal_indices)
    access_stamps = access_stamp_indices(lines)
    cleaned: list[str] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        running = (
            _is_repeated_marginal(stripped, repeated_headers)
            and is_running_heading(line, idx, edges)
        )
        if protected[idx] and not running:
            cleaned.append(line)
            continue
        if running or idx in publication or idx in access_stamps:
            cleaned.append(" " * len(line) if preserve_offsets else "")
            continue
        if idx in marginal_indices and _PAGE_NUMBER_RE.match(stripped):
            cleaned.append(" " * len(line) if preserve_offsets else "")
            continue
        if (idx in marginal_indices
                and not re.match(r"^(?:#{1,6}\s|§\s*\d|(?:Chapter|Part)\s+)", stripped, re.I)
                and _is_repeated_marginal(stripped, repeated_headers)):
            cleaned.append(" " * len(line) if preserve_offsets else "")
            continue
        cleaned.append(remove_inline_access_stamps(line, preserve_offsets=preserve_offsets))

    # 水印可能插进同一句的两个视觉行之间。若前文无终止标点且后文仍像正文续行，把水印及
    # 周围空行占据的换行符替换为空格：既消除假段落边界，preserve_offsets 模式下又不改变
    # 任一后续字符的位置。真正位于两个完整段落之间的水印不会触发此桥接。
    separators = ["\n"] * max(0, len(lines) - 1)
    effective_access = sorted(idx for idx in access_stamps if not protected[idx])
    groups: list[tuple[int, int]] = []
    for idx in effective_access:
        if groups and idx == groups[-1][1] + 1:
            groups[-1] = (groups[-1][0], idx)
        else:
            groups.append((idx, idx))
    for start, end in groups:
        left = next((i for i in range(start - 1, -1, -1) if lines[i].strip()), None)
        right = next((i for i in range(end + 1, len(lines)) if lines[i].strip()), None)
        if left is None or right is None or protected[left] or protected[right]:
            continue
        if (
            lines[left].rstrip()[-1:] not in "。？！.!?:;"
            and _CONTINUATION_START_RE.match(lines[right].lstrip())
        ):
            for separator_idx in range(left, right):
                separators[separator_idx] = " "

    return "".join(
        line + (separators[idx] if idx < len(separators) else "")
        for idx, line in enumerate(cleaned)
    )


def _repair_wrapped_text(text: str) -> str:
    """修复 PDF 抽取常见的行内断词与单换行换行符。"""
    # ASCII hyphen at EOL is usually layout hyphenation: opera-\ntions -> operations.
    text = re.sub(r"(?<=\w)-\n(?=\w)", "", text)
    # ASCII hyphen + soft hyphen means the hyphen itself is semantic: co-­\ntidal -> co-tidal.
    text = re.sub(r"(?<=\w)-\u00ad\n(?=\w)", "-", text)
    text = re.sub(r"(?<=\w)\u00ad\n(?=\w)", "", text)
    # 单换行多来自版面换行；空行仍作为段落边界。
    paragraphs = re.split(r"(\n[ \t]*\n+)", text)
    repaired: list[str] = []
    for part in paragraphs:
        if not part:
            continue
        if _BLANK_PARAGRAPH_RE.fullmatch(part):
            repaired.append("\n\n")
            continue
        lines = [line.strip() for line in part.split("\n")]
        joined = " ".join(line for line in lines if line)
        joined = re.sub(r"[ \t]+", " ", joined).strip()
        if joined:
            repaired.append(joined)
    text = "".join(repaired)
    previous = None
    while previous != text:
        previous = text
        text = _FALSE_PARAGRAPH_BREAK_RE.sub(r"\g<left> \g<right>", text)
    return text


def post_clean_markdown_pages(page_texts: list[str]) -> list[str]:
    """对逐页 Markdown 做确定性清洗，返回仍按页对齐的 clean text 列表。"""
    normalized = [_normalize_newlines(text).strip("\n") for text in page_texts]
    repeated_headers = _detect_repeated_marginal_headers(normalized)
    cleaned = []
    for text in normalized:
        text = _remove_marginal_noise(text, repeated_headers)
        text = _repair_wrapped_text(text)
        cleaned.append(text.strip("\n"))
    return cleaned


def _page_joiner(left: str, right: str) -> str:
    left = left.rstrip()
    right = right.lstrip()
    if (
        left
        and right
        and left[-1] not in "。？！.!?:;"
        and _CONTINUATION_START_RE.match(right)
        and not protected_line_mask(left)[-1]
        and not protected_line_mask(right)[0]
    ):
        return " "
    return _PAGE_JOINER


def join_cleaned_markdown_pages(
    page_texts: list[str], page_numbers: list[int] | None = None
) -> tuple[str, list[PageSpan]]:
    """拼接已清洗页面，并在跨页续句时避免插入伪段落空行。"""
    page_numbers = page_numbers or list(range(1, len(page_texts) + 1))
    parts: list[str] = []
    spans: list[PageSpan] = []
    cursor = 0
    total = len(page_texts)

    for idx, text in enumerate(page_texts):
        start = cursor
        parts.append(text)
        cursor += len(text)
        if idx < total - 1:
            joiner = _page_joiner(text, page_texts[idx + 1])
            parts.append(joiner)
            cursor += len(joiner)
        spans.append(PageSpan(page=page_numbers[idx], start=start, end=cursor))

    return "".join(parts), spans


def clean_raw_pages(
    page_numbers: list[int], raw_page_texts: list[str], pdf_labels: Sequence[str] = ()
) -> tuple[str, list[PageSpan], list[FootnoteBlock]]:
    """逐页原始 Markdown → clean.md + 页区间（含印刷页码）+ 脚注。

    抽取与「从 provenance 原始页重洗」共用同一条路径，保证两者结果一致。
    图表污染（L1）先以等长空格抹掉，脚注的原始页偏移因此不受影响。
    """
    cleaned_pages: list[str] = []
    footnotes: list[FootnoteBlock] = []
    repeated = _detect_repeated_marginal_headers(raw_page_texts)
    for page_no, raw in zip(page_numbers, raw_page_texts):
        stripped = strip_figure_noise(raw, preserve_offsets=True)
        masked = _remove_marginal_noise(stripped, repeated, preserve_offsets=True)
        body, notes = clean_page_structure(masked, page=page_no)
        cleaned_pages.append(body)
        footnotes.extend(notes)
    repeated = _detect_repeated_marginal_headers(cleaned_pages)
    cleaned_pages = [_remove_marginal_noise(text, repeated) for text in cleaned_pages]
    footnotes = [
        note for page_no, body in zip(page_numbers, cleaned_pages)
        for note in link_footnotes(body, [n for n in footnotes if n.page == page_no])
    ]
    clean_markdown, spans = join_cleaned_markdown_pages(cleaned_pages, page_numbers)
    # 印刷页码要看清洗前的原文：页眉页脚在上面已经删掉了。
    labels = infer_page_labels(page_numbers, raw_page_texts, pdf_labels)
    for span, label in zip(spans, labels):
        span.label = label
    return clean_markdown, spans, footnotes


def _import_pymupdf() -> Any:
    try:
        import pymupdf
    except ImportError as exc:  # 缺依赖：给出安装指引（沿用可选依赖懒加载范式）。
        raise RuntimeError(
            "PDF cleaning needs PyMuPDF; install it with: pip install 'PyMuPDF>=1.24,<2.0'"
        ) from exc
    return pymupdf


def extract_pdf_raw_pages(
    pdf_path: str,
    *,
    figure_scan: FigureScan | None = None,
    pages: Sequence[int] | None = None,
    hdr_info: dict[int, str] | None = None,
) -> tuple[list[int], list[str], dict[str, Any]]:
    """抽取整篇或指定页码子集的原始页 Markdown、页码列表与 PDF 元数据。"""
    pymupdf = _import_pymupdf()
    with pymupdf.open(str(pdf_path)) as doc:
        if figure_scan is not None and (figure_scan.figures or figure_scan.masked_lines):
            mask_figure_text(doc, figure_scan)
        page_numbers, raw_page_texts, pdf_metadata = extract_pages_from_doc(
            doc,
            pages=pages,
            hdr_info=hdr_info,
            precomputed_tables=figure_scan.tables if figure_scan is not None else None,
            table_checked_pages=(
                figure_scan.table_checked_pages if figure_scan is not None else None
            ),
        )
    return (
        page_numbers,
        [_normalize_newlines(text) for text in raw_page_texts],
        pdf_metadata,
    )


def build_pdf_artifact(
    page_numbers: list[int],
    raw_page_texts: list[str],
    pdf_metadata: dict[str, Any],
    *,
    figures: list[DocumentFigure] | None = None,
    scanned_pages: list[int] | None = None,
) -> MarkdownArtifact:
    """把逐页原始 Markdown 汇总清洗为完整制品（跨页页眉页脚、段落拼接、脚注与偏移）。"""
    raw_page_texts = repair_raw_pages(raw_page_texts)
    pdf_metadata = dict(pdf_metadata)
    pdf_labels = list(pdf_metadata.pop(PDF_LABELS_KEY, ()))
    clean_markdown, spans, footnotes = clean_raw_pages(page_numbers, raw_page_texts, pdf_labels)
    return MarkdownArtifact(
        clean_markdown=clean_markdown,
        page_spans=spans,
        pdf_metadata=pdf_metadata,
        converter=CONVERTER_NAME,
        converter_version=installed_pymupdf_version(),
        raw_pages=raw_page_texts,
        footnotes=footnotes,
        figures=list(figures) if figures is not None else [],
        scanned_pages=list(scanned_pages) if scanned_pages is not None else [],
        pdf_labels=pdf_labels,
    )


def with_ocr_pages(artifact: MarkdownArtifact, ocr_text: Mapping[int, str]) -> MarkdownArtifact:
    """把扫描页的 OCR 文字填进制品并重新清洗；没有扫描页或没有识别结果时原样返回。

    只填 `scanned_pages` 里的页：有文字层的页永远用 PDF 自己的文字。
    """
    done = [page for page in artifact.scanned_pages if page in ocr_text]
    if not done:
        return artifact
    page_numbers = [span.page for span in artifact.page_spans]
    filled = set(done)
    raw_pages = [
        ocr_text[page] if page in filled else raw
        for page, raw in zip(page_numbers, artifact.raw_pages)
    ]
    merged = build_pdf_artifact(
        page_numbers,
        raw_pages,
        {**artifact.pdf_metadata, PDF_LABELS_KEY: artifact.pdf_labels},
        figures=artifact.figures,
        scanned_pages=artifact.scanned_pages,
    )
    merged.ocr_pages = done
    return merged


def extract_pdf_markdown(
    pdf_path: str, *, figure_scan: FigureScan | None = None
) -> MarkdownArtifact:
    """把 PDF 转为干净 Markdown 并记录每页字符区间。

    用 `page_chunks=True` 拿到逐页 Markdown，按确定规则（去首尾空行 + 单空行拼接）拼装成 clean.md，
    同时记录每页 [start,end) 连续区间。给了 figure_scan 时，先在内存副本上删掉图内文字与图里的
    矢量线条（L2），原 PDF 不改。失败/缺依赖抛带指引的 RuntimeError。
    """
    page_numbers, raw_page_texts, pdf_metadata = extract_pdf_raw_pages(
        pdf_path, figure_scan=figure_scan
    )
    return build_pdf_artifact(page_numbers, raw_page_texts, pdf_metadata)


def build_single_page_artifact(text: str) -> MarkdownArtifact:
    """把纯文本（txt/md 上传）包装为单页制品：clean.md 即原文，整篇视作第 1 页。

    txt/md 无 PDF 结构，直接作为 clean.md（仅归一化换行），便于与 PDF 路径统一下游处理。
    """
    clean = _normalize_newlines(text)
    return MarkdownArtifact(
        clean_markdown=clean,
        page_spans=[PageSpan(page=1, start=0, end=len(clean), label="1")],
        pdf_metadata={},
        converter="plaintext",
        converter_version="",
    )


__all__ = [
    "CONVERTER_NAME",
    "PageSpan",
    "MarkdownArtifact",
    "installed_pymupdf_version",
    "post_clean_markdown_pages",
    "join_cleaned_markdown_pages",
    "clean_raw_pages",
    "extract_pdf_raw_pages",
    "build_pdf_artifact",
    "with_ocr_pages",
    "extract_pdf_markdown",
    "build_single_page_artifact",
]
