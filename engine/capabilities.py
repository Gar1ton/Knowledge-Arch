"""系统能力注册表（横切支撑层，见 ../ARCHITECTURE.md §5「类型化配置」与 §0 可视性）。

【唯一真相源】回答两个问题，供前端向导页、依赖管理面板与后端装配共同消费：
  1. 「某个可选依赖是否已安装、版本几何」——`dependency_statuses()`。
  2. 「数据流每个环节当前用哪个后端、是否就绪、切换有什么后果」——`detect_pipeline()`。

为什么存在：可选依赖检测此前在 `config.py` 与 `plugin_initializer.py` 各写一份
`_module_available`，且前端靠对诊断字符串做子串匹配反推后端状态（脆弱）。本模块把
检测实现收口为一份 `module_available()`，把环节状态收口为结构化快照，杜绝重复与猜测。

依赖方向：本模块仅依赖 stdlib；对 `Config` 的引用只用于类型注解（TYPE_CHECKING），
运行时不反向 import 业务层，符合「横切支撑自身不反向依赖业务」。
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from engine.common import runtime_probe
from engine.common.runtime_probe import (
    ALLOWED_INSTALL_SPECS,
    MILVUS_IMPORT_NAME,
    MILVUS_LITE_IMPORT_NAME,
    MILVUS_LITE_PIP_SPEC,
    MILVUS_PIP_SPEC,
    OPTIONAL_DEPENDENCIES,
    OptionalDependency,
    dependency_statuses,
    milvus_lock_error_hint,
    milvus_runtime_status,
    module_available,
    resolve_dependency,
    resolve_install_spec,
    resolve_install_specs,
)
from engine.domain.tool_specs import builtin_specs

if TYPE_CHECKING:
    from engine.settings.config import Config

# ── 数据流环节快照 ────────────────────────────────────────────────

# 环节状态机：稳定字符串常量，前端按此着色与配徽章，杜绝魔法字面量。
STATUS_READY = "ready"  # 已就绪并生效
STATUS_DEGRADED = "degraded"  # 配置想用某后端，但依赖缺失/未配置，已受控回退
STATUS_OFF = "off"  # 可选功能，当前关闭
STATUS_INFO = "info"  # 信息性环节（无独立后端选择）

# 切换某环节配置后的后果标识。
CONSEQUENCE_NONE = "none"
CONSEQUENCE_RESTART = "restart"
CONSEQUENCE_REBUILD = "rebuild"

ENV_EMBEDDING_API_KEY = "KR_EMBEDDING_API_KEY"


def _graph_llm_label(graph_model: str, chat_model: str) -> str:
    """返回数据流 UI 的只读图谱 LLM 摘要（连接:模型），不暴露 endpoint。"""
    if graph_model:
        return graph_model
    return chat_model or "no model assigned"


def detect_pipeline(config: Config) -> list[dict[str, Any]]:
    """根据 typed config（含运行时探针维度/诊断）产出数据流各环节的结构化快照。

    这是前端 `/api/capabilities` 的唯一数据来源，取代旧的「前端字符串匹配诊断」做法。
    纯函数式读取 config，无副作用；单测可只构造 Config 即可断言各环节状态。
    """
    zotero_cfg = config.get_zotero_sync_config()
    embedding_cfg = config.get_embedding_config()
    vdb_cfg = config.get_vector_db_config()
    graph_cfg = config.get_graph_config()
    models = config.get_model_assignments()
    rerank_cfg = config.get_rerank_config()
    r2_cfg = config.get_r2_sync_config()
    notion_cfg = config.get_notion_sync_config()

    has_local = runtime_probe.module_available("sentence_transformers")
    # 就绪 = pymilvus ∧ milvus_lite；只看 pymilvus 会把 Windows 上「装了也用不了」判成绿灯。
    milvus_runtime = runtime_probe.milvus_runtime_status()
    has_milvus = bool(milvus_runtime["ready"])
    has_lightrag = runtime_probe.module_available("lightrag")
    has_boto3 = runtime_probe.module_available("boto3")
    has_pdf = runtime_probe.module_available("pymupdf")
    has_api_key = bool(embedding_cfg.api_key or os.environ.get(ENV_EMBEDDING_API_KEY))
    dim = config.runtime_embedding_dimension
    embedding_runtime_ready = dim is not None and dim > 0

    # ⓪ Zotero 可选来源：数据流最左端。enabled 时需 PyMuPDF 清洗就绪；未启用为可选关闭态。
    if not zotero_cfg.enabled:
        zotero_status = STATUS_OFF
    elif has_pdf:
        zotero_status = STATUS_READY
    else:
        zotero_status = STATUS_DEGRADED
    zotero = {
        "id": "zotero",
        "current": "on" if zotero_cfg.enabled else "off",
        "candidates": ["on", "off"],
        "status": zotero_status,
        "switchable": True,
        "consequence": CONSEQUENCE_RESTART,
        "required_deps": [],
        "configured": zotero_cfg.enabled,
        "detail": {
            "access_mode": zotero_cfg.access_mode,
            "api_port": zotero_cfg.api_port,
            "sync_mode": zotero_cfg.sync_mode,
            "storage_mode": zotero_cfg.storage_mode,
        },
    }

    # ① 上传 / 分块：txt/md 基础安装即用；PDF 清洗需根 requirements.txt 自动安装的 PyMuPDF。
    ingest = {
        "id": "ingest",
        "current": "pymupdf",
        "candidates": ["pymupdf"],
        "status": STATUS_READY if has_pdf else STATUS_DEGRADED,
        "switchable": False,
        "consequence": CONSEQUENCE_NONE,
        "required_deps": [],
        "configured": has_pdf,
        "detail": {
            "pdf_converter": "pymupdf",
            "pdf_converter_ready": has_pdf,
            "dependency_source": "requirements.txt",
        },
    }

    # ② 向量化 Embedding：local 需 sentence-transformers；external 需 API Key。
    if embedding_cfg.provider == "local":
        embed_configured = has_local
        embed_deps = ["local_embedding"]
    elif embedding_cfg.provider == "external":
        # 本机服务（Ollama / LM Studio）可以没有密钥：有可用连接地址即视为已配置。
        embed_configured = bool(embedding_cfg.base_url)
        embed_deps = []
    else:  # 未知取值：不支持，禁用 Milvus/LightRAG
        embed_configured = False
        embed_deps = []
    embed_ready = embed_configured and embedding_runtime_ready
    embed_status = STATUS_READY if embed_ready else STATUS_DEGRADED
    embedding = {
        "id": "embedding",
        "current": embedding_cfg.provider,
        "candidates": ["local", "external"],
        "status": embed_status,
        "switchable": True,
        "consequence": CONSEQUENCE_REBUILD,
        "required_deps": embed_deps,
        "configured": embed_configured,
        "detail": {
            "model": embedding_cfg.model,
            "base_url": embedding_cfg.base_url,
            "actual_dimension": dim,
            "api_key_present": has_api_key,
        },
    }

    # ③ 向量库：只提供 Milvus Lite（内置）；embedding 未就绪时检索受控回退到 SQLite 词法召回。
    #    lexical 仅作内部装配（测试 / 无向量环境），不再是用户可选项。
    if vdb_cfg.backend == "milvus":
        vector_ready = has_milvus and embedding_runtime_ready
        vector_status = STATUS_READY if vector_ready else STATUS_DEGRADED
        vector_deps = ["milvus"]
    else:  # lexical
        vector_status = STATUS_READY
        vector_deps = []
    vector_store = {
        "id": "vector_store",
        "current": vdb_cfg.backend,
        "candidates": ["milvus"],
        "status": vector_status,
        "switchable": False,
        "consequence": CONSEQUENCE_RESTART,
        "required_deps": vector_deps,
        "configured": True,
        "detail": {
            "auto_index_enabled": vdb_cfg.auto_index_enabled,
            "auto_rebuild_enabled": vdb_cfg.auto_rebuild_enabled,
            "auto_rebuild_delay_seconds": vdb_cfg.auto_rebuild_delay_seconds,
            "milvus_runtime_ready": has_milvus,
            "waiting_for_embedding": vdb_cfg.backend == "milvus" and not embedding_runtime_ready,
            "milvus_runtime_hint": milvus_runtime["hint"],
        },
    }

    # ④ 检索编排：自动 RRF 融合，展示当前生效引擎集合。
    engines = ["sqlite_lexical"]
    if vdb_cfg.backend == "milvus" and has_milvus and embedding_runtime_ready:
        engines.insert(0, "milvus")
    retrieval = {
        "id": "retrieval",
        "current": "rrf_fusion",
        "candidates": ["rrf_fusion"],
        "status": STATUS_READY,
        "switchable": False,
        "consequence": CONSEQUENCE_NONE,
        "required_deps": [],
        "configured": True,
        "detail": {"engines": engines},
    }

    # ⑤ LightRAG 图谱：可选，enabled 时需 lightrag-hku + embedding 就绪。
    if not graph_cfg.enabled:
        graph_status = STATUS_OFF
    elif has_lightrag and embedding_runtime_ready:
        graph_status = STATUS_READY
    else:
        graph_status = STATUS_DEGRADED
    graph = {
        "id": "graph",
        "current": "on" if graph_cfg.enabled else "off",
        "candidates": ["on", "off"],
        "status": graph_status,
        "switchable": True,
        "consequence": CONSEQUENCE_REBUILD,
        "required_deps": ["lightrag"],
        "configured": graph_cfg.enabled,
        "detail": {
            "query_mode": graph_cfg.query_mode,
            "llm_model": models.graph or models.chat,
            "llm_follows_chat": not models.graph,
            "llm_label": _graph_llm_label(models.graph, models.chat),
        },
    }

    # ⑥ 问答模式：普通 Ask 配置即时生效；rerank 仅供 Deep Thinking 路径使用。
    # 本地 cross-encoder 需要本地组件；线上 Rerank 只需连接（地址由设置桥注入）。
    rerank_enabled = rerank_cfg.provider in {"cross_encoder", "remote"}
    needs_local_rerank = rerank_cfg.provider == "cross_encoder" and not has_local
    rerank_ready = rerank_enabled and not needs_local_rerank
    rerank_status = (
        STATUS_OFF
        if not rerank_enabled
        else (STATUS_READY if rerank_ready else STATUS_DEGRADED)
    )
    # v0.28.0：Ask 仅保留 inject 一种行为，不再是可切换 mode；该 stage 仅展示 rerank 就绪态。
    ask = {
        "id": "ask",
        "current": "",
        "candidates": [],
        "status": STATUS_DEGRADED if needs_local_rerank else STATUS_READY,
        "switchable": False,
        "consequence": CONSEQUENCE_NONE,
        "required_deps": ["local_embedding"] if needs_local_rerank else [],
        "configured": True,
        "detail": {
            "rerank_provider": rerank_cfg.provider,
            "rerank_model": rerank_cfg.model,
            "rerank_status": rerank_status,
            "rerank_dependency_ready": has_local,
        },
    }

    # ⑦ 模型分配：chat 未分配时问答走离线占位（只回摘录），research / graph 为空跟随 chat。
    models_stage = {
        "id": "models",
        "current": models.chat or "unassigned",
        "candidates": [],
        "status": STATUS_READY if models.chat else STATUS_DEGRADED,
        "switchable": False,
        "consequence": CONSEQUENCE_NONE,
        "required_deps": [],
        "configured": bool(models.chat),
        "detail": {
            "chat": models.chat,
            "research": models.research or models.chat,
            "graph": models.graph or models.chat,
            "research_follows_chat": not models.research,
            "graph_follows_chat": not models.graph,
        },
    }

    # ⑧ 模型供应商：连接列表（地址 + 密钥）；没有任何连接时问答与图谱都无模型可用。
    provider_info = config.raw.get("providers")
    provider_count = int(provider_info.get("count") or 0) if isinstance(provider_info, dict) else 0
    providers_stage = {
        "id": "providers",
        "current": str(provider_count),
        "candidates": [],
        "status": STATUS_READY if provider_count else STATUS_DEGRADED,
        "switchable": False,
        "consequence": CONSEQUENCE_NONE,
        "required_deps": [],
        "configured": provider_count > 0,
        "detail": {"count": provider_count},
    }

    # ⑨ Notion：REST API，需 token + 目标库（或建库用的父页面）。启用开关需重启。
    notion_raw = config.raw.get("notion_sync")
    notion_token = isinstance(notion_raw, dict) and bool(str(notion_raw.get("token") or "").strip())
    notion_target = bool(notion_cfg.database_id or notion_cfg.parent_page_id)
    if not notion_cfg.enabled:
        notion_status = STATUS_OFF
    elif notion_token and notion_target:
        notion_status = STATUS_READY
    else:
        notion_status = STATUS_DEGRADED
    notion = {
        "id": "notion",
        "current": "on" if notion_cfg.enabled else "off",
        "candidates": ["on", "off"],
        "status": notion_status,
        "switchable": True,
        "consequence": CONSEQUENCE_RESTART,
        "required_deps": [],
        "configured": notion_cfg.enabled,
        "detail": {
            "token_present": notion_token,
            "database_ready": bool(notion_cfg.database_id and notion_cfg.qa_database_id),
            "sync_mode": notion_cfg.sync_mode,
        },
    }

    # ⑩ R2 备份：需 boto3（组件）+ 账号 / 密钥 / bucket。启用开关需重启。
    r2_credentials = bool(r2_cfg.account_id and r2_cfg.secret_access_key and r2_cfg.bucket)
    if not r2_cfg.enabled:
        r2_status = STATUS_OFF
    elif has_boto3 and r2_credentials:
        r2_status = STATUS_READY
    else:
        r2_status = STATUS_DEGRADED
    r2 = {
        "id": "r2",
        "current": "on" if r2_cfg.enabled else "off",
        "candidates": ["on", "off"],
        "status": r2_status,
        "switchable": True,
        "consequence": CONSEQUENCE_RESTART,
        "required_deps": ["r2"] if r2_cfg.enabled else [],
        "configured": r2_cfg.enabled,
        "detail": {"credentials_present": r2_credentials, "bucket": r2_cfg.bucket},
    }

    # ⑪ 联网补充（3.0.0）：回答时由 distributor 调用联网工具；只在对话栏打开开关时运行。
    #     这里只读配置（开着几个工具）；各工具的就绪与运行状态由工具面板读 /api/tools。
    tools_cfg = config.get_tools_config()
    tools_on = [s.name for s in builtin_specs() if tools_cfg.enabled.get(s.name, s.default_enabled)]
    external = {
        "id": "external",
        "current": "on" if tools_on else "off",
        "candidates": ["on", "off"],
        "status": STATUS_READY if tools_on else STATUS_OFF,
        "switchable": False,
        "consequence": CONSEQUENCE_NONE,
        "required_deps": [],
        "configured": bool(tools_on),
        "detail": {"tools_enabled": len(tools_on), "max_rounds": tools_cfg.max_rounds},
    }

    return [
        zotero, ingest, embedding, vector_store, retrieval, graph, ask,
        models_stage, providers_stage, notion, r2, external,
    ]


def detect_capabilities(config: Config) -> dict[str, Any]:
    """聚合环节快照 + 依赖状态 + 诊断，作为 `/api/capabilities` 的完整响应体。"""
    return {
        "pipeline": detect_pipeline(config),
        "dependencies": dependency_statuses(),
        "diagnostics": config.get_diagnostics(),
    }


__all__ = [
    "module_available",
    "milvus_runtime_status",
    "milvus_lock_error_hint",
    "MILVUS_IMPORT_NAME",
    "MILVUS_LITE_IMPORT_NAME",
    "MILVUS_PIP_SPEC",
    "MILVUS_LITE_PIP_SPEC",
    "OptionalDependency",
    "OPTIONAL_DEPENDENCIES",
    "ALLOWED_INSTALL_SPECS",
    "resolve_dependency",
    "resolve_install_spec",
    "resolve_install_specs",
    "dependency_statuses",
    "detect_pipeline",
    "detect_capabilities",
    "STATUS_READY",
    "STATUS_DEGRADED",
    "STATUS_OFF",
    "STATUS_INFO",
    "CONSEQUENCE_NONE",
    "CONSEQUENCE_RESTART",
    "CONSEQUENCE_REBUILD",
]
