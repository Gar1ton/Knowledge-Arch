"""SettingsStore → `Config` 实时只读视图（取代旧的 `bridge.py` 整表 raw dict 拷贝）。

每次读取按需从 `SettingsStore` 现取对应设置键与连接档案，不再在每次写设置后重整一整份
`{section: {key: value}}` 原始字典，也不再需要 `_refresh_config_from_settings()` 手动同步。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from engine.domain.providers import ROLES, ModelRef, ProviderProfile

if TYPE_CHECKING:
    from engine.settings.store import SettingsStore

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


def _profiles(store: SettingsStore) -> dict[str, ProviderProfile]:
    profiles: dict[str, ProviderProfile] = {}
    for raw in store.providers():
        try:
            profile = ProviderProfile.from_dict(raw)
        except (KeyError, TypeError, ValueError):
            continue
        profiles[profile.id] = profile
    return profiles


def _is_local_url(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower() in _LOCAL_HOSTS


def resolve_model_ref(store: SettingsStore, key: str) -> ModelRef | None:
    return ModelRef.parse(store.get(key))


def section_from_settings(store: SettingsStore, section: str) -> dict[str, Any]:
    """按需只读取单个 section 的键值（来自 schema target 索引），避免整表展开。"""
    from engine.settings.schema import SPECS

    out: dict[str, Any] = {}
    for spec in SPECS:
        for target_section, target_key in spec.target:
            if target_section == section:
                out[target_key] = store.get(spec.key)
    return out


def embedding_section_from_settings(
    store: SettingsStore, default_base_url: str
) -> dict[str, Any]:
    """直接从 SettingsStore 组装 embedding 段（含连接档案解析与密钥现取）。"""
    from engine.settings.schema import EMBEDDING_SOURCE_LOCAL

    out = section_from_settings(store, "embedding")
    source = store.get("flow.embedding.source")
    ref = ModelRef.parse(source)
    if source == EMBEDDING_SOURCE_LOCAL:
        out.update(
            provider="local",
            model=store.get("flow.embedding.local_model"),
            base_url=default_base_url,
        )
    else:
        profile = _profiles(store).get(ref.provider_id) if ref else None
        out.update(
            provider="external",
            model=ref.model if ref else "",
            base_url=profile.base_url if profile else "",
            api_key=(
                store.secrets.get_secret(profile.api_key_ref)
                if profile and profile.api_key_ref
                else ""
            ),
        )
    return out


def rerank_section_from_settings(store: SettingsStore) -> dict[str, Any]:
    """直接从 SettingsStore 组装 rerank 段（含线上 Rerank 连接解析）。"""
    out = section_from_settings(store, "rerank")
    if store.get("flow.retrieval.rerank.provider") == "remote":
        rerank_ref = resolve_model_ref(store, "flow.retrieval.rerank.remote")
        profiles = _profiles(store)
        rerank_profile = profiles.get(rerank_ref.provider_id) if rerank_ref else None
        if rerank_ref is None or rerank_profile is None:
            out["provider"] = "noop"
        else:
            out.update(
                model=rerank_ref.model,
                base_url=rerank_profile.base_url,
                api_key=(
                    store.secrets.get_secret(rerank_profile.api_key_ref)
                    if rerank_profile.api_key_ref
                    else ""
                ),
            )
    return out


def models_section_from_settings(store: SettingsStore) -> dict[str, Any]:
    """直接从 SettingsStore 组装各 LLM 角色分配标签与本机判定。"""
    profiles = _profiles(store)
    models: dict[str, Any] = {}
    for role in ROLES:
        role_ref = resolve_model_ref(store, f"flow.models.{role}")
        models[role] = role_ref.label if role_ref else ""
    graph_ref = resolve_model_ref(store, "flow.models.graph") or resolve_model_ref(
        store, "flow.models.chat"
    )
    graph_profile = profiles.get(graph_ref.provider_id) if graph_ref else None
    models["graph_is_local"] = bool(graph_profile and _is_local_url(graph_profile.base_url))
    return models


def provider_count_from_settings(store: SettingsStore) -> int:
    return len(_profiles(store))


def has_notion_token_from_settings(store: SettingsStore) -> bool:
    return bool(str(store.get("flow.notion.token") or "").strip())


__all__ = [
    "embedding_section_from_settings",
    "has_notion_token_from_settings",
    "models_section_from_settings",
    "provider_count_from_settings",
    "rerank_section_from_settings",
    "resolve_model_ref",
    "section_from_settings",
]
