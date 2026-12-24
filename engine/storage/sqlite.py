"""源文档库的核心 SQLite 持久化实现（collections / documents / chunks / sync_records）。

非核心表组已按业务表拆分为独立模块并组合挂载：
- `graph_sqlite.py`（兼由 `engine/graph/store.py` 独立导出）
- `notion_sqlite.py`（兼由 `engine/notion/store.py` 独立导出）
- `zotero_sqlite.py`、`chat_notes_sqlite.py`、`figures_sqlite.py` 等
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from engine.domain.models import (
    Collection,
    DocumentChunk,
    DocumentLifecycle,
    DocumentOrigin,
    PageChunk,
    SourceDocument,
    SyncRecord,
    SyncStatus,
    SyncTargetKind,
)
from engine.storage.base import (
    SourceDocumentStore,
    _exact_snippet,
    _matched_exact_terms,
    _normalize_exact_terms,
)
from engine.storage.chat_notes_sqlite import SQLiteChatNotesMixin
from engine.storage.external_sqlite import SQLiteToolLedgerMixin
from engine.storage.figures_sqlite import SQLiteFigureMixin
from engine.storage.graph_sqlite import SQLiteGraphMixin
from engine.storage.imports_sqlite import SQLiteImportLedgerMixin
from engine.storage.notion_sqlite import SQLiteNotionMixin
from engine.storage.search_index import index_chunks
from engine.storage.sqlite_helpers import (
    _format_dt,
    _loads_dict,
    _loads_list,
    _locked_write,
    _new_local_coll_key,
    _parse_dt,
)
from engine.storage.zotero_sqlite import SQLiteZoteroMixin

if TYPE_CHECKING:
    import aiosqlite

# 文档列清单（唯一真相源，杜绝多处 SELECT 列错位）。
_DOC_COLUMNS = (
    "doc_id, title, file_path, content_type, size_bytes, content_hash, collection, tags, "
    "created_at, updated_at, needs_reindex, library_id, zotero_item_key, attachment_key, "
    "origin, read_only, zotero_version, markdown_rel_path, pages_rel_path, "
    "converter, converter_version, lifecycle_state, last_synced_at, local_meta"
)


def _row_to_document(row: tuple) -> SourceDocument:
    """把 documents 表一行（列顺序同 _DOC_COLUMNS）映射为领域对象。"""
    return SourceDocument(
        doc_id=row[0],
        title=row[1],
        file_path=row[2],
        content_type=row[3],
        size_bytes=row[4],
        content_hash=row[5],
        collection=row[6],
        tags=_loads_list(row[7]),
        created_at=_parse_dt(row[8]),
        updated_at=_parse_dt(row[9]),
        needs_reindex=bool(row[10]),
        library_id=row[11],
        zotero_item_key=row[12],
        attachment_key=row[13],
        origin=DocumentOrigin(row[14]),
        read_only=bool(row[15]),
        zotero_version=row[16],
        markdown_rel_path=row[17],
        pages_rel_path=row[18],
        converter=row[19],
        converter_version=row[20],
        lifecycle_state=DocumentLifecycle(row[21]),
        last_synced_at=_parse_dt(row[22]),
        local_meta=_loads_dict(row[23]),
    )



class SQLiteSourceDocumentStore(
    SQLiteGraphMixin,
    SQLiteNotionMixin,
    SQLiteChatNotesMixin,
    SQLiteZoteroMixin,
    SQLiteFigureMixin,
    SQLiteToolLedgerMixin,
    SQLiteImportLedgerMixin,
    SourceDocumentStore,
):
    """基于 SQLite/aiosqlite 的生产 SourceDocumentStore 实现。"""

    _COLL_COLUMNS = (
        "coll_key, name, description, created_at, origin, zotero_collection_key, "
        "read_only, parent_key, library_id"
    )

    def __init__(self, db: aiosqlite.Connection) -> None:
        self._db = db
        self._write_lock = asyncio.Lock()


    @staticmethod
    def _row_to_collection(row: tuple) -> Collection:
        return Collection(
            coll_key=row[0],
            name=row[1],
            description=row[2],
            created_at=_parse_dt(row[3]),
            origin=DocumentOrigin(row[4]),
            zotero_collection_key=row[5],
            read_only=bool(row[6]),
            parent_key=row[7],
            library_id=row[8],
        )


    @_locked_write
    async def rename_collection_references(
        self, coll_key: str, old_name: str, new_name: str
    ) -> list[str]:
        async with self._db.execute(
            "SELECT d.doc_id FROM documents d JOIN document_collections dc ON dc.doc_id = d.doc_id "
            "WHERE dc.coll_key = ? AND d.collection = ? ORDER BY d.doc_id",
            (coll_key, old_name),
        ) as cursor:
            doc_ids = [row[0] for row in await cursor.fetchall()]
        member = "SELECT doc_id FROM document_collections WHERE coll_key = ?"
        try:
            await self._db.execute(
                "UPDATE documents SET collection = ? "
                f"WHERE collection = ? AND doc_id IN ({member})",
                (new_name, old_name, coll_key),
            )
            await self._db.execute(
                "UPDATE lightrag_index_status SET collection = ? "
                f"WHERE collection = ? AND doc_id IN ({member})",
                (new_name, old_name, coll_key),
            )
            await self._db.execute(
                "UPDATE scoped_notes SET scope_key = ?, collection_name = ? "
                "WHERE scope_type = 'collection' AND scope_key = ?",
                (new_name, new_name, old_name),
            )
            for table in ("graph_build_jobs", "codex_graph_tasks"):
                await self._db.execute(
                    f"UPDATE {table} SET collection = ? WHERE collection = ?", (new_name, old_name)
                )
            await self._db.commit()
        except Exception:
            await self._db.rollback()
            raise
        return doc_ids


    @_locked_write
    async def upsert_collection(self, collection: Collection) -> None:
        created_at_str = _format_dt(collection.created_at or datetime.now(timezone.utc))
        coll_key = collection.coll_key
        if not coll_key:
            # 兼容旧调用（只给 name）：按 (name, parent_key) 复用现有 key，否则发放新 local key。
            async with self._db.execute(
                "SELECT coll_key FROM collections WHERE name = ? AND parent_key = ?",
                (collection.name, collection.parent_key),
            ) as cursor:
                existing = await cursor.fetchone()
            coll_key = existing[0] if existing else _new_local_coll_key()
            collection.coll_key = coll_key
        await self._db.execute(
            """
            INSERT INTO collections
                (coll_key, name, description, created_at, origin, zotero_collection_key,
                 read_only, parent_key, library_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(coll_key) DO UPDATE SET
                name = excluded.name,
                description = excluded.description,
                origin = excluded.origin,
                zotero_collection_key = excluded.zotero_collection_key,
                read_only = excluded.read_only,
                parent_key = excluded.parent_key,
                library_id = excluded.library_id
            """,
            (
                coll_key,
                collection.name,
                collection.description,
                created_at_str,
                collection.origin.value,
                collection.zotero_collection_key,
                int(collection.read_only),
                collection.parent_key,
                collection.library_id,
            ),
        )
        await self._db.commit()


    async def get_collection(self, coll_key: str) -> Collection | None:
        async with self._db.execute(
            f"SELECT {self._COLL_COLUMNS} FROM collections WHERE coll_key = ?", (coll_key,)
        ) as cursor:
            row = await cursor.fetchone()
            return self._row_to_collection(row) if row is not None else None


    async def get_collection_by_name(self, name: str) -> Collection | None:
        async with self._db.execute(
            f"SELECT {self._COLL_COLUMNS} FROM collections WHERE name = ? "
            "ORDER BY coll_key LIMIT 1",
            (name,),
        ) as cursor:
            row = await cursor.fetchone()
            return self._row_to_collection(row) if row is not None else None


    async def list_collections(self) -> list[Collection]:
        async with self._db.execute(
            f"SELECT {self._COLL_COLUMNS} FROM collections ORDER BY name ASC"
        ) as cursor:
            rows = await cursor.fetchall()
            return [self._row_to_collection(row) for row in rows]


    async def get_local_collection_descendants(self, coll_key: str) -> list[str]:
        # 递归 CTE 遍历统一 collections 树，含自身。
        async with self._db.execute(
            """
            WITH RECURSIVE descendants(ck) AS (
                SELECT coll_key FROM collections WHERE coll_key = ?
                UNION
                SELECT c.coll_key FROM collections c
                  JOIN descendants d ON c.parent_key = d.ck
            )
            SELECT ck FROM descendants
            """,
            (coll_key,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [r[0] for r in rows]


    @_locked_write
    async def delete_collection(self, name: str) -> bool:
        async with self._db.execute("DELETE FROM collections WHERE name = ?", (name,)) as cursor:
            await self._db.commit()
            return cursor.rowcount > 0


    @_locked_write
    async def delete_collection_by_key(self, coll_key: str) -> bool:
        async with self._db.execute(
            "DELETE FROM collections WHERE coll_key = ?", (coll_key,)
        ) as cursor:
            await self._db.commit()
            return cursor.rowcount > 0


    @_locked_write
    async def move_documents_to_collection(self, from_name: str, to_name: str) -> int:
        now_str = _format_dt(datetime.now(timezone.utc))
        # 同步迁移多归属：把指向 from_name 对应 coll_key 的归属改为 to_name 的 coll_key。
        from_coll = await self.get_collection_by_name(from_name)
        to_coll = await self.get_collection_by_name(to_name)
        async with self._db.execute(
            "UPDATE documents SET collection = ?, updated_at = ? WHERE collection = ?",
            (to_name, now_str, from_name),
        ) as cursor:
            moved = cursor.rowcount
        if from_coll and to_coll:
            await self._db.execute(
                "UPDATE OR IGNORE document_collections SET coll_key = ? WHERE coll_key = ?",
                (to_coll.coll_key, from_coll.coll_key),
            )
            # UPDATE OR IGNORE 跳过会与已有 (doc,to_key) 冲突的行；冲突行删除其旧归属避免残留。
            await self._db.execute(
                "DELETE FROM document_collections WHERE coll_key = ?", (from_coll.coll_key,)
            )
        await self._db.commit()
        return moved


    @_locked_write
    async def set_document_collections(self, doc_id: str, coll_keys: list[str]) -> None:
        await self._set_document_collections_unlocked(doc_id, coll_keys)


    async def _set_document_collections_unlocked(
        self, doc_id: str, coll_keys: list[str]
    ) -> None:
        """无锁变体：仅供已持写锁的方法（add/update_document 的归属同步）内部调用。"""
        await self._db.execute(
            "DELETE FROM document_collections WHERE doc_id = ?", (doc_id,)
        )
        for ck in dict.fromkeys(coll_keys):  # 去重并保序
            await self._db.execute(
                "INSERT OR IGNORE INTO document_collections (doc_id, coll_key) VALUES (?, ?)",
                (doc_id, ck),
            )
        await self._db.commit()


    async def list_document_collection_keys(self, doc_id: str) -> list[str]:
        async with self._db.execute(
            "SELECT coll_key FROM document_collections WHERE doc_id = ? ORDER BY coll_key",
            (doc_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [r[0] for r in rows]


    async def list_documents_by_collection_key(
        self, coll_key: str, *, descendants: bool = False
    ) -> list[SourceDocument]:
        keys = (
            await self.get_local_collection_descendants(coll_key)
            if descendants
            else [coll_key]
        )
        if not keys:
            return []
        placeholders = ",".join("?" for _ in keys)
        cols = ", ".join("d." + col.strip() for col in _DOC_COLUMNS.split(","))
        async with self._db.execute(
            f"SELECT DISTINCT {cols} FROM documents d "
            f"JOIN document_collections dc ON dc.doc_id = d.doc_id "
            f"WHERE dc.coll_key IN ({placeholders}) "
            f"ORDER BY d.created_at ASC, d.doc_id ASC",
            tuple(keys),
        ) as cursor:
            rows = await cursor.fetchall()
        docs = [_row_to_document(row) for row in rows]
        await self._fill_collection_keys(docs)
        return docs


    async def _fill_collection_keys(self, docs: list[SourceDocument]) -> None:
        """批量回填文档的多归属 coll_keys（一次查询，避免 N+1）。"""
        if not docs:
            return
        ids = [d.doc_id for d in docs]
        placeholders = ",".join("?" for _ in ids)
        async with self._db.execute(
            f"SELECT doc_id, coll_key FROM document_collections "
            f"WHERE doc_id IN ({placeholders}) ORDER BY doc_id, coll_key",
            tuple(ids),
        ) as cursor:
            rows = await cursor.fetchall()
        by_doc: dict[str, list[str]] = {}
        for doc_id, ck in rows:
            by_doc.setdefault(doc_id, []).append(ck)
        for doc in docs:
            doc.collection_keys = by_doc.get(doc.doc_id, [])


    async def _sync_doc_memberships(self, document: SourceDocument) -> None:
        """根据文档对象同步 document_collections。

        优先用 collection_keys（多归属真相源）；为空时回退到 primary collection name 对应的 coll_key
        （兼容只设 primary 的旧调用方）。primary 集合不存在时不写归属（由 service 层先建集合）。
        """
        keys = list(dict.fromkeys(document.collection_keys))
        if not keys and document.collection:
            primary = await self.get_collection_by_name(document.collection)
            if primary:
                keys = [primary.coll_key]
        await self._set_document_collections_unlocked(document.doc_id, keys)


    @_locked_write
    async def add_document(self, document: SourceDocument) -> None:
        created_at_str = _format_dt(document.created_at or datetime.now(timezone.utc))
        updated_at_str = _format_dt(document.updated_at or datetime.now(timezone.utc))
        tags_str = json.dumps(document.tags)

        try:
            await self._db.execute(
                f"""
                INSERT INTO documents ({_DOC_COLUMNS})
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    document.doc_id,
                    document.title,
                    document.file_path,
                    document.content_type,
                    document.size_bytes,
                    document.content_hash,
                    document.collection,
                    tags_str,
                    created_at_str,
                    updated_at_str,
                    int(document.needs_reindex),
                    document.library_id,
                    document.zotero_item_key,
                    document.attachment_key,
                    document.origin.value,
                    int(document.read_only),
                    document.zotero_version,
                    document.markdown_rel_path,
                    document.pages_rel_path,
                    document.converter,
                    document.converter_version,
                    document.lifecycle_state.value,
                    _format_dt(document.last_synced_at),
                    json.dumps(document.local_meta),
                ),
            )
            await self._db.commit()
        except sqlite3.IntegrityError as e:
            if "UNIQUE constraint failed: documents.doc_id" in str(e):
                raise ValueError(f"duplicate doc_id: {document.doc_id}") from e
            raise
        await self._sync_doc_memberships(document)


    async def get_document(self, doc_id: str) -> SourceDocument | None:
        async with self._db.execute(
            f"SELECT {_DOC_COLUMNS} FROM documents WHERE doc_id = ?",
            (doc_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        doc = _row_to_document(row)
        await self._fill_collection_keys([doc])
        return doc


    async def list_documents(
        self, collection: str | None = None, tag: str | None = None
    ) -> list[SourceDocument]:
        query = f"SELECT {_DOC_COLUMNS} FROM documents"
        params = []
        conditions = []

        if collection is not None:
            conditions.append("collection = ?")
            params.append(collection)

        if tag is not None:
            # 使用 SQL JSON1 扩展函数 json_each 匹配 tags 数组内的元素
            conditions.append("exists (select 1 from json_each(tags) where value = ?)")
            params.append(tag)

        if conditions:
            query += " WHERE " + " AND ".join(conditions)

        # 默认按 created_at 升序，created_at 为 NULL 的排前面
        query += " ORDER BY created_at ASC, doc_id ASC"

        async with self._db.execute(query, tuple(params)) as cursor:
            rows = await cursor.fetchall()
        docs = [_row_to_document(row) for row in rows]
        await self._fill_collection_keys(docs)
        return docs


    async def list_pending_reindex_documents(self) -> list[SourceDocument]:
        """列出所有标记为待重建索引的文档。"""
        async with self._db.execute(
            f"SELECT {_DOC_COLUMNS} FROM documents WHERE needs_reindex = 1 "
            "ORDER BY created_at ASC, doc_id ASC"
        ) as cursor:
            rows = await cursor.fetchall()
        docs = [_row_to_document(row) for row in rows]
        await self._fill_collection_keys(docs)
        return docs


    @_locked_write
    async def update_document(self, document: SourceDocument) -> bool:
        updated_at_str = _format_dt(document.updated_at or datetime.now(timezone.utc))
        tags_str = json.dumps(document.tags)

        async with self._db.execute(
            """
            UPDATE documents SET
                title = ?, file_path = ?, content_type = ?, size_bytes = ?,
                content_hash = ?, collection = ?, tags = ?, updated_at = ?, needs_reindex = ?,
                library_id = ?, zotero_item_key = ?, attachment_key = ?, origin = ?,
                read_only = ?, zotero_version = ?, markdown_rel_path = ?, pages_rel_path = ?,
                converter = ?, converter_version = ?, lifecycle_state = ?, last_synced_at = ?,
                local_meta = ?
            WHERE doc_id = ?
            """,
            (
                document.title,
                document.file_path,
                document.content_type,
                document.size_bytes,
                document.content_hash,
                document.collection,
                tags_str,
                updated_at_str,
                int(document.needs_reindex),
                document.library_id,
                document.zotero_item_key,
                document.attachment_key,
                document.origin.value,
                int(document.read_only),
                document.zotero_version,
                document.markdown_rel_path,
                document.pages_rel_path,
                document.converter,
                document.converter_version,
                document.lifecycle_state.value,
                _format_dt(document.last_synced_at),
                json.dumps(document.local_meta),
                document.doc_id,
            ),
        ) as cursor:
            await self._db.commit()
            updated = cursor.rowcount > 0
        if updated:
            await self._sync_doc_memberships(document)
        return updated


    @_locked_write
    async def delete_document(self, doc_id: str) -> bool:
        # SQLite 配了外键级联删除 (ON DELETE CASCADE) 关联的 chunks 会由外键级联自动删除
        # 但遵循仓储接口约定，为了确定 doc_id 存在性，我们可以在事务里手动操作
        async with self._db.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,)) as cursor:
            await self._db.commit()
            return cursor.rowcount > 0


    @_locked_write
    async def commit_document_processing(
        self, document: SourceDocument, chunks: list[DocumentChunk], pages: list[PageChunk],
    ) -> None:
        from .processing import commit_processing

        await commit_processing(self._db, document, chunks, pages)


    @_locked_write
    async def replace_chunks(self, doc_id: str, chunks: list[DocumentChunk]) -> None:
        # 整体替换语义：先删该 doc 旧 chunks（触发器同步删关键词索引）-> 再插入新 chunks 与索引。
        # 包裹在同一个事务内。
        try:
            await self._db.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))

            for chunk in chunks:
                await self._db.execute(
                    """
                    INSERT INTO chunks (chunk_id, doc_id, ordinal, text, content_hash, metadata)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chunk.chunk_id,
                        doc_id,
                        chunk.ordinal,
                        chunk.text,
                        chunk.content_hash,
                        json.dumps(chunk.metadata),
                    ),
                )
            await index_chunks(self._db, ((c.chunk_id, c.text) for c in chunks))
            await self._db.commit()
        except Exception:
            await self._db.rollback()
            raise


    async def list_chunks(self, doc_id: str) -> list[DocumentChunk]:
        async with self._db.execute(
            """
            SELECT chunk_id, ordinal, text, content_hash, metadata
              FROM chunks WHERE doc_id = ?
             ORDER BY ordinal ASC
            """,
            (doc_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            results = []
            for row in rows:
                try:
                    # 兼容可能存在的旧数据或未应用迁移时的情况，若列数不对或报错做安全回退
                    meta = json.loads(row[4]) if len(row) > 4 and row[4] else {}
                    if not isinstance(meta, dict):
                        meta = {}
                except Exception:
                    meta = {}

                results.append(
                    DocumentChunk(
                        chunk_id=row[0],
                        doc_id=doc_id,
                        ordinal=row[1],
                        text=row[2],
                        content_hash=row[3],
                        metadata=meta,
                    )
                )
            return results


    async def search_exact_mentions(
        self,
        terms: list[str],
        collection_key: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """SQLite 覆写：单条 JOIN 查询在 chunks 正文做 LIKE 精确命中（含 collection 子树/全局）。"""
        normalized = _normalize_exact_terms(terms)
        if not normalized:
            return []

        conditions = ["d.lifecycle_state = 'active'"]
        params: list[object] = []

        if collection_key:
            scoped = await self.list_documents_by_collection_key(
                collection_key, descendants=True
            )
            doc_ids = [d.doc_id for d in scoped]
            if not doc_ids:
                return []
            conditions.append(f"c.doc_id IN ({','.join('?' for _ in doc_ids)})")
            params.extend(doc_ids)

        like_clause = " OR ".join("c.text LIKE ?" for _ in normalized)
        conditions.append(f"({like_clause})")
        params.extend(f"%{term}%" for term in normalized)

        # 限定扫描行数（命中后在 Python 端按命中 term 数排序再取 limit），避免大库全表物化。
        sql = (
            "SELECT c.doc_id, d.title, d.collection, c.ordinal, c.text "
            "FROM chunks c JOIN documents d ON d.doc_id = c.doc_id "
            f"WHERE {' AND '.join(conditions)} "
            "ORDER BY c.doc_id, c.ordinal LIMIT ?"
        )
        params.append(max(limit * 20, limit))

        hits: list[dict[str, Any]] = []
        async with self._db.execute(sql, tuple(params)) as cursor:
            async for row in cursor:
                text = row[4] or ""
                matched = _matched_exact_terms(text, normalized)
                if not matched:
                    continue
                hits.append(
                    {
                        "doc_id": row[0],
                        "title": row[1],
                        "collection": row[2],
                        "ordinal": row[3],
                        "matched_terms": matched,
                        "snippet": _exact_snippet(text, matched[0]),
                    }
                )
        hits.sort(key=lambda h: len(h["matched_terms"]), reverse=True)
        return hits[:limit]


    async def get_corpus_stats(self) -> dict[str, int]:
        async with self._db.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM documents
                   WHERE lifecycle_state = 'active'),
                (SELECT COALESCE(SUM(CASE WHEN needs_reindex != 0 THEN 1 ELSE 0 END), 0)
                   FROM documents
                   WHERE lifecycle_state = 'active'),
                (SELECT COUNT(*)
                   FROM chunks AS c
                   JOIN documents AS d ON d.doc_id = c.doc_id
                   WHERE d.lifecycle_state = 'active')
            """
        ) as cursor:
            row = await cursor.fetchone()
        return {
            "document_count": int(row[0] or 0) if row else 0,
            "pending_reindex_count": int(row[1] or 0) if row else 0,
            "chunk_count": int(row[2] or 0) if row else 0,
        }


    async def get_sync_record(self, doc_id: str, target: SyncTargetKind) -> SyncRecord | None:
        async with self._db.execute(
            """
            SELECT remote_ref, content_hash, status, synced_at, message
              FROM sync_records WHERE doc_id = ? AND target = ?
            """,
            (doc_id, target.value),
        ) as cursor:
            row = await cursor.fetchone()
            if row is None:
                return None
            return SyncRecord(
                doc_id=doc_id,
                target=target,
                remote_ref=row[0],
                content_hash=row[1],
                status=SyncStatus(row[2]),
                synced_at=_parse_dt(row[3]),
                message=row[4],
            )


    @_locked_write
    async def upsert_sync_record(self, record: SyncRecord) -> None:
        synced_at_str = _format_dt(record.synced_at)
        await self._db.execute(
            """
            INSERT INTO sync_records (
                doc_id, target, remote_ref, content_hash, status, synced_at, message
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(doc_id, target) DO UPDATE SET
                remote_ref = excluded.remote_ref,
                content_hash = excluded.content_hash,
                status = excluded.status,
                synced_at = excluded.synced_at,
                message = excluded.message
            """,
            (
                record.doc_id,
                record.target.value,
                record.remote_ref,
                record.content_hash,
                record.status.value,
                synced_at_str,
                record.message,
            ),
        )
        await self._db.commit()


    async def list_sync_records(self, target: SyncTargetKind | None = None) -> list[SyncRecord]:
        query = """
            SELECT doc_id, target, remote_ref, content_hash, status, synced_at, message
              FROM sync_records
        """
        params = []
        if target is not None:
            query += " WHERE target = ?"
            params.append(target.value)

        query += " ORDER BY synced_at ASC"

        async with self._db.execute(query, tuple(params)) as cursor:
            rows = await cursor.fetchall()
            return [
                SyncRecord(
                    doc_id=row[0],
                    target=SyncTargetKind(row[1]),
                    remote_ref=row[2],
                    content_hash=row[3],
                    status=SyncStatus(row[4]),
                    synced_at=_parse_dt(row[5]),
                    message=row[6],
                )
                for row in rows
            ]


    @_locked_write
    async def replace_page_chunks(
        self, document_id: str, page_chunks: list[PageChunk]
    ) -> None:
        try:
            await self._db.execute(
                "DELETE FROM page_chunks WHERE document_id = ?", (document_id,)
            )
            for pc in page_chunks:
                await self._db.execute(
                    "INSERT INTO page_chunks "
                    "(document_id, page, markdown_start_char, markdown_end_char) "
                    "VALUES (?, ?, ?, ?)",
                    (document_id, pc.page, pc.markdown_start_char, pc.markdown_end_char),
                )
            await self._db.commit()
        except Exception:
            await self._db.rollback()
            raise


    async def list_page_chunks(self, document_id: str) -> list[PageChunk]:
        async with self._db.execute(
            "SELECT page, markdown_start_char, markdown_end_char FROM page_chunks "
            "WHERE document_id = ? ORDER BY page ASC",
            (document_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [
                PageChunk(
                    document_id=document_id,
                    page=r[0],
                    markdown_start_char=r[1],
                    markdown_end_char=r[2],
                )
                for r in rows
            ]


__all__ = ["SQLiteSourceDocumentStore"]
