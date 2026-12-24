"""配置、设置项、模型供应商连接与服务重启 HTTP 路由。"""

from __future__ import annotations

from aiohttp import web

from server.routes.agent import (
    after_setting_change,
    guard_secret_fields,
    guard_secret_setting,
)
from server.routes.common import (
    _api,
    _json_body,
    _mw_logger,
    _reserved,
    _settings_error,
)


async def handle_effective_config(request: web.Request) -> web.Response:
    return await _reserved(_api(request).get_effective_config(), "v0.8.0")



async def handle_update_config(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    if not isinstance(body, dict):
        return web.json_response({"status": "error", "message": "Invalid JSON body"}, status=400)
    section = body.get("section")
    key = body.get("key")
    value = body.get("value")
    if not section or not key:
        return web.json_response(
            {"status": "error", "message": "Missing section or key"}, status=400
        )

    _mw_logger.info("Config update: section=%s key=%s", section, key)

    async def _update():
        return await _api(request).update_config_value(section, key, value)

    try:
        resp = await _reserved(_update(), "v0.10.0")
        _mw_logger.info("Config update success: %s.%s", section, key)
        return resp
    except ValueError as exc:
        _mw_logger.warning("Config update rejected [%s.%s]: %s", section, key, exc)
        return web.json_response({"status": "error", "message": str(exc)}, status=400)



async def handle_settings_schema(request: web.Request) -> web.Response:
    try:
        return web.json_response(_api(request).get_settings_schema(request.query.get("home")))
    except RuntimeError as exc:
        return _settings_error(exc)



async def handle_settings_patch(request: web.Request) -> web.Response:
    body = await _json_body(request)
    if body is None or not isinstance(body.get("key"), str):
        return web.json_response({"status": "error", "message": "key required"}, status=400)
    denied = guard_secret_setting(request, body["key"])
    if denied is not None:
        return denied
    try:
        result = await _api(request).update_setting(body["key"], body.get("value"))
    except (ValueError, RuntimeError) as exc:
        return _settings_error(exc)
    after_setting_change(request, body["key"], body.get("value"))
    return web.json_response(result)



async def handle_providers_list(request: web.Request) -> web.Response:
    try:
        return web.json_response(_api(request).list_providers())
    except RuntimeError as exc:
        return _settings_error(exc)



async def handle_providers_create(request: web.Request) -> web.Response:
    body = await _json_body(request)
    if body is None:
        return web.json_response({"status": "error", "message": "invalid JSON body"}, status=400)
    denied = guard_secret_fields(request, body)
    if denied is not None:
        return denied
    try:
        return web.json_response(_api(request).create_provider(body), status=201)
    except (ValueError, TypeError, RuntimeError) as exc:
        return _settings_error(ValueError(str(exc)) if isinstance(exc, TypeError) else exc)



async def handle_providers_patch(request: web.Request) -> web.Response:
    body = await _json_body(request)
    if body is None:
        return web.json_response({"status": "error", "message": "invalid JSON body"}, status=400)
    denied = guard_secret_fields(request, body)
    if denied is not None:
        return denied
    try:
        return web.json_response(
            await _api(request).update_provider(request.match_info["provider_id"], body)
        )
    except (KeyError, ValueError, RuntimeError) as exc:
        return _settings_error(exc)



async def handle_providers_delete(request: web.Request) -> web.Response:
    try:
        return web.json_response(
            _api(request).delete_provider(request.match_info["provider_id"])
        )
    except (KeyError, ValueError, RuntimeError) as exc:
        return _settings_error(exc)



async def handle_providers_test(request: web.Request) -> web.Response:
    try:
        return web.json_response(
            await _api(request).test_provider(request.match_info["provider_id"])
        )
    except (KeyError, RuntimeError) as exc:
        return _settings_error(exc)



async def handle_providers_models(request: web.Request) -> web.Response:
    try:
        return web.json_response(
            await _api(request).refresh_provider_models(request.match_info["provider_id"])
        )
    except (KeyError, RuntimeError) as exc:
        return _settings_error(exc)



async def handle_service_restart(request: web.Request) -> web.Response:
    _mw_logger.info("Plugin soft restart requested")
    try:
        result = await _api(request).restart_service()
        return web.json_response(result)
    except Exception as exc:  # noqa: BLE001
        _mw_logger.error("Service restart failed to schedule: %s", exc, exc_info=True)
        return web.json_response({"status": "error", "message": str(exc)}, status=503)



async def handle_test_embedding(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    base_url = body.get("base_url", "https://api.openai.com/v1")
    model_name = body.get("model_name", "")
    result = await _api(request).test_embedding_connection(base_url, model_name)
    return web.json_response(result)



def register_settings_routes(app: web.Application) -> None:
    app.router.add_get("/api/config/effective", handle_effective_config)
    app.router.add_post("/api/config/update", handle_update_config)
    app.router.add_get("/api/settings/schema", handle_settings_schema)
    app.router.add_patch("/api/settings", handle_settings_patch)
    app.router.add_get("/api/providers", handle_providers_list)
    app.router.add_post("/api/providers", handle_providers_create)
    app.router.add_patch("/api/providers/{provider_id}", handle_providers_patch)
    app.router.add_delete("/api/providers/{provider_id}", handle_providers_delete)
    app.router.add_post("/api/providers/{provider_id}/test", handle_providers_test)
    app.router.add_post("/api/providers/{provider_id}/models", handle_providers_models)
    app.router.add_post("/api/service/restart", handle_service_restart)
    app.router.add_post("/api/config/test-embedding", handle_test_embedding)
