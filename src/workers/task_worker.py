"""Consumes task IDs and runs the CLI downloader as a child process."""

import asyncio
import json
import sys
from collections.abc import MutableMapping
from contextlib import suppress
from typing import Any

from src.db.task_store import TaskStore


async def stop_process(proc: asyncio.subprocess.Process, timeout: float = 5.0) -> None:
    """Stop a child process and reap it before the worker exits."""
    if proc.returncode is not None:
        return

    with suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        with suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()


async def restore_tasks(
    store: TaskStore,
    registry: MutableMapping[str, dict[str, Any]],
    queue: asyncio.Queue[str],
) -> None:
    """Restore task history and requeue work that had not started yet."""
    for task in await store.load_tasks():
        if task["status"] in {"running", "uploading"}:
            task["status"] = "failed"
            task["error"] = "Task was interrupted by an API server restart"
            interrupted_event = {
                "event": "failed",
                "error_code": "interrupted",
                "error": task["error"],
            }
            task["events"].append(interrupted_event)
            await store.add_event(task["task_id"], interrupted_event)
            await store.save_task(task)
        registry[task["task_id"]] = task
        if task["status"] == "queued":
            await queue.put(task["task_id"])


class TaskWorker:
    def __init__(
        self,
        tasks: MutableMapping[str, dict[str, Any]],
        queue: asyncio.Queue[str],
        store: TaskStore,
    ):
        self.tasks = tasks
        self.queue = queue
        self.store = store

    async def run(self) -> None:
        """Process the queue sequentially until the application shuts down."""
        while True:
            task_id = await self.queue.get()
            try:
                task = self.tasks.get(task_id)
                if task is not None:
                    await self._run_task(task)
            finally:
                self.queue.task_done()

    async def _run_task(self, task: dict[str, Any]) -> None:
        task_id = task["task_id"]
        task["status"] = "running"
        cmd = [sys.executable, "main.py", "--json-events"]

        if task["min_bitrate"]:
            cmd.append("--min_bitrate")
        elif task["max_bitrate"]:
            cmd.append("--max_bitrate")
        if task["lang"]:
            cmd.extend(["--lang", task["lang"]])
        cmd.append(task["url"])

        proc = None
        stderr_task = None
        try:
            await self.store.save_task(task)
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            assert proc.stdout is not None
            assert proc.stderr is not None
            stderr_task = asyncio.create_task(proc.stderr.read())
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                decoded = line.decode("utf-8", errors="replace").strip()
                if not decoded:
                    continue
                try:
                    event_data = json.loads(decoded)
                except json.JSONDecodeError:
                    continue

                task["events"].append(event_data)
                await self.store.add_event(task_id, event_data)
                if event_data.get("event") == "storage_uploading":
                    task["status"] = "uploading"
                    await self.store.save_task(task)
                elif event_data.get("event") == "completed":
                    task["result"] = event_data
                elif event_data.get("event") == "failed":
                    task["error"] = event_data.get("error")

            stderr_output, _ = await asyncio.gather(stderr_task, proc.wait())
            if proc.returncode == 0 and task["status"] != "failed":
                task["status"] = "completed"
            else:
                task["status"] = "failed"
                if not task.get("error"):
                    task["error"] = stderr_output.decode(
                        "utf-8", errors="replace"
                    ).strip()
        except asyncio.CancelledError:
            if proc is not None:
                await stop_process(proc)
            if stderr_task is not None:
                await asyncio.gather(stderr_task, return_exceptions=True)
            task["status"] = "failed"
            task["error"] = "API server is shutting down"
            raise
        except Exception as exc:
            task["status"] = "failed"
            task["error"] = str(exc)
        finally:
            await self.store.save_task(task)
