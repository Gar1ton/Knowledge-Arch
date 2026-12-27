"""清掉 Zotero 文档删除后留在 library/ 里的制品包（P66）。

为何存在：严格镜像删除文档时只删了数据库记录和向量，正文、图片等派生文件一直留在磁盘上。
每次同步顺带清掉以前留下的；只认本 Zotero 库前缀的目录，本地上传的文档与原始 PDF 都不会碰到。
"""
from __future__ import annotations

import logging
import shutil
from collections.abc import Collection
from pathlib import Path

logger = logging.getLogger("ZoteroSync")


def remove_orphan_bundles(
    library_dir: Path, library_id: str, known: Collection[str], removed: Collection[str] = ()
) -> list[str]:
    """删除库里已没有对应文档的制品包，返回目录名。

    `removed` 是本次刚删掉的文档：从 KA 推送到 Zotero 的文档沿用本地编号，没有库前缀。
    """
    if not library_id or not library_dir.is_dir():
        return []
    gone: list[str] = []
    for bundle in library_dir.iterdir():
        ours = bundle.name.startswith(f"{library_id}_") or bundle.name in removed
        if not ours or bundle.name in known or bundle.is_symlink() or not bundle.is_dir():
            continue
        shutil.rmtree(bundle, ignore_errors=True)
        gone.append(bundle.name)
    if gone:
        logger.info("Removed %d leftover document folders", len(gone))
    return gone


__all__ = ["remove_orphan_bundles"]
