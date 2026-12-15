"""跨文档知识串线修复的回归测试（v0.25.10）。

锁住「每条证据标注来源文档」契约：当证据集混入多篇论文的 chunk 时，SEA / VERIFY /
合成三处 prompt 都必须给每条证据带上其来源标签，模型才能区分多篇拼接的证据池，
避免把 B 论文的发现张冠李戴成 A 论文的局限（如 LeanMarathon 的 goal drift 被缝进
Lean4Agent 的局限性）。同时验证 [n] 编号契约不回退、source_labels=None 向后兼容。
"""
from __future__ import annotations

import pytest

from kacore.config import Config
from kacore.domain.deep_thinking import Checklist, ChecklistItem, EvidenceItem
from kacore.domain.llm_generation import GenerationResult
from kacore.domain.models import DocumentChunk, SourceDocument
from kacore.pipelines.answer_synthesis import source_tag, synthesize_answer
from kacore.pipelines.deep_thinking_prompts import build_sea_prompt, build_verify_prompt
from kacore.pipelines.retrieval_orchestrator import RetrievalOrchestrator
from kacore.repository.source_store.memory import InMemorySourceDocumentStore

# 两篇相似论文的证据，doc_id 即来源标签的解析键。
_CHUNK_A = DocumentChunk("a_c0", "Lean4Agent", 0, "LLMExec 局部正确性假设", "ha")
_CHUNK_B = DocumentChunk("b_c0", "LeanMarathon", 0, "goal drift 与 lost-in-the-middle", "hb")
_LABELS = {"Lean4Agent": "Lean4Agent", "LeanMarathon": "LeanMarathon"}


class _CaptureLLM:
    """记录最后一次 generate 的 user prompt，返回固定答案（不依赖真实模型输出）。"""

    def __init__(self) -> None:
        self.last_user = ""

    async def generate_result(
        self, prompt: str, *, system_prompt: str = "", allow_mock: bool = True
    ) -> GenerationResult:
        self.last_user = prompt
        return GenerationResult(text="answer [1] [2]")


def _evidence() -> list[EvidenceItem]:
    return [EvidenceItem(_CHUNK_A, "rerank_score"), EvidenceItem(_CHUNK_B, "rerank_score")]


# ── 证据行来源标注 ──────────────────────────────────────────
def test_sea_prompt_labels_each_evidence_with_source() -> None:
    prompt = build_sea_prompt(
        "Lean4Agent 的局限性",
        Checklist(items=[ChecklistItem(id="c1", text="局限性")]),
        _evidence(),
        source_labels=_LABELS,
        lang="zh",
    )
    assert "[a_c0]（来源：Lean4Agent）" in prompt
    assert "[b_c0]（来源：LeanMarathon）" in prompt


def test_verify_prompt_labels_each_evidence_with_source() -> None:
    prompt = build_verify_prompt(
        "Lean4Agent 的局限性",
        "答案",
        [_CHUNK_A, _CHUNK_B],
        source_labels=_LABELS,
        lang="zh",
    )
    # VERIFY 按序号编号，来源标签紧跟编号。
    assert "[1]（来源：Lean4Agent）" in prompt
    assert "[2]（来源：LeanMarathon）" in prompt


@pytest.mark.asyncio
async def test_synthesize_answer_labels_evidence_and_preserves_numbering() -> None:
    llm = _CaptureLLM()
    await synthesize_answer(
        llm,  # type: ignore[arg-type]
        "Lean4Agent 的局限性",
        [_CHUNK_A, _CHUNK_B],
        style="deep",
        source_labels=_LABELS,
    )
    user = llm.last_user
    # 每条证据带正确来源标签。
    assert "[1]（来源：Lean4Agent）" in user
    assert "[2]（来源：LeanMarathon）" in user
    # [n] 与 evidence 顺序一一对齐（契约不回退）：A 在 [1]、B 在 [2]。
    assert user.index("[1]（来源：Lean4Agent）") < user.index("[2]（来源：LeanMarathon）")


# ── doc_id → label 映射 ─────────────────────────────────────
def _doc(doc_id: str, title: str) -> SourceDocument:
    return SourceDocument(
        doc_id=doc_id,
        title=title,
        file_path=f"/{doc_id}.pdf",
        content_type="application/pdf",
        size_bytes=1,
        content_hash="h",
        collection="kb",
    )


@pytest.mark.asyncio
async def test_document_labels_resolves_titles_and_falls_back() -> None:
    store = InMemorySourceDocumentStore()
    await store.add_document(_doc("Lean4Agent", "Lean4Agent: 论文标题"))
    await store.add_document(_doc("BlankTitle", ""))
    orch = RetrievalOrchestrator(
        source_store=store, config=Config({"vector_db": {"backend": "lexical"}})
    )
    labels = await orch.document_labels(["Lean4Agent", "BlankTitle", "Missing"])
    assert labels["Lean4Agent"] == "Lean4Agent: 论文标题"
    assert labels["BlankTitle"] == "BlankTitle"  # title 空回退 doc_id
    assert labels["Missing"] == "Missing"  # 文档不存在回退 doc_id


@pytest.mark.asyncio
async def test_document_labels_carry_author_year_and_venue() -> None:
    """P40：标签带上书目，模型才分得清证据出自谁、哪年、哪里（同名或无意义文件名时尤其）。"""
    store = InMemorySourceDocumentStore()
    doc = _doc("N1", "Google Maps adds features")
    doc.local_meta = {"creators": ["Doe, Jane"], "year": "2023-10-28", "venue": "The Verge",
                      "processing_version": "cleaning-v6"}
    await store.add_document(doc)
    orch = RetrievalOrchestrator(
        source_store=store, config=Config({"vector_db": {"backend": "lexical"}})
    )
    labels = await orch.document_labels(["N1"])
    assert labels["N1"] == "Google Maps adds features (Doe, 2023-10-28; The Verge)"


def test_source_label_formats() -> None:
    from kacore.domain.citation import source_label

    many = {"creators": ["A, a", "B, b", "C, c", "D, d"], "year": "2017"}
    assert source_label("Attention", many) == "Attention (A et al., 2017)"
    assert source_label("T", {"creators": ["Wikipedia contributors"], "venue": "Wikipedia"}) == (
        "T (Wikipedia contributors; Wikipedia)"
    )
    assert source_label("T", {}) == "T"  # 书目全空：不写 Anon. / n.d.
    assert source_label("", {"year": "2020"}) == "2020"


# ── 向后兼容 ────────────────────────────────────────────────
def test_source_tag_empty_without_labels() -> None:
    assert source_tag("Lean4Agent", None, "zh") == ""
    assert source_tag("Lean4Agent", {}, "zh") == ""
    assert source_tag("Unknown", _LABELS, "zh") == ""  # 无映射条目不标注


def test_prompts_backward_compatible_without_labels() -> None:
    sea = build_sea_prompt(
        "q", Checklist(items=[ChecklistItem(id="c1", text="x")]), _evidence(), lang="zh"
    )
    verify = build_verify_prompt("q", "a", [_CHUNK_A, _CHUNK_B], lang="zh")
    assert "（来源：" not in sea
    assert "（来源：" not in verify
    # 旧的纯 chunk_id / 序号前缀仍在。
    assert "[a_c0] " in sea
    assert "[1] " in verify
