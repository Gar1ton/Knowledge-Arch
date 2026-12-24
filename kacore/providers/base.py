"""模型供应商接口（接口先行，见 ../../ARCHITECTURE.md §4）。

一个「连接」= 地址 + 密钥引用（`ProviderProfile`）；一个「模型」= 连接 + 模型名（`ModelRef`）。
密钥本身不进这些对象：`api_key_ref` 指向加密库里的条目，只有发请求前才现取。

`ProviderClient` 是一个连接的调用契约：对话生成、列模型、最小探活。生产实现见
`openai_compat.py` / `anthropic.py`；测试用桩满足同一接口即可。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kacore.domain.providers import (
    KIND_ANTHROPIC,
    KIND_OPENAI_COMPATIBLE,
    PROVIDER_KINDS,
    ROLE_CHAT,
    ROLE_GRAPH,
    ROLE_RESEARCH,
    ROLE_VISION,
    ROLES,
    ROLES_FOLLOWING_CHAT,
    ModelRef,
    ProviderProfile,
    api_key_ref_for,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kacore.domain.llm_generation import GenerationResult
    from kacore.domain.tool_calls import ToolSpec, ToolTurn, Turn

# 错误分类：界面按 code 给出可读提示，而不是把原始异常文本丢给用户。
ERROR_AUTH = "auth_invalid"  # 401/403：API Key 无效或无权限
ERROR_NOT_FOUND = "not_found"  # 404：地址或模型不存在
ERROR_RATE_LIMITED = "rate_limited"  # 429
ERROR_UNREACHABLE = "unreachable"  # 连接被拒绝 / DNS / TLS
ERROR_TIMEOUT = "timeout"
ERROR_SERVER = "server_error"  # 5xx
ERROR_BAD_RESPONSE = "bad_response"  # 2xx 但响应形状不可用
ERROR_NO_KEY = "missing_api_key"  # 连接需要密钥但尚未填写
ERROR_NO_IMAGE_INPUT = "no_image_input"  # 模型或端点不收图片
ERROR_NO_TOOLS = "no_tool_calls"  # 模型或端点不接受工具调用（tools）


@dataclass
class ProviderError(RuntimeError):
    """一次供应商调用的失败；message 面向用户，不含密钥或请求正文。"""

    code: str
    message: str
    status: int | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        return self.message


class ProviderClient(ABC):
    """一个连接的调用契约。

    - `generate_result`：与 `kacore.adapters.llm.ChatClient` 同签名。allow_mock=False 时失败抛
      `ProviderError`；allow_mock=True 时失败返回 status!=ok 的结果。每次真实尝试都记一次用量账。
    - `list_models`：返回模型名列表；端点不支持时抛 `ProviderError(code=not_found)`。
    - `ping`：用最小请求（max_tokens=1）验证地址、密钥与模型可用。
    - `generate_with_tools`：带工具的一轮生成（可选能力，默认不支持）。
    """

    @abstractmethod
    async def generate_result(
        self, prompt: str, system_prompt: str = "", *, allow_mock: bool = True
    ) -> GenerationResult: ...

    async def describe_image(
        self,
        prompt: str,
        image: bytes,
        system_prompt: str = "",
        *,
        max_tokens: int = 800,
        media_type: str = "image/png",
    ) -> GenerationResult:
        """看一张图（PNG / JPEG）并按 prompt 作答（识图角色）。失败抛 `ProviderError`；
        端点不收图片时为 `ERROR_NO_IMAGE_INPUT`。默认实现：不支持图片。"""
        raise ProviderError(ERROR_NO_IMAGE_INPUT, "This connection does not accept image input")

    async def generate_with_tools(
        self, turns: Sequence[Turn], tools: Sequence[ToolSpec], system_prompt: str = ""
    ) -> ToolTurn:
        """带工具的一次生成（联网补充的 distributor 用）：turns 是到目前为止的对话，tools 是可调用的
        工具声明。返回模型这一轮的文本与要调用的工具；失败抛 `ProviderError`，端点或模型不接受工具时
        为 `ERROR_NO_TOOLS`。默认实现：不支持。"""
        raise ProviderError(ERROR_NO_TOOLS, "This connection does not support tool calls")

    @abstractmethod
    async def list_models(self) -> list[str]: ...

    @abstractmethod
    async def ping(self, model: str) -> None: ...


__all__ = [
    "ERROR_AUTH",
    "ERROR_BAD_RESPONSE",
    "ERROR_NOT_FOUND",
    "ERROR_NO_KEY",
    "ERROR_RATE_LIMITED",
    "ERROR_SERVER",
    "ERROR_TIMEOUT",
    "ERROR_UNREACHABLE",
    "KIND_ANTHROPIC",
    "KIND_OPENAI_COMPATIBLE",
    "PROVIDER_KINDS",
    "ROLES",
    "ROLES_FOLLOWING_CHAT",
    "ROLE_VISION",
    "ERROR_NO_IMAGE_INPUT",
    "ROLE_CHAT",
    "ROLE_GRAPH",
    "ROLE_RESEARCH",
    "ModelRef",
    "ProviderClient",
    "ProviderError",
    "ProviderProfile",
    "api_key_ref_for",
]
