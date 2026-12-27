"""文档、集合、笔记、检索与索引重建 HTTP 路由。"""

from __future__ import annotations

import hashlib
import secrets
from pathlib import Path

from aiohttp import web

from server.routes.common import (
    _CHAR_OFFSET_CEILING,
    _UPLOAD_CHUNK_BYTES,
    _UPLOAD_DIR_KEY,
    _api,
    _chunk_dict,
    _collection_dict,
    _document_dict,
    _fulltext_confirmation_payload,
    _mw_logger,
    _query_flag,
    _query_int,
)


async def handle_list_collections(request: web.Request) -> web.Response:
    api = _api(request)
    cols = await api.list_collections()
    default_name = api.default_collection_name()
    counts = await api.collection_doc_counts()
    return web.json_response([_collection_dict(c, default_name, counts) for c in cols])



async def handle_create_collection(request: web.Request) -> web.Response:
    from engine.api import ReadOnlyError

    body = await request.json()
    name = (body.get("name") or "").strip()
    if not name:
        return web.json_response({"error": "name required"}, status=400)
    description = body.get("description", "")
    parent_key = (body.get("parent_key") or "").strip()
    try:
        coll_key = await _api(request).create_subcollection(
            name, parent_key=parent_key, description=description
        )
    except ReadOnlyError as exc:
        return web.json_response({"status": "read_only", "message": str(exc)}, status=403)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    return web.json_response(
        {"name": name, "description": description, "parent_key": parent_key, "coll_key": coll_key}
    )



async def handle_delete_collection(request: web.Request) -> web.Response:
    from engine.api import ReadOnlyError

    try:
        ok = await _api(request).delete_collection(request.match_info["name"])
    except ReadOnlyError as exc:
        return web.json_response({"status": "read_only", "message": str(exc)}, status=403)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    return web.json_response({"ok": ok}, status=200 if ok else 404)



async def handle_patch_collection(request: web.Request) -> web.Response:
    """按 coll_key 重命名 / 移动本地集合。body: {name?, parent_key?}。"""
    from engine.api import ReadOnlyError

    coll_key = request.match_info["coll_key"]
    body = await request.json()
    api = _api(request)
    try:
        if "name" in body and body["name"] is not None:
            await api.rename_collection(coll_key, str(body["name"]))
        if "parent_key" in body:
            await api.move_collection(coll_key, str(body.get("parent_key") or ""))
    except ReadOnlyError as exc:
        return web.json_response({"status": "read_only", "message": str(exc)}, status=403)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    return web.json_response({"ok": True})



async def handle_delete_collection_by_key(request: web.Request) -> web.Response:
    from engine.api import ReadOnlyError

    try:
        ok = await _api(request).delete_collection_by_key(request.match_info["coll_key"])
    except ReadOnlyError as exc:
        return web.json_response({"status": "read_only", "message": str(exc)}, status=403)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    return web.json_response({"ok": ok}, status=200 if ok else 404)



async def handle_list_documents(request: web.Request) -> web.Response:
    collection = request.query.get("collection") or None
    collection_key = request.query.get("collection_key") or None
    tag = request.query.get("tag") or None
    descendants = request.query.get("descendants") == "1"
    api = _api(request)
    if collection is not None and descendants:
        # 文档列表：与对话检索、图谱、识图同一批——集合 + 全部子集合，按归属表取，
        # 不看 documents.collection 旧列（Zotero 改过名的集合在旧列里留着已不存在的名字）。
        docs = await api.list_scope_documents(collection)
        if tag is not None:
            docs = [d for d in docs if tag in d.tags]
    elif collection_key is not None:
        # 仅本级文档（不递归后代）。
        docs = await api.list_documents_by_collection_key(collection_key, descendants=False)
        if tag is not None:
            docs = [d for d in docs if tag in d.tags]
    else:
        docs = await api.list_documents(collection=collection, tag=tag)
    return web.json_response([await _document_dict(api, d) for d in docs])



async def handle_upload_document(request: web.Request) -> web.Response:
    """multipart 上传：流式暂存（增量 sha256，内存 O(chunk)）→ 摄入插件托管原件库。"""
    reader = await request.multipart()
    collection = "default"
    import_id = ""  # 3.0.0：给「待补 PDF」的入库记录补文件（见 library_io_routes）
    tags: list[str] = []
    filename = "upload.bin"
    content_type = "application/octet-stream"
    upload_dir = request.app[_UPLOAD_DIR_KEY]
    upload_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = upload_dir / f".upload_{secrets.token_hex(8)}.part"
    hasher = hashlib.sha256()
    size_bytes = 0
    try:
        async for part in reader:
            if part.name == "file":
                # Path().name：剥掉客户端可控的路径分量，杜绝目录穿越。
                filename = Path(part.filename or filename).name or filename
                content_type = part.headers.get("Content-Type", content_type)
                with tmp_path.open("wb") as fh:
                    while True:
                        chunk = await part.read_chunk(_UPLOAD_CHUNK_BYTES)
                        if not chunk:
                            break
                        size_bytes += len(chunk)
                        import server.app as _app_mod

                        if size_bytes > _app_mod._MAX_UPLOAD_BYTES:
                            max_mb = _app_mod._MAX_UPLOAD_BYTES // (1024 * 1024)
                            return web.json_response(
                                {"error": f"file too large (max {max_mb} MB)"}, status=413
                            )
                        hasher.update(chunk)
                        fh.write(chunk)
            elif part.name == "collection":
                collection = (await part.text()).strip() or "default"
            elif part.name == "tags":
                tags = [t.strip() for t in (await part.text()).split(",") if t.strip()]
            elif part.name == "import_id":
                import_id = (await part.text()).strip()
        if size_bytes == 0:
            return web.json_response({"error": "empty file"}, status=400)

        _mw_logger.info("Upload: file=%r size=%d collection=%r", filename, size_bytes, collection)
        content_hash = hasher.hexdigest()
        dest = upload_dir / f"{content_hash[:16]}_{filename}"
        tmp_path.replace(dest)
    finally:
        tmp_path.unlink(missing_ok=True)

    if import_id:
        return await _attach_import_pdf(request, import_id, dest)
    try:
        doc_id = await _api(request).register_document(
            title=filename,
            file_path=str(dest),
            content_type=content_type,
            size_bytes=size_bytes,
            content_hash=content_hash,
            collection=collection,
            tags=tags,
        )
    except Exception as exc:
        dest.unlink(missing_ok=True)
        _mw_logger.error("Upload failed for %r: %s", filename, exc, exc_info=True)
        return web.json_response({"error": str(exc)}, status=500)
    doc = await _api(request).get_document(doc_id)
    if doc is None:
        dest.unlink(missing_ok=True)
        return web.json_response({"error": "document registration failed"}, status=500)
    try:
        if Path(doc.file_path).resolve() != dest.resolve():
            dest.unlink(missing_ok=True)
    except OSError as exc:
        _mw_logger.warning("Failed to remove upload staging file %s: %s", dest, exc)
    return web.json_response(await _document_dict(_api(request), doc))



async def _attach_import_pdf(request: web.Request, import_id: str, dest: Path) -> web.Response:
    """补 PDF：按入库记录里的文件名与集合入库；暂存文件用完即删。"""
    try:
        result = await _api(request).attach_import_pdf(import_id, dest)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    except RuntimeError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=503)
    finally:
        dest.unlink(missing_ok=True)
    return web.json_response(result)



async def handle_classify_document(request: web.Request) -> web.Response:
    from engine.api import ReadOnlyError

    body = await request.json()
    tags = body.get("tags")
    try:
        ok = await _api(request).classify_document(
            request.match_info["doc_id"],
            collection=body.get("collection"),
            tags=[str(t) for t in tags] if isinstance(tags, list) else None,
        )
    except ReadOnlyError as exc:
        return web.json_response({"status": "read_only", "message": str(exc)}, status=403)
    if not ok:
        return web.json_response({"error": "document not found"}, status=404)
    doc = await _api(request).get_document(request.match_info["doc_id"])
    if doc is None:
        return web.json_response({"error": "document not found"}, status=404)
    return web.json_response(await _document_dict(_api(request), doc))



async def handle_document_meta_patch(request: web.Request) -> web.Response:
    doc_id = request.match_info["doc_id"]
    body = await request.json()
    doc = await _api(request).update_document_meta(doc_id, body)
    if doc is None:
        return web.json_response({"error": "not found or not editable"}, status=404)
    return web.json_response(await _document_dict(_api(request), doc))



async def handle_delete_document(request: web.Request) -> web.Response:
    from engine.api import ReadOnlyError

    doc_id = request.match_info["doc_id"]
    _mw_logger.info("Delete document: doc_id=%s", doc_id)
    try:
        ok = await _api(request).delete_document(doc_id)
    except ReadOnlyError as exc:
        return web.json_response({"status": "read_only", "message": str(exc)}, status=403)
    return web.json_response({"ok": ok}, status=200 if ok else 404)



async def handle_reprocess_cleaning(request: web.Request) -> web.Response:
    """手动维护入口；默认只预览，复用已有鉴权与错误处理。"""
    body = await request.json()
    if not isinstance(body, dict):
        return web.json_response({"error": "body must be an object"}, status=400)
    dry_run = body.get("dry_run", True)
    if not isinstance(dry_run, bool):
        return web.json_response({"error": "dry_run must be a boolean"}, status=400)
    return web.json_response(await _api(request).reprocess_documents_with_stale_cleaning(
        dry_run=dry_run,
    ))



async def handle_document_footnotes(request: web.Request) -> web.Response:
    notes = await _api(request).get_document_footnotes(request.match_info["doc_id"])
    if notes is None:
        return web.json_response({"error": "document not found"}, status=404)
    return web.json_response(notes)



async def handle_reextract_document(request: web.Request) -> web.Response:
    doc_id = request.match_info["doc_id"]
    _mw_logger.info("Re-extract document: doc_id=%s", doc_id)
    try:
        result = await _api(request).reextract_document(doc_id)
    except FileNotFoundError as exc:
        return web.json_response({"status": "not_found", "message": str(exc)}, status=404)
    except ValueError as exc:
        return web.json_response({"status": "unsupported", "message": str(exc)}, status=400)
    except RuntimeError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=500)
    return web.json_response({"status": "ok", **result})



async def handle_document_content(request: web.Request) -> web.Response:
    doc_id = request.match_info["doc_id"]
    fmt = (request.query.get("format") or "md").lower()
    if fmt != "md":
        return web.json_response(
            {"error": "only format=md is supported; use /raw for pdf"},
            status=400,
        )
    try:
        content = await _api(request).get_document_markdown_content(doc_id)
    except FileNotFoundError as exc:
        return web.json_response({"error": str(exc)}, status=404)
    if content is None:
        return web.json_response({"error": "document not found"}, status=404)
    return web.Response(text=content, content_type="text/markdown", charset="utf-8")



async def handle_document_content_page(request: web.Request) -> web.Response:
    """GET 文档 Markdown 的单个字符页；供具备明确阅读意图的 agent 使用。

    v1.1.1：`max_chars` 不再有 40000 硬上限（旧实现是**静默夹取**，请求 6 万字会被悄悄砍到
    4 万，调用方毫不知情）。`max_chars=0` 表示读到文末；单次返回量超阈值且无 `confirmed`
    时返回 409，形状与 `/api/ask` 的全文确认门完全一致。
    """
    from engine.api import FullTextConfirmationRequiredError, FullTextDocumentUnavailableError

    doc_id = request.match_info["doc_id"]
    start = _query_int(request, "start", 0, 0, _CHAR_OFFSET_CEILING)
    max_chars = _query_int(request, "max_chars", 12000, 0, _CHAR_OFFSET_CEILING)
    try:
        result = await _api(request).get_document_markdown_page(
            doc_id,
            start=start,
            max_chars=max_chars,
            confirmed=_query_flag(request, "confirmed"),
        )
    except FullTextConfirmationRequiredError as exc:
        return web.json_response(_fulltext_confirmation_payload(exc), status=409)
    except FullTextDocumentUnavailableError as exc:
        return web.json_response({"error": str(exc), "reason": exc.reason}, status=404)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    if result is None:
        return web.json_response({"error": "document not found"}, status=404)
    return web.json_response(result)



async def handle_document_chunks(request: web.Request) -> web.Response:
    doc_id = request.match_info["doc_id"]
    doc = await _api(request).get_document(doc_id)
    if doc is None:
        return web.json_response({"error": "document not found"}, status=404)
    chunks = await _api(request).list_document_chunks(doc_id)
    return web.json_response([_chunk_dict(c) for c in chunks])



async def handle_document_annotations(request: web.Request) -> web.Response:
    doc_id = request.match_info["doc_id"]
    annotations = await _api(request).list_document_annotations(doc_id)
    if annotations is None:
        return web.json_response({"error": "document not found"}, status=404)
    return web.json_response(annotations)



async def handle_document_notes_get(request: web.Request) -> web.Response:
    doc_id = request.match_info["doc_id"]
    notes = await _api(request).list_document_notes(doc_id)
    if notes is None:
        return web.json_response({"error": "document not found"}, status=404)
    return web.json_response(notes)



async def handle_document_notes_post(request: web.Request) -> web.Response:
    doc_id = request.match_info["doc_id"]
    body = await request.json() if request.can_read_body else {}
    content = str(body.get("content") or body.get("body") or "").strip()
    if not content:
        return web.json_response({"error": "content required"}, status=400)
    chat_message_id = body.get("chat_message_id")
    note = await _api(request).create_document_note(
        doc_id,
        content,
        linked=bool(body.get("linked") or False),
        source=str(body.get("source") or "manual"),
        chat_conversation_id=str(body.get("chat_conversation_id") or ""),
        chat_message_id=chat_message_id if isinstance(chat_message_id, int) else None,
    )
    if note is None:
        return web.json_response({"error": "document not found"}, status=404)
    return web.json_response(note, status=201)



async def handle_collection_notes_get(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    notes = await _api(request).list_collection_notes(name)
    if notes is None:
        return web.json_response({"error": "collection not found"}, status=404)
    return web.json_response(notes)



async def handle_collection_notes_post(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    body = await request.json() if request.can_read_body else {}
    content = str(body.get("content") or body.get("body") or "").strip()
    if not content:
        return web.json_response({"error": "content required"}, status=400)
    chat_message_id = body.get("chat_message_id")
    note = await _api(request).create_collection_note(
        name,
        content,
        linked=bool(body.get("linked") or False),
        source=str(body.get("source") or "manual"),
        chat_conversation_id=str(body.get("chat_conversation_id") or ""),
        chat_message_id=chat_message_id if isinstance(chat_message_id, int) else None,
    )
    if note is None:
        return web.json_response({"error": "collection not found"}, status=404)
    return web.json_response(note, status=201)



async def handle_get_document(request: web.Request) -> web.Response:
    """GET /api/documents/{doc_id} — 单篇文档（聊天的知识范围标签据此显示标题）。"""
    api = _api(request)
    doc = await api.get_document(request.match_info["doc_id"])
    if doc is None:
        return web.json_response({"error": "document not found"}, status=404)
    return web.json_response(await _document_dict(api, doc))



async def handle_download_document(request: web.Request) -> web.StreamResponse:
    doc_id = request.match_info["doc_id"]
    doc = await _api(request).get_document(doc_id)
    if doc is None:
        return web.json_response({"error": "document not found"}, status=404)
    file_path = Path(doc.file_path)
    if not file_path.is_file():
        return web.json_response({"error": "file not found on disk"}, status=404)
    disposition = request.query.get("disposition")
    disposition_type = "inline" if disposition == "inline" else "attachment"
    # 清洗引号与 CR/LF：title 可含任意字符，防 Content-Disposition 头注入/非法头值。
    filename = (doc.title or file_path.name).replace('"', "").replace("\r", " ").replace("\n", " ")
    return web.FileResponse(
        file_path,
        headers={
            "Content-Disposition": f'{disposition_type}; filename="{filename}"',
        },
    )



async def handle_kb_collections(request: web.Request) -> web.Response:
    return web.json_response(await _api(request).list_kb_collections())



async def handle_kb_search(request: web.Request) -> web.Response:
    collection = request.query.get("collection", "")
    query = request.query.get("q", "")
    top_k = _query_int(request, "top_k", 5, 1, 50)
    window = _query_int(request, "window", 2, 0, 10)
    chunks = await _api(request).search_kb(
        collection,
        query,
        top_k,
        scope_type=request.query.get("scope_type", ""),
        scope_key=request.query.get("scope_key", ""),
        scope_library_id=request.query.get("scope_library_id", ""),
    )
    result = []
    for c in chunks:
        ctx = await _api(request).get_chunk_context(c.doc_id, c.chunk_id, window)
        entry = _chunk_dict(c)
        entry["context_before"] = ctx["context_before"]
        entry["context_after"] = ctx["context_after"]
        result.append(entry)
    return web.json_response(result)



async def handle_chunk_context(request: web.Request) -> web.Response:
    doc_id = request.query.get("doc_id", "")
    chunk_id = request.query.get("chunk_id", "")
    window = _query_int(request, "window", 2, 0, 10)
    if not doc_id or not chunk_id:
        return web.json_response({"error": "doc_id and chunk_id required"}, status=400)
    ctx = await _api(request).get_chunk_context(doc_id, chunk_id, window)
    return web.json_response(ctx)



async def handle_rebuild_index_pending(request: web.Request) -> web.Response:
    _mw_logger.info("Index rebuild requested")
    try:
        # 后台触发即返回；进度由前端轮询 /api/documents/rebuild-index/active 获取。
        job = await _api(request).start_milvus_rebuild()
        return web.json_response({"status": "started", "job": job})
    except Exception as exc:
        _mw_logger.error("Index rebuild failed to start: %s", exc, exc_info=True)
        return web.json_response({"status": "error", "message": str(exc)}, status=503)



async def handle_milvus_build_active(request: web.Request) -> web.Response:
    result = _api(request).get_active_milvus_build_job()
    return web.json_response({"job": result})



async def handle_ingest_active(request: web.Request) -> web.Response:
    # 统一进度面板轮询：当前 running/error 的文档摄入任务（success/无任务 → null）。
    return web.json_response({"job": _api(request).get_active_ingest_job()})



async def handle_ocr_active(request: web.Request) -> web.Response:
    # 统一进度面板轮询：后台识别扫描页的进度（没有任务 → null）。
    return web.json_response({"job": _api(request).get_active_ocr_job()})



async def handle_pending_reindex_count(request: web.Request) -> web.Response:
    count = await _api(request).get_pending_reindex_count()
    return web.json_response({"count": count})



def register_document_routes(app: web.Application) -> None:
    app.router.add_get("/api/collections", handle_list_collections)
    app.router.add_post("/api/collections", handle_create_collection)
    app.router.add_patch("/api/collections/by-key/{coll_key}", handle_patch_collection)
    app.router.add_delete(
        "/api/collections/by-key/{coll_key}", handle_delete_collection_by_key
    )
    app.router.add_delete("/api/collections/{name}", handle_delete_collection)
    app.router.add_get("/api/collections/{name}/notes", handle_collection_notes_get)
    app.router.add_post("/api/collections/{name}/notes", handle_collection_notes_post)
    app.router.add_get("/api/documents", handle_list_documents)
    app.router.add_post("/api/documents", handle_upload_document)
    app.router.add_patch("/api/documents/{doc_id}", handle_classify_document)
    app.router.add_patch("/api/documents/{doc_id}/meta", handle_document_meta_patch)
    app.router.add_delete("/api/documents/{doc_id}", handle_delete_document)
    app.router.add_post("/api/documents/reprocess-cleaning", handle_reprocess_cleaning)
    app.router.add_get("/api/documents/{doc_id}/footnotes", handle_document_footnotes)
    app.router.add_post("/api/documents/{doc_id}/reextract", handle_reextract_document)
    app.router.add_get("/api/documents/{doc_id}/content", handle_document_content)
    app.router.add_get("/api/documents/{doc_id}/content/page", handle_document_content_page)
    app.router.add_get("/api/documents/{doc_id}/chunks", handle_document_chunks)
    app.router.add_get("/api/documents/{doc_id}/annotations", handle_document_annotations)
    app.router.add_get("/api/documents/{doc_id}/notes", handle_document_notes_get)
    app.router.add_post("/api/documents/{doc_id}/notes", handle_document_notes_post)
    app.router.add_get("/api/documents/{doc_id}/raw", handle_download_document)
    app.router.add_get("/api/kb/collections", handle_kb_collections)
    app.router.add_get("/api/kb/search", handle_kb_search)
    app.router.add_get("/api/kb/chunk-context", handle_chunk_context)
    app.router.add_post("/api/documents/rebuild-index", handle_rebuild_index_pending)
    app.router.add_get("/api/documents/rebuild-index/active", handle_milvus_build_active)
    app.router.add_get("/api/documents/ingest/active", handle_ingest_active)
    app.router.add_get("/api/documents/ocr/active", handle_ocr_active)
    app.router.add_get("/api/documents/pending-reindex-count", handle_pending_reindex_count)


def register_document_catchall_route(app: web.Application) -> None:
    # 动态段最后注册：aiohttp 按注册顺序匹配，放前面会截走 /api/documents/pending-reindex-count 等。
    app.router.add_get("/api/documents/{doc_id}", handle_get_document)
