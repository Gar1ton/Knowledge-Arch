"""业务门面（框架无关，薄组合根门面）。

本模块将 `KnowledgeRepositoryApi` 拆分为 7 个独立的垂直领域服务（各居其业务包内）：
- `self.documents` (`engine.documents.service.DocumentService`)
- `self.index`     (`engine.search.index_service.IndexService`)
- `self.graph`     (`engine.graph.service.GraphService`)
- `self.zotero`    (`engine.zotero.service.ZoteroService`)
- `self.notion`    (`engine.notion.service.NotionService`)
- `self.backup`    (`engine.backup.service.BackupService`)
- `self.chat`      (`engine.answers.chat_service.ChatService`)

本门面负责装配与跨服务回调连线，并保留完整的公开方法转出与错误/常量兼容导出，
确保 `server/routes/` 与所有测试零改动通过。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from engine.answers.api_answer import AnswerPromptMixin, AskApiMixin
from engine.answers.api_answer_modes import AnswerModesMixin
from engine.answers.chat_service import ChatService, _console_scope_state_dict  # noqa: F401
from engine.backup.service import BackupService
from engine.capabilities.api_capabilities import CapabilitiesApiMixin
from engine.common.processing_lock import ProcessingLock
from engine.common.runtime_events import RuntimeEventRecorder
from engine.documents.service import (  # noqa: F401
    SYSTEM_COLLECTION_UNCATEGORIZED,
    DocumentService,
    _assert_doc_writable,
    _est_context_tokens,
    _note_html,
    _scoped_note_dict,
)
from engine.domain.errors import (  # noqa: F401
    AskCancelledError,
    AskTaskTimeoutError,
    FullTextConfirmationRequiredError,
    FullTextDocumentUnavailableError,
    FullTextGenerationFailedError,
    GraphMixedQueryError,
    LightRAGNotReadyError,
    ReadOnlyError,
)
from engine.figures.api_vision import VisionApiMixin
from engine.graph.service import (  # noqa: F401
    _GRAPH_JOB_ACTIVE_STATUSES,
    ACTIVE_BUILD_STATUSES,
    CODEX_GRAPH_TASK_FINAL,
    CODEX_GRAPH_TASK_RETRYABLE,
    LIGHTRAG_BUILD_CIRCUIT_BREAKER_THRESHOLD,
    LIGHTRAG_PREFLIGHT_PROBE_TIMEOUT_SECONDS,
    TERMINAL_BUILD_STATUSES,
    GraphService,
    _bounded_text,
    _codex_custom_kg,
    _extract_raw_doc_text,
)
from engine.legacy_import.api_legacy_import import LegacyImportApiMixin
from engine.llm.api_providers import ProvidersApiMixin
from engine.llm.base import ModelRef
from engine.notion.service import (  # noqa: F401
    NOTION_SYNC_TERMINAL_VISIBLE_SECONDS,
    NotionService,
)
from engine.papers.api_external import ExternalApiMixin
from engine.papers.api_library_io import LibraryIoApiMixin
from engine.search.api_runtime_models import RuntimeModelsApiMixin
from engine.search.index_service import (  # noqa: F401
    MILVUS_INDEX_MAX_ATTEMPTS,
    MILVUS_INDEX_RETRY_DELAYS,
    IndexService,
    _map_doc_collections,
)
from engine.settings.api_settings import SettingsApiMixin
from engine.settings.config import (
    EMBEDDING_PROVIDERS,
    VECTOR_BACKEND_LEXICAL,
    VECTOR_BACKEND_MILVUS,
)
from engine.settings.schema import (
    CONSEQUENCE_REBUILD,
    CONSEQUENCE_RESTART,
    EMBEDDING_SOURCE_LOCAL,
    SPECS_BY_TARGET,
)
from engine.settings.store import normalize_value
from engine.zotero.service import (  # noqa: F401
    ZOTERO_SERVER_KEY_SECRET,
    ZOTERO_SYNC_TERMINAL_VISIBLE_SECONDS,
    ZoteroService,
    _mask_secret,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from engine.answers.agent_evidence import AgentEvidenceOrchestrator
    from engine.answers.ask_progress import ProgressStore
    from engine.answers.deep_thinking_orchestrator import DeepThinkingOrchestrator
    from engine.answers.enhanced_recall_orchestrator import EnhancedRecallOrchestrator
    from engine.backup.quota_manager import BaseQuotaManager
    from engine.backup.r2_backup_manager import R2BackupManager
    from engine.backup.sync_pipeline import SyncPipeline
    from engine.documents.base import BaseCategoryManager, BaseIngestManager
    from engine.domain.models import SyncTargetKind
    from engine.extras.manager import ExtrasManager
    from engine.figures.figure_caption_pipeline import FigureCaptionPipeline
    from engine.graph.lightrag_core import LightRAGCoreRegistry
    from engine.llm.adapter import LLMAdapter
    from engine.llm.registry import ProviderRegistry
    from engine.llm.router import ModelRouter
    from engine.notion.notion_sync_pipeline import NotionSyncPipeline
    from engine.search.auto_reindex import AutoReindexScheduler
    from engine.search.embedding.base import EmbeddingProvider
    from engine.search.index_compatibility import IndexCompatibilityStore
    from engine.search.reranker.base import Reranker
    from engine.search.retrieval_orchestrator import RetrievalOrchestrator
    from engine.search.vector_store.base import VectorStore
    from engine.settings.base import SecretStore
    from engine.settings.config import Config
    from engine.settings.store import SettingsStore
    from engine.storage.base import SourceDocumentStore
    from engine.storage.sync_target_base import SyncTarget

logger = logging.getLogger("KnowledgeRepositoryApi")

_LEGACY_EMBEDDING_KEYS = frozenset({"provider", "model", "base_url"})
HighPrecisionQueryError = GraphMixedQueryError


def _config_update_response(restart_required: bool, rebuild_required: bool) -> dict[str, Any]:
    return {
        "status": "success",
        "restart_required": restart_required,
        "rebuild_required": rebuild_required,
        "message": (
            "Configuration saved. Restart and rebuild indexes."
            if rebuild_required
            else "Configuration saved. Restart required."
            if restart_required
            else "Configuration saved."
        ),
    }



class KnowledgeRepositoryApi(
    AskApiMixin,
    AnswerModesMixin,
    AnswerPromptMixin,
    CapabilitiesApiMixin,
    ExternalApiMixin,
    LegacyImportApiMixin,
    LibraryIoApiMixin,
    ProvidersApiMixin,
    RuntimeModelsApiMixin,
    SettingsApiMixin,
    VisionApiMixin,
):
    """知识库应用的薄组合门面：装配 7 个独立领域服务并对外转发。"""

    def __init__(
        self,
        *,
        source_store: SourceDocumentStore,
        sync_targets: dict[SyncTargetKind, SyncTarget] | None = None,
        ingest_manager: BaseIngestManager | None = None,
        category_manager: BaseCategoryManager | None = None,
        quota_manager: BaseQuotaManager | None = None,
        sync_pipeline: SyncPipeline | None = None,
        lightrag_registry: LightRAGCoreRegistry | None = None,
        config: Config | None = None,
        config_persist: Callable[[str, str, object], None] | None = None,
        settings_store: SettingsStore | None = None,
        provider_registry: ProviderRegistry | None = None,
        llm_adapter: LLMAdapter | None = None,
        managed_documents_dir: Path | None = None,
        vector_store: VectorStore | None = None,
        vector_store_init_error: str | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        retrieval_orchestrator: RetrievalOrchestrator | None = None,
        deep_thinking_orchestrator: DeepThinkingOrchestrator | None = None,
        enhanced_recall_orchestrator: EnhancedRecallOrchestrator | None = None,
        agent_evidence_orchestrator: AgentEvidenceOrchestrator | None = None,
        reranker: Reranker | None = None,
        progress_store: ProgressStore | None = None,
        index_compatibility: IndexCompatibilityStore | None = None,
        embedding_fingerprint: str | None = None,
        secret_store: SecretStore | None = None,
        reload_callback: Callable[[], Awaitable[None]] | None = None,
        r2_backup_manager: R2BackupManager | None = None,
        runtime_event_sink: Any | None = None,
        extras_manager: ExtrasManager | None = None,
        data_dir: Path | None = None,
        model_router: ModelRouter | None = None,
        figure_caption_pipeline: FigureCaptionPipeline | None = None,
    ) -> None:
        self._source_store = source_store
        self._sync_targets = sync_targets or {}
        self._ingest_manager = ingest_manager
        self._category_manager = category_manager
        self._quota_manager = quota_manager
        self._sync_pipeline = sync_pipeline
        self._config_persist = config_persist
        self._settings_store = settings_store
        self._provider_registry = provider_registry
        self._managed_documents_dir = managed_documents_dir
        self._vector_store_init_error = vector_store_init_error
        self._retrieval_orchestrator = retrieval_orchestrator
        self._deep_thinking_orchestrator = deep_thinking_orchestrator
        self._enhanced_recall_orchestrator = enhanced_recall_orchestrator
        self._agent_evidence_orchestrator = agent_evidence_orchestrator
        self._reranker = reranker
        self._progress_store = progress_store
        self._reload_callback = reload_callback
        self._r2_backup_manager = r2_backup_manager
        self._extras_manager = extras_manager
        self._data_dir = data_dir
        self._model_router = model_router
        self._figure_caption_pipeline = figure_caption_pipeline
        self._vision_job: Any = None
        self._vision_task: asyncio.Task[None] | None = None
        self._legacy_import_job: dict[str, Any] | None = None
        self._legacy_import_task: asyncio.Task[None] | None = None
        self._restart_task: asyncio.Task[None] | None = None
        self._tool_distributor: Any = None
        self._paper_importer: Any = None
        self._zotero_pusher: Any = None
        self._kaarch: Any = None
        self._processing_lock_inst = ProcessingLock()
        runtime_events = RuntimeEventRecorder(runtime_event_sink)

        # ── 装配 7 个独立领域服务 ──────────────────────────────
        self.chat = ChatService(
            source_store=source_store,
            config=config,
            llm_adapter=llm_adapter,
            progress_store=progress_store,
            agent_evidence_orchestrator=agent_evidence_orchestrator,
            runtime_events=runtime_events,
            build_source_entry=self._build_source_entry,
        )
        self.index = IndexService(
            source_store=source_store,
            ingest_manager=ingest_manager,
            config=config,
            vector_store=vector_store,
            embedding_provider=embedding_provider,
            retrieval_orchestrator=retrieval_orchestrator,
            index_compatibility=index_compatibility,
            embedding_fingerprint=embedding_fingerprint,
            processing_lock=self._processing_lock_inst,
            runtime_events=runtime_events,
            vector_store_unavailable_reason=self.vector_store_unavailable_reason,
            mark_lightrag_pending=self._mark_lightrag_pending,
        )
        self.graph = GraphService(
            source_store=source_store,
            lightrag_registry=lightrag_registry,
            config=config,
            embedding_provider=embedding_provider,
            index_compatibility=index_compatibility,
            embedding_fingerprint=embedding_fingerprint,
            runtime_events=runtime_events,
            observe_runtime_job=self._observe_runtime_job,
            list_collections=self.list_collections,
            list_scope_documents=self.list_scope_documents,
            shutdown_vision=self.shutdown_vision,
            is_milvus_build_running=lambda: (
                self.index._milvus_build_task is not None
                and not self.index._milvus_build_task.done()
            ),
        )
        self.documents = DocumentService(
            source_store=source_store,
            ingest_manager=ingest_manager,
            category_manager=category_manager,
            sync_targets=self._sync_targets,
            config=config,
            managed_documents_dir=managed_documents_dir,
            vector_store=vector_store,
            embedding_provider=embedding_provider,
            lightrag_registry=lightrag_registry,
            index_compatibility=index_compatibility,
            processing_lock=self._processing_lock_inst,
            runtime_events=runtime_events,
            graph_build_running=self.graph._graph_build_running,
            index_document_chunks_with_retry=self.index._index_document_chunks_with_retry,
            embed_chunks_with_retry=self.index._embed_chunks_with_retry,
            upsert_vectors_with_retry=self.index._upsert_vectors_with_retry,
            mark_document_needs_reindex=self.index._mark_document_needs_reindex,
            clear_document_needs_reindex=self.index._clear_document_needs_reindex,
            mark_milvus_incompatible=self.index._mark_milvus_incompatible,
            milvus_index_is_compatible=self.index._milvus_index_is_compatible,
            sync_milvus_collection_move=self.index._sync_milvus_collection_move,
            lightrag_index_is_compatible=self.graph._lightrag_index_is_compatible,
            mark_lightrag_collection_incompatible=self.graph._mark_lightrag_collection_incompatible,
            mark_lightrag_pending=self.graph._mark_lightrag_pending,
        )
        self.zotero = ZoteroService(
            source_store=source_store,
            config=config,
            secret_store=secret_store,
            vector_store=vector_store,
            lightrag_registry=lightrag_registry,
            index_compatibility=index_compatibility,
            runtime_events=runtime_events,
            current_config_value=self._current_config_value,
            observe_runtime_job=self._observe_runtime_job,
            unlink_managed_document=self.documents._unlink_managed_document,
            mark_stale_processing_documents_needs_reindex=(
                self.index.mark_stale_processing_documents_needs_reindex
            ),
        )
        self.notion = NotionService(
            source_store=source_store,
            config=config,
            runtime_events=runtime_events,
            observe_runtime_job=self._observe_runtime_job,
            persist_config_value=self._persist_config_value,
            create_collection_note=self.documents.create_collection_note,
        )
        self.backup = BackupService(
            source_store=source_store,
            sync_pipeline=sync_pipeline,
            r2_backup_manager=r2_backup_manager,
            reload_callback=reload_callback,
            notion_push_all=self.notion._notion_push_all,
        )
        self._config_inst = config
        self._lightrag_registry_inst = lightrag_registry
        self._embedding_provider_inst = embedding_provider
        self._embedding_fingerprint_inst = embedding_fingerprint
        self._index_compatibility_inst = index_compatibility
        self._vector_store_inst = vector_store
        self._secret_store_inst = secret_store
        self._llm_adapter_inst = llm_adapter
        self._runtime_events_inst = runtime_events

    # ── 跨服务共享状态同步属性（保持既有测试与 mixin 兼容）────────
    @property
    def _config(self) -> Config | None:
        return self._config_inst

    @_config.setter
    def _config(self, value: Config | None) -> None:
        self._config_inst = value
        for svc in (self.chat, self.index, self.graph, self.documents, self.zotero, self.notion):
            svc._config = value

    @property
    def _lightrag_registry(self) -> LightRAGCoreRegistry | None:
        return self._lightrag_registry_inst

    @_lightrag_registry.setter
    def _lightrag_registry(self, value: LightRAGCoreRegistry | None) -> None:
        self._lightrag_registry_inst = value
        self.graph._lightrag_registry = value
        self.zotero._lightrag_registry = value
        self.documents._lightrag_registry = value

    @property
    def _embedding_provider(self) -> EmbeddingProvider | None:
        return self._embedding_provider_inst

    @_embedding_provider.setter
    def _embedding_provider(self, value: EmbeddingProvider | None) -> None:
        self._embedding_provider_inst = value
        self.graph._embedding_provider = value
        self.index._embedding_provider = value
        self.documents._embedding_provider = value

    @property
    def _embedding_fingerprint(self) -> str | None:
        return self._embedding_fingerprint_inst

    @_embedding_fingerprint.setter
    def _embedding_fingerprint(self, value: str | None) -> None:
        self._embedding_fingerprint_inst = value
        self.graph._embedding_fingerprint = value
        self.index._embedding_fingerprint = value

    @property
    def _index_compatibility(self) -> IndexCompatibilityStore | None:
        return self._index_compatibility_inst

    @_index_compatibility.setter
    def _index_compatibility(self, value: IndexCompatibilityStore | None) -> None:
        self._index_compatibility_inst = value
        self.graph._index_compatibility = value
        self.index._index_compatibility = value
        self.zotero._index_compatibility = value
        self.documents._index_compatibility = value

    @property
    def _vector_store(self) -> VectorStore | None:
        return self._vector_store_inst

    @_vector_store.setter
    def _vector_store(self, value: VectorStore | None) -> None:
        self._vector_store_inst = value
        self.index._vector_store = value
        self.zotero._vector_store = value
        self.documents._vector_store = value

    @property
    def _secret_store(self) -> SecretStore | None:
        return self._secret_store_inst

    @_secret_store.setter
    def _secret_store(self, value: SecretStore | None) -> None:
        self._secret_store_inst = value
        self.zotero._secret_store = value

    @property
    def _llm_adapter(self) -> LLMAdapter | None:
        return self._llm_adapter_inst

    @_llm_adapter.setter
    def _llm_adapter(self, value: LLMAdapter | None) -> None:
        self._llm_adapter_inst = value
        self.chat._llm_adapter = value

    @property
    def _runtime_events(self) -> Any | None:
        return self._runtime_events_inst

    @_runtime_events.setter
    def _runtime_events(self, value: Any | None) -> None:
        self._runtime_events_inst = value
        for svc in (self.chat, self.index, self.graph, self.documents, self.zotero, self.notion):
            svc._runtime_events = value

    @property
    def _processing_lock(self) -> ProcessingLock:
        return self._processing_lock_inst

    @_processing_lock.setter
    def _processing_lock(self, value: ProcessingLock) -> None:
        self._processing_lock_inst = value
        self.documents._processing_lock = value
        self.index._processing_lock = value

    @property
    def _graph_build_jobs(self) -> dict[str, Any]:
        return self.graph._graph_build_jobs

    @_graph_build_jobs.setter
    def _graph_build_jobs(self, value: dict[str, Any]) -> None:
        self.graph._graph_build_jobs = value

    @property
    def _build_tasks(self) -> dict[str, asyncio.Task[None]]:
        return self.graph._build_tasks

    @_build_tasks.setter
    def _build_tasks(self, value: dict[str, asyncio.Task[None]]) -> None:
        self.graph._build_tasks = value

    @property
    def _build_pause_events(self) -> dict[str, asyncio.Event]:
        return self.graph._build_pause_events

    @_build_pause_events.setter
    def _build_pause_events(self, value: dict[str, asyncio.Event]) -> None:
        self.graph._build_pause_events = value

    @property
    def _milvus_build_job(self) -> Any:
        return self.index._milvus_build_job

    @_milvus_build_job.setter
    def _milvus_build_job(self, value: Any) -> None:
        self.index._milvus_build_job = value

    @property
    def _milvus_build_task(self) -> asyncio.Task[None] | None:
        return self.index._milvus_build_task

    @_milvus_build_task.setter
    def _milvus_build_task(self, value: asyncio.Task[None] | None) -> None:
        self.index._milvus_build_task = value

    @property
    def _notion_sync_job(self) -> Any:
        return self.notion._notion_sync_job

    @_notion_sync_job.setter
    def _notion_sync_job(self, value: Any) -> None:
        self.notion._notion_sync_job = value

    @property
    def _notion_sync_task(self) -> asyncio.Task[None] | None:
        return self.notion._notion_sync_task

    @_notion_sync_task.setter
    def _notion_sync_task(self, value: asyncio.Task[None] | None) -> None:
        self.notion._notion_sync_task = value

    @property
    def _notion_sync_pipeline(self) -> Any:
        return self.notion._notion_sync_pipeline

    @_notion_sync_pipeline.setter
    def _notion_sync_pipeline(self, value: Any) -> None:
        self.notion._notion_sync_pipeline = value

    @property
    def _zotero_pipeline(self) -> Any:
        return self.zotero._zotero_pipeline

    @_zotero_pipeline.setter
    def _zotero_pipeline(self, value: Any) -> None:
        self.zotero._zotero_pipeline = value

    @property
    def _zotero_sync_job(self) -> Any:
        return self.zotero._zotero_sync_job

    @_zotero_sync_job.setter
    def _zotero_sync_job(self, value: Any) -> None:
        self.zotero._zotero_sync_job = value

    @property
    def _zotero_sync_task(self) -> asyncio.Task[None] | None:
        return self.zotero._zotero_sync_task

    @_zotero_sync_task.setter
    def _zotero_sync_task(self, value: asyncio.Task[None] | None) -> None:
        self.zotero._zotero_sync_task = value

    @property
    def _last_zotero_sync(self) -> dict[str, Any] | None:
        return self.zotero._last_zotero_sync

    @_last_zotero_sync.setter
    def _last_zotero_sync(self, value: dict[str, Any] | None) -> None:
        self.zotero._last_zotero_sync = value

    @property
    def _ask_tasks(self) -> dict[str, asyncio.Task[dict[str, Any]]]:
        return self.chat._ask_tasks

    @_ask_tasks.setter
    def _ask_tasks(self, value: dict[str, asyncio.Task[dict[str, Any]]]) -> None:
        self.chat._ask_tasks = value

    @property
    def _ingest_job(self) -> Any:
        return self.documents._ingest_job

    @_ingest_job.setter
    def _ingest_job(self, value: Any) -> None:
        self.documents._ingest_job = value

    # ── 延迟装配挂载点 ──────────────────────────────────────────
    def attach_zotero_pipeline(self, pipeline: Any) -> None:
        """组合根在 api 构造后注入 ZoteroSyncPipeline（因管线回调引用 api 的索引助手）。"""
        self.zotero.attach_pipeline(pipeline)

    def attach_tool_distributor(self, distributor: Any) -> None:
        """组合根注入联网补充的 ToolDistributor（3.0.0；其内部工具按设置懒建）。"""
        self._tool_distributor = distributor

    def attach_auto_reindex_scheduler(self, scheduler: AutoReindexScheduler) -> None:
        """组合根注入 Milvus 自动重建调度器，供入队后即时唤醒。"""
        self.index.attach_auto_reindex_scheduler(scheduler)

    def attach_notion_sync_pipeline(self, pipeline: NotionSyncPipeline) -> None:
        """组合根注入 Notion 单向推送管线。"""
        self.notion.attach_pipeline(pipeline)

    async def _observe_runtime_job(
        self,
        job: Any,
        *,
        category: str,
        operation: str,
        label: str,
        active_statuses: frozenset[str] = frozenset({"running", "paused"}),
    ) -> None:
        """轮询既有任务快照，把直接字段更新转为 10%/30s 节流事件。"""
        while True:
            snapshot = job.to_dict()
            phase = str(snapshot.get("stage") or snapshot.get("phase") or "running")
            percent = int(snapshot.get("progress_percent") or snapshot.get("progress") or 0)
            self._runtime_events.progress(
                operation_id=str(snapshot.get("job_id") or job.job_id),
                category=category,
                operation=operation,
                phase=phase,
                percent=percent,
                msg=f"{label}: {snapshot.get('stage_label') or phase}",
                metadata={
                    "job_id": str(snapshot.get("job_id") or job.job_id),
                    "processed_docs": int(snapshot.get("processed_docs") or 0),
                    "total_docs": int(
                        snapshot.get("total_docs") or snapshot.get("docs_total") or 0
                    ),
                    "failed_docs": int(
                        snapshot.get("failed_docs") or snapshot.get("docs_failed") or 0
                    ),
                    "chunks": int(snapshot.get("total_chunks") or 0),
                },
            )
            if str(snapshot.get("status") or "") not in active_statuses:
                return
            await asyncio.sleep(1.0)


    async def get_effective_config(self) -> dict:
        """返回前端可展示的有效配置。"""
        if self._config is None:
            raise NotImplementedError("get_effective_config: available in v0.8.0")
        return self._config.to_public_dict()


    def _legacy_embedding_setting(self, key: str, value: Any) -> tuple[str, Any]:
        """旧 embedding.provider / model 写入 → 新的 flow.embedding.* 键（P4 前的过渡）。"""
        settings = self._require_settings()
        source = settings.get("flow.embedding.source")
        ref = ModelRef.parse(source)
        if key == "provider":
            if value == "local":
                return "flow.embedding.source", EMBEDDING_SOURCE_LOCAL
            if ref is not None:
                return "flow.embedding.source", ref.to_dict()
            raise ValueError(
                "Add a connection in “Model providers” first, then pick a model on that "
                "connection in the Embedding node."
            )
        if key == "model":
            if ref is None:
                return "flow.embedding.local_model", value
            return "flow.embedding.source", {"provider_id": ref.provider_id, "model": value}
        raise ValueError(
            "The embedding address belongs to the connection: "
            "change it in the “Model providers” node."
        )


    async def update_config_value(self, section: str, key: str, value: Any) -> dict[str, Any]:
        """旧 (section, key) 写入口（当前前端仍在用）：映射到 SettingSpec 后写入。

        可写性、校验与后果都来自设置登记表；机密只能在对应节点的密钥框里填写。
        """
        logger.info("update_config: %s.%s", section, key)
        spec = SPECS_BY_TARGET.get((section, key))
        legacy_embedding = section == "embedding" and key in _LEGACY_EMBEDDING_KEYS
        if spec is None and not legacy_embedding:
            if not any(target_section == section for target_section, _ in SPECS_BY_TARGET):
                raise ValueError(f"Section '{section}' is write-protected or read-only.")
            raise ValueError(f"runtime config key is not allowed: {section}.{key}")
        if spec is not None and spec.kind == "secret":
            raise ValueError(f"'{key}' is a secret; enter it in the key field of its node. It "
                "cannot be written through this API.")
        if section == "embedding" and key == "provider" and value not in EMBEDDING_PROVIDERS:
            raise ValueError("embedding.provider must be 'local' or 'external'.")
        if section == "vector_db" and key == "backend" and value not in {
            VECTOR_BACKEND_MILVUS,
            VECTOR_BACKEND_LEXICAL,
        }:
            raise ValueError("vector_db.backend must be 'milvus' or 'lexical'.")
        if section == "rerank" and key == "provider" and value not in {
            "auto", "cross_encoder", "remote", "noop",
        }:
            raise ValueError("rerank.provider must be 'auto', 'cross_encoder', 'remote' or 'noop'.")
        if section == "notion_sync" and key == "sync_mode" and value not in {
            "preserve",
            "strict",
        }:
            raise ValueError("notion_sync.sync_mode must be 'preserve' or 'strict'.")
        if self._settings_store is not None:
            if legacy_embedding:
                spec_key, new_value = self._legacy_embedding_setting(key, value)
            else:
                assert spec is not None
                spec_key, new_value = spec.key, value
            result = await self.update_setting(spec_key, new_value)
            return _config_update_response(result["restart_required"], result["rebuild_required"])

        # 没有 SettingsStore（极简装配 / 测试）：只更新内存 Config，并经回调落盘。
        if spec is not None:
            value = normalize_value(spec, value)
        if section == "zotero_sync" and key == "access_mode":
            await self._check_zotero_access_mode_switch(str(value))

        changed = self._current_config_value(section, key) != value
        self._persist_config_value(section, key, value)
        consequence = spec.consequence if spec is not None else CONSEQUENCE_REBUILD
        rebuild_required = changed and consequence == CONSEQUENCE_REBUILD
        restart_required = changed and consequence in (CONSEQUENCE_RESTART, CONSEQUENCE_REBUILD)
        if rebuild_required:
            await self._invalidate_embedding_indexes(
                f"Configuration changed: {section}.{key}"
            )
        if changed and section == "rerank":
            self._apply_rerank_runtime_config()
        if changed and section == "vector_db" and key == "auto_rebuild_enabled" and value:
            # 刚把自动重建打开：立刻唤醒调度器，否则积压队列要等到下一份新文档才被排空。
            self._notify_auto_reindex()

        logger.info("update_config ok: %s.%s persisted", section, key)
        return _config_update_response(restart_required, rebuild_required)


    async def restart_service(self) -> dict[str, Any]:
        """软重启服务运行时：teardown 后重新 initialize（重读持久化配置）。

        重启会拆掉并重建 Web 控制台连接，故先立即返回，再以后台任务延迟执行重启，
        让本响应得以发送给前端；前端随后轮询探活并刷新状态、清空「待重启」标记。
        """
        if self._reload_callback is None:
            return {
                "status": "unsupported",
                "message": (
                    "This environment cannot restart the service automatically; "
                    "please restart it manually."
                ),
            }

        operation_id = self._runtime_events.start(
            category="system",
            operation="service_restart",
            msg="Service soft restart queued",
        )

        async def _deferred_reload() -> None:
            await asyncio.sleep(0.4)
            try:
                await self._reload_callback()
                self._runtime_events.finish(
                    operation_id=operation_id,
                    category="system",
                    operation="service_restart",
                    msg="Service soft restart finished",
                )
            except Exception as exc:  # noqa: BLE001 - 后台任务需吞掉异常并记录
                logger.error("service soft restart failed: %s", exc, exc_info=True)
                self._runtime_events.fail(
                    operation_id=operation_id,
                    category="system",
                    operation="service_restart",
                    msg="Service soft restart failed",
                    error=exc,
                )

        # 持引用防 GC 提前回收 fire-and-forget 任务；done 后自释放。
        self._deferred_reload_task = asyncio.create_task(_deferred_reload())
        self._deferred_reload_task.add_done_callback(
            lambda _t: setattr(self, "_deferred_reload_task", None)
        )
        logger.info("service soft restart scheduled")
        return {
            "status": "restarting",
            "message": "The service is restarting and will reconnect automatically.",
        }


    def get_system_info(self) -> dict:
        """返回后端运行环境基础信息，供调试面板使用。"""
        import sys

        data_dir = (
            self._managed_documents_dir.parent if self._managed_documents_dir else Path("data")
        )
        source_cfg = self._config.get_source_store_config() if self._config else None
        db_file = source_cfg.db_filename if source_cfg else "knowledge_repository.db"
        return {
            "cwd": str(Path.cwd()),
            "data_dir": str(data_dir.resolve()),
            "db_file": db_file,
            "docs_dir": str((data_dir / "library").resolve()),
            "python_version": sys.version.split()[0],
            "platform": sys.platform,
        }


    def _persist_config_value(self, section: str, key: str, value: object) -> None:
        if self._config is not None:
            self._config.set_value(section, key, value)
        if self._config_persist is not None:
            self._config_persist(section, key, value)


    def _apply_rerank_runtime_config(self) -> None:
        if self._config is None:
            return
        from engine.search.reranker import build_reranker

        rerank_cfg = self._config.get_rerank_config()
        reranker = build_reranker(
            provider=rerank_cfg.provider,
            model=rerank_cfg.model,
            device=rerank_cfg.device,
            batch_size=rerank_cfg.batch_size,
            max_candidates=rerank_cfg.max_candidates,
            base_url=rerank_cfg.base_url,
            api_key=rerank_cfg.api_key,
        )
        # 同一实例同时供 default 研究路径与 deep_thinking 使用，热切换后两处都指向新实例。
        self._reranker = reranker
        if self._deep_thinking_orchestrator is not None:
            self._deep_thinking_orchestrator.update_reranker(reranker)
        if self._enhanced_recall_orchestrator is not None:
            self._enhanced_recall_orchestrator.update_reranker(reranker)
        if self._agent_evidence_orchestrator is not None:
            self._agent_evidence_orchestrator.update_reranker(reranker)
        logger.info(
            "reranker hot-swapped: provider=%s model=%s",
            rerank_cfg.provider,
            rerank_cfg.model,
        )


    def _current_config_value(self, section: str, key: str) -> object | None:
        if self._config is None:
            return None
        getters = {
            "vector_db": self._config.get_vector_db_config,
            "embedding": self._config.get_embedding_config,
            "ask": self._config.get_ask_agent_config,
            "rerank": self._config.get_rerank_config,
            "enhanced_recall": self._config.get_enhanced_recall_config,
            "graph": self._config.get_graph_config,
            "r2_sync": self._config.get_r2_sync_config,
            "notion_sync": self._config.get_notion_sync_config,
            "source_store": self._config.get_source_store_config,
            # 缺 getter 会让 update_config_value 的 changed 恒判 True：同值重存也误报
            # restart/rebuild，REBUILD 键还会误触发嵌入索引失效。可写 section 必须齐全。
            "zotero_sync": self._config.get_zotero_sync_config,
            "deep_thinking": self._config.get_deep_thinking_config,
        }
        getter = getters.get(section)
        return getattr(getter(), key, None) if getter else None


    # ── backup 领域服务委派 ────────────────────────────────

    async def sync_documents(self, *args: Any, **kwargs: Any) -> Any:
        return await self.backup.sync_documents(*args, **kwargs)

    async def get_sync_status(self, *args: Any, **kwargs: Any) -> Any:
        return await self.backup.get_sync_status(*args, **kwargs)

    async def backup_now(self, *args: Any, **kwargs: Any) -> Any:
        return await self.backup.backup_now(*args, **kwargs)

    async def restore_from_backup(self, *args: Any, **kwargs: Any) -> Any:
        return await self.backup.restore_from_backup(*args, **kwargs)

    async def get_r2_status(self, *args: Any, **kwargs: Any) -> Any:
        return await self.backup.get_r2_status(*args, **kwargs)

    def get_r2_job(self, *args: Any, **kwargs: Any) -> Any:
        return self.backup.get_r2_job(*args, **kwargs)

    # ── notion 领域服务委派 ────────────────────────────────

    async def _notion_push_all(self, *args: Any, **kwargs: Any) -> Any:
        return await self.notion._notion_push_all(*args, **kwargs)

    async def sync_notion_push(self, *args: Any, **kwargs: Any) -> Any:
        return await self.notion.sync_notion_push(*args, **kwargs)

    async def _run_notion_push(self, *args: Any, **kwargs: Any) -> Any:
        return await self.notion._run_notion_push(*args, **kwargs)

    def get_active_notion_sync_job(self, *args: Any, **kwargs: Any) -> Any:
        return self.notion.get_active_notion_sync_job(*args, **kwargs)

    async def initialize_notion_database(self, *args: Any, **kwargs: Any) -> Any:
        return await self.notion.initialize_notion_database(*args, **kwargs)

    async def push_note_to_notion(self, *args: Any, **kwargs: Any) -> Any:
        return await self.notion.push_note_to_notion(*args, **kwargs)

    async def _push_note_keep_local(self, *args: Any, **kwargs: Any) -> Any:
        return await self.notion._push_note_keep_local(*args, **kwargs)

    async def _push_note_outbox(self, *args: Any, **kwargs: Any) -> Any:
        return await self.notion._push_note_outbox(*args, **kwargs)

    async def get_notion_push_status(self, *args: Any, **kwargs: Any) -> Any:
        return await self.notion.get_notion_push_status(*args, **kwargs)

    # ── zotero 领域服务委派 ────────────────────────────────

    async def get_zotero_config(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero.get_zotero_config(*args, **kwargs)

    async def probe_zotero_local(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero.probe_zotero_local(*args, **kwargs)

    async def save_zotero_server_key(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero.save_zotero_server_key(*args, **kwargs)

    def _arm_zotero_account_change(self, *args: Any, **kwargs: Any) -> Any:
        return self.zotero._arm_zotero_account_change(*args, **kwargs)

    async def resolve_zotero_account_change(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero.resolve_zotero_account_change(*args, **kwargs)

    async def _preflight_zotero_snapshot(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero._preflight_zotero_snapshot(*args, **kwargs)

    async def _reset_local_zotero_mirror(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero._reset_local_zotero_mirror(*args, **kwargs)

    async def detect_zotero_duplicate_documents(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero.detect_zotero_duplicate_documents(*args, **kwargs)

    async def preview_zotero_account_merge(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero.preview_zotero_account_merge(*args, **kwargs)

    async def confirm_zotero_account_merge(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero.confirm_zotero_account_merge(*args, **kwargs)

    async def _delete_zotero_duplicate_document(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero._delete_zotero_duplicate_document(*args, **kwargs)

    async def delete_zotero_server_key(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero.delete_zotero_server_key(*args, **kwargs)

    def _zotero_server_key(self, *args: Any, **kwargs: Any) -> Any:
        return self.zotero._zotero_server_key(*args, **kwargs)

    async def sync_zotero_pull(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero.sync_zotero_pull(*args, **kwargs)

    async def _run_zotero_pull(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero._run_zotero_pull(*args, **kwargs)

    def get_active_zotero_sync_job(self, *args: Any, **kwargs: Any) -> Any:
        return self.zotero.get_active_zotero_sync_job(*args, **kwargs)

    async def get_zotero_sync_status(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero.get_zotero_sync_status(*args, **kwargs)

    async def _check_zotero_access_mode_switch(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero._check_zotero_access_mode_switch(*args, **kwargs)

    # ── graph 领域服务委派 ────────────────────────────────

    async def get_lightrag_readiness(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.get_lightrag_readiness(*args, **kwargs)

    async def estimate_graph_build(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.estimate_graph_build(*args, **kwargs)

    async def _preflight_lightrag_build_ready(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph._preflight_lightrag_build_ready(*args, **kwargs)

    async def build_graph(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.build_graph(*args, **kwargs)

    async def build_graph_with_codex(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.build_graph_with_codex(*args, **kwargs)

    async def get_next_codex_graph_task(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.get_next_codex_graph_task(*args, **kwargs)

    async def submit_codex_graph_task(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.submit_codex_graph_task(*args, **kwargs)

    async def retry_codex_graph_task(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.retry_codex_graph_task(*args, **kwargs)

    async def _ensure_codex_graph_job(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph._ensure_codex_graph_job(*args, **kwargs)

    async def _sync_codex_graph_job(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph._sync_codex_graph_job(*args, **kwargs)

    async def cancel_build_tasks(self) -> None:
        """取消图谱、Milvus 构建与识图任务并等待收尾；调用方先停止创建任务的调度器。"""
        await self.shutdown_vision()
        await self.index.cancel_milvus_build_task()
        await self.graph.cancel_build_tasks()

    async def cancel_build_job(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.cancel_build_job(*args, **kwargs)

    async def get_graph_build_job(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.get_graph_build_job(*args, **kwargs)

    async def get_active_build_job(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.get_active_build_job(*args, **kwargs)

    async def get_build_job_history(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.get_build_job_history(*args, **kwargs)

    async def pause_build_job(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.pause_build_job(*args, **kwargs)

    async def resume_build_job(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.resume_build_job(*args, **kwargs)

    async def restore_paused_build_job(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.restore_paused_build_job(*args, **kwargs)

    def _build_job_db_snapshot(self, *args: Any, **kwargs: Any) -> Any:
        return self.graph._build_job_db_snapshot(*args, **kwargs)

    def _build_job_from_snapshot(self, *args: Any, **kwargs: Any) -> Any:
        return self.graph._build_job_from_snapshot(*args, **kwargs)

    def _refresh_build_progress(self, *args: Any, **kwargs: Any) -> Any:
        return self.graph._refresh_build_progress(*args, **kwargs)

    async def _enter_build_paused(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph._enter_build_paused(*args, **kwargs)

    async def _build_pause_gate(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph._build_pause_gate(*args, **kwargs)

    async def _run_lightrag_build_job(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph._run_lightrag_build_job(*args, **kwargs)

    async def _lightrag_text_for_doc(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph._lightrag_text_for_doc(*args, **kwargs)

    async def _lightrag_docs_for_build(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph._lightrag_docs_for_build(*args, **kwargs)

    async def _resolve_collection(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph._resolve_collection(*args, **kwargs)

    async def get_graph_stats(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.get_graph_stats(*args, **kwargs)

    def _graph_build_running(self, *args: Any, **kwargs: Any) -> Any:
        return self.graph._graph_build_running(*args, **kwargs)

    def _lightrag_index_is_compatible(self, *args: Any, **kwargs: Any) -> Any:
        return self.graph._lightrag_index_is_compatible(*args, **kwargs)

    def _mark_lightrag_collection_incompatible(self, *args: Any, **kwargs: Any) -> Any:
        return self.graph._mark_lightrag_collection_incompatible(*args, **kwargs)

    async def _mark_lightrag_pending(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph._mark_lightrag_pending(*args, **kwargs)

    async def _lightrag_cleanup(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph._lightrag_cleanup(*args, **kwargs)

    async def get_lightrag_index_status(self, *args: Any, **kwargs: Any) -> Any:
        return await self.graph.get_lightrag_index_status(*args, **kwargs)

    # ── chat 领域服务委派 ────────────────────────────────

    async def get_chat_history(self, *args: Any, **kwargs: Any) -> Any:
        return await self.chat.get_chat_history(*args, **kwargs)

    async def set_chat_message_locked(self, *args: Any, **kwargs: Any) -> Any:
        return await self.chat.set_chat_message_locked(*args, **kwargs)

    async def clear_chat_history(self, *args: Any, **kwargs: Any) -> Any:
        return await self.chat.clear_chat_history(*args, **kwargs)

    def _track_ask_task(self, *args: Any, **kwargs: Any) -> Any:
        return self.chat._track_ask_task(*args, **kwargs)

    async def cancel_ask(self, *args: Any, **kwargs: Any) -> Any:
        return await self.chat.cancel_ask(*args, **kwargs)

    async def get_console_scope_state(self, *args: Any, **kwargs: Any) -> Any:
        return await self.chat.get_console_scope_state(*args, **kwargs)

    async def upsert_console_scope_state(self, *args: Any, **kwargs: Any) -> Any:
        return await self.chat.upsert_console_scope_state(*args, **kwargs)

    def _ask_task_timeout_seconds(self, *args: Any, **kwargs: Any) -> Any:
        return self.chat._ask_task_timeout_seconds(*args, **kwargs)

    def _on_late_ask_result(self, *args: Any, **kwargs: Any) -> Any:
        return self.chat._on_late_ask_result(*args, **kwargs)

    async def _standalone_question(self, *args: Any, **kwargs: Any) -> Any:
        return await self.chat._standalone_question(*args, **kwargs)

    def get_ask_progress(self, *args: Any, **kwargs: Any) -> Any:
        return self.chat.get_ask_progress(*args, **kwargs)

    async def retrieve_agent_evidence(self, *args: Any, **kwargs: Any) -> Any:
        return await self.chat.retrieve_agent_evidence(*args, **kwargs)

    # ── index 领域服务委派 ────────────────────────────────

    async def list_kb_collections(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index.list_kb_collections(*args, **kwargs)

    async def search_kb(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index.search_kb(*args, **kwargs)

    async def get_chunk_context(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index.get_chunk_context(*args, **kwargs)

    async def rebuild_vector_store(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index.rebuild_vector_store(*args, **kwargs)

    async def rebuild_index_pending(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index.rebuild_index_pending(*args, **kwargs)

    async def get_pending_reindex_count(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index.get_pending_reindex_count(*args, **kwargs)

    async def mark_stale_processing_documents_needs_reindex(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index.mark_stale_processing_documents_needs_reindex(*args, **kwargs)

    async def start_milvus_rebuild(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index.start_milvus_rebuild(*args, **kwargs)

    async def run_milvus_rebuild_to_completion(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index.run_milvus_rebuild_to_completion(*args, **kwargs)

    def _record_milvus_progress(self, *args: Any, **kwargs: Any) -> Any:
        return self.index._record_milvus_progress(*args, **kwargs)

    async def _run_milvus_rebuild(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._run_milvus_rebuild(*args, **kwargs)

    def get_active_milvus_build_job(self, *args: Any, **kwargs: Any) -> Any:
        return self.index.get_active_milvus_build_job(*args, **kwargs)

    def list_local_embedding_models(self, *args: Any, **kwargs: Any) -> Any:
        return self.index.list_local_embedding_models(*args, **kwargs)

    def delete_local_embedding_model(self, *args: Any, **kwargs: Any) -> Any:
        return self.index.delete_local_embedding_model(*args, **kwargs)

    def _milvus_index_is_compatible(self, *args: Any, **kwargs: Any) -> Any:
        return self.index._milvus_index_is_compatible(*args, **kwargs)

    async def _milvus_retrieval_fallback_reason(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._milvus_retrieval_fallback_reason(*args, **kwargs)

    def _mark_milvus_incompatible(self, *args: Any, **kwargs: Any) -> Any:
        return self.index._mark_milvus_incompatible(*args, **kwargs)

    async def _mark_document_needs_reindex(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._mark_document_needs_reindex(*args, **kwargs)

    def _notify_auto_reindex(self, *args: Any, **kwargs: Any) -> Any:
        return self.index._notify_auto_reindex(*args, **kwargs)

    async def _clear_document_needs_reindex(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._clear_document_needs_reindex(*args, **kwargs)

    async def _run_milvus_data_cleaning(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._run_milvus_data_cleaning(*args, **kwargs)

    async def _ensure_document_chunks_current(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._ensure_document_chunks_current(*args, **kwargs)

    async def _index_document_chunks_with_retry(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._index_document_chunks_with_retry(*args, **kwargs)

    async def _run_milvus_op_with_retry(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._run_milvus_op_with_retry(*args, **kwargs)

    async def _embed_chunks_with_retry(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._embed_chunks_with_retry(*args, **kwargs)

    async def _upsert_vectors_with_retry(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._upsert_vectors_with_retry(*args, **kwargs)

    async def _upsert_milvus_chunks_with_retry(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._upsert_milvus_chunks_with_retry(*args, **kwargs)

    async def _index_document(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._index_document(*args, **kwargs)

    async def _remove_document_index(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._remove_document_index(*args, **kwargs)

    async def _sync_milvus_collection_move(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._sync_milvus_collection_move(*args, **kwargs)

    async def _invalidate_embedding_indexes(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index._invalidate_embedding_indexes(*args, **kwargs)

    async def test_embedding_connection(self, *args: Any, **kwargs: Any) -> Any:
        return await self.index.test_embedding_connection(*args, **kwargs)

    # ── documents 领域服务委派 ────────────────────────────────

    async def list_collections(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.list_collections(*args, **kwargs)

    async def search_exact_mentions(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.search_exact_mentions(*args, **kwargs)

    async def create_collection(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.create_collection(*args, **kwargs)

    def default_collection_name(self, *args: Any, **kwargs: Any) -> Any:
        return self.documents.default_collection_name(*args, **kwargs)

    async def _ensure_default_collection(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents._ensure_default_collection(*args, **kwargs)

    def _assert_not_default_collection(self, *args: Any, **kwargs: Any) -> Any:
        return self.documents._assert_not_default_collection(*args, **kwargs)

    async def delete_collection(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.delete_collection(*args, **kwargs)

    async def _delete_collection_into_default(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents._delete_collection_into_default(*args, **kwargs)

    async def _assert_name_unique_under_parent(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents._assert_name_unique_under_parent(*args, **kwargs)

    async def _assert_local_editable(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents._assert_local_editable(*args, **kwargs)

    async def create_subcollection(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.create_subcollection(*args, **kwargs)

    async def rename_collection(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.rename_collection(*args, **kwargs)

    async def _cascade_collection_rename(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents._cascade_collection_rename(*args, **kwargs)

    async def repair_renamed_collections(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.repair_renamed_collections(*args, **kwargs)

    async def merge_legacy_uncategorized(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.merge_legacy_uncategorized(*args, **kwargs)

    async def move_collection(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.move_collection(*args, **kwargs)

    async def delete_collection_by_key(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.delete_collection_by_key(*args, **kwargs)

    async def list_documents(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.list_documents(*args, **kwargs)

    async def list_documents_by_collection_key(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.list_documents_by_collection_key(*args, **kwargs)

    async def list_scope_documents(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.list_scope_documents(*args, **kwargs)

    async def collection_doc_counts(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.collection_doc_counts(*args, **kwargs)

    async def library_summary(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.library_summary(*args, **kwargs)

    async def get_document(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.get_document(*args, **kwargs)

    async def list_document_chunks(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.list_document_chunks(*args, **kwargs)

    async def get_document_markdown_content(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.get_document_markdown_content(*args, **kwargs)

    async def get_document_footnotes(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.get_document_footnotes(*args, **kwargs)

    async def _load_fulltext_document(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents._load_fulltext_document(*args, **kwargs)

    def _require_fulltext_confirmation(self, *args: Any, **kwargs: Any) -> Any:
        return self.documents._require_fulltext_confirmation(*args, **kwargs)

    async def get_document_markdown_page(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.get_document_markdown_page(*args, **kwargs)

    async def list_document_annotations(self, *args: Any, **kwargs: Any) -> Any:
        return await self.zotero.list_document_annotations(*args, **kwargs)

    async def list_document_notes(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.list_document_notes(*args, **kwargs)

    async def create_document_note(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.create_document_note(*args, **kwargs)

    async def list_collection_notes(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.list_collection_notes(*args, **kwargs)

    async def create_collection_note(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.create_collection_note(*args, **kwargs)

    def _resolve_document_artifact_path(self, *args: Any, **kwargs: Any) -> Any:
        return self.documents._resolve_document_artifact_path(*args, **kwargs)

    async def document_biblio_meta(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.document_biblio_meta(*args, **kwargs)

    async def _build_document_source_entry(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents._build_document_source_entry(*args, **kwargs)

    async def _build_source_entry(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents._build_source_entry(*args, **kwargs)

    async def count_document_chunks(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.count_document_chunks(*args, **kwargs)

    async def register_document(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.register_document(*args, **kwargs)

    async def _index_uploaded_document(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents._index_uploaded_document(*args, **kwargs)

    async def _commit_uploaded_document_vectors(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents._commit_uploaded_document_vectors(*args, **kwargs)

    async def _register_document_without_ingest(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents._register_document_without_ingest(*args, **kwargs)

    async def classify_document(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.classify_document(*args, **kwargs)

    async def update_document_meta(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.update_document_meta(*args, **kwargs)

    async def delete_document(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.delete_document(*args, **kwargs)

    async def reextract_document(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.reextract_document(*args, **kwargs)

    def _doc_needs_pdf_reextract(self, *args: Any, **kwargs: Any) -> Any:
        return self.documents._doc_needs_pdf_reextract(*args, **kwargs)

    async def reprocess_documents_with_stale_cleaning(self, *args: Any, **kwargs: Any) -> Any:
        return await self.documents.reprocess_documents_with_stale_cleaning(*args, **kwargs)

    def get_active_ingest_job(self, *args: Any, **kwargs: Any) -> Any:
        return self.documents.get_active_ingest_job(*args, **kwargs)

    def _unlink_managed_document(self, *args: Any, **kwargs: Any) -> Any:
        return self.documents._unlink_managed_document(*args, **kwargs)


__all__ = [
    "ACTIVE_BUILD_STATUSES",
    "AskCancelledError",
    "AskTaskTimeoutError",
    "CODEX_GRAPH_TASK_FINAL",
    "CODEX_GRAPH_TASK_RETRYABLE",
    "FullTextConfirmationRequiredError",
    "FullTextDocumentUnavailableError",
    "FullTextGenerationFailedError",
    "GraphMixedQueryError",
    "HighPrecisionQueryError",
    "KnowledgeRepositoryApi",
    "LIGHTRAG_BUILD_CIRCUIT_BREAKER_THRESHOLD",
    "LIGHTRAG_PREFLIGHT_PROBE_TIMEOUT_SECONDS",
    "LightRAGNotReadyError",
    "MILVUS_INDEX_MAX_ATTEMPTS",
    "MILVUS_INDEX_RETRY_DELAYS",
    "NOTION_SYNC_TERMINAL_VISIBLE_SECONDS",
    "ReadOnlyError",
    "SYSTEM_COLLECTION_UNCATEGORIZED",
    "TERMINAL_BUILD_STATUSES",
    "ZOTERO_SERVER_KEY_SECRET",
    "ZOTERO_SYNC_TERMINAL_VISIBLE_SECONDS",
]
