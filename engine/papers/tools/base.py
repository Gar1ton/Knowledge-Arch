"""联网工具的接口与共用 HTTP（adapters 层）。

为何存在：每个联网功能都是一个 `Tool`，形状照 MCP（spec 给模型看，call 返回内容块）。核心代码
（distributor、账本、设置、界面）只认这个接口；某个来源的请求形态、限速、额度、密钥与字段转换只写在
它自己的工具文件里。加一个来源 = 加一个工具文件 + 在 `registry.BUILTIN` 登记一行。

契约（`Tool`）：
- `call(arguments)`：只取数据，不判断相关性或真伪；失败抛异常即可，由 `ToolBox.call` 统一转成
  is_error 的结果交给模型。返回的块是给模型读的纯文本，每块一条记录或一段原文。
- `status()`：工具面板显示的运行信息（如额度）；键值都由工具自己定，核心只显示不解释。
- `fetch_file(url)`（可选）：能把一个链接下载成本地全文文件的工具覆盖它（入库用，3.0.0）；
  返回文件路径，不是全文或下载失败抛 ToolError。默认不支持，返回 None。

文献库类工具实现 `LiteratureSource`：除了单独调用，还能按 `SearchPlan` 检索——把同一份计划编译成
自己的查询。合并检索工具经 `ToolEnv.pool` 并行问所有开着的来源，不认识任何具体来源。

HTTP 一律同步 urllib，放进线程执行；请求函数可注入，便于离线测试。
"""
from __future__ import annotations

import asyncio
import html
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from engine.domain.literature import (
    Copies,
    Ranking,
    Record,
    SearchPlan,
    is_phrase,
    words_of,
)
from engine.domain.tool_calls import Block, ToolResult, ToolSpec
from engine.domain.tool_specs import DEFAULT_RESULTS, MAX_RESULTS, search_schema

if TYPE_CHECKING:
    from engine.search.reranker.base import Reranker

USER_AGENT = "KnowledgeArch/3.0 (desktop literature assistant)"
DEFAULT_TIMEOUT = 20.0
# 429 时按 Retry-After 等待的上限（秒）；超过就不等，直接报错给模型（假设值）。
MAX_RETRY_WAIT = 5.0

Opener = Callable[..., Any]


class ToolError(RuntimeError):
    """一次请求失败。status 为 HTTP 状态码（网络层错误时为 None）。"""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


# 并行问所有开着的文献来源：(要问的事, 每个来源最多等几秒) → [(来源, 结果或异常)]。由工具箱提供。
SourcePool = Callable[
    [Callable[["LiteratureSource"], Awaitable[Any]], float],
    Awaitable[list[tuple["LiteratureSource", Any]]],
]


@dataclass(frozen=True)
class ToolEnv:
    """装配工具时可用的本机资源（由组合根给出）；工具按需取用。pool 由工具箱自己填上。"""

    cache_dir: Path
    reranker: Reranker | None = None
    pool: SourcePool | None = None


class Tool(ABC):
    spec: ToolSpec

    @classmethod
    def from_settings(cls, values: Mapping[str, Any], env: ToolEnv) -> Tool:
        """按工具声明的设置装配（values 的键 = ToolSetting.name）；需要本机资源的工具覆盖它。"""
        return cls(**values)

    @abstractmethod
    async def call(self, arguments: Mapping[str, Any]) -> ToolResult: ...

    def status(self) -> dict[str, str]:
        return {}

    async def fetch_file(self, url: str) -> Path | None:
        """把 url 下载成本地全文文件；默认不支持（None）。"""
        return None


class LiteratureSource(Tool):
    """一个文献库。label 是写给读者看的名字（合并结果里的「Found in」）。

    这几个方法都可能联网，失败抛异常即可（由 pool 记下并交回）；用不上的保持默认（不发请求）。
    """

    label: ClassVar[str] = ""

    @abstractmethod
    async def search(self, plan: SearchPlan) -> list[Ranking]:
        """按计划检索，返回若干份名次列表；这个库不适合这份计划时返回空列表。"""

    async def cited_together(self, plan: SearchPlan, found: Sequence[Record]) -> list[Ranking]:
        """found 是本来源刚找到的记录；返回被其中多篇共同引用、但检索没直接找到的文献。"""
        return []

    async def verify(self, dois: Sequence[str]) -> dict[str, Record]:
        """按 DOI 核对登记信息（撤稿、缺的字段），返回 小写 DOI → 记录。"""
        return {}

    async def copies(self, identifier: str) -> Copies | None:
        """一篇文献（DOI 或 arXiv 编号）的完整摘要与公开的 PDF；不认识这个编号时返回 None。"""
        return None


# ── HTTP ────────────────────────────────────────────────────


class HttpClient:
    """带 User-Agent、超时、最小间隔的 GET；同一实例一次只发一个请求（有的来源限制并发）。
    遇到 429 按 Retry-After 等待（最多 MAX_RETRY_WAIT 秒）重试一次。last_headers 是最近一次
    响应的头（小写键），工具据此读额度等信息。"""

    def __init__(self, name: str, *, opener: Opener | None = None,
                 timeout: float = DEFAULT_TIMEOUT, min_interval: float = 0.0,
                 headers: dict[str, str] | None = None) -> None:
        self._name = name
        self._opener = opener or urllib.request.urlopen
        self._timeout = timeout
        self._min_interval = min_interval
        self._last_request = 0.0
        self._lock = threading.Lock()
        self._headers = {"User-Agent": USER_AGENT, **(headers or {})}
        self.last_headers: dict[str, str] = {}

    def get_bytes(self, url: str, params: Mapping[str, Any] | None = None) -> bytes:
        full = f"{url}?{urllib.parse.urlencode(params)}" if params else url
        with self._lock:
            for attempt in (1, 2):
                self._wait_turn()
                request = urllib.request.Request(full, headers=self._headers)  # noqa: S310
                try:
                    with self._opener(request, timeout=self._timeout) as resp:
                        self.last_headers = _lower(getattr(resp, "headers", {}))
                        data: bytes = resp.read()
                        return data
                except urllib.error.HTTPError as exc:
                    self.last_headers = _lower(exc.headers)
                    wait = _retry_after(self.last_headers)
                    if exc.code == 429 and attempt == 1 and wait is not None:
                        time.sleep(wait)
                        continue
                    raise ToolError(f"{self._name}: HTTP {exc.code}", status=exc.code) from exc
                except Exception as exc:  # noqa: BLE001 - 网络层错误统一归类
                    raise ToolError(f"{self._name}: {exc}") from exc
        raise ToolError(f"{self._name}: HTTP 429", status=429)

    def get_json(self, url: str, params: Mapping[str, Any] | None = None) -> Any:
        raw = self.get_bytes(url, params)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ToolError(f"{self._name}: invalid JSON ({exc})") from exc

    def _wait_turn(self) -> None:
        delay = self._last_request + self._min_interval - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._last_request = time.monotonic()


def _lower(headers: Any) -> dict[str, str]:
    try:
        return {str(k).lower(): str(v) for k, v in dict(headers or {}).items()}
    except (TypeError, ValueError):
        return {}


def _retry_after(headers: Mapping[str, str]) -> float | None:
    """Retry-After 秒数（缺省 1 秒）；超过 MAX_RETRY_WAIT 返回 None（不等）。"""
    try:
        value = float(headers.get("retry-after") or 1)
    except ValueError:
        value = 1.0
    return max(value, 0.0) if value <= MAX_RETRY_WAIT else None


async def fetch_json(http: HttpClient, url: str, params: Mapping[str, Any] | None = None) -> Any:
    return await asyncio.to_thread(http.get_json, url, params)


# ── 参数与输出的共用写法 ────────────────────────────────────


def query_args(arguments: Mapping[str, Any]) -> tuple[str, int]:
    """取 query 与 limit；query 为空抛 ValueError（由 ToolBox 转成给模型的错误说明）。"""
    query = " ".join(str(arguments.get("query") or "").split())
    if not query:
        raise ValueError("query is required")
    try:
        limit = int(arguments.get("limit") or DEFAULT_RESULTS)
    except (TypeError, ValueError):
        limit = DEFAULT_RESULTS
    return query, min(max(limit, 1), MAX_RESULTS)


# 出版商在书目字段里夹的标记：<i>…</i>、<jats:p>、<mml:math xmlns:mml="…"> 之类。只认「< 紧跟字母
# 的标签名 + name="value" 形式的属性」，摘要里的数学写法（p < 0.05、n<k and m>2）不会被当成标签。
_MARKUP_RE = re.compile(
    r"</?[A-Za-z][A-Za-z0-9]*(?::[A-Za-z][A-Za-z0-9-]*)?"
    r"(?:\s+[A-Za-z_:][\w:.-]*\s*=\s*(?:\"[^\"]*\"|'[^']*'))*\s*/?>"
)


def strip_markup(text: str) -> str:
    """去掉书目字段里的 HTML / JATS 标签（换成空格，避免 `<i>Islands</i>of` 粘连）。
    转义（`&amp;`）不在这里还原：工具箱出口对所有工具统一还原一次（`decode_entities`）。"""
    return _MARKUP_RE.sub(" ", text)


def decode_entities(blocks: Sequence[Block]) -> list[Block]:
    """工具箱出口：把每块文字里的 HTML 转义（`&amp;` `&#39;` …）还原成字符，只做一次。
    账本存的、模型看到的、引用核验比对的都是这份文字，模型照抄「&」才能通过核验。"""
    return [Block(html.unescape(b.text), b.locator, b.page, b.label) for b in blocks]


def record_block(lines: Sequence[tuple[str, object]]) -> Block:
    """一条书目记录 → 一块「Label: value」文本；空值的行省略，列表用「; 」连接，标签去掉。"""
    out = []
    for label, value in lines:
        if isinstance(value, (list, tuple)):
            value = "; ".join(str(v) for v in value if str(v).strip())
        text = " ".join(strip_markup(str(value or "")).split())
        if text:
            out.append(f"{label}: {text}")
    return Block("\n".join(out))


# 一条记录里最多列几位作者（大型合作论文有上千位；引用写法三位以上就用 et al.）。
_AUTHORS_SHOWN = 8


def record_of(lines: Sequence[tuple[str, Any]], *, key: str = "",
              refs: Sequence[str] = ()) -> Record:
    """各库的「标签, 值」列表 → 合并检索用的 Record（空值去掉，作者只留前几位）。"""
    fields = {label: value for label, value in lines if value not in (None, "", [])}
    authors = fields.get("Authors")
    if isinstance(authors, list):
        fields["Authors"] = authors[:_AUTHORS_SHOWN]
    return Record(fields, key, tuple(refs))


def boolean_query(concepts: Sequence[Sequence[str]], *, max_operators: int = 99,
                  and_: str = " AND ", or_: str = " OR ",
                  term: Callable[[str], str] | None = None) -> str:
    """几组概念 → 布尔查询：组间用 and_，组内用 or_。

    操作符超过 max_operators 时，从写法最多的组里去掉最后一个同义写法（各库对复杂查询限速）。"""
    groups = [list(group) for group in concepts if group]
    while sum(len(g) for g in groups) - 1 > max_operators and any(len(g) > 1 for g in groups):
        max(groups, key=len).pop()
    write = term or phrase
    parts = [or_.join(write(t) for t in group) for group in groups]
    return and_.join(f"({p})" for p in parts)


def phrase(term: str) -> str:
    """短说法按短语匹配；长说法很少原样出现，改成每个词都要有（空格即「且」的库用）。"""
    return f'"{term}"' if is_phrase(term) else f"({' '.join(words_of(term))})"


def no_results(query: str) -> ToolResult:
    return ToolResult([Block(f"No results for: {query}")])


def year_of(value: object) -> str:
    """从 '2026'、2026、'2026-03-01' 取四位年份；取不到返回空串。"""
    text = str(value or "").strip()
    return text[:4] if len(text) >= 4 and text[:4].isdigit() else ""


__all__ = [
    "DEFAULT_RESULTS",
    "MAX_RESULTS",
    "USER_AGENT",
    "HttpClient",
    "LiteratureSource",
    "Opener",
    "SourcePool",
    "Tool",
    "ToolEnv",
    "ToolError",
    "boolean_query",
    "decode_entities",
    "fetch_json",
    "no_results",
    "phrase",
    "query_args",
    "record_block",
    "record_of",
    "search_schema",
    "strip_markup",
    "year_of",
]
