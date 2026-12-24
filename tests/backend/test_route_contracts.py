"""前后端 HTTP 路由与 Agent 白名单契约守卫。

通过构造真实 `aiohttp.web.Application` 路由表，确定性校验：
1. `server/routes/agent.py` 的 `AGENT_ROUTES` 每一条都在实际路由表中已注册；
2. `GET /api/documents/{doc_id}` catch-all 路由排在所有静态 `/api/documents/<name>` 之后；
3. 前端 `frontend/lib/*Api.ts` 与 `frontend/lib/api.ts` 调用的所有 `/api/...` 路径都命中已注册路由。
"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

from server.app import build_app
from server.routes.agent import AGENT_ROUTES

ROOT = Path(__file__).resolve().parents[2]


def _registered_routes() -> list[tuple[str, str]]:
    app = build_app(
        api_provider=lambda: SimpleNamespace(),  # type: ignore[arg-type,return-value]
        upload_dir=ROOT / "tmp",
        token="contract-check-token",
    )
    routes: list[tuple[str, str]] = []
    for route in app.router.routes():
        if route.method == "HEAD":
            continue
        resource = route.resource
        if resource is None:
            continue
        routes.append((route.method.upper(), resource.canonical))
    return routes


def test_agent_allowlist_routes_are_all_registered() -> None:
    registered = set(_registered_routes())
    missing = sorted(AGENT_ROUTES - registered)
    assert missing == [], f"AGENT_ROUTES 存在未注册的路由: {missing}"


def test_documents_catch_all_route_comes_after_static_document_routes() -> None:
    routes = _registered_routes()
    catch_all = ("GET", "/api/documents/{doc_id}")
    assert catch_all in routes, "未找到 GET /api/documents/{doc_id}"
    catch_idx = routes.index(catch_all)

    # 任何单段静态 GET /api/documents/<static> 必须在 catch-all 之前注册，否则会被动态段吞掉。
    shadowed = [
        path
        for idx, (method, path) in enumerate(routes)
        if method == "GET"
        and idx > catch_idx
        and re.fullmatch(r"/api/documents/[a-zA-Z0-9_-]+", path)
    ]
    assert shadowed == [], (
        f"以下静态路由排在 GET /api/documents/{{doc_id}} 之后会被吞掉: {shadowed}"
    )


def _route_regex(canonical: str) -> re.Pattern[str]:
    parts = []
    for seg in canonical.strip("/").split("/"):
        if seg.startswith("{") and seg.endswith("}"):
            parts.append(r"(?:\$\{[^}]+\}|[^/?\"'`\s]+)")
        else:
            parts.append(re.escape(seg))
    return re.compile("^/" + "/".join(parts) + r"$")


def test_frontend_api_clients_only_call_registered_routes() -> None:
    routes = _registered_routes()
    patterns = [_route_regex(path) for _method, path in routes]

    lib_dir = ROOT / "frontend" / "lib"
    api_files = sorted(p for p in lib_dir.glob("*.ts") if "api" in p.name.lower())
    assert api_files, "未找到前端 API 客户端文件"

    missing: list[str] = []
    for ts_file in api_files:
        rel = ts_file.relative_to(ROOT).as_posix()
        txt = ts_file.read_text(encoding="utf-8")
        # 跳过纯注释行
        code = re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", txt, flags=re.S))
        for m in re.finditer(r'["\'`](/api/[^"\'`\s]+)["\'`]', code):
            raw_url = m.group(1)
            # 去掉末尾拼接的查询串模板（如 `${qs}` / `${q}` / `${query}`）与 `?` 参数
            clean = re.sub(r"\$\{(?:qs|q|query)[^}]*\}$", "", raw_url)
            clean = clean.split("?", 1)[0].rstrip("/")
            if clean == "/api" or "*" in clean:
                continue
            if not any(pat.match(clean) for pat in patterns):
                missing.append(f"{rel}: {raw_url}")
    assert missing == [], "前端调用了后端未注册的 /api/ 路由:\n  " + "\n  ".join(missing)
