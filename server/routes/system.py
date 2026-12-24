"""健康检查、停机、系统信息、本地模型、依赖管理与日志 HTTP 路由。"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, cast

from aiohttp import web

from server.routes.common import (
    _APP_VERSION_KEY,
    _LOG_HANDLER_KEY,
    _SHUTDOWN_KEY,
    _api,
    _mw_logger,
)

if TYPE_CHECKING:
    from engine.common.log_capture import MemoryLogHandler


async def handle_health(request: web.Request) -> web.Response:
    """存活探测：桌面壳在 KA_READY 之后与重启服务后轮询它。"""
    return web.json_response({"status": "ok"})



async def handle_shutdown(request: web.Request) -> web.Response:
    """请求后端有序退出（停定时任务 → 刷盘 Milvus → 关库）；实际退出由进程薄壳完成。"""
    callback = request.app[_SHUTDOWN_KEY]
    if not callable(callback):
        return web.json_response({"error": "shutdown is not supported here"}, status=501)
    callback()
    return web.json_response({"status": "shutting_down"}, status=202)



async def handle_system_info(request: web.Request) -> web.Response:
    """GET /api/system/info — 返回后端运行环境信息与应用版本（调试面板、偏好设置的版本行用）。"""
    try:
        info = _api(request).get_system_info()
        return web.json_response({**info, "app_version": request.app[_APP_VERSION_KEY]})
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=500)



async def handle_model_runtime(request: web.Request) -> web.Response:
    """GET /api/system/models — 本地模型驻留状态 + 尽力而为的显存读数（模型面板轮询）。"""
    try:
        return web.json_response(await _api(request).get_model_runtime())
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=500)



async def handle_model_unload(request: web.Request) -> web.Response:
    """POST /api/system/models/unload — 立即卸载本地模型并清空显存缓存。

    body: `{"kinds": ["embedding", "rerank"]}`，缺省或空表示全部。
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    raw_kinds = body.get("kinds") if isinstance(body, dict) else None
    kinds = [str(k) for k in raw_kinds] if isinstance(raw_kinds, list) else None
    try:
        return web.json_response(await _api(request).unload_models(kinds))
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=500)



async def handle_fs_browse(request: web.Request) -> web.Response:
    """GET /api/fs/browse?path=<abs_path> — 列出指定绝对路径下的子目录（供文件夹选择器使用）。"""
    import os
    raw_path = request.query.get("path", "").strip()
    if not raw_path:
        raw_path = str(os.path.expanduser("~"))
    def _list_dirs(path: str) -> list[str]:
        entries = []
        with os.scandir(path) as it:
            for entry in sorted(it, key=lambda e: e.name.lower()):
                if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."):
                    entries.append(entry.name)
        return entries

    try:
        target = os.path.realpath(os.path.expanduser(raw_path))
        if not os.path.isdir(target):
            return web.json_response({"error": "not a directory"}, status=400)
        # to_thread：scandir 超大目录（如网络盘）是同步 IO，不能占住事件循环。
        entries = await asyncio.to_thread(_list_dirs, target)
        parent = str(os.path.dirname(target)) if target != os.path.dirname(target) else None
        return web.json_response({"path": target, "parent": parent, "dirs": entries})
    except PermissionError:
        return web.json_response({"error": "permission denied"}, status=403)
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=500)



async def handle_list_local_models(request: web.Request) -> web.Response:
    """GET /api/models/local — 列出 HuggingFace 缓存中的本地模型。"""
    try:
        return web.json_response(_api(request).list_local_embedding_models())
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=500)



async def handle_delete_local_model(request: web.Request) -> web.Response:
    """DELETE /api/models/local/{name} — 删除本地缓存模型（name 经 URL 编码）。"""
    from urllib.parse import unquote

    raw = request.match_info.get("name", "")
    model_name = unquote(raw)
    try:
        result = _api(request).delete_local_embedding_model(model_name)
        return web.json_response(result)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except FileNotFoundError as exc:
        return web.json_response({"error": str(exc)}, status=404)
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=500)



async def handle_capabilities(request: web.Request) -> web.Response:
    """GET /api/capabilities — 数据流各环节状态 + 依赖状态 + 诊断（向导页唯一数据源）。"""
    try:
        return web.json_response(await _api(request).get_capabilities())
    except NotImplementedError as exc:
        return web.json_response({"error": str(exc)}, status=503)
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=500)



async def handle_dependencies(request: web.Request) -> web.Response:
    """GET /api/dependencies — 列出可选依赖的安装/版本状态。"""
    try:
        return web.json_response({"dependencies": _api(request).list_dependencies()})
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=500)



async def handle_dependency_install(request: web.Request) -> web.Response:
    """POST /api/dependencies/install — 一键安装清单内依赖（仅白名单），输出转发到日志。"""
    body = await request.json() if request.can_read_body else {}
    package = body.get("package") if isinstance(body, dict) else None
    if not package:
        return web.json_response({"status": "error", "message": "Missing package"}, status=400)
    _mw_logger.info("Dependency install requested: %s", package)
    try:
        result = await _api(request).install_dependency(package)
        status = 200 if result.get("status") == "ok" else 500
        return web.json_response(result, status=status)
    except ValueError as exc:  # 白名单外包名
        _mw_logger.warning("Dependency install rejected: %s", exc)
        return web.json_response({"status": "error", "message": str(exc)}, status=400)



async def handle_dependency_recheck(request: web.Request) -> web.Response:
    """POST /api/dependencies/recheck — 清 import 缓存后重新探测并返回最新状态。"""
    try:
        return web.json_response(await _api(request).recheck_dependencies())
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=500)



async def handle_log_event(request: web.Request) -> web.Response:
    """POST /api/logs/events — 接收前端 toast 等非 logging 运行事件。"""
    handler = cast("MemoryLogHandler | None", request.app.get(_LOG_HANDLER_KEY))
    body = await request.json() if request.can_read_body else {}
    if not isinstance(body, dict):
        return web.json_response({"status": "error", "message": "Invalid JSON body"}, status=400)
    if handler is not None:
        event_type = str(body.get("type") or "info")
        status = "error" if event_type == "error" else "ok" if event_type == "ok" else "info"
        level = "ERROR" if event_type == "error" else "INFO"
        handler.add_event(
            source="frontend",
            category="toast",
            operation="notify",
            status=status,
            level=level,
            msg=str(body.get("message") or ""),
            metadata={
                "route": str(body.get("route") or ""),
                "toast_type": event_type,
            },
        )
    return web.json_response({"status": "ok"})



async def handle_logs(request: web.Request) -> web.Response:
    """GET /api/logs?after=<float>&limit=<int> — 返回内存日志缓冲区中的最新日志行。"""
    handler = cast("MemoryLogHandler | None", request.app.get(_LOG_HANDLER_KEY))
    if handler is None:
        return web.json_response(
            {
                "lines": [],
                "server_ts": time.time(),
                "oldest_seq": 0,
                "latest_seq": 0,
                "dropped_count": 0,
            }
        )
    try:
        after_ts = float(request.query.get("after", "0"))
        after_seq_raw = request.query.get("after_seq")
        after_seq = int(after_seq_raw) if after_seq_raw is not None else None
        limit = min(int(request.query.get("limit", "200")), 2000)
        if after_seq is not None and after_seq < 0:
            raise ValueError
    except ValueError:
        return web.json_response({"error": "invalid params"}, status=400)
    batch = handler.get_batch(after_seq=after_seq, after_ts=after_ts, limit=limit)
    return web.json_response({**batch, "server_ts": time.time()})



def register_system_routes(app: web.Application) -> None:
    app.router.add_get("/api/health", handle_health)
    app.router.add_post("/api/shutdown", handle_shutdown)
    app.router.add_get("/api/system/info", handle_system_info)
    app.router.add_get("/api/system/models", handle_model_runtime)
    app.router.add_post("/api/system/models/unload", handle_model_unload)
    app.router.add_get("/api/fs/browse", handle_fs_browse)
    app.router.add_get("/api/models/local", handle_list_local_models)
    app.router.add_delete("/api/models/local/{name}", handle_delete_local_model)
    app.router.add_get("/api/capabilities", handle_capabilities)
    app.router.add_get("/api/dependencies", handle_dependencies)
    app.router.add_post("/api/dependencies/install", handle_dependency_install)
    app.router.add_post("/api/dependencies/recheck", handle_dependency_recheck)
    app.router.add_get("/api/logs", handle_logs)
    app.router.add_post("/api/logs/events", handle_log_event)
