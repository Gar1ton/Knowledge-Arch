"""知识图谱表组内存实现（供单测接口对换与独立 GraphStore 使用）。"""

from __future__ import annotations

import copy


class InMemoryGraphMixin:
    _lightrag_status: dict[str, dict[str, str]]
    _build_jobs: dict[str, dict]
    _codex_graph_tasks: dict[str, dict]

    async def set_lightrag_index_status(
        self,
        doc_id: str,
        collection: str,
        status: str,
        last_error: str = "",
        *,
        job_id: str | None = None,
    ) -> None:
        self._lightrag_status[doc_id] = {
            "doc_id": doc_id,
            "collection": collection,
            "status": status,
            "last_error": last_error,
            "job_id": job_id or "",
        }


    async def delete_lightrag_index_status_by_job(self, job_id: str) -> int:
        to_remove = [
            doc_id
            for doc_id, value in self._lightrag_status.items()
            if value.get("job_id") == job_id
        ]
        for doc_id in to_remove:
            del self._lightrag_status[doc_id]
        return len(to_remove)


    async def get_lightrag_index_status(self, doc_id: str) -> dict[str, str] | None:
        value = self._lightrag_status.get(doc_id)
        return copy.deepcopy(value) if value else None


    async def upsert_build_job(self, job: dict) -> None:
        stored = copy.deepcopy(job)
        stored.setdefault("created_at", stored.get("started_at", ""))
        self._build_jobs[str(stored["job_id"])] = stored


    async def list_build_jobs(
        self, collection: str | None = None, limit: int = 20
    ) -> list[dict]:
        jobs = list(self._build_jobs.values())
        if collection is not None:
            jobs = [job for job in jobs if job.get("collection") == collection]
        jobs.sort(key=lambda job: str(job.get("created_at") or ""), reverse=True)
        return [copy.deepcopy(job) for job in jobs[:limit]]


    async def get_latest_resumable_build_job(self) -> dict | None:
        jobs = [
            job for job in self._build_jobs.values() if job.get("status") == "paused"
        ]
        if not jobs:
            return None
        jobs.sort(key=lambda job: str(job.get("created_at") or ""), reverse=True)
        return copy.deepcopy(jobs[0])


    async def mark_interrupted_build_jobs(self) -> int:
        count = 0
        for job in self._build_jobs.values():
            if job.get("status") in {"queued", "running", "pause_requested"}:
                job["status"] = "interrupted"
                job["stage"] = "interrupted"
                count += 1
        return count


    async def replace_codex_graph_tasks(self, job_id: str, tasks: list[dict]) -> None:
        self._codex_graph_tasks = {
            task_id: task
            for task_id, task in self._codex_graph_tasks.items()
            if task.get("job_id") != job_id
        }
        for task in tasks:
            stored = copy.deepcopy(task)
            stored.setdefault("status", "pending")
            stored.setdefault("last_error", "")
            self._codex_graph_tasks[str(stored["task_id"])] = stored


    async def list_codex_graph_tasks(
        self, job_id: str, status: str | None = None
    ) -> list[dict]:
        tasks = [
            task
            for task in self._codex_graph_tasks.values()
            if task.get("job_id") == job_id
            and (status is None or task.get("status") == status)
        ]
        tasks.sort(key=lambda task: (str(task.get("doc_id")), int(task.get("chunk_index", 0))))
        return [copy.deepcopy(task) for task in tasks]


    async def get_codex_graph_task(self, task_id: str) -> dict | None:
        task = self._codex_graph_tasks.get(task_id)
        return copy.deepcopy(task) if task is not None else None


    async def update_codex_graph_task(
        self, task_id: str, status: str, last_error: str = ""
    ) -> bool:
        task = self._codex_graph_tasks.get(task_id)
        if task is None:
            return False
        task["status"] = status
        task["last_error"] = last_error
        return True


    async def get_latest_codex_graph_build_job(self) -> dict | None:
        job_ids = {str(task["job_id"]) for task in self._codex_graph_tasks.values()}
        jobs = [
            job
            for job in self._build_jobs.values()
            if job.get("job_id") in job_ids and job.get("status") == "waiting_agent"
        ]
        if not jobs:
            return None
        jobs.sort(key=lambda job: str(job.get("created_at") or ""), reverse=True)
        return copy.deepcopy(jobs[0])



class InMemoryGraphStore(InMemoryGraphMixin):
    """独立可实例化的内存图谱仓储。"""

    def __init__(self) -> None:
        self._lightrag_status = {}
        self._build_jobs = {}
        self._codex_graph_tasks = {}


__all__ = ["InMemoryGraphMixin", "InMemoryGraphStore"]
