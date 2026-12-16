"""ASGI entry point kept stable for `uvicorn server:app`."""

from src.http_api.app import app
from src.http_api.routes.library import (
    download_library_file,
    get_library_download_link,
    list_library,
)
from src.http_api.routes.tasks import (
    create_task,
    get_task_status,
    stream_task_events,
)
from src.http_api.schemas import TaskCreateRequest
from src.utils.language import resolve_language
from src.workers.task_worker import restore_tasks, stop_process

__all__ = [
    "app",
    "TaskCreateRequest",
    "create_task",
    "download_library_file",
    "get_library_download_link",
    "get_task_status",
    "list_library",
    "resolve_language",
    "restore_tasks",
    "stop_process",
    "stream_task_events",
]
