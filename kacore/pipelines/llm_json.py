"""LLM JSON 调用公共 helper（pipelines 层）。

deep_thinking 与 enhanced_recall 两条管线共用的「调 LLM → 严格解析 → 不合格重试」
逻辑与 token 估算。独立成文件的目的：避免 enhanced 管线反向 import deep 编排器，
保持两条管线只在此处共享调用纪律。
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeVar

from kacore.domain.llm_generation import STATUS_LENGTH
from kacore.domain.prompt_language import PromptLang
from kacore.managers.token_budget import default_tokenizer
from kacore.utils.usage_ledger import current_usage, usage_stage

if TYPE_CHECKING:
    from kacore.adapters.llm import LLMAdapter
    from kacore.domain.llm_generation import GenerationResult

logger = logging.getLogger("LLMJsonCall")

T = TypeVar("T")


class JsonContractError(ValueError):
    """LLM 有响应但 JSON 不符合契约（缺字段/非对象/无法解析）。

    与 LLM 调用异常（generate 抛出）语义不同：本错误可重试/按步降级，调用异常则回退。

    calls/tokens/measurement 由 `llm_json.llm_json_call` 在重试耗尽后回填，记录本次
    调用（含全部失败重试）实际消耗的调用次数与 token 量，避免调用方在 except 分支里
    把「解析失败」误当作「零消费」（见 ingest-evidence-upgrade-plan.md 的重试丢失量契约
    差异）。parse_fn 内部直接抛出、不经 llm_json_call 包装时保持 0/'estimated' 默认值。
    """

    def __init__(
        self,
        message: str,
        *,
        calls: int = 0,
        tokens: int = 0,
        measurement: str = "estimated",
    ) -> None:
        super().__init__(message)
        self.calls = calls
        self.tokens = tokens
        self.measurement = measurement


def extract_json_object(raw: str) -> dict[str, Any]:
    """从 LLM 原始输出中抽取首个 JSON 对象。

    容忍 ```json fence 包裹与前后说明文字：去 fence 后截取首个 '{' 到末个 '}'。
    无法定位或解析失败、根非对象 → JsonContractError。
    """
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise JsonContractError("no JSON object found")
    try:
        obj = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise JsonContractError(str(exc)) from exc
    if not isinstance(obj, dict):
        raise JsonContractError("JSON root is not an object")
    return obj

# 默认重试后缀：针对纯 JSON 步骤（PLAN/SEA/VERIFY 等）。
# 解析失败重试时追加在 prompt 后的提醒，与该次 prompt 同语言（见 prompt_language）。
JSON_RETRY_SUFFIX: dict[PromptLang, str] = {
    "zh": "\n\n只输出合法 JSON，不要任何额外文字。",
    "en": "\n\nOutput valid JSON only, with no extra text.",
}
_DEFAULT_RETRY_SUFFIX = JSON_RETRY_SUFFIX["zh"]


def est_tokens(*texts: str) -> int:
    """与切片共用的中日韩/其他字符估算。非精确，仅用于成本可观测与安全阀。"""
    return sum(default_tokenizer().count(t) for t in texts)


def _call_tokens(system: str, prompt: str, result: GenerationResult) -> tuple[int, str]:
    """单次调用的 token 消费：优先用 provider 真实用量，缺失时退化为字符估算。

    返回 (tokens, measurement)；measurement 为 'actual' 表示两个字段均由 provider
    报告（可能恰好是 0，仍视为真实），'estimated' 表示至少一个字段缺失、退化估算。
    """
    if result.prompt_tokens is not None and result.completion_tokens is not None:
        return result.prompt_tokens + result.completion_tokens, "actual"
    return est_tokens(system, prompt, result.text), "estimated"


async def llm_json_call(
    llm: LLMAdapter,
    prompt: str,
    system: str,
    parse_fn: Callable[[str], T],
    max_retries: int,
    *,
    retry_suffix: str = _DEFAULT_RETRY_SUFFIX,
) -> tuple[T, int, int]:
    """调 LLM 并解析：解析不合格重试 max_retries 次后抛最后一次 JsonContractError；
    LLM 调用异常向上抛（由调用方决定回退策略）。返回 (parsed, calls, est_tokens)。

    用 `generate_result()` 而非 `generate()`——空响应/reasoning-only 时
    `allow_mock=False` 已在 LLMAdapter 层抛异常（向上传播，行为不变）；这里额外要的是
    成功拿到文本、但 JSON 解析仍失败时的 status，用来区分「模型输出被长度截断导致
    JSON 不完整」与普通的格式错误，日志更好定位。

    retry_suffix 允许非纯 JSON 契约（如「markdown 正文 + 尾部 verdict 标记」）自定义
    重试提示，避免默认后缀扭曲输出格式要求。
    """
    calls = 0
    tokens = 0
    measurement = "actual"
    last_err: JsonContractError | None = None
    for attempt in range(max_retries + 1):
        text = prompt if attempt == 0 else prompt + retry_suffix
        stage_token = usage_stage.set(parse_fn.__name__)
        ledger = current_usage.get()
        before = ledger.summary()["known_tokens"] if ledger else 0
        try:
            result = await llm.generate_result(text, system_prompt=system, allow_mock=False)
        finally:
            usage_stage.reset(stage_token)
        calls += 1
        call_tokens, call_measurement = _call_tokens(system, text, result)
        tokens += (ledger.summary()["known_tokens"] - before
                   if ledger and ledger.calls else call_tokens)
        if call_measurement != "actual":
            measurement = "estimated"  # 任一次调用退化为估算，整体消费口径即标记为估算。
        try:
            return parse_fn(result.text), calls, tokens
        except JsonContractError as exc:
            if result.status == STATUS_LENGTH:
                logger.warning(
                    "LLM JSON call output looks truncated by the length limit "
                    "(finish_reason=length), so parsing failed: %s",
                    exc,
                )
            # 把重试耗尽前的真实消费写回异常，调用方的 except 分支不再被迫当作零消费。
            exc.calls = calls
            exc.tokens = tokens
            exc.measurement = measurement
            last_err = exc
    raise last_err or JsonContractError(
        "unparseable", calls=calls, tokens=tokens, measurement=measurement
    )


__all__ = [
    "JSON_RETRY_SUFFIX",
    "JsonContractError",
    "est_tokens",
    "extract_json_object",
    "llm_json_call",
]
