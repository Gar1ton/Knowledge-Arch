# CLAUDE.md

> 本文件是本项目对所有 coding agent（Claude Code / Cursor / Codex / Gemini 等）的**最高行为契约**。
> Agent 在执行任何任务前**必须**完整读完本文件，并按「必读顺序」加载其余规范。
> 本文件的指令**优先于** agent 的任何默认行为。

---

## 0. 这是什么

这是 **Knowledge Arch** 桌面应用（Win / macOS / Linux）：Tauri 桌面壳（`desktop/`）+ 本地 Python 后端
（`server/` → `engine/`）+ Next.js 静态导出界面（`frontend/`）+ SQLite 迁移（`migrations/`）。

---

## 1. ABSOLUTE RULE — 工作目录边界

- **只允许在本工作区内修改代码。** 严禁改动本工作区以外的任何目录。
- 下列内容为**只读/禁改区**（除非用户明确指示）：
  - 任何位于本仓库根目录之外的路径；
  - 已归档历史记录（`docs/TODO_ARCHIVE.md`）与已发布迁移文件（`migrations/NNN_*.sql`）。
- 非必要**不修改核心边界**（组合根、`storage/base.py`、不可破坏的升级兼容契约）。确需改动时，必须在计划中单列理由。

### 1.1 Git 远端变更（绝对规则）

- `developer` 是唯一开发真相源；正式 `main` 是由指定 developer commit 生成的发布分支，禁止手改。
  推送 `v*` 标签后，CI（`desktop-release.yml` 的 publish-main）按 `.release-exclude` 删去治理文档、开发期 CHANGELOG、
  内部设计稿与开发脚本，生成新的 main 提交并推送；**批准推送 `v*` 标签即同时批准这次 main 更新**。
  不要手动 push main。新增只在开发期使用的文件时，同步更新 `.release-exclude` 与 `.gitattributes`（两者须完全同步，`test_build_main.py` 会校验）。
- **验证通过的提交直接 `git push origin developer`，不必先问**（用户 2026-11-22）；推送后向用户报告 remote、
  分支与提交范围。不要把验证过的提交留在本地等批准。
- 下列操作仍须**执行前单独报告 remote、源分支、目标分支与提交范围，并取得本轮明确批准**：tag push（含 `v*`）、
  远端分支创建 / 删除、PR 创建、GitHub Release 发布、手动 push main。
- force push 默认禁止；只有用户明确点名该操作并确认风险后才允许。
- 详细人工流程见 `docs/GIT_WORKFLOW.md`。

## 2. 必读顺序

1. **`ARCHITECTURE.md`** — 顶层布局、`engine/` 16 子包无环 DAG、标准落位表、服务/配置/存储模式与不可破坏的兼容红线。
2. **`CONVENTIONS.md`** — 命名、依赖纪律、规模红线与提交前自检。
3. **`TODO.md`** — 当前进行中与待办任务（历史已完成记录见 `docs/TODO_ARCHIVE.md`）。
4. （需要时）**`CHANGELOG.md`** — 历史变更与原因。

## 3. 执行协议（Plan-First）

任何**非平凡**任务（多文件 / 改接口 / 加子系统）按以下流程，**未获批准不得改代码**：

1. **先读相关测试**与现有实现，理解契约与边界。
2. 产出一份**按 Phase 划分**的计划，每个 Phase 说明动作 + 技术理由。
3. **等待用户批准**。批准前只做只读探索。
4. 批准后逐 Phase 执行，**边写边跑测试**确保功能完整。

平凡任务（改错别字、单行修复、重命名）可直接执行，无需走完整流程。

## 4. 每轮工作闭环（强制）

> 经验法则：**先更新 TODO，再动代码；测试通过，才标完成；收尾追加 CHANGELOG。**

1. **动代码前**：在 `TODO.md` 对应计划里勾 `🚧`（进行中）或追加子项 `[ ]`。
2. **写代码时**：遵循 `CONVENTIONS.md` 与 `ARCHITECTURE.md`（不破坏 0 环 DAG；不往冻结大文件塞新功能，**严禁私自调高 `test_architecture_budgets.py` 的行数上限**）。
3. **测试通过后**：才能把 `TODO.md` 中的条目标为 `[x]`（`[x]` = 代码已落地，且相关单测 + 4 组架构守卫全部通过）。
4. **任务收尾**：在 `CHANGELOG.md` 顶部按其格式追加本次变更条目（点名涉及的文件/模块）；发版前跑一次 `.venv/bin/python tools/dead_code_check.py` 清理本轮残留。

## 5. Build & Test 命令

```bash
# 安装依赖
uv venv .venv --python 3.12 && uv pip install --python .venv/bin/python -r requirements-dev.txt

# 运行测试（标 [x] 前必须绿；小内存 WSL 建议按文件前缀分批顺序运行，避免单进程 OOM）
.venv/bin/python -m pytest

# 代码检查 / 类型检查
.venv/bin/ruff check . && .venv/bin/mypy

# 前端（Next.js App Router，静态导出到 frontend/out/，由桌面壳加载）
cd frontend && npm run lint && npx tsc --noEmit && npm run build

# 本地后端（开发）：token 只经环境变量传入，使用临时数据目录
KA_TOKEN=dev-token .venv/bin/python -m server serve --port 26618 --data-dir .dev_data \
  --dev-origin http://localhost:26619

# 桌面壳（Tauri 2，见 desktop/README.md）：先构建前端，再打包后端资源，最后出包
.venv/bin/python desktop/scripts/bundle_python.py && (cd desktop && npm ci && npx tauri build)
cd desktop/src-tauri && cargo test && cargo clippy && cargo fmt --check
```

## 6. 语言约定

- 文档正文、设计讨论、注释：**中文**。
- README 分两份：`README.md`（英文，默认）与 `README_ZH.md`（中文），内容同步修改。
- 代码标识符、命令、`TODO.md` 状态值、`CHANGELOG.md` 版本号：**英文**。
