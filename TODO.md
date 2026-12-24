# TODO

> 历史记录：插件时代（v0.x–v1.2.0）见首个提交 `git show 89b251a:TODO.md`；独立桌面版 v2.0.0–v3.1.0（P0–P56）归档于 `docs/TODO_ARCHIVE.md`。

## 当前工作

- [x] P59 · 修复模型 API 端点无响应导致应用无法启动：新增 `engine/search/embedding/probe.py` 将启动期 Embedding 探针与本地 180s 加载超时解耦（外部端点 10s 短超时并取消挂起请求、本地启动阻塞上限 30s 且保留后台下载），在 `/api/capabilities` 与前端数据流页/顶栏透出降级原因与重试入口（120+155 项测试、4 组架构守卫、ruff/mypy、前端 lint/tsc/build 全绿）。

- [x] P58 · 移除 `legacy_import` 与 pre-2.0.0 兼容 + 全仓死代码清理 + 防退化架构守卫（用户 12-24 批准）。
  - [x] 批次 1：移除 `engine/legacy_import/`、`engine/settings/legacy_keys.py`、`runtime_config.json` / `portable_config.json` 兼容、简化欢迎页为 `language → assistant`、收紧 `test_no_legacy_host_references.py` 与文档（保留 `wipe.rs`/`hooks.nsh` 的 `.legacy_import` 清理条目）。
  - [x] 批次 2：全仓死代码清理（`engine/api.py` 50 个私有透传与 2 个零引用属性、`text_chunks.py` 聊天分页、`GraphService._is_milvus_build_running` 与 4 个死常量、`i18n.ts` 380 孤立键与 `i18nDesktop.ts` 孤立键、14 个全局死 CSS 类、前端死类型与 16 处多余 `export`）。
  - [x] 批次 3：落地防退化架构守卫（扩充 `test_architecture_dag.py` / `test_settings_i18n.py`，新增 `test_architecture_budgets.py` / `test_route_contracts.py` 与 `tools/dead_code_check.py`，更新 `ARCHITECTURE.md` / `CONVENTIONS.md` / `CLAUDE.md`；全量 1,856 passed，ruff/mypy/前端 lint+tsc+build 全绿）。

- [x] P57 · 整体架构重组（用户 12-24 批准）。顶层规范为 `desktop / frontend / server / engine / migrations`；`engine/` 按业务能力分目录并消除全部目录环；引入独立领域服务（3A）、按表拆分仓储并独立 Notion/Graph 仓储（3C-2）、移除 `SettingsStore → Config` 双层字典桥（3B）；前端定向拆 `ChatPanel.tsx` 与 `tokens.css`；精简文档并增加依赖方向守卫测试。
  - [x] 批次 0a：P50 流程去重（`evidence_session` / `agent_evidence` / `deep_thinking_*` / `enhanced_recall_orchestrator`）。
  - [x] 批次 0b：就地解环准备（纯符号抽取，不挪目录；1876 passed）。
  - [x] 批次 1：顶层包规范化（`engine` / `server` / `frontend`）+ 底层 5 包归位 + `server/routes/` 拆分（204 路由一致，后端 1876 passed，前端 lint/tsc/build 全绿）。
  - [x] 批次 2：KA 独有垂直模块归位（`notion` / `backup` / `graph` / `zotero` / `figures` / `legacy_import` / `capabilities`；456 项垂直与 API 测试全绿）。
  - [x] 批次 3：核心引擎归位（`documents` / `search` / `papers` / `answers`）+ 删除空旧目录 + 拆分 `llm/api_providers.py`（实现 `engine/` 全包 0 运行期环、0 `TYPE_CHECKING` 环；分段全量 pytest 通过）。
  - [x] 批次 4：独立服务类（3A：抽离 `DocumentService` / `IndexService` / `GraphService` / `ZoteroService` / `NotionService` / `BackupService` / `ChatService` + `domain/errors.py`，`api.py` 5303→1365 行）+ `app_initializer.initialize()` 644→55 行按阶段拆分（0 环 DAG，分段全量 1876 passed）。
  - [x] 批次 5：拆分 SQLite / Memory 仓储（`sqlite.py` 2029→810 行，`memory.py` 840→372 行，拆出 `graph_*` / `notion_*` / `chat_notes_*` / `zotero_*` + 独立 `engine/graph/store.py` 与 `engine/notion/store.py`；475 项仓储与服务测试全绿）。
  - [x] 批次 6：移除 `SettingsStore → bridge → Config` 双层字典桥（3B：新增 `engine/settings/view.py` 与 `Config.from_settings(store)` 实时视图，删除 `bridge.py` 与 `_refresh_config_from_settings()`；371 项配置/能力/API 测试全绿）。
  - [x] 批次 7：前端定向拆分（`ChatPanel.tsx` 1905→1103 行拆出 `chat/{types,SourceMini,ThinkingTrace,MessageBubble,GraphBuildDialog}`；`styles/tokens.css` 2083→8 行拆出 `tokens-{base,flow-canvas,flow-controls,panels}.css`；lint/tsc/build 全绿）。
  - [x] 批次 8：文档收口 + `TODO.md` 归档（`docs/TODO_ARCHIVE.md`）+ 架构 DAG 守卫测试（`tests/backend/test_architecture_dag.py`）+ 修复 `AppInitializer.reload()` 与 `tests/frontend/` 路径回归 + 全量验收（后端 4 分段 1866 passed + 前端 15 passed、ruff/mypy 全绿、真实后端 `KA_READY`/health/shutdown 冒烟与发布死链检查通过、前端 lint/tsc/build 全绿）。

## 历史遗留待跟进（详见 `docs/TODO_ARCHIVE.md`）

- [ ] P30 ⑤ · 换 HNSW 索引后的长跑内存探针连续提问验证（确认常驻内存是否稳定）。
- [ ] P31 ④ · 5 万分块规模下 LIKE vs FTS5 中位耗时与启动补索引耗时对比。
- [ ] P33 P5b · Zotero 真实写入测试（需有写权限的 API key，临时集合验证后清理）。
- [ ] P36 P4 · 向量库旧版本行合并决策（合并后磁盘 1,605→854 MB、常驻 1,948→1,098 MB，过滤 recall@10 0.985→0.976，待用户决定）。
