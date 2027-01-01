"""认出「这次读到的 Zotero 库就是已经镜像过的那个」（managers 层·P74）。

为何存在：同一个个人库，读本地 zotero.sqlite 得到的编号是 1，读 Web API 得到的是账号数字。编号写进了
文档编号，所以换一种读法，同一篇论文就会再镜像一份。KA 只镜像个人库，编号只需要在第一次定下来、
以后不变：附件 key 是 Zotero 随机生成的，两种读法完全相同、不同的库不会相同，拿它对一下就够了。
"""
from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

from engine.domain.models import DocumentOrigin
from engine.zotero.orphan_bundles import remove_orphan_bundles

if TYPE_CHECKING:
    from engine.domain.models import SourceDocument
    from engine.storage.base import SourceDocumentStore
    from engine.zotero.sqlite_reader import ZoteroSnapshot

logger = logging.getLogger("ZoteroSync")


async def adopt_known_library(store: SourceDocumentStore, snapshot: ZoteroSnapshot) -> set[str]:
    """把快照的库编号改成已有镜像的编号；没镜像过（或是另一个库）时不动。

    返回同一个库的其他编号：以前切换读法时留下的，由同步把它们并进保留的那个。
    """
    keys = {att.attachment_key for att in snapshot.attachments}
    known = Counter(doc.library_id for doc in await store.list_documents()
                    if doc.origin is DocumentOrigin.ZOTERO and doc.attachment_key in keys)
    if not known:
        return set()
    current = snapshot.library.library_id
    keep = max(known, key=lambda lib: (known[lib], lib == current, lib))
    for part in (snapshot.library, *snapshot.collections, *snapshot.items, *snapshot.attachments):
        part.library_id = keep
    return set(known) - {keep}


async def merge_retired_copies(
    store: SourceDocumentStore, snapshot: ZoteroSnapshot, current_ids: set[str],
    retired: set[str], *, delete: Callable[[SourceDocument], Awaitable[None]], library_dir: Path,
) -> list[str]:
    """把旧编号下的文档并进来，返回并掉的文档编号。

    同一附件已有当前的一份时，笔记搬过去、多出的那份删掉。Zotero 里已删除的改归本库，由之后的
    删除规则按同步方式处理；还在、但当前那份这次没摄入成功的，原样留到下次。
    """
    present = {att.attachment_key for att in snapshot.attachments}
    docs = await store.list_documents()
    kept = {doc.attachment_key: doc.doc_id for doc in docs if doc.doc_id in current_ids}
    merged: list[str] = []
    for doc in docs:
        if doc.origin is not DocumentOrigin.ZOTERO or doc.library_id not in retired:
            continue
        twin = kept.get(doc.attachment_key)
        if twin == doc.doc_id or doc.attachment_key not in present:
            doc.library_id = snapshot.library.library_id
            await store.update_document(doc)
        elif twin is not None:
            await store.move_document_notes(doc.doc_id, twin)
            await delete(doc)
            merged.append(doc.doc_id)
    if merged:
        logger.info("Merged %d second copies of the same Zotero library", len(merged))
        known = {doc.doc_id for doc in await store.list_documents()}
        for old in retired:
            await asyncio.to_thread(remove_orphan_bundles, library_dir, old, known)
    return merged


__all__ = ["adopt_known_library", "merge_retired_copies"]
