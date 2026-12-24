"""LightRAG 知识图谱构建与状态 HTTP 路由。"""

from __future__ import annotations

from aiohttp import web

from server.routes.common import _api, _mw_logger


async def handle_graph_build_estimate(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    collection = body.get("collection") if isinstance(body, dict) else None
    try:
        result = await _api(request).estimate_graph_build(collection)
        return web.json_response(result)
    except Exception as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=500)



async def handle_graph_build(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    collection = body.get("collection") if isinstance(body, dict) else None
    confirmed = bool(body.get("confirmed")) if isinstance(body, dict) else False
    _mw_logger.info("Graph build requested: collection=%r confirmed=%s", collection, confirmed)
    try:
        result = await _api(request).build_graph(collection, confirmed=confirmed)
        return web.json_response(result)
    except ValueError as exc:
        _mw_logger.warning("Graph build rejected: %s", exc)
        return web.json_response({"status": "error", "message": str(exc)}, status=400)



async def handle_codex_graph_build(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    collection = body.get("collection") if isinstance(body, dict) else None
    confirmed = bool(body.get("confirmed")) if isinstance(body, dict) else False
    try:
        return web.json_response(
            await _api(request).build_graph_with_codex(collection, confirmed=confirmed)
        )
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    except RuntimeError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=409)



async def handle_codex_graph_next(request: web.Request) -> web.Response:
    try:
        return web.json_response(
            await _api(request).get_next_codex_graph_task(request.match_info["job_id"])
        )
    except KeyError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=404)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)



async def handle_codex_graph_submit(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    if not isinstance(body, dict) or not isinstance(body.get("result"), dict):
        return web.json_response(
            {"status": "error", "message": "task_id and result object are required"},
            status=400,
        )
    task_id = str(body.get("task_id") or "")
    if not task_id:
        return web.json_response(
            {"status": "error", "message": "task_id and result object are required"},
            status=400,
        )
    try:
        return web.json_response(
            await _api(request).submit_codex_graph_task(
                request.match_info["job_id"], task_id, body["result"]
            )
        )
    except KeyError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=404)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    except Exception as exc:
        _mw_logger.error("Codex graph task submission failed: %s", exc, exc_info=True)
        return web.json_response({"status": "error", "message": str(exc)}, status=500)



async def handle_codex_graph_retry(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    task_id = str(body.get("task_id") or "") if isinstance(body, dict) else ""
    if not task_id:
        return web.json_response(
            {"status": "error", "message": "task_id is required"}, status=400
        )
    try:
        return web.json_response(
            await _api(request).retry_codex_graph_task(
                request.match_info["job_id"], task_id
            )
        )
    except KeyError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=404)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)



async def handle_graph_build_job(request: web.Request) -> web.Response:
    result = await _api(request).get_graph_build_job(request.match_info["job_id"])
    if result is None:
        return web.json_response({"status": "error", "message": "job not found"}, status=404)
    return web.json_response(result)



async def handle_graph_build_active(request: web.Request) -> web.Response:
    result = await _api(request).get_active_build_job()
    return web.json_response({"job": result})



async def handle_graph_build_history(request: web.Request) -> web.Response:
    collection = request.rel_url.query.get("collection") or None
    result = await _api(request).get_build_job_history(collection)
    return web.json_response({"jobs": result})



async def handle_graph_build_pause(request: web.Request) -> web.Response:
    job_id = request.match_info["job_id"]
    try:
        await _api(request).pause_build_job(job_id)
        return web.json_response({"status": "paused"})
    except KeyError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=404)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)



async def handle_graph_build_resume(request: web.Request) -> web.Response:
    job_id = request.match_info["job_id"]
    try:
        await _api(request).resume_build_job(job_id)
        return web.json_response({"status": "resumed"})
    except KeyError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=404)



async def handle_graph_build_cancel(request: web.Request) -> web.Response:
    job_id = request.match_info["job_id"]
    body = await request.json() if request.can_read_body else {}
    cleanup = bool(body.get("cleanup", True)) if isinstance(body, dict) else True
    try:
        result = await _api(request).cancel_build_job(job_id, cleanup=cleanup)
        return web.json_response(result)
    except KeyError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=404)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)



async def handle_graph_stats(request: web.Request) -> web.Response:
    """GET /api/graph/stats — 图谱摘要统计（实体数、关系数、涉及集合数）。"""
    try:
        result = await _api(request).get_graph_stats()
        return web.json_response(result)
    except Exception as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=500)



async def handle_lightrag_readiness(request: web.Request) -> web.Response:
    """GET /api/lightrag/readiness?collection= — 该集合的图谱能否用于检索（决定聊天图谱档位）。"""
    collection = request.query.get("collection", "")
    return web.json_response(await _api(request).get_lightrag_readiness(collection))



def register_graph_routes(app: web.Application) -> None:
    app.router.add_post("/api/graph/build/estimate", handle_graph_build_estimate)
    app.router.add_post("/api/graph/build", handle_graph_build)
    app.router.add_post("/api/graph/codex-build", handle_codex_graph_build)
    app.router.add_get("/api/graph/codex-build/{job_id}/next", handle_codex_graph_next)
    app.router.add_post("/api/graph/codex-build/{job_id}/submit", handle_codex_graph_submit)
    app.router.add_post("/api/graph/codex-build/{job_id}/retry", handle_codex_graph_retry)
    app.router.add_get("/api/graph/build/active", handle_graph_build_active)
    app.router.add_get("/api/graph/build/history", handle_graph_build_history)
    app.router.add_get("/api/graph/build/{job_id}", handle_graph_build_job)
    app.router.add_post("/api/graph/build/{job_id}/pause", handle_graph_build_pause)
    app.router.add_post("/api/graph/build/{job_id}/resume", handle_graph_build_resume)
    app.router.add_post("/api/graph/build/{job_id}/cancel", handle_graph_build_cancel)
    app.router.add_get("/api/graph/stats", handle_graph_stats)
    app.router.add_get("/api/lightrag/readiness", handle_lightrag_readiness)
