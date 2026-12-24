# CONVENTIONS — 编码与工程公约

> `ARCHITECTURE.md` 管「放哪与边界」，本文件管「怎么写」。只列需要显式遵守的约束，不复述通用常识。

---

## 1. 命名与模块职责

- **按业务能力分包**：`engine/` 下以能力命名（`documents`、`search`、`answers`、`notion`、`zotero`、`backup`、`graph`、`figures`、`papers`、`capabilities`、`settings`、`storage`、`llm`、`extras`、`legacy_import`、`domain`、`common`），不再按纯技术角色混放。
- **文件名表达单一职责**：例如 `service.py`（领域服务）、`store.py`（领域存储门面）、`rest_client.py`（外部协议客户端）、`base.py`（该包 ABC 契约）。
- **实现按后端命名**：`sqlite.py`（生产）与 `memory.py`（内存/单测）实现同一 `base.py` 契约。
- **常量集中**：被多处比较的裸字符串（状态、错误码、模式名）提为模块常量或放进 `engine/domain/`。

## 2. Python 风格与依赖纪律

- 文件首行统一 `from __future__ import annotations`。
- 仅用于类型注解的导入放 `if TYPE_CHECKING:`；即使在 `TYPE_CHECKING` 内也**不得**制造跨子包循环依赖（`test_architecture_dag.py` 会拦截）。
- 依赖一律构造器注入，装配只在 `engine/app_initializer.py`，组件不自建核心依赖、不读全局可变单例。
- 异步链路里阻塞 I/O 或重 CPU 任务（如 PDF 解析、同步网络、大文件压缩）下放到 executor / 进程池，不阻塞事件循环。
- 契约式 docstring（尤其 `base.py`、`service.py`）：中文叙述 + 英文标识符，重点说明输入/输出语义、同步顺序、幂等性与错误边界，不复述显而易见的代码动作。

## 3. 文件与函数规模红线

- 单文件超过 **600 行** 或单函数超过 **100 行** 时，动该处代码前评估拆分（纯数据表、国际化词典、组合门面除外）。
- `engine/api.py` 保持薄委派门面；新业务编排写进对应子包的 `*Service`，不要继续往 `api.py` 堆方法。
- `server/routes/*.py` 只做 HTTP 参数提取、调 `api`、序列化响应，不写业务分支。

## 4. 测试与验证约定

- 改公开契约或路由必须同步补测试；优先用内存仓储/测试替身做隔离测试。
- 涉及模块结构调整或新增跨包导入时，必须通过 `tests/backend/test_architecture_dag.py`。
- 涉及打包清单、版本同步、发布排除规则或前端设置文案时，同步验证 `test_bundle_python.py`、`test_release_config.py`、`test_build_main.py`、`test_settings_i18n.py`、`test_no_legacy_host_references.py`。
- `TODO.md` 中 `[x]` 仅表示代码已落地且对应验证已通过。

## 5. 提交前自检

- [ ] `ruff check .`、`mypy`、相关 `pytest` 全部通过（含 `test_architecture_dag.py`）
- [ ] 前端改动已通过 `npm run lint && npx tsc --noEmit && npm run build`
- [ ] 无真实用户数据路径、无密钥泄漏、无越界依赖
- [ ] `TODO.md` 状态与 `CHANGELOG.md` 条目已同步更新
