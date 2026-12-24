"""能力注册表单测：环节状态机、依赖清单、安装白名单。

只构造 Config 即可断言各环节状态——detect_pipeline 是纯函数，无 I/O。
通过 monkeypatch `engine.capabilities.pipeline.module_available` 模拟可选依赖的安装与缺失。
"""
from __future__ import annotations

import pytest

from engine.capabilities.pipeline import (
    MILVUS_LITE_PIP_SPEC,
    MILVUS_PIP_SPEC,
    OPTIONAL_DEPENDENCIES,
    STATUS_DEGRADED,
    STATUS_OFF,
    STATUS_READY,
    dependency_statuses,
    detect_pipeline,
    milvus_lock_error_hint,
    resolve_install_spec,
    resolve_install_specs,
)
from engine.settings.config import Config


def _cfg(raw: dict | None = None, dim: int | None = None) -> Config:
    cfg = Config(raw or {})
    if dim is not None:
        cfg.set_embedding_dimension(dim)
    return cfg


def _stage(pipeline: list[dict], stage_id: str) -> dict:
    return next(s for s in pipeline if s["id"] == stage_id)


def _patch_modules(monkeypatch: pytest.MonkeyPatch, available: set[str]) -> None:
    monkeypatch.setattr(
        "engine.common.runtime_probe.module_available", lambda name: name in available
    )
    monkeypatch.setattr("engine.settings.config._module_available", lambda name: name in available)


# ── 安装白名单 ────────────────────────────────────────────────────


def test_resolve_install_spec_accepts_key_and_full_spec() -> None:
    assert resolve_install_spec("milvus") == "pymilvus[milvus_lite]>=2.6,<3.0"
    spec = OPTIONAL_DEPENDENCIES[0].pip_spec
    assert resolve_install_spec(spec) == spec


def test_resolve_install_spec_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="allowlist"):
        resolve_install_spec("evil-package; rm -rf /")


def test_dependency_statuses_cover_all_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(monkeypatch, set())
    deps = dependency_statuses()
    assert {d["key"] for d in deps} == {
        "local_embedding", "milvus", "lightrag", "r2"
    }
    assert next(d for d in deps if d["key"] == "milvus")["required"] is True
    assert next(d for d in deps if d["key"] == "lightrag")["required"] is False
    assert "ask" in next(d for d in deps if d["key"] == "local_embedding")["stages"]
    assert all(d["installed"] is False for d in deps)


# ── 环节状态机 ────────────────────────────────────────────────────


def test_pipeline_has_ordered_stages_with_zotero_first(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(
        monkeypatch,
        {"pymupdf", "sentence_transformers", "pymilvus", "lightrag", "boto3"},
    )
    ids = [s["id"] for s in detect_pipeline(_cfg(dim=384))]
    assert ids == [
        "zotero", "ingest", "embedding", "vector_store", "retrieval", "graph", "ask",
        "models", "providers", "notion", "r2", "external",
    ]


def test_external_stage_is_off_only_when_every_tool_is_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from engine.adapters.tools.registry import builtin_specs

    _patch_modules(monkeypatch, {"pymupdf"})
    assert _stage(detect_pipeline(_cfg(dim=384)), "external")["status"] == STATUS_READY
    off = {"external_tools": {f"{s.name}.enabled": False for s in builtin_specs()}}
    assert _stage(detect_pipeline(_cfg(off, dim=384)), "external")["status"] == STATUS_OFF


def test_zotero_stage_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(monkeypatch, {"pymupdf"})
    z = _stage(detect_pipeline(_cfg(dim=384)), "zotero")
    assert z["status"] == STATUS_OFF
    enabled = _stage(detect_pipeline(_cfg({"zotero_sync": {"enabled": True}}, dim=384)), "zotero")
    assert enabled["status"] == STATUS_READY


def test_ingest_reports_core_pdf_dependency_source(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(monkeypatch, set())
    ingest = _stage(detect_pipeline(_cfg()), "ingest")
    assert ingest["status"] == STATUS_DEGRADED
    assert ingest["required_deps"] == []
    assert ingest["detail"]["dependency_source"] == "requirements.txt"


def test_local_embedding_degraded_without_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(monkeypatch, set())
    emb = _stage(detect_pipeline(_cfg({"embedding": {"provider": "local"}})), "embedding")
    assert emb["status"] == STATUS_DEGRADED
    assert "local_embedding" in emb["required_deps"]


def test_milvus_ready_when_installed_and_probed(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(monkeypatch, {"sentence_transformers", "pymilvus", "milvus_lite"})
    cfg = _cfg({"vector_db": {"backend": "milvus"}, "embedding": {"provider": "local"}}, dim=384)
    pipeline = detect_pipeline(cfg)
    assert _stage(pipeline, "embedding")["status"] == STATUS_READY
    assert _stage(pipeline, "vector_store")["status"] == STATUS_READY
    assert "milvus" in _stage(pipeline, "retrieval")["detail"]["engines"]


def test_milvus_degraded_falls_back_to_lexical(monkeypatch: pytest.MonkeyPatch) -> None:
    # 本地 embedding 在位，但缺 pymilvus：向量库降级，检索只剩 SQLite 词法通道。
    _patch_modules(monkeypatch, {"sentence_transformers"})
    cfg = _cfg({"vector_db": {"backend": "milvus"}, "embedding": {"provider": "local"}}, dim=384)
    pipeline = detect_pipeline(cfg)
    assert _stage(pipeline, "vector_store")["status"] == STATUS_DEGRADED
    assert _stage(pipeline, "retrieval")["detail"]["engines"] == ["sqlite_lexical"]


def test_milvus_not_ready_when_only_pymilvus_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回归 v1.0.9：装了 pymilvus 但没有 milvus-lite ≠ 可用。

    `pymilvus[milvus_lite]` 的 extra 带 `sys_platform != "win32"` 标记，Windows 上 pip
    静默跳过 milvus-lite 且退出码为 0。旧实现只探 pymilvus，于是面板显示绿灯、装配却抛
    `ConnectionConfigException`，用户被引导去重复安装同一个包。
    """
    _patch_modules(monkeypatch, {"sentence_transformers", "pymilvus"})
    cfg = _cfg({"vector_db": {"backend": "milvus"}, "embedding": {"provider": "local"}}, dim=384)

    stage = _stage(detect_pipeline(cfg), "vector_store")
    assert stage["status"] == STATUS_DEGRADED
    assert stage["detail"]["milvus_runtime_ready"] is False
    assert "milvus-lite" in stage["detail"]["milvus_runtime_hint"]

    milvus_dep = next(d for d in dependency_statuses() if d["key"] == "milvus")
    assert milvus_dep["installed"] is True  # 顶层包确实在
    assert milvus_dep["runtime_ready"] is False  # 但功能跑不起来
    assert "milvus-lite" in milvus_dep["runtime_hint"]


def test_milvus_install_specs_carry_milvus_lite_explicitly() -> None:
    """安装 milvus 必须显式带上 milvus-lite，否则 Windows 上 pip 会跳过它。

    Milvus Lite 3.0（2026-05）起是纯 Python 包（py3-none-any），全平台可装；
    但 pymilvus 的 milvus_lite extra 仍带着 2.x C++ wheel 时代的 `sys_platform != "win32"`
    标记，只写 `pymilvus[milvus_lite]` 在 Windows 上等于什么都没装。
    """
    specs = resolve_install_specs("milvus")
    assert specs[0] == MILVUS_PIP_SPEC
    assert MILVUS_LITE_PIP_SPEC in specs
    # milvus-lite 3.x 的 search 要求 pymilvus>=2.6（2.5.x 会抛 function_score）。
    assert ">=2.6" in MILVUS_PIP_SPEC
    assert ">=3.2.2" in MILVUS_LITE_PIP_SPEC  # 3.2.2 起 HNSW 的 ef 才交到索引（P37）


def test_non_milvus_install_specs_stay_single() -> None:
    """其余依赖没有 companion，安装规格保持单条。"""
    assert resolve_install_specs("lightrag") == ("lightrag-hku>=1.5.0rc1,<2.0.0",)


def test_graph_off_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(monkeypatch, {"sentence_transformers", "lightrag"})
    graph = _stage(detect_pipeline(_cfg({"graph": {"enabled": False}}, dim=384)), "graph")
    assert graph["status"] == STATUS_OFF


def test_graph_degraded_when_enabled_without_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(monkeypatch, {"sentence_transformers"})
    graph = _stage(detect_pipeline(_cfg({"graph": {"enabled": True}}, dim=384)), "graph")
    assert graph["status"] == STATUS_DEGRADED


def test_notion_and_r2_off_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(monkeypatch, {"sentence_transformers"})
    pipeline = detect_pipeline(_cfg(dim=384))
    assert _stage(pipeline, "notion")["status"] == STATUS_OFF
    assert _stage(pipeline, "r2")["status"] == STATUS_OFF


def test_notion_needs_token_and_target(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(monkeypatch, set())
    enabled = {"notion_sync": {"enabled": True, "database_id": "db"}}
    assert _stage(detect_pipeline(_cfg(enabled, dim=384)), "notion")["status"] == STATUS_DEGRADED
    with_token = {"notion_sync": {"enabled": True, "database_id": "db", "token": "secret_x"}}
    assert _stage(detect_pipeline(_cfg(with_token, dim=384)), "notion")["status"] == STATUS_READY


def test_r2_needs_component_and_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    creds = {"r2_sync": {"enabled": True, "account_id": "a", "secret_access_key": "s",
                         "bucket": "b"}}
    _patch_modules(monkeypatch, set())
    r2 = _stage(detect_pipeline(_cfg(creds, dim=384)), "r2")
    assert r2["status"] == STATUS_DEGRADED and r2["required_deps"] == ["r2"]
    _patch_modules(monkeypatch, {"boto3"})
    assert _stage(detect_pipeline(_cfg(creds, dim=384)), "r2")["status"] == STATUS_READY


def test_models_and_providers_stages(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(monkeypatch, set())
    pipeline = detect_pipeline(_cfg(dim=384))
    assert _stage(pipeline, "models")["status"] == STATUS_DEGRADED
    assert _stage(pipeline, "providers")["status"] == STATUS_DEGRADED
    assigned = {"models": {"chat": "deepseek:deepseek-chat"}, "providers": {"count": 1}}
    pipeline = detect_pipeline(_cfg(assigned, dim=384))
    models = _stage(pipeline, "models")
    assert models["status"] == STATUS_READY
    assert models["detail"]["graph"] == "deepseek:deepseek-chat"
    assert models["detail"]["graph_follows_chat"] is True
    assert _stage(pipeline, "providers")["status"] == STATUS_READY


def test_ask_rerank_detail_ready_when_st_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(monkeypatch, {"sentence_transformers"})
    ask = _stage(detect_pipeline(_cfg(dim=384)), "ask")
    assert ask["detail"]["rerank_provider"] == "cross_encoder"
    assert ask["detail"]["rerank_model"] == "Alibaba-NLP/gte-reranker-modernbert-base"
    assert ask["detail"]["rerank_status"] == STATUS_READY
    assert ask["detail"]["rerank_dependency_ready"] is True


def test_ask_rerank_detail_off_when_no_st(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_modules(monkeypatch, set())
    ask = _stage(detect_pipeline(_cfg(dim=384)), "ask")
    assert ask["detail"]["rerank_provider"] == "noop"
    assert ask["detail"]["rerank_status"] == STATUS_OFF
    assert ask["required_deps"] == []


def test_ask_rerank_degraded_when_explicit_cross_encoder_without_st(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_modules(monkeypatch, set())
    ask = _stage(
        detect_pipeline(_cfg({"rerank": {"provider": "cross_encoder"}}, dim=384)),
        "ask",
    )
    assert ask["status"] == STATUS_DEGRADED
    assert ask["detail"]["rerank_provider"] == "cross_encoder"
    assert "local_embedding" in ask["required_deps"]


def test_milvus_lock_error_hint_matches_datadirlockederror() -> None:
    text = (
        "DataDirLockedError: another process holds the lock on "
        "'/data/vector_store.db': [Errno 13] Permission denied"
    )
    hint = milvus_lock_error_hint(text)
    assert hint is not None
    assert "another Knowledge Arch backend that is still running" in hint
    assert "Quit the app completely" in hint
    assert "Do not delete the lock file" in hint


def test_milvus_lock_error_hint_case_insensitive() -> None:
    assert milvus_lock_error_hint("ANOTHER PROCESS HOLDS THE LOCK on X") is not None


def test_milvus_lock_error_hint_none_for_unrelated_error() -> None:
    assert milvus_lock_error_hint("ConnectionRefusedError: connection refused") is None
    assert milvus_lock_error_hint("") is None
