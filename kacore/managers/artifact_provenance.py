"""派生制品的原始页与脚注旁车；保留全文阅读和重切所需的信息，不改 PDF。"""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from kacore.domain.footnotes import FootnoteBlock

if TYPE_CHECKING:
    from kacore.managers.markdown_extractor import MarkdownArtifact

PROVENANCE_FILE = "provenance.json"
_PROVENANCE_VERSION_RE = re.compile(r'"processing_version"\s*:\s*"([^"]+)"')
# 一次发布只升一次：已发布版（main / v3.0.0-preview.3）是 v5，下一次发布前对抽取 / 清洗 / 切分的
# 所有改动都归入 v6（P39 原生抽取内核、P46 扫描件与老字体与页眉、P48 重音合成），触发旧文档重抽与
# 向量重建。改这个值前先看 main 上的值：与 main 已不同就不再加。
PROCESSING_VERSION = "cleaning-v6"


def save_provenance(directory: Path, artifact: MarkdownArtifact) -> None:
    """用临时文件替换旁车；原始页偏移只针对 raw_pages，正文偏移仍针对 clean.md。"""
    payload = {
        "processing_version": PROCESSING_VERSION,
        "raw_pages": artifact.raw_pages,
        "footnotes": [{**asdict(note), "doc_id": directory.name} for note in artifact.footnotes],
    }
    path = directory / PROVENANCE_FILE
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def read_provenance_version(directory: Path) -> str | None:
    """轻量读取 provenance.json 里的 processing_version（快读头部，避免解析整本 raw_pages）。"""
    path = directory / PROVENANCE_FILE
    if not path.is_file():
        return None
    try:
        with path.open("r", encoding="utf-8") as fh:
            head = fh.read(512)
        match = _PROVENANCE_VERSION_RE.search(head)
        if match:
            return match.group(1)
        data = json.loads(path.read_text(encoding="utf-8"))
        version = data.get("processing_version") if isinstance(data, dict) else None
        return str(version) if isinstance(version, str) and version else None
    except (OSError, ValueError):
        return None


def load_provenance(directory: Path) -> tuple[list[str], list[FootnoteBlock]]:
    """旧制品无旁车时返回空；损坏的旁车报错，避免重建时静默丢脚注。"""
    path = directory / PROVENANCE_FILE
    if not path.exists():
        return [], []
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["raw_pages"], [FootnoteBlock(**note) for note in data["footnotes"]]


def fulltext_with_notes(text: str, directory: Path) -> str:
    """全文读取补上逐页脚注；canonical clean.md 不变，旧字符定位继续有效。"""
    _, notes = load_provenance(directory)
    if not notes:
        return text
    return (
        text
        + "\n\n## Footnotes\n\n"
        + "\n\n".join(f"[PDF p.{note.page}, note {note.marker}] {note.text}" for note in notes)
    )
