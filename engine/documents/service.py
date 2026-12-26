"""集合树管理、文档摄入/重抽/清洗、笔记、全文分页与书目来源组装服务（`engine/documents/`）。"""

from __future__ import annotations

import asyncio
import html
import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from engine.common.processing_lock import ProcessingLock, serialized_processing
from engine.common.time_utils import utc_now as _now
from engine.documents.document_biblio import document_biblio
from engine.documents.ingest_job import (
    INGEST_ERROR,
    INGEST_STAGE_INDEXING,
    INGEST_STAGE_PARSING,
    INGEST_SUCCESS,
    IngestJob,
)
from engine.domain.errors import (
    FullTextConfirmationRequiredError,
    FullTextDocumentUnavailableError,
    ReadOnlyError,
)
from engine.domain.models import (
    Collection,
    DocumentChunk,
    DocumentLifecycle,
    DocumentOrigin,
    ScopedNote,
    SourceDocument,
    SyncTargetKind,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from engine.documents.base import BaseCategoryManager, BaseIngestManager
    from engine.settings.config import Config
    from engine.storage.base import SourceDocumentStore
    from engine.storage.sync_target_base import SyncTarget

logger = logging.getLogger("KnowledgeRepositoryApi")

SYSTEM_COLLECTION_UNCATEGORIZED = "_uncategorized"
_FULLTEXT_CONFIRM_THRESHOLD_CHARS = 60_000


def _est_context_tokens(text: str) -> int:
    """粗估整篇正文送入模型的 token 数，仅用于确认弹窗/preview 的「约 N tokens」展示。

    刻意不复用 `pipelines/llm_json.est_tokens` 的 `len // 4`：那个比例按英文定，
    对中文文档**低估 4~6 倍**，而低估恰恰发生在最危险的场景（用户以为不长就点了
    确认）。这里按 CJK ~1 token/字、其余 ~0.25 token/字分别计，宁可高估不可低估。
    """
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return int(cjk + (len(text) - cjk) * 0.25)



def _note_html(content: str) -> str:
    """把纯文本笔记转为 Zotero note 可接受的基础 HTML。"""
    escaped = html.escape(content.strip())
    paragraphs = [p for p in escaped.split("\n\n") if p.strip()]
    if not paragraphs:
        return ""
    return "".join(f"<p>{p.replace(chr(10), '<br/>')}</p>" for p in paragraphs)



def _scoped_note_dict(note: ScopedNote) -> dict[str, Any]:
    """领域笔记转前端稳定 JSON shape。"""
    created_at = note.created_at.isoformat() if note.created_at else None
    updated_at = note.updated_at.isoformat() if note.updated_at else None
    return {
        "id": note.id,
        "scope_type": note.scope_type,
        "scope_key": note.scope_key,
        "doc_id": note.doc_id,
        "collection_name": note.collection_name,
        "content": note.content,
        "body": note.content,
        "note_html": note.note_html,
        "library_id": note.library_id,
        "parent_item_key": note.parent_item_key,
        "parent_attachment_key": note.parent_attachment_key,
        "zotero_note_key": note.zotero_note_key,
        "zotero_version": note.zotero_version,
        "tags": note.tags,
        "collections": note.collections,
        "relations": note.relations,
        "linked": note.linked,
        "source": note.source,
        "chat_conversation_id": note.chat_conversation_id,
        "chat_message_id": note.chat_message_id,
        "created_at": created_at,
        "updated_at": updated_at,
        "raw_zotero_json": note.raw_zotero_json,
    }



def _assert_doc_writable(doc: SourceDocument) -> None:
    """service 层只读强制：Zotero 同步来源禁止用户侧修改/删除（review #7）。"""
    if doc.read_only or doc.origin is DocumentOrigin.ZOTERO:
        raise ReadOnlyError(
            f"Document {doc.doc_id} comes from Zotero sync and is read-only; "
            "edit it in Zotero and sync again, or change the sync mode."
        )



class DocumentService:
    """管理本地/Zotero 集合树、文档摄入/重抽、笔记、批注、脚注与全文分页读取。"""

    def __init__(
        self,
        *,
        source_store: SourceDocumentStore,
        ingest_manager: BaseIngestManager | None = None,
        category_manager: BaseCategoryManager | None = None,
        sync_targets: dict[SyncTargetKind, SyncTarget] | None = None,
        config: Config | None = None,
        managed_documents_dir: Path | None = None,
        vector_store: Any | None = None,
        embedding_provider: Any | None = None,
        lightrag_registry: Any | None = None,
        index_compatibility: Any | None = None,
        processing_lock: ProcessingLock | None = None,
        runtime_events: Any | None = None,
        graph_build_running: Callable[[str | None], bool] | None = None,
        index_document_chunks_with_retry: Callable[..., Awaitable[bool]] | None = None,
        embed_chunks_with_retry: Callable[..., Awaitable[list[list[float]]]] | None = None,
        upsert_vectors_with_retry: Callable[..., Awaitable[None]] | None = None,
        mark_document_needs_reindex: Callable[[str], Awaitable[None]] | None = None,
        clear_document_needs_reindex: Callable[[str], Awaitable[None]] | None = None,
        mark_milvus_incompatible: Callable[[str], None] | None = None,
        milvus_index_is_compatible: Callable[[], bool] | None = None,
        sync_milvus_collection_move: Callable[[str, str], Awaitable[None]] | None = None,
        lightrag_index_is_compatible: Callable[[str], bool] | None = None,
        mark_lightrag_collection_incompatible: Callable[[str, str], None] | None = None,
        mark_lightrag_pending: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._source_store = source_store
        self._ingest_manager = ingest_manager
        self._category_manager = category_manager
        self._sync_targets = sync_targets or {}
        self._config = config
        self._managed_documents_dir = managed_documents_dir
        self._vector_store = vector_store
        self._embedding_provider = embedding_provider
        self._lightrag_registry = lightrag_registry
        self._index_compatibility = index_compatibility
        self._processing_lock = processing_lock or ProcessingLock()
        self._runtime_events = runtime_events
        self._ingest_job: IngestJob | None = None
        self._graph_build_running_cb = graph_build_running
        self._index_chunks_cb = index_document_chunks_with_retry
        self._embed_chunks_cb = embed_chunks_with_retry
        self._upsert_vectors_cb = upsert_vectors_with_retry
        self._mark_needs_reindex_cb = mark_document_needs_reindex
        self._clear_needs_reindex_cb = clear_document_needs_reindex
        self._mark_milvus_incompat_cb = mark_milvus_incompatible
        self._milvus_incompat_check_cb = milvus_index_is_compatible
        self._sync_milvus_move_cb = sync_milvus_collection_move
        self._lightrag_compat_check_cb = lightrag_index_is_compatible
        self._mark_lightrag_incompat_cb = mark_lightrag_collection_incompatible
        self._mark_lightrag_pending_cb = mark_lightrag_pending

    def _graph_build_running(self, *args: Any, **kwargs: Any) -> bool:
        return bool(self._graph_build_running_cb and self._graph_build_running_cb(*args, **kwargs))

    async def _index_document_chunks_with_retry(self, *args: Any, **kwargs: Any) -> bool:
        if self._index_chunks_cb is None:
            return False
        return await self._index_chunks_cb(*args, **kwargs)

    async def _embed_chunks_with_retry(self, *args: Any, **kwargs: Any) -> list[list[float]]:
        if self._embed_chunks_cb is None:
            raise RuntimeError("embed_chunks_with_retry callback is not configured")
        return await self._embed_chunks_cb(*args, **kwargs)

    async def _upsert_vectors_with_retry(self, *args: Any, **kwargs: Any) -> None:
        if self._upsert_vectors_cb is None:
            raise RuntimeError("upsert_vectors_with_retry callback is not configured")
        await self._upsert_vectors_cb(*args, **kwargs)

    async def _mark_document_needs_reindex(self, *args: Any, **kwargs: Any) -> None:
        if self._mark_needs_reindex_cb is not None:
            await self._mark_needs_reindex_cb(*args, **kwargs)

    async def _clear_document_needs_reindex(self, *args: Any, **kwargs: Any) -> None:
        if self._clear_needs_reindex_cb is not None:
            await self._clear_needs_reindex_cb(*args, **kwargs)

    def _mark_milvus_incompatible(self, *args: Any, **kwargs: Any) -> None:
        if self._mark_milvus_incompat_cb is not None:
            self._mark_milvus_incompat_cb(*args, **kwargs)

    def _milvus_index_is_compatible(self, *args: Any, **kwargs: Any) -> bool:
        return bool(
            self._milvus_incompat_check_cb and self._milvus_incompat_check_cb(*args, **kwargs)
        )

    async def _sync_milvus_collection_move(self, *args: Any, **kwargs: Any) -> None:
        if self._sync_milvus_move_cb is not None:
            await self._sync_milvus_move_cb(*args, **kwargs)

    def _lightrag_index_is_compatible(self, *args: Any, **kwargs: Any) -> bool:
        return bool(
            self._lightrag_compat_check_cb and self._lightrag_compat_check_cb(*args, **kwargs)
        )

    def _mark_lightrag_collection_incompatible(self, *args: Any, **kwargs: Any) -> None:
        if self._mark_lightrag_incompat_cb is not None:
            self._mark_lightrag_incompat_cb(*args, **kwargs)

    async def _mark_lightrag_pending(self, *args: Any, **kwargs: Any) -> None:
        if self._mark_lightrag_pending_cb is not None:
            await self._mark_lightrag_pending_cb(*args, **kwargs)

    async def list_collections(self) -> list[Collection]:
        """列出全部集合。"""
        return await self._source_store.list_collections()


    async def search_exact_mentions(
        self, terms: list[str], collection: str | None = None, limit: int = 5
    ) -> list[dict[str, Any]]:
        """正文精确命中检索（供 research probe 防假阴性）。

        collection 为展示名：None=全局所有 ACTIVE 文档；非空→该集合**子树**。
        指定了不存在的集合名时返回空（无此范围），不退化为全局。
        """
        coll_key: str | None = None
        if collection:
            col = await self._source_store.get_collection_by_name(collection)
            if col is None:
                return []
            coll_key = col.coll_key
        return await self._source_store.search_exact_mentions(terms, coll_key, limit)


    async def create_collection(self, name: str, description: str = "") -> None:
        """新建或更新集合（按 name upsert）。v0.3.0 起委派 category_manager。"""
        if self._category_manager:
            await self._category_manager.create_collection(name, description)
        else:
            await self._source_store.upsert_collection(
                Collection(name=name, description=description, created_at=_now())
            )


    def default_collection_name(self) -> str:
        """默认集合（`source_store.default_collection`）：上传与笔记的落点，也收容删除集合后无归属的文档。"""
        if self._config is None:
            return "default"
        return self._config.get_source_store_config().default_collection


    async def _ensure_default_collection(self) -> Collection:
        """确保默认集合存在（启动时已建；被旧版删掉时补建），返回它。"""
        name = self.default_collection_name()
        col = await self._source_store.get_collection_by_name(name)
        if col is None:
            await self._source_store.upsert_collection(
                Collection(name=name, description="Default collection", created_at=_now())
            )
            col = await self._source_store.get_collection_by_name(name)
        assert col is not None
        return col


    def _assert_not_default_collection(self, name: str, action: str) -> None:
        # 启动时会按名字补建默认集合，删掉或改名只会多出一个空的 default，故直接拒绝。
        if name == self.default_collection_name():
            raise ValueError(
                f"The default collection '{name}' cannot be {action}; it holds uploads, notes "
                "and documents left without a collection."
            )


    @serialized_processing
    async def delete_collection(self, name: str) -> bool:
        """删除集合。非空集合的文档迁入默认集合。返回 False 表示 name 不存在。

        只读保护：Zotero 同步来源的集合（origin=zotero）禁止用户侧删除，仅允许删除手动创建的集合；
        默认集合不可删除。
        """
        self._assert_not_default_collection(name, "deleted")
        existing = {c.name: c for c in await self._source_store.list_collections()}
        target = existing.get(name)
        if target is not None and target.origin is DocumentOrigin.ZOTERO:
            raise ReadOnlyError(
                f"Collection '{name}' comes from Zotero sync and is read-only; it cannot be "
                "deleted manually."
            )
        return await self._delete_collection_into_default(name)


    async def _delete_collection_into_default(self, name: str) -> bool:
        """按名字删除集合，文档（主归属与多归属）迁入默认集合；不做权限校验。"""
        fallback = (await self._ensure_default_collection()).name
        moving_docs = await self._source_store.list_documents(collection=name)
        if self._lightrag_registry is not None and self._lightrag_registry.has_workspace(name):
            try:
                await self._lightrag_registry.reset_workspace(name)
            except Exception as exc:
                logger.error("Failed to remove LightRAG workspace %s: %s", name, exc)
        if self._index_compatibility is not None:
            self._index_compatibility.remove_lightrag_collection(name)
        await self._source_store.move_documents_to_collection(name, fallback)
        for doc in moving_docs:
            await self._mark_lightrag_pending(doc.doc_id, fallback)

        if self._config:
            vdb = self._config.get_vector_db_config()
            if vdb.backend == "milvus":
                if self._milvus_index_is_compatible():
                    try:
                        assert self._vector_store is not None
                        await self._vector_store.delete_collection(name)
                        for doc in moving_docs:
                            await self._sync_milvus_collection_move(doc.doc_id, fallback)
                    except Exception as exc:
                        self._mark_milvus_incompatible(
                            f"Milvus collection delete failed: {exc}"
                        )
                        for doc in moving_docs:
                            await self._mark_document_needs_reindex(doc.doc_id)
                else:
                    for doc in moving_docs:
                        await self._mark_document_needs_reindex(doc.doc_id)

        if self._category_manager:
            return await self._category_manager.delete_collection(name)
        return await self._source_store.delete_collection(name)


    async def _assert_name_unique_under_parent(
        self, name: str, parent_key: str, *, exclude_key: str = ""
    ) -> None:
        for c in await self._source_store.list_collections():
            if (
                c.parent_key == parent_key
                and c.name == name
                and c.coll_key != exclude_key
            ):
                raise ValueError(f"A sibling collection with this name already exists: {name}")


    async def _assert_local_editable(self, coll_key: str) -> Collection:
        col = await self._source_store.get_collection(coll_key)
        if col is None:
            raise ValueError(f"Collection not found: {coll_key}")
        if col.origin is DocumentOrigin.ZOTERO:
            raise ReadOnlyError(f"Collection '{col.name}' comes from Zotero sync and is "
                "read-only; it cannot be edited.")
        if col.name == SYSTEM_COLLECTION_UNCATEGORIZED:
            raise ValueError(f"The system collection '{SYSTEM_COLLECTION_UNCATEGORIZED}' cannot "
                "be edited.")
        return col


    async def create_subcollection(
        self, name: str, parent_key: str = "", description: str = ""
    ) -> str:
        """新建本地集合（parent_key 为空=顶层）。返回新集合的 coll_key。"""
        name = name.strip()
        if not name:
            raise ValueError("The collection name cannot be empty.")
        if parent_key:
            parent = await self._source_store.get_collection(parent_key)
            if parent is None:
                raise ValueError(f"Parent collection not found: {parent_key}")
            if parent.origin is DocumentOrigin.ZOTERO:
                raise ReadOnlyError(
                    "Sub-collections cannot be created under a read-only Zotero collection."
                )
        await self._assert_name_unique_under_parent(name, parent_key)
        col = Collection(
            name=name,
            description=description,
            parent_key=parent_key,
            created_at=_now(),
            origin=DocumentOrigin.LOCAL,
        )
        await self._source_store.upsert_collection(col)
        return col.coll_key


    async def rename_collection(self, coll_key: str, new_name: str) -> None:
        """重命名本地集合（同 parent 下唯一）。"""
        new_name = new_name.strip()
        if not new_name:
            raise ValueError("The collection name cannot be empty.")
        col = await self._assert_local_editable(coll_key)
        if new_name == col.name:
            return
        self._assert_not_default_collection(col.name, "renamed")
        await self._assert_name_unique_under_parent(
            new_name, col.parent_key, exclude_key=coll_key
        )
        old_name = col.name
        if self._graph_build_running(old_name):
            raise ValueError(
                "A knowledge graph is being built for this collection; rename it after the "
                "build finishes."
            )
        col.name = new_name
        await self._source_store.upsert_collection(col)
        await self._cascade_collection_rename(coll_key, old_name, new_name)


    async def _cascade_collection_rename(self, coll_key: str, old_name: str, new_name: str) -> None:
        """文档、索引标签、笔记与图谱都按集合名字记录归属：改名后全部跟到新名字。"""
        doc_ids = await self._source_store.rename_collection_references(
            coll_key, old_name, new_name
        )
        for doc_id in doc_ids:
            await self._sync_milvus_collection_move(doc_id, new_name)
        # 别处还有同名集合时，旧名字的图谱仍属于它们，不搬。
        if any(c.name == old_name for c in await self._source_store.list_collections()):
            return
        if self._lightrag_registry is not None:
            self._lightrag_registry.rename_workspace(old_name, new_name)
        if self._index_compatibility is not None:
            self._index_compatibility.rename_lightrag_collection(old_name, new_name)
        logger.info(
            "Collection renamed %r -> %r: %d documents re-tagged", old_name, new_name, len(doc_ids)
        )


    async def repair_renamed_collections(self) -> int:
        """修复旧版改名留下的断链：文档记录的集合名已不存在、且它只属于一个本地集合时，
        按改名处理（文档、索引标签、笔记、图谱映射跟到该集合现在的名字）。返回修复的文档数。
        """
        collections = {c.coll_key: c for c in await self._source_store.list_collections()}
        names = {c.name for c in collections.values()}
        targets: dict[tuple[str, str], int] = {}
        for doc in await self._source_store.list_documents():
            if not doc.collection or doc.collection in names:
                continue
            local = [
                k for k in doc.collection_keys if k in collections and not collections[k].read_only
            ]
            if len(local) == 1:
                key = (local[0], doc.collection)
                targets[key] = targets.get(key, 0) + 1
        repaired = 0
        for (coll_key, old_name), count in targets.items():
            await self._cascade_collection_rename(coll_key, old_name, collections[coll_key].name)
            repaired += count
        if repaired:
            logger.info("Repaired %d documents left behind by earlier collection renames", repaired)
        return repaired


    async def merge_legacy_uncategorized(self) -> int:
        """旧版删除集合时把无归属的文档放进 `_uncategorized` 系统集合：并回默认集合并删掉它。

        幂等：没有该集合时什么都不做。返回迁回默认集合的文档数。
        """
        legacy = SYSTEM_COLLECTION_UNCATEGORIZED
        if await self._source_store.get_collection_by_name(legacy) is None:
            return 0
        moved = len(await self._source_store.list_documents(collection=legacy))
        await self._delete_collection_into_default(legacy)
        logger.info(
            "Merged %d documents from the legacy %r collection into %r",
            moved, legacy, self.default_collection_name(),
        )
        return moved


    async def move_collection(self, coll_key: str, new_parent_key: str = "") -> None:
        """移动本地集合到新父级（new_parent_key 为空=提升为顶层）。防环 + 只读校验。"""
        col = await self._assert_local_editable(coll_key)
        if new_parent_key:
            if new_parent_key == coll_key:
                raise ValueError("A collection cannot be moved under itself.")
            parent = await self._source_store.get_collection(new_parent_key)
            if parent is None:
                raise ValueError(f"Target parent collection not found: {new_parent_key}")
            if parent.origin is DocumentOrigin.ZOTERO:
                raise ReadOnlyError(
                    "Collections cannot be moved under a read-only Zotero collection."
                )
            descendants = await self._source_store.get_local_collection_descendants(coll_key)
            if new_parent_key in descendants:
                raise ValueError(
                    "A collection cannot be moved under its own descendant "
                    "(that would form a cycle)."
                )
        await self._assert_name_unique_under_parent(
            col.name, new_parent_key, exclude_key=coll_key
        )
        col.parent_key = new_parent_key
        await self._source_store.upsert_collection(col)


    async def delete_collection_by_key(self, coll_key: str) -> bool:
        """按 coll_key 删除本地集合：子集合提升到其父级，本级文档移除该归属，无归属的迁入默认集合。

        只读保护：Zotero 来源集合与默认集合禁止删除。返回 False 表示 coll_key 不存在。
        """
        col = await self._source_store.get_collection(coll_key)
        if col is None:
            return False
        await self._assert_local_editable(coll_key)
        self._assert_not_default_collection(col.name, "deleted")
        fallback = await self._ensure_default_collection()
        collections = {c.coll_key: c for c in await self._source_store.list_collections()}

        # 1) 子集合提升到被删节点的父级。
        for child in collections.values():
            if child.parent_key == coll_key:
                child.parent_key = col.parent_key
                await self._source_store.upsert_collection(child)

        # 2) 本级文档：移除该归属；无归属的落入默认集合。主归属指向被删集合时改到剩下的第一个归属，
        #    否则 documents.collection 会留着一个已不存在的名字。
        members = await self._source_store.list_documents_by_collection_key(
            coll_key, descendants=False
        )
        for doc in members:
            keys = [k for k in (doc.collection_keys or []) if k != coll_key]
            if not keys:
                keys = [fallback.coll_key]
            if doc.collection == col.name:
                primary = collections.get(keys[0])
                doc.collection = primary.name if primary is not None else fallback.name
                await self._source_store.update_document(doc)
                await self._mark_lightrag_pending(doc.doc_id, doc.collection)
                await self._sync_milvus_collection_move(doc.doc_id, doc.collection)
            await self._source_store.set_document_collections(doc.doc_id, keys)

        # 3) 清理该集合 name 关联的 LightRAG workspace（与既有按 name 清理一致）。
        if self._lightrag_registry is not None and self._lightrag_registry.has_workspace(col.name):
            try:
                await self._lightrag_registry.reset_workspace(col.name)
            except Exception as exc:
                logger.error("Failed to remove LightRAG workspace %s: %s", col.name, exc)
        if self._index_compatibility is not None:
            self._index_compatibility.remove_lightrag_collection(col.name)

        return await self._source_store.delete_collection_by_key(coll_key)


    async def list_documents(
        self, collection: str | None = None, tag: str | None = None
    ) -> list[SourceDocument]:
        """列出文档，可按集合与单标签过滤（AND）。"""
        return await self._source_store.list_documents(collection=collection, tag=tag)


    async def list_documents_by_collection_key(
        self, coll_key: str, *, descendants: bool = False
    ) -> list[SourceDocument]:
        """按 coll_key 列出归属文档（descendants=False 仅本级）。"""
        return await self._source_store.list_documents_by_collection_key(
            coll_key, descendants=descendants
        )


    async def list_scope_documents(self, collection: str) -> list[SourceDocument]:
        """一个集合「范围」内的文档：集合本身 + 全部子集合（按归属表，多归属去重）。

        文档列表、图谱就绪 / 构建、识图都用这一份，界面上列出的就是这些功能处理的文档。
        按名字找不到集合对象时（旧数据），退回按文档的主归属名筛。
        """
        col = await self._source_store.get_collection_by_name(collection)
        if col is not None:
            return await self._source_store.list_documents_by_collection_key(
                col.coll_key, descendants=True
            )
        return await self._source_store.list_documents(collection=collection)


    async def collection_doc_counts(self) -> dict[str, tuple[int, int]]:
        """集合树上的篇数：coll_key → (本级, 含全部子集合)，只数 active 文档。

        「含子集合」按文档去重，一篇论文同时在两个子集合里只算一次，与 `list_scope_documents`
        列出的篇数一致。没有文档的集合不出现在结果里。
        """
        parent_of = {
            c.coll_key: c.parent_key for c in await self._source_store.list_collections()
        }
        direct: dict[str, int] = {}
        members: dict[str, set[str]] = {}
        for doc in await self._source_store.list_documents():
            if doc.lifecycle_state != DocumentLifecycle.ACTIVE:
                continue
            for key in dict.fromkeys(doc.collection_keys):
                direct[key] = direct.get(key, 0) + 1
                seen: set[str] = set()
                node = key
                while node and node in parent_of and node not in seen:  # seen 防环
                    seen.add(node)
                    members.setdefault(node, set()).add(doc.doc_id)
                    node = parent_of[node]
        return {key: (direct.get(key, 0), len(ids)) for key, ids in members.items()}


    async def library_summary(self) -> dict[str, int]:
        """整个库的 active 论文数（左栏「全部文档」行；多归属只算一次）。"""
        docs = await self._source_store.list_documents()
        return {
            "document_count": sum(
                1 for d in docs if d.lifecycle_state == DocumentLifecycle.ACTIVE
            )
        }


    async def get_document(self, doc_id: str) -> SourceDocument | None:
        """取单个文档；不存在返回 None。"""
        return await self._source_store.get_document(doc_id)


    async def list_document_chunks(self, doc_id: str) -> list[DocumentChunk]:
        """列出单个文档的本地文本分块，供管理端展示摘要统计。

        只读、不取处理锁（P38）：导入或重建持锁期间照常可读。旧分块不在读时重切——
        启动时 `mark_stale_processing_documents_needs_reindex` 已把它们排进重建，重建时重切。
        """
        return await self._source_store.list_chunks(doc_id)


    async def get_document_markdown_content(self, doc_id: str) -> str | None:
        """读取文档制品包中的 clean.md；文档不存在返回 None。"""
        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            return None
        if doc.local_meta.get("processing_pending"):
            raise RuntimeError(f"Document processing recovery required: {doc_id}")
        rel_path = doc.markdown_rel_path or "clean.md"
        artifact_path = self._resolve_document_artifact_path(doc, rel_path)
        if artifact_path is None:
            raise FileNotFoundError(f"Markdown artifact not found for {doc_id}: {rel_path}")
        return await asyncio.to_thread(artifact_path.read_text, encoding="utf-8")


    async def get_document_footnotes(self, doc_id: str) -> list[dict[str, Any]] | None:
        """显式读取所有脚注（含无正文页面）；不触发重建，找不到文档返回 None。"""
        from dataclasses import asdict

        from engine.documents.artifact_provenance import load_provenance

        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            return None
        if doc.local_meta.get("processing_pending"):
            raise RuntimeError(f"Document processing recovery required: {doc_id}")
        path = self._resolve_document_artifact_path(doc, doc.markdown_rel_path or "clean.md")
        if path is None:
            return []
        _, notes = await asyncio.to_thread(load_provenance, path.parent)
        return [asdict(note) for note in notes]


    async def _load_fulltext_document(self, doc_id: str) -> tuple[SourceDocument, str]:
        """读出文档实体与整篇 clean.md；任一环节缺失统一转成可分类的领域异常。

        存在的理由：`get_document_markdown_content` 对「文档不存在」返回 None、对「制品丢失」
        抛 `FileNotFoundError`，两种失败形状不一。裸 `FileNotFoundError` 逃出 `ask()` 会在
        web 层变成 500——那是本函数顺带修掉的既有隐患。
        """
        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            raise FullTextDocumentUnavailableError(doc_id, "document_not_found")
        if doc.local_meta.get("processing_pending"):
            raise FullTextDocumentUnavailableError(doc_id, "processing_pending")
        try:
            content = await self.get_document_markdown_content(doc_id)
        except FileNotFoundError as exc:
            raise FullTextDocumentUnavailableError(doc_id, "artifact_missing") from exc
        if content is None:
            raise FullTextDocumentUnavailableError(doc_id, "document_not_found")
        artifact_path = self._resolve_document_artifact_path(
            doc, doc.markdown_rel_path or "clean.md"
        )
        if artifact_path is not None:
            from engine.documents.artifact_provenance import fulltext_with_notes

            content = await asyncio.to_thread(fulltext_with_notes, content, artifact_path.parent)
        return doc, content


    def _require_fulltext_confirmation(
        self,
        doc: SourceDocument,
        content: str,
        requested_chars: int,
        confirmed: bool,
    ) -> None:
        """全项目唯一的全文阈值比较点（ask 门禁与分页读门禁共用）。

        比较的是「本次实际会返回/送入多少字符」而不是调用方填的数字——所以对一篇 3000 字的
        文档请求 `max_chars=999999` 不会有任何摩擦，「低于阈值零摩擦」由此保证。
        """
        if confirmed or requested_chars <= _FULLTEXT_CONFIRM_THRESHOLD_CHARS:
            return
        raise FullTextConfirmationRequiredError(
            doc.doc_id,
            title=doc.title or doc.doc_id,
            total_chars=len(content),
            requested_chars=requested_chars,
            threshold_chars=_FULLTEXT_CONFIRM_THRESHOLD_CHARS,
            estimated_tokens=_est_context_tokens(content[:requested_chars]),
        )


    async def get_document_markdown_page(
        self,
        doc_id: str,
        *,
        start: int = 0,
        max_chars: int = 12000,
        confirmed: bool = False,
    ) -> dict[str, Any] | None:
        """按字符页读取 clean.md；文档不存在返回 None。

        契约（v1.1.1 起）：**没有字符硬上限**。`max_chars == 0` 表示「从 start 读到文末」。
        单次返回量超过 `_FULLTEXT_CONFIRM_THRESHOLD_CHARS` 且未 `confirmed` 时抛
        `FullTextConfirmationRequiredError`（询问而非失败，调用方确认后原样重发即可）。
        """
        if start < 0:
            raise ValueError("start must be zero or greater")
        if max_chars < 0:
            raise ValueError("max_chars must be zero or greater (0 reads to the end)")
        try:
            doc, content = await self._load_fulltext_document(doc_id)
        except FullTextDocumentUnavailableError as exc:
            if exc.reason == "document_not_found":
                return None
            raise
        bounded_start = min(start, len(content))
        end = len(content) if max_chars == 0 else min(len(content), bounded_start + max_chars)
        self._require_fulltext_confirmation(doc, content, end - bounded_start, confirmed)
        return {
            "doc_id": doc_id,
            "start": bounded_start,
            "end": end,
            "total_chars": len(content),
            "has_more": end < len(content),
            "content": content[bounded_start:end],
        }


    async def list_document_notes(self, doc_id: str) -> list[dict[str, Any]] | None:
        """列出某文档的本地笔记；字段兼容 Zotero note 形态。"""
        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            return None
        notes = await self._source_store.list_scoped_notes("document", doc.doc_id)
        return [_scoped_note_dict(note) for note in notes]


    async def create_document_note(
        self,
        doc_id: str,
        content: str,
        *,
        linked: bool = False,
        source: str = "manual",
        chat_conversation_id: str = "",
        chat_message_id: int | None = None,
    ) -> dict[str, Any] | None:
        """为文档创建一条 Zotero-shaped note；只写本地，不回写 Zotero。"""
        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            return None
        body = content.strip()
        note_html = _note_html(body)
        parent_item = doc.zotero_item_key or doc.attachment_key
        raw_zotero_json = {
            "itemType": "note",
            "note": note_html,
            "tags": [{"tag": tag} for tag in doc.tags],
            "collections": [doc.collection] if doc.collection else [],
        }
        if parent_item:
            raw_zotero_json["parentItem"] = parent_item
        if doc.attachment_key:
            raw_zotero_json["parentAttachment"] = doc.attachment_key
        note = ScopedNote(
            id=uuid.uuid4().hex,
            scope_type="document",
            scope_key=doc.doc_id,
            content=body,
            note_html=note_html,
            doc_id=doc.doc_id,
            library_id=doc.library_id,
            parent_item_key=doc.zotero_item_key,
            parent_attachment_key=doc.attachment_key,
            tags=list(doc.tags),
            collections=[doc.collection] if doc.collection else [],
            linked=linked,
            source=source,
            chat_conversation_id=chat_conversation_id,
            chat_message_id=chat_message_id,
            created_at=_now(),
            updated_at=_now(),
            raw_zotero_json=raw_zotero_json,
        )
        await self._source_store.add_scoped_note(note)
        return _scoped_note_dict(note)


    async def list_collection_notes(self, collection_name: str) -> list[dict[str, Any]] | None:
        """列出某集合的本地笔记。"""
        collections = {c.name: c for c in await self._source_store.list_collections()}
        if collection_name not in collections:
            return None
        notes = await self._source_store.list_scoped_notes("collection", collection_name)
        return [_scoped_note_dict(note) for note in notes]


    async def create_collection_note(
        self,
        collection_name: str,
        content: str,
        *,
        linked: bool = False,
        source: str = "manual",
        chat_conversation_id: str = "",
        chat_message_id: int | None = None,
    ) -> dict[str, Any] | None:
        """为集合创建一条本地 note，collections 字段优先使用 Zotero collection key。"""
        collections = {c.name: c for c in await self._source_store.list_collections()}
        collection = collections.get(collection_name)
        if collection is None:
            return None
        body = content.strip()
        note_html = _note_html(body)
        collection_key = collection.zotero_collection_key or collection.name
        raw_zotero_json = {
            "itemType": "note",
            "note": note_html,
            "collections": [collection_key] if collection_key else [],
            "tags": [],
        }
        note = ScopedNote(
            id=uuid.uuid4().hex,
            scope_type="collection",
            scope_key=collection.name,
            content=body,
            note_html=note_html,
            collection_name=collection.name,
            collections=[collection_key] if collection_key else [],
            linked=linked,
            source=source,
            chat_conversation_id=chat_conversation_id,
            chat_message_id=chat_message_id,
            created_at=_now(),
            updated_at=_now(),
            raw_zotero_json=raw_zotero_json,
        )
        await self._source_store.add_scoped_note(note)
        return _scoped_note_dict(note)


    def _resolve_document_artifact_path(self, doc: SourceDocument, rel_path: str) -> Path | None:
        candidates: list[Path] = []
        if self._managed_documents_dir is not None:
            candidates.append(self._managed_documents_dir / doc.doc_id / rel_path)
        candidates.append(Path(doc.file_path).parent / rel_path)
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return None


    async def document_biblio_meta(self, doc: SourceDocument | None) -> dict[str, Any]:
        """文档的书目字段（标题以外）：文档列表与回答引用用同一份。见 `document_biblio`。"""
        return await document_biblio(self._source_store, doc)


    async def _build_document_source_entry(
        self,
        doc_id: str,
        n: int,
        doc_cache: dict[str, SourceDocument | None],
        meta_cache: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        """把一个**文档**组装为带书目字段的 source dict（不含任何 chunk 专属字段）。

        单列这一层是为了全文检索：它的答案没有 chunk，但仍要走同一条 Harvard 引用机器。
        可行性在于 `citation_rendering.build_citation_refs` 只读书目键，从不碰 chunk_id。
        chunk 专属键（chunk_id/ordinal/text/metadata/pages）在此留空，由调用方覆盖。

        两级缓存按 doc_id 复用：同一文档命中多个 chunk 时，文档与书目元数据各只读一次
        （改造前是逐 chunk 各读一次，8 个 chunk 即 8 次存储往返）。
        """
        if doc_id not in doc_cache:
            doc_cache[doc_id] = await self.get_document(doc_id)
            meta_cache[doc_id] = await self.document_biblio_meta(doc_cache[doc_id])
        doc = doc_cache[doc_id]
        biblio = meta_cache.get(doc_id) or {}
        creators = biblio.get("creators") or []
        year = str(biblio.get("year") or "").strip()
        source: dict[str, Any] = {
            "n": n,
            "doc_id": doc_id,
            "document_id": doc_id,
            "title": doc.title if doc else doc_id,
            "chunk_id": "",
            "ordinal": 0,
            "text": "",
            "metadata": {},
            "pages": [],
            "page_labels": [],
            "origin": doc.origin.value if doc else "local",
            # 书目字段对 Zotero 与本地文档一视同仁（v1.1.0 前只有 Zotero 文档能拿到）。
            # abstract 刻意不带出——每行 chat_history 都会被它撑大。
            "creators": list(creators),
            "year": year,
            "venue": str(biblio.get("venue") or "").strip(),
            "doi": str(biblio.get("doi") or "").strip(),
            "url": str(biblio.get("url") or "").strip(),
            "item_type": str(biblio.get("item_type") or "").strip(),
        }
        # 既有键语义保持不变：`citation` 被 api.ask 的 deep-fallback 用来拼合成 prompt 的
        # source_labels，`author`/`year` 被 research_skill._build_citations 读取。
        first_author = str(creators[0]).split(",")[0].strip() if creators else ""
        source["author"] = first_author
        source["citation"] = " ".join(x for x in [first_author, year] if x).strip()
        return source


    async def _build_source_entry(
        self,
        chunk: DocumentChunk,
        n: int,
        doc_cache: dict[str, SourceDocument | None],
        meta_cache: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        """把一条召回 chunk 组装为带书目字段的 source dict（ask 与 agent 证据端点共用）。

        书目字段全部来自 `_build_document_source_entry`，这里只叠加 chunk 专属信息。
        """
        doc_id = chunk.doc_id
        source = await self._build_document_source_entry(doc_id, n, doc_cache, meta_cache)
        meta = chunk.metadata or {}
        source["chunk_id"] = chunk.chunk_id
        source["ordinal"] = chunk.ordinal
        source["text"] = chunk.text
        source["metadata"] = meta
        source["pages"] = meta.get("pages", [])
        source["page_labels"] = meta.get("page_labels", [])
        doc = doc_cache.get(doc_id)
        if doc and doc.origin is DocumentOrigin.ZOTERO:
            source["zotero_item_uri"] = meta.get("zotero_item_uri", "")
            source["zotero_pdf_uri"] = meta.get("zotero_pdf_uri", "")
        return source


    async def count_document_chunks(self, doc_id: str) -> int:
        """文档当前落盘的分块数；只读、不取处理锁、不触发旧分块重切（供文档列表）。

        旧分块的重切只在重建清洗时做（读操作一律不取处理锁，见 P38）。
        """
        return len(await self._source_store.list_chunks(doc_id))


    async def register_document(
        self,
        *,
        title: str,
        file_path: str,
        content_type: str,
        size_bytes: int,
        content_hash: str,
        collection: str,
        tags: list[str] | None = None,
    ) -> str:
        """登记一个原件（生成 doc_id），返回 doc_id。

        预览级登记：仅写入源库元数据。v0.3.0 起本操作委派 ingest_manager（含 PyMuPDF 抽取/分块）。
        不整体持处理锁（P38）：解析在锁外、子进程里进行，多篇上传可同时解析；
        `ingest()` 写库与下面的建索引各自取锁。
        """
        auto_index = True
        if self._config:
            auto_index = self._config.get_vector_db_config().auto_index_enabled

        if self._ingest_manager:
            # 上传/摄入进度（供统一进度面板）：parsing → indexing → done。
            job = IngestJob(title=title)
            job.start()
            self._ingest_job = job
            self._runtime_events.start(
                category="ingest",
                operation="document_ingest",
                operation_id=job.job_id,
                msg="Document ingest started",
                metadata={"collection": collection, "size_bytes": size_bytes},
            )
            self._runtime_events.progress(
                operation_id=job.job_id,
                category="ingest",
                operation="document_ingest",
                phase=INGEST_STAGE_PARSING,
                percent=job.progress_percent(),
                msg="Parsing the document and building structured artifacts",
            )
            logger.info("Document ingest start: title=%r collection=%r", title, collection)
            try:
                doc_id = await self._ingest_manager.ingest(
                    title=title,
                    file_path=file_path,
                    content_type=content_type,
                    size_bytes=size_bytes,
                    collection=collection,
                    tags=tags,
                )
            except Exception as exc:
                job.recent_error = str(exc)
                job.finish(INGEST_ERROR)
                logger.error("Document ingest failed for %r: %s", title, exc, exc_info=True)
                self._runtime_events.fail(
                    operation_id=job.job_id,
                    category="ingest",
                    operation="document_ingest",
                    msg="Document ingest failed",
                    error=exc,
                )
                raise
            job.doc_id = doc_id
            job.set_stage(INGEST_STAGE_INDEXING)
            self._runtime_events.progress(
                operation_id=job.job_id,
                category="ingest",
                operation="document_ingest",
                phase=INGEST_STAGE_INDEXING,
                percent=job.progress_percent(),
                msg="Document parsed; updating the search index",
                metadata={"doc_id": doc_id},
            )
            # 同步写入 Milvus 向量库（仅在 auto_index_enabled=True 时执行；嵌入计算在锁外完成）
            await self._index_uploaded_document(job, doc_id, collection, auto_index)
            job.finish(INGEST_SUCCESS)
            self._runtime_events.finish(
                operation_id=job.job_id,
                category="ingest",
                operation="document_ingest",
                msg="Document ingest finished",
                metadata={"doc_id": doc_id, "collection": collection},
            )
            logger.info("Document ingest done: doc_id=%s title=%r", doc_id, title)
            return doc_id
        return await self._register_document_without_ingest(
            title=title, file_path=file_path, content_type=content_type,
            size_bytes=size_bytes, content_hash=content_hash, collection=collection, tags=tags,
        )


    async def _index_uploaded_document(
        self, job: IngestJob, doc_id: str, collection: str, auto_index: bool
    ) -> None:
        """上传后的建索引与标记：先在锁外计算嵌入向量，再拿处理锁写向量库与更新状态（P38）。"""
        if auto_index and self._config and self._milvus_index_is_compatible():
            vdb = self._config.get_vector_db_config()
            if vdb.backend == "milvus" and self._vector_store and self._embedding_provider:
                try:
                    chunks = await self._source_store.list_chunks(doc_id)
                    embeddings = (
                        await self._embed_chunks_with_retry(
                            chunks, context=f"auto upload: doc={doc_id}"
                        )
                        if chunks
                        else []
                    )
                    async with self._processing_lock:
                        committed = await self._commit_uploaded_document_vectors(
                            doc_id, chunks, embeddings, collection
                        )
                        if committed:
                            await self._mark_lightrag_pending(doc_id, collection)
                except Exception as exc:
                    logger.error(
                        "Milvus indexing failed after retries for %s: %s",
                        doc_id,
                        exc,
                        exc_info=True,
                    )
                    async with self._processing_lock:
                        if await self._source_store.get_document(doc_id) is not None:
                            await self._mark_document_needs_reindex(doc_id)
                            await self._mark_lightrag_pending(doc_id, collection)
                    self._runtime_events.emit(
                        category="ingest",
                        operation="document_ingest",
                        status="error",
                        level="ERROR",
                        msg="Document ingested, but automatic Milvus indexing failed",
                        metadata={
                            "operation_id": job.job_id,
                            "doc_id": doc_id,
                            "phase": INGEST_STAGE_INDEXING,
                            "error": str(exc),
                        },
                    )
                return
        async with self._processing_lock:
            if not auto_index or (
                self._config
                and self._config.get_vector_db_config().backend == "milvus"
                and not self._milvus_index_is_compatible()
            ):
                await self._mark_document_needs_reindex(doc_id)
            await self._mark_lightrag_pending(doc_id, collection)


    async def _commit_uploaded_document_vectors(
        self,
        doc_id: str,
        chunks: list[DocumentChunk],
        embeddings: list[list[float]],
        collection: str,
    ) -> bool:
        """拿锁校验文档与分块未在计算向量期间变更后写入向量库（调用方持处理锁）。"""
        if await self._source_store.get_document(doc_id) is None:
            return False
        current_chunks = await self._source_store.list_chunks(doc_id)
        if [c.chunk_id for c in current_chunks] != [c.chunk_id for c in chunks]:
            return True
        if not chunks:
            if self._vector_store is not None:
                await self._vector_store.retain_document_chunks(doc_id, frozenset())
        else:
            await self._upsert_vectors_with_retry(
                chunks, embeddings, collection=collection, context=f"auto upload: doc={doc_id}"
            )
            if self._vector_store is not None:
                await self._vector_store.retain_document_chunks(
                    doc_id, frozenset(c.chunk_id for c in chunks)
                )
        await self._clear_document_needs_reindex(doc_id)
        return True


    @serialized_processing
    async def _register_document_without_ingest(
        self,
        *,
        title: str,
        file_path: str,
        content_type: str,
        size_bytes: int,
        content_hash: str,
        collection: str,
        tags: list[str] | None,
    ) -> str:
        """没有 ingest_manager 时（测试 / 极简装配）只登记元数据。"""
        doc_id = uuid.uuid4().hex
        await self._source_store.add_document(
            SourceDocument(
                doc_id=doc_id,
                title=title,
                file_path=file_path,
                content_type=content_type,
                size_bytes=size_bytes,
                content_hash=content_hash,
                collection=collection,
                tags=list(tags or []),
                created_at=_now(),
                updated_at=_now(),
            )
        )
        await self._mark_lightrag_pending(doc_id, collection)
        return doc_id


    async def classify_document(
        self, doc_id: str, *, collection: str | None = None, tags: list[str] | None = None
    ) -> bool:
        """调整文档的集合/标签（手动分类）。返回 False 表示 doc_id 不存在。

        仅改动传入的维度：collection/tags 为 None 时该维度保持不变。
        """
        old_doc = await self._source_store.get_document(doc_id)
        if old_doc is None:
            return False
        _assert_doc_writable(old_doc)
        old_collection = old_doc.collection
        if (
            collection is not None
            and collection != old_collection
            and self._lightrag_registry
            and self._lightrag_index_is_compatible(old_collection)
        ):
            try:
                await self._lightrag_registry.delete_doc(old_doc.collection, doc_id)
                logger.info(
                    "LightRAG old workspace delete completed before moving doc %s from %s to %s",
                    doc_id,
                    old_collection,
                    collection,
                )
            except Exception as exc:
                logger.error("LightRAG document move delete failed for %s: %s", doc_id, exc)
                self._mark_lightrag_collection_incompatible(old_collection)

        if self._category_manager:
            updated = await self._category_manager.classify_document(
                doc_id, collection=collection, tags=tags
            )
            if updated and collection is not None and collection != old_collection:
                await self._mark_lightrag_pending(doc_id, collection)
                await self._sync_milvus_collection_move(doc_id, collection)
            return updated

        doc = old_doc
        if doc is None:
            return False
        if collection is not None:
            doc.collection = collection
        if tags is not None:
            doc.tags = tags
        doc.updated_at = _now()
        updated = await self._source_store.update_document(doc)
        if updated and collection is not None and collection != old_collection:
            await self._mark_lightrag_pending(doc_id, collection)
            await self._sync_milvus_collection_move(doc_id, collection)
        return updated


    async def update_document_meta(
        self, doc_id: str, meta: dict[str, Any]
    ) -> SourceDocument | None:
        """更新本地文档的富元数据（作者、年份、期刊、DOI 等）。

        仅限 origin=LOCAL 文档；Zotero 文档元数据由同步管道维护，不允许手动覆盖。
        返回 None 表示文档不存在或不可编辑。
        """
        doc = await self._source_store.get_document(doc_id)
        if doc is None or doc.origin != DocumentOrigin.LOCAL:
            return None
        allowed = {"title", "creators", "year", "venue", "doi", "url", "abstract"}
        cleaned: dict[str, Any] = {k: v for k, v in meta.items() if k in allowed}
        # 归一化两个易脏字段：前端曾把 creators 写成换行拼接的字符串、year 写成整数。
        # Harvard 渲染层本身能吃下这些形态，这里做纵深防御，让落库形态保持一致。
        if "creators" in cleaned:
            raw_creators = cleaned["creators"]
            if isinstance(raw_creators, str):
                cleaned["creators"] = [
                    part.strip()
                    for line in raw_creators.split("\n")
                    for part in line.split(";")
                    if part.strip()
                ]
            elif isinstance(raw_creators, (list, tuple)):
                cleaned["creators"] = [
                    str(item).strip() for item in raw_creators if str(item).strip()
                ]
            else:
                cleaned["creators"] = []
        if "year" in cleaned:
            cleaned["year"] = str(cleaned["year"] or "").strip()
        # 只换书目字段，处理状态（processing_version、图数量、扫描页……）原样保留：整个替换掉会让
        # 改过书目的文档在下次启动时被当成旧版本重新处理（P40）。
        doc.local_meta = {
            **{k: v for k, v in (doc.local_meta or {}).items() if k not in allowed},
            **cleaned,
        }
        if "title" in cleaned and cleaned["title"]:
            doc.title = str(cleaned["title"])
        doc.updated_at = _now()
        await self._source_store.update_document(doc)
        return doc


    @serialized_processing
    async def delete_document(self, doc_id: str) -> bool:
        """删除文档、图谱贡献、远端镜像和插件托管原件。

        只读保护：Zotero 同步来源（origin=zotero）禁止用户侧删除（仅 Zotero Pull 可变更）。
        """
        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            return False
        _assert_doc_writable(doc)

        chunks = await self._source_store.list_chunks(doc_id)
        if self._lightrag_registry is not None and self._lightrag_index_is_compatible(
            doc.collection
        ):
            try:
                await self._lightrag_registry.delete_doc(doc.collection, doc_id)
            except Exception as exc:
                logger.error("LightRAG document delete failed for %s: %s", doc_id, exc)
                self._mark_lightrag_collection_incompatible(doc.collection)
        records = [
            record
            for record in await self._source_store.list_sync_records()
            if record.doc_id == doc_id and record.remote_ref
        ]
        for record in records:
            target = self._sync_targets.get(record.target)
            if target is None:
                continue
            try:
                await target.delete(record.remote_ref or "")
            except Exception as exc:
                logger.warning("Failed to delete remote mirror %s: %s", record.remote_ref, exc)

        if self._config:
            vdb = self._config.get_vector_db_config()
            if vdb.backend == "milvus" and self._milvus_index_is_compatible():
                chunk_ids = [c.chunk_id for c in chunks]
                if chunk_ids:
                    try:
                        assert self._vector_store is not None
                        await self._vector_store.delete_chunks(chunk_ids)
                    except Exception as exc:
                        logger.error("Milvus document delete failed for %s: %s", doc_id, exc)

        deleted = await self._source_store.delete_document(doc_id)
        if deleted:
            self._unlink_managed_document(doc.file_path, doc.doc_id)
        return deleted


    @serialized_processing
    async def reextract_document(self, doc_id: str) -> dict:
        """从制品包中已存储的原件重新提取 Markdown，覆写 clean.md/pages.json，并重新分块。

        适用于提取代码升级后修复已摄入文档的陈旧内容（如 ignore_alpha=True 修复后）。
        返回 {"chunk_count": int, "converter_version": str}。
        """
        if self._ingest_manager is None:
            raise RuntimeError("IngestManager not configured")
        result = await self._ingest_manager.reextract_document(doc_id)
        await self._mark_document_needs_reindex(doc_id)
        return result


    def _doc_needs_pdf_reextract(self, doc: SourceDocument) -> bool:
        checker = getattr(self._ingest_manager, "needs_pdf_reextract", None)
        return bool(callable(checker) and checker(doc))


    @serialized_processing
    async def reprocess_documents_with_stale_cleaning(
        self, *, dry_run: bool = False,
    ) -> dict[str, Any]:
        """手动重抽取旧 PDF 并索引；版本按文档元数据比较，失败索引下次继续。

        dry_run 只列待处理 PDF，不读 chunks、不触发隐式重切。逐篇更新当前数据，
        不提供全库原子发布或断点任务；原始 PDF 保留，失败记录不阻止后续文档。
        """
        if self._ingest_manager is None:
            raise RuntimeError("IngestManager not configured")

        from engine.documents.artifact_provenance import PROCESSING_VERSION

        docs = await self._source_store.list_documents()
        if dry_run:
            return {"dry_run": True, "document_ids": [
                d.doc_id for d in docs
                if (d.content_type == "application/pdf" or d.file_path.lower().endswith(".pdf"))
                and (d.local_meta.get("processing_version") != PROCESSING_VERSION
                     or d.needs_reindex or d.local_meta.get("processing_pending")
                     or self._doc_needs_pdf_reextract(d))
            ]}
        reprocessed: list[str] = []
        skipped_already_new: list[str] = []
        skipped_not_pdf: list[str] = []
        failed: list[dict[str, str]] = []
        pending_reindex: list[str] = []

        for doc in docs:
            current = (doc.local_meta.get("processing_version") == PROCESSING_VERSION
                       and not doc.local_meta.get("processing_pending")
                       and not self._doc_needs_pdf_reextract(doc))
            if current and not doc.needs_reindex:
                skipped_already_new.append(doc.doc_id)
                continue
            if doc.content_type != "application/pdf" and not doc.file_path.lower().endswith(".pdf"):
                skipped_not_pdf.append(doc.doc_id)
                continue
            try:
                if not current:
                    await self.reextract_document(doc.doc_id)
            except Exception as exc:
                logger.error("Reprocess failed for %s: %s", doc.doc_id, exc, exc_info=True)
                failed.append({"doc_id": doc.doc_id, "error": str(exc)})
                continue

            if (doc.lifecycle_state == DocumentLifecycle.ACTIVE
                    and self._vector_store is not None and self._embedding_provider is not None
                    and (self._config is None or self._milvus_index_is_compatible())):
                try:
                    await self._index_document_chunks_with_retry(
                        doc.doc_id, doc.collection, context="one-time cleaning reprocess"
                    )
                    await self._clear_document_needs_reindex(doc.doc_id)
                except Exception as exc:
                    logger.error(
                        "Re-index failed for %s after reprocessing: %s",
                        doc.doc_id, exc, exc_info=True,
                    )
                    failed.append({"doc_id": doc.doc_id, "error": f"reindex failed: {exc}"})
                    continue
            latest = await self._source_store.get_document(doc.doc_id)
            if latest is not None and latest.needs_reindex:
                pending_reindex.append(doc.doc_id)
            reprocessed.append(doc.doc_id)
            logger.info(
                "Reprocessed %s with new cleaning rules (%d/%d done)",
                doc.doc_id, len(reprocessed), len(docs),
            )

        return {
            "total_documents": len(docs),
            "reprocessed": reprocessed,
            "pending_reindex": pending_reindex,
            "skipped_already_new": skipped_already_new,
            "skipped_not_pdf": skipped_not_pdf,
            "failed": failed,
        }


    def get_active_ingest_job(self) -> dict[str, Any] | None:
        """返回当前需展示的文档摄入任务快照（running/error 返回，success/无任务 → None）。"""
        job = self._ingest_job
        if job is None or job.status == INGEST_SUCCESS:
            return None
        return job.to_dict()


    def _unlink_managed_document(self, file_path: str, doc_id: str = "") -> None:
        """删除制品包：移除 library/<document_id>/ 整个目录（含 clean.md/pages.json/meta.json）。

        安全边界：doc_id 仅允许删除 managed 根的直属子目录；linked 原件在根外不删除，
        但其 library/<document_id>/ 派生制品仍会清理。
        """
        if self._managed_documents_dir is None:
            return
        import shutil

        managed_root = self._managed_documents_dir.resolve()
        if doc_id:
            try:
                bundle = (managed_root / doc_id).resolve()
                if bundle.parent == managed_root:
                    shutil.rmtree(bundle, ignore_errors=True)
            except OSError as exc:
                logger.warning("Failed to remove managed bundle %s: %s", doc_id, exc)
        try:
            path = Path(file_path).resolve()
            path.relative_to(managed_root)
            bundle_dir = path.parent
            # 仅当 parent 是 managed 根下的子目录（制品包目录）时整体删除。
            if bundle_dir != managed_root and bundle_dir.parent == managed_root:
                shutil.rmtree(bundle_dir, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        except (OSError, ValueError) as exc:
            logger.warning("Failed to remove managed document %s: %s", file_path, exc)


__all__ = [
    "SYSTEM_COLLECTION_UNCATEGORIZED",
    "DocumentService",
    "_assert_doc_writable",
    "_est_context_tokens",
    "_note_html",
    "_scoped_note_dict",
]
