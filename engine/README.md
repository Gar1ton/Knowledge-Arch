# engine/ — Knowledge Arch 业务引擎

本目录承载项目的**全部核心业务逻辑**，与进程生命周期及 HTTP 传输完全解耦（运行壳在 `server/`，桌面壳在 `desktop/`）。
所有子包构成严格无环 DAG，由 `tests/backend/test_architecture_dag.py` 强制守护。

## 目录地图

| 路径 | 职责 |
|------|------|
| `app_initializer.py` | **组合根**：`AppInitializer` 分 8 个阶段装配子系统并反序 teardown。 |
| `api.py` | **业务门面**：`KnowledgeRepositoryApi` 聚合 7 个领域服务与少量轻量 mixin；`server/routes/` 统一委派于此。 |
| `domain/` | 纯标准库数据模型、领域错误（`errors.py`）、提供商与工具规格常量（零外部依赖）。 |
| `common/` | 横切工具（文件锁、安全路径、时间工具、运行时探针、口令盒、Agent Skill 生成；零业务依赖）。 |
| `settings/` | `SettingSpec` 唯一登记表、`SettingsStore`、加密机密库、`Config` 实时视图（`view.py`）与旧键翻译。 |
| `storage/` | 持久化抽象（`base.py`）、SQLite/Memory 分表仓储、迁移执行器、Milvus Lite 向量库与嵌入缓存。 |
| `extras/` | `uv` 按需安装可选组件（本地模型 / LightRAG / R2）到数据目录 `extras/<pack>/`。 |
| `llm/` | 模型供应商注册表、`ModelRouter`、OpenAI/Anthropic 聊天客户端、嵌入客户端、JSON 契约与 Provider API。 |
| `documents/` | PDF/Markdown 抽取、阅读顺序/连字/脚注清洗、分块、产物溯源与 `DocumentService`。 |
| `search/` | 词法 FTS5 + 向量 + 结构锚点混合召回、本地/远程重排与 `IndexService`。 |
| `papers/` | 外部学术文献检索（Crossref / arXiv / OpenAlex / Semantic Scholar 等）、PDF 解析与自动入库。 |
| `answers/` | 默认 / 增强 / 深度思考 / 全文 / 图谱问答流水线、引文格式、证据会话与 `ChatService`。 |
| `graph/` | LightRAG 知识图谱封装、独立图谱存储门面（`store.py`）与 `GraphService`。 |
| `zotero/` | Zotero Web API 读写客户端、拉取同步、双向认领、本地文件推送与 `ZoteroService`。 |
| `notion/` | Notion REST API 客户端、单向同步与正文保护、独立存储门面（`store.py`）与 `NotionService`。 |
| `backup/` | Cloudflare R2 备份恢复、`.kaarch` 打包导入/合并、配额管理与 `BackupService`。 |
| `figures/` | PDF 图表定位、视觉模型描述生成与 Vision API。 |
| `capabilities/` | 只读系统能力与数据流各环节就绪度快照。 |
| `legacy_import/` | 旧版插件数据一次性迁移导入器（唯一允许引用旧宿主框架名的目录）。 |

详细架构规范见 developer 分支的 [`ARCHITECTURE.md`](https://github.com/Gar1ton/Knowledge-Arch/blob/developer/ARCHITECTURE.md)。
