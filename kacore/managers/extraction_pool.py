"""在子进程里解析 PDF（P38）。

为什么不用线程：版面分析（找图、分栏、拼段落）有大量 Python 代码，放线程里会抢 GIL，
处理所有 HTTP 请求的事件循环被拖慢（实测解析期间 p95 44 ms、最长 121 ms，放进子进程后为 0）；
子进程还能让多篇同时解析。

做法：spawn 方式的进程池，默认最多 3 个进程，可由设置项调整上限（且给系统留一个核）；
每个进程只做一篇，做完就退出，不留常驻进程占内存。解析函数与原来是同一个
（`ingest_manager.extract_artifact`），输出不变。
某个子进程崩溃（如 MuPDF 读坏文件）只让这一篇失败；进程池随之作废，下一篇换新池。

子进程不能比后端活得久（P55）：后端退出时 teardown 调 `shutdown()` 收走进程池；后端被直接结束
（来不及 teardown）时，子进程启动时开的看门线程发现父进程消失就立即退出。否则在 Windows 上
它们会一直占着内置 Python 的 `.pyd`，安装新版本时写不进去。
"""

from __future__ import annotations

import asyncio
import contextlib
import multiprocessing
import os
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from multiprocessing.connection import wait as wait_for_sentinels
from multiprocessing.process import BaseProcess
from typing import Any, TypeVar

_T = TypeVar("_T")

DEFAULT_MAX_WORKERS = 3
# 非 Windows 上轮询父进程的间隔；Windows 上直接等父进程句柄，不轮询。
_PARENT_POLL_SECONDS = 1.0
# shutdown() 等每个子进程结束的上限（terminate 之后通常立即结束）。
_WORKER_JOIN_SECONDS = 5.0

_pool: ProcessPoolExecutor | None = None
_pool_workers = 0
_pool_lock = threading.Lock()


def _wait_for_parent_then_exit(parent_pid: int) -> None:
    """阻塞到父进程（后端）消失，然后立即结束本子进程（不跑任何清理，进行中的解析作废）。"""
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        synchronize, infinite = 0x00100000, 0xFFFFFFFF
        handle = kernel32.OpenProcess(synchronize, False, parent_pid)
        if handle:  # 打不开说明父进程已经不在了
            kernel32.WaitForSingleObject(handle, infinite)
    else:
        # 父进程死后子进程被 init（或 subreaper）收养，getppid() 随之改变。
        while os.getppid() == parent_pid:
            time.sleep(_PARENT_POLL_SECONDS)
    os._exit(0)


def _watch_parent(parent_pid: int) -> None:
    """进程池子进程的 initializer：开一个看门线程，父进程消失即退出。"""
    threading.Thread(
        target=_wait_for_parent_then_exit,
        args=(parent_pid,),
        name="ka-extraction-parent-watch",
        daemon=True,
    ).start()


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
                initializer=_watch_parent,
                initargs=(os.getpid(),),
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


def shutdown() -> None:
    """收走进程池并结束它的全部子进程（后端退出 / 软重启时由 teardown 调用；会阻塞至多几秒）。

    进行中的解析随之失败；之后再调用 `run_in_subprocess` 会建新池。
    """
    global _pool, _pool_workers
    with _pool_lock:
        pool, _pool, _pool_workers = _pool, None, 0
    if pool is None:
        return
    # shutdown() 会清掉 _processes，先取出来。
    processes = list((pool._processes or {}).values())
    pool.shutdown(wait=False, cancel_futures=True)
    for process in processes:
        with contextlib.suppress(OSError, ValueError):
            process.terminate()
    for process in _still_running(processes, _WORKER_JOIN_SECONDS):
        with contextlib.suppress(OSError, ValueError):
            process.kill()
    _still_running(processes, _WORKER_JOIN_SECONDS)


def _still_running(processes: list[BaseProcess], timeout: float) -> list[BaseProcess]:
    """等子进程结束（至多 timeout 秒），返回仍在运行的。

    看 sentinel 而不是 is_alive()：进程池的管理线程也会 join 同一批进程，
    两个线程抢着回收时 is_alive() 可能把已结束的进程报成还活着。
    """
    pending: dict[Any, BaseProcess] = {}
    for process in processes:
        with contextlib.suppress(ValueError):  # 已 close() 的进程没有 sentinel
            pending[process.sentinel] = process
    deadline = time.monotonic() + timeout
    while pending:
        remaining = max(0.0, deadline - time.monotonic())
        for sentinel in wait_for_sentinels(list(pending), remaining):
            pending.pop(sentinel, None)
        if remaining == 0:
            break
    return list(pending.values())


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


__all__ = ["DEFAULT_MAX_WORKERS", "run_in_subprocess", "shutdown", "worker_count"]
