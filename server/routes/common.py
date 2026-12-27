"""HTTP 路由公共辅助：AppKeys、参数解析、通用序列化与预留端点包装。"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from aiohttp import web

if TYPE_CHECKING:
    from engine.api import KnowledgeRepositoryApi

_mw_logger = logging.getLogger("KRWebServer")
_MAX_UPLOAD_BYTES = 200 * 1024 * 1024  # 上传上限：超出返回 413，防内存/磁盘耗尽
_UPLOAD_CHUNK_BYTES = 1 << 20  # 流式读块大小：内存占用 O(chunk) 而非 O(file)
_CHAR_OFFSET_CEILING = 2_000_000_000
_TEXT_EXTS = frozenset({"md", "markdown", "txt"})

_API_KEY = web.AppKey("api", object)
_UPLOAD_DIR_KEY = web.AppKey("upload_dir", Path)
_TOKEN_KEY = web.AppKey("token", str)
_ORIGINS_KEY = web.AppKey("allowed_origins", frozenset)
_SHUTDOWN_KEY = web.AppKey("shutdown_callback", object)
_APP_VERSION_KEY = web.AppKey("app_version", str)
_LOG_HANDLER_KEY = web.AppKey("log_handler", object)


def _api(request: web.Request) -> KnowledgeRepositoryApi:
    """取当前业务门面。服务软重启期间门面尚未重建，返回 503 让前端稍后重试。"""
    api = request.app[_API_KEY]()  # type: ignore[operator]
    if api is None:
        raise web.HTTPServiceUnavailable(
            text=json.dumps({"error": "service is restarting"}),
            content_type="application/json",
        )
    return cast("KnowledgeRepositoryApi", api)



def _parse_int(raw: object, name: str, default: int, lo: int, hi: int) -> int:
    """解析整数参数：缺省用 default，非法值 400（JSON 体），越界夹取到 [lo, hi]。"""
    if raw is None or raw == "":
        return default
    try:
        value = int(str(raw))
    except ValueError:
        raise web.HTTPBadRequest(
            text=json.dumps({"error": f"invalid {name}: expected integer"}),
            content_type="application/json",
        ) from None
    return max(lo, min(value, hi))



def _query_int(request: web.Request, name: str, default: int, lo: int, hi: int) -> int:
    return _parse_int(request.query.get(name), name, default, lo, hi)



def _query_flag(request: web.Request, name: str) -> bool:
    """解析布尔查询参数（`1` / `true` / `yes`，大小写不敏感）；缺省为 False。

    显式确认类的 flag 必须「默认关」：拼错值只会退回未确认，绝不会意外放行门禁。
    """
    return str(request.query.get(name) or "").strip().lower() in {"1", "true", "yes"}



def _fulltext_confirmation_payload(exc: Any) -> dict[str, Any]:
    """把全文确认门异常拍平成 409 响应体（`/api/ask` 与文档分页读共用同一形状）。

    刻意把展示所需的数字全带上：调用方据此直接渲染确认界面，不必再打一次 estimate 请求。
    阈值也一并回传——前端与 skill 因此不需要各自复制 60000 这个字面量。
    """
    return {
        "status": "fulltext_confirmation_required",
        "message": str(exc),
        "doc_id": exc.doc_id,
        "title": exc.title,
        "total_chars": exc.total_chars,
        "requested_chars": exc.requested_chars,
        "threshold_chars": exc.threshold_chars,
        "estimated_tokens": exc.estimated_tokens,
    }



async def _reserved(coro, available_in: str) -> web.Response:
    """执行预留方法；NotImplementedError → 501 + 结构化提示，其它异常照常上抛。"""
    try:
        result = await coro
    except NotImplementedError as exc:
        return web.json_response(
            {
                "status": "reserved",
                "reserved": True,
                "available_in": available_in,
                "detail": str(exc),
            },
            status=501,
        )
    return web.json_response(result)



async def _json_body(request: web.Request) -> dict[str, Any] | None:
    try:
        body = await request.json() if request.can_read_body else {}
    except Exception:
        return None
    return body if isinstance(body, dict) else None



def _settings_error(exc: Exception) -> web.Response:
    """ValueError（含校验失败）→ 400；KeyError（连接不存在）→ 404；未装配 → 501。"""
    if isinstance(exc, KeyError):
        return web.json_response({"status": "error", "message": str(exc.args[0])}, status=404)
    if isinstance(exc, ValueError):
        return web.json_response({"status": "error", "message": str(exc)}, status=400)
    return web.json_response({"status": "error", "message": str(exc)}, status=501)



def _collection_dict(
    c: object, default_name: str = "", counts: dict[str, tuple[int, int]] | None = None
) -> dict:
    from engine.api import SYSTEM_COLLECTION_UNCATEGORIZED

    origin = getattr(c, "origin", None)
    origin_val = origin.value if origin is not None else "local"
    return {
        "name": c.name,  # type: ignore[attr-defined]
        "description": c.description,  # type: ignore[attr-defined]
        "is_system": c.name == SYSTEM_COLLECTION_UNCATEGORIZED,  # type: ignore[attr-defined]
        # 默认集合：界面不提供删除 / 改名（后端同样按名字拒绝）。
        "is_default": bool(default_name) and c.name == default_name,  # type: ignore[attr-defined]
        "origin": origin_val,
        "read_only": bool(getattr(c, "read_only", False)) or origin_val == "zotero",
        "zotero_collection_key": getattr(c, "zotero_collection_key", ""),
        "coll_key": getattr(c, "coll_key", ""),
        "parent_key": getattr(c, "parent_key", ""),
        "library_id": getattr(c, "library_id", "LOCAL"),
        # active 文档数：本级 / 含全部子集合（按文档去重，与文档列表的篇数一致）。
        "doc_count": (counts or {}).get(getattr(c, "coll_key", ""), (0, 0))[0],
        "doc_count_total": (counts or {}).get(getattr(c, "coll_key", ""), (0, 0))[1],
    }



def _document_ext(d: object) -> str:
    """原件类型（界面图标与是否提供 PDF 阅读模式）。

    本地上传的原件一律存成制品包里的 `original.pdf`，文本文件也是；浏览器给 .md 的 MIME
    又常是 octet-stream。所以这类文件看开头是否为 `%PDF-`，不是就按标题后缀，取不到记 txt。
    """
    path = Path(d.file_path)  # type: ignore[attr-defined]
    ext = path.suffix.lstrip(".").lower()
    if path.name != "original.pdf" or d.content_type == "application/pdf":  # type: ignore[attr-defined]
        return ext
    try:
        with path.open("rb") as fh:
            if fh.read(5) == b"%PDF-":
                return "pdf"
    except OSError:
        return ext
    title_ext = Path(d.title or "").suffix.lstrip(".").lower()  # type: ignore[attr-defined]
    return title_ext if title_ext in _TEXT_EXTS else "txt"



async def _document_dict(api: KnowledgeRepositoryApi, d: object) -> dict:
    # 只读计数，不取处理锁：重建 / 同步持锁期间列表照常返回。
    chunk_count = await api.count_document_chunks(d.doc_id)  # type: ignore[attr-defined]
    lightrag_status = await api.get_lightrag_index_status(d.doc_id)  # type: ignore[attr-defined]
    updated_at = d.updated_at.isoformat() if d.updated_at else None  # type: ignore[attr-defined]
    filename = Path(d.file_path).name  # type: ignore[attr-defined]
    ext = _document_ext(d)
    origin = getattr(d, "origin", None)
    origin_val = origin.value if origin is not None else "local"
    lifecycle = getattr(d, "lifecycle_state", None)
    lifecycle_val = lifecycle.value if lifecycle is not None else "active"
    last_synced = getattr(d, "last_synced_at", None)
    last_synced_iso = last_synced.isoformat() if last_synced else None
    needs_reindex = getattr(d, "needs_reindex", False)
    # Milvus 覆盖指示：active + 有 chunk + 未待重索引（无 bug 时应全勾）。
    milvus_covered = chunk_count > 0 and not needs_reindex and lifecycle_val == "active"
    result = {
        "doc_id": d.doc_id,  # type: ignore[attr-defined]
        "title": d.title,  # type: ignore[attr-defined]
        "filename": filename,
        "content_type": d.content_type,  # type: ignore[attr-defined]
        "size_bytes": d.size_bytes,  # type: ignore[attr-defined]
        "size": d.size_bytes,  # type: ignore[attr-defined]
        "collection": d.collection,  # type: ignore[attr-defined]
        "tags": d.tags,  # type: ignore[attr-defined]
        "content_hash": d.content_hash,  # type: ignore[attr-defined]
        "chunks": chunk_count,
        "updated_at": updated_at,
        "updated": updated_at,
        "ext": ext,
        "needs_reindex": needs_reindex,
        "lightrag_index_status": lightrag_status,
        # ── 制品包 / 来源 / 三指示元数据 ──
        "origin": origin_val,
        "read_only": bool(getattr(d, "read_only", False)),
        "lifecycle_state": lifecycle_val,
        "library_id": getattr(d, "library_id", "LOCAL"),
        "zotero_item_key": getattr(d, "zotero_item_key", ""),
        "attachment_key": getattr(d, "attachment_key", ""),
        "last_synced_at": last_synced_iso,
        "milvus_covered": milvus_covered,
        "ocr": api.document_ocr_state(d),  # type: ignore[arg-type]
        # 全部归属的集合键：父集合的列表按它分到子集合。
        "collection_keys": list(getattr(d, "collection_keys", []) or []),
    }
    # 与回答引用同一份书目字段：Zotero 条目字段优先，空的用文件名猜出的作者 / 年份补。
    # Zotero 里没有父条目的独立附件只有这份猜测，以前列表因此只剩标题。
    meta = await api.document_biblio_meta(d)  # type: ignore[arg-type]
    if meta:
        result["zotero_meta"] = meta
    return result



def _chunk_dict(c: object) -> dict:
    metadata = getattr(c, "metadata", {}) or {}
    return {
        "chunk_id": c.chunk_id,  # type: ignore[attr-defined]
        "doc_id": c.doc_id,  # type: ignore[attr-defined]
        "ordinal": c.ordinal,  # type: ignore[attr-defined]
        "text": c.text,  # type: ignore[attr-defined]
        "page": metadata.get("page_number") or metadata.get("page"),
        "page_label": next(iter(metadata.get("page_labels") or ()), ""),
        "metadata": metadata,
    }

