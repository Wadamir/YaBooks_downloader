"""Application operations for creating and looking up API tasks."""

import uuid
from collections.abc import MutableMapping
from typing import Any

from src.db.task_store import TaskStore
from src.utils.language import resolve_language


class TaskLimitReached(Exception):
    """Raised when all retained task slots are occupied by active work."""


class TaskService:
    def __init__(
        self,
        tasks: MutableMapping[str, dict[str, Any]],
        queue,
        store: TaskStore,
        max_tasks: int,
    ):
        self.tasks = tasks
        self.queue = queue
        self.store = store
        self.max_tasks = max_tasks

    async def create_task(
        self,
        *,
        url: str,
        min_bitrate: bool,
        max_bitrate: bool,
        lang: str | None,
    ) -> dict[str, str]:
        while len(self.tasks) >= self.max_tasks:
            for old_task_id, old_task in list(self.tasks.items()):
                if old_task["status"] in ("completed", "failed"):
                    del self.tasks[old_task_id]
                    await self.store.delete_task(old_task_id)
                    break
            else:
                raise TaskLimitReached

        task_id = str(uuid.uuid4())[:8]
        task = {
            "task_id": task_id,
            "url": url,
            "min_bitrate": min_bitrate,
            "max_bitrate": max_bitrate,
            "lang": resolve_language(lang),
            "status": "queued",
            "events": [],
            "result": None,
            "error": None,
        }
        self.tasks[task_id] = task
        await self.store.save_task(task)
        await self.queue.put(task_id)
        return {"task_id": task_id, "status": "queued"}

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        return self.tasks.get(task_id)
