"""HTTP 应用装配与中间件（shell 层）。

只做 HTTP↔业务的翻译与请求鉴权/CORS/可观测性；各领域端点按功能分在 `server/routes/`。
服务只监听 127.0.0.1，只接受桌面壳窗口与可选 AI 助手的请求；界面静态文件由桌面壳托管。
"""

from __future__ import annotations

import logging as _logging
import secrets
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, cast

from aiohttp import web

from server.routes.agent import authorize_agent, register_agent_routes
from server.routes.ask import register_ask_routes
from server.routes.common import (
    _API_KEY,
    _APP_VERSION_KEY,
    _LOG_HANDLER_KEY,
    _MAX_UPLOAD_BYTES,
    _ORIGINS_KEY,
    _SHUTDOWN_KEY,
    _TOKEN_KEY,
    _UPLOAD_DIR_KEY,
    _api,
    _document_ext,
)
from server.routes.desktop import register_desktop_routes
from server.routes.documents import register_document_catchall_route, register_document_routes
from server.routes.graph import register_graph_routes
from server.routes.library_io import register_library_io_routes
from server.routes.settings import register_settings_routes
from server.routes.sync import register_sync_routes
from server.routes.system import register_system_routes
from server.routes.update import register_update_routes
from server.routes.vision_tools import register_vision_tools_routes

if TYPE_CHECKING:
    from engine.api import KnowledgeRepositoryApi
    from engine.common.log_capture import MemoryLogHandler
    from server.routes.agent import AgentAccessLike

# 桌面壳窗口的 Origin：macOS/Linux 为 tauri://localhost，Windows（WebView2）为 http://tauri.localhost。
DEFAULT_ALLOWED_ORIGINS = ("tauri://localhost", "http://tauri.localhost")
ACCESS_TOKEN_QUERY = "access_token"
_API_PREFIX = "/api/"
_CORS_ALLOW_HEADERS = "Authorization, Content-Type, Range"
_CORS_ALLOW_METHODS = "GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS"
_CORS_EXPOSE_HEADERS = "Accept-Ranges, Content-Range, Content-Length, Content-Disposition"

_mw_logger = _logging.getLogger("KRWebServer")
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SLOW_REQUEST_SECONDS = 2.0
_LOG_ENDPOINTS = frozenset({"/api/logs", "/api/logs/events"})


def _canonical_route(request: web.Request) -> str:
    """返回不含用户实参的路由模板，避免日志泄露标题、路径或查询参数。"""
    try:
        resource = request.match_info.route.resource
        canonical = getattr(resource, "canonical", "")
        if canonical:
            return str(canonical)
    except (AttributeError, RuntimeError):
        pass
    return request.path



def _request_category(route: str) -> str:
    if any(part in route for part in ("rebuild-index", "search")):
        return "retrieval"
    if "/graph" in route:
        return "graph"
    if any(part in route for part in ("zotero", "notion", "backup", "restore", "sync")):
        return "sync"
    if any(part in route for part in ("documents", "collections")):
        return "ingest"
    if any(part in route for part in ("ask", "research")):
        return "llm"
    return "web"



@web.middleware
async def _request_observability_middleware(
    request: web.Request, handler: web.Handler
) -> web.StreamResponse:
    """直接记录 Web 请求时间线，不依赖宿主 logging 的 logger 配置。"""
    started = time.monotonic()
    request_id = secrets.token_hex(4)
    route = _canonical_route(request)
    category = _request_category(route)
    log_handler = cast("MemoryLogHandler | None", request.app.get(_LOG_HANDLER_KEY))
    is_api = request.path.startswith(_API_PREFIX)
    is_mutating = request.method in _MUTATING_METHODS and request.path not in _LOG_ENDPOINTS
    base_metadata = {"request_id": request_id, "method": request.method, "route": route}
    if log_handler is not None and is_mutating:
        log_handler.add_event(
            source="web",
            category=category,
            operation="http_request",
            status="started",
            msg=f"Web request started: {request.method} {route}",
            metadata=base_metadata,
        )
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        elapsed_ms = round((time.monotonic() - started) * 1000, 1)
        if log_handler is not None and is_api and request.path not in _LOG_ENDPOINTS:
            level = "ERROR" if exc.status >= 500 else "WARNING"
            log_handler.add_event(
                source="web",
                category=category,
                operation="http_request",
                status="error" if exc.status >= 500 else "warning",
                level=level,
                msg=f"Web request finished: {request.method} {route} → HTTP {exc.status}",
                metadata={**base_metadata, "http_status": exc.status, "elapsed_ms": elapsed_ms},
            )
        exc.headers["X-KA-Request-ID"] = request_id
        raise
    elapsed_ms = round((time.monotonic() - started) * 1000, 1)
    response.headers["X-KA-Request-ID"] = request_id
    should_log = (
        is_api
        and request.path not in _LOG_ENDPOINTS
        and (is_mutating or response.status >= 400 or elapsed_ms >= _SLOW_REQUEST_SECONDS * 1000)
    )
    if log_handler is not None and should_log:
        level = (
            "ERROR" if response.status >= 500
            else "WARNING" if response.status >= 400
            else "INFO"
        )
        status = (
            "error" if response.status >= 500
            else "warning" if response.status >= 400
            else "ok"
        )
        log_handler.add_event(
            source="web",
            category=category,
            operation="http_request",
            status=status,
            level=level,
            msg=f"Web request finished: {request.method} {route} → HTTP {response.status}",
            metadata={**base_metadata, "http_status": response.status, "elapsed_ms": elapsed_ms},
        )
    return response



@web.middleware
async def _error_middleware(request: web.Request, handler: web.Handler) -> web.StreamResponse:
    """将所有未捕获异常转为 JSON 500，确保 API 始终返回结构化响应。"""
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except Exception as exc:
        _mw_logger.error(
            "Unhandled error [%s %s]: %s",
            request.method,
            request.path,
            exc,
            exc_info=True,
        )
        return web.json_response({"error": str(exc)}, status=500)



def _cors_headers(origin: str) -> dict[str, str]:
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Headers": _CORS_ALLOW_HEADERS,
        "Access-Control-Allow-Methods": _CORS_ALLOW_METHODS,
        "Access-Control-Expose-Headers": _CORS_EXPOSE_HEADERS,
        "Access-Control-Max-Age": "600",
        "Vary": "Origin",
    }



@web.middleware
async def _cors_middleware(request: web.Request, handler: web.Handler) -> web.StreamResponse:
    """只放行桌面壳窗口的 Origin；预检请求在鉴权之前应答（预检本身不带 Authorization）。

    不带 Origin 的请求（桌面壳原生侧 / 本机脚本）不经 CORS 判定，交由 token 鉴权。
    """
    origin = request.headers.get("Origin")
    if origin is None:
        return await handler(request)
    if origin not in request.app[_ORIGINS_KEY]:
        return web.json_response({"error": "origin not allowed"}, status=403)
    if request.method == "OPTIONS":
        return web.Response(status=204, headers=_cors_headers(origin))
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        exc.headers.update(_cors_headers(origin))
        raise
    response.headers.update(_cors_headers(origin))
    return response



def _request_token(request: web.Request) -> str:
    header = request.headers.get("Authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value:
        return value.strip()
    if request.method == "GET":
        return request.query.get(ACCESS_TOKEN_QUERY, "")
    return ""



@web.middleware
async def _auth_middleware(request: web.Request, handler: web.Handler) -> web.StreamResponse:
    """保护全部 /api/*：token 用常数时间比较，避免逐字符短路的定时侧信道。

    界面 token 放行全部接口；agent token 只放行白名单（authorize_agent）。
    """
    if request.path.startswith(_API_PREFIX):
        token = _request_token(request)
        if not token:
            return web.json_response({"error": "unauthorized"}, status=401)
        if not secrets.compare_digest(token, request.app[_TOKEN_KEY]):
            try:
                denied = authorize_agent(request, token)
            except KeyError:
                return web.json_response({"error": "unauthorized"}, status=401)
            if denied is not None:
                return denied
    return await handler(request)



def build_app(
    *,
    api: KnowledgeRepositoryApi | None = None,
    api_provider: Callable[[], KnowledgeRepositoryApi | None] | None = None,
    upload_dir: Path | str,
    token: str,
    allowed_origins: Iterable[str] = DEFAULT_ALLOWED_ORIGINS,
    shutdown_callback: Callable[[], None] | None = None,
    log_handler: MemoryLogHandler | None = None,
    agent_access: AgentAccessLike | None = None,
    app_version: str = "",
) -> web.Application:
    """构建 Knowledge Arch 本地 HTTP 服务（仅 API，不含静态文件）。

    api 与 api_provider 二选一：生产传 provider 以便服务软重启期间返回 503；测试可直接传 api。
    token 必传且非空，防止测试或开发入口误起无鉴权服务。
    """
    if not token:
        raise ValueError("an access token is required")
    if (api is None) == (api_provider is None):
        raise ValueError("exactly one of api / api_provider is required")
    if api_provider is None:
        fixed_api = api

        def api_provider() -> KnowledgeRepositoryApi | None:
            return fixed_api

    app = web.Application(
        middlewares=[
            _cors_middleware,
            _request_observability_middleware,
            _error_middleware,
            _auth_middleware,
        ]
    )
    app[_API_KEY] = api_provider
    app[_UPLOAD_DIR_KEY] = Path(upload_dir)
    app[_TOKEN_KEY] = token
    app[_ORIGINS_KEY] = frozenset(allowed_origins)
    app[_SHUTDOWN_KEY] = shutdown_callback
    app[_APP_VERSION_KEY] = app_version

    from engine.common.log_capture import install as _install_log_handler

    app[_LOG_HANDLER_KEY] = log_handler or _install_log_handler()

    register_system_routes(app)
    register_document_routes(app)
    register_settings_routes(app)
    register_vision_tools_routes(app)
    register_sync_routes(app)
    register_graph_routes(app)
    register_ask_routes(app)
    # 动态段 /api/documents/{doc_id} 最后注册，避免截走具名子路径。
    register_document_catchall_route(app)
    register_desktop_routes(app, _api)
    register_library_io_routes(app, _api, app_version)
    register_update_routes(app, app_version)
    register_agent_routes(app, _api, agent_access, app_version)

    return app


__all__ = [
    "ACCESS_TOKEN_QUERY",
    "DEFAULT_ALLOWED_ORIGINS",
    "_MAX_UPLOAD_BYTES",
    "_document_ext",
    "build_app",
]
