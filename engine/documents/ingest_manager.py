"""本地文档摄入管理器（制品包模型 + PyMuPDF 抽取清洗内核）。

职责：把一个 PDF/文本原件转为「制品包」——在 `data_dir/library/<document_id>/` 下集中存放
original.pdf / clean.md（无可见页码）/ pages.json（页→字符偏移）/ meta.json（归一化 + 原始元数据），
并在 clean.md 上做字符区间分块（保证 `clean.md[start:end] == chunk.text` 的 offset 不变量）。

标识：本地上传以 Zotero 格式镜像——合成 `LOCAL` 库 + 8 位 item/attachment key，
`document_id = LOCAL_<item_key>_<attachment_key>`，origin=LOCAL（可编辑）。同时写入 Zotero 镜像表，
使作用域检索/同步对本地与 Zotero 来源一视同仁。

不再保留 fitz 手写抽取路径：PDF 一律走 `markdown_extractor.extract_pdf_markdown`。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from engine.common.processing_lock import (
    ProcessingLock,
    complete_thread_call,
    serialized_processing,
)
from engine.documents.artifact_provenance import (
    PROCESSING_VERSION,
    load_provenance,
    read_provenance_version,
    save_provenance,
)
from engine.documents.author_evidence import confirm_filename_biblio, confirm_pdf_author
from engine.documents.base import BaseIngestManager
from engine.documents.chunk_token_limits import limit_chunk_spans
from engine.documents.chunking import (
    CHUNK_SCHEMA,
    build_structural_chunk_spans,
    normalize_anchor_label,
)
from engine.documents.extraction_pool import run_in_subprocess, worker_count
from engine.documents.glyph_repair import repair_raw_pages
from engine.documents.markdown_extractor import (
    MarkdownArtifact,
    PageSpan,
    build_pdf_artifact,
    clean_raw_pages,
    join_cleaned_markdown_pages,
    post_clean_markdown_pages,
    with_ocr_pages,
)
from engine.documents.ocr import load_ocr_text
from engine.documents.pdf_extraction import (
    SHARD_MIN_PAGES,
    SHARD_TARGET_PAGES,
    extract_or_plan_artifact,
    extract_pdf_shard,
    is_pdf_file,
)
from engine.domain.figures import (
    CHUNK_KIND_BODY,
    CHUNK_KIND_FIGURE,
    DocumentFigure,
    figure_chunk_text,
    merge_figure_descriptions,
)
from engine.domain.filename_biblio import parse_filename_biblio
from engine.domain.models import (
    DocumentChunk,
    DocumentOrigin,
    PageChunk,
    SourceDocument,
    ZoteroAttachment,
    ZoteroItem,
    ZoteroLibrary,
)
from engine.domain.processing_meta import (
    META_FIGURE_COUNT,
    META_OCR_PAGES,
    META_PAGE_COUNT,
    META_SCANNED_PAGES,
    META_TEXT_EMPTY,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from engine.settings.config import SourceStoreConfig
    from engine.storage.base import SourceDocumentStore

# 本地合成库标识（与 SourceDocument.library_id 默认值一致）。
LOCAL_LIBRARY_ID = "LOCAL"

# Zotero 风格 key 字母表（去除易混淆字符），8 位。
_ZKEY_ALPHABET = "23456789ABCDEFGHIJKLMNPQRSTUVWXYZ"

# 制品包内固定文件名。
_ARTIFACT_PDF = "original.pdf"
_ARTIFACT_MD = "clean.md"
_ARTIFACT_PAGES = "pages.json"
_ARTIFACT_META = "meta.json"
_CHUNK_SCHEMA = CHUNK_SCHEMA


def _is_declared_pdf(doc: SourceDocument) -> bool:
    """文档元数据或后缀声明为 PDF（用于判断缺原件时是否需保留待重抽状态）。"""
    return doc.content_type == "application/pdf" or (
        not doc.content_type and doc.file_path.lower().endswith(".pdf")
    )


def _write_text_atomic(path: Path, text: str) -> None:
    """先写临时文件再整体替换：读操作不取处理锁（P38），不能让它读到写了一半的制品。"""
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _write_pages_json(path: Path, artifact: MarkdownArtifact) -> None:
    """把每页的印刷页码与在 clean.md 里的字符区间原子写进 pages.json。"""
    payload = [
        {"page": s.page, "label": s.label,
         "markdown_start_char": s.start, "markdown_end_char": s.end}
        for s in artifact.page_spans
    ]
    _write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2))


def _artifact_meta(artifact: MarkdownArtifact) -> dict[str, Any]:
    """随文档处理写进 local_meta 的摘要（找图数量；哪些扫描页还没认字，供 OCR 排队与界面显示）。"""
    return {
        META_TEXT_EMPTY: not artifact.clean_markdown.strip(),
        META_SCANNED_PAGES: list(artifact.scanned_pages),
        META_OCR_PAGES: list(artifact.ocr_pages),
        META_PAGE_COUNT: len(artifact.page_spans),
        META_FIGURE_COUNT: len(artifact.figures),
    }


def gen_zotero_key() -> str:
    """生成一个 8 位 Zotero 风格 key。"""
    return "".join(secrets.choice(_ZKEY_ALPHABET) for _ in range(8))


def make_document_id(library_id: str, item_key: str, attachment_key: str) -> str:
    """制品包 canonical ID：<library_id>_<item_key>_<attachment_key>。"""
    return f"{library_id}_{item_key}_{attachment_key}"


def resolve_filename_biblio_hint(filename: str) -> tuple[str | None, dict[str, Any] | None]:
    """尝试从文件名解析书目猜测，返回 `(干净标题, biblio_hint)`；解析失败时两者均为 `None`。

    供本地上传与 Zotero 同步共用（两者都可能拿不到权威书目元数据，参见
    `engine.domain.filename_biblio` 的 docstring）。`biblio_hint` 与
    `KnowledgeRepositoryApi.update_document_meta` 白名单同名（`creators`/`year`），
    落进 `SourceDocument.local_meta` 后由 `document_biblio()` 按「权威数据优先，
    此 hint 只补空」的规则合并，绝不覆盖真实书目数据。
    """
    parsed = parse_filename_biblio(filename)
    if parsed is None:
        return None, None
    hint: dict[str, Any] = {"creators": list(parsed.authors), "year": parsed.year}
    return parsed.title, hint


class IngestManager(BaseIngestManager):
    """具体的文档摄入与切块管理器（制品包 + clean.md offset 分块）。"""

    def __init__(
        self,
        *,
        source_store: SourceDocumentStore,
        config: SourceStoreConfig,
        data_dir: Path,
    ) -> None:
        super().__init__()
        self._processing_lock = ProcessingLock()
        self._source_store = source_store
        self._config = config
        self._data_dir = data_dir
        # 制品包根目录：每文档一子目录 library/<document_id>/。
        self._library_dir = self._data_dir / "library"
        self._library_dir.mkdir(parents=True, exist_ok=True)
        # 组合根接到后台 OCR：入库的文档有还没认字的扫描页时调用。
        self.on_scanned_pages: Callable[[], None] | None = None

    def busy(self) -> bool:
        """正在入库、重抽或建索引；后台 OCR 据此让路。"""
        return self._processing_lock.locked()

    def set_import_concurrency(self, value: int) -> None:
        """设置页热更新解析并行数（不重启立即生效）。"""
        self._config.import_concurrency = max(1, int(value))

    # ── 公开入口：本地上传 ────────────────────────────────────────

    async def ingest(
        self,
        *,
        title: str,
        file_path: str,
        content_type: str,
        size_bytes: int,
        collection: str,
        tags: list[str] | None = None,
    ) -> str:
        """登记一个本地上传原件，返回 document_id。

        本地上传以 Zotero 格式镜像（LOCAL 库 + 合成 key），origin=LOCAL 可编辑。
        先在锁外解析（子进程，多篇可同时进行），处理锁只套写库与写制品包（P38）。
        """
        self.logger.info(
            "Ingest start: title=%r collection=%r size=%d", title, collection, size_bytes
        )
        source_path = Path(file_path)
        if not source_path.exists():
            raise FileNotFoundError(f"Source file not found: {file_path}")

        item_key = gen_zotero_key()
        attachment_key = gen_zotero_key()
        document_id = make_document_id(LOCAL_LIBRARY_ID, item_key, attachment_key)

        # 上传时无书目元数据可言：原始文件名（title）如果长得像「作者 (年份) - 标题」，
        # 就顺带把干净标题与作者/年份猜测取出来，好过整篇挂着带扩展名的原始文件名。
        guessed_title, biblio_hint = resolve_filename_biblio_hint(title)
        resolved_title = guessed_title or title

        artifact = await self._extract_artifact(source_path, document_id)
        async with self._processing_lock:
            await self._register_local_upload(
                document_id=document_id,
                item_key=item_key,
                attachment_key=attachment_key,
                title=resolved_title,
                content_type=content_type,
                source_path=source_path,
                collection=collection,
                tags=tags,
                biblio_hint=biblio_hint,
                artifact=artifact,
            )
        return document_id

    async def _register_local_upload(
        self,
        *,
        document_id: str,
        item_key: str,
        attachment_key: str,
        title: str,
        content_type: str,
        source_path: Path,
        collection: str,
        tags: list[str] | None,
        biblio_hint: dict[str, Any] | None,
        artifact: MarkdownArtifact,
    ) -> None:
        """写 Zotero 镜像行并把已解析的制品落盘入库（调用方持处理锁）。"""
        resolved_title = title
        # 本地上传同样写入 Zotero 镜像（origin=local），使作用域检索/同步一视同仁。
        await self._source_store.upsert_zotero_library(
            ZoteroLibrary(library_id=LOCAL_LIBRARY_ID, library_type="LOCAL", name="Local uploads")
        )
        await self._source_store.upsert_zotero_item(
            ZoteroItem(
                item_key=item_key,
                library_id=LOCAL_LIBRARY_ID,
                item_type="attachment",
                title=resolved_title,
                origin=DocumentOrigin.LOCAL,
            )
        )
        await self._source_store.upsert_zotero_attachment(
            ZoteroAttachment(
                attachment_key=attachment_key,
                parent_item_key=item_key,
                library_id=LOCAL_LIBRARY_ID,
                content_type=content_type,
                filename=source_path.name,
            )
        )

        await self.process_attachment(
            document_id=document_id,
            library_id=LOCAL_LIBRARY_ID,
            item_key=item_key,
            attachment_key=attachment_key,
            origin=DocumentOrigin.LOCAL,
            read_only=False,
            title=resolved_title,
            content_type=content_type,
            src_path=source_path,
            collection=collection,
            tags=list(tags or []),
            biblio_hint=biblio_hint,
            artifact=artifact,
        )

    # ── 可复用：把一个附件原件处理为制品包 ────────────────────────

    @serialized_processing
    async def process_attachment(
        self,
        *,
        document_id: str,
        library_id: str,
        item_key: str,
        attachment_key: str,
        origin: DocumentOrigin,
        read_only: bool,
        title: str,
        content_type: str,
        src_path: Path,
        collection: str,
        tags: list[str],
        zotero_version: int = 0,
        meta_extra: dict[str, Any] | None = None,
        biblio_hint: dict[str, Any] | None = None,
        last_synced_at: datetime | None = None,
        link_original: bool = False,
        artifact: MarkdownArtifact | None = None,
    ) -> SourceDocument:
        """把 src_path 处理为 document_id 的制品包并持久化（document + chunks + page_chunks）。

        供本地上传与 Zotero 同步共用。失败时回滚制品包目录与已写文档。

        link_original=True（Zotero linked 存储模式）：不拷贝原件，file_path 指向 Zotero 外部路径，
        但 clean.md/pages.json/meta.json 仍写入插件制品包目录；回滚不删除外部原件。

        biblio_hint：调用方（`ingest()` / Zotero 同步管线）算好的书目猜测（形如
        `{"creators": [...], "year": "..."}`，见 `resolve_filename_biblio_hint()`），本方法
        只负责原样存进 `local_meta`，不关心它是怎么算出来的——是否采信、如何与权威数据合并，
        由 `engine.documents.document_biblio.document_biblio()` 决定。
        """
        bundle_dir = self._library_dir / document_id
        bundle_dir.mkdir(parents=True, exist_ok=True)
        dest_pdf = bundle_dir / _ARTIFACT_PDF
        document_added = False
        try:
            if link_original:
                source_pdf = src_path  # 原件留在 Zotero storage
            else:
                if src_path.resolve() != dest_pdf.resolve():
                    await asyncio.to_thread(shutil.copy2, src_path, dest_pdf)
                source_pdf = dest_pdf

            # 拷贝/哈希/PDF 解析均为阻塞 CPU/IO，丢进线程避免堵塞事件循环
            # （Zotero 同步逐篇调用本方法时，阻塞会连带卡住其余并发 HTTP 请求，
            # 表现为前端 /active 轮询超时、进度弹窗忽隐忽现）。
            content_bytes, file_hash = await asyncio.to_thread(self._read_and_hash, source_pdf)

            # 1) 抽取干净 Markdown + 页面字符偏移（上传路径已在锁外解析好，直接用）
            if artifact is None:
                artifact = await self._extract_artifact(source_pdf, document_id)

            # 2) 落盘 clean.md / pages.json / meta.json
            await complete_thread_call(save_provenance, bundle_dir, artifact)
            _write_text_atomic(bundle_dir / _ARTIFACT_MD, artifact.clean_markdown)
            _write_pages_json(bundle_dir / _ARTIFACT_PAGES, artifact)
            meta_payload = {
                "document_id": document_id,
                "library_id": library_id,
                "item_key": item_key,
                "attachment_key": attachment_key,
                "origin": origin.value,
                "title": title,
                "converter": artifact.converter,
                "converter_version": artifact.converter_version,
                "chunk_schema": _CHUNK_SCHEMA,
                "pdf_metadata": artifact.pdf_metadata,
            }
            if meta_extra:
                meta_payload.update(meta_extra)
            _write_text_atomic(
                bundle_dir / _ARTIFACT_META, json.dumps(meta_payload, ensure_ascii=False, indent=2)
            )

            # 3) clean.md 上的字符区间分块（offset 不变量）+ 图块
            figures = await self._merged_figures(document_id, artifact)
            chunks = await asyncio.to_thread(
                self._chunk_artifact,
                document_id=document_id,
                library_id=library_id,
                item_key=item_key,
                attachment_key=attachment_key,
                artifact=artifact,
                figures=figures,
            )
            page_chunks = [
                PageChunk(
                    document_id=document_id,
                    page=s.page,
                    markdown_start_char=s.start,
                    markdown_end_char=s.end,
                )
                for s in artifact.page_spans
            ]

            # 4) 持久化领域对象
            now = datetime.now(timezone.utc)
            doc = SourceDocument(
                doc_id=document_id,
                title=title,
                file_path=str(source_pdf),
                content_type=content_type,
                size_bytes=len(content_bytes),
                content_hash=file_hash,
                collection=collection,
                tags=list(tags),
                created_at=now,
                updated_at=now,
                library_id=library_id,
                zotero_item_key=item_key,
                attachment_key=attachment_key,
                origin=origin,
                read_only=read_only,
                zotero_version=zotero_version,
                markdown_rel_path=_ARTIFACT_MD,
                pages_rel_path=_ARTIFACT_PAGES,
                converter=artifact.converter,
                converter_version=artifact.converter_version,
                last_synced_at=last_synced_at,
                local_meta={"chunk_schema": _CHUNK_SCHEMA, "processing_version": PROCESSING_VERSION,
                            **_artifact_meta(artifact), **(biblio_hint or {})},
            )
            # 幂等：本地首次为 add；Zotero 重同步为 update（覆盖已存在制品包）。
            existing = await self._source_store.get_document(document_id)
            if existing is None:
                await self._source_store.add_document(doc)
            else:
                doc.local_meta = {**existing.local_meta, **doc.local_meta}
                await self._source_store.update_document(doc)
            document_added = existing is None
            await self._source_store.replace_document_figures(document_id, figures)
            await self._source_store.replace_chunks(document_id, chunks)
            await self._source_store.replace_page_chunks(document_id, page_chunks)
        except Exception:
            if document_added:
                await self._source_store.delete_document(document_id)
            # 制品包目录仅含派生制品（link 模式原件在外部 Zotero storage），可安全整体清理。
            shutil.rmtree(bundle_dir, ignore_errors=True)
            raise

        self.logger.info(
            "Ingested %s (%s) with %d chunks, %d pages, %d figures, %d scanned pages.",
            title,
            document_id,
            len(chunks),
            len(artifact.page_spans),
            len(artifact.figures),
            len(artifact.scanned_pages),
        )
        self._announce_scanned_pages(artifact)
        return await self._fill_missing_author(doc, artifact)

    @serialized_processing
    async def rebuild_document_chunks_from_artifact(self, document_id: str) -> int:
        """从现有 clean.md/pages.json 重新清洗并生成 paragraph-aware chunks。

        用于 legacy chunk 修复：不读取或修改 PDF 原件，只更新制品包派生文本、page spans、
        SQLite chunks，并把文档标记为 Milvus 待重建。
        """
        doc = await self._source_store.get_document(document_id)
        if doc is None:
            raise FileNotFoundError(f"Document not found: {document_id}")
        if doc.local_meta.get("processing_pending") or self.needs_pdf_reextract(doc):
            result = await self.reextract_document(document_id)
            return int(result["chunk_count"])
        clean_path = self._resolve_artifact_path(doc, doc.markdown_rel_path or _ARTIFACT_MD)
        if clean_path is None:
            raise FileNotFoundError(f"Markdown artifact not found for {document_id}")

        artifact = await asyncio.to_thread(self._load_and_reclean_artifact, doc, clean_path)
        pages_path = self._resolve_artifact_path(doc, doc.pages_rel_path or _ARTIFACT_PAGES)
        doc.needs_reindex = True
        doc.local_meta = {**doc.local_meta, "processing_pending": True}
        await self._source_store.update_document(doc)
        _write_text_atomic(clean_path, artifact.clean_markdown)
        if pages_path is not None:
            _write_pages_json(pages_path, artifact)

        chunks = await asyncio.to_thread(
            self._chunk_artifact,
            document_id=doc.doc_id,
            library_id=doc.library_id,
            item_key=doc.zotero_item_key,
            attachment_key=doc.attachment_key,
            artifact=artifact,
            figures=await self._source_store.list_document_figures(doc.doc_id),
        )
        if _is_declared_pdf(doc) and self._source_pdf(doc) is None:
            # 原 PDF 缺失时只能重洗旧制品；保留 provenance.json 的真实抽取版本号，待原件恢复后
            # 由 needs_pdf_reextract() 自动拉回真正的 PDF 重抽取。
            self.logger.warning(
                "Original PDF missing for %s (%s); recleaned cached artifact; PDF re-extraction "
                "deferred until original file is restored.",
                doc.doc_id,
                doc.file_path,
            )
        doc.needs_reindex = True
        doc.local_meta = {**doc.local_meta, "chunk_schema": _CHUNK_SCHEMA,
                          "processing_version": PROCESSING_VERSION,
                          META_TEXT_EMPTY: not artifact.clean_markdown.strip()}
        await self._source_store.commit_document_processing(doc, chunks, [
            PageChunk(doc.doc_id, span.page, span.start, span.end) for span in artifact.page_spans
        ])
        self.logger.info("Rebuilt %s with %d paragraph-aware chunks.", doc.doc_id, len(chunks))
        return len(chunks)

    @serialized_processing
    async def reextract_document(self, doc_id: str) -> dict[str, Any]:
        """从制品包中已存储的原件（original.pdf）重新提取 Markdown，覆写 clean.md/pages.json，
        重新分块，并标记 Milvus 待重建。

        适用于：提取代码升级（如 ignore_alpha=True）后，修复已摄入文档的陈旧内容。
        不支持 txt/md 纯文本文档（无需重新提取）。

        返回：{"chunk_count": int, "converter_version": str}
        """
        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            raise FileNotFoundError(f"Document not found: {doc_id}")

        # 定位原件：优先制品包内 original.pdf，其次 file_path（Zotero linked 模式）。
        source_pdf = self._source_pdf(doc)
        if source_pdf is None:
            raise FileNotFoundError(
                f"Original PDF not found for {doc_id}. "
                "Restore the original file and retry processing."
            )

        recover_text = (bool(doc.local_meta.get("processing_pending"))
                        and doc.content_type.startswith("text/"))
        if (not recover_text and doc.content_type not in ("application/pdf", "")
                and not str(source_pdf).lower().endswith(".pdf")):
            raise ValueError(
                "reextract_document only supports PDF files, "
                f"got content_type={doc.content_type!r}"
            )

        # 先持久化恢复意图；即使抽取、文件发布、事务提交失败/取消，重启后仍可检测。
        doc.needs_reindex = True
        doc.local_meta = {**doc.local_meta, "processing_pending": True}
        await self._source_store.update_document(doc)

        # 重新提取：原件按内容分流（真 PDF 走 PDF 抽取，名为 original.pdf 的文本副本按文本）。
        artifact = await self._extract_artifact(source_pdf, doc_id)

        # 覆写制品包中的派生文件。
        bundle_dir = self._library_dir / doc_id
        bundle_dir.mkdir(parents=True, exist_ok=True)
        await complete_thread_call(save_provenance, bundle_dir, artifact)
        _write_text_atomic(bundle_dir / _ARTIFACT_MD, artifact.clean_markdown)
        _write_pages_json(bundle_dir / _ARTIFACT_PAGES, artifact)

        # 重新分块并替换 SQLite 中的 chunks（含图块）。
        figures = [] if recover_text else await self._merged_figures(doc_id, artifact)
        chunks = await asyncio.to_thread(
            self._chunk_artifact,
            document_id=doc.doc_id,
            library_id=doc.library_id,
            item_key=doc.zotero_item_key,
            attachment_key=doc.attachment_key,
            artifact=artifact,
            figures=figures,
        )

        # 更新元数据并标记待重建。
        doc.converter = artifact.converter
        doc.converter_version = artifact.converter_version
        doc.needs_reindex = True
        doc.local_meta = {**doc.local_meta, "chunk_schema": _CHUNK_SCHEMA,
                          "processing_version": PROCESSING_VERSION, **_artifact_meta(artifact)}
        if not recover_text:
            await self._source_store.replace_document_figures(doc_id, figures)
        await self._source_store.commit_document_processing(doc, chunks, [
            PageChunk(doc.doc_id, span.page, span.start, span.end) for span in artifact.page_spans
        ])

        self.logger.info(
            "Re-extracted %s → %d chunks, converter_version=%s",
            doc_id, len(chunks), artifact.converter_version,
        )
        latest = await self._source_store.get_document(doc_id)
        if latest is not None:
            await self._fill_missing_author(latest, artifact)
        self._announce_scanned_pages(artifact)
        return {"chunk_count": len(chunks), "converter_version": artifact.converter_version}

    @serialized_processing
    async def refresh_figure_chunks(self, doc_id: str) -> int:
        """识图写回描述后只重建图块：正文块原样保留，图块按空位现状重新生成并标记待重建索引。

        正文块不变、内容哈希不变，重建索引时走 embedding 缓存；只有改了文字的图块重新 embedding。
        返回图块数。文档不存在或还没切过块时返回 0。
        """
        doc = await self._source_store.get_document(doc_id)
        if doc is None:
            return 0
        chunks = await self._source_store.list_chunks(doc_id)
        body = [c for c in chunks if c.metadata.get("chunk_kind") != CHUNK_KIND_FIGURE]
        if not body:
            return 0
        revision = str(body[0].metadata.get("revision_id", ""))
        figure_chunks = self._figure_chunks(
            doc_id, await self._source_store.list_document_figures(doc_id), revision, len(body),
            item_key=doc.zotero_item_key if doc.library_id != LOCAL_LIBRARY_ID else "",
            attachment_key=doc.attachment_key,
            labels={s.page: s.label for s in self._load_page_spans(doc, sys.maxsize)},
        )
        await self._source_store.replace_chunks(doc_id, body + figure_chunks)
        doc.needs_reindex = True
        await self._source_store.update_document(doc)
        return len(figure_chunks)

    def source_pdf_path(self, doc: SourceDocument) -> Path | None:
        """识图现渲染用的原 PDF（不是 PDF 的文档返回 None）。"""
        source = self._source_pdf(doc)
        return source if source is not None and is_pdf_file(source) else None

    def _source_pdf(self, doc: SourceDocument) -> Path | None:
        """原件 PDF：制品包内 original.pdf 优先，其次 Zotero linked 模式的外部路径。"""
        bundle_pdf = self._library_dir / doc.doc_id / _ARTIFACT_PDF
        if bundle_pdf.is_file():
            return bundle_pdf
        if doc.file_path and Path(doc.file_path).is_file():
            return Path(doc.file_path)
        return None

    def needs_pdf_reextract(self, doc: SourceDocument) -> bool:
        """PDF 原件当前可读、且抽取版本过期（含历史上原件缺失导致 provenance 陈旧的情况）。"""
        if not _is_declared_pdf(doc):
            return False
        stale = doc.local_meta.get("processing_version") != PROCESSING_VERSION
        if not stale:
            prov_version = read_provenance_version(self._library_dir / doc.doc_id)
            stale = prov_version is not None and prov_version != PROCESSING_VERSION
        if not stale:
            return False
        source = self._source_pdf(doc)
        # 文本上传的副本也叫 original.pdf：只认真正的 PDF
        return source is not None and is_pdf_file(source)

    def _resolve_artifact_path(self, doc: SourceDocument, rel_path: str) -> Path | None:
        candidates = [
            self._library_dir / doc.doc_id / rel_path,
            self._data_dir / "managed_docs" / doc.doc_id / rel_path,
            Path(doc.file_path).parent / rel_path,
        ]
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return None

    def _load_and_reclean_artifact(self, doc: SourceDocument, clean_path: Path) -> MarkdownArtifact:
        clean_md = clean_path.read_text(encoding="utf-8")
        page_spans = self._load_page_spans(doc, len(clean_md))
        original_pages, notes = load_provenance(clean_path.parent)
        stale = doc.local_meta.get("processing_version") != PROCESSING_VERSION
        if stale and original_pages and len(original_pages) == len(page_spans):
            # 清洗规则升级（如去图表污染）：从保存的原始页重洗，不需要原 PDF。
            original_pages = repair_raw_pages(original_pages)
            clean_markdown, spans, footnotes = clean_raw_pages(
                [span.page for span in page_spans], original_pages,
                [span.label for span in page_spans],
            )
            return MarkdownArtifact(
                clean_markdown, spans, raw_pages=original_pages, footnotes=footnotes,
                converter=doc.converter or "clean_md", converter_version=doc.converter_version,
            )
        if original_pages or notes:
            return MarkdownArtifact(clean_md, page_spans, raw_pages=original_pages, footnotes=notes)
        raw_pages = [clean_md[span.start:span.end] for span in page_spans] or [clean_md]
        page_numbers = [span.page for span in page_spans] or [1]
        clean_markdown, rebuilt_spans = join_cleaned_markdown_pages(
            post_clean_markdown_pages(raw_pages),
            page_numbers,
        )
        return MarkdownArtifact(
            clean_markdown=clean_markdown,
            page_spans=rebuilt_spans,
            pdf_metadata={},
            converter=doc.converter or "clean_md",
            converter_version=doc.converter_version,
        )

    def _load_page_spans(self, doc: SourceDocument, text_len: int) -> list[PageSpan]:
        pages_path = self._resolve_artifact_path(doc, doc.pages_rel_path or _ARTIFACT_PAGES)
        if pages_path is None:
            return [PageSpan(page=1, start=0, end=text_len)]
        try:
            payload = json.loads(pages_path.read_text(encoding="utf-8"))
        except Exception:
            return [PageSpan(page=1, start=0, end=text_len)]
        spans: list[PageSpan] = []
        if isinstance(payload, list):
            for item in payload:
                if not isinstance(item, dict):
                    continue
                start = int(item.get("markdown_start_char", 0))
                end = int(item.get("markdown_end_char", 0))
                page = int(item.get("page", len(spans) + 1))
                if 0 <= start <= end <= text_len:
                    label = str(item.get("label") or "")
                    spans.append(PageSpan(page=page, start=start, end=end, label=label))
        return spans or [PageSpan(page=1, start=0, end=text_len)]

    @staticmethod
    def chunk_needs_rebuild(
        document_id: str,
        chunks: list[DocumentChunk],
        local_meta: dict[str, Any] | None = None,
    ) -> bool:
        """判断旧式 chunks 是否需要按当前 clean.md offset schema 重建。

        `processing_version` 判据只读 local_meta，不需要读 chunk：分块/清洗逻辑升级而
        `CHUNK_SCHEMA` 未升版本时，靠它识别旧数据（重切后会写回当前版本，判据自动失效）。
        """
        if local_meta and local_meta.get("processing_pending"):
            return True
        if local_meta is not None and local_meta.get("processing_version") != PROCESSING_VERSION:
            return True
        if not chunks:
            # 没有文字的 PDF（扫描件）本来就切不出 chunk：已按当前版本处理过就不要反复重切。
            return not (local_meta or {}).get(META_TEXT_EMPTY, False)
        expected_prefix = f"{document_id}_c"
        for chunk in chunks:
            if chunk.metadata.get("chunk_kind") == CHUNK_KIND_FIGURE:
                continue  # 图 chunk 不在 clean.md 上，没有正文偏移
            if not chunk.chunk_id.startswith(expected_prefix):
                return True
            if chunk.metadata.get("chunk_schema") != _CHUNK_SCHEMA:
                return True
            if "start_char" not in chunk.metadata or "end_char" not in chunk.metadata:
                return True
        return False

    async def _merged_figures(
        self, doc_id: str, artifact: MarkdownArtifact
    ) -> list[DocumentFigure]:
        """本次找到的图空位接上同位置旧空位已有的描述（不重复调用识图模型）；不落库。"""
        previous = await self._source_store.list_document_figures(doc_id)
        figures = merge_figure_descriptions(artifact.figures, previous)
        now = datetime.now(timezone.utc).isoformat()
        for fig in figures:
            fig.doc_id = doc_id
            fig.updated_at = fig.updated_at or now
        return figures

    # ── 抽取 ──────────────────────────────────────────────────────

    @staticmethod
    def _read_and_hash(path: Path) -> tuple[bytes, str]:
        content_bytes = path.read_bytes()
        return content_bytes, hashlib.sha256(content_bytes).hexdigest()

    async def _extract_artifact(self, path: Path, doc_id: str = "") -> MarkdownArtifact:
        """在解析子进程里跑抽取；长 PDF 自动按页分片并行（P38 I4）。

        见 `extraction_pool`：不抢事件循环的 GIL，多篇与单篇长文档都可并行解析。
        """
        configured = getattr(self._config, "import_concurrency", None)
        workers = worker_count(configured)
        min_pages = SHARD_MIN_PAGES if workers > 1 else 0
        first = await run_in_subprocess(
            extract_or_plan_artifact, path, doc_id, min_pages, max_workers=workers
        )
        if isinstance(first, MarkdownArtifact):
            return await self._with_saved_ocr(first, path, doc_id)

        n_shards = min(workers, max(1, first.page_count // SHARD_TARGET_PAGES))
        shards = [
            list(range(i * first.page_count // n_shards, (i + 1) * first.page_count // n_shards))
            for i in range(n_shards)
        ]
        results = await asyncio.gather(*(
            run_in_subprocess(
                extract_pdf_shard,
                path,
                doc_id,
                shard,
                first.logos,
                first.hdr_info,
                max_workers=workers,
            )
            for shard in shards
        ))
        page_numbers: list[int] = []
        raw_pages: list[str] = []
        pdf_metadata: dict[str, Any] = {}
        figures: list[DocumentFigure] = []
        scanned_pages: list[int] = []
        for pnums, rpages, meta, figs, scanned in results:
            page_numbers.extend(pnums)
            raw_pages.extend(rpages)
            if meta and not pdf_metadata:
                pdf_metadata = meta
            figures.extend(figs)
            scanned_pages.extend(scanned)
        artifact = await asyncio.to_thread(
            build_pdf_artifact,
            page_numbers,
            raw_pages,
            pdf_metadata,
            figures=figures,
            scanned_pages=scanned_pages,
        )
        return await self._with_saved_ocr(artifact, path, doc_id)

    async def _with_saved_ocr(
        self, artifact: MarkdownArtifact, source: Path, doc_id: str
    ) -> MarkdownArtifact:
        """扫描页补上以前识别好的文字（同一份原件才算数）；没有识别过就原样返回。"""
        if not artifact.scanned_pages or not doc_id:
            return artifact
        saved = await asyncio.to_thread(load_ocr_text, self.bundle_dir(doc_id), source)
        return await asyncio.to_thread(with_ocr_pages, artifact, saved) if saved else artifact

    @property
    def library_dir(self) -> Path:
        return self._library_dir

    def bundle_dir(self, doc_id: str) -> Path:
        return self._library_dir / doc_id

    async def _fill_missing_author(
        self, doc: SourceDocument, artifact: MarkdownArtifact
    ) -> SourceDocument:
        """还没有作者的文档：先看文件名「作者 - 标题 (年份)」，再看 PDF 自带的作者信息，
        都要被论文内容证实才补上（见 `author_evidence`）。

        每次抽取后都看一遍——扫描件要等 OCR 出字之后才有内容可核对。已有的作者、年份不动；
        标题只在它还是原始文件名时换成去掉作者、年份和后缀的写法。
        """
        if doc.local_meta.get("creators"):
            return doc
        pdf_author = str(artifact.pdf_metadata.get("author") or "")
        for name in dict.fromkeys((doc.title, re.split(r"[\\/]", doc.file_path)[-1])):
            found = await asyncio.to_thread(
                confirm_filename_biblio, name, artifact.raw_pages, pdf_author
            )
            if found is None:
                continue
            doc.local_meta = {**doc.local_meta, "creators": list(found.creators),
                              "year": doc.local_meta.get("year") or found.year}
            if doc.title == name:
                doc.title = found.title
            await self._source_store.update_document(doc)
            return doc
        if pdf_author:
            stem = re.sub(r"\.pdf$", "", doc.title, flags=re.IGNORECASE)
            creators = await asyncio.to_thread(
                confirm_pdf_author, pdf_author,
                (stem, str(artifact.pdf_metadata.get("title") or "")), artifact.raw_pages,
            )
            if creators:
                doc.local_meta = {**doc.local_meta, "creators": list(creators)}
                doc.title = stem or doc.title
                await self._source_store.update_document(doc)
        return doc

    def _announce_scanned_pages(self, artifact: MarkdownArtifact) -> None:
        """刚入库的文档还有没认过字的扫描页时，叫醒后台 OCR（由组合根接上）。"""
        if self.on_scanned_pages is not None and set(artifact.scanned_pages) - set(
            artifact.ocr_pages
        ):
            self.on_scanned_pages()

    # ── clean.md 字符区间分块 ─────────────────────────────────────

    def _chunk_artifact(
        self,
        *,
        document_id: str,
        library_id: str,
        item_key: str,
        attachment_key: str,
        artifact: MarkdownArtifact,
        figures: list[DocumentFigure] | None = None,
    ) -> list[DocumentChunk]:
        md = artifact.clean_markdown
        chunk_size = getattr(self._config, "chunk_size", 1000)
        chunk_spans, _, _ = build_structural_chunk_spans(md, chunk_size=chunk_size)
        chunk_spans = limit_chunk_spans(md, chunk_spans)
        is_zotero = library_id != LOCAL_LIBRARY_ID
        revision = hashlib.sha256(
            (md + json.dumps([{**asdict(n), "doc_id": document_id}
                              for n in artifact.footnotes], sort_keys=True)
             + json.dumps([(s.start, s.end) for s in chunk_spans])
             + PROCESSING_VERSION).encode("utf-8")
        ).hexdigest()[:16]

        chunks: list[DocumentChunk] = []
        for idx, chunk_span in enumerate(chunk_spans):
            cs = chunk_span.start
            ce = chunk_span.end
            text = md[cs:ce]
            covered = [s for s in artifact.page_spans if s.start < ce and s.end > cs]
            pages = [s.page for s in covered]
            page_number = pages[0] if pages else 1
            metadata: dict[str, Any] = {
                **chunk_span.metadata,
                "pages": pages,
                "page_labels": [s.label for s in covered],
                "page_number": page_number,
                "start_char": cs,
                "end_char": ce,
                "locator": f"page_{page_number}_o{cs}",
                "chunk_kind": CHUNK_KIND_BODY,
                "revision_id": revision,
                "processing_version": PROCESSING_VERSION,
                "footnotes": [
                    {**asdict(n), "doc_id": document_id} for n in artifact.footnotes
                    if n.body_marker_span is not None and any(
                        p.page == n.page and cs <= p.start + n.body_marker_span[0] < ce
                        for p in artifact.page_spans
                    )
                ],
            }
            # Zotero 跳转链接仅对真实 Zotero 库有意义；本地合成 key 不构造。
            if is_zotero:
                metadata["zotero_item_uri"] = f"zotero://select/library/items/{item_key}"
                metadata["zotero_pdf_uri"] = (
                    f"zotero://open-pdf/library/items/{attachment_key}?page={page_number}"
                )
            chunks.append(
                DocumentChunk(
                    chunk_id=f"{document_id}_c{idx:04d}_r{revision}",
                    doc_id=document_id,
                    ordinal=idx,
                    text=text,
                    content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    metadata=metadata,
                )
            )
        chunks.extend(self._figure_chunks(
            document_id, figures or [], revision, len(chunks),
            item_key=item_key if is_zotero else "", attachment_key=attachment_key,
            labels={s.page: s.label for s in artifact.page_spans},
        ))
        return chunks


    @staticmethod
    def _figure_chunks(
        document_id: str,
        figures: list[DocumentFigure],
        revision: str,
        first_ordinal: int,
        *,
        item_key: str = "",
        attachment_key: str = "",
        labels: dict[int, str],
    ) -> list[DocumentChunk]:
        """图块：排在正文块之后，标题 + 模型描述 + 图内文字。不在 clean.md 上，没有正文偏移。

        图标签（如 FIGURE 3）写进 anchor_labels，检索的图表锚点直达可以命中图块。
        """
        chunks: list[DocumentChunk] = []
        for fig in figures:
            text = figure_chunk_text(fig)
            if not text:
                continue
            anchor = normalize_anchor_label(fig.label) if fig.label else ""
            metadata: dict[str, Any] = {
                "chunk_kind": CHUNK_KIND_FIGURE,
                "figure_id": fig.figure_id,
                "figure_label": fig.label,
                "figure_status": fig.status,
                "figure_bbox": list(fig.bbox),
                "pages": [fig.page],
                "page_labels": [labels.get(fig.page, "")],
                "page_number": fig.page,
                "locator": f"page_{fig.page}_{fig.figure_id}",
                "anchor_labels": [anchor] if anchor else [],
                "revision_id": revision,
                "processing_version": PROCESSING_VERSION,
            }
            if item_key:
                metadata["zotero_item_uri"] = f"zotero://select/library/items/{item_key}"
                metadata["zotero_pdf_uri"] = (
                    f"zotero://open-pdf/library/items/{attachment_key}?page={fig.page}"
                )
            chunks.append(DocumentChunk(
                chunk_id=f"{document_id}_f{fig.page:03d}{fig.ordinal:02d}_r{revision}",
                doc_id=document_id,
                ordinal=first_ordinal + len(chunks),
                text=text,
                content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                metadata=metadata,
            ))
        return chunks


__all__ = ["IngestManager", "gen_zotero_key", "make_document_id", "LOCAL_LIBRARY_ID"]
