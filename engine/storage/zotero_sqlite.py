"""Zotero 镜像表组与账户绑定（zotero_* / source_account_bindings）SQLite 实现。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from engine.domain.models import (
    DocumentOrigin,
    ZoteroAttachment,
    ZoteroCollection,
    ZoteroItem,
    ZoteroLibrary,
    ZoteroRelation,
    ZoteroTag,
)
from engine.storage.sqlite_helpers import _format_dt, _loads_list, _locked_write, _parse_dt

if TYPE_CHECKING:
    import asyncio

    import aiosqlite


class SQLiteZoteroMixin:
    _db: aiosqlite.Connection
    _write_lock: asyncio.Lock

    @_locked_write
    async def upsert_zotero_library(self, library: ZoteroLibrary) -> None:
        await self._db.execute(
            """
            INSERT INTO zotero_libraries (library_id, library_type, name, raw_zotero_json)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(library_id) DO UPDATE SET
                library_type = excluded.library_type, name = excluded.name,
                raw_zotero_json = excluded.raw_zotero_json
            """,
            (
                library.library_id,
                library.library_type,
                library.name,
                json.dumps(library.raw_zotero_json),
            ),
        )
        await self._db.commit()


    @_locked_write
    async def upsert_zotero_collection(self, collection: ZoteroCollection) -> None:
        await self._db.execute(
            """
            INSERT INTO zotero_collections
                (collection_key, library_id, name, parent_collection_key, origin, raw_zotero_json)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(library_id, collection_key) DO UPDATE SET
                name = excluded.name, parent_collection_key = excluded.parent_collection_key,
                origin = excluded.origin, raw_zotero_json = excluded.raw_zotero_json
            """,
            (
                collection.collection_key,
                collection.library_id,
                collection.name,
                collection.parent_collection_key,
                collection.origin.value,
                json.dumps(collection.raw_zotero_json),
            ),
        )
        await self._db.commit()


    @_locked_write
    async def upsert_zotero_item(self, item: ZoteroItem) -> None:
        await self._db.execute(
            """
            INSERT INTO zotero_items
                (item_key, library_id, item_type, version, deleted, title, creators,
                 year, venue, doi, url, abstract, origin, date_added, date_modified,
                 raw_zotero_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(library_id, item_key) DO UPDATE SET
                item_type = excluded.item_type, version = excluded.version,
                deleted = excluded.deleted, title = excluded.title,
                creators = excluded.creators, year = excluded.year, venue = excluded.venue,
                doi = excluded.doi, url = excluded.url, abstract = excluded.abstract,
                origin = excluded.origin, date_added = excluded.date_added,
                date_modified = excluded.date_modified, raw_zotero_json = excluded.raw_zotero_json
            """,
            (
                item.item_key,
                item.library_id,
                item.item_type,
                item.version,
                int(item.deleted),
                item.title,
                json.dumps(item.creators),
                item.year,
                item.venue,
                item.doi,
                item.url,
                item.abstract,
                item.origin.value,
                _format_dt(item.date_added),
                _format_dt(item.date_modified),
                json.dumps(item.raw_zotero_json),
            ),
        )
        await self._db.commit()


    @_locked_write
    async def upsert_zotero_attachment(self, attachment: ZoteroAttachment) -> None:
        await self._db.execute(
            """
            INSERT INTO zotero_attachments
                (attachment_key, library_id, parent_item_key, content_type, filename,
                 path, resolved_path, link_mode, md5, raw_zotero_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(library_id, attachment_key) DO UPDATE SET
                parent_item_key = excluded.parent_item_key,
                content_type = excluded.content_type, filename = excluded.filename,
                path = excluded.path, resolved_path = excluded.resolved_path,
                link_mode = excluded.link_mode, md5 = excluded.md5,
                raw_zotero_json = excluded.raw_zotero_json
            """,
            (
                attachment.attachment_key,
                attachment.library_id,
                attachment.parent_item_key,
                attachment.content_type,
                attachment.filename,
                attachment.path,
                attachment.resolved_path,
                attachment.link_mode,
                attachment.md5,
                json.dumps(attachment.raw_zotero_json),
            ),
        )
        await self._db.commit()


    @_locked_write
    async def set_item_collections(
        self, library_id: str, item_key: str, collection_keys: list[str]
    ) -> None:
        try:
            await self._db.execute(
                "DELETE FROM zotero_collection_items WHERE library_id = ? AND item_key = ?",
                (library_id, item_key),
            )
            for key in collection_keys:
                await self._db.execute(
                    "INSERT OR IGNORE INTO zotero_collection_items "
                    "(library_id, collection_key, item_key) VALUES (?, ?, ?)",
                    (library_id, key, item_key),
                )
            await self._db.commit()
        except Exception:
            await self._db.rollback()
            raise


    @_locked_write
    async def replace_item_tags(
        self, library_id: str, item_key: str, tags: list[ZoteroTag]
    ) -> None:
        try:
            await self._db.execute(
                "DELETE FROM zotero_item_tags WHERE library_id = ? AND item_key = ?",
                (library_id, item_key),
            )
            for t in tags:
                await self._db.execute(
                    "INSERT OR IGNORE INTO zotero_item_tags "
                    "(library_id, item_key, tag, type, origin) VALUES (?, ?, ?, ?, ?)",
                    (library_id, item_key, t.tag, t.type, t.origin.value),
                )
            await self._db.commit()
        except Exception:
            await self._db.rollback()
            raise


    @_locked_write
    async def upsert_zotero_relation(self, relation: ZoteroRelation, library_id: str) -> None:
        await self._db.execute(
            "INSERT OR IGNORE INTO zotero_relations "
            "(library_id, source_item_key, relation_type, target_item_key) VALUES (?, ?, ?, ?)",
            (
                library_id,
                relation.source_item_key,
                relation.relation_type,
                relation.target_item_key,
            ),
        )
        await self._db.commit()


    async def list_zotero_items(self, library_id: str | None = None) -> list[ZoteroItem]:
        query = (
            "SELECT item_key, library_id, item_type, version, deleted, title, creators, "
            "year, venue, doi, url, abstract, origin, date_added, date_modified, raw_zotero_json "
            "FROM zotero_items"
        )
        params: tuple = ()
        if library_id is not None:
            query += " WHERE library_id = ?"
            params = (library_id,)
        query += " ORDER BY library_id ASC, item_key ASC"
        async with self._db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            return [self._row_to_zotero_item(r) for r in rows]


    async def get_zotero_item(self, library_id: str, item_key: str) -> ZoteroItem | None:
        async with self._db.execute(
            "SELECT item_key, library_id, item_type, version, deleted, title, creators, "
            "year, venue, doi, url, abstract, origin, date_added, date_modified, raw_zotero_json "
            "FROM zotero_items WHERE library_id = ? AND item_key = ?",
            (library_id, item_key),
        ) as cursor:
            row = await cursor.fetchone()
            return self._row_to_zotero_item(row) if row is not None else None


    @staticmethod
    def _row_to_zotero_item(row: tuple) -> ZoteroItem:
        return ZoteroItem(
            item_key=row[0],
            library_id=row[1],
            item_type=row[2],
            version=row[3],
            deleted=bool(row[4]),
            title=row[5],
            creators=_loads_list(row[6]),
            year=row[7],
            venue=row[8],
            doi=row[9],
            url=row[10],
            abstract=row[11],
            origin=DocumentOrigin(row[12]),
            date_added=_parse_dt(row[13]),
            date_modified=_parse_dt(row[14]),
            raw_zotero_json=json.loads(row[15]) if row[15] else {},
        )


    async def list_zotero_attachments(
        self, library_id: str, parent_item_key: str | None = None
    ) -> list[ZoteroAttachment]:
        query = (
            "SELECT attachment_key, library_id, parent_item_key, content_type, filename, "
            "path, resolved_path, link_mode, md5, raw_zotero_json FROM zotero_attachments "
            "WHERE library_id = ?"
        )
        params: list = [library_id]
        if parent_item_key is not None:
            query += " AND parent_item_key = ?"
            params.append(parent_item_key)
        query += " ORDER BY attachment_key ASC"
        async with self._db.execute(query, tuple(params)) as cursor:
            rows = await cursor.fetchall()
            return [
                ZoteroAttachment(
                    attachment_key=r[0],
                    library_id=r[1],
                    parent_item_key=r[2],
                    content_type=r[3],
                    filename=r[4],
                    path=r[5],
                    resolved_path=r[6],
                    link_mode=r[7],
                    md5=r[8],
                    raw_zotero_json=json.loads(r[9]) if r[9] else {},
                )
                for r in rows
            ]


    async def list_item_tags(self, library_id: str, item_key: str) -> list[ZoteroTag]:
        async with self._db.execute(
            "SELECT item_key, tag, type, origin FROM zotero_item_tags "
            "WHERE library_id = ? AND item_key = ? ORDER BY tag ASC",
            (library_id, item_key),
        ) as cursor:
            rows = await cursor.fetchall()
            return [
                ZoteroTag(item_key=r[0], tag=r[1], type=r[2], origin=DocumentOrigin(r[3]))
                for r in rows
            ]


    async def get_collection_descendants(
        self, library_id: str, collection_key: str
    ) -> list[str]:
        # 递归 CTE 自顶向下遍历集合树，含自身。
        async with self._db.execute(
            """
            WITH RECURSIVE descendants(ck) AS (
                SELECT collection_key FROM zotero_collections
                 WHERE library_id = ? AND collection_key = ?
                UNION
                SELECT c.collection_key FROM zotero_collections c
                  JOIN descendants d ON c.parent_collection_key = d.ck
                 WHERE c.library_id = ?
            )
            SELECT ck FROM descendants
            """,
            (library_id, collection_key, library_id),
        ) as cursor:
            rows = await cursor.fetchall()
            return [r[0] for r in rows]


    async def get_items_in_collections(
        self, library_id: str, collection_keys: list[str]
    ) -> list[str]:
        if not collection_keys:
            return []
        placeholders = ",".join("?" for _ in collection_keys)
        async with self._db.execute(
            f"SELECT DISTINCT item_key FROM zotero_collection_items "
            f"WHERE library_id = ? AND collection_key IN ({placeholders}) ORDER BY item_key ASC",
            (library_id, *collection_keys),
        ) as cursor:
            rows = await cursor.fetchall()
            return [r[0] for r in rows]


    async def get_items_with_tag(self, library_id: str, tag: str) -> list[str]:
        async with self._db.execute(
            "SELECT DISTINCT item_key FROM zotero_item_tags "
            "WHERE library_id = ? AND tag = ? ORDER BY item_key ASC",
            (library_id, tag),
        ) as cursor:
            rows = await cursor.fetchall()
            return [r[0] for r in rows]


    async def get_source_account_binding(self, source: str) -> dict[str, str] | None:
        async with self._db.execute(
            "SELECT account_id, account_name FROM source_account_bindings WHERE source = ?",
            (source,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return {"account_id": str(row[0]), "account_name": str(row[1])}


    @_locked_write
    async def set_source_account_binding(
        self, source: str, account_id: str, account_name: str = ""
    ) -> None:
        await self._db.execute(
            """
            INSERT INTO source_account_bindings (source, account_id, account_name, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET
                account_id = excluded.account_id,
                account_name = excluded.account_name,
                updated_at = excluded.updated_at
            """,
            (source, account_id, account_name, datetime.now(timezone.utc).isoformat()),
        )
        await self._db.commit()


    async def get_zotero_account_identity(self, namespace: str) -> dict[str, str] | None:
        async with self._db.execute(
            "SELECT account_key, library_id, access_mode "
            "FROM zotero_account_identities WHERE namespace = ?",
            (namespace,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return {
            "account_key": str(row[0]),
            "library_id": str(row[1]),
            "access_mode": str(row[2]),
        }


    @_locked_write
    async def link_zotero_account_identity(
        self, namespace: str, account_key: str, library_id: str, access_mode: str
    ) -> None:
        await self._db.execute(
            """
            INSERT INTO zotero_account_identities
                (namespace, account_key, library_id, access_mode, linked_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(namespace) DO UPDATE SET
                account_key = excluded.account_key,
                library_id = excluded.library_id,
                access_mode = excluded.access_mode,
                linked_at = excluded.linked_at
            """,
            (
                namespace,
                account_key,
                library_id,
                access_mode,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        await self._db.commit()


    @_locked_write
    async def purge_zotero_mirror(self) -> None:
        """单事务删除 Zotero 镜像；documents 外键级联清理 chunks/sync 等。"""
        try:
            await self._db.execute(
                "DELETE FROM codex_graph_tasks WHERE job_id IN "
                "(SELECT job_id FROM graph_build_jobs WHERE collection IN "
                "(SELECT name FROM collections WHERE origin = 'zotero'))"
            )
            await self._db.execute(
                "DELETE FROM graph_build_jobs WHERE collection IN "
                "(SELECT name FROM collections WHERE origin = 'zotero')"
            )
            await self._db.execute(
                """
                DELETE FROM console_scope_state
                WHERE selected_doc_id IN (SELECT doc_id FROM documents WHERE origin = 'zotero')
                   OR note_doc_id IN (SELECT doc_id FROM documents WHERE origin = 'zotero')
                   OR (scope_type = 'document' AND scope_key IN
                       (SELECT doc_id FROM documents WHERE origin = 'zotero'))
                   OR selected_collection IN
                       (SELECT name FROM collections WHERE origin = 'zotero')
                   OR (scope_type = 'collection' AND scope_key IN
                       (SELECT coll_key FROM collections WHERE origin = 'zotero'))
                   OR (scope_type = 'collection' AND scope_key IN
                       (SELECT name FROM collections WHERE origin = 'zotero'))
                """
            )
            await self._db.execute("DELETE FROM documents WHERE origin = 'zotero'")
            await self._db.execute("DELETE FROM scoped_notes WHERE library_id != 'LOCAL'")
            await self._db.execute("DELETE FROM collections WHERE origin = 'zotero'")
            for table in (
                "zotero_collection_items",
                "zotero_item_tags",
                "zotero_relations",
                "zotero_attachments",
                "zotero_items",
                "zotero_collections",
            ):
                await self._db.execute(f"DELETE FROM {table} WHERE library_id != 'LOCAL'")
            await self._db.execute("DELETE FROM zotero_libraries WHERE library_id != 'LOCAL'")
            await self._db.commit()
        except Exception:
            await self._db.rollback()
            raise


__all__ = ["SQLiteZoteroMixin"]
