"""发版前轻量体检脚本（只读报告，不进 CI 阻塞）。

用法：
    .venv/bin/python tools/dead_code_check.py           # 打印可读体检报告（总是退出 0）
    .venv/bin/python tools/dead_code_check.py --strict  # 发现新增未用导出/死 CSS 时返回非 0

检查 4 项最容易在高频迭代中累积的腐坏信号：
1. 代码文件行数 Top 15（对照 600 行红线）；
2. `engine/api.py` 无生产调用方的方法（排除测试调用，供审视是否可收口）；
3. 前端 `frontend/lib/` 与 `frontend/components/` 未被其他文件引用的运行时导出；
4. `frontend/styles/*.css` 未被引用的全局 CSS 类。
"""
from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _git_files() -> list[str]:
    out = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT
    )
    return [p for p in out.decode().split("\0") if p and (ROOT / p).is_file()]


def _read(rel: str, cache: dict[str, str]) -> str:
    if rel not in cache:
        raw = (ROOT / rel).read_bytes()
        cache[rel] = "" if b"\0" in raw[:4096] else raw.decode("utf-8", errors="ignore")
    return cache[rel]


def _top_large_files(files: list[str], cache: dict[str, str]) -> list[tuple[int, str]]:
    items: list[tuple[int, str]] = []
    for rel in files:
        if not rel.startswith(("engine/", "server/", "frontend/")):
            continue
        if not rel.endswith((".py", ".ts", ".tsx")):
            continue
        if rel in {"frontend/lib/i18n.ts", "frontend/lib/i18nDesktop.ts"}:
            continue
        items.append((len(_read(rel, cache).splitlines()), rel))
    items.sort(reverse=True)
    return items[:15]


def _unused_api_methods(files: list[str], cache: dict[str, str]) -> list[tuple[int, str]]:
    api_src = _read("engine/api.py", cache)
    tree = ast.parse(api_src)
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "KnowledgeRepositoryApi"
    )
    api_lines = api_src.splitlines()
    holder_pat = re.compile(
        r"^(server/|engine/app_initializer\.py|engine/.*/api_.*\.py|dev/|tools/|\.agents/|desktop/)"
    )
    holders = [f for f in files if holder_pat.match(f) and f != "tools/dead_code_check.py"]
    holder_text = "\n".join(_read(f, cache) for f in holders)

    seen: set[str] = set()
    unused: list[tuple[int, str]] = []
    for item in cls.body:
        if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        name = item.name
        if name.startswith("__") or name in seen:
            continue
        seen.add(name)
        is_prop = any(
            (isinstance(d, ast.Name) and d.id == "property")
            or (isinstance(d, ast.Attribute) and d.attr == "setter")
            for d in item.decorator_list
        )
        if is_prop:
            continue
        own = set(range(item.lineno, (item.end_lineno or item.lineno) + 1))
        pat = re.compile(rf"\b{re.escape(name)}\b")
        in_api = any(
            i not in own
            and pat.search(ln)
            and not re.search(rf"self\.\w+\.{re.escape(name)}\b", ln)
            for i, ln in enumerate(api_lines, 1)
        )
        if not in_api and not pat.search(holder_text):
            unused.append((item.lineno, name))
    return unused


def _unused_frontend_exports(files: list[str], cache: dict[str, str]) -> list[tuple[str, str]]:
    fe_files = [
        f
        for f in files
        if f.startswith("frontend/")
        and f.endswith((".ts", ".tsx"))
        and not f.endswith(".d.ts")
    ]
    export_re = re.compile(
        r"^export\s+(?:async\s+)?(?:function|const|class)\s+([A-Za-z0-9_]+)", re.M
    )
    unused: list[tuple[str, str]] = []
    for rel in fe_files:
        if rel.startswith("frontend/app/") or rel in {
            "frontend/lib/i18n.ts",
            "frontend/lib/i18nDesktop.ts",
            "frontend/next.config.ts",
        }:
            continue
        txt = _read(rel, cache)
        for m in export_re.finditer(txt):
            name = m.group(1)
            pat = re.compile(rf"\b{re.escape(name)}\b")
            if not any(
                other != rel and name in _read(other, cache) and pat.search(_read(other, cache))
                for other in fe_files
            ):
                unused.append((rel, name))
    return unused


def _unused_global_css(files: list[str], cache: dict[str, str]) -> list[tuple[str, str]]:
    css_files = [f for f in files if f.startswith("frontend/styles/") and f.endswith(".css")]
    fe_text = "\n".join(
        _read(f, cache) for f in files if f.startswith("frontend/") and f.endswith((".ts", ".tsx"))
    )
    unused: list[tuple[str, str]] = []
    for cf in css_files:
        txt = re.sub(r"/\*.*?\*/", "", _read(cf, cache), flags=re.S)
        for cls in sorted(set(re.findall(r"(?<![a-zA-Z0-9_-])\.([a-zA-Z][a-zA-Z0-9_-]+)", txt))):
            if cls.startswith(("react-flow", "katex", "hljs", "textLayer", "annotationLayer")):
                continue
            if not re.search(rf"(?<![a-zA-Z0-9_-]){re.escape(cls)}(?![a-zA-Z0-9_-])", fe_text):
                unused.append((cf, cls))
    return unused


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Knowledge Arch pre-release health check")
    parser.add_argument(
        "--strict", action="store_true", help="exit 1 if unused FE exports or CSS found"
    )
    args = parser.parse_args(argv)

    files = _git_files()
    cache: dict[str, str] = {}

    top = _top_large_files(files, cache)
    api_unused = _unused_api_methods(files, cache)
    fe_exports = _unused_frontend_exports(files, cache)
    css_unused = _unused_global_css(files, cache)

    print("=== 1. Largest Code Files (Top 15, target <= 600) ===")
    for lines, rel in top:
        mark = "!" if lines > 600 else " "
        print(f"  {mark} {lines:4d}  {rel}")

    print(f"\n=== 2. engine/api.py Methods Without Production Callers ({len(api_unused)}) ===")
    for line, name in api_unused:
        print(f"  L{line:4d}  {name}")

    print(f"\n=== 3. Unused Frontend Runtime Exports ({len(fe_exports)}) ===")
    for rel, name in fe_exports:
        print(f"  {rel}: {name}")

    print(f"\n=== 4. Unused Global CSS Classes ({len(css_unused)}) ===")
    for rel, cls in css_unused:
        print(f"  {rel}: .{cls}")

    if args.strict and (fe_exports or css_unused):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
