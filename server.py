import asyncio
import json
import mimetypes
import sys
import uuid
from contextlib import asynccontextmanager, suppress
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, field_validator
from src.config import (
    DEFAULT_LANGUAGE,
    FILE_RETENTION_DAYS,
    MAX_TASKS,
    MYBOOKS_DIR,
    S3_PRESIGNED_URL_TTL,
    TASK_DB_PATH,
    validate_storage_config,
)
from src.services.task_store import TaskStore
from src.services.library_registry import LibraryRegistry
from src.services.storage import create_download_url
from src.utils.retention import cleanup_expired_files

# Storage for tasks and task queue
tasks_db: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
task_queue: asyncio.Queue[str] = asyncio.Queue()
task_store = TaskStore(TASK_DB_PATH)
library_registry = LibraryRegistry(TASK_DB_PATH)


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


class TaskCreateRequest(BaseModel):
    url: str
    min_bitrate: bool = False
    max_bitrate: bool = False
    lang: Optional[str] = None

    @field_validator("url")
    @classmethod
    def validate_yandex_books_url(cls, url: str) -> str:
        parsed = urlsplit(url.strip())
        hostname = parsed.hostname.lower() if parsed.hostname else ""
        if parsed.scheme != "https" or hostname != "books.yandex.ru":
            raise ValueError("URL must use https://books.yandex.ru")
        if parsed.username or parsed.password:
            raise ValueError("URL must not contain credentials")
        return url.strip()


def resolve_language(requested: Optional[str], configured: Optional[str] = None) -> str:
    """Use a supported requested language, then configured language, then English."""
    supported = {"ru", "en"}
    requested_language = requested.strip().lower() if requested else ""
    if requested_language in supported:
        return requested_language

    configured_language = (configured or DEFAULT_LANGUAGE).strip().lower()
    return configured_language if configured_language in supported else "en"


async def restore_tasks(
    store: TaskStore,
    registry: OrderedDict[str, Dict[str, Any]],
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


async def retention_loop() -> None:
    """Run library cleanup at startup and once per day."""
    while True:
        await asyncio.to_thread(
            cleanup_expired_files, MYBOOKS_DIR, FILE_RETENTION_DAYS
        )
        await library_registry.prune_missing_local_files()
        await asyncio.sleep(24 * 60 * 60)


async def worker_loop() -> None:
    """Background worker that sequentially processes the task queue."""
    while True:
        task_id = await task_queue.get()
        task = tasks_db.get(task_id)
        if not task:
            task_queue.task_done()
            continue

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
            await task_store.save_task(task)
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
                    task["events"].append(event_data)
                    await task_store.add_event(task_id, event_data)
                    if event_data.get("event") == "storage_uploading":
                        task["status"] = "uploading"
                        await task_store.save_task(task)
                    elif event_data.get("event") == "completed":
                        task["result"] = event_data
                    elif event_data.get("event") == "failed":
                        task["error"] = event_data.get("error")
                except json.JSONDecodeError:
                    pass

            stderr_output, _ = await asyncio.gather(stderr_task, proc.wait())
            if proc.returncode == 0 and task["status"] != "failed":
                task["status"] = "completed"
            else:
                task["status"] = "failed"
                if not task.get("error"):
                    task["error"] = stderr_output.decode("utf-8", errors="replace").strip()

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
            try:
                await task_store.save_task(task)
            finally:
                task_queue.task_done()


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_storage_config()
    await task_store.initialize()
    await library_registry.initialize()
    await asyncio.to_thread(cleanup_expired_files, MYBOOKS_DIR, FILE_RETENTION_DAYS)
    await library_registry.prune_missing_local_files()
    await library_registry.index_local_files(MYBOOKS_DIR)
    await restore_tasks(task_store, tasks_db, task_queue)

    worker = asyncio.create_task(worker_loop())
    retention_worker = asyncio.create_task(retention_loop())
    yield
    worker.cancel()
    retention_worker.cancel()
    with suppress(asyncio.CancelledError):
        await worker
    with suppress(asyncio.CancelledError):
        await retention_worker


app = FastAPI(title="YaBooks Downloader API", lifespan=lifespan)


@app.get("/library")
async def list_library(limit: int = 50, offset: int = 0) -> Dict[str, Any]:
    if limit < 1 or limit > 200 or offset < 0:
        raise HTTPException(status_code=422, detail="Invalid pagination parameters")
    result = await library_registry.list_items(limit=limit, offset=offset)
    for item in result["items"]:
        item.pop("object_key", None)
        item.pop("file_path", None)
    return result


@app.get("/library/{object_id}/link")
async def get_library_download_link(object_id: str, request: Request) -> Dict[str, Any]:
    item = await library_registry.get_item(object_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Library item not found")
    if item["storage_backend"] == "s3":
        try:
            download_url = await asyncio.to_thread(
                create_download_url, item["object_key"]
            )
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail="Could not create S3 download link"
            ) from exc
        expires_in = S3_PRESIGNED_URL_TTL
    else:
        download_url = str(
            request.url_for("download_library_file", object_id=object_id)
        )
        expires_in = None
    return {
        "object_id": item["object_id"],
        "storage_backend": item["storage_backend"],
        "object_key": item["object_key"],
        "download_url": download_url,
        "url_expires_in": expires_in,
    }


@app.get("/library/{object_id}/download", name="download_library_file")
async def download_library_file(object_id: str) -> FileResponse:
    item = await library_registry.get_item(object_id)
    if item is None or item["storage_backend"] != "local":
        raise HTTPException(status_code=404, detail="Local library item not found")
    file_path = Path(item["file_path"])
    try:
        resolved_file = file_path.resolve(strict=True)
        resolved_file.relative_to(MYBOOKS_DIR.resolve())
    except (OSError, ValueError):
        await library_registry.prune_missing_local_files()
        raise HTTPException(status_code=404, detail="Local library file not found")
    media_type = mimetypes.guess_type(resolved_file.name)[0]
    return FileResponse(
        resolved_file,
        media_type=media_type or "application/octet-stream",
        filename=resolved_file.name,
    )


@app.post("/tasks")
async def create_task(req: TaskCreateRequest) -> Dict[str, Any]:
    while len(tasks_db) >= MAX_TASKS:
        for old_task_id, old_task in list(tasks_db.items()):
            if old_task["status"] in ("completed", "failed"):
                del tasks_db[old_task_id]
                await task_store.delete_task(old_task_id)
                break
        else:
            raise HTTPException(status_code=429, detail="Too many tasks in memory")

    task_id = str(uuid.uuid4())[:8]
    tasks_db[task_id] = {
        "task_id": task_id,
        "url": req.url,
        "min_bitrate": req.min_bitrate,
        "max_bitrate": req.max_bitrate,
        "lang": resolve_language(req.lang),
        "status": "queued",
        "events": [],
        "result": None,
        "error": None,
    }
    await task_store.save_task(tasks_db[task_id])
    await task_queue.put(task_id)
    return {"task_id": task_id, "status": "queued"}


@app.get("/tasks/{task_id}")
async def get_task_status(task_id: str) -> Dict[str, Any]:
    task = tasks_db.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return {
        "task_id": task["task_id"],
        "status": task["status"],
        "result": task["result"],
        "error": task["error"],
        "events_count": len(task["events"]),
    }


@app.get("/tasks/{task_id}/events")
async def stream_task_events(task_id: str):
    """Server-Sent Events (SSE)."""
    if task_id not in tasks_db:
        raise HTTPException(status_code=404, detail="Task not found")

    async def event_generator():
        sent_idx = 0
        while True:
            task = tasks_db.get(task_id)
            if task is None:
                break
            events: List[Dict[str, Any]] = task["events"]

            while sent_idx < len(events):
                payload = json.dumps(events[sent_idx], ensure_ascii=False)
                yield f"data: {payload}\n\n"
                sent_idx += 1

            if task["status"] in ("completed", "failed") and sent_idx >= len(events):
                final_payload = json.dumps(
                    {"event": "stream_end", "status": task["status"], "error": task["error"]},
                    ensure_ascii=False,
                )
                yield f"data: {final_payload}\n\n"
                break

            await asyncio.sleep(0.3)

    return StreamingResponse(event_generator(), media_type="text/event-stream")
