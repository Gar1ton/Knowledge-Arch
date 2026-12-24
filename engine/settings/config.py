"""类型化配置（见 config.README.md 与 ../ARCHITECTURE.md §5）。

唯一解析原始配置（启动配置与 runtime_config.json 合并后的 dict）的地方：
原始 dict → Config → get_xxx_config() → XxxConfig。键名、默认值、类型集中于此。

机密约定：密钥优先从环境变量读取，原始 dict 仅作回退，且密钥不应提交进仓库。
    - R2 Secret Access Key：env `KR_R2_SECRET_ACCESS_KEY`
    - Embedding API Key：env `KR_EMBEDDING_API_KEY`（仅 provider=external）
    - LightRAG 专用 LLM API Key：env `KR_LIGHTRAG_LLM_API_KEY`
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from engine.common.runtime_probe import milvus_runtime_status
from engine.common.runtime_probe import module_available as _module_available

# 依赖探测收口至能力注册表；保留模块内 _module_available 名以兼容既有测试的 monkeypatch。
from engine.domain.paper_import import DEFAULT_TEMPLATE as _DEFAULT_FILENAME_TEMPLATE
from engine.settings.view import (
    embedding_section_from_settings,
    has_notion_token_from_settings,
    models_section_from_settings,
    provider_count_from_settings,
    rerank_section_from_settings,
    section_from_settings,
)

if TYPE_CHECKING:
    from engine.settings.store import SettingsStore

# ── 环境变量名（机密来源）────────────────────────────────────────

ENV_R2_SECRET_ACCESS_KEY = "KR_R2_SECRET_ACCESS_KEY"
ENV_EMBEDDING_API_KEY = "KR_EMBEDDING_API_KEY"
ENV_LIGHTRAG_LLM_API_KEY = "KR_LIGHTRAG_LLM_API_KEY"
ENV_DEEP_THINKING_LLM_API_KEY = "KR_DEEP_THINKING_LLM_API_KEY"
ENV_ZOTERO_API_KEY = "KR_ZOTERO_API_KEY"
DEFAULT_RERANK_MODEL = "Alibaba-NLP/gte-reranker-modernbert-base"

# 向量后端与 embedding 来源（杜绝魔法字面量散落）。
VECTOR_BACKEND_MILVUS = "milvus"
VECTOR_BACKEND_LEXICAL = "lexical"
# 旧版「知识库回退」后端的写法，读取时归一为 lexical（完整的旧键翻译见 legacy_import）。
LEGACY_LEXICAL_BACKENDS = frozenset({"astr"})
# Milvus 向量索引类型：HNSW 近似检索（默认）| FLAT 暴力检索
# （Lite 每次检索复制整段向量，大库内存陡增）。
VECTOR_INDEX_HNSW = "HNSW"
VECTOR_INDEX_FLAT = "FLAT"
VECTOR_INDEX_TYPES = frozenset({VECTOR_INDEX_HNSW, VECTOR_INDEX_FLAT})
EMBEDDING_PROVIDERS = frozenset({"local", "external"})


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    """取一组子配置；缺失或类型不符时返回空 dict（让 dataclass 用默认值）。"""
    value = raw.get(name)
    return value if isinstance(value, dict) else {}


def _secret(raw_value: Any, env_name: str) -> str:
    """机密取值：环境变量优先，原始配置回退，最终回退空串。"""
    env_value = os.environ.get(env_name)
    if env_value:
        return env_value
    return raw_value if isinstance(raw_value, str) else ""


# embedding.load_timeout_seconds 的取值边界：0 = 不限（保留旧的裸等待行为）；
# 其余值钳到 [30, 3600]——低于 30s 会把「已缓存模型的正常加载」误判为卡死。
_LOAD_TIMEOUT_MIN_SECONDS: int = 30
_LOAD_TIMEOUT_MAX_SECONDS: int = 3600


def _clamp_load_timeout(value: Any) -> int:
    """把配置值归一化为合法的加载超时秒数；非法输入回退默认值。"""
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return EmbeddingConfig.load_timeout_seconds
    if seconds <= 0:
        return 0
    return max(_LOAD_TIMEOUT_MIN_SECONDS, min(_LOAD_TIMEOUT_MAX_SECONDS, seconds))


# 自动重建防抖窗口下限：低于此值时，Zotero 批量同步会每来一篇就重跑一次全量重建。
MIN_AUTO_REBUILD_DELAY_SECONDS: int = 5


def _int_or_default(value: Any, default: int) -> int:
    """把配置值转成 int；None/空串/非数字一律回退默认值（不抛错）。"""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _clamped_int(value: Any, default: int, low: int, high: int) -> int:
    """`_int_or_default` 后夹到 [low, high]。"""
    return min(high, max(low, _int_or_default(value, default)))


# ── 各子系统专属 typed config ────────────────────────────────────


@dataclass
class SourceStoreConfig:
    """源文档库配置。"""

    db_filename: str = "knowledge_repository.db"
    default_collection: str = "default"
    import_concurrency: int = 3


TOOLS_SECTION = "external_tools"


@dataclass
class ToolsConfig:
    """联网工具（3.0.0）：每个联网功能一个工具，distributor 按问题挑着调用（「联网补充」打开时）。

    本类不认识任何具体工具：enabled 与 values 的键是工具名，由工具自己的声明
    （`kacore/adapters/tools`）决定；机密设置不在这里，工具装配时从加密库现取。
    max_rounds：一次回答最多调用研究模型几轮（用户 11-22 定默认 4：检索、读全文、登记引用、重试一次
    被拒引用，假设值）；max_result_chars：每次工具结果交给模型的最大字数（控制上下文长度的假设值）。
    """

    max_rounds: int = 4
    max_result_chars: int = 6000
    enabled: dict[str, bool] = field(default_factory=dict)
    values: dict[str, dict[str, object]] = field(default_factory=dict)


PAPER_IMPORT_SECTION = "paper_import"


@dataclass
class PaperImportConfig:
    """外部论文入库（3.0.0）：文件名模板，可用 {authors} {year} {title}。用户 11-23 选「设置项」，
    默认是用户现有附件的写法；入库框里还能逐篇改。"""

    filename_template: str = _DEFAULT_FILENAME_TEMPLATE


@dataclass
class VisionConfig:
    """识图（2.1.0）：给 PDF 图表空位写描述。模型在「模型分配」的 vision 角色里选。

    enabled 默认关：每张图是一次付费的识图调用，由用户在集合上手动触发（只补缺失）。
    """

    enabled: bool = False
    max_concurrency: int = 2
    timeout_sec: int = 120


@dataclass
class R2SyncConfig:
    """Cloudflare R2 备份配置。

    secret_access_key 仅经环境变量注入（见模块 docstring）。endpoint 由 account_id 推导，
    无需用户单独配置。free_tier_gb 固定为 R2 免费额度（10 GB），不暴露给用户配置。
    """

    enabled: bool = False
    account_id: str = ""
    access_key_id: str = ""
    secret_access_key: str = ""
    bucket: str = ""
    cdn_domain: str = ""
    free_tier_gb: int = 10
    warn_threshold: float = 0.8
    backup_interval_sec: int = 86400

    @property
    def endpoint(self) -> str:
        """R2 的 S3 兼容端点；account_id 为空时返回空串。"""
        if not self.account_id:
            return ""
        return f"https://{self.account_id}.r2.cloudflarestorage.com"

    @property
    def free_tier_bytes(self) -> int:
        """免费额度的字节数。"""
        return self.free_tier_gb * 1024 * 1024 * 1024


# Notion API 平台硬上限，不暴露给用户配置。
_NOTION_RATE_LIMIT_RPS: int = 3
NOTION_SYNC_PRESERVE = "preserve"
NOTION_SYNC_STRICT = "strict"


@dataclass
class NotionSyncConfig:
    """Notion 单向镜像配置。

    max_upload_mib 保留旧配置/诊断接口；Articles 不上传正文或二进制文件。
    rate_limit_rps 保留保守的客户端频控（3 req/s），不暴露给用户配置。
    """

    enabled: bool = False
    database_id: str = ""
    qa_database_id: str = ""
    data_source_id: str = ""
    qa_data_source_id: str = ""
    parent_page_id: str = ""
    database_title: str = "Knowledge Arch"
    auto_sync_enabled: bool = True
    auto_sync_interval_sec: int = 300
    sync_mode: str = NOTION_SYNC_PRESERVE
    max_upload_mib: int = 5
    rate_limit_rps: int = _NOTION_RATE_LIMIT_RPS

# LightRAG 图谱构建内部固定参数（不暴露给用户）。
_GRAPH_LLM_MAX_RETRIES: int = 2
_GRAPH_SECONDS_PER_CHUNK_LOCAL: float = 90.0
_GRAPH_SECONDS_PER_CHUNK_REMOTE: float = 20.0


@dataclass
class GraphConfig:
    """LightRAG Core 图谱配置。每个 collection 使用独立 workspace。"""

    enabled: bool = False
    query_mode: str = "mix"
    llm_max_async: int = 1  # 本地模型（LM Studio/Ollama）只支持串行推理，默认 1；云端可调高
    embedding_max_async: int = 8
    working_dir: str = "lightrag_workspaces"
    # 每篇文档传入 LightRAG 进行实体提取的最大字符数。
    # LightRAG 以内部 ~2000 chars/chunk 分块并为每块调用 LLM，限制此值可直接控制 LLM 调用次数。
    # 默认 30000 chars ≈ 15 次 LLM 调用/文档；设为 0 表示不限制。
    max_doc_chars: int = 30000
    # 图谱构建所用模型由「模型分配」的 graph 角色决定（空则跟随 chat）。
    # 本地 phi4/LM Studio 推理慢，图谱构建必须给足时间并允许有限重试。
    lightrag_llm_timeout_seconds: int = 900
    # 内部参数（固定值，不从配置读取）。
    lightrag_llm_max_retries: int = _GRAPH_LLM_MAX_RETRIES
    # 构建耗时估算参数（固定值，不从配置读取）。
    lightrag_seconds_per_chunk_local: float = _GRAPH_SECONDS_PER_CHUNK_LOCAL
    lightrag_seconds_per_chunk_remote: float = _GRAPH_SECONDS_PER_CHUNK_REMOTE


@dataclass
class VectorDbConfig:
    """向量数据库与检索后端配置。backend：milvus（默认）| lexical（只用 SQLite 词法/锚点召回）。

    `auto_index_enabled` 与 `auto_rebuild_enabled` 是**正交**的两件事：前者管「上传/同步的
    瞬间是否同步写 Milvus」，后者管「已排进 `needs_reindex` 队列的文档是否由后台自动排空」。
    前者失败或被兼容门跳过时，后者是兜底网。
    """

    backend: str = VECTOR_BACKEND_MILVUS
    db_filename: str = "vector_store.db"
    auto_index_enabled: bool = True
    auto_rebuild_enabled: bool = True
    # 防抖静默期：Zotero 批量同步会连打上百次信号，静默这么久没有新信号才真正开跑。
    auto_rebuild_delay_seconds: int = 30
    # 以下为内部参数（不进设置界面）。索引默认 HNSW：Milvus Lite 的 FLAT 每次检索复制一份有效向量，
    # 52k×2048 维的库单次 +0.6G、并发即爆内存；HNSW 实测 top-10 与 FLAT 重合 99.5%
    # （KA_Benchmark，11-18）。
    # ef 256（P37，12-15）：带过滤的检索（按集合 / 文档限定范围）要更宽的搜索才找得全——
    # 全库副本按 1/7 文档过滤 recall@10 ef 64 为 0.91、256 为 0.985，不过滤的检索与中位耗时
    # 不变；过滤与不过滤用同一个值。
    index_type: str = VECTOR_INDEX_HNSW
    hnsw_m: int = 16
    hnsw_ef_construction: int = 200
    hnsw_ef_search: int = 256
    # 同时在跑的向量检索上限（enhanced 一题会并行检索多个子查询）。
    search_concurrency: int = 4


@dataclass
class EmbeddingConfig:
    """Shared embedding configuration for Milvus and LightRAG."""

    # local | external。
    provider: str = "local"
    model: str = "intfloat/multilingual-e5-small"
    # 仅 external 使用。
    base_url: str = "https://api.openai.com/v1"
    max_token_size: int = 512
    # 本地模型空闲卸载超时（秒），0 = 永不自动卸载；仅对 provider=local 生效
    local_idle_timeout_seconds: int = 420
    # 本地模型运行设备：auto（有 CUDA 则用 CUDA，否则 CPU）| cpu | cuda | cuda:N。
    # 仅对 provider=local 生效。与 rerank.device 的「不可用静默回退」刻意不同：这里是
    # 主向量索引路径，用户显式选 cuda 但环境不支持时必须报错，不能悄悄退化到 CPU 拖慢批量
    # embedding 而不被察觉。
    device: str = "auto"
    # 「模型就绪」的最长等待时间（秒），0 = 不限。覆盖两处：组合根的维度探针，以及本地
    # provider 首次调用触发的模型下载/加载。超时不会中止后台下载线程（to_thread 不可取消），
    # 只放弃等待让启动流程走完——否则 HuggingFace 卡住会让 Web 控制台永远起不来。
    load_timeout_seconds: int = 180
    # 磁盘向量缓存上限（MiB），0 = 不限；超出时按写入顺序淘汰最旧条目。
    cache_mb: int = 0
    # 仅 external：来自「模型供应商」连接的密钥（由设置桥从加密库注入，不写进任何文件）。
    api_key: str = ""


@dataclass
class AskAgentConfig:
    """Ask 页的回答配置（超时与回答语言）。"""

    # 单次主 LLM 调用上限（秒），0 = 不限。模型端点挂死时，没有这道闸整条 ask
    # 会永不返回；前端只看到「请求超时」，服务端却仍在等。
    llm_timeout_seconds: int = 300
    # 整条 ask() 任务（检索 + Deep Thinking/Enhanced 多轮编排 + 最终答案合成）的总上限
    # （秒），0 = 不限。Deep Thinking 允许多次 LLM 调用，即便每次都在 llm_timeout_seconds
    # 内完成，累计仍可能远超前端的 ASK_TIMEOUT_MS——这道闸保证后端自己也会放弃，而不是
    # 一直跑到用户早已断开连接之后。
    task_timeout_seconds: int = 900

    # 回答语言（与前端 askAI 的 answer_language 同一参数）：auto=跟随提问语言 / zh / en。
    # 召回恒英文，本项只决定回答语言。
    answer_language: str = "auto"
    # 「回答」节点的系统提示词；空 = 不加人格，只用 RAG 约束。
    system_prompt: str = ""


@dataclass
class RerankConfig:
    """Cross-encoder 重排器配置。单一开关 provider（无 enabled 双开关）。"""

    provider: str = "auto"  # auto（有 sentence-transformers 则启用）| noop | cross_encoder
    model: str = DEFAULT_RERANK_MODEL
    device: str = "auto"
    batch_size: int = 32
    max_candidates: int = 32
    keep: int = 8
    # 仅 remote：来自「模型供应商」连接（由设置桥注入，密钥不写进任何文件）。
    base_url: str = ""
    api_key: str = ""


@dataclass
class DeepThinkingConfig:
    """Deep Thinking（FAIR-RAG 迭代检索）配置。无 enabled——手动 retrieval_mode 即开关。"""

    max_rounds: int = 4  # v0.25.9：3→4，给开放式发现（discovered_aspects）留追踪轮次。
    max_sub_queries: int = 4
    wide_top_k: int = 24  # v0.25.9：20→24，每个 sub_query 多给候选以捞具体机制 chunk。
    gap_ratio_threshold: float = 0.5  # gaps 占 checklist 比例 ≥ 此值视为证据不足。
    max_final_evidence: int = 18  # v0.25.9：16→18，合成上下文更厚；fallback 仍用 baseline。
    token_budget: int = 36000  # 内部安全阀（字符近似估算，不暴露 schema）；含多轮+更长证据。
    call_budget: int = 18  # 内部安全阀（PLAN+SEA+REFINE 全局计数）。
    json_max_retries: int = 2
    verify_enabled: bool = True  # 答案级 verification 闭环（合成→校验→不合格再检索）。
    max_verify_rounds: int = 1  # verification 不合格后最多再补检的轮数。
    # 证据注入 prompt 的截断长度：SEA 求广度用中等 clip，VERIFY 审 final 求深度用大 clip。
    # 历史 bug：写死 320 而合成用全文，导致 VERIFY 对第 320 字后的断言系统性误判为「证据外」。
    sea_evidence_clip: int = 1600
    verify_evidence_clip: int = 2400
    # per-aspect 排序：以每个 sub_query 的 rrf_score 为主信号，rerank 仅作可调加成；
    # 默认 0 = 纯 rrf（契合「未引入 rerank 模型」，无模型时不退化为候选插入顺序）。
    rerank_weight: float = 0.2
    deep_keep: int = 12  # 每轮 rerank+cutoff 保留上限（deep 专用，不动共享 RerankConfig.keep）。
    # 开放式发现护栏：每轮新增 aspect 上限与累计上限，防止 checklist 无限膨胀、循环不收敛。
    max_discovered_per_round: int = 3
    max_discovered_total: int = 8
    # 深度思考 / 增强召回所用模型由「模型分配」的 research 角色决定（空则跟随 chat）。


@dataclass
class EnhancedRecallConfig:
    """增强召回（A-RAG「2+1」形态）配置。无 enabled——手动 retrieval_mode 即开关。

    介于 default 与 deep_thinking 之间的中间档：PLAN-lite 一次规划（改写+拆解）→
    并行混合检索 + 本地 cross-encoder 重排（0 次 LLM）→ 一次综合内嵌 CRAG 式充分性
    自检 → 不足才补一轮纠正检索 + 重合成。典型 2 次 LLM 调用、最坏 3–4 次。
    与 deep_thinking 共用「模型分配」的 research 角色（同为研究型内部 agent，
    对 JSON 纪律与模型档位需求一致，不重复膨胀配置面）。
    """

    max_sub_queries: int = 3  # PLAN-lite 拆解上限（不含改写后的主查询）。
    wide_top_k: int = 16  # 每个查询进入融合的候选数（retrieve_with_outcome top_k）。
    candidate_k: int = 32  # 内核宽召回池（per-engine 候选量，供重排挑选）。
    max_final_evidence: int = 12  # 合成上下文证据上限（adaptive_cutoff keep_max）。
    # rank_candidates 的 rrf×cross-encoder 混合权重；单轮档比 deep 更依赖重排提精度。
    rerank_weight: float = 0.5
    corrective_enabled: bool = True  # 首轮自检不充分时的一轮纠正检索 + 重合成。
    max_corrective_queries: int = 3
    json_max_retries: int = 1
    token_budget: int = 24000  # 纠偏前的消费安全阀，未知模型时为估计。
    output_reserve: int = 4000  # 开始下一次合成前预留输出预算。


# Zotero 同步模式常量（杜绝魔法字面量散落）。
ZOTERO_STORAGE_MANAGED = "managed_copy"
ZOTERO_STORAGE_LINKED = "linked"
ZOTERO_STORAGE_ZOTMOOV = "zotmoov"
ZOTERO_SYNC_STRICT = "strict_mirror"
ZOTERO_SYNC_CONSERVATIVE = "conservative"
ZOTERO_SYNC_ARCHIVE = "archive"
ZOTERO_ACCESS_LOCAL = "local"
ZOTERO_ACCESS_SERVER = "server"


@dataclass
class ZoteroSyncConfig:
    """Zotero 单向 Pull 同步配置（本地优先；云端字段预留，本轮不启用）。

    storage_mode 与 sync_mode 正交：
        - storage_mode: managed_copy（PDF 进插件制品包）/ linked（PDF 留 Zotero storage 根，
          仅 clean.md/pages.json 在插件内）/ zotmoov（PDF 留 ZotMoov 移动后的目录：
          `attachments:` 相对路径拼 zotmoov_root，绝对路径失效时按文件名索引兜底）。
          linked 模式须配 linked_root、zotmoov 模式须配 zotmoov_root，均经探针校验。
        - sync_mode: strict_mirror（强制覆盖 + 删除的文档硬删除 + collection 增删
          + Milvus rebuild + 禁用 LRAG）
          / conservative（默认；删除的文档标 detached 保留数据、仅移除 Milvus 索引，
          collection 只增不减 + 轻量 LRAG 重建）
          / archive（只增不删，最不触发 rebuild）。
    cloud_api_key 仅经环境变量注入；本轮不走云端拉取。
    """

    enabled: bool = False
    access_mode: str = ZOTERO_ACCESS_LOCAL
    zotero_data_dir: str = ""  # 覆盖默认 Zotero 数据目录；空=自动探测
    api_port: int = 23119
    storage_mode: str = ZOTERO_STORAGE_MANAGED
    linked_root: str = ""  # storage_mode=linked 时的 Zotero storage 根目录
    zotmoov_root: str = ""  # storage_mode=zotmoov 时 ZotMoov 已移动附件的目录根
    # 3.0.0 推送：Zotero「链接附件根目录」（附件 path 的 attachments: 相对于它）；
    # 空 = 从已有附件推出。
    base_dir: str = ""
    sync_mode: str = ZOTERO_SYNC_CONSERVATIVE
    auto_sync_enabled: bool = False
    auto_sync_interval_sec: int = 3600
    cloud_api_key: str = ""  # 预留：云端 api key（env 注入）


@dataclass
class ModelAssignments:
    """「模型分配」的只读摘要（标签形如 `连接:模型`；空串 = 未分配）。只用于展示与估算。"""

    chat: str = ""
    research: str = ""
    graph: str = ""
    # graph 角色落在本机端点（localhost / 127.0.0.1）上：图谱构建耗时按本地推理估算。
    graph_is_local: bool = False


# ── 解析门面 ────────────────────────────────────────────────────


@dataclass
class Config:
    """类型化配置门面：生产经 `Config.from_settings(store)` 实时读取 `SettingsStore`；
    仅旧插件配置迁移与极简单测使用 `raw` dict。
    """

    raw: dict[str, Any] = field(default_factory=dict)
    runtime_diagnostics: list[str] = field(default_factory=list)
    runtime_embedding_dimension: int | None = None
    _settings: SettingsStore | None = field(default=None, repr=False)

    @classmethod
    def from_settings(cls, settings: SettingsStore) -> Config:
        """构造实时读取 `SettingsStore` 的类型化配置视图（零中间字典拷贝）。"""
        return cls(_settings=settings)

    def _get_section(self, section: str) -> dict[str, Any]:
        if self._settings is not None:
            return section_from_settings(self._settings, section)
        return _section(self.raw, section)

    def provider_count(self) -> int:
        if self._settings is not None:
            return provider_count_from_settings(self._settings)
        provider_info = self.raw.get("providers")
        return int(provider_info.get("count") or 0) if isinstance(provider_info, dict) else 0

    def has_notion_token(self) -> bool:
        if self._settings is not None:
            return has_notion_token_from_settings(self._settings)
        notion_raw = self.raw.get("notion_sync")
        return isinstance(notion_raw, dict) and bool(str(notion_raw.get("token") or "").strip())

    def set_value(self, section: str, key: str, value: Any) -> None:
        """更新内存中的单个配置值。"""
        current = self.raw.setdefault(section, {})
        if not isinstance(current, dict):
            current = {}
            self.raw[section] = current
        current[key] = value

    def add_diagnostic(self, message: str) -> None:
        if message not in self.runtime_diagnostics:
            self.runtime_diagnostics.append(message)

    def set_embedding_dimension(self, dimension: int) -> None:
        self.runtime_embedding_dimension = dimension

    def describe_embedding(self) -> str:
        """人类可读的 embedding 标识 `provider:model`（日志与状态页共用），不含任何机密。"""
        embedding = self.get_embedding_config()
        return f"{embedding.provider}:{embedding.model}"

    def to_public_dict(self) -> dict[str, Any]:
        """返回前端可展示的有效配置；敏感字段脱敏。"""
        source = self.get_source_store_config()
        r2 = self.get_r2_sync_config()
        notion = self.get_notion_sync_config()
        graph = self.get_graph_config()
        vector_db = self.get_vector_db_config()
        embedding = self.get_embedding_config()
        rerank = self.get_rerank_config()
        deep_thinking = self.get_deep_thinking_config()
        enhanced = self.get_enhanced_recall_config()
        zotero = self.get_zotero_sync_config()
        ask = self.get_ask_agent_config()
        models = self.get_model_assignments()
        return {
            "ask": {
                # 与前端 askAI 的 answer_language 同一参数；召回恒英文，仅决定回答语言。
                "answer_language": ask.answer_language,
                "llm_timeout_seconds": ask.llm_timeout_seconds,
                "task_timeout_seconds": ask.task_timeout_seconds,
                "system_prompt": ask.system_prompt,
            },
            "source_store": {
                "db_filename": source.db_filename,
                "default_collection": source.default_collection,
            },
            "r2_sync": {
                "enabled": r2.enabled,
                "account_id": r2.account_id,
                "access_key_id": _mask(r2.access_key_id),
                "secret_access_key": _mask(r2.secret_access_key),
                "bucket": r2.bucket,
                "warn_threshold": r2.warn_threshold,
                "backup_interval_sec": r2.backup_interval_sec,
                "endpoint": r2.endpoint,
            },
            "notion_sync": {
                "enabled": notion.enabled,
                "database_id": notion.database_id,
                "qa_database_id": notion.qa_database_id,
                "data_source_id": notion.data_source_id,
                "qa_data_source_id": notion.qa_data_source_id,
                "auto_sync_enabled": notion.auto_sync_enabled,
                "parent_page_id": notion.parent_page_id,
                "database_title": notion.database_title,
                "auto_sync_interval_sec": notion.auto_sync_interval_sec,
                "sync_mode": notion.sync_mode,
            },
            "graph": {
                "enabled": graph.enabled,
                "query_mode": graph.query_mode,
                "llm_max_async": graph.llm_max_async,
                "embedding_max_async": graph.embedding_max_async,
                "working_dir": graph.working_dir,
                "max_doc_chars": graph.max_doc_chars,
                "lightrag_llm_timeout_seconds": graph.lightrag_llm_timeout_seconds,
            },
            "vector_db": {
                "backend": vector_db.backend,
                "db_filename": vector_db.db_filename,
                "auto_index_enabled": vector_db.auto_index_enabled,
                "auto_rebuild_enabled": vector_db.auto_rebuild_enabled,
                "auto_rebuild_delay_seconds": vector_db.auto_rebuild_delay_seconds,
            },
            "embedding": {
                "provider": embedding.provider,
                "model": embedding.model,
                "base_url": embedding.base_url,
                "max_token_size": embedding.max_token_size,
                "load_timeout_seconds": embedding.load_timeout_seconds,
                "device": embedding.device,
                "actual_dimension": self.runtime_embedding_dimension,
                "api_key": _mask(embedding.api_key or _secret("", ENV_EMBEDDING_API_KEY)),
            },
            "rerank": {
                "provider": rerank.provider,
                "model": rerank.model,
                "device": rerank.device,
                "batch_size": rerank.batch_size,
                "max_candidates": rerank.max_candidates,
                "keep": rerank.keep,
            },
            "deep_thinking": {
                "max_rounds": deep_thinking.max_rounds,
                "max_sub_queries": deep_thinking.max_sub_queries,
                "wide_top_k": deep_thinking.wide_top_k,
                "rerank_weight": deep_thinking.rerank_weight,
                "verify_enabled": deep_thinking.verify_enabled,
                "max_verify_rounds": deep_thinking.max_verify_rounds,
            },
            "enhanced_recall": {
                "max_sub_queries": enhanced.max_sub_queries,
                "wide_top_k": enhanced.wide_top_k,
                "max_final_evidence": enhanced.max_final_evidence,
                "rerank_weight": enhanced.rerank_weight,
                "corrective_enabled": enhanced.corrective_enabled,
            },
            "zotero_sync": {
                "enabled": zotero.enabled,
                "access_mode": zotero.access_mode,
                "zotero_data_dir": zotero.zotero_data_dir,
                "api_port": zotero.api_port,
                "storage_mode": zotero.storage_mode,
                "linked_root": zotero.linked_root,
                "zotmoov_root": zotero.zotmoov_root,
                "sync_mode": zotero.sync_mode,
                "auto_sync_enabled": zotero.auto_sync_enabled,
                "auto_sync_interval_sec": zotero.auto_sync_interval_sec,
            },
            "models": {
                "chat": models.chat,
                "research": models.research,
                "graph": models.graph,
            },
            "diagnostics": self.get_diagnostics(),
        }

    def get_diagnostics(self) -> list[str]:
        """返回已启用子系统的缺失配置提示，不阻断保存半成品配置。"""
        diagnostics = []
        r2 = self.get_r2_sync_config()
        if r2.enabled:
            required = {
                "account_id": r2.account_id,
                "access_key_id": r2.access_key_id,
                "secret_access_key": r2.secret_access_key,
                "bucket": r2.bucket,
            }
            diagnostics.extend(
                f"r2_sync.{key} is required when r2_sync.enabled=true"
                for key, value in required.items()
                if not value
            )
            if not _module_available("boto3"):
                diagnostics.append(
                    "R2 sync requires optional dependencies from requirements-additional.txt."
                )

        notion = self.get_notion_sync_config()
        if notion.enabled:
            if not notion.database_id and not notion.parent_page_id:
                diagnostics.append(
                    "notion_sync.database_id or notion_sync.parent_page_id is required "
                    "when notion_sync.enabled=true"
                )
        embedding_raw = _section(self.raw, "embedding")
        vector_raw = _section(self.raw, "vector_db")
        graph_raw = _section(self.raw, "graph")
        legacy_keys = {"embedding_provider", "embedding_model", "base_url"}
        uses_legacy_embedding = any(
            key not in embedding_raw and key in vector_raw
            for key in legacy_keys
        ) or ("max_token_size" not in embedding_raw and "max_token_size" in graph_raw)
        if uses_legacy_embedding:
            diagnostics.append(
                "Legacy embedding settings are active; migrate them to the top-level "
                "embedding section."
            )
        embedding = self.get_embedding_config()
        if embedding.provider == "local" and not _module_available("sentence_transformers"):
            diagnostics.append(
                "Local embedding requires optional dependencies from "
                "requirements-additional.txt."
            )
        elif embedding.provider == "external" and not embedding.base_url:
            diagnostics.append(
                "The embedding source refers to a provider connection that no longer exists."
            )
        if self.get_vector_db_config().backend == "milvus":
            # 就绪 = pymilvus ∧ milvus_lite。缺哪个、怎么修由 capabilities 统一给文案，
            # 避免此处再复述一份可能过期的说法。
            milvus_runtime = milvus_runtime_status()
            if not milvus_runtime["ready"]:
                diagnostics.append(
                    "Milvus Lite is a required dependency from requirements.txt; "
                    "SQLite lexical retrieval remains available until it is installed. "
                    f"{milvus_runtime['hint']}"
                )
        graph = self.get_graph_config()
        if graph.enabled and not _module_available("lightrag"):
            diagnostics.append(
                "LightRAG requires optional dependencies from requirements-additional.txt."
            )
        return diagnostics + list(self.runtime_diagnostics)

    def get_source_store_config(self) -> SourceStoreConfig:
        s = self._get_section("source_store")
        return SourceStoreConfig(
            db_filename=s.get("db_filename", SourceStoreConfig.db_filename),
            default_collection=s.get("default_collection", SourceStoreConfig.default_collection),
            import_concurrency=max(
                1, int(s.get("import_concurrency", SourceStoreConfig.import_concurrency))
            ),
        )

    def get_r2_sync_config(self) -> R2SyncConfig:
        s = self._get_section("r2_sync")
        return R2SyncConfig(
            enabled=bool(s.get("enabled", R2SyncConfig.enabled)),
            account_id=s.get("account_id", R2SyncConfig.account_id),
            access_key_id=s.get("access_key_id", R2SyncConfig.access_key_id),
            secret_access_key=_secret(s.get("secret_access_key"), ENV_R2_SECRET_ACCESS_KEY),
            bucket=s.get("bucket", R2SyncConfig.bucket),
            cdn_domain=s.get("cdn_domain", R2SyncConfig.cdn_domain),
            warn_threshold=float(s.get("warn_threshold", R2SyncConfig.warn_threshold)),
            backup_interval_sec=int(s.get("backup_interval_sec", R2SyncConfig.backup_interval_sec)),
        )

    def get_notion_sync_config(self) -> NotionSyncConfig:
        s = self._get_section("notion_sync")
        sync_mode = str(s.get("sync_mode", NotionSyncConfig.sync_mode)).strip().lower()
        if sync_mode not in {NOTION_SYNC_PRESERVE, NOTION_SYNC_STRICT}:
            sync_mode = NotionSyncConfig.sync_mode
        return NotionSyncConfig(
            enabled=bool(s.get("enabled", NotionSyncConfig.enabled)),
            database_id=s.get("database_id", NotionSyncConfig.database_id),
            qa_database_id=s.get("qa_database_id", NotionSyncConfig.qa_database_id),
            data_source_id=s.get("data_source_id", NotionSyncConfig.data_source_id),
            qa_data_source_id=s.get("qa_data_source_id", NotionSyncConfig.qa_data_source_id),
            auto_sync_enabled=bool(s.get("auto_sync_enabled", NotionSyncConfig.auto_sync_enabled)),
            parent_page_id=s.get("parent_page_id", NotionSyncConfig.parent_page_id),
            database_title=s.get("database_title", NotionSyncConfig.database_title),
            auto_sync_interval_sec=int(
                s.get("auto_sync_interval_sec", NotionSyncConfig.auto_sync_interval_sec)
            ),
            sync_mode=sync_mode,
            # rate_limit_rps 固定为平台上限，不从配置读取。
        )

    def get_tools_config(self) -> ToolsConfig:
        """原始键形如 `<工具名>.enabled` / `<工具名>.<设置名>`（设置项由工具声明生成）。"""
        s = self._get_section(TOOLS_SECTION)
        d = ToolsConfig
        enabled: dict[str, bool] = {}
        values: dict[str, dict[str, object]] = {}
        for key, value in s.items():
            tool, _, name = str(key).partition(".")
            if not name:
                continue
            if name == "enabled":
                enabled[tool] = bool(value)
            else:
                values.setdefault(tool, {})[name] = value
        return ToolsConfig(
            max_rounds=min(8, max(1, _int_or_default(s.get("max_rounds"), d.max_rounds))),
            max_result_chars=min(20000, max(1000, _int_or_default(
                s.get("max_result_chars"), d.max_result_chars))),
            enabled=enabled,
            values=values,
        )

    def get_paper_import_config(self) -> PaperImportConfig:
        s = self._get_section(PAPER_IMPORT_SECTION)
        template = str(s.get("filename_template") or "").strip()
        return PaperImportConfig(filename_template=template or PaperImportConfig.filename_template)

    def get_vision_config(self) -> VisionConfig:
        s = self._get_section("vision")
        return VisionConfig(
            enabled=bool(s.get("enabled", VisionConfig.enabled)),
            max_concurrency=min(8, max(1, _int_or_default(
                s.get("max_concurrency"), VisionConfig.max_concurrency
            ))),
            timeout_sec=max(10, _int_or_default(s.get("timeout_sec"), VisionConfig.timeout_sec)),
        )

    def get_graph_config(self) -> GraphConfig:
        s = self._get_section("graph")
        query_mode = str(s.get("query_mode", GraphConfig.query_mode))
        if query_mode not in {"local", "global", "hybrid", "naive", "mix", "bypass"}:
            query_mode = GraphConfig.query_mode
        return GraphConfig(
            enabled=bool(s.get("enabled", GraphConfig.enabled)),
            query_mode=query_mode,
            llm_max_async=int(s.get("llm_max_async", GraphConfig.llm_max_async)),
            embedding_max_async=int(s.get("embedding_max_async", GraphConfig.embedding_max_async)),
            working_dir=str(s.get("working_dir", GraphConfig.working_dir)),
            max_doc_chars=max(0, int(s.get("max_doc_chars", GraphConfig.max_doc_chars))),
            lightrag_llm_timeout_seconds=max(
                1,
                int(
                    s.get(
                        "lightrag_llm_timeout_seconds",
                        GraphConfig.lightrag_llm_timeout_seconds,
                    )
                ),
            ),
            # 以下为内部固定参数，不从用户配置读取。
        )

    def get_zotero_sync_config(self) -> ZoteroSyncConfig:
        s = self._get_section("zotero_sync")
        access_mode = str(s.get("access_mode", ZoteroSyncConfig.access_mode))
        if access_mode not in {ZOTERO_ACCESS_LOCAL, ZOTERO_ACCESS_SERVER}:
            access_mode = ZoteroSyncConfig.access_mode
        storage_mode = str(s.get("storage_mode", ZoteroSyncConfig.storage_mode))
        if storage_mode not in {
            ZOTERO_STORAGE_MANAGED,
            ZOTERO_STORAGE_LINKED,
            ZOTERO_STORAGE_ZOTMOOV,
        }:
            storage_mode = ZoteroSyncConfig.storage_mode
        sync_mode = str(s.get("sync_mode", ZoteroSyncConfig.sync_mode))
        if sync_mode not in {ZOTERO_SYNC_STRICT, ZOTERO_SYNC_CONSERVATIVE, ZOTERO_SYNC_ARCHIVE}:
            sync_mode = ZoteroSyncConfig.sync_mode
        return ZoteroSyncConfig(
            enabled=bool(s.get("enabled", ZoteroSyncConfig.enabled)),
            access_mode=access_mode,
            zotero_data_dir=str(s.get("zotero_data_dir", ZoteroSyncConfig.zotero_data_dir)),
            api_port=int(s.get("api_port", ZoteroSyncConfig.api_port)),
            storage_mode=storage_mode,
            linked_root=str(s.get("linked_root", ZoteroSyncConfig.linked_root)),
            zotmoov_root=str(s.get("zotmoov_root", ZoteroSyncConfig.zotmoov_root)),
            base_dir=str(s.get("base_dir", ZoteroSyncConfig.base_dir)),
            sync_mode=sync_mode,
            auto_sync_enabled=bool(s.get("auto_sync_enabled", ZoteroSyncConfig.auto_sync_enabled)),
            auto_sync_interval_sec=max(
                60, int(s.get("auto_sync_interval_sec", ZoteroSyncConfig.auto_sync_interval_sec))
            ),
            cloud_api_key=_secret(s.get("cloud_api_key"), ENV_ZOTERO_API_KEY),
        )

    def get_vector_db_config(self) -> VectorDbConfig:
        s = self._get_section("vector_db")
        raw_auto = s.get("auto_index_enabled", VectorDbConfig.auto_index_enabled)
        auto_index = bool(raw_auto) if not isinstance(raw_auto, bool) else raw_auto
        raw_rebuild = s.get("auto_rebuild_enabled", VectorDbConfig.auto_rebuild_enabled)
        auto_rebuild = bool(raw_rebuild) if not isinstance(raw_rebuild, bool) else raw_rebuild
        backend = str(s.get("backend", VectorDbConfig.backend)).strip().lower()
        if backend in LEGACY_LEXICAL_BACKENDS:
            backend = VECTOR_BACKEND_LEXICAL
        if backend not in {VECTOR_BACKEND_MILVUS, VECTOR_BACKEND_LEXICAL}:
            backend = VectorDbConfig.backend
        index_type = str(s.get("index_type", VectorDbConfig.index_type)).strip().upper()
        if index_type not in VECTOR_INDEX_TYPES:
            index_type = VectorDbConfig.index_type
        return VectorDbConfig(
            backend=backend,
            db_filename=s.get("db_filename", VectorDbConfig.db_filename),
            auto_index_enabled=auto_index,
            auto_rebuild_enabled=auto_rebuild,
            # 下限 5 秒：防抖窗口过短会让 Zotero 批量同步每来一篇就重跑一次重建。
            auto_rebuild_delay_seconds=max(
                MIN_AUTO_REBUILD_DELAY_SECONDS,
                _int_or_default(
                    s.get("auto_rebuild_delay_seconds"),
                    VectorDbConfig.auto_rebuild_delay_seconds,
                ),
            ),
            index_type=index_type,
            hnsw_m=_clamped_int(s.get("hnsw_m"), VectorDbConfig.hnsw_m, 4, 64),
            hnsw_ef_construction=_clamped_int(
                s.get("hnsw_ef_construction"), VectorDbConfig.hnsw_ef_construction, 16, 800,
            ),
            hnsw_ef_search=_clamped_int(
                s.get("hnsw_ef_search"), VectorDbConfig.hnsw_ef_search, 10, 1024,
            ),
            search_concurrency=_clamped_int(
                s.get("search_concurrency"), VectorDbConfig.search_concurrency, 1, 32,
            ),
        )

    def get_embedding_config(self) -> EmbeddingConfig:
        if self._settings is not None:
            current = embedding_section_from_settings(self._settings, EmbeddingConfig.base_url)
            legacy_vector: dict[str, Any] = {}
            legacy_graph: dict[str, Any] = {}
        else:
            current = _section(self.raw, "embedding")
            legacy_vector = _section(self.raw, "vector_db")
            legacy_graph = _section(self.raw, "graph")
        provider = str(
            current.get(
                "provider",
                legacy_vector.get("embedding_provider", EmbeddingConfig.provider),
            )
        ).strip().lower()
        if provider not in EMBEDDING_PROVIDERS:
            # 已移除的旧来源（如宿主托管的 embedding）归一为 local：指纹随之变化，
            # 既有 Milvus/LightRAG 索引走「不兼容 → 重建」路径，而不是静默混用向量空间。
            provider = EmbeddingConfig.provider
        return EmbeddingConfig(
            provider=provider,
            model=str(
                current.get(
                    "model",
                    legacy_vector.get("embedding_model", EmbeddingConfig.model),
                )
            ),
            base_url=str(
                current.get(
                    "base_url",
                    legacy_vector.get("base_url", EmbeddingConfig.base_url),
                )
            ),
            max_token_size=int(
                current.get(
                    "max_token_size",
                    legacy_graph.get("max_token_size", EmbeddingConfig.max_token_size),
                )
            ),
            local_idle_timeout_seconds=int(
                current.get(
                    "local_idle_timeout_seconds",
                    EmbeddingConfig.local_idle_timeout_seconds,
                )
            ),
            load_timeout_seconds=_clamp_load_timeout(
                current.get("load_timeout_seconds", EmbeddingConfig.load_timeout_seconds)
            ),
            device=str(current.get("device", EmbeddingConfig.device)).strip() or "auto",
            cache_mb=max(0, _int_or_default(current.get("cache_mb"), EmbeddingConfig.cache_mb)),
            api_key=str(current.get("api_key") or ""),
        )

    def get_ask_agent_config(self) -> AskAgentConfig:
        s = self._get_section("ask")
        answer_language = str(s.get("answer_language", AskAgentConfig.answer_language))
        if answer_language not in {"auto", "zh", "en"}:
            answer_language = AskAgentConfig.answer_language
        return AskAgentConfig(
            llm_timeout_seconds=max(
                0, int(s.get("llm_timeout_seconds", AskAgentConfig.llm_timeout_seconds))
            ),
            task_timeout_seconds=max(
                0, int(s.get("task_timeout_seconds", AskAgentConfig.task_timeout_seconds))
            ),
            answer_language=answer_language,
            system_prompt=str(s.get("system_prompt") or ""),
        )

    def get_rerank_config(self) -> RerankConfig:
        s = (
            rerank_section_from_settings(self._settings)
            if self._settings is not None
            else _section(self.raw, "rerank")
        )
        provider = str(s.get("provider", RerankConfig.provider)).strip().lower()
        if provider == "auto":
            # auto（默认或显式均同义）：装了 sentence-transformers 即启用本地 cross-encoder，
            # 否则回退 noop。不再因「key 是否显式写入」而区别对待，避免持久化为 "auto" 后被误关。
            provider = (
                "cross_encoder" if _module_available("sentence_transformers") else "noop"
            )
        elif provider == "mmr":
            # 历史值归一：不做 MMR provider，显式旧值保持关闭。
            provider = "noop"
        base_url = str(s.get("base_url", "") or "").strip()
        if provider == "remote" and not base_url:
            provider = "noop"  # 选了线上但连接已删除：不重排，而不是报错
        if provider not in {"noop", "cross_encoder", "remote"}:
            provider = "noop"
        return RerankConfig(
            provider=provider,
            model=str(s.get("model", RerankConfig.model)),
            device=str(s.get("device", RerankConfig.device)),
            batch_size=max(1, int(s.get("batch_size", RerankConfig.batch_size))),
            max_candidates=max(1, int(s.get("max_candidates", RerankConfig.max_candidates))),
            keep=max(1, int(s.get("keep", RerankConfig.keep))),
            base_url=base_url,
            api_key=str(s.get("api_key", "") or ""),
        )

    def get_deep_thinking_config(self) -> DeepThinkingConfig:
        s = self._get_section("deep_thinking")
        return DeepThinkingConfig(
            max_rounds=max(1, int(s.get("max_rounds", DeepThinkingConfig.max_rounds))),
            max_sub_queries=max(
                1, int(s.get("max_sub_queries", DeepThinkingConfig.max_sub_queries))
            ),
            wide_top_k=max(1, int(s.get("wide_top_k", DeepThinkingConfig.wide_top_k))),
            gap_ratio_threshold=float(
                s.get("gap_ratio_threshold", DeepThinkingConfig.gap_ratio_threshold)
            ),
            max_final_evidence=max(
                1, int(s.get("max_final_evidence", DeepThinkingConfig.max_final_evidence))
            ),
            token_budget=max(1, int(s.get("token_budget", DeepThinkingConfig.token_budget))),
            call_budget=max(1, int(s.get("call_budget", DeepThinkingConfig.call_budget))),
            json_max_retries=max(
                0, int(s.get("json_max_retries", DeepThinkingConfig.json_max_retries))
            ),
            verify_enabled=bool(s.get("verify_enabled", DeepThinkingConfig.verify_enabled)),
            max_verify_rounds=max(
                0, int(s.get("max_verify_rounds", DeepThinkingConfig.max_verify_rounds))
            ),
            sea_evidence_clip=max(
                1, int(s.get("sea_evidence_clip", DeepThinkingConfig.sea_evidence_clip))
            ),
            verify_evidence_clip=max(
                1, int(s.get("verify_evidence_clip", DeepThinkingConfig.verify_evidence_clip))
            ),
            rerank_weight=min(
                1.0, max(0.0, float(s.get("rerank_weight", DeepThinkingConfig.rerank_weight)))
            ),
            deep_keep=max(1, int(s.get("deep_keep", DeepThinkingConfig.deep_keep))),
            max_discovered_per_round=max(
                0,
                int(
                    s.get(
                        "max_discovered_per_round",
                        DeepThinkingConfig.max_discovered_per_round,
                    )
                ),
            ),
            max_discovered_total=max(
                0, int(s.get("max_discovered_total", DeepThinkingConfig.max_discovered_total))
            ),
        )

    def get_model_assignments(self) -> ModelAssignments:
        s = (
            models_section_from_settings(self._settings)
            if self._settings is not None
            else _section(self.raw, "models")
        )
        return ModelAssignments(
            chat=str(s.get("chat") or ""),
            research=str(s.get("research") or ""),
            graph=str(s.get("graph") or ""),
            graph_is_local=bool(s.get("graph_is_local", False)),
        )

    def get_enhanced_recall_config(self) -> EnhancedRecallConfig:
        s = self._get_section("enhanced_recall")
        return EnhancedRecallConfig(
            max_sub_queries=max(
                1, int(s.get("max_sub_queries", EnhancedRecallConfig.max_sub_queries))
            ),
            wide_top_k=max(1, int(s.get("wide_top_k", EnhancedRecallConfig.wide_top_k))),
            candidate_k=max(1, int(s.get("candidate_k", EnhancedRecallConfig.candidate_k))),
            max_final_evidence=max(
                1, int(s.get("max_final_evidence", EnhancedRecallConfig.max_final_evidence))
            ),
            rerank_weight=min(
                1.0,
                max(0.0, float(s.get("rerank_weight", EnhancedRecallConfig.rerank_weight))),
            ),
            corrective_enabled=bool(
                s.get("corrective_enabled", EnhancedRecallConfig.corrective_enabled)
            ),
            max_corrective_queries=max(
                1,
                int(
                    s.get(
                        "max_corrective_queries", EnhancedRecallConfig.max_corrective_queries
                    )
                ),
            ),
            json_max_retries=max(
                0, int(s.get("json_max_retries", EnhancedRecallConfig.json_max_retries))
            ),
        )


def merge_config_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """递归合并配置 dict，返回新对象。"""
    merged: dict[str, Any] = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = merge_config_dicts(current, value)
        else:
            merged[key] = value
    return merged


def _mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 4:
        return "****"
    return f"{value[:2]}****{value[-2:]}"


__all__ = [
    "ENV_R2_SECRET_ACCESS_KEY",
    "ENV_EMBEDDING_API_KEY",
    "ENV_LIGHTRAG_LLM_API_KEY",
    "ENV_ZOTERO_API_KEY",
    "ZOTERO_STORAGE_MANAGED",
    "ZOTERO_STORAGE_LINKED",
    "ZOTERO_SYNC_STRICT",
    "ZOTERO_SYNC_CONSERVATIVE",
    "ZOTERO_SYNC_ARCHIVE",
    "ZOTERO_ACCESS_LOCAL",
    "ZOTERO_ACCESS_SERVER",
    "NOTION_SYNC_PRESERVE",
    "NOTION_SYNC_STRICT",
    "VECTOR_BACKEND_MILVUS",
    "VECTOR_BACKEND_LEXICAL",
    "EMBEDDING_PROVIDERS",
    "merge_config_dicts",
    "SourceStoreConfig",
    "R2SyncConfig",
    "NotionSyncConfig",
    "GraphConfig",
    "VectorDbConfig",
    "EmbeddingConfig",
    "AskAgentConfig",
    "ModelAssignments",
    "ZoteroSyncConfig",
    "Config",
]
