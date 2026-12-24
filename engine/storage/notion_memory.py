"""Notion 推送表组内存实现（供单测与独立 NotionStore 使用）。"""

from __future__ import annotations

import copy
import hashlib
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine.domain.models import NotionEntityRecord, NotionOutboxItem


class InMemoryNotionMixin:
    _documents: dict
    _collections: dict
    _doc_collections: dict
    _notion_entities: dict[tuple[str, str], NotionEntityRecord]
    _notion_outbox: dict[str, NotionOutboxItem]
    _notion_scan_cursors: dict[str, str]

    async def get_notion_local_revision(self) -> str:
        state = (self._documents, self._collections, self._doc_collections)
        return hashlib.sha256(repr(state).encode()).hexdigest()


    async def get_notion_scan_cursor(self, scope: str) -> str:
        return self._notion_scan_cursors.get(scope, "")


    async def set_notion_scan_cursor(self, scope: str, cursor: str) -> None:
        self._notion_scan_cursors[scope] = cursor


    async def get_notion_entity(
        self, entity_type: str, entity_key: str
    ) -> NotionEntityRecord | None:
        rec = self._notion_entities.get((entity_type, entity_key))
        return copy.deepcopy(rec) if rec is not None else None


    async def upsert_notion_entity(self, record: NotionEntityRecord) -> None:
        key = (record.entity_type, record.entity_key)
        self._notion_entities[key] = copy.deepcopy(record)


    async def list_notion_entities(
        self, entity_type: str | None = None
    ) -> list[NotionEntityRecord]:
        recs = list(self._notion_entities.values())
        if entity_type is not None:
            recs = [r for r in recs if r.entity_type == entity_type]
        return [copy.deepcopy(r) for r in recs]


    async def delete_notion_entity(self, entity_type: str, entity_key: str) -> bool:
        return self._notion_entities.pop((entity_type, entity_key), None) is not None


    async def add_notion_outbox(self, item: NotionOutboxItem) -> None:
        if item.id in self._notion_outbox:
            raise ValueError(f"notion_outbox id already exists: {item.id}")
        stored = copy.deepcopy(item)
        if stored.created_at is None:
            stored.created_at = datetime.now(timezone.utc)
        self._notion_outbox[item.id] = stored


    async def get_notion_outbox(self, item_id: str) -> NotionOutboxItem | None:
        item = self._notion_outbox.get(item_id)
        return copy.deepcopy(item) if item is not None else None


    async def list_notion_outbox(
        self, status: str | None = None
    ) -> list[NotionOutboxItem]:
        items = list(self._notion_outbox.values())
        if status is not None:
            items = [i for i in items if i.status == status]
        ordered = sorted(
            items, key=lambda i: (i.created_at is None, i.created_at, i.id)
        )
        return [copy.deepcopy(i) for i in ordered]


    async def update_notion_outbox(self, item: NotionOutboxItem) -> bool:
        if item.id not in self._notion_outbox:
            return False
        stored = copy.deepcopy(item)
        if stored.created_at is None:
            stored.created_at = self._notion_outbox[item.id].created_at
        self._notion_outbox[item.id] = stored
        return True



class InMemoryNotionStore(InMemoryNotionMixin):
    """独立可实例化的内存 Notion 仓储。"""

    def __init__(self) -> None:
        self._documents = {}
        self._collections = {}
        self._doc_collections = {}
        self._notion_entities = {}
        self._notion_outbox = {}
        self._notion_scan_cursors = {}


__all__ = ["InMemoryNotionMixin", "InMemoryNotionStore"]
