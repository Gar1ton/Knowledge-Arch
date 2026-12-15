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
        "Prefer search_in_doc when a retrieved document clearly concerns the target entity or "
        "topic but the shown passage lacks the exact number, date, table row or detail "
        "(pass a chunk source_id from that document and a focused query instead of another "
        "broad corpus query). Use expand_after or expand_before only when adjacent context "
        "is cut off; do not invent source IDs."
    ),
    "zh": (
        '还可以返回 "actions":[{"kind":'
        '"expand_after|expand_before|read_footnote|search_in_doc",'
        '"source_id":"某条证据的 chunk ID","query":"用于 search_in_doc 的文内聚焦词",'
        '"reason":"简短说明证据缺口"}]。'
        "当已检索到的某篇文档明显对应目标实体/主题、但当前片段缺少精确数字、日期、表格行或"
        "细节时，优先用 search_in_doc 在该文档内定向查找（填该文档某条证据的 source_id 与"
        "聚焦 query，避免泛化全库检索）；仅在局部上下文被截断时用 expand_after/expand_before；"
        "不要编造 source ID。"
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
