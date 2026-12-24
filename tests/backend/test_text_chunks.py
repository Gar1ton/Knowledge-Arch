"""engine/common/text_chunks 句边界截断纯函数契约测试。"""
from __future__ import annotations

from engine.common.text_chunks import clip_at_sentence


def test_clip_at_sentence_prefers_sentence_boundary() -> None:
    text = "第一句到此结束。第二句会被截掉的部分很长很长很长很长很长很长"
    clipped = clip_at_sentence(text, 20)
    assert clipped == "第一句到此结束。…"


def test_clip_at_sentence_falls_back_to_clause_then_hard() -> None:
    clause_text = "前半句内容颇多，后半句还要更长更长更长更长更长更长"
    clipped = clip_at_sentence(clause_text, 20)
    assert clipped.endswith("，…")
    hard_text = "B" * 40
    assert clip_at_sentence(hard_text, 10) == "B" * 10 + "…"
    assert clip_at_sentence("短文本。", 100) == "短文本。"
