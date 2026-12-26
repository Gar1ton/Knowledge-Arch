"""源文档库的核心内存实现（无 I/O，供接口对换测试）。

按表组与 `sqlite.py` 对齐拆分，组合挂载各表组内存 mixin。
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING

from engine.domain.models import DocumentLifecycle
from engine.domain.processing_meta import PROCESSING_META_KEYS
from engine.storage.base import SourceDocumentStore
from engine.storage.chat_notes_memory import InMemoryChatNotesMixin
from engine.storage.external_memory import InMemoryToolLedgerMixin
from engine.storage.figures_memory import InMemoryFigureMixin
from engine.storage.graph_memory import InMemoryGraphMixin
from engine.storage.imports_memory import InMemoryImportLedgerMixin
from engine.storage.notion_memory import InMemoryNotionMixin
from engine.storage.sqlite_helpers import _new_local_coll_key
from engine.storage.zotero_memory import InMemoryZoteroMixin

if TYPE_CHECKING:
    from engine.domain.figures import DocumentFigure
    from engine.domain.models import (
        Collection,
        ConsoleScopeState,
        DocumentChunk,
        NotionEntityRecord,
        NotionOutboxItem,
        PageChunk,
        ScopedNote,
        SourceDocument,
        SyncRecord,
        SyncTargetKind,
        ZoteroAttachment,
        ZoteroCollection,
        ZoteroItem,
        ZoteroLibrary,
        ZoteroTag,
    )


class InMemorySourceDocumentStore(
    InMemoryGraphMixin,
    InMemoryNotionMixin,
    InMemoryChatNotesMixin,
    InMemoryZoteroMixin,
    InMemoryFigureMixin,
    InMemoryToolLedgerMixin,
    InMemoryImportLedgerMixin,
    SourceDocumentStore,
):
    """纯内存的 SourceDocumentStore，确定性、无网络/磁盘。"""

    def __init__(self) -> None:
        self._collections: dict[str, Collection] = {}  # keyed by coll_key
        self._doc_collections: dict[str, list[str]] = {}  # doc_id → coll_keys
        self._documents: dict[str, SourceDocument] = {}
        self._chunks: dict[str, list[DocumentChunk]] = {}
        self._figures: dict[str, list[DocumentFigure]] = {}
        self._web_captures: dict = {}
        self._web_calls: dict = {}
        self._web_citations: dict = {}
        self._paper_imports: dict = {}
        self._zotero_pushes: dict = {}
        self._sync_records: dict[tuple[str, SyncTargetKind], SyncRecord] = {}
        self._notion_entities: dict[tuple[str, str], NotionEntityRecord] = {}
        self._notion_outbox: dict[str, NotionOutboxItem] = {}
        self._notion_scan_cursors: dict[str, str] = {}
        self._lightrag_status: dict[str, dict[str, str]] = {}
        self._build_jobs: dict[str, dict] = {}
        self._codex_graph_tasks: dict[str, dict] = {}
        # Zotero 镜像 + 页面 provenance（key 均含 library_id 命名空间）
        self._zlibraries: dict[str, ZoteroLibrary] = {}
        self._zcollections: dict[tuple[str, str], ZoteroCollection] = {}
        self._zitems: dict[tuple[str, str], ZoteroItem] = {}
        self._zattachments: dict[tuple[str, str], ZoteroAttachment] = {}
        self._zcollection_items: set[tuple[str, str, str]] = set()  # (lib, coll_key, item_key)
        self._zitem_tags: dict[tuple[str, str], list[ZoteroTag]] = {}
        self._zrelations: set[tuple[str, str, str, str]] = set()
        self._source_account_bindings: dict[str, dict[str, str]] = {}
        self._zotero_account_identities: dict[str, dict[str, str]] = {}
        self._page_chunks: dict[str, list[PageChunk]] = {}
        self._notes: dict[str, ScopedNote] = {}
        self._chat_history: dict[str, list[dict]] = {}
        self._chat_id_seq = 1
        self._console_scope_states: dict[tuple[str, str], ConsoleScopeState] = {}


    async def rename_collection_references(
        self, coll_key: str, old_name: str, new_name: str
    ) -> list[str]:
        doc_ids = sorted(
            doc_id
            for doc_id, keys in self._doc_collections.items()
            if coll_key in keys
            and doc_id in self._documents
            and self._documents[doc_id].collection == old_name
        )
        for doc_id in doc_ids:
            self._documents[doc_id].collection = new_name
            status = self._lightrag_status.get(doc_id)
            if status and status.get("collection") == old_name:
                status["collection"] = new_name
        for note in self._notes.values():
            if note.scope_type == "collection" and note.scope_key == old_name:
                note.scope_key = new_name
                note.collection_name = new_name
        for record in (*self._build_jobs.values(), *self._codex_graph_tasks.values()):
            if record.get("collection") == old_name:
                record["collection"] = new_name
        return doc_ids


    async def upsert_collection(self, collection: Collection) -> None:
        coll_key = collection.coll_key
        if not coll_key:
            # 兼容旧调用：按 (name, parent_key) 复用现有 key，否则发放新 local key。
            match = next(
                (
                    c.coll_key
                    for c in self._collections.values()
                    if c.name == collection.name and c.parent_key == collection.parent_key
                ),
                None,
            )
            coll_key = match or _new_local_coll_key()
            collection.coll_key = coll_key
        self._collections[coll_key] = copy.deepcopy(collection)


    async def get_collection(self, coll_key: str) -> Collection | None:
        c = self._collections.get(coll_key)
        return copy.deepcopy(c) if c is not None else None


    async def get_collection_by_name(self, name: str) -> Collection | None:
        matches = sorted(
            (c for c in self._collections.values() if c.name == name),
            key=lambda c: c.coll_key,
        )
        return copy.deepcopy(matches[0]) if matches else None


    async def list_collections(self) -> list[Collection]:
        return [copy.deepcopy(c) for c in sorted(self._collections.values(), key=lambda c: c.name)]


    async def get_local_collection_descendants(self, coll_key: str) -> list[str]:
        if coll_key not in self._collections:
            return []
        result = [coll_key]
        frontier = [coll_key]
        while frontier:
            current = frontier.pop()
            for c in self._collections.values():
                if c.parent_key == current and c.coll_key not in result:
                    result.append(c.coll_key)
                    frontier.append(c.coll_key)
        return result


    async def delete_collection(self, name: str) -> bool:
        match = next((k for k, c in self._collections.items() if c.name == name), None)
        if match is None:
            return False
        del self._collections[match]
        return True


    async def delete_collection_by_key(self, coll_key: str) -> bool:
        return self._collections.pop(coll_key, None) is not None


    async def move_documents_to_collection(self, from_name: str, to_name: str) -> int:
        from_coll = await self.get_collection_by_name(from_name)
        to_coll = await self.get_collection_by_name(to_name)
        count = 0
        for doc in self._documents.values():
            if doc.collection == from_name:
                doc.collection = to_name
                count += 1
        if from_coll and to_coll:
            for doc_id, keys in self._doc_collections.items():
                self._doc_collections[doc_id] = list(
                    dict.fromkeys(
                        to_coll.coll_key if k == from_coll.coll_key else k for k in keys
                    )
                )
        return count


    async def set_document_collections(self, doc_id: str, coll_keys: list[str]) -> None:
        self._doc_collections[doc_id] = list(dict.fromkeys(coll_keys))


    async def list_document_collection_keys(self, doc_id: str) -> list[str]:
        return list(self._doc_collections.get(doc_id, []))


    async def list_documents_by_collection_key(
        self, coll_key: str, *, descendants: bool = False
    ) -> list[SourceDocument]:
        keys = (
            set(await self.get_local_collection_descendants(coll_key))
            if descendants
            else {coll_key}
        )
        matched = [
            d
            for d in self._documents.values()
            if keys & set(self._doc_collections.get(d.doc_id, []))
        ]
        ordered = sorted(matched, key=lambda d: (d.created_at is None, d.created_at, d.doc_id))
        return [self._with_keys(d) for d in ordered]


    def _with_keys(self, doc: SourceDocument) -> SourceDocument:
        """返回带多归属 collection_keys 回填的深拷贝。"""
        out = copy.deepcopy(doc)
        out.collection_keys = list(self._doc_collections.get(doc.doc_id, []))
        return out


    async def _sync_doc_memberships(self, document: SourceDocument) -> None:
        keys = list(dict.fromkeys(document.collection_keys))
        if not keys and document.collection:
            primary = await self.get_collection_by_name(document.collection)
            if primary:
                keys = [primary.coll_key]
        self._doc_collections[document.doc_id] = keys


    async def list_pending_reindex_documents(self) -> list[SourceDocument]:
        import copy

        pending = [d for d in self._documents.values() if d.needs_reindex]
        return [
            copy.deepcopy(d)
            for d in sorted(pending, key=lambda d: (d.created_at is None, d.created_at, d.doc_id))
        ]


    async def add_document(self, document: SourceDocument) -> None:
        if document.doc_id in self._documents:
            raise ValueError(f"duplicate doc_id: {document.doc_id}")
        self._documents[document.doc_id] = copy.deepcopy(document)
        await self._sync_doc_memberships(document)


    async def get_document(self, doc_id: str) -> SourceDocument | None:
        doc = self._documents.get(doc_id)
        return self._with_keys(doc) if doc is not None else None


    async def list_documents(
        self, collection: str | None = None, tag: str | None = None
    ) -> list[SourceDocument]:
        docs = self._documents.values()
        if collection is not None:
            docs = [d for d in docs if d.collection == collection]
        if tag is not None:
            docs = [d for d in docs if tag in d.tags]
        ordered = sorted(docs, key=lambda d: (d.created_at is None, d.created_at, d.doc_id))
        return [self._with_keys(d) for d in ordered]


    async def update_document(self, document: SourceDocument) -> bool:
        if document.doc_id not in self._documents:
            return False
        self._documents[document.doc_id] = copy.deepcopy(document)
        await self._sync_doc_memberships(document)
        return True


    async def delete_document(self, doc_id: str) -> bool:
        if doc_id not in self._documents:
            return False
        self._chunks.pop(doc_id, None)  # 先删分块
        self._figures.pop(doc_id, None)
        self._doc_collections.pop(doc_id, None)
        self._page_chunks.pop(doc_id, None)
        self._notes = {
            note_id: note
            for note_id, note in self._notes.items()
            if note.scope_type != "document" or note.scope_key != doc_id
        }
        self._sync_records = {
            key: record for key, record in self._sync_records.items() if key[0] != doc_id
        }
        self._lightrag_status.pop(doc_id, None)
        del self._documents[doc_id]  # 再删文档
        return True


    async def commit_document_processing(
        self, document: SourceDocument, chunks: list[DocumentChunk], pages: list[PageChunk],
    ) -> None:
        if document.doc_id not in self._documents:
            raise FileNotFoundError(document.doc_id)
        updated = copy.deepcopy(self._documents[document.doc_id])
        updated.converter = document.converter
        updated.converter_version = document.converter_version
        updated.needs_reindex = True
        for key in PROCESSING_META_KEYS:
            if key in document.local_meta:
                updated.local_meta[key] = document.local_meta[key]
        updated.local_meta.pop("processing_pending", None)
        new_chunks, new_pages = copy.deepcopy(chunks), copy.deepcopy(pages)
        self._documents[document.doc_id] = updated
        self._chunks[document.doc_id] = new_chunks
        self._page_chunks[document.doc_id] = new_pages


    async def replace_chunks(self, doc_id: str, chunks: list[DocumentChunk]) -> None:
        self._chunks[doc_id] = [copy.deepcopy(c) for c in chunks]


    async def list_chunks(self, doc_id: str) -> list[DocumentChunk]:
        chunks = self._chunks.get(doc_id, [])
        ordered = sorted(chunks, key=lambda c: c.ordinal)
        return [copy.deepcopy(c) for c in ordered]


    async def get_corpus_stats(self) -> dict[str, int]:
        active_documents = [
            doc
            for doc in self._documents.values()
            if doc.lifecycle_state is DocumentLifecycle.ACTIVE
        ]
        pending_reindex = sum(1 for doc in active_documents if doc.needs_reindex)
        return {
            "document_count": len(active_documents),
            "pending_reindex_count": pending_reindex,
            "chunk_count": sum(
                len(self._chunks.get(doc.doc_id, [])) for doc in active_documents
            ),
        }


    async def get_sync_record(self, doc_id: str, target: SyncTargetKind) -> SyncRecord | None:
        rec = self._sync_records.get((doc_id, target))
        return copy.deepcopy(rec) if rec is not None else None


    async def upsert_sync_record(self, record: SyncRecord) -> None:
        self._sync_records[(record.doc_id, record.target)] = copy.deepcopy(record)


    async def list_sync_records(self, target: SyncTargetKind | None = None) -> list[SyncRecord]:
        recs = self._sync_records.values()
        if target is not None:
            recs = [r for r in recs if r.target == target]
        ordered = sorted(recs, key=lambda r: (r.synced_at is None, r.synced_at, r.doc_id))
        return [copy.deepcopy(r) for r in ordered]


    async def replace_page_chunks(
        self, document_id: str, page_chunks: list[PageChunk]
    ) -> None:
        self._page_chunks[document_id] = [copy.deepcopy(pc) for pc in page_chunks]


    async def list_page_chunks(self, document_id: str) -> list[PageChunk]:
        pcs = self._page_chunks.get(document_id, [])
        ordered = sorted(pcs, key=lambda pc: pc.page)
        return [copy.deepcopy(pc) for pc in ordered]


__all__ = ["InMemorySourceDocumentStore"]
