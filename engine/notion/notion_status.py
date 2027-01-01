"""Notion 推送失败的汇总：只看实体账本与待发箱。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from engine.domain.models import NOTION_PUSH_FAILED

if TYPE_CHECKING:
    from engine.storage.base import SourceDocumentStore


async def failure_summary(store: SourceDocumentStore) -> list[dict[str, Any]]:
    """相同错误合并计数，最多展示五类，避免 106 条重复文案。"""
    failed = [r for r in await store.list_notion_entities() if r.status == NOTION_PUSH_FAILED]
    failed.extend(await store.list_notion_outbox(NOTION_PUSH_FAILED))
    grouped: dict[str, dict[str, Any]] = {}
    for rec in failed:
        message = rec.message or "(no error details)"
        item = grouped.setdefault(message, {"message": message, "count": 0})
        item["count"] += 1
    return sorted(grouped.values(), key=lambda item: item["count"], reverse=True)[:5]
