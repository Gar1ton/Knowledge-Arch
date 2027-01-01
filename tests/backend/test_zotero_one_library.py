"""本地与在线两种读法镜像的是同一个 Zotero 库（P74）：切换读法不再多出一份。"""
from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
from test_zotero_sync import ATT, ITEM, _build_zotero_db, _make_pdf, _pipeline

from engine.api import KnowledgeRepositoryApi
from engine.domain.models import (
    DocumentLifecycle,
    DocumentOrigin,
    ScopedNote,
    SourceDocument,
)
from engine.settings.config import Config
from engine.zotero.web_api import ZoteroWebApiClient

LOCAL_ID, ONLINE_ID = f"1_{ITEM}_{ATT}", f"123_{ITEM}_{ATT}"


class _Cloud:
    """和本地库是同一个账号：条目、附件、集合的 key 与版本号都一样。"""

    def __init__(self, pdf: Path, *, attachment: str = ATT) -> None:
        self.pdf, self.attachment, self.downloads = pdf, attachment, 0

    def get_current_key(self) -> dict[str, Any]:
        return {"userID": 123, "username": "alice",
                "access": {"user": {"library": True, "files": True}}}

    def list_user_collections(self, _user_id: str) -> list[dict[str, Any]]:
        return [{"key": "COLLAAAA", "data": {"key": "COLLAAAA", "name": "Value Ecology"}}]

    def list_user_items(self, _user_id: str) -> list[dict[str, Any]]:
        return [
            {"key": ITEM, "version": 1, "data": {
                "key": ITEM, "itemType": "journalArticle", "title": "Ecological Value",
                "collections": ["COLLAAAA"]}},
            {"key": self.attachment, "version": 1, "data": {
                "key": self.attachment, "itemType": "attachment", "parentItem": ITEM,
                "contentType": "application/pdf", "filename": "paper.pdf",
                "linkMode": "imported_file"}}]

    def download_user_file(self, _user: str, _key: str, target: Path) -> Path:
        self.downloads += 1
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.pdf.read_bytes())
        return target


def _switch(pipeline: Any, mode: str, data_dir: Path, sync_mode: str, cloud: _Cloud,
            tmp_path: Path) -> None:
    pipeline._config = Config({"zotero_sync": {
        "enabled": True, "zotero_data_dir": str(data_dir), "sync_mode": sync_mode,
        "access_mode": mode}})
    pipeline._web_client_factory = lambda _key: cloud
    pipeline._zotero_api_key_provider = lambda: "k"
    pipeline._web_cache_dir = tmp_path / "web"


@pytest.fixture
def library(tmp_path: Path) -> Path:
    data_dir = tmp_path / "Zotero"
    data_dir.mkdir()
    _build_zotero_db(data_dir, version=1)
    _make_pdf(tmp_path / "cloud.pdf")
    return data_dir


@pytest.mark.parametrize("first", ["local", "server"])
async def test_switching_the_reading_mode_keeps_one_copy(
        tmp_path: Path, library: Path, first: str) -> None:
    store, pipeline, indexed, removed = _pipeline(tmp_path, library, "strict")
    cloud = _Cloud(tmp_path / "cloud.pdf")
    _switch(pipeline, first, library, "strict", cloud, tmp_path)
    await pipeline.pull()
    [doc] = await store.list_documents()
    assert doc.doc_id == (LOCAL_ID if first == "local" else ONLINE_ID)
    collections = {c.coll_key for c in await store.list_collections()}

    for mode in ("server", "local", "server"):
        _switch(pipeline, mode, library, "strict", cloud, tmp_path)
        result = await pipeline.pull()
        assert result.skipped_unchanged == 1 and not result.new_document_ids
    assert [d.doc_id for d in await store.list_documents()] == [doc.doc_id]
    assert {c.coll_key for c in await store.list_collections()} == collections
    assert indexed == [doc.doc_id] and removed == []                  # 没有重新入库
    assert cloud.downloads == (0 if first == "local" else 1)


async def _second_copy(store: Any, pipeline: Any, **changes: Any) -> SourceDocument:
    """旧版本切换读法后多出来的那份：同一附件，编号是另一种读法的。"""
    [doc] = await store.list_documents()
    copy = dataclasses.replace(doc, **{"doc_id": ONLINE_ID, "library_id": "123", **changes})
    await store.add_document(copy)
    bundle = pipeline._ingest.library_dir / copy.doc_id
    bundle.mkdir(parents=True)
    return copy


@pytest.mark.parametrize("sync_mode", ["strict", "conservative", "archive"])
async def test_an_existing_second_copy_is_merged_and_its_notes_move(
        tmp_path: Path, library: Path, sync_mode: str) -> None:
    store, pipeline, _indexed, removed = _pipeline(tmp_path, library, sync_mode)
    await pipeline.pull()
    copy = await _second_copy(store, pipeline)
    await store.add_scoped_note(ScopedNote(
        id="n1", scope_type="document", scope_key=copy.doc_id, doc_id=copy.doc_id,
        content="my note"))

    result = await pipeline.pull()

    assert result.merged_document_ids == [ONLINE_ID] and removed == [ONLINE_ID]
    assert [d.doc_id for d in await store.list_documents()] == [LOCAL_ID]
    [note] = await store.list_scoped_notes("document", LOCAL_ID)
    assert (note.content, note.doc_id) == ("my note", LOCAL_ID)
    assert not (pipeline._ingest.library_dir / ONLINE_ID).exists()
    assert (pipeline._ingest.library_dir / LOCAL_ID).exists()
    assert (await pipeline.pull()).merged_document_ids == []


async def test_papers_deleted_in_zotero_follow_the_sync_mode_under_the_old_number(
        tmp_path: Path, library: Path) -> None:
    store, pipeline, *_ = _pipeline(tmp_path, library, "conservative")
    await pipeline.pull()
    await _second_copy(store, pipeline)
    await store.add_document(dataclasses.replace(
        await store.get_document(LOCAL_ID), doc_id="123_GONE_GONEATT", library_id="123",
        zotero_item_key="GONE", attachment_key="GONEATT"))
    await pipeline.pull()
    gone = await store.get_document("123_GONE_GONEATT")
    assert gone.lifecycle_state is DocumentLifecycle.DETACHED


async def test_a_paper_whose_current_copy_failed_is_left_alone(
        tmp_path: Path, library: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Zotero 里还在、只是当前那份没摄入成功：旧的那份不能删。"""
    store, pipeline, *_ = _pipeline(tmp_path, library, "strict")
    await pipeline.pull()
    await _second_copy(store, pipeline)
    await _second_copy_of_missing(store)

    async def fail(**_kw: Any) -> None:
        raise RuntimeError("disk full")

    _build_second_attachment(library)
    monkeypatch.setattr(pipeline._ingest, "process_attachment", fail)
    result = await pipeline.pull()
    assert result.errors and await store.get_document("123_ITEM2_ATT2") is not None


async def _second_copy_of_missing(store: Any) -> None:
    await store.add_document(SourceDocument(
        doc_id="123_ITEM2_ATT2", title="Other", file_path="/x.pdf",
        content_type="application/pdf", size_bytes=1, content_hash="h", collection="Zotero",
        library_id="123", zotero_item_key="ITEM2", attachment_key="ATT2",
        origin=DocumentOrigin.ZOTERO, read_only=True))


def _build_second_attachment(data_dir: Path) -> None:
    from test_zotero_sync import _add_standalone_attachment

    _add_standalone_attachment(data_dir, "ATT2", "other.pdf")


async def test_a_different_library_is_not_adopted(tmp_path: Path, library: Path) -> None:
    store, pipeline, *_ = _pipeline(tmp_path, library, "strict")
    await pipeline.pull()
    cloud = _Cloud(tmp_path / "cloud.pdf", attachment="OTHERATT")
    _switch(pipeline, "server", library, "strict", cloud, tmp_path)
    result = await pipeline.pull()
    assert result.new_document_ids == [f"123_{ITEM}_OTHERATT"] and not result.merged_document_ids


@pytest.mark.parametrize("same", [True, False])
async def test_first_online_key_for_a_local_mirror_is_not_an_account_change(
        tmp_path: Path, library: Path, monkeypatch: pytest.MonkeyPatch, same: bool) -> None:
    store, pipeline, *_ = _pipeline(tmp_path, library, "strict")
    await pipeline.pull()
    asked: list[list[str]] = []

    class Client(_Cloud):
        def __init__(self, _key: str) -> None:
            super().__init__(tmp_path / "cloud.pdf")

        def has_any_item(self, _user: str, keys: list[str]) -> bool:
            asked.append(list(keys))
            return same

    monkeypatch.setattr("engine.zotero.web_api.ZoteroWebApiClient", Client)
    saved: dict[str, str] = {}

    class Secrets:
        set_secret = staticmethod(saved.__setitem__)
        get_secret = staticmethod(saved.get)

    api = KnowledgeRepositoryApi(source_store=store, config=Config({}),
                                 secret_store=Secrets())  # type: ignore[arg-type]
    result = await api.save_zotero_server_key("k")
    assert asked == [[ATT]]
    assert (result.get("status") == "account_change_required") is (not same)
    assert bool(saved) is same


def test_has_any_item_asks_for_at_most_fifty_keys() -> None:
    seen: list[str] = []

    class Response:
        headers: dict[str, str] = {}

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def read(self) -> bytes:
            return b'[{"key": "K0"}]'

    def opener(request: Any, timeout: float = 0) -> Response:
        seen.append(request.full_url)
        return Response()

    client = ZoteroWebApiClient("k", opener=opener)
    assert client.has_any_item("123", [f"K{i}" for i in range(80)])
    assert "/users/123/items?" in seen[0] and "K49" in seen[0] and "K50" not in seen[0]
