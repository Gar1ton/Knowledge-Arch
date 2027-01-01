"""桌面版 HTTP 路由：可选组件（偏好设置 › 运行与组件）、「删除全部数据」的主密钥清除与
文献库概览（左栏「全部文档」的篇数）。

只做 HTTP↔`engine/api` 的翻译。门面经 `register_desktop_routes(app, api_of)` 注入的取值函数获得
（软重启期间返回 503 的逻辑由 `server/app.py` 负责）。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from engine.api import KnowledgeRepositoryApi

ApiOf = Callable[[web.Request], "KnowledgeRepositoryApi"]


def _error(message: str, status: int) -> web.Response:
    return web.json_response({"status": "error", "message": message}, status=status)


def register_desktop_routes(app: web.Application, api_of: ApiOf) -> None:
    """把桌面端组件、主密钥清理与文献库概览路由挂到 app 上。"""

    # ── 可选组件 ──────────────────────────────────────────────────

    async def components_list(request: web.Request) -> web.Response:
        """GET /api/components — 安装器可用性与各组件状态。"""
        return web.json_response(api_of(request).list_components())

    async def component_install(request: web.Request) -> web.Response:
        """POST /api/components/{key}/install — 用 uv 把组件装进数据目录（白名单内）。"""
        try:
            result = await api_of(request).install_dependency(request.match_info["key"])
        except ValueError as exc:
            return _error(str(exc), 400)
        return web.json_response(result, status=200 if result.get("status") == "ok" else 500)

    async def component_uninstall(request: web.Request) -> web.Response:
        """DELETE /api/components/{key} — 删除组件目录（重启服务后生效）。"""
        try:
            result = api_of(request).uninstall_component(request.match_info["key"])
        except ValueError as exc:
            return _error(str(exc), 400)
        except RuntimeError as exc:
            return _error(str(exc), 501)
        return web.json_response(result, status=200 if result.get("status") == "ok" else 500)

    # ── 删除全部数据 ──────────────────────────────────────────────

    async def forget_master_key(request: web.Request) -> web.Response:
        """POST /api/secrets/forget-master-key — 删除钥匙串里的主密钥；文件由桌面壳随后删除。"""
        try:
            return web.json_response(api_of(request).forget_master_key())
        except RuntimeError as exc:
            return _error(str(exc), 501)

    # ── 文献库概览 ────────────────────────────────────────────────

    async def library_summary(request: web.Request) -> web.Response:
        """GET /api/library/summary — 全库 active 论文数（左栏「全部文档」行的篇数）。"""
        return web.json_response(await api_of(request).library_summary())

    app.router.add_get("/api/library/summary", library_summary)
    app.router.add_get("/api/components", components_list)
    app.router.add_post("/api/components/{key}/install", component_install)
    app.router.add_delete("/api/components/{key}", component_uninstall)
    app.router.add_post("/api/secrets/forget-master-key", forget_master_key)


__all__ = ["register_desktop_routes"]
