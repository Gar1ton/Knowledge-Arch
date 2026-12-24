# ARCHITECTURE — 架构与边界说明

> 本文件只写**代码里看不出来的规则、决策与边界**：目录划分、依赖方向、装配与持久化约定，以及已安装用户不可破坏的兼容契约。
> 依赖方向、规模预算、路由契约与文案对齐由 CI 守卫测试硬校验：`test_architecture_dag.py`、`test_architecture_budgets.py`、`test_route_contracts.py`、`test_settings_i18n.py`。

---

## 1. 顶层布局

```
desktop/      Tauri 2 桌面壳（窗口、托盘、单实例、sidecar 启停、卸载清理）
frontend/     Next.js 静态导出界面（out/ 由桌面壳加载）
server/       进程薄壳 + aiohttp HTTP 路由（python -I -m server serve）
engine/       全部业务引擎（框架无关，按业务能力分 16 个子包）
migrations/   SQLite 编号迁移脚本（001_*.sql .. 030_*.sql，按文件名记账）
```

---

## 2. `engine/` 业务能力分包与无环 DAG

`engine/` 根目录只保留三个装配/门面文件：
- `engine/__init__.py`
- `engine/app_initializer.py` — **组合根（Composition Root）**，`AppInitializer.initialize()` 按 8 个阶段顺序构造子系统并用 `AsyncExitStack` 反序释放；
- `engine/api.py` — **薄业务门面**，`KnowledgeRepositoryApi` 聚合 7 个独立领域服务与少量轻量 mixin，不含 HTTP 概念。

16 个子包按严格无环 DAG 分层（0 运行期环、0 `TYPE_CHECKING` 环）：

```
server/ (进程薄壳 + HTTP routes/*.py)
  │  仅依赖 engine/api.py 与 engine/app_initializer.py
  ▼
engine/api.py · engine/app_initializer.py
  │
  ├─ Layer 6: capabilities           （只读系统能力与环节诊断快照）
  ├─ Layer 5: answers                （问答编排、深度思考、引文与 ChatService）
  ├─ Layer 4: graph · papers         （LightRAG 知识图谱 / 外部文献检索与入库）
  ├─ Layer 3: search · zotero · figures · backup
  │                                  （混合召回与重排 / Zotero 同步与推送 / 图表识别 / R2 备份与 .kaarch 打包）
  ├─ Layer 2: llm · documents · notion
  │                                  （模型路由与提供商 / PDF 抽取清洗分块 / Notion REST 同步）
  ├─ Layer 1: settings · storage · extras
  │                                  （SettingSpec + SettingsStore + 实时 Config 视图 / SQLite+Memory+Milvus 仓储 / uv 可选组件）
  └─ Layer 0: domain · common        （domain: 纯标准库数据模型/错误/常量，零外部依赖；common: 横切工具，零业务依赖）
```

**硬规则（CI 守卫）：**
1. `engine/*` 任意两个子包之间不得形成运行期或 `TYPE_CHECKING` 循环依赖；
2. `engine/domain/` 只允许 Python 标准库与包内导入；
3. `engine/common/` 不可反向依赖业务子包（最多仅允许 `engine.domain`）；
4. `engine/` 永不导入 `server/`；
5. `engine/` 根目录不得堆积业务模块（仅 `__init__.py`、`api.py`、`app_initializer.py`）；
6. `server/routes/*.py` 不得绕过 `engine/api.py` 直接导入业务子包内部实现（仅允许 `engine.api`、`engine.domain.*`、`engine.common.*` 与显式白名单）；
7. `engine/api.py` 禁止新增私有 `_...` 透传方法，存量大文件与路由函数受 `test_architecture_budgets.py` 棘轮天花板保护（只许降、不许涨）。

---

## 3. 核心架构模式

### 3.1 薄壳与路由分组（`server/`）
- `server/__main__.py`、`lifecycle.py`、`paths.py`、`allocator.py`、`bytecode_cache.py` 只管进程生命周期、数据目录锁、父进程监听、`KA_READY port=N` 协议与退出清理。
- `server/app.py` 装配中间件（固定顺序：`CORS → observability → error → auth`）与 12 组 `server/routes/*.py` 路由模块；路由只做参数解析、委派给 `engine.api`、序列化响应，**不写业务逻辑**。
- `GET /api/documents/{doc_id}` 为 catch-all 动态路由，必须保持在同类静态子路由之后注册。

### 3.2 独立领域服务（Service-First）
7 个核心垂直领域各自拥有独立 `*Service` 类，由组合根显式注入依赖并挂在 `KnowledgeRepositoryApi` 上：
- `DocumentService`（`engine/documents/service.py`）
- `IndexService`（`engine/search/index_service.py`）
- `GraphService`（`engine/graph/service.py`）
- `ZoteroService`（`engine/zotero/service.py`）
- `NotionService`（`engine/notion/service.py`）
- `BackupService`（`engine/backup/service.py`）
- `ChatService`（`engine/answers/chat_service.py`）

### 3.3 实时类型化配置视图（`engine/settings/`）
- 所有配置项唯一登记在 `engine/settings/spec.py`（`SPECS`），通过 `SettingsStore`（`settings.json` + 加密机密库）持久化。
- `Config.from_settings(store)` / `store.as_config()`（`engine/settings/view.py`）是直读 `SettingsStore` 的**实时视图**：修改设置后立即生效，不再存在字典快照拷贝或手动刷新桥。

### 3.4 分表仓储与接口对换（`engine/storage/`）
- `engine/storage/base.py` 定义持久化 ABC 契约，`sqlite.py` / `memory.py` 分别承载文档主表核心实现，并按表组拆出 `graph_*`、`notion_*`、`chat_notes_*`、`zotero_*`；
- `engine/graph/store.py` 与 `engine/notion/store.py` 对外暴露各自领域的独立 Store 门面，便于领域内单独演进或裁剪。

---

## 4. 不可破坏的兼容契约（已安装用户红线）

修改涉及下列任意项时，必须保证已有用户**无感升级（无需重新导入、无需手工迁移）**：

1. **进程与协议**：桌面壳启动 `python -I -m server serve`、`KA_TOKEN` 环境变量、`KA_READY port=N` stdout 协议、多实例退出码 `3`、`.ka_server.lock` 与 `ka_server.log` 文件名。
2. **数据目录与卸载清单**：数据目录内 24 个固定文件/子目录名与 `desktop/src-tauri/src/wipe.rs`、`desktop/src-tauri/windows/hooks.nsh` 严格对应。
3. **迁移文件名**：`migrations/NNN_*.sql` 按文件名记账，已发布的迁移文件绝不重命名或篡改历史编号。
4. **配置与机密**：`settings.json` 的键名语义、系统钥匙串 / `master.key` Fernet 加密格式。
5. **备份与索引指纹**：R2 备份前缀格式、`.kaarch` 归档格式、Embedding 指纹计算规则与 `PROCESSING_VERSION` 升级触发语义。
6. **HTTP 接口**：前端与 `.agents/skills/operate-knowledge-arch/` 依赖的全部 `/api/*` 路径、方法与响应结构。

---

## 5. 新增能力的唯一标准落位表

| 变更类型 | 唯一落位路径（禁止顺手塞进既有大文件） | 对应硬守卫 |
|----------|----------------------------------------|------------|
| **新后端业务能力** | 归入已有 `engine/<cap>/` 或新建子包 → 业务写入 `service.py`（构造器注入）→ `engine/app_initializer.py` 装配 → `engine/api.py` 仅加 ≤3 行公开委派 → `server/routes/<group>.py` 只做参数校验与响应翻译（≤45 行/handler） | `test_architecture_dag.py`<br>`test_architecture_budgets.py` |
| **新配置项** | 唯一源 `engine/settings/schema.py`（`SPECS`）→ `Config.from_settings()` 自动生效 → `frontend/lib/i18nDesktop.ts` 补 `set_*` 中英文标签（界面按 schema 自动渲染） | `test_settings_i18n.py` |
| **新前端面板 / API** | 面板独立建目录 `frontend/components/panels/<feature>/`（不往 `ChatPanel.tsx` / `PdfViewer.tsx` 堆状态）；**冻结 `frontend/lib/api.ts`**，新接口一律按域建 `frontend/lib/<domain>Api.ts` | `test_architecture_budgets.py`<br>`test_route_contracts.py` |
| **新外部工具 / Agent 能力** | `engine/papers/tools/` 注册 + `server/routes/agent.py` `AGENT_ROUTES` 显式登记 + 同步 `.agents/skills/operate-knowledge-arch/` | `test_route_contracts.py` |

落地顺序：选包定契约 → 写服务与单测 → 接组合根/门面/路由 → 跑全部守卫与 `ruff`/`mypy`/前端 build → 按 `CLAUDE.md` 更新 `TODO.md` 与 `CHANGELOG.md`。
