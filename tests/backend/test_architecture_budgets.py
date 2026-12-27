"""棘轮式架构规模预算守卫（Ratchet Budgets）。

把 `CONVENTIONS.md §3` 的文件与路由规模红线落成零误报硬校验：
1. 任何新文件超过 600 行即红灯；存量超标文件锁死当前天花板（只许降、不许涨，禁止私自调高）。
2. `server/routes/*.py` 单路由超过 45 行即红灯（仅存量 3 项豁免），防止业务编排回流 HTTP 层。
3. 存量豁免表中的文件若已被删除或已降到 600 行以下，同步提示收紧表格。
"""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FILE_MAX_LINES = 600
DEFAULT_ROUTE_HANDLER_MAX_LINES = 45

# 纯文案字典文件不纳入 600 行代码文件限制（由 test_settings_i18n.py 单独守卫双语对齐与零孤立键）。
_EXCLUDED_DATA_FILES = frozenset({
    "frontend/lib/i18n.ts",
    "frontend/lib/i18nDesktop.ts",
})

# 存量超 600 行文件的棘轮上限（P58 基线；只许随重构下调，禁止随手调高）。
_LEGACY_FILE_BUDGETS: dict[str, int] = {
    "frontend/lib/api.ts": 1520,  # 已冻结：新前端接口一律按域建 frontend/lib/<domain>Api.ts
    "engine/documents/service.py": 1480,
    "engine/graph/service.py": 1370,
    "engine/api.py": 1205,
    "engine/app_initializer.py": 1145,
    "frontend/components/panels/chat/ChatPanel.tsx": 1115,
    "engine/settings/config.py": 1105,
    "engine/documents/ingest_manager.py": 1020,
    "engine/search/index_service.py": 1005,
    "engine/answers/deep_thinking_orchestrator.py": 950,
    "frontend/components/panels/PdfViewer.tsx": 865,
    "engine/storage/sqlite.py": 820,
    "engine/documents/chunking.py": 810,
    "engine/search/retrieval_orchestrator.py": 780,
    "engine/graph/lightrag_core.py": 765,
    "engine/zotero/service.py": 760,
    "engine/zotero/zotero_sync_pipeline.py": 715,
    "engine/storage/base.py": 700,
    "engine/notion/notion.py": 645,
    "engine/answers/deep_thinking_prompts.py": 625,
}

# `server/routes/*.py` 存量超 45 行的处理函数上限（其余所有路由必须 ≤ 45 行）。
_LEGACY_ROUTE_HANDLER_BUDGETS: dict[str, int] = {
    "server/routes/ask.py:handle_ask": 120,
    "server/routes/documents.py:handle_upload_document": 80,
    "server/routes/common.py:_document_dict": 55,
}


def _tracked_code_files() -> list[str]:
    out = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT
    )
    files = []
    for rel in out.decode().split("\0"):
        if not rel or rel in _EXCLUDED_DATA_FILES:
            continue
        if not rel.startswith(("engine/", "server/", "frontend/")):
            continue
        if not rel.endswith((".py", ".ts", ".tsx")):
            continue
        if (ROOT / rel).is_file():
            files.append(rel)
    return sorted(files)


def test_code_file_line_budgets() -> None:
    tracked = set(_tracked_code_files())
    violations: list[str] = []
    for rel in sorted(tracked):
        lines = len((ROOT / rel).read_text(encoding="utf-8").splitlines())
        limit = _LEGACY_FILE_BUDGETS.get(rel, DEFAULT_FILE_MAX_LINES)
        if lines > limit:
            violations.append(f"{rel}: {lines} 行 > 上限 {limit} 行")

    stale = [
        rel
        for rel in sorted(_LEGACY_FILE_BUDGETS)
        if rel not in tracked
        or len((ROOT / rel).read_text(encoding="utf-8").splitlines()) <= DEFAULT_FILE_MAX_LINES
    ]
    assert violations == [], (
        "以下文件超出规模预算（请拆分独立模块，勿私自调高天花板）:\n  " + "\n  ".join(violations)
    )
    assert stale == [], (
        f"以下文件已删除或降回 ≤{DEFAULT_FILE_MAX_LINES} 行，请从 _LEGACY_FILE_BUDGETS 移除: "
        f"{stale}"
    )


def test_route_handler_line_budgets() -> None:
    routes_dir = ROOT / "server" / "routes"
    violations: list[str] = []
    seen_legacy: set[str] = set()
    for py in sorted(routes_dir.glob("*.py")):
        rel = py.relative_to(ROOT).as_posix()
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith("register_"):
                continue
            key = f"{rel}:{node.name}"
            length = (node.end_lineno or node.lineno) - node.lineno + 1
            limit = _LEGACY_ROUTE_HANDLER_BUDGETS.get(key, DEFAULT_ROUTE_HANDLER_MAX_LINES)
            if key in _LEGACY_ROUTE_HANDLER_BUDGETS and length > DEFAULT_ROUTE_HANDLER_MAX_LINES:
                seen_legacy.add(key)
            if length > limit:
                violations.append(f"{key} (L{node.lineno}): {length} 行 > 上限 {limit} 行")

    stale = sorted(set(_LEGACY_ROUTE_HANDLER_BUDGETS) - seen_legacy)
    assert violations == [], (
        "以下 HTTP 路由函数过胖（请把业务编排下沉到 engine/<cap>/service.py）:\n  "
        + "\n  ".join(violations)
    )
    assert stale == [], f"请收紧 _LEGACY_ROUTE_HANDLER_BUDGETS，移除已达标条目: {stale}"
