"""Notion 同步、Zotero 同步与 R2 备份恢复 HTTP 路由。"""

from __future__ import annotations

from aiohttp import web

from server.routes.common import _api, _mw_logger, _reserved


async def handle_sync(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    target = request.match_info.get("target", "all")
    doc_ids = body.get("doc_ids") if isinstance(body, dict) else None
    _mw_logger.info("Sync requested: target=%s", target)
    return await _reserved(_api(request).sync_documents(target, doc_ids), "v0.3.0 / v0.4.0")



async def handle_notion_init(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    parent_page_id = body.get("parent_page_id") if isinstance(body, dict) else None
    database_title = body.get("database_title") if isinstance(body, dict) else None
    result = await _api(request).initialize_notion_database(parent_page_id, database_title)
    status = 503 if result.get("status") == "unavailable" else 200
    return web.json_response(result, status=status)



async def handle_notion_status(request: web.Request) -> web.Response:
    return web.json_response(await _api(request).get_notion_push_status())



async def handle_notion_push_note(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    if not isinstance(body, dict):
        return web.json_response({"status": "error", "message": "Invalid request body"}, status=400)
    content = str(body.get("content", ""))
    tags = body.get("tags") if isinstance(body.get("tags"), list) else []
    citations = body.get("citations") if isinstance(body.get("citations"), list) else []
    result = await _api(request).push_note_to_notion(
        content,
        title=str(body.get("title", "")),
        tags=[str(t) for t in tags],
        citations=[str(c) for c in citations],
        source=str(body.get("source", "ask")),
        keep_local=bool(body.get("keep_local", False)),
    )
    status = 503 if result.get("status") == "unavailable" else 200
    return web.json_response(result, status=status)



async def handle_sync_status(request: web.Request) -> web.Response:
    return await _reserved(_api(request).get_sync_status(), "v0.3.0")



async def handle_notion_active(request: web.Request) -> web.Response:
    # 进度面板轮询：返回当前 running/partial/error 的 Notion 推送任务快照（无任务 → null）。
    return web.json_response({"job": _api(request).get_active_notion_sync_job()})



async def handle_zotero_config(request: web.Request) -> web.Response:
    return web.json_response(await _api(request).get_zotero_config())



async def handle_zotero_probe(request: web.Request) -> web.Response:
    return web.json_response(await _api(request).probe_zotero_local())



async def handle_zotero_server_key_post(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    if not isinstance(body, dict):
        return web.json_response({"status": "error", "message": "invalid JSON"}, status=400)
    api_key = str(body.get("api_key") or body.get("key") or "").strip()
    if not api_key:
        return web.json_response(
            {"status": "error", "message": "api_key is required"},
            status=400,
        )
    try:
        return web.json_response(await _api(request).save_zotero_server_key(api_key))
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    except Exception as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=500)



async def handle_zotero_server_key_delete(request: web.Request) -> web.Response:
    try:
        return web.json_response(await _api(request).delete_zotero_server_key())
    except Exception as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=500)



async def handle_zotero_account_change(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    change_id = str(body.get("change_id") or "") if isinstance(body, dict) else ""
    action = str(body.get("action") or "") if isinstance(body, dict) else ""
    try:
        return web.json_response(
            await _api(request).resolve_zotero_account_change(change_id, action)
        )
    except (ValueError, RuntimeError) as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    except Exception as exc:
        _mw_logger.error("Zotero account change failed: %s", exc, exc_info=True)
        return web.json_response({"status": "error", "message": str(exc)}, status=500)



async def handle_zotero_pull(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    incremental = bool(body.get("incremental", True)) if isinstance(body, dict) else True
    try:
        return web.json_response(await _api(request).sync_zotero_pull(incremental=incremental))
    except Exception as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=500)



async def handle_zotero_status(request: web.Request) -> web.Response:
    return web.json_response(await _api(request).get_zotero_sync_status())



async def handle_zotero_active(request: web.Request) -> web.Response:
    # 进度面板轮询：返回当前 running/partial/error 的同步任务快照（success/无任务 → null）。
    return web.json_response({"job": _api(request).get_active_zotero_sync_job()})



async def handle_backup(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    force = bool(body.get("force", False)) if isinstance(body, dict) else False
    return await _reserved(
        _api(request).backup_now(force=force, background=True), "v0.29.0"
    )



async def handle_restore(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    snapshot = body.get("snapshot") if isinstance(body, dict) else None
    auto_restart = bool(body.get("auto_restart", True)) if isinstance(body, dict) else True
    return await _reserved(
        _api(request).restore_from_backup(
            snapshot, auto_restart=auto_restart, background=True
        ),
        "v0.29.0",
    )



async def handle_r2_status(request: web.Request) -> web.Response:
    return web.json_response(await _api(request).get_r2_status())



async def handle_r2_job(request: web.Request) -> web.Response:
    return web.json_response({"job": _api(request).get_r2_job()})



def register_sync_routes(app: web.Application) -> None:
    app.router.add_post("/api/sync/{target}", handle_sync)
    app.router.add_post("/api/notion/init", handle_notion_init)
    app.router.add_post("/api/notion/push-note", handle_notion_push_note)
    app.router.add_get("/api/sync/notion/status", handle_notion_status)
    app.router.add_get("/api/sync/status", handle_sync_status)
    app.router.add_get("/api/sync/notion/active", handle_notion_active)
    app.router.add_get("/api/zotero/config", handle_zotero_config)
    app.router.add_get("/api/zotero/probe", handle_zotero_probe)
    app.router.add_post("/api/zotero/server-key", handle_zotero_server_key_post)
    app.router.add_delete("/api/zotero/server-key", handle_zotero_server_key_delete)
    app.router.add_post("/api/zotero/account-change", handle_zotero_account_change)
    app.router.add_post("/api/sync/zotero/pull", handle_zotero_pull)
    app.router.add_get("/api/sync/zotero/status", handle_zotero_status)
    app.router.add_get("/api/sync/zotero/active", handle_zotero_active)
    app.router.add_post("/api/backup", handle_backup)
    app.router.add_post("/api/restore", handle_restore)
    app.router.add_get("/api/r2/status", handle_r2_status)
    app.router.add_get("/api/r2/job", handle_r2_job)
