"""对话历史、问答任务追踪、控制台范围状态与 Agent 证据召回服务（`engine/answers/`）。"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from engine.answers.agent_evidence import AGENT_EVIDENCE_MODES
from engine.answers.answer_flow import build_scope as _build_scope
from engine.answers.conversation_context import (
    build_condense_prompt,
    clean_rewrite,
    recent_turns,
)
from engine.answers.retrieval_modes import normalize_retrieval_mode
from engine.common.time_utils import utc_now as _now
from engine.domain.citation_rendering import annotate_sources
from engine.domain.models import ConsoleScopeState, SourceDocument
from engine.domain.prompt_language import prompt_lang
from engine.settings.config import AskAgentConfig

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from engine.answers.agent_evidence import AgentEvidenceOrchestrator
    from engine.answers.ask_progress import ProgressStore
    from engine.domain.models import DocumentChunk
    from engine.llm.adapter import LLMAdapter
    from engine.settings.config import Config
    from engine.storage.base import SourceDocumentStore

logger = logging.getLogger("KnowledgeRepositoryApi")


def _console_scope_state_dict(state: ConsoleScopeState) -> dict[str, Any]:
    return {
        "scope_type": state.scope_type,
        "scope_key": state.scope_key,
        "selected_collection": state.selected_collection,
        "selected_doc_id": state.selected_doc_id,
        "note_doc_id": state.note_doc_id,
        "right_panel": state.right_panel,
        "reading_mode": state.reading_mode,
        "payload": state.payload,
        "updated_at": state.updated_at.isoformat() if state.updated_at else None,
    }



class ChatService:
    """管理聊天历史、控制台作用域持久化、问答任务取消/超时与外部 Agent 证据召回。"""

    def __init__(
        self,
        *,
        source_store: SourceDocumentStore,
        config: Config | None = None,
        llm_adapter: LLMAdapter | None = None,
        progress_store: ProgressStore | None = None,
        agent_evidence_orchestrator: AgentEvidenceOrchestrator | None = None,
        runtime_events: Any | None = None,
        build_source_entry: Callable[[int, DocumentChunk, str], Awaitable[dict[str, Any]]]
        | None = None,
    ) -> None:
        self._source_store = source_store
        self._config = config
        self._llm_adapter = llm_adapter
        self._progress_store = progress_store
        self._agent_evidence_orchestrator = agent_evidence_orchestrator
        self._runtime_events = runtime_events
        self._build_source_entry_cb = build_source_entry
        self._ask_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}

    async def _build_source_entry(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if self._build_source_entry_cb is None:
            raise RuntimeError("build_source_entry callback is not configured")
        return await self._build_source_entry_cb(*args, **kwargs)

    async def get_chat_history(self, conversation_id: str) -> list[dict]:
        """返回某会话的全部消息记录，按时间升序。"""
        return await self._source_store.get_chat_messages(conversation_id)


    async def set_chat_message_locked(
        self, conversation_id: str, msg_idx: int, locked: bool = True
    ) -> dict | None:
        """设置某条聊天消息的锁定/固定状态。msg_idx 为前端展示序号（0-based）。"""
        return await self._source_store.set_chat_message_locked(conversation_id, msg_idx, locked)


    async def clear_chat_history(
        self, conversation_id: str, preserve_locked: bool = False
    ) -> bool:
        """删除某会话消息；preserve_locked=True 时保留已锁定回答。

        先中断该会话进行中的回答，再删记录：否则卡住的任务跑完后会把问答写回已清空的会话。
        返回是否中断了进行中的回答。
        """
        cancelled = await self.cancel_ask(conversation_id)
        await self._source_store.clear_chat_messages(
            conversation_id, preserve_locked=preserve_locked
        )
        return cancelled


    def _track_ask_task(self, cid: str, task: asyncio.Task[dict]) -> None:
        """登记进行中的 ask 任务；任务结束（完成 / 失败 / 取消）时自动注销。"""
        self._ask_tasks.setdefault(cid, set()).add(task)

        def _untrack(done: asyncio.Task[dict]) -> None:
            tasks = self._ask_tasks.get(cid)
            if tasks is None:
                return
            tasks.discard(done)
            if not tasks:
                del self._ask_tasks[cid]

        task.add_done_callback(_untrack)


    async def cancel_ask(self, conversation_id: str) -> bool:
        """中断某会话进行中的 ask 任务（含超时后仍在后台跑的）；返回是否中断了任务。

        回答只在最后一步写 chat_history，取消后不会再写回；该次请求的证据会话随任务释放，
        进度条目立即删除，运行事件记为 cancelled。
        """
        tasks = [t for t in self._ask_tasks.pop(conversation_id, set()) if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            # 等任务真正退出再返回，调用方随后删记录时不会与它的落库交错；
            # 个别不响应取消的步骤最多等 5s，之后任务的结果也不会再有人读取。
            await asyncio.wait(tasks, timeout=5)
        if self._progress_store is not None:
            self._progress_store.discard(conversation_id)
        if not tasks:
            return False
        self._runtime_events.finish(
            operation_id=conversation_id,
            category="llm",
            operation="ask",
            msg="Ask cancelled",
            status="cancelled",
            metadata={"conversation_id": conversation_id, "tasks": len(tasks)},
        )
        logger.info("ask cancelled: conversation_id=%s tasks=%d", conversation_id, len(tasks))
        return True


    async def get_console_scope_state(
        self, scope_type: str, scope_key: str
    ) -> dict[str, Any] | None:
        """读取控制台右侧上下文状态。"""
        state = await self._source_store.get_console_scope_state(scope_type, scope_key)
        return _console_scope_state_dict(state) if state is not None else None


    async def upsert_console_scope_state(
        self,
        scope_type: str,
        scope_key: str,
        *,
        selected_collection: str = "",
        selected_doc_id: str = "",
        note_doc_id: str = "",
        right_panel: str = "",
        reading_mode: str = "",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """持久化控制台右侧上下文状态。"""
        state = ConsoleScopeState(
            scope_type=scope_type,
            scope_key=scope_key,
            selected_collection=selected_collection,
            selected_doc_id=selected_doc_id,
            note_doc_id=note_doc_id,
            right_panel=right_panel,
            reading_mode=reading_mode,
            payload=dict(payload or {}),
            updated_at=_now(),
        )
        await self._source_store.upsert_console_scope_state(state)
        return _console_scope_state_dict(state)


    def _ask_task_timeout_seconds(self) -> int:
        """整条 ask() 任务的总超时（秒），0=不限；每次现读 Config，无需重启生效。"""
        if self._config is None:
            return AskAgentConfig.task_timeout_seconds
        return self._config.get_ask_agent_config().task_timeout_seconds


    def _on_late_ask_result(self, cid: str, retrieval_mode: str, task: asyncio.Task) -> None:  # type: ignore[type-arg]
        """task_timeout_seconds 超时后仍在后台跑的 ask 任务有了结果时补记一条日志。

        任务本身（含 chat_history 落库）不受影响地跑完了；这里只是让用户能在终端页看到
        「迟到的答案其实已经写进去了」，而不是误以为整条请求彻底失败。镜像
        `plugin_initializer._on_late_embedding_probe` 的「非破坏式等待」记录方式。
        """
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(
                "Background ask task (still running after task_timeout_seconds) finally failed: "
                "conversation_id=%s mode=%s: %s",
                cid,
                retrieval_mode,
                exc,
            )
            return
        logger.info(
            "Background ask task (still running after task_timeout_seconds) finished and was "
            "saved to chat_history: conversation_id=%s mode=%s; the frontend can recover it "
            "via /api/chat/history.",
            cid,
            retrieval_mode,
        )


    async def _standalone_question(self, cid: str, question: str, answer_language: str) -> str:
        """多轮对话：结合本会话最近几轮把追问改写成独立问题。

        首轮、无 LLM、失败或改写无变化时返回空串（调用方照原问题走）。
        """
        if self._llm_adapter is None:
            return ""
        try:
            turns = recent_turns(await self._source_store.get_chat_messages(cid))
        except Exception as exc:
            logger.warning("Reading the conversation for a follow-up failed: %s", exc)
            return ""
        if not turns:
            return ""
        user_prompt, system_prompt = build_condense_prompt(
            turns, question, lang=prompt_lang(answer_language, question)
        )
        try:
            text = await self._llm_adapter.generate(
                user_prompt, system_prompt=system_prompt, allow_mock=False
            )
        except Exception as exc:
            logger.warning("Rewriting the follow-up failed; using the question as asked: %s", exc)
            return ""
        rewritten = clean_rewrite(text)
        if not rewritten or rewritten == question.strip():
            return ""
        logger.info("Follow-up rewritten: %r -> %r", question[:80], rewritten[:120])
        return rewritten


    def get_ask_progress(self, conversation_id: str) -> dict | None:
        """返回指定对话的召回进度，不存在或已过期时返回 None。"""
        if self._progress_store is not None:
            return self._progress_store.get(conversation_id)
        return None


    async def retrieve_agent_evidence(
        self,
        *,
        question: str,
        queries: list[str] | None = None,
        collection: str | None = None,
        retrieval_mode: str = "default",
        round_number: int = 1,
        scope_type: str = "",
        scope_key: str = "",
        scope_library_id: str = "",
    ) -> dict[str, Any]:
        """为 Codex/外部 agent 返回分档证据，不调用插件 LLM 或生成最终答案。

        调用方负责问题拆解、充分性判断、纠偏轮次与最终合成。三档都可全局（collection 为空，
        跨全部 active 文档）或按 collection / scope_* 限定范围。
        """
        if self._agent_evidence_orchestrator is None:
            raise RuntimeError("AgentEvidenceOrchestrator is not configured")
        mode, _used_legacy = normalize_retrieval_mode(retrieval_mode)
        if mode not in AGENT_EVIDENCE_MODES:
            raise ValueError(
                "agent evidence mode must be 'default', 'enhanced', or 'deep_thinking'"
            )
        limits = self._agent_evidence_orchestrator.limits(mode)
        if round_number < 1 or round_number > limits["max_rounds"]:
            raise ValueError(
                f"{mode} allows round_number between 1 and {limits['max_rounds']}"
            )
        clean_question = str(question or "").strip()
        if not clean_question:
            raise ValueError("question is required")
        clean_queries = list(queries or [clean_question])
        scope = _build_scope(scope_type, scope_key, scope_library_id)
        outcome = await self._agent_evidence_orchestrator.run(
            mode=mode,
            collection=collection or "",
            queries=clean_queries,
            scope=scope,
        )

        evidence: list[dict[str, Any]] = []
        doc_cache: dict[str, SourceDocument | None] = {}
        meta_cache: dict[str, dict[str, Any]] = {}
        for index, chunk in enumerate(outcome.evidence, start=1):
            evidence.append(
                await self._build_source_entry(chunk, index, doc_cache, meta_cache)
            )
        # agent 自己写正文，需要成品 Harvard 串而不是原始 creators/year。
        annotate_sources(evidence)
        return {
            "question": clean_question,
            "collection": collection or "",
            "requested_retrieval_mode": mode,
            "actual_retrieval_mode": f"agent_{mode}",
            "round": round_number,
            "queries": outcome.queries,
            "limits": limits,
            "evidence": evidence,
            "kept_chunk_ids": outcome.kept_chunk_ids,
            "retrieval_engines": outcome.engines,
            "fallback_reasons": outcome.fallback_reasons,
            "requires_agent_assessment": True,
            "plugin_llm_used": False,
            "full_text_used": False,
        }


__all__ = ["ChatService", "_console_scope_state_dict"]
