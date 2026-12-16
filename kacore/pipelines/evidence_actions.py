"""已有自检响应的可选阅读动作；只接受已知动作和当前证据 ID，不执行任意路径。"""

from __future__ import annotations

from typing import Any

from kacore.pipelines.prompt_language import PromptLang

ACTION_GUIDANCE: dict[PromptLang, str] = {
    "en": (
        ' You may also return "actions":[{"kind":'
        '"expand_after|expand_before|read_footnote|search_in_doc",'
        '"source_id":"an evidence chunk ID","query":"focused keywords for search_in_doc",'
        '"reason":"short evidence gap"}]. '
        "Use search_in_doc sparingly (at most 1-2 per round) only when a specific retrieved "
        "document clearly concerns the target entity or topic yet lacks a concrete number, "
        "date or table row (pass a chunk source_id from that document and a focused query); "
        "when checking an unconfirmed premise in the question, query neutral topic, method or "
        "setup terms in that document rather than repeating the questionable premise verbatim; "
        "use expand_after or expand_before only when adjacent context is cut off; "
        "do not invent source IDs."
    ),
    "zh": (
        '还可以返回 "actions":[{"kind":'
        '"expand_after|expand_before|read_footnote|search_in_doc",'
        '"source_id":"某条证据的 chunk ID","query":"用于 search_in_doc 的文内聚焦词",'
        '"reason":"简短说明证据缺口"}]。'
        "仅当某篇已检索到的具体文档明显对应目标实体/主题、却缺少具体数字、日期或表格行时，"
        "克制使用 search_in_doc（每轮最多 1–2 个，填该文档某条证据的 source_id 与聚焦 query）；"
        "核对问题中尚未证实或存疑的前提时，改用中性主题、方法或实验设置词检索，不要照搬可疑前提词；"
        "仅在局部上下文被截断时用 expand_after/expand_before；不要编造 source ID。"
    ),
}
_READ_KINDS = frozenset({"expand_after", "expand_before", "read_footnote", "search_in_doc"})


def parse_actions(value: Any) -> list[dict[str, str]]:
    """旧响应没有 actions 时兼容为空；最多八个有界动作，未知字段不执行。"""
    if not isinstance(value, list):
        return []
    parsed: list[dict[str, str]] = []
    for item in value[:8]:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("kind"), str)
            or item["kind"] not in _READ_KINDS
            or not isinstance(item.get("source_id"), str)
        ):
            continue
        reason = str(item.get("reason", ""))[:200]
        raw_query = item.get("query")
        query = str(raw_query).strip()[:200] if isinstance(raw_query, str) else ""
        if item["kind"] == "search_in_doc":
            query = query or reason.strip()[:200]
            if not query:
                continue
        entry: dict[str, str] = {
            "kind": item["kind"],
            "source_id": item["source_id"],
            "reason": reason,
        }
        if query:
            entry["query"] = query
        parsed.append(entry)
    return parsed
