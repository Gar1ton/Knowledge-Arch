"""SQLite 仓储共享的写锁装饰器与日期/JSON 序列化辅助。"""

from __future__ import annotations

import functools
import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, TypeVar

_T = TypeVar("_T")


def _parse_dt(val: str | None) -> datetime | None:
    """解析 ISO8601 时间戳为 UTC datetime。"""
    if not val:
        return None
    if val.endswith("Z"):
        val = val[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(val)
    except ValueError:
        return None


def _format_dt(dt: datetime | None) -> str | None:
    """序列化 datetime 为 ISO8601 字符串。"""
    if dt is None:
        return None
    return dt.isoformat()


def _new_local_coll_key() -> str:
    """为本地集合生成稳定唯一 coll_key（与 zotero 的 'library:key' 命名空间隔离）。"""
    return "L" + uuid.uuid4().hex


def _loads_list(val: str | None) -> list[Any]:
    """安全解析 JSON 数组，失败回退空列表。"""
    try:
        parsed = json.loads(val) if val else []
        return parsed if isinstance(parsed, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def _loads_dict(val: str | None) -> dict[str, Any]:
    """安全解析 JSON 对象，失败回退空 dict。"""
    try:
        parsed = json.loads(val) if val else {}
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _locked_write(fn: Callable[..., Awaitable[_T]]) -> Callable[..., Awaitable[_T]]:
    """写方法互斥装饰器：共享单条 aiosqlite 连接上的写事务互斥与异常回滚。"""

    @functools.wraps(fn)
    async def wrapper(self: Any, *args: Any, **kwargs: Any) -> _T:
        async with self._write_lock:
            try:
                return await fn(self, *args, **kwargs)
            except BaseException:
                await self._db.rollback()
                raise

    return wrapper


__all__ = [
    "_format_dt",
    "_loads_dict",
    "_loads_list",
    "_locked_write",
    "_new_local_coll_key",
    "_parse_dt",
]
