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
