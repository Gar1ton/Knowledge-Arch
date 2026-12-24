"""模型供应商连接与角色的数据类型（domain 层·纯数据与纯函数，零外部依赖）。

一个「连接」= 地址 + 密钥引用（`ProviderProfile`）；一个「模型」= 连接 + 模型名（`ModelRef`）。
密钥本身不进这些对象：`api_key_ref` 指向加密库里的条目，只有发请求前才现取。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

KIND_OPENAI_COMPATIBLE = "openai_compatible"
KIND_ANTHROPIC = "anthropic"
PROVIDER_KINDS = (KIND_OPENAI_COMPATIBLE, KIND_ANTHROPIC)

ANTHROPIC_DEFAULT_BASE_URL = "https://api.anthropic.com"

# 角色：一处列出全部 LLM 开销（数据流「模型分配」节点）。
ROLE_CHAT = "chat"
ROLE_RESEARCH = "research"
ROLE_GRAPH = "graph"
# 识图（2.1.0）：给图表空位写描述。必须选一个能收图片的模型，**不跟随对话模型**。
ROLE_VISION = "vision"
ROLES = (ROLE_CHAT, ROLE_RESEARCH, ROLE_GRAPH, ROLE_VISION)
# 未单独分配时跟随对话模型的角色。
ROLES_FOLLOWING_CHAT = (ROLE_RESEARCH, ROLE_GRAPH)


def api_key_ref_for(provider_id: str) -> str:
    """连接密钥在加密库里的条目名（只含小写字母数字与 . _ -）。"""
    return f"provider.{provider_id}.api_key"


@dataclass(frozen=True)
class ProviderProfile:
    """一个模型供应商连接。v1 只有两种 kind：OpenAI 兼容覆盖大多数国内外服务。"""

    id: str
    kind: str
    label: str
    base_url: str
    api_key_ref: str = ""
    timeout_sec: int = 120
    models: tuple[str, ...] = ()  # 「获取模型列表」的缓存

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "base_url": self.base_url,
            "api_key_ref": self.api_key_ref,
            "timeout_sec": self.timeout_sec,
            "models": list(self.models),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ProviderProfile:
        return cls(
            id=str(raw["id"]),
            kind=str(raw.get("kind") or KIND_OPENAI_COMPATIBLE),
            label=str(raw.get("label") or raw["id"]),
            base_url=str(raw.get("base_url") or "").rstrip("/"),
            api_key_ref=str(raw.get("api_key_ref") or ""),
            timeout_sec=int(raw.get("timeout_sec") or 120),
            models=tuple(str(m) for m in raw.get("models") or ()),
        )


@dataclass(frozen=True)
class ModelRef:
    """连接 + 模型名。"""

    provider_id: str
    model: str

    def to_dict(self) -> dict[str, str]:
        return {"provider_id": self.provider_id, "model": self.model}

    @classmethod
    def parse(cls, raw: object) -> ModelRef | None:
        """接受 {"provider_id", "model"} 或 None；其它形状返回 None。"""
        if isinstance(raw, ModelRef):
            return raw
        if not isinstance(raw, dict):
            return None
        provider_id = str(raw.get("provider_id") or "").strip()
        model = str(raw.get("model") or "").strip()
        if not provider_id or not model:
            return None
        return cls(provider_id, model)

    @property
    def label(self) -> str:
        return f"{self.provider_id}:{self.model}"


__all__ = [
    "ANTHROPIC_DEFAULT_BASE_URL",
    "KIND_ANTHROPIC",
    "KIND_OPENAI_COMPATIBLE",
    "PROVIDER_KINDS",
    "ROLES",
    "ROLES_FOLLOWING_CHAT",
    "ROLE_CHAT",
    "ROLE_GRAPH",
    "ROLE_RESEARCH",
    "ROLE_VISION",
    "ModelRef",
    "ProviderProfile",
    "api_key_ref_for",
]
