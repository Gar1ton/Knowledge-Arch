"""图表识图（Vision）与联网工具 / 外部捕获 HTTP 路由。"""

from __future__ import annotations

from aiohttp import web

from server.routes.common import _api, _json_body, _mw_logger


async def handle_vision_status(request: web.Request) -> web.Response:
    from engine.figures.api_vision import VisionUnavailableError

    collection = request.query.get("collection") or None
    try:
        return web.json_response(await _api(request).get_vision_status(collection))
    except VisionUnavailableError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=404)



async def handle_vision_build(request: web.Request) -> web.Response:
    from engine.figures.api_vision import VisionUnavailableError

    body = await request.json() if request.can_read_body else {}
    collection = body.get("collection") if isinstance(body, dict) else None
    _mw_logger.info("Figure recognition requested: collection=%r", collection)
    try:
        job = await _api(request).start_vision_build(collection or None)
        return web.json_response({"status": "started", "job": job})
    except VisionUnavailableError as exc:
        _mw_logger.warning("Figure recognition rejected: %s", exc)
        return web.json_response({"status": "error", "message": str(exc)}, status=409)



async def handle_vision_build_active(request: web.Request) -> web.Response:
    return web.json_response({"job": _api(request).get_active_vision_job()})



async def handle_vision_build_cancel(request: web.Request) -> web.Response:
    return web.json_response({"job": await _api(request).cancel_vision_build()})



async def handle_vision_test(request: web.Request) -> web.Response:
    return web.json_response(await _api(request).test_vision_model())



async def handle_document_figures(request: web.Request) -> web.Response:
    doc_id = request.match_info["doc_id"]
    return web.json_response(
        {"figures": await _api(request).list_document_figures_public(doc_id)}
    )



async def handle_tools_list(request: web.Request) -> web.Response:
    """GET /api/tools — 联网工具的声明、开关、是否就绪与最近状态（工具面板与 AI 助手用）。"""
    try:
        return web.json_response({"tools": _api(request).list_tools()})
    except RuntimeError as exc:
        return web.json_response({"status": "unavailable", "message": str(exc)}, status=503)



async def handle_tools_recent_calls(request: web.Request) -> web.Response:
    """GET /api/tools/calls?limit=50 — 最近的工具调用（跨运行，新的在前）。"""
    try:
        limit = int(request.query.get("limit", "50"))
    except ValueError:
        limit = 50
    calls = await _api(request).recent_tool_calls(min(max(limit, 1), 200))
    return web.json_response({"calls": calls})



async def handle_tool_call(request: web.Request) -> web.Response:
    """POST /api/tools/{name}/call {arguments, capture_id?, question?, conversation_id?, actor?}

    必须带 user_approved=true：AI 助手先问过用户才能联网（skill 的「先问再查」）；工具面板的
    试调用由用户按「调用」发起，同样带上。
    """
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "JSON object required"}, status=400)
    if body.get("user_approved") is not True:
        return web.json_response(
            {"status": "approval_required",
             "message": "Ask the user before calling external tools."}, status=403)
    arguments = body.get("arguments") or {}
    if not isinstance(arguments, dict):
        return web.json_response({"error": "arguments must be an object"}, status=400)
    try:
        result = await _api(request).call_tool(
            request.match_info["name"], arguments,
            capture_id=str(body.get("capture_id") or ""),
            question=str(body.get("question") or ""),
            conversation_id=str(body.get("conversation_id") or ""),
            actor=str(body.get("actor") or "agent"),
        )
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    except RuntimeError as exc:
        return web.json_response({"status": "unavailable", "message": str(exc)}, status=503)
    return web.json_response(result)



async def handle_tool_cite(request: web.Request) -> web.Response:
    """POST /api/tools/cite {capture_id, call, passage, title, ...} — 登记一条引用（逐字核对）。"""
    body = await _json_body(request)
    if body is None or not str(body.get("capture_id") or "").strip():
        return web.json_response({"error": "capture_id is required"}, status=400)
    try:
        result = await _api(request).cite_tool(str(body["capture_id"]).strip(), body)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=404)
    except RuntimeError as exc:
        return web.json_response({"status": "unavailable", "message": str(exc)}, status=503)
    return web.json_response(result)



async def handle_external_capture(request: web.Request) -> web.Response:
    """GET /api/external/captures/{capture_id} — 回答「来源」栏的详情。"""
    try:
        result = await _api(request).get_external_capture(request.match_info["capture_id"])
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=404)
    return web.json_response(result)



async def handle_external_capture_placement(request: web.Request) -> web.Response:
    """POST /api/external/captures/{capture_id}/placement — 按用户集合树归类。

    在来源栏第一次打开「体系」时才调用；已归类的文献不再调用模型。
    """
    try:
        result = await _api(request).place_external_capture(request.match_info["capture_id"])
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=404)
    return web.json_response(result)



async def handle_external_capture_export(request: web.Request) -> web.Response:
    """POST /api/external/captures/{capture_id}/export {folder} — 导出 CSV + JSON 到所选文件夹。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    folder = str((body or {}).get("folder") or "").strip()
    if not folder:
        return web.json_response({"error": "folder is required"}, status=400)
    try:
        result = await _api(request).export_external_capture(
            request.match_info["capture_id"], folder)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    return web.json_response(result)



def register_vision_tools_routes(app: web.Application) -> None:
    app.router.add_get("/api/documents/{doc_id}/figures", handle_document_figures)
    app.router.add_get("/api/vision/status", handle_vision_status)
    app.router.add_post("/api/vision/build", handle_vision_build)
    app.router.add_get("/api/vision/build/active", handle_vision_build_active)
    app.router.add_post("/api/vision/build/cancel", handle_vision_build_cancel)
    app.router.add_post("/api/vision/test", handle_vision_test)
    app.router.add_get("/api/tools", handle_tools_list)
    app.router.add_get("/api/tools/calls", handle_tools_recent_calls)
    app.router.add_post("/api/tools/cite", handle_tool_cite)
    app.router.add_post("/api/tools/{name}/call", handle_tool_call)
    app.router.add_get("/api/external/captures/{capture_id}", handle_external_capture)
    app.router.add_post(
        "/api/external/captures/{capture_id}/placement",
        handle_external_capture_placement,
    )
    app.router.add_post(
        "/api/external/captures/{capture_id}/export",
        handle_external_capture_export,
    )
