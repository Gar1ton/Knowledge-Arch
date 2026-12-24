"""知识图谱表组（lightrag_index_status / graph_build_jobs / codex_graph_tasks）SQLite 实现。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from engine.storage.sqlite_helpers import _format_dt, _locked_write

if TYPE_CHECKING:
    import aiosqlite


def _row_to_build_job(row: tuple) -> dict:
    """把 graph_build_jobs 查询行映射为 API 字典。"""
    return {
        "job_id": row[0],
        "collection": row[1],
        "status": row[2],
        "stage": row[3],
        "processed_docs": row[4],
        "failed_docs": row[5],
        "total_docs": row[6],
        "processed_chunks": row[7],
        "failed_chunks": row[8],
        "total_chunks": row[9],
        "recent_error": row[10],
        "started_at": row[11],
        "finished_at": row[12],
        "created_at": row[13],
        "pause_requested": bool(row[14]),
        "paused_at": row[15],
        "paused_seconds": float(row[16] or 0),
        "progress_current": row[17],
        "progress_total": row[18],
    }



def _row_to_codex_graph_task(row: tuple) -> dict:
    """将 codex_graph_tasks 查询行映射为任务字典。"""
    return {
        "task_id": row[0],
        "job_id": row[1],
        "collection": row[2],
        "doc_id": row[3],
        "chunk_index": row[4],
        "chunk_hash": row[5],
        "content": row[6],
        "status": row[7],
        "last_error": row[8],
        "created_at": row[9],
        "updated_at": row[10],
    }



class SQLiteGraphMixin:
    """图谱构建任务、索引状态与 Codex 任务队列的 SQLite 仓储实现。"""

    _db: aiosqlite.Connection
    _write_lock: asyncio.Lock

    @_locked_write
    async def set_lightrag_index_status(
        self,
        doc_id: str,
        collection: str,
        status: str,
        last_error: str = "",
        *,
        job_id: str | None = None,
    ) -> None:
        updated_at = _format_dt(datetime.now(timezone.utc))
        await self._db.execute(
            """
            INSERT INTO lightrag_index_status
                (doc_id, collection, status, last_error, updated_at, job_id)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(doc_id) DO UPDATE SET
                collection = excluded.collection, status = excluded.status,
                last_error = excluded.last_error, updated_at = excluded.updated_at,
                job_id = excluded.job_id
            """,
            (doc_id, collection, status, last_error, updated_at, job_id),
        )
        await self._db.commit()


    @_locked_write
    async def delete_lightrag_index_status_by_job(self, job_id: str) -> int:
        cursor = await self._db.execute(
            "DELETE FROM lightrag_index_status WHERE job_id = ?", (job_id,)
        )
        await self._db.commit()
        return cursor.rowcount if cursor.rowcount is not None else 0


    async def get_lightrag_index_status(self, doc_id: str) -> dict[str, str] | None:
        async with self._db.execute(
            "SELECT collection, status, last_error, updated_at "
            "FROM lightrag_index_status WHERE doc_id = ?",
            (doc_id,),
        ) as cursor:
            row = await cursor.fetchone()
            if row is None:
                return None
            return {
                "doc_id": doc_id,
                "collection": row[0],
                "status": row[1],
                "last_error": row[2],
                "updated_at": row[3],
            }


    @_locked_write
    async def upsert_build_job(self, job: dict) -> None:
        await self._db.execute(
            """
            INSERT INTO graph_build_jobs
                (job_id, collection, status, stage,
                 processed_docs, failed_docs, total_docs,
                 processed_chunks, failed_chunks, total_chunks,
                 recent_error, started_at, finished_at,
                 pause_requested, paused_at, paused_seconds,
                 progress_current, progress_total)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                status = excluded.status, stage = excluded.stage,
                processed_docs = excluded.processed_docs,
                failed_docs = excluded.failed_docs,
                total_docs = excluded.total_docs,
                processed_chunks = excluded.processed_chunks,
                failed_chunks = excluded.failed_chunks,
                total_chunks = excluded.total_chunks,
                recent_error = excluded.recent_error,
                finished_at = excluded.finished_at,
                pause_requested = excluded.pause_requested,
                paused_at = excluded.paused_at,
                paused_seconds = excluded.paused_seconds,
                progress_current = excluded.progress_current,
                progress_total = excluded.progress_total
            """,
            (
                job["job_id"], job["collection"], job["status"], job.get("stage", ""),
                job.get("processed_docs", 0), job.get("failed_docs", 0),
                job.get("total_docs", 0),
                job.get("processed_chunks", 0), job.get("failed_chunks", 0),
                job.get("total_chunks", 0),
                job.get("recent_error", ""),
                job.get("started_at", ""), job.get("finished_at"),
                int(bool(job.get("pause_requested", False))),
                job.get("paused_at"),
                float(job.get("paused_seconds", 0) or 0),
                int(job.get("progress_current", 0) or 0),
                int(job.get("progress_total", 0) or 0),
            ),
        )
        await self._db.commit()


    async def list_build_jobs(
        self, collection: str | None = None, limit: int = 20
    ) -> list[dict]:
        if collection is not None:
            async with self._db.execute(
                "SELECT job_id, collection, status, stage, processed_docs, failed_docs, "
                "total_docs, processed_chunks, failed_chunks, total_chunks, recent_error, "
                "started_at, finished_at, created_at, pause_requested, paused_at, "
                "paused_seconds, progress_current, progress_total "
                "FROM graph_build_jobs WHERE collection = ? ORDER BY created_at DESC LIMIT ?",
                (collection, limit),
            ) as cursor:
                rows = await cursor.fetchall()
        else:
            async with self._db.execute(
                "SELECT job_id, collection, status, stage, processed_docs, failed_docs, "
                "total_docs, processed_chunks, failed_chunks, total_chunks, recent_error, "
                "started_at, finished_at, created_at, pause_requested, paused_at, "
                "paused_seconds, progress_current, progress_total "
                "FROM graph_build_jobs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_build_job(r) for r in rows]


    async def get_latest_resumable_build_job(self) -> dict | None:
        async with self._db.execute(
            "SELECT job_id, collection, status, stage, processed_docs, failed_docs, "
            "total_docs, processed_chunks, failed_chunks, total_chunks, recent_error, "
            "started_at, finished_at, created_at, pause_requested, paused_at, "
            "paused_seconds, progress_current, progress_total "
            "FROM graph_build_jobs WHERE status = 'paused' "
            "ORDER BY created_at DESC LIMIT 1"
        ) as cursor:
            row = await cursor.fetchone()
        return _row_to_build_job(row) if row is not None else None


    @_locked_write
    async def mark_interrupted_build_jobs(self) -> int:
        cursor = await self._db.execute(
            "UPDATE graph_build_jobs SET status = 'interrupted', stage = 'interrupted' "
            "WHERE status IN ('queued', 'running', 'pause_requested')"
        )
        await self._db.commit()
        return cursor.rowcount


    @_locked_write
    async def replace_codex_graph_tasks(self, job_id: str, tasks: list[dict]) -> None:
        await self._db.execute("DELETE FROM codex_graph_tasks WHERE job_id = ?", (job_id,))
        await self._db.executemany(
            """
            INSERT INTO codex_graph_tasks
                (task_id, job_id, collection, doc_id, chunk_index, chunk_hash,
                 content, status, last_error)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    task["task_id"],
                    job_id,
                    task["collection"],
                    task["doc_id"],
                    int(task["chunk_index"]),
                    task["chunk_hash"],
                    task["content"],
                    task.get("status", "pending"),
                    task.get("last_error", ""),
                )
                for task in tasks
            ],
        )
        await self._db.commit()


    async def list_codex_graph_tasks(
        self, job_id: str, status: str | None = None
    ) -> list[dict]:
        query = (
            "SELECT task_id, job_id, collection, doc_id, chunk_index, chunk_hash, "
            "content, status, last_error, created_at, updated_at "
            "FROM codex_graph_tasks WHERE job_id = ?"
        )
        params: tuple[Any, ...] = (job_id,)
        if status is not None:
            query += " AND status = ?"
            params = (job_id, status)
        query += " ORDER BY doc_id, chunk_index"
        async with self._db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
        return [_row_to_codex_graph_task(row) for row in rows]


    async def get_codex_graph_task(self, task_id: str) -> dict | None:
        async with self._db.execute(
            "SELECT task_id, job_id, collection, doc_id, chunk_index, chunk_hash, "
            "content, status, last_error, created_at, updated_at "
            "FROM codex_graph_tasks WHERE task_id = ?",
            (task_id,),
        ) as cursor:
            row = await cursor.fetchone()
        return _row_to_codex_graph_task(row) if row is not None else None


    @_locked_write
    async def update_codex_graph_task(
        self, task_id: str, status: str, last_error: str = ""
    ) -> bool:
        cursor = await self._db.execute(
            "UPDATE codex_graph_tasks SET status = ?, last_error = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
            (status, last_error, task_id),
        )
        await self._db.commit()
        return cursor.rowcount > 0


    async def get_latest_codex_graph_build_job(self) -> dict | None:
        async with self._db.execute(
            "SELECT j.job_id, j.collection, j.status, j.stage, j.processed_docs, "
            "j.failed_docs, j.total_docs, j.processed_chunks, j.failed_chunks, "
            "j.total_chunks, j.recent_error, j.started_at, j.finished_at, j.created_at, "
            "j.pause_requested, j.paused_at, j.paused_seconds, j.progress_current, "
            "j.progress_total FROM graph_build_jobs j "
            "WHERE j.status = 'waiting_agent' AND EXISTS "
            "(SELECT 1 FROM codex_graph_tasks t WHERE t.job_id = j.job_id) "
            "ORDER BY j.created_at DESC LIMIT 1"
        ) as cursor:
            row = await cursor.fetchone()
        return _row_to_build_job(row) if row is not None else None



class SQLiteGraphStore(SQLiteGraphMixin):
    """独立可实例化的图谱 SQLite 仓储（与源文档库共享连接与写锁）。"""

    def __init__(self, db: aiosqlite.Connection, write_lock: asyncio.Lock | None = None) -> None:
        self._db = db
        self._write_lock = write_lock or asyncio.Lock()


__all__ = ["SQLiteGraphMixin", "SQLiteGraphStore"]
