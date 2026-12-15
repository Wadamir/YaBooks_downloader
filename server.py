import asyncio
import json
import os
import sys
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

# Storage for tasks and task queue
tasks_db: Dict[str, Dict[str, Any]] = {}
task_queue: asyncio.Queue[str] = asyncio.Queue()


class TaskCreateRequest(BaseModel):
    url: str
    min_bitrate: bool = False
    max_bitrate: bool = False
    lang: Optional[str] = None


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

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            assert proc.stdout is not None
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
                    if event_data.get("event") == "completed":
                        task["result"] = event_data
                    elif event_data.get("event") == "failed":
                        task["error"] = event_data.get("error")
                except json.JSONDecodeError:
                    pass

            await proc.wait()
            if proc.returncode == 0 and task["status"] != "failed":
                task["status"] = "completed"
            else:
                task["status"] = "failed"
                if not task.get("error") and proc.stderr:
                    err_out = await proc.stderr.read()
                    task["error"] = err_out.decode("utf-8", errors="replace").strip()

        except Exception as exc:
            task["status"] = "failed"
            task["error"] = str(exc)
        finally:
            task_queue.task_done()


@asynccontextmanager
async def lifespan(app: FastAPI):
    worker = asyncio.create_task(worker_loop())
    yield
    worker.cancel()


app = FastAPI(title="YaBooks Downloader API", lifespan=lifespan)


@app.post("/tasks")
async def create_task(req: TaskCreateRequest) -> Dict[str, Any]:
    task_id = str(uuid.uuid4())[:8]
    tasks_db[task_id] = {
        "task_id": task_id,
        "url": req.url,
        "min_bitrate": req.min_bitrate,
        "max_bitrate": req.max_bitrate,
        "lang": req.lang or os.getenv("YABOOK_LANG", "ru"),
        "status": "queued",
        "events": [],
        "result": None,
        "error": None,
    }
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
            task = tasks_db[task_id]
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
