"""有预算的证据阅读视图；原 chunk 文本、hash 和引用 ID 保持 canonical 身份。"""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from engine.common.token_budget import default_tokenizer

if TYPE_CHECKING:
    from engine.domain.models import DocumentChunk
    from engine.storage.base import SourceDocumentStore


_TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$")


def _has_table_rows(text: str) -> bool:
    """文本是否包含 Markdown 表格行（以 ``|`` 开头且至少两列分隔符）。"""
    return any(ln.lstrip().startswith("|") and ln.count("|") >= 2 for ln in text.splitlines())


def _has_table_separator(text: str) -> bool:
    """文本是否已自带 Markdown 表格分隔行（``| --- | --- |``）。"""
    return any(_TABLE_SEP_RE.match(ln.strip()) for ln in text.splitlines())


def _extract_last_table_header(text: str) -> str:
    """从前置分块中提取最后一组「表头行 + 分隔行」；未命中返回空串。"""
    lines = text.splitlines()
    header = ""
    for i in range(1, len(lines)):
        sep = lines[i].strip()
        head = lines[i - 1].strip()
        if _TABLE_SEP_RE.match(sep) and head.count("|") >= 2:
            header = f"{head}\n{sep}"
    return header


def find_table_header(
    chunk: DocumentChunk, doc_chunks: list[DocumentChunk], *, max_lookback: int = 5
) -> str:
    """为缺失表头分隔线的 Markdown 表格块向前回溯同文档/同节表头（不改原块）。"""
    if not _has_table_rows(chunk.text) or _has_table_separator(chunk.text):
        return ""
    rev = chunk.metadata.get("revision_id")
    sec = chunk.metadata.get("section_path")
    preceding = sorted(
        (
            c
            for c in doc_chunks
            if c.ordinal < chunk.ordinal
            and c.metadata.get("chunk_kind", "body") == "body"
            and (not rev or c.metadata.get("revision_id") == rev)
        ),
        key=lambda c: c.ordinal,
        reverse=True,
    )
    for prev in preceding[:max_lookback]:
        prev_sec = prev.metadata.get("section_path")
        if (
            isinstance(sec, list)
            and sec
            and isinstance(prev_sec, list)
            and prev_sec
            and prev_sec != sec
        ):
            break
        header = _extract_last_table_header(prev.text)
        if header:
            return header
    return ""


async def with_table_header(
    chunk: DocumentChunk,
    store: SourceDocumentStore | None,
    documents: dict[str, list[DocumentChunk]],
) -> str:
    """运行期按需为重排窗口补齐缺失的表头行（纯瞬时文本，不改写 canonical chunk）。"""
    if store is None or not _has_table_rows(chunk.text) or _has_table_separator(chunk.text):
        return chunk.text
    if chunk.doc_id not in documents:
        documents[chunk.doc_id] = await store.list_chunks(chunk.doc_id)
    header = find_table_header(chunk, documents[chunk.doc_id])
    return f"{header}\n{chunk.text}" if header else chunk.text


def evidence_text(chunk: DocumentChunk) -> str:
    """合成使用显式视图；普通模式没有视图时返回原文。"""
    return str(chunk.metadata.get("evidence_view", {}).get("text", chunk.text))


def chunk_section_label(chunk: DocumentChunk, doc_label: str = "") -> str:
    """提取 chunk 的非冗余章节路径（跳过 front_matter 与与文档标题重复的首节）。"""
    raw_path = chunk.metadata.get("section_path")
    if not isinstance(raw_path, (list, tuple)):
        return ""
    doc_title = doc_label.split(" (", 1)[0].strip().casefold() if doc_label else ""
    parts: list[str] = []
    for entry in raw_path:
        text = str(entry).strip()
        if not text:
            continue
        low = text.casefold()
        if low == "front_matter" or (doc_title and low == doc_title):
            continue
        if text not in parts:
            parts.append(text)
    return " > ".join(parts)


def rerank_passage_text(chunk: DocumentChunk, doc_label: str = "") -> str:
    """为重排器构造带文档标题与章节路径的临时文本视图（不修改 canonical chunk.text）。"""
    section = chunk_section_label(chunk, doc_label)
    parts: list[str] = []
    if doc_label:
        doc_title = doc_label.split(" (", 1)[0].strip()
        head = chunk.text[:120].casefold()
        if not doc_title or doc_title.casefold() not in head:
            parts.append(doc_label)
    if section:
        parts.append(section)
    if not parts:
        return chunk.text
    return f"[{' | '.join(parts)}]\n{chunk.text}"


def prefix_within_budget(text: str, budget: int) -> str:
    """返回预算内前缀，不改写字符；未知 tokenizer 时仅是显式估算。"""
    counter = default_tokenizer()
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if counter.count(text[:mid]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


def _append_notes(source, root, note_ids, parts, sources, edges, token_budget, context_budget):
    """附加本地关联脚注并扣除预算，跨视图只出现一次。"""
    counter = default_tokenizer()
    for note in source.metadata.get("footnotes", []):
        key = (
            f"{root.doc_id}:{root.metadata.get('revision_id')}:"
            f"{note['page']}:{note['source_start']}"
        )
        if key in note_ids:
            continue
        addition = f"\n[PDF p.{note['page']}, note {note['marker']}] {note['text']}"
        cost = counter.count(addition) + 1
        if cost > min(token_budget, context_budget):
            edges.append({"source": root.chunk_id, "kind": "footnote", "status": "token_budget"})
            continue
        note_ids.add(key)
        parts.append(addition)
        sources.append({"note_id": key, "doc_id": root.doc_id, **note})
        edges.append({"source": source.chunk_id, "target": key, "kind": "footnote"})
        token_budget -= cost
        context_budget -= cost
    return token_budget, context_budget


async def build_evidence_views(
    roots: list[DocumentChunk],
    store: SourceDocumentStore,
    documents: dict[str, list[DocumentChunk]],
    edges: list[dict[str, Any]],
    *,
    token_budget: int,
    max_depth: int,
    context_budget: int = 8000,
    requested_reads: dict[str, set[str]] | None = None,
) -> list[DocumentChunk]:
    """同文档同修订续接，脚注随命中正文读取；跨视图去重且分别限制总量/扩展量。"""
    counter = default_tokenizer()
    included = {c.chunk_id for c in roots}
    note_ids: set[str] = set()
    result = []
    # 先为所有根证据预留正文，再分配扩展，避免首条扩展挤掉后续方面。
    root_cost = sum(counter.count(c.text) + 2 for c in roots)
    token_budget = min(token_budget, max(0, context_budget - root_cost))
    for root in roots:
        text = prefix_within_budget(root.text, max(0, context_budget - 2))
        if not text:
            edges.append({"source": root.chunk_id, "kind": "context", "status": "token_budget"})
            continue
        context_budget -= counter.count(text) + 2
        parts = [text]
        sources: list[dict[str, Any]] = [
            {
                "chunk_id": root.chunk_id,
                "doc_id": root.doc_id,
                "revision_id": root.metadata.get("revision_id", ""),
                "pages": root.metadata.get("pages", []),
                "page_labels": root.metadata.get("page_labels", []),
                "start_char": root.metadata.get("start_char"),
                "end_char": root.metadata.get("end_char"),
            }
        ]
        truncated = len(text) < len(root.text)
        if _has_table_rows(text) and not _has_table_separator(text):
            if root.doc_id not in documents:
                documents[root.doc_id] = await store.list_chunks(root.doc_id)
            header = find_table_header(root, documents[root.doc_id])
            if header:
                header_cost = counter.count(header) + 1
                if header_cost <= context_budget:
                    parts.insert(0, header)
                    context_budget -= header_cost
                    edges.append({"source": root.chunk_id, "kind": "table_header_prepend"})
        source = root
        requests = (requested_reads or {}).get(root.chunk_id, set())
        direction = -1 if "expand_before" in requests else 1
        for depth in range(max_depth + 1):
            if not truncated:
                token_budget, context_budget = _append_notes(
                    source,
                    root,
                    note_ids,
                    parts,
                    sources,
                    edges,
                    token_budget,
                    context_budget,
                )
            if depth == max_depth or not source.text.rstrip() or truncated:
                break
            if (
                source.text.rstrip()[-1] in ".!?。！？:;"
                and not (requests & {"expand_before", "expand_after"})
            ) or not source.metadata.get("revision_id"):
                break
            if source.metadata.get("chunk_kind", "body") != "body":
                break  # 图块排在正文块之后，序号相邻的正文与它无关，不续接
            if source.doc_id not in documents:
                documents[source.doc_id] = await store.list_chunks(source.doc_id)
            neighbor = next(
                (
                    c
                    for c in documents[source.doc_id]
                    if c.ordinal == source.ordinal + direction
                    and c.metadata.get("revision_id") == source.metadata["revision_id"]
                    and c.metadata.get("chunk_kind", "body") == "body"
                ),
                None,
            )
            if neighbor is None or neighbor.chunk_id in included:
                break
            addition = prefix_within_budget(
                neighbor.text if direction > 0 else neighbor.text[::-1],
                max(0, min(token_budget, context_budget) - 1),
            )
            if not addition:
                edges.append(
                    {"source": source.chunk_id, "kind": "expand_after", "status": "token_budget"}
                )
                break
            if direction < 0:
                addition = addition[::-1]
            truncated = len(addition) < len(neighbor.text)
            cost = counter.count(addition) + 1
            token_budget -= cost
            context_budget -= cost
            if direction < 0:
                parts.insert(0, addition)
            else:
                parts.append(addition)
            included.add(neighbor.chunk_id)
            sources.append(
                {
                    "chunk_id": neighbor.chunk_id,
                    "doc_id": neighbor.doc_id,
                    "revision_id": neighbor.metadata.get("revision_id"),
                    "pages": neighbor.metadata.get("pages", []),
                    "page_labels": neighbor.metadata.get("page_labels", []),
                    "start_char": neighbor.metadata.get("start_char", 0)
                    + (len(neighbor.text) - len(addition) if direction < 0 else 0),
                    "end_char": neighbor.metadata.get("start_char", 0)
                    + (len(neighbor.text) if direction < 0 else len(addition)),
                }
            )
            edges.append(
                {
                    "source": source.chunk_id,
                    "target": neighbor.chunk_id,
                    "kind": "adjacent_after" if direction > 0 else "adjacent_before",
                    "depth": depth + 1,
                }
            )
            source = neighbor
        view_text = "\n".join(parts)
        view = {
            "id": "view-" + hashlib.sha256(view_text.encode()).hexdigest()[:16],
            "text": view_text,
            "sources": sources,
            "truncated": truncated,
            "token_count": counter.count(view_text),
            "measurement": "estimated",
        }
        result.append(replace(root, metadata={**root.metadata, "evidence_view": view}))
    return result
