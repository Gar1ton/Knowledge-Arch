"""文档的书目字段：Zotero 与本地文档同一个入口（回答引用、文档列表、证据来源标签共用）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kacore.domain.models import DocumentOrigin

if TYPE_CHECKING:
    from kacore.domain.models import SourceDocument
    from kacore.repository.source_store.base import SourceDocumentStore


async def zotero_item_meta(
    store: SourceDocumentStore, library_id: str, item_key: str
) -> dict[str, Any] | None:
    """某 Zotero 条目的归一化引用字段；条目不存在返回 None。"""
    if not library_id or not item_key:
        return None
    item = await store.get_zotero_item(library_id, item_key)
    if item is None:
        return None
    return {
        "item_type": item.item_type,
        "creators": item.creators,
        "year": item.year,
        "venue": item.venue,
        "doi": item.doi,
        "url": item.url,
        "abstract": item.abstract,
    }


async def document_biblio(store: SourceDocumentStore, doc: SourceDocument | None) -> dict[str, Any]:
    """取文档的归一化书目字段；Zotero 与本地文档同构。

    Zotero 走 `zotero_items` 镜像表，本地文档走 `local_meta`——`update_document_meta` 的写入
    白名单与 `zotero_item_meta` 的返回字段同名，二者可直接互换。

    Zotero 文档的 `creators`/`year` 为空时，回退读 `doc.local_meta`——那是同步管线用
    `resolve_filename_biblio_hint()` 从文件名（如 `Author (Year) - Title.pdf`）确定性提取的猜测。
    Zotero 权威数据永远优先，hint 只补空；两者都缺失才返回空 dict，由渲染层降级——不在这里编造。
    """
    if doc is None:
        return {}
    if doc.origin is DocumentOrigin.ZOTERO:
        meta = await zotero_item_meta(store, doc.library_id, doc.zotero_item_key)
        merged = dict(meta) if meta else {}
        hint = doc.local_meta or {}
        if not merged.get("creators") and hint.get("creators"):
            merged["creators"] = hint["creators"]
        if not merged.get("year") and hint.get("year"):
            merged["year"] = hint["year"]
        return merged
    return dict(doc.local_meta or {})


__all__ = ["document_biblio", "zotero_item_meta"]
