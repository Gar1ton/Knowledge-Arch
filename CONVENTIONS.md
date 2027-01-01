# CONVENTIONS — 编码与工程公约

> `ARCHITECTURE.md` 管「放哪与边界」，本文件管「怎么写」。只列需要显式遵守的约束，不复述通用常识。

---

## 1. 命名与模块职责

- **按业务能力分包**：`engine/` 下以能力命名（`documents`、`search`、`answers`、`notion`、`zotero`、`backup`、`graph`、`figures`、`papers`、`capabilities`、`settings`、`storage`、`llm`、`extras`、`domain`、`common`），不再按纯技术角色混放。
- **文件名表达单一职责**：例如 `service.py`（领域服务）、`store.py`（领域存储门面）、`rest_client.py`（外部协议客户端）、`base.py`（该包 ABC 契约）。
- **实现按后端命名**：`sqlite.py`（生产）与 `memory.py`（内存/单测）实现同一 `base.py` 契约。
- **常量集中**：被多处比较的裸字符串（状态、错误码、模式名）提为模块常量或放进 `engine/domain/`。

## 2. Python 风格与依赖纪律

- 文件首行统一 `from __future__ import annotations`。
- 仅用于类型注解的导入放 `if TYPE_CHECKING:`；即使在 `TYPE_CHECKING` 内也**不得**制造跨子包循环依赖（`test_architecture_dag.py` 会拦截）。
- 依赖一律构造器注入，装配只在 `engine/app_initializer.py`，组件不自建核心依赖、不读全局可变单例。
- 异步链路里阻塞 I/O 或重 CPU 任务（如 PDF 解析、同步网络、大文件压缩）下放到 executor / 进程池，不阻塞事件循环。
- 契约式 docstring（尤其 `base.py`、`service.py`）：中文叙述 + 英文标识符，重点说明输入/输出语义、同步顺序、幂等性与错误边界，不复述显而易见的代码动作。

## 3. 文件与函数规模红线（棘轮硬守卫）

- 新代码文件硬上限 **600 行**，`server/routes/*.py` 单个路由函数硬上限 **45 行**（纯文案字典 `i18n*.ts` 除外）；存量超标文件在 `tests/backend/test_architecture_budgets.py` 中锁定天花板——**只许降不许涨，禁止为图省事调高上限**。
- `engine/api.py` 保持薄委派门面，禁止新增私有 `_...` 透传方法；新业务编排写进对应子包的 `*Service`。
- `frontend/lib/api.ts` 已冻结：新增前端 HTTP 客户端一律按域建 `frontend/lib/<domain>Api.ts`。
- `server/routes/*.py` 只做 HTTP 参数提取、调 `api`、序列化响应，禁止绕过 `engine/api.py` 直接导入业务子包内部实现。

- **用色**：先看 `frontend/styles/ds-tokens.css` 开头的五类（中性 / 强调 / 状态 / 分类 / 标记）再取令牌，不写死颜色。强调色只给当前位置与选中、主按钮、链接与引用、键盘焦点；图标、标题、页码、数字用中性色。改令牌须过 `tests/frontend/test_theme_tokens.py`（对比度 ≥ 4.5:1、强调色不撞状态色）。

## 4. 测试与验证约定

- 改公开契约或路由必须同步补测试；优先用内存仓储/测试替身做隔离测试。
- 涉及结构、依赖、路由、文案或文件增删时，必须通过 4 组架构硬守卫：`test_architecture_dag.py`、`test_architecture_budgets.py`、`test_route_contracts.py`、`test_settings_i18n.py`。
- 涉及打包清单、版本同步、发布排除规则或旧宿主名排查时，同步验证 `test_bundle_python.py`、`test_release_config.py`、`test_build_main.py`、`test_no_legacy_host_references.py`。
- 发版前或大迭代后运行 `.venv/bin/python tools/dead_code_check.py` 做 5 分钟轻量体检，及时清理当轮新冒头的未用导出与死样式。
- `TODO.md` 中 `[x]` 仅表示代码已落地且对应验证已通过。

## 5. 提交前自检

- [ ] `ruff check .`、`mypy`、4 组架构守卫与相关 `pytest` 全部通过（严禁私自调高 `test_architecture_budgets.py` 天花板）
- [ ] 前端改动已通过 `npm run lint && npx tsc --noEmit && npm run build`
- [ ] 删除/下线功能时已同步清理对应 i18n 文案、CSS 样式、路由与测试
- [ ] 无真实用户数据路径、无密钥泄漏、无越界依赖
- [ ] `TODO.md` 状态与 `CHANGELOG.md` 条目已同步更新
