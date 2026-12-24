"""架构依赖方向守卫测试。

确保 `engine/` 各业务能力子包保持严格无环 DAG，防止反向依赖或根目录膨胀回流：
1. `engine/*` 子包之间无运行期环，也无含 `TYPE_CHECKING` 的静态环；
2. `engine/domain/` 零内部依赖、零第三方依赖（仅标准库）；
3. `engine/common/` 不反向依赖业务子包（最多仅允许 `engine.domain`）；
4. `engine/` 永不依赖 `server/`；
5. `engine/` 根目录仅保留 `__init__.py`、`api.py`（薄门面）、`app_initializer.py`（组合根）。
"""
from __future__ import annotations

import ast
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENGINE_ROOT = ROOT / "engine"


def _subpackages() -> set[str]:
    return {
        d.name
        for d in ENGINE_ROOT.iterdir()
        if d.is_dir() and not d.name.startswith("_") and (d / "__init__.py").is_file()
    }


def _is_type_checking_guard(node: ast.If) -> bool:
    test = node.test
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _collect_imports(
    py_file: Path, *, include_type_checking: bool
) -> list[tuple[str, int, str | None]]:
    """返回 (kind, level, module_name) 列表，kind 为 'import' 或 'from'。"""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    results: list[tuple[str, int, str | None]] = []

    def _visit(node: ast.AST) -> None:
        if (
            not include_type_checking
            and isinstance(node, ast.If)
            and _is_type_checking_guard(node)
        ):
            for stmt in node.orelse:
                _visit(stmt)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                results.append(("import", 0, alias.name))
            return
        if isinstance(node, ast.ImportFrom):
            results.append(("from", node.level, node.module))
            return
        for child in ast.iter_child_nodes(node):
            _visit(child)

    _visit(tree)
    return results


def _resolve_engine_target(
    py_file: Path, kind: str, level: int, module: str | None
) -> str | None:
    """将 import 解析为 `engine.<subpkg>` 的 subpkg 名，否则返回 None。"""
    if level == 0:
        if not module:
            return None
        parts = module.split(".")
        if parts[0] == "engine" and len(parts) > 1:
            return parts[1]
        return None
    rel_parts = py_file.relative_to(ENGINE_ROOT).with_suffix("").parts
    base = list(rel_parts[:-1])
    up = level - 1
    if up > len(base):
        return None
    resolved = base[: len(base) - up]
    if module:
        resolved.extend(module.split("."))
    return resolved[0] if resolved else None


def _build_package_graph(*, include_type_checking: bool) -> dict[str, set[str]]:
    pkgs = _subpackages()
    graph: dict[str, set[str]] = {pkg: set() for pkg in pkgs}
    for pkg in sorted(pkgs):
        for py in (ENGINE_ROOT / pkg).rglob("*.py"):
            for kind, level, module in _collect_imports(
                py, include_type_checking=include_type_checking
            ):
                target = _resolve_engine_target(py, kind, level, module)
                if target and target in pkgs and target != pkg:
                    graph[pkg].add(target)
    return graph


def _find_sccs(graph: dict[str, set[str]]) -> list[list[str]]:
    """Tarjan 强连通分量算法，返回所有大小 > 1 的环。"""
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    cycles: list[list[str]] = []

    def strongconnect(v: str) -> None:
        nonlocal index
        indices[v] = index
        lowlink[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)

        for w in sorted(graph.get(v, ())):
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])

        if lowlink[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                cycles.append(sorted(comp))

    for node in sorted(graph):
        if node not in indices:
            strongconnect(node)
    return cycles


def test_engine_packages_form_strict_acyclic_dag() -> None:
    runtime_cycles = _find_sccs(_build_package_graph(include_type_checking=False))
    assert runtime_cycles == [], f"engine/ 存在运行期包级循环依赖: {runtime_cycles}"

    all_cycles = _find_sccs(_build_package_graph(include_type_checking=True))
    assert all_cycles == [], f"engine/ 存在含 TYPE_CHECKING 的包级循环依赖: {all_cycles}"


def test_domain_has_zero_internal_and_third_party_dependencies() -> None:
    stdlib = set(sys.stdlib_module_names)
    offenders: dict[str, list[str]] = defaultdict(list)
    for py in sorted((ENGINE_ROOT / "domain").rglob("*.py")):
        rel = py.relative_to(ROOT).as_posix()
        for kind, level, module in _collect_imports(py, include_type_checking=True):
            if level > 0:
                target = _resolve_engine_target(py, kind, level, module)
                if target and target != "domain":
                    offenders[rel].append(f"engine.{target}")
                continue
            if not module:
                continue
            top = module.split(".")[0]
            if top == "engine":
                parts = module.split(".")
                if len(parts) > 1 and parts[1] != "domain":
                    offenders[rel].append(module)
            elif top not in stdlib:
                offenders[rel].append(module)
    assert offenders == {}, f"engine/domain/ 仅允许标准库，发现越界依赖: {dict(offenders)}"


def test_common_has_zero_engine_business_dependencies() -> None:
    allowed = {"common", "domain"}
    offenders: dict[str, list[str]] = defaultdict(list)
    for py in sorted((ENGINE_ROOT / "common").rglob("*.py")):
        rel = py.relative_to(ROOT).as_posix()
        for kind, level, module in _collect_imports(py, include_type_checking=True):
            target = _resolve_engine_target(py, kind, level, module)
            if target and target not in allowed:
                offenders[rel].append(f"engine.{target}")
    assert offenders == {}, f"engine/common/ 不可反向依赖业务包: {dict(offenders)}"


def test_engine_never_imports_server() -> None:
    offenders: list[str] = []
    for py in sorted(ENGINE_ROOT.rglob("*.py")):
        for _kind, level, module in _collect_imports(py, include_type_checking=True):
            if level == 0 and module and module.split(".")[0] == "server":
                offenders.append(f"{py.relative_to(ROOT).as_posix()}: {module}")
    assert offenders == [], f"engine/ 不可依赖 server/: {offenders}"


def test_engine_root_only_contains_composition_and_facade() -> None:
    root_py = sorted(p.name for p in ENGINE_ROOT.glob("*.py"))
    assert root_py == ["__init__.py", "api.py", "app_initializer.py"]


# `server/routes/*.py` 只能通过门面 / 领域模型 / 横切工具访问引擎；
# 仅对以下极少数既有跨层导入保留显式白名单（其余一律禁止，防业务逻辑回流路由层）。
_ALLOWED_ROUTE_ENGINE_MODULES = frozenset({
    "engine.api",
    "engine.settings.schema",  # agent.py 读取设置登记表做参数展示
    "engine.figures.api_vision",  # vision_tools.py 捕获 VisionError / VisionConflictError
})
_ALLOWED_ROUTE_ENGINE_SUBPKGS = frozenset({"domain", "common"})


def test_server_routes_do_not_bypass_engine_facade() -> None:
    routes_dir = ROOT / "server" / "routes"
    offenders: dict[str, list[str]] = defaultdict(list)
    for py in sorted(routes_dir.glob("*.py")):
        rel = py.relative_to(ROOT).as_posix()
        for _kind, level, module in _collect_imports(py, include_type_checking=True):
            if level > 0 or not module or not module.startswith("engine."):
                continue
            parts = module.split(".")
            subpkg = parts[1] if len(parts) > 1 else ""
            if module in _ALLOWED_ROUTE_ENGINE_MODULES or subpkg in _ALLOWED_ROUTE_ENGINE_SUBPKGS:
                continue
            offenders[rel].append(module)
    assert offenders == {}, (
        f"server/routes/*.py 不可绕过 engine/api.py 直接导入内部实现: {dict(offenders)}"
    )


# 仅保留 mixin 间仍需经 `self.<helper>` 调用的 17 个私有委托；严禁继续往 engine/api.py 堆私有透传。
_ALLOWED_API_PRIVATE_PASSTHROUGHS = frozenset({
    "_zotero_server_key",
    "_check_zotero_access_mode_switch",
    "_mark_lightrag_pending",
    "_lightrag_cleanup",
    "_track_ask_task",
    "_ask_task_timeout_seconds",
    "_on_late_ask_result",
    "_standalone_question",
    "_milvus_retrieval_fallback_reason",
    "_notify_auto_reindex",
    "_index_document",
    "_remove_document_index",
    "_invalidate_embedding_indexes",
    "_load_fulltext_document",
    "_require_fulltext_confirmation",
    "_build_document_source_entry",
    "_build_source_entry",
})


def test_api_facade_does_not_grow_private_passthroughs() -> None:
    tree = ast.parse((ENGINE_ROOT / "api.py").read_text(encoding="utf-8"))
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "KnowledgeRepositoryApi"
    )
    found: set[str] = set()
    for item in cls.body:
        if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not item.name.startswith("_") or item.name.startswith("__"):
            continue
        is_prop = any(
            (isinstance(d, ast.Name) and d.id == "property")
            or (isinstance(d, ast.Attribute) and d.attr == "setter")
            for d in item.decorator_list
        )
        if is_prop:
            continue
        body = [
            s
            for s in item.body
            if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
        ]
        if len(body) == 1 and isinstance(body[0], ast.Return):
            found.add(item.name)

    extra = sorted(found - _ALLOWED_API_PRIVATE_PASSTHROUGHS)
    stale = sorted(_ALLOWED_API_PRIVATE_PASSTHROUGHS - found)
    assert extra == [], f"engine/api.py 禁止新增私有透传方法: {extra}"
    assert stale == [], (
        "以下私有透传已从 engine/api.py 移除，请同步收紧 _ALLOWED_API_PRIVATE_PASSTHROUGHS: "
        f"{stale}"
    )
