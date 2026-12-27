"""Notion 专属持久化仓储入口（`engine/notion/`）。

提供独立可构造的 `SQLiteNotionStore` 与 `InMemoryNotionStore`，共享主库 SQLite 连接与写锁，
负责 `notion_entities`、`notion_outbox` 与 `notion_sync_meta` 三张表。
"""

from __future__ import annotations

from engine.storage.notion_memory import InMemoryNotionStore
from engine.storage.notion_sqlite import SQLiteNotionStore

__all__ = ["InMemoryNotionStore", "SQLiteNotionStore"]
