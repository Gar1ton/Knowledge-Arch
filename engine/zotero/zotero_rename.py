"""Zotero 里改名、移动附件后让文档跟上（P65）。

为何存在：增量同步靠条目版本号判断「没变」。没有父条目的独立附件读不到版本号（恒为 0），
有父条目的附件改名也不会改变父条目的版本，于是改名后文档一直指着旧文件：打不开原文，
升级重抽时也找不到原件。

内容没变就不重新解析、不动向量，只换 `file_path`、标题和作者年份——标题与作者都在回答时现查。
内容变了（同名换了文件）交回同步流程按变更处理。文件还没到（网盘未同步完）时什么也不做，
下次同步因为旧路径已不存在会再来一次。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

from engine.documents.ingest_manager import resolve_filename_biblio_hint
from engine.domain.citation import normalize_creators
from engine.domain.filename_biblio import parse_filename_candidate

if TYPE_CHECKING:
    from engine.domain.models import SourceDocument, ZoteroAttachment
    from engine.storage.base import SourceDocumentStore

logger = logging.getLogger("ZoteroSync")

_BUNDLED_ORIGINAL = "original.pdf"  # 制品包内原件的固定文件名，见 ingest_manager
ResolveSource = Callable[[], Awaitable[tuple[Path | None, bool]]]


def _basename(path: str) -> str:
    return re.split(r"[\\/]", path)[-1]


def _titles_from(filename: str) -> set[str]:
    """这个文件名会让文档得到的标题：原样、去后缀，或从中解析出的标题。"""
    guessed, _ = resolve_filename_biblio_hint(filename)
    candidate = parse_filename_candidate(filename)
    titles = {filename, re.sub(r"\.pdf$", "", filename, flags=re.IGNORECASE), guessed or ""}
    return (titles | {candidate.title if candidate else ""}) - {""}


def _same_file(path: Path, sha256: str) -> bool:
    return hashlib.sha256(path.read_bytes()).hexdigest() == sha256


class AttachmentRenames:
    """一次拉取里的改名处理；须在镜像表写入之前创建，否则旧文件名就被覆盖了。"""

    def __init__(self, store: SourceDocumentStore, previous: dict[str, tuple[str, str]]) -> None:
        self._store = store
        self._previous = previous
        self.adopted: list[str] = []

    @classmethod
    async def before_mirror(cls, store: SourceDocumentStore, library_id: str) -> AttachmentRenames:
        known = await store.list_zotero_attachments(library_id)
        return cls(store, {att.attachment_key: (att.filename, att.path) for att in known})

    async def up_to_date(
        self, doc: SourceDocument, att: ZoteroAttachment, item_title: str, resolve: ResolveSource
    ) -> bool:
        """文档已经跟上这条附件（必要时当场换路径与书目）；内容变了返回 False，须重新处理。"""
        filename, path = self._previous.get(att.attachment_key, (att.filename, att.path))
        present = await asyncio.to_thread(Path(doc.file_path).is_file)
        if (filename, path) == (att.filename, att.path) and present:
            return True
        old_names = {filename}
        # 原件在制品包里（managed_copy、云端下载）时路径不随 Zotero 变，只换书目。
        if _basename(doc.file_path) != _BUNDLED_ORIGINAL:
            source, _ = await resolve()
            if source is None or not source.is_file():
                return True
            if not await asyncio.to_thread(_same_file, source, doc.content_hash):
                return False
            old_names.add(_basename(doc.file_path))
            doc.file_path = str(source)
        elif filename == att.filename:
            return True
        self._rename(doc, old_names - {att.filename}, att.filename, item_title)
        await self._store.update_document(doc)
        self.adopted.append(doc.doc_id)
        logger.info("Zotero attachment %s is now %s", att.attachment_key, att.filename)
        return True

    @staticmethod
    def _rename(doc: SourceDocument, old_names: set[str], new_name: str, item_title: str) -> None:
        """标题只在它来自旧文件名时更换；作者年份以新文件名为准，姓相同的保留更完整的全名。"""
        if not old_names:
            return
        title, hint = resolve_filename_biblio_hint(new_name)
        if not item_title and any(doc.title in _titles_from(name) for name in old_names):
            doc.title = title or new_name
        if hint is None:
            return
        known = doc.local_meta.get("creators") or []
        if normalize_creators(known)[0] == normalize_creators(hint["creators"])[0]:
            hint = {**hint, "creators": known}
        doc.local_meta = {**doc.local_meta, **hint,
                          "year": hint["year"] or doc.local_meta.get("year", "")}


__all__ = ["AttachmentRenames"]
