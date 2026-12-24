"""模型供应商连接 API 子门面（`engine/llm/`）。

从 `settings/api_settings.py` 拆出，使 `settings/` 不再反向依赖 `llm/`，保持单向分层：
`llm → settings → domain`。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from engine.domain.provider_presets import preset_dicts
from engine.domain.providers import KIND_OPENAI_COMPATIBLE, PROVIDER_KINDS
from engine.llm.base import ProviderError

if TYPE_CHECKING:
    from engine.llm.registry import ProviderRegistry


class ProvidersApiMixin:
    _provider_registry: ProviderRegistry | None

    def _require_registry(self) -> ProviderRegistry:
        if self._provider_registry is None:
            raise RuntimeError("provider registry is not configured")
        return self._provider_registry

    def list_providers(self) -> dict[str, Any]:
        registry = self._require_registry()
        return {
            "providers": registry.public_list(),
            "presets": preset_dicts(),
            "kinds": list(PROVIDER_KINDS),
        }

    def create_provider(self, payload: dict[str, Any]) -> dict[str, Any]:
        registry = self._require_registry()
        profile = registry.create(
            label=str(payload.get("label") or ""),
            base_url=str(payload.get("base_url") or ""),
            kind=str(payload.get("kind") or KIND_OPENAI_COMPATIBLE),
            api_key=str(payload.get("api_key") or ""),
            timeout_sec=int(payload.get("timeout_sec") or 120),
            provider_id=str(payload.get("id") or ""),
        )
        self._refresh_config_from_settings()
        return registry.public(profile)

    async def update_provider(self, provider_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """改地址 / 类型 / 超时 / 密钥。被 Embedding 使用的连接换地址 → 索引需重建。"""
        registry = self._require_registry()
        before = registry.require(provider_id)
        profile = registry.update(
            provider_id,
            label=payload.get("label"),
            base_url=payload.get("base_url"),
            kind=payload.get("kind"),
            timeout_sec=payload.get("timeout_sec"),
        )
        if "api_key" in payload:
            registry.set_api_key(provider_id, str(payload.get("api_key") or ""))
        self._refresh_config_from_settings()
        rebuild = (
            "flow.embedding.source" in registry.references(provider_id)
            and profile.base_url != before.base_url
        )
        if rebuild:
            await self._invalidate_embedding_indexes(f"Embedding provider changed: {provider_id}")
        embedding_key_changed = "api_key" in payload and (
            "flow.embedding.source" in registry.references(provider_id)
        )
        return {
            **registry.public(profile),
            "rebuild_required": rebuild,
            "restart_required": rebuild or embedding_key_changed,
        }

    def delete_provider(self, provider_id: str) -> dict[str, Any]:
        self._require_registry().delete(provider_id)
        self._refresh_config_from_settings()
        return {"status": "deleted", "id": provider_id}

    async def test_provider(self, provider_id: str) -> dict[str, Any]:
        result = await self._require_registry().test(provider_id)
        self._refresh_config_from_settings()
        return result

    async def refresh_provider_models(self, provider_id: str) -> dict[str, Any]:
        try:
            models = await self._require_registry().refresh_models(provider_id)
        except ProviderError as exc:
            return {"status": "error", "code": exc.code, "message": exc.message, "models": []}
        return {"status": "ok", "models": models}


__all__ = ["ProvidersApiMixin"]
