"""文档处理结果写进 `SourceDocument.local_meta` 的键（摄入写、存储落库、界面与后台 OCR 读）。

`local_meta` 里还有用户手填的书目等字段：重抽时只覆盖下面这些键，其余原样保留。
新增处理结果字段必须加进 `PROCESSING_META_KEYS`，否则重抽后存储层不会更新它。
"""

from __future__ import annotations

META_CHUNK_SCHEMA = "chunk_schema"
META_PROCESSING_VERSION = "processing_version"
META_TEXT_EMPTY = "text_empty"  # 没有切出任何正文
META_SCANNED_PAGES = "scanned_pages"  # 没有文字层的扫描页（PDF 页序）
META_OCR_PAGES = "ocr_pages"  # 上述扫描页里已经做过 OCR 的
META_PAGE_COUNT = "page_count"
META_FIGURE_COUNT = "figure_count"

PROCESSING_META_KEYS = (
    META_CHUNK_SCHEMA,
    META_PROCESSING_VERSION,
    META_TEXT_EMPTY,
    META_SCANNED_PAGES,
    META_OCR_PAGES,
    META_PAGE_COUNT,
    META_FIGURE_COUNT,
)

__all__ = [
    "META_CHUNK_SCHEMA",
    "META_FIGURE_COUNT",
    "META_OCR_PAGES",
    "META_PAGE_COUNT",
    "META_PROCESSING_VERSION",
    "META_SCANNED_PAGES",
    "META_TEXT_EMPTY",
    "PROCESSING_META_KEYS",
]
