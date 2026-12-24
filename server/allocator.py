"""进程级内存分配器设置：让 Arrow 的 mimalloc 立即把空闲页还给系统。

向量库（Milvus Lite）开库时用 Arrow 读 Parquet 分段，读文件过程中的临时缓冲用完即弃，
但 mimalloc 默认延迟归还空闲页，要等之后的分配活动才回收：52,477 片段的库开库后常驻多出
约 1.3 GB，峰值也随之抬高。`MIMALLOC_PURGE_DELAY=0` 让空闲页立即归还（实测峰值 3.24 →
1.98 GB、开库后 3.14 → 1.83 GB，检索后的稳定占用不变）。只改分配器行为，不碰任何数据。

mimalloc 在 pyarrow 首次加载时读取环境变量，所以必须在任何依赖导入之前调用；
用户自己设置过该变量时尊重用户的值。
"""

from __future__ import annotations

import os

PURGE_DELAY_ENV = "MIMALLOC_PURGE_DELAY"


def release_idle_memory_promptly() -> str:
    """未设置时把 `MIMALLOC_PURGE_DELAY` 设为 0；返回生效值。"""
    return os.environ.setdefault(PURGE_DELAY_ENV, "0")


__all__ = ["PURGE_DELAY_ENV", "release_idle_memory_promptly"]
