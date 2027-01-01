"""笔记、对话历史与控制台范围状态内存实现。"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine.domain.models import ConsoleScopeState, ScopedNote


class InMemoryChatNotesMixin:
    _notes: dict[str, ScopedNote]
    _chat_history: dict[str, list[dict]]
    _chat_id_seq: int
    _console_scope_states: dict[tuple[str, str], ConsoleScopeState]

    async def move_document_notes(self, from_doc_id: str, to_doc_id: str) -> None:
        for note in await self.list_scoped_notes("document", from_doc_id):
            self._notes[note.id].doc_id = self._notes[note.id].scope_key = to_doc_id

    async def list_scoped_notes(self, scope_type: str, scope_key: str) -> list[ScopedNote]:
        notes = [
            n
            for n in self._notes.values()
            if n.scope_type == scope_type and n.scope_key == scope_key
        ]
        ordered = sorted(
            notes,
            key=lambda n: (n.updated_at is None, n.updated_at, n.created_at, n.id),
            reverse=True,
        )
        return [copy.deepcopy(n) for n in ordered]


    async def add_scoped_note(self, note: ScopedNote) -> None:
        if note.id in self._notes:
            raise ValueError(f"duplicate note id: {note.id}")
        now = datetime.now(timezone.utc)
        stored = copy.deepcopy(note)
        stored.created_at = stored.created_at or now
        stored.updated_at = stored.updated_at or stored.created_at
        self._notes[stored.id] = stored


    async def get_scoped_note(self, note_id: str) -> ScopedNote | None:
        note = self._notes.get(note_id)
        return copy.deepcopy(note) if note is not None else None


    async def add_chat_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        sources: list | None = None,
        retrieval_mode: str = "",
        locked: bool = False,
        meta: dict | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        message = {
            "id": self._chat_id_seq,
            "role": role,
            "content": content,
            "sources": copy.deepcopy(sources or []),
            "retrieval_mode": retrieval_mode,
            "created_at": now,
            "locked": bool(locked),
            "locked_at": now if locked else None,
            "updated_at": now,
            "meta": copy.deepcopy(meta or {}),
        }
        self._chat_id_seq += 1
        self._chat_history.setdefault(conversation_id, []).append(message)


    async def get_chat_messages(self, conversation_id: str) -> list[dict]:
        return copy.deepcopy(self._chat_history.get(conversation_id, []))


    async def set_chat_message_locked(
        self, conversation_id: str, msg_idx: int, locked: bool
    ) -> dict | None:
        messages = self._chat_history.get(conversation_id, [])
        if msg_idx < 0 or msg_idx >= len(messages):
            return None
        now = datetime.now(timezone.utc).isoformat()
        messages[msg_idx]["locked"] = bool(locked)
        messages[msg_idx]["locked_at"] = now if locked else None
        messages[msg_idx]["updated_at"] = now
        return copy.deepcopy(messages[msg_idx])


    async def clear_chat_messages(
        self, conversation_id: str, preserve_locked: bool = False
    ) -> None:
        if not preserve_locked:
            self._chat_history.pop(conversation_id, None)
            return
        self._chat_history[conversation_id] = [
            m for m in self._chat_history.get(conversation_id, []) if m.get("locked")
        ]


    async def get_console_scope_state(
        self, scope_type: str, scope_key: str
    ) -> ConsoleScopeState | None:
        state = self._console_scope_states.get((scope_type, scope_key))
        return copy.deepcopy(state) if state is not None else None


    async def upsert_console_scope_state(self, state: ConsoleScopeState) -> None:
        stored = copy.deepcopy(state)
        stored.updated_at = stored.updated_at or datetime.now(timezone.utc)
        self._console_scope_states[(stored.scope_type, stored.scope_key)] = stored


__all__ = ["InMemoryChatNotesMixin"]
