"""Milvus Lite 的兼容修正：HNSW 检索用上配置的 ef。

Milvus Lite 3.1.1 的检索执行器（`search/executor_indexed.py`）调用索引的 `search()` 时不传检索参数，
并且总带着有效行掩码（去掉被覆盖的旧版本行、过滤条件）。于是 `index/faiss_hnsw.py` 与
`faiss_hnsw_sq.py` 每次都走 `faiss.SearchParametersHNSW(sel=…)` 这条路，而这个参数对象不带
efSearch，faiss 用它的默认值 16——KA 配置的 `hnsw_ef_search` 从来没有生效。全库副本（52,477 片段）
上 recall@10：不过滤 0.987，按 1/7 文档过滤 0.721；efSearch 用 256 后分别为 0.995、0.985，耗时不变。

修法只补这一个漏传的参数：把这两个模块里的 `faiss` 换成转发代理，新建 `SearchParametersHNSW`
而没带 efSearch 时填入配置值；其余一律原样转发，原函数不复制、不改写。上游哪天自己传了
efSearch，代理就不再插手。一个进程只有一个向量库，ef 按进程记一份。
"""

from __future__ import annotations

import importlib
import logging
from typing import Any

logger = logging.getLogger("MilvusLiteVectorStore")

_MODULES = ("milvus_lite.index.faiss_hnsw", "milvus_lite.index.faiss_hnsw_sq")

_configured: dict[str, int] = {}


class _FaissPassingEf:
    """faiss 模块的转发代理：只接管 `SearchParametersHNSW`，没带 efSearch 时填入配置的 ef。"""

    def __init__(self, faiss: Any) -> None:
        self._faiss = faiss

    def __getattr__(self, name: str) -> Any:
        return getattr(self._faiss, name)

    def SearchParametersHNSW(self, *args: Any, **kwargs: Any) -> Any:  # noqa: N802 - 同名转发
        ef = _configured.get("ef")
        if ef is not None and "efSearch" not in kwargs:
            kwargs["efSearch"] = ef
        return self._faiss.SearchParametersHNSW(*args, **kwargs)


def use_hnsw_ef_search(ef: int) -> None:
    """记下配置的 ef，并（幂等地）装上代理；Milvus Lite 不可用时只记值。"""
    _configured["ef"] = int(ef)
    for module_name in _MODULES:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        faiss = getattr(module, "faiss", None)
        if faiss is None:
            logger.warning("Milvus Lite %s changed shape; HNSW ef fix skipped", module_name)
            continue
        if not isinstance(faiss, _FaissPassingEf):
            module.faiss = _FaissPassingEf(faiss)  # type: ignore[attr-defined]


__all__ = ["use_hnsw_ef_search"]
