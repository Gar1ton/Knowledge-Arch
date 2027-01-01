"""把 Zotero 集合树投影进统一的集合表（managers 层）：树形、只读，供界面、检索与图谱共用。"""
from __future__ import annotations

from typing import TYPE_CHECKING

from engine.domain.models import Collection, DocumentOrigin

if TYPE_CHECKING:
    from engine.storage.base import SourceDocumentStore
    from engine.zotero.sqlite_reader import ZoteroSnapshot

# 同步来源默认归属集合（item 未挂任何 Zotero 集合时的 KB home）。
DEFAULT_ZOTERO_COLLECTION = "Zotero"


def zotero_coll_key(library_id: str, collection_key: str) -> str:
    """统一 collections 树中 Zotero 集合的稳定 coll_key（跨 library 唯一）。"""
    return f"{library_id}:{collection_key}"


def unfiled_coll_key(library_id: str) -> str:
    """某 library 下「未归入任何 Zotero 集合」条目的合成 home 集合 coll_key。"""
    return f"{library_id}:__unfiled__"


async def sync_collection_tree(
    store: SourceDocumentStore, snapshot: ZoteroSnapshot, retired: set[str]
) -> None:
    """把 Zotero 集合树派生进统一 collections 表（树形 + 只读）。

    统一表是 zotero_collections 镜像表的「投影」：coll_key=lib:zkey、parent_key=lib:父zkey，
    origin=ZOTERO/read_only=1。同步后清理本 library 中不在快照内的 zotero 集合
    （含 Zotero 侧删除的集合，以及 018 迁移产生的无命名空间临时行），保持树形与上游一致。
    """
    lib = snapshot.library.library_id
    snapshot_keys: set[str] = set()
    for coll in snapshot.collections:
        ck = zotero_coll_key(lib, coll.collection_key)
        parent = (
            zotero_coll_key(lib, coll.parent_collection_key)
            if coll.parent_collection_key
            else ""
        )
        await store.upsert_collection(
            Collection(
                name=coll.name,
                coll_key=ck,
                parent_key=parent,
                origin=DocumentOrigin.ZOTERO,
                read_only=True,
                zotero_collection_key=coll.collection_key,
                library_id=lib,
            )
        )
        snapshot_keys.add(ck)
    # 清理陈旧 zotero 集合：本库内不在快照的、本库旧编号下的、无命名空间的迁移临时行。
    for c in await store.list_collections():
        if c.origin != DocumentOrigin.ZOTERO or c.coll_key in snapshot_keys:
            continue
        if c.library_id in {lib, *retired} or ":" not in c.coll_key:
            await store.delete_collection_by_key(c.coll_key)


async def ensure_unfiled_home(
    store: SourceDocumentStore, library_id: str, name: str, coll_keys: list[str]
) -> None:
    """确保 item 归属的集合在统一表中存在；未挂任何 Zotero 集合时建合成 unfiled home。"""
    if coll_keys == [unfiled_coll_key(library_id)]:
        await store.upsert_collection(
            Collection(
                name=name or DEFAULT_ZOTERO_COLLECTION,
                coll_key=unfiled_coll_key(library_id),
                origin=DocumentOrigin.ZOTERO,
                read_only=True,
                library_id=library_id,
            )
        )


__all__ = [
    "DEFAULT_ZOTERO_COLLECTION",
    "ensure_unfiled_home",
    "sync_collection_tree",
    "unfiled_coll_key",
    "zotero_coll_key",
]
