"""扫描页 OCR：把没有文字层的 PDF 页认成与普通页同格式的原始 Markdown（P60）。

引擎是 PyMuPDF 自带的 Tesseract，只需要随包的语言数据 `tessdata/eng.traineddata`，不联网、不调模型。
`ocr_pdf_pages` 在 `extraction_pool` 的子进程里跑；识别结果存进制品包的 `ocr.json`，以后重抽同一份
原件直接复用，不再识别第二遍。
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from engine.documents.pdf_dict_extractor import extract_pages_from_doc

OCR_FILE = "ocr.json"
OCR_LANGUAGE = "eng"
TESSDATA_DIR = Path(__file__).resolve().with_name("tessdata")

_OCR_DPI = 300
# 超大幅面（海报、折页）按此上限降低分辨率，避免一页占几百 MB 内存。
_MAX_PIXELS = 20_000_000


def ocr_available() -> bool:
    """语言数据是否随包带上（源码包缺文件时不启动 OCR，也不报错）。"""
    return (TESSDATA_DIR / f"{OCR_LANGUAGE}.traineddata").is_file()


def _searchable_page(page: Any, pymupdf: Any) -> Any:
    """把一页渲染成图再识别，返回只有这一页、带不可见文字层的新文档。

    先渲染是为了转正：扫描件常有整页倒放（/Rotate 180）的，直接识别得到的行方向是反的，
    正文抽取只收水平行，会把整页丢掉。必须用 RGB：灰度图会被静默跳过，认不出任何字。
    """
    pixels = page.rect.width * page.rect.height * (_OCR_DPI / 72) ** 2
    dpi = _OCR_DPI if pixels <= _MAX_PIXELS else int(_OCR_DPI * (_MAX_PIXELS / pixels) ** 0.5)
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    data = pix.pdfocr_tobytes(language=OCR_LANGUAGE, tessdata=str(TESSDATA_DIR))
    return pymupdf.open("pdf", data)


def _drop_specks(text: str) -> str:
    """去掉一个字母、数字都没有的行：装订阴影和污点常被认成单独的「|」「~」「,」。"""
    return "\n".join(
        line for line in text.split("\n") if not line.strip() or any(c.isalnum() for c in line)
    )


def ocr_pdf_pages(path: Path, pages: Sequence[int]) -> dict[int, str]:
    """识别指定页（从 1 起的 PDF 页序），返回「页 → 原始 Markdown」；空白页返回空串。"""
    import pymupdf

    result: dict[int, str] = {}
    with pymupdf.open(str(path)) as doc:
        for page_no in pages:
            with _searchable_page(doc[page_no - 1], pymupdf) as single:
                # 识别出的字号忽大忽小，不能拿来判断标题层级，所以给空的字号表。
                _, raw_pages, _ = extract_pages_from_doc(single, hdr_info={})
            result[page_no] = _drop_specks(raw_pages[0])
    return result


def file_sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def load_ocr_text(bundle_dir: Path, source: Path) -> dict[int, str]:
    """读回这份原件已有的识别结果；没有、损坏，或原件已经换过时返回空。"""
    path = bundle_dir / OCR_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pages = {int(page): str(text) for page, text in data["pages"].items()}
        recorded = data["source_sha256"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
    return pages if recorded == file_sha256(source) else {}


def save_ocr_text(bundle_dir: Path, source_sha256: str, pages: Mapping[int, str]) -> None:
    """原子写入识别结果（每识别完一批就写一次，中断后从断点继续）。"""
    payload = {
        "source_sha256": source_sha256,
        "language": OCR_LANGUAGE,
        "pages": {str(page): pages[page] for page in sorted(pages)},
    }
    path = bundle_dir / OCR_FILE
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


__all__ = [
    "OCR_FILE",
    "file_sha256",
    "load_ocr_text",
    "ocr_available",
    "ocr_pdf_pages",
    "save_ocr_text",
]
