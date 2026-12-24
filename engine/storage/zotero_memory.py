"""Zotero 镜像表组与账户绑定内存实现。"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine.domain.models import (
        Collection,
        SourceDocument,
        ZoteroAttachment,
        ZoteroCollection,
        ZoteroItem,
        ZoteroLibrary,
        ZoteroRelation,
        ZoteroTag,
    )


class InMemoryZoteroMixin:
    _collections: dict[str, Collection]
    _doc_collections: dict[str, list[str]]
    _documents: dict[str, SourceDocument]
    _chunks: dict
    _page_chunks: dict
    _lightrag_status: dict
    _zlibraries: dict[str, ZoteroLibrary]
    _zcollections: dict[tuple[str, str], ZoteroCollection]
    _zitems: dict[tuple[str, str], ZoteroItem]
    _zattachments: dict[tuple[str, str], ZoteroAttachment]
    _zcollection_items: set[tuple[str, str, str]]
    _zitem_tags: dict[tuple[str, str], list[ZoteroTag]]
    _zrelations: set[tuple[str, str, str, str]]
    _source_account_bindings: dict[str, dict[str, str]]
    _zotero_account_identities: dict[str, dict[str, str]]

    async def upsert_zotero_library(self, library: ZoteroLibrary) -> None:
        self._zlibraries[library.library_id] = copy.deepcopy(library)


    async def upsert_zotero_collection(self, collection: ZoteroCollection) -> None:
        self._zcollections[(collection.library_id, collection.collection_key)] = copy.deepcopy(
            collection
        )


    async def upsert_zotero_item(self, item: ZoteroItem) -> None:
        self._zitems[(item.library_id, item.item_key)] = copy.deepcopy(item)


    async def upsert_zotero_attachment(self, attachment: ZoteroAttachment) -> None:
        self._zattachments[(attachment.library_id, attachment.attachment_key)] = copy.deepcopy(
            attachment
        )


    async def set_item_collections(
        self, library_id: str, item_key: str, collection_keys: list[str]
    ) -> None:
        self._zcollection_items = {
            t for t in self._zcollection_items if not (t[0] == library_id and t[2] == item_key)
        }
        for key in collection_keys:
            self._zcollection_items.add((library_id, key, item_key))


    async def replace_item_tags(
        self, library_id: str, item_key: str, tags: list[ZoteroTag]
    ) -> None:
        self._zitem_tags[(library_id, item_key)] = [copy.deepcopy(t) for t in tags]


    async def upsert_zotero_relation(self, relation: ZoteroRelation, library_id: str) -> None:
        self._zrelations.add(
            (
                library_id,
                relation.source_item_key,
                relation.relation_type,
                relation.target_item_key,
            )
        )


    async def list_zotero_items(self, library_id: str | None = None) -> list[ZoteroItem]:
        items = self._zitems.values()
        if library_id is not None:
            items = [i for i in items if i.library_id == library_id]
        ordered = sorted(items, key=lambda i: (i.library_id, i.item_key))
        return [copy.deepcopy(i) for i in ordered]


    async def get_zotero_item(self, library_id: str, item_key: str) -> ZoteroItem | None:
        item = self._zitems.get((library_id, item_key))
        return copy.deepcopy(item) if item is not None else None


    async def list_zotero_attachments(
        self, library_id: str, parent_item_key: str | None = None
    ) -> list[ZoteroAttachment]:
        atts = [a for a in self._zattachments.values() if a.library_id == library_id]
        if parent_item_key is not None:
            atts = [a for a in atts if a.parent_item_key == parent_item_key]
        ordered = sorted(atts, key=lambda a: a.attachment_key)
        return [copy.deepcopy(a) for a in ordered]


    async def list_item_tags(self, library_id: str, item_key: str) -> list[ZoteroTag]:
        tags = self._zitem_tags.get((library_id, item_key), [])
        ordered = sorted(tags, key=lambda t: t.tag)
        return [copy.deepcopy(t) for t in ordered]


    async def get_collection_descendants(
        self, library_id: str, collection_key: str
    ) -> list[str]:
        # 自顶向下 BFS 遍历集合树，含自身。
        if (library_id, collection_key) not in self._zcollections:
            return []
        children: dict[str, list[str]] = {}
        for (lib, ck), coll in self._zcollections.items():
            if lib != library_id:
                continue
            children.setdefault(coll.parent_collection_key, []).append(ck)
        result: list[str] = []
        queue = [collection_key]
        seen: set[str] = set()
        while queue:
            cur = queue.pop(0)
            if cur in seen:
                continue
            seen.add(cur)
            result.append(cur)
            queue.extend(children.get(cur, []))
        return result


    async def get_items_in_collections(
        self, library_id: str, collection_keys: list[str]
    ) -> list[str]:
        wanted = set(collection_keys)
        items = {
            t[2]
            for t in self._zcollection_items
            if t[0] == library_id and t[1] in wanted
        }
        return sorted(items)


    async def get_items_with_tag(self, library_id: str, tag: str) -> list[str]:
        items = {
            key[1]
            for key, tags in self._zitem_tags.items()
            if key[0] == library_id and any(t.tag == tag for t in tags)
        }
        return sorted(items)


    async def get_source_account_binding(self, source: str) -> dict[str, str] | None:
        value = self._source_account_bindings.get(source)
        return copy.deepcopy(value) if value else None


    async def set_source_account_binding(
        self, source: str, account_id: str, account_name: str = ""
    ) -> None:
        self._source_account_bindings[source] = {
            "account_id": account_id,
            "account_name": account_name,
        }


    async def get_zotero_account_identity(self, namespace: str) -> dict[str, str] | None:
        value = self._zotero_account_identities.get(namespace)
        return copy.deepcopy(value) if value else None


    async def link_zotero_account_identity(
        self, namespace: str, account_key: str, library_id: str, access_mode: str
    ) -> None:
        self._zotero_account_identities[namespace] = {
            "account_key": account_key,
            "library_id": library_id,
            "access_mode": access_mode,
        }


    async def purge_zotero_mirror(self) -> None:
        zotero_doc_ids = [
            doc_id
            for doc_id, doc in self._documents.items()
            if getattr(doc.origin, "value", doc.origin) == "zotero"
        ]
        zotero_collections = [
            value
            for value in self._collections.values()
            if getattr(value.origin, "value", value.origin) == "zotero"
        ]
        zotero_collection_keys = {value.coll_key for value in zotero_collections}
        zotero_collection_names = {value.name for value in zotero_collections}
        for doc_id in zotero_doc_ids:
            await self.delete_document(doc_id)
        self._collections = {
            key: value
            for key, value in self._collections.items()
            if getattr(value.origin, "value", value.origin) != "zotero"
        }
        self._notes = {
            note_id: note
            for note_id, note in self._notes.items()
            if note.library_id == "LOCAL"
        }
        removed_job_ids = {
            job_id
            for job_id, job in self._build_jobs.items()
            if str(job.get("collection") or "") in zotero_collection_names
        }
        self._build_jobs = {
            job_id: job
            for job_id, job in self._build_jobs.items()
            if job_id not in removed_job_ids
        }
        self._codex_graph_tasks = {
            task_id: task
            for task_id, task in self._codex_graph_tasks.items()
            if str(task.get("job_id") or "") not in removed_job_ids
        }
        self._console_scope_states = {
            key: state
            for key, state in self._console_scope_states.items()
            if state.selected_doc_id not in zotero_doc_ids
            and state.note_doc_id not in zotero_doc_ids
            and state.selected_collection not in zotero_collection_names
            and not (
                state.scope_type == "document" and state.scope_key in zotero_doc_ids
            )
            and not (
                state.scope_type == "collection"
                and state.scope_key in zotero_collection_keys | zotero_collection_names
            )
        }
        self._zlibraries = {
            key: value for key, value in self._zlibraries.items() if key == "LOCAL"
        }
        self._zcollections = {
            key: value
            for key, value in self._zcollections.items()
            if getattr(value.origin, "value", value.origin) != "zotero"
        }
        self._zitems = {
            key: value
            for key, value in self._zitems.items()
            if getattr(value.origin, "value", value.origin) != "zotero"
        }
        self._zattachments = {
            key: value for key, value in self._zattachments.items() if key[0] == "LOCAL"
        }
        self._zcollection_items = {
            value for value in self._zcollection_items if value[0] == "LOCAL"
        }
        self._zitem_tags = {
            key: value for key, value in self._zitem_tags.items() if key[0] == "LOCAL"
        }
        self._zrelations = {
            value for value in self._zrelations if value[0] == "LOCAL"
        }


__all__ = ["InMemoryZoteroMixin"]
