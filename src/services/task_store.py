"""SQLite persistence for API tasks and their progress events."""

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any


class TaskStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = asyncio.Lock()

    async def _run(self, operation, *args):
        async with self._lock:
            task = asyncio.create_task(asyncio.to_thread(operation, *args))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                try:
                    await task
                except Exception:
                    pass
                raise

    async def initialize(self) -> None:
        await self._run(self._initialize_sync)

    def _initialize_sync(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=5) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS task_events (
                    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
                    sequence INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (task_id, sequence)
                )"""
            )

    async def load_tasks(self) -> list[dict[str, Any]]:
        return await self._run(self._load_tasks_sync)

    def _load_tasks_sync(self) -> list[dict[str, Any]]:
        with sqlite3.connect(self.path, timeout=5) as connection:
            rows = connection.execute(
                "SELECT task_id, status, payload FROM tasks ORDER BY rowid"
            ).fetchall()
            events_by_task: dict[str, list[dict[str, Any]]] = {}
            for task_id, payload in connection.execute(
                "SELECT task_id, payload FROM task_events ORDER BY task_id, sequence"
            ):
                events_by_task.setdefault(task_id, []).append(json.loads(payload))

        tasks = []
        for task_id, status, payload in rows:
            task = json.loads(payload)
            task["task_id"] = task_id
            task["status"] = status
            task["events"] = events_by_task.get(task_id, [])
            tasks.append(task)
        return tasks

    async def save_task(self, task: dict[str, Any]) -> None:
        task_id = task["task_id"]
        status = task["status"]
        payload = {key: value for key, value in task.items() if key != "events"}
        serialized = json.dumps(payload, ensure_ascii=False)
        await self._run(self._save_task_sync, task_id, status, serialized)

    def _save_task_sync(self, task_id: str, status: str, payload: str) -> None:
        with sqlite3.connect(self.path, timeout=5) as connection:
            connection.execute(
                """INSERT INTO tasks(task_id, status, payload) VALUES (?, ?, ?)
                   ON CONFLICT(task_id) DO UPDATE SET
                   status=excluded.status, payload=excluded.payload""",
                (
                    task_id,
                    status,
                    payload,
                ),
            )

    async def add_event(self, task_id: str, event: dict[str, Any]) -> None:
        serialized = json.dumps(event, ensure_ascii=False)
        await self._run(self._add_event_sync, task_id, serialized)

    def _add_event_sync(self, task_id: str, serialized_event: str) -> None:
        with sqlite3.connect(self.path, timeout=5) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute(
                """INSERT INTO task_events(task_id, sequence, payload)
                   VALUES (?, (SELECT COALESCE(MAX(sequence) + 1, 0)
                              FROM task_events WHERE task_id = ?), ?)""",
                (task_id, task_id, serialized_event),
            )

    async def delete_task(self, task_id: str) -> None:
        await self._run(self._delete_task_sync, task_id)

    def _delete_task_sync(self, task_id: str) -> None:
        with sqlite3.connect(self.path, timeout=5) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("DELETE FROM tasks WHERE task_id = ?", (task_id,))
