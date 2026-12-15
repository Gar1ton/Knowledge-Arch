"""在子进程里解析 PDF（P38）。

为什么不用线程：pymupdf4llm 的版面分析是 Python 代码，放线程里会抢 GIL，处理所有 HTTP 请求的
事件循环被拖慢（实测解析期间 p95 44 ms、最长 121 ms，放进子进程后为 0）；子进程还能让多篇同时解析。

做法：spawn 方式的进程池，默认最多 3 个进程，可由设置项调整上限（且给系统留一个核）；
每个进程只做一篇，做完就退出，不留常驻进程占内存。解析函数与原来是同一个
（`ingest_manager.extract_artifact`），输出不变。
某个子进程崩溃（如 MuPDF 读坏文件）只让这一篇失败；进程池随之作废，下一篇换新池。
"""

from __future__ import annotations

import asyncio
import multiprocessing
import os
import threading
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any, TypeVar

_T = TypeVar("_T")

DEFAULT_MAX_WORKERS = 3
MAX_WORKERS = DEFAULT_MAX_WORKERS

_pool: ProcessPoolExecutor | None = None
_pool_workers = 0
_pool_lock = threading.Lock()


def worker_count(max_workers: int | None = None) -> int:
    """按配置上限（默认 3）返回可用解析进程数，且给系统留一个核。"""
    limit = DEFAULT_MAX_WORKERS if max_workers is None else max(1, int(max_workers))
    return max(1, min(limit, (os.cpu_count() or 2) - 1))


def _executor(workers: int) -> ProcessPoolExecutor:
    global _pool, _pool_workers
    stale: ProcessPoolExecutor | None = None
    with _pool_lock:
        if _pool is None or _pool_workers != workers:
            stale = _pool
            _pool = ProcessPoolExecutor(
                max_workers=workers,
                mp_context=multiprocessing.get_context("spawn"),
                max_tasks_per_child=1,
            )
            _pool_workers = workers
        pool = _pool
    if stale is not None:
        stale.shutdown(wait=False)
    return pool


def _discard(pool: ProcessPoolExecutor) -> None:
    global _pool, _pool_workers
    with _pool_lock:
        if _pool is pool:
            _pool = None
            _pool_workers = 0
    pool.shutdown(wait=False, cancel_futures=True)


async def run_in_subprocess(
    fn: Callable[..., _T],
    *args: Any,
    max_workers: int | None = None,
) -> _T:
    """在解析子进程里调用模块级函数 `fn(*args)`（参数与返回值须可 pickle）。"""
    pool = _executor(worker_count(max_workers))
    try:
        return await asyncio.get_running_loop().run_in_executor(pool, fn, *args)
    except BrokenProcessPool:
        _discard(pool)
        raise


__all__ = ["DEFAULT_MAX_WORKERS", "MAX_WORKERS", "run_in_subprocess", "worker_count"]
