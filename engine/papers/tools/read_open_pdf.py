"""读一篇文献的开放全文（adapters 层）：找到能下的副本、按页切段、挑出与问题最相关的几段。

为何存在：外部引用要能落到页，摘要只说结论。步骤：
1. 问各文献库这篇有哪些公开的 PDF（`LiteratureSource.copies`），出版社拒绝就换下一份；一律用本应用
   自己的名字请求，被拒绝就算了，不伪装浏览器；
2. 下载成临时文件（数据目录 cache/external/），读完就删，不在本机累积（用户 2027-01-01）；边下边写，
   不整份放进内存。异常退出留下的、以前版本攒下的，在下一次下载前清掉。只接受 `%PDF-` 开头的响应
   （不少「开放获取」链接其实是网页），并用题目核对是不是这一篇；
3. 挑段：BM25 在这一篇之内比较，不需要模型；配了 Rerank 时由它在 BM25 的前几十段里再排一次。

返回：完整摘要（位置 abstract）、各段正文（位置 page N）、最后一块「Reading notes」写明读的是哪份、
或为什么没读到。都读不到但有摘要时照样返回摘要，不算出错。
印刷页码只在读到出版社正式版时给（`Block.label`）：作者稿与预印本的页码和正式版对不上。
"""
from __future__ import annotations

import asyncio
import threading
import time
import urllib.request
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from engine.domain.literature import Copies, PdfCopy
from engine.domain.models import DocumentChunk
from engine.domain.passages import Passage, pick_passages, same_work, split_passages
from engine.domain.tool_calls import Block, ToolResult
from engine.domain.tool_specs import (
    DEFAULT_MAX_PDF_MB,
    DEFAULT_PASSAGES,
    MAX_PASSAGES,
    READ_OPEN_PDF_SPEC,
)
from engine.papers.tools.base import USER_AGENT, SourcePool, Tool, ToolEnv, ToolError

if TYPE_CHECKING:
    from engine.search.reranker.base import Reranker

ABSTRACT = "abstract"
_PDF_MAGIC = b"%PDF-"
_READ_BLOCK = 256 * 1024
_MAX_PAGES = 80
# 问副本最多等几秒；一篇从下载到读完最多几秒；最多试几份；每份连接最多等几秒（假设值）。
COPIES_SECONDS = 5.0
READ_SECONDS = 15.0
MAX_COPIES = 4
_COPY_SECONDS = 8.0
# 交给 Rerank 的候选段数。
_RERANK_POOL = 30
# 前几页用来核对题目（机构存本常加一页封面）。
_TITLE_PAGES = 3
# 临时文件最多留这么久（秒）：入库时要用到导入完成为止。
_LEFTOVER_SECONDS = 3600
# PyMuPDF 不支持多线程同时使用；几篇并行下载，解析一篇一篇来。
_PDF_LOCK = threading.Lock()


@dataclass(frozen=True)
class PdfText:
    """passages：切好的段落；labels：逐页的印刷页码（推不出为空串）；opening：前几页的文字。"""

    pages: int
    passages: list[Passage]
    labels: list[str]
    opening: str


class ReadOpenPdf(Tool):
    spec = READ_OPEN_PDF_SPEC

    def __init__(self, *, cache_dir: Path, reranker: Reranker | None = None,
                 pool: SourcePool | None = None, max_pdf_mb: int = DEFAULT_MAX_PDF_MB,
                 opener: Callable[..., Any] | None = None, timeout: float = 30.0) -> None:
        self._root = cache_dir
        self._reranker = reranker
        self._pool = pool
        self._max_bytes = max(1, int(max_pdf_mb)) * 1024 * 1024
        self._opener = opener or urllib.request.urlopen
        self._timeout = timeout

    @classmethod
    def from_settings(cls, values: Mapping[str, Any], env: ToolEnv) -> ReadOpenPdf:
        return cls(cache_dir=env.cache_dir, reranker=env.reranker, pool=env.pool,
                   max_pdf_mb=int(values.get("max_pdf_mb") or DEFAULT_MAX_PDF_MB))

    async def call(self, arguments: Mapping[str, Any]) -> ToolResult:
        url, identifier, title, query = (
            " ".join(str(arguments.get(k) or "").split())
            for k in ("url", "identifier", "title", "query"))
        if not query or not (url or identifier):
            raise ValueError("query and an identifier (or a url) are required")
        try:
            wanted = min(max(int(arguments.get("passages") or DEFAULT_PASSAGES), 1), MAX_PASSAGES)
        except (TypeError, ValueError):
            wanted = DEFAULT_PASSAGES
        known = await self._copies(identifier)
        text, copy, failures = await self._read_first(_order(url, known.pdfs), title)
        blocks = [Block(f"Abstract: {known.abstract}", ABSTRACT)] if known.abstract else []
        if text is None or copy is None:
            why = "; ".join(failures) or "no open copy is listed"
            if not blocks:
                return ToolResult.error(f"The full text could not be read: {why}. "
                                        "Cite the abstract from the search result.")
            return ToolResult([*blocks, Block(
                f"Reading notes: abstract only, the full text could not be read ({why}).")])
        found = await self._pick(query, text.passages, wanted, known.abstract)
        for p in found:
            label = text.labels[p.page - 1] if copy.published else ""
            where = f"page {label} (PDF page {p.page})" if label not in ("", str(p.page)) \
                else f"page {p.page}"
            blocks.append(Block(p.text, where, p.page, label))
        if not blocks:
            return ToolResult.error("The full text was read, but no passage in it uses the words "
                                    "of `query`; try the authors' own terms.")
        kind = "the published version" if copy.published else "an open copy (page numbers are " \
            "those of this copy, not of the published version)"
        notes = f"Reading notes: read {kind}, {text.pages} pages, {copy.url}"
        if not found:
            notes += "; no passage uses the words of `query`"
        return ToolResult([*blocks, Block(notes)])

    async def _copies(self, identifier: str) -> Copies:
        """各文献库给出的副本合在一起；摘要取最长的一份。"""
        if not identifier or self._pool is None:
            return Copies()
        answers = [a for _, a in await self._pool(lambda s: s.copies(identifier), COPIES_SECONDS)
                   if isinstance(a, Copies)]
        return Copies(max((a.abstract for a in answers), key=len, default=""),
                      tuple(c for a in answers for c in a.pdfs))

    async def _read_first(self, copies: Sequence[PdfCopy], title: str
                          ) -> tuple[PdfText | None, PdfCopy | None, list[str]]:
        """按顺序试，交回第一份读得出、又确实是这一篇的。"""
        failures: list[str] = []
        deadline = time.monotonic() + READ_SECONDS
        for copy in copies[:MAX_COPIES]:
            left = deadline - time.monotonic()
            if left <= 0:
                failures.append("out of time")
                break
            try:
                text = await asyncio.to_thread(
                    self._read_copy, copy.url, min(left, _COPY_SECONDS))
            except ToolError as exc:
                failures.append(str(exc))
                continue
            if not text.passages:
                failures.append("a scan without a text layer")
            elif title and not same_work(title, text.opening):
                failures.append("the PDF is a different work")
            else:
                return text, copy, failures
        return None, None, list(dict.fromkeys(failures))

    async def _pick(self, query: str, passages: Sequence[Passage], wanted: int,
                    abstract: str) -> list[Passage]:
        if self._reranker is None or self._reranker.is_passthrough:
            return pick_passages(query, passages, wanted, abstract=abstract)
        pool = pick_passages(query, passages, _RERANK_POOL, abstract=abstract) \
            or list(passages[:_RERANK_POOL])        # 问题与论文不同语言时一个词都对不上
        chunks = [DocumentChunk(chunk_id=f"p{i}", doc_id="", ordinal=i, text=p.text,
                                content_hash="", metadata={"page_number": p.page})
                  for i, p in enumerate(pool)]
        try:
            scored = await self._reranker.rerank(query, chunks, top_n=wanted)
        except Exception:  # noqa: BLE001 - Rerank 出错时照 BM25 的结果给
            return pick_passages(query, passages, wanted, abstract=abstract)
        return [pool[i] for i in sorted(s.chunk.ordinal for s in scored[:wanted])]

    def _read_copy(self, url: str, seconds: float) -> PdfText:
        """下载、读、删在同一个线程里做完：调用方中途取消也不会留下文件。"""
        path = self.fetch(url, seconds)
        try:
            return read_pdf(path)
        finally:
            path.unlink(missing_ok=True)

    async def fetch_file(self, url: str) -> Path:
        """入库用：下载这个链接（必须是 PDF），返回临时文件的路径；用完由调用方删。"""
        return await asyncio.to_thread(self.fetch, url)

    def fetch(self, url: str, seconds: float | None = None) -> Path:
        """下载一个 PDF 成临时文件并返回路径；不是 PDF、超过上限、超时或网络失败抛 ToolError。"""
        if not url.startswith(("https://", "http://")):
            raise ToolError("not an http(s) link")
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
        self._root.mkdir(parents=True, exist_ok=True)
        clear_leftovers(self._root)
        path = self._root / f"{uuid.uuid4().hex}.pdf"
        try:
            self._download(request, path, seconds)
        except BaseException as exc:
            path.unlink(missing_ok=True)
            if isinstance(exc, ToolError) or not isinstance(exc, Exception):
                raise
            raise ToolError(f"download failed: {exc}") from exc
        return path

    def _download(self, request: urllib.request.Request, path: Path,
                  seconds: float | None) -> None:
        deadline = time.monotonic() + seconds if seconds else None
        size = 0
        with self._opener(request, timeout=seconds or self._timeout) as resp, \
                path.open("wb") as out:
            while block := resp.read(_READ_BLOCK):
                if not size and not block.lstrip()[:5].startswith(_PDF_MAGIC):
                    raise ToolError("the link does not return a PDF (probably a web page)")
                if deadline and time.monotonic() > deadline:
                    raise ToolError("the download is too slow")
                size += len(block)
                if size > self._max_bytes:
                    raise ToolError(f"the PDF is larger than {self._max_bytes // 2**20} MB")
                out.write(block)
        if not size:
            raise ToolError("empty response")


def clear_leftovers(folder: Path) -> None:
    """删掉过期的临时文件；正在用的（不到一小时）不动。"""
    limit = time.time() - _LEFTOVER_SECONDS
    for path in folder.iterdir():
        try:
            if path.suffix in (".pdf", ".part") and path.stat().st_mtime < limit:
                path.unlink()
        except OSError:                     # 别的线程刚删掉，或 Windows 上还被占用
            continue


def _order(url: str, listed: Sequence[PdfCopy]) -> list[PdfCopy]:
    """正式版在前，其次是调用方给的链接，再是其他副本；同一地址只留一次。"""
    given = [c for c in listed if c.url == url] or ([PdfCopy(url)] if url else [])
    first: dict[str, PdfCopy] = {}
    for copy in [*(c for c in listed if c.published), *given, *listed]:
        first.setdefault(copy.url, copy)
    return list(first.values())


def read_pdf(path: Path) -> PdfText:
    """取文字层并切段（扫描件没有文字层时 passages 为空）；打不开时抛 ToolError。"""
    import pymupdf

    from engine.documents.page_labels import infer_page_labels

    try:
        with _PDF_LOCK, pymupdf.open(path) as doc:
            total = len(doc)
            shown = [doc[i] for i in range(min(total, _MAX_PAGES))]
            raw = [str(page.get_text("text") or "") for page in shown]
            blocks = [[str(b[4]) for b in page.get_text("blocks") if b[6] == 0 and b[4].strip()]
                      for page in shown]
    except Exception as exc:  # noqa: BLE001 - 损坏或加密的 PDF
        raise ToolError(f"the PDF cannot be opened ({exc})") from exc
    finally:
        with _PDF_LOCK:
            pymupdf.TOOLS.store_shrink(100)     # MuPDF 默认会留着字体与图片的缓存
    return PdfText(total, split_passages(blocks),
                   infer_page_labels(range(1, len(raw) + 1), raw),
                   "\n".join(raw[:_TITLE_PAGES]))


def cache_dir_for(data_dir: Path) -> Path:
    return data_dir / "cache" / "external"


__all__ = ["ABSTRACT", "PdfText", "ReadOpenPdf", "cache_dir_for", "read_pdf"]
