"""Notion 推送表组（notion_entities / notion_outbox / notion_sync_meta）SQLite 实现。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from engine.domain.models import NotionEntityRecord, NotionOutboxItem
from engine.storage.sqlite_helpers import _format_dt, _loads_list, _locked_write, _parse_dt

if TYPE_CHECKING:
    import aiosqlite

_OUTBOX_SELECT = """
    SELECT id, title, content, tags, citations, source,
           status, page_id, message, created_at, pushed_at
      FROM notion_outbox
"""


def _outbox_from_row(row: Any) -> NotionOutboxItem:
    """notion_outbox 行 → NotionOutboxItem（列序与 _OUTBOX_SELECT 对齐）。"""
    return NotionOutboxItem(
        id=row[0],
        title=row[1],
        content=row[2],
        tags=_loads_list(row[3]),
        citations=_loads_list(row[4]),
        source=row[5],
        status=row[6],
        page_id=row[7],
        message=row[8],
        created_at=_parse_dt(row[9]),
        pushed_at=_parse_dt(row[10]),
    )



class SQLiteNotionMixin:
    """Notion 实体映射、扫描游标与 QA 暂存箱的 SQLite 仓储实现。"""

    _db: aiosqlite.Connection
    _write_lock: asyncio.Lock

    async def get_notion_local_revision(self) -> str:
        # 与写事务共享连接；等待提交后再观察修订号。
        async with self._write_lock:
            async with self._db.execute(
                "SELECT revision FROM notion_local_revision WHERE id = 1"
            ) as cursor:
                row = await cursor.fetchone()
        return str(row[0]) if row else "0"


    async def get_notion_scan_cursor(self, scope: str) -> str:
        async with self._db.execute(
            "SELECT cursor FROM notion_scan_state WHERE scope = ?", (scope,)
        ) as cursor:
            row = await cursor.fetchone()
        return str(row[0]) if row else ""


    @_locked_write
    async def set_notion_scan_cursor(self, scope: str, cursor: str) -> None:
        await self._db.execute(
            "INSERT INTO notion_scan_state(scope, cursor) VALUES (?, ?) "
            "ON CONFLICT(scope) DO UPDATE SET cursor = excluded.cursor", (scope, cursor)
        )
        await self._db.commit()


    async def get_notion_entity(
        self, entity_type: str, entity_key: str
    ) -> NotionEntityRecord | None:
        async with self._db.execute(
            """
            SELECT page_id, metadata_hash, content_hash, status, synced_at, message
              FROM notion_entity_map WHERE entity_type = ? AND entity_key = ?
            """,
            (entity_type, entity_key),
        ) as cursor:
            row = await cursor.fetchone()
            if row is None:
                return None
            return NotionEntityRecord(
                entity_type=entity_type,
                entity_key=entity_key,
                page_id=row[0],
                metadata_hash=row[1],
                content_hash=row[2],
                status=row[3],
                synced_at=_parse_dt(row[4]),
                message=row[5],
            )


    @_locked_write
    async def upsert_notion_entity(self, record: NotionEntityRecord) -> None:
        await self._db.execute(
            """
            INSERT INTO notion_entity_map (
                entity_type, entity_key, page_id, metadata_hash,
                content_hash, status, synced_at, message
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(entity_type, entity_key) DO UPDATE SET
                page_id = excluded.page_id,
                metadata_hash = excluded.metadata_hash,
                content_hash = excluded.content_hash,
                status = excluded.status,
                synced_at = excluded.synced_at,
                message = excluded.message
            """,
            (
                record.entity_type,
                record.entity_key,
                record.page_id,
                record.metadata_hash,
                record.content_hash,
                record.status,
                _format_dt(record.synced_at),
                record.message,
            ),
        )
        await self._db.commit()


    async def list_notion_entities(
        self, entity_type: str | None = None
    ) -> list[NotionEntityRecord]:
        query = """
            SELECT entity_type, entity_key, page_id, metadata_hash,
                   content_hash, status, synced_at, message
              FROM notion_entity_map
        """
        params: list[str] = []
        if entity_type is not None:
            query += " WHERE entity_type = ?"
            params.append(entity_type)
        async with self._db.execute(query, tuple(params)) as cursor:
            rows = await cursor.fetchall()
            return [
                NotionEntityRecord(
                    entity_type=row[0],
                    entity_key=row[1],
                    page_id=row[2],
                    metadata_hash=row[3],
                    content_hash=row[4],
                    status=row[5],
                    synced_at=_parse_dt(row[6]),
                    message=row[7],
                )
                for row in rows
            ]


    @_locked_write
    async def delete_notion_entity(self, entity_type: str, entity_key: str) -> bool:
        cursor = await self._db.execute(
            "DELETE FROM notion_entity_map WHERE entity_type = ? AND entity_key = ?",
            (entity_type, entity_key),
        )
        await self._db.commit()
        return cursor.rowcount > 0


    @_locked_write
    async def add_notion_outbox(self, item: NotionOutboxItem) -> None:
        await self._db.execute(
            """
            INSERT INTO notion_outbox (
                id, title, content, tags, citations, source,
                status, page_id, message, created_at, pushed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item.id,
                item.title,
                item.content,
                json.dumps(item.tags, ensure_ascii=False),
                json.dumps(item.citations, ensure_ascii=False),
                item.source,
                item.status,
                item.page_id,
                item.message,
                _format_dt(item.created_at or datetime.now(timezone.utc)),
                _format_dt(item.pushed_at),
            ),
        )
        await self._db.commit()


    async def get_notion_outbox(self, item_id: str) -> NotionOutboxItem | None:
        async with self._db.execute(
            f"{_OUTBOX_SELECT} WHERE id = ?", (item_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return _outbox_from_row(row) if row is not None else None


    async def list_notion_outbox(
        self, status: str | None = None
    ) -> list[NotionOutboxItem]:
        query = _OUTBOX_SELECT
        params: list[str] = []
        if status is not None:
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY created_at ASC"
        async with self._db.execute(query, tuple(params)) as cursor:
            rows = await cursor.fetchall()
            return [_outbox_from_row(row) for row in rows]


    @_locked_write
    async def update_notion_outbox(self, item: NotionOutboxItem) -> bool:
        cursor = await self._db.execute(
            """
            UPDATE notion_outbox SET
                title = ?, content = ?, tags = ?, citations = ?, source = ?,
                status = ?, page_id = ?, message = ?, pushed_at = ?
            WHERE id = ?
            """,
            (
                item.title,
                item.content,
                json.dumps(item.tags, ensure_ascii=False),
                json.dumps(item.citations, ensure_ascii=False),
                item.source,
                item.status,
                item.page_id,
                item.message,
                _format_dt(item.pushed_at),
                item.id,
            ),
        )
        await self._db.commit()
        return cursor.rowcount > 0



class SQLiteNotionStore(SQLiteNotionMixin):
    """独立可实例化的 Notion SQLite 仓储（与源文档库共享连接与写锁）。"""

    def __init__(self, db: aiosqlite.Connection, write_lock: asyncio.Lock | None = None) -> None:
        self._db = db
        self._write_lock = write_lock or asyncio.Lock()


__all__ = ["SQLiteNotionMixin", "SQLiteNotionStore"]
