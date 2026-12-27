"""PDF / 文本原件 → `MarkdownArtifact` 的解析函数（在 `extraction_pool` 的子进程里运行）。

全部是模块级纯函数，参数与返回值可 pickle；不碰数据库与制品包，编排在 `ingest_manager`。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from engine.documents.figure_detection import collect_logo_digests, detect_figures_in_file
from engine.documents.markdown_extractor import (
    MarkdownArtifact,
    build_single_page_artifact,
    extract_pdf_markdown,
    extract_pdf_raw_pages,
)
from engine.documents.pdf_dict_extractor import compute_pdf_header_map

if TYPE_CHECKING:
    from engine.documents.figure_detection import FigureScan
    from engine.domain.figures import DocumentFigure

_logger = logging.getLogger("IngestManager")

# PDF 文件头可能前置少量垃圾字节（PDF 规范允许阅读器在前 1024 字节内找 `%PDF-`）。
_PDF_MAGIC = b"%PDF-"
_PDF_MAGIC_WINDOW = 1024


def is_pdf_file(path: Path) -> bool:
    """按内容判断原件是不是 PDF：上传的原件一律存为 `original.pdf`，后缀不可信，
    文本上传（.md / .txt）的副本也叫这个名字。读不了的文件按非 PDF 处理。"""
    try:
        with path.open("rb") as fh:
            return _PDF_MAGIC in fh.read(_PDF_MAGIC_WINDOW)
    except OSError:
        return False


# 至少这么多页才在子进程池里按页切段并行；短文档一次子进程完成，不额外起进程。
SHARD_MIN_PAGES = 24
SHARD_TARGET_PAGES = 12


@dataclass
class PdfShardPlan:
    """长 PDF 的轻量全局侦察结果（跨页 logo 哈希 + 标题字号表），供分片子进程共享。"""

    page_count: int
    logos: set[bytes]
    hdr_info: Any


def _detect_figures_safely(
    path: Path,
    doc_id: str,
    *,
    pages: list[int] | None = None,
    logos: set[bytes] | None = None,
) -> FigureScan | None:
    try:
        return detect_figures_in_file(str(path), doc_id, pages=pages, logos=logos)
    except Exception as exc:
        _logger.warning("Figure detection failed for %s: %s", doc_id or path.name, exc)
        return None


def extract_artifact(path: Path, doc_id: str = "") -> MarkdownArtifact:
    """PDF → PyMuPDF 抽取清洗 + 本地找图；其余按 UTF-8 文本 → 单页纯文本制品。

    模块级纯函数：在解析子进程里运行（参数与返回值可 pickle）。
    是不是 PDF 只看原件内容（`is_pdf_file`）：原件统一存为 `original.pdf`，
    按后缀或声明的 content_type 判断会把 .md / .txt 送进 PDF 抽取器（中文正文全丢）。
    """
    if not is_pdf_file(path):
        return build_single_page_artifact(path.read_text(encoding="utf-8", errors="replace"))
    # 先找图：图内文字的位置要在抽正文前遮掉（L2），找图失败则照旧抽正文、没有空位。
    scan = _detect_figures_safely(path, doc_id)
    artifact = extract_pdf_markdown(str(path), figure_scan=scan)
    if scan is not None:
        artifact.figures = scan.figures
        artifact.scanned_pages = scan.scanned_pages
    return artifact


def extract_or_plan_artifact(
    path: Path, doc_id: str, shard_min_pages: int
) -> MarkdownArtifact | PdfShardPlan:
    """短文档 / 非 PDF 直接返回完整制品；长 PDF 只算一次全局 logo 与字号表后按页分片。"""
    if shard_min_pages > 0 and is_pdf_file(path):
        import pymupdf

        with pymupdf.open(str(path)) as doc:
            page_count = len(doc)
            if page_count >= shard_min_pages:
                return PdfShardPlan(
                    page_count=page_count,
                    logos=collect_logo_digests(doc),
                    hdr_info=compute_pdf_header_map(doc),
                )
    return extract_artifact(path, doc_id)


def extract_pdf_shard(
    path: Path,
    doc_id: str,
    page_indices: list[int],
    logos: set[bytes],
    hdr_info: Any,
) -> tuple[list[int], list[str], dict[str, Any], list[DocumentFigure], list[int]]:
    """在干净子进程里解析长 PDF 的一段页码（先找图、后遮罩并抽原始页 Markdown）。"""
    scan = _detect_figures_safely(path, doc_id, pages=page_indices, logos=logos)
    page_numbers, raw_pages, pdf_metadata = extract_pdf_raw_pages(
        str(path), figure_scan=scan, pages=page_indices, hdr_info=hdr_info
    )
    return (
        page_numbers,
        raw_pages,
        pdf_metadata,
        scan.figures if scan is not None else [],
        scan.scanned_pages if scan is not None else [],
    )


__all__ = [
    "SHARD_MIN_PAGES",
    "SHARD_TARGET_PAGES",
    "PdfShardPlan",
    "extract_artifact",
    "extract_or_plan_artifact",
    "extract_pdf_shard",
    "is_pdf_file",
]
