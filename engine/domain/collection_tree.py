"""集合树的路径（domain 层·纯函数）：coll_key → 「父 › 子」。"""
from __future__ import annotations

from collections.abc import Iterable

from engine.domain.models import Collection

PATH_SEPARATOR = " › "


def collection_paths(collections: Iterable[Collection], *,
                     separator: str = PATH_SEPARATOR) -> dict[str, str]:
    """每个集合的完整路径。父集合不在其中的当作顶层；脏数据成环时在重复处截断。"""
    by_key = {c.coll_key: c for c in collections if c.coll_key}
    paths: dict[str, str] = {}
    for key in by_key:
        names: list[str] = []
        seen: set[str] = set()
        node = by_key.get(key)
        while node is not None and node.coll_key not in seen:
            seen.add(node.coll_key)
            names.append(node.name)
            node = by_key.get(node.parent_key) if node.parent_key else None
        paths[key] = separator.join(reversed(names))
    return paths


__all__ = ["PATH_SEPARATOR", "collection_paths"]
