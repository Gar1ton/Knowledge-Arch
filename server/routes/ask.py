"""问答、证据查询、对话历史与控制台范围状态 HTTP 路由。"""

from __future__ import annotations

from aiohttp import web

from server.routes.common import (
    _api,
    _fulltext_confirmation_payload,
    _parse_int,
)


async def handle_ask_progress(request: web.Request) -> web.Response:
    """GET /api/ask/progress/{cid} — 轮询指定对话的召回进度。"""
    cid = request.match_info.get("cid", "")
    progress = _api(request).get_ask_progress(cid)
    if progress is None:
        return web.json_response({"error": "not found"}, status=404)
    return web.json_response(progress)



async def handle_chat_history_get(request: web.Request) -> web.Response:
    """GET /api/chat/history?conversation_id=<id> — 返回某会话的聊天记录。"""
    cid = request.query.get("conversation_id", "").strip()
    if not cid:
        return web.json_response({"error": "conversation_id required"}, status=400)
    messages = await _api(request).get_chat_history(cid)
    return web.json_response({"messages": messages})



async def handle_chat_history_clear(request: web.Request) -> web.Response:
    """DELETE /api/chat/history?conversation_id=<id> — 清除某会话的聊天记录。"""
    cid = request.query.get("conversation_id", "").strip()
    if not cid:
        return web.json_response({"error": "conversation_id required"}, status=400)
    preserve_locked = request.query.get("preserve_locked", "").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    # 会先中断该会话进行中的回答；cancelled 告诉前端这次清空是否打断了回答。
    cancelled = await _api(request).clear_chat_history(cid, preserve_locked=preserve_locked)
    return web.json_response({"status": "ok", "cancelled": cancelled})



async def handle_chat_message_lock(request: web.Request) -> web.Response:
    """PATCH /api/chat/history/{convId}/messages/{msgIdx}/lock — 锁定/取消锁定消息。"""
    conv_id = request.match_info["conv_id"]
    try:
        msg_idx = int(request.match_info["msg_idx"])
    except ValueError:
        return web.json_response({"error": "msgIdx must be an integer"}, status=400)
    body = await request.json() if request.can_read_body else {}
    locked = bool(body.get("locked", True)) if isinstance(body, dict) else True
    message = await _api(request).set_chat_message_locked(conv_id, msg_idx, locked)
    if message is None:
        return web.json_response({"error": "message not found"}, status=404)
    return web.json_response(message)



async def handle_console_scope_state_get(request: web.Request) -> web.Response:
    scope_type = request.query.get("scope_type", "").strip()
    scope_key = request.query.get("scope_key", "").strip()
    if not scope_type or not scope_key:
        return web.json_response({"error": "scope_type and scope_key required"}, status=400)
    state = await _api(request).get_console_scope_state(scope_type, scope_key)
    if state is None:
        return web.json_response({"error": "scope state not found"}, status=404)
    return web.json_response(state)



async def handle_console_scope_state_upsert(request: web.Request) -> web.Response:
    body = await request.json() if request.can_read_body else {}
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid JSON"}, status=400)
    scope_type = str(body.get("scope_type") or "").strip()
    scope_key = str(body.get("scope_key") or "").strip()
    if not scope_type or not scope_key:
        return web.json_response({"error": "scope_type and scope_key required"}, status=400)
    payload = body.get("payload")
    state = await _api(request).upsert_console_scope_state(
        scope_type,
        scope_key,
        selected_collection=str(body.get("selected_collection") or ""),
        selected_doc_id=str(body.get("selected_doc_id") or ""),
        note_doc_id=str(body.get("note_doc_id") or ""),
        right_panel=str(body.get("right_panel") or ""),
        reading_mode=str(body.get("reading_mode") or ""),
        payload=payload if isinstance(payload, dict) else {},
    )
    return web.json_response(state)



async def handle_ask(request: web.Request) -> web.Response:
    """POST /api/ask — Ask Agent：检索 + LLM 答案生成。"""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    question = (body.get("question") or "").strip()
    if not question:
        return web.json_response({"error": "question required"}, status=400)
    collection = body.get("collection") or None
    top_k = _parse_int(body.get("top_k"), "top_k", 6, 1, 20)
    conversation_id = body.get("conversation_id") or None
    retrieval_mode = body.get("retrieval_mode") or "default"
    use_english_retrieval = bool(body.get("use_english_retrieval") or False)
    use_context = bool(body.get("use_context") or False)
    # 缺省 = 保持模型默认的思考；前端「模型思考」开关关掉时传 false。
    model_thinking = body.get("model_thinking", True) is not False
    answer_language = str(body.get("answer_language") or "auto")
    # doc_id：全文模式读整篇；其他模式把检索限定在这一篇（见 KnowledgeRepositoryApi.ask）。
    # confirmed 只服务于 retrieval_mode="fulltext"。
    doc_id = str(body.get("doc_id") or "") or None
    confirmed = bool(body.get("confirmed") or False)
    from engine.api import (
        AskCancelledError,
        AskTaskTimeoutError,
        FullTextConfirmationRequiredError,
        FullTextDocumentUnavailableError,
        FullTextGenerationFailedError,
        GraphMixedQueryError,
        LightRAGNotReadyError,
    )

    try:
        result = await _api(request).ask(
            question=question,
            collection=collection,
            top_k=top_k,
            conversation_id=conversation_id,
            retrieval_mode=retrieval_mode,
            use_english_retrieval=use_english_retrieval,
            use_context=use_context,
            model_thinking=model_thinking,
            answer_language=answer_language,
            doc_id=doc_id,
            confirmed=confirmed,
            external=body.get("external") is True,
            scope_type=str(body.get("scope_type") or ""),
            scope_key=str(body.get("scope_key") or ""),
            scope_library_id=str(body.get("scope_library_id") or ""),
        )
    except FullTextConfirmationRequiredError as exc:
        # 409 不是失败，是一次询问：正文超过确认阈值，前端据此弹窗，用户同意后带
        # confirmed=true 重发同一请求。此时后端尚未调用 LLM、尚未写任何 chat_history。
        return web.json_response(_fulltext_confirmation_payload(exc), status=409)
    except FullTextDocumentUnavailableError as exc:
        return web.json_response(
            {
                "status": "fulltext_document_unavailable",
                "message": str(exc),
                "doc_id": exc.doc_id,
                "reason": exc.reason,
            },
            status=404,
        )
    except FullTextGenerationFailedError as exc:
        return web.json_response(
            {
                "status": "fulltext_generation_failed",
                "message": exc.reason,
                "doc_id": exc.doc_id,
                "total_chars": exc.total_chars,
            },
            status=502,
        )
    except LightRAGNotReadyError as exc:
        return web.json_response(
            {
                "status": "lightrag_not_ready",
                "message": exc.reason,
                "collection": exc.collection,
                "build_available": exc.build_available,
            },
            status=409,
        )
    except GraphMixedQueryError as exc:
        return web.json_response(
            {
                "status": f"{exc.mode}_failed",
                "message": exc.reason,
                "collection": exc.collection,
            },
            status=502,
        )
    except AskTaskTimeoutError as exc:
        # 202：请求仍在后台运行（未取消），不是失败——前端据此改为轮询
        # /api/ask/progress + /api/chat/history 找回迟到的答案，而不是弹错误后放弃。
        return web.json_response(
            {
                "status": "ask_task_timeout",
                "message": str(exc),
                "conversation_id": exc.conversation_id,
                "timeout_seconds": exc.timeout_seconds,
            },
            status=202,
        )
    except AskCancelledError as exc:
        # 409：这次提问被清空聊天中断，任务已取消、不会写库；前端已放弃这次请求，不必补轮询。
        return web.json_response(
            {
                "status": "ask_cancelled",
                "message": str(exc),
                "conversation_id": exc.conversation_id,
            },
            status=409,
        )
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    return web.json_response(result)



async def handle_ask_evidence(request: web.Request) -> web.Response:
    """POST /api/ask/evidence — Codex 分档召回证据；不调用插件 LLM。"""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON object required"}, status=400)
    question = str(body.get("question") or "").strip()
    raw_queries = body.get("queries")
    if raw_queries is None:
        queries = None
    elif isinstance(raw_queries, list) and all(isinstance(item, str) for item in raw_queries):
        queries = list(raw_queries)
    else:
        return web.json_response({"error": "queries must be a list of strings"}, status=400)
    try:
        result = await _api(request).retrieve_agent_evidence(
            question=question,
            queries=queries,
            collection=str(body.get("collection") or "") or None,
            retrieval_mode=str(body.get("retrieval_mode") or "default"),
            round_number=_parse_int(body.get("round"), "round", 1, 1, 20),
            scope_type=str(body.get("scope_type") or ""),
            scope_key=str(body.get("scope_key") or ""),
            scope_library_id=str(body.get("scope_library_id") or ""),
        )
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    except RuntimeError as exc:
        return web.json_response({"status": "unavailable", "message": str(exc)}, status=503)
    return web.json_response(result)



def register_ask_routes(app: web.Application) -> None:
    app.router.add_get("/api/ask/progress/{cid}", handle_ask_progress)
    app.router.add_post("/api/ask/evidence", handle_ask_evidence)
    app.router.add_post("/api/ask", handle_ask)
    app.router.add_get("/api/console/scope-state", handle_console_scope_state_get)
    app.router.add_put("/api/console/scope-state", handle_console_scope_state_upsert)
    app.router.add_patch("/api/console/scope-state", handle_console_scope_state_upsert)
    app.router.add_get("/api/chat/history", handle_chat_history_get)
    app.router.add_delete("/api/chat/history", handle_chat_history_clear)
    app.router.add_patch(
        "/api/chat/history/{conv_id}/messages/{msg_idx}/lock", handle_chat_message_lock
    )
