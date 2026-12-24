"""核心业务异常定义（domain 层·零外部依赖）。

将原本散落在 `api.py` 与 `answers/answer_errors.py` 的纯领域异常集中在此，
使 `documents`、`graph`、`zotero`、`answers` 各领域服务可直接抛出而不互相反向依赖。
"""

from __future__ import annotations

_DEFAULT_GRAPH_MIXED_MODE = "graph_mixed"


class ReadOnlyError(RuntimeError):
    """Zotero 同步来源（只读）被尝试修改/删除时抛出。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class LightRAGNotReadyError(RuntimeError):
    """LightRAG 图谱未就绪时抛出。"""

    def __init__(self, collection: str, reason: str, *, build_available: bool = False) -> None:
        super().__init__(reason)
        self.collection = collection
        self.reason = reason
        self.build_available = build_available


class GraphMixedQueryError(RuntimeError):
    """图谱混合检索已就绪但查询执行失败。"""

    def __init__(
        self, collection: str, reason: str, *, mode: str = _DEFAULT_GRAPH_MIXED_MODE
    ) -> None:
        super().__init__(reason)
        self.collection = collection
        self.reason = reason
        self.mode = mode


class AskTaskTimeoutError(RuntimeError):
    """整条 ask() 任务超过 `ask.task_timeout_seconds` 仍未完成。"""

    def __init__(self, conversation_id: str, timeout_seconds: int) -> None:
        super().__init__(
            f"ask task exceeded task_timeout_seconds={timeout_seconds}s "
            f"(conversation_id={conversation_id}); still running in background"
        )
        self.conversation_id = conversation_id
        self.timeout_seconds = timeout_seconds


class AskCancelledError(RuntimeError):
    """ask() 任务在完成前被 `cancel_ask()` 中断（清空聊天时）。"""

    def __init__(self, conversation_id: str) -> None:
        super().__init__(f"ask task was cancelled (conversation_id={conversation_id})")
        self.conversation_id = conversation_id


class FullTextConfirmationRequiredError(RuntimeError):
    """全文读取量超过确认阈值，且调用方尚未显式确认。"""

    def __init__(
        self,
        doc_id: str,
        *,
        title: str,
        total_chars: int,
        requested_chars: int,
        threshold_chars: int,
        estimated_tokens: int,
    ) -> None:
        super().__init__(
            f"full-text read of {requested_chars} chars exceeds the "
            f"{threshold_chars}-char confirmation threshold; resend with confirmed=true"
        )
        self.doc_id = doc_id
        self.title = title
        self.total_chars = total_chars
        self.requested_chars = requested_chars
        self.threshold_chars = threshold_chars
        self.estimated_tokens = estimated_tokens


class FullTextDocumentUnavailableError(RuntimeError):
    """全文检索指定的文档不可读：库里没有，或 clean.md 制品缺失。"""

    def __init__(self, doc_id: str, reason: str) -> None:
        super().__init__(f"full-text document unavailable ({reason}): {doc_id}")
        self.doc_id = doc_id
        self.reason = reason


class FullTextGenerationFailedError(RuntimeError):
    """整篇正文已成功读出，但 LLM 生成失败（最常见原因是超出上下文窗口）。"""

    def __init__(self, doc_id: str, total_chars: int, reason: str) -> None:
        super().__init__(reason)
        self.doc_id = doc_id
        self.total_chars = total_chars
        self.reason = reason


__all__ = [
    "AskCancelledError",
    "AskTaskTimeoutError",
    "FullTextConfirmationRequiredError",
    "FullTextDocumentUnavailableError",
    "FullTextGenerationFailedError",
    "GraphMixedQueryError",
    "LightRAGNotReadyError",
    "ReadOnlyError",
]
