"""Task creation, status, and progress streaming endpoints."""

import asyncio
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from src.http_api.schemas import TaskCreateRequest
from src.services.task_service import TaskLimitReached

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.post("")
async def create_task(req: TaskCreateRequest, request: Request) -> dict[str, str]:
    try:
        return await request.app.state.task_service.create_task(
            url=req.url,
            min_bitrate=req.min_bitrate,
            max_bitrate=req.max_bitrate,
            lang=req.lang,
        )
    except TaskLimitReached as exc:
        raise HTTPException(status_code=429, detail="Too many tasks in memory") from exc


@router.get("/{task_id}")
async def get_task_status(task_id: str, request: Request) -> dict[str, Any]:
    task = request.app.state.task_service.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return {
        "task_id": task["task_id"],
        "status": task["status"],
        "result": task["result"],
        "error": task["error"],
        "events_count": len(task["events"]),
    }


@router.get("/{task_id}/events")
async def stream_task_events(task_id: str, request: Request) -> StreamingResponse:
    """Stream task events using Server-Sent Events."""
    task_service = request.app.state.task_service
    if task_service.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail="Task not found")

    async def event_generator():
        sent_idx = 0
        while True:
            task = task_service.get_task(task_id)
            if task is None:
                break
            events = task["events"]
            while sent_idx < len(events):
                payload = json.dumps(events[sent_idx], ensure_ascii=False)
                yield f"data: {payload}\n\n"
                sent_idx += 1

            if task["status"] in {"completed", "failed"} and sent_idx >= len(events):
                final_payload = json.dumps(
                    {
                        "event": "stream_end",
                        "status": task["status"],
                        "error": task["error"],
                    },
                    ensure_ascii=False,
                )
                yield f"data: {final_payload}\n\n"
                break
            await asyncio.sleep(0.3)

    return StreamingResponse(event_generator(), media_type="text/event-stream")
