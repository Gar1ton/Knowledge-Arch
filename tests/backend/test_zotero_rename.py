"""Zotero 里改名或移动附件后，增量同步要跟上（P65）：换路径、标题、作者，不重新解析。

独立附件（没有父条目）的版本号读不到、恒为 0，以前一律算「没变」：file_path 一直指着旧文件。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from engine.documents.ingest_manager import make_document_id
from tests.backend.test_zotero_sync import (
    LIB,
    _add_standalone_attachment,
    _build_zotero_db,
    _make_pdf,
    _pipeline,
)

ATT = "ATTLINK1"
DOC = make_document_id(LIB, ATT, ATT)
OLD = "05 - Chapter 5 River Networks.pdf"
NEW = "Stone (2011) - Chapter 5 River Networks.pdf"


class Library:
    """一个 ZotMoov 目录加一条独立的链接附件，像用户的真实库。"""

    def __init__(self, tmp_path: Path, name: str = OLD) -> None:
        self.data_dir, self.root = tmp_path / "Zotero", tmp_path / "zotmoov"
        self.data_dir.mkdir()
        _build_zotero_db(self.data_dir, with_attachment=False)
        self._sql("INSERT INTO items VALUES (900, 2, 1, ?, 1, '', '')", ATT)
        self._sql("INSERT INTO itemAttachments VALUES (900, NULL, 2, 'application/pdf', ?, NULL)",
                  f"attachments:sna/{name}")
        _make_pdf(self.root / "sna" / name)
        self.store, self.pipeline, self.indexed, self.removed = _pipeline(
            tmp_path, self.data_dir, "strict_mirror", storage_mode="zotmoov",
            extra={"zotmoov_root": str(self.root)})

    def _sql(self, statement: str, *args: str) -> None:
        with sqlite3.connect(self.data_dir / "zotero.sqlite") as db:
            db.execute(statement, args)
        db.close()

    def rename(self, old: str, new: str) -> None:
        target = self.root / new
        target.parent.mkdir(parents=True, exist_ok=True)
        (self.root / old).rename(target)
        self.point_to(new)

    def point_to(self, new: str) -> None:
        self._sql("UPDATE itemAttachments SET path = ? WHERE itemID = 900", f"attachments:{new}")

    async def doc(self):
        return await self.store.get_document(DOC)


async def test_rename_updates_path_title_and_author_without_reprocessing(tmp_path: Path) -> None:
    lib = Library(tmp_path)
    await lib.pipeline.pull()
    before = await lib.store.list_chunks(DOC)
    assert (await lib.doc()).title == OLD and lib.indexed == [DOC]

    lib.rename(f"sna/{OLD}", f"sna/{NEW}")
    result = await lib.pipeline.pull()

    doc = await lib.doc()
    assert doc.file_path == str(lib.root / "sna" / NEW)
    assert doc.title == "Chapter 5 River Networks"
    assert doc.local_meta["creators"] == ["Stone"] and doc.local_meta["year"] == "2011"
    assert result.changed_document_ids == [DOC] and not result.errors
    assert lib.indexed == [DOC] and lib.removed == []  # 没有重新索引
    assert [c.chunk_id for c in await lib.store.list_chunks(DOC)] == [c.chunk_id for c in before]

    again = await lib.pipeline.pull()
    assert again.changed_document_ids == [] and again.skipped_unchanged == 1


async def test_moving_to_another_folder_only_changes_the_path(tmp_path: Path) -> None:
    lib = Library(tmp_path, NEW)
    await lib.pipeline.pull()
    lib.rename(f"sna/{NEW}", f"theory/{NEW}")
    await lib.pipeline.pull()
    doc = await lib.doc()
    assert doc.file_path == str(lib.root / "theory" / NEW)
    assert doc.title == "Chapter 5 River Networks" and doc.local_meta["creators"] == ["Stone"]


async def test_link_broken_before_the_upgrade_is_repaired(tmp_path: Path) -> None:
    """旧版本已经同步过改名：镜像表里是新名字，文档还指着旧文件。"""
    lib = Library(tmp_path)
    await lib.pipeline.pull()
    doc = await lib.doc()
    lib.rename(f"sna/{OLD}", f"sna/{NEW}")
    await lib.pipeline.pull()
    doc = await lib.doc()
    doc.file_path, doc.title = str(lib.root / "sna" / OLD), OLD
    doc.local_meta = {k: v for k, v in doc.local_meta.items() if k not in ("creators", "year")}
    await lib.store.update_document(doc)

    await lib.pipeline.pull()
    doc = await lib.doc()
    assert doc.file_path == str(lib.root / "sna" / NEW)
    assert doc.title == "Chapter 5 River Networks" and doc.local_meta["creators"] == ["Stone"]


async def test_file_not_there_yet_is_left_alone_and_picked_up_later(tmp_path: Path) -> None:
    """Zotero 已改名，网盘还没把文件同步过来：不动文档，等文件到了再换。"""
    lib = Library(tmp_path)
    await lib.pipeline.pull()
    lib.point_to(f"sna/{NEW}")
    (lib.root / "sna" / OLD).rename(tmp_path / "in-transit.pdf")
    result = await lib.pipeline.pull()
    doc = await lib.doc()
    assert doc.title == OLD and result.changed_document_ids == [] and lib.removed == []

    (tmp_path / "in-transit.pdf").rename(lib.root / "sna" / NEW)
    await lib.pipeline.pull()
    assert (await lib.doc()).file_path == str(lib.root / "sna" / NEW)


async def test_a_different_file_under_the_new_name_is_processed_again(tmp_path: Path) -> None:
    lib = Library(tmp_path)
    await lib.pipeline.pull()
    lib.rename(f"sna/{OLD}", f"sna/{NEW}")
    _make_pdf(lib.root / "sna" / NEW, "A corrected edition with other text. " * 5)
    await lib.pipeline.pull()
    assert lib.indexed == [DOC, DOC]
    assert "corrected edition" in (await lib.store.list_chunks(DOC))[0].text


@pytest.mark.parametrize(("found", "expected"), [
    (["Stone, John"], ["Stone, John"]),  # 同一个人，论文里核对出的全名更完整
    (["Kiko, Jane"], ["Stone"]),
])
async def test_full_name_from_the_paper_survives_a_matching_surname(
    tmp_path: Path, found: list[str], expected: list[str]
) -> None:
    lib = Library(tmp_path)
    await lib.pipeline.pull()
    doc = await lib.doc()
    doc.local_meta = {**doc.local_meta, "creators": found}
    await lib.store.update_document(doc)
    lib.rename(f"sna/{OLD}", f"sna/{NEW}")
    await lib.pipeline.pull()
    assert (await lib.doc()).local_meta["creators"] == expected


async def test_rename_of_a_copied_original_keeps_the_copy(tmp_path: Path) -> None:
    """managed_copy：原件在制品包里，改名只换标题和作者。"""
    data_dir = tmp_path / "Zotero"
    data_dir.mkdir()
    _build_zotero_db(data_dir, with_attachment=False)
    _add_standalone_attachment(data_dir, ATT, OLD)
    store, pipeline, indexed, _ = _pipeline(tmp_path, data_dir, "conservative")
    await pipeline.pull()
    copy = (await store.get_document(DOC)).file_path

    folder = data_dir / "storage" / ATT
    (folder / OLD).rename(folder / NEW)
    with sqlite3.connect(data_dir / "zotero.sqlite") as db:
        db.execute("UPDATE itemAttachments SET path = ? WHERE itemID = 900", (f"storage:{NEW}",))
    db.close()
    await pipeline.pull()
    doc = await store.get_document(DOC)
    assert doc.file_path == copy and doc.title == "Chapter 5 River Networks"
    assert doc.local_meta["creators"] == ["Stone"] and indexed == [DOC]
