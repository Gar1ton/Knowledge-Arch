"""文本句边界截断纯函数（common 层，零业务依赖）。"""
from __future__ import annotations

_SENTENCE_END_CHARS = "。！？.!?"
_CLAUSE_END_CHARS = "，、；：,;"


def clip_at_sentence(text: str, max_chars: int) -> str:
    """截断到 max_chars 内，优先在句读、其次子句边界收尾，加省略号。

    边界须落在窗口后 3/4 段之外（≥ max_chars//4），防止截得过短；无可用边界才
    退回窗口末尾硬截。
    """
    cleaned = text.strip()
    if len(cleaned) <= max_chars:
        return cleaned
    window = cleaned[:max_chars]
    for boundary_chars in (_SENTENCE_END_CHARS, _CLAUSE_END_CHARS):
        idx = max(window.rfind(ch) for ch in boundary_chars)
        if idx >= max_chars // 4:
            return window[: idx + 1] + "…"
    return window + "…"


__all__ = ["clip_at_sentence"]
