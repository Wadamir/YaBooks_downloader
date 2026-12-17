"""FastAPI application assembly and lifecycle management."""

import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager

from fastapi import FastAPI

from src.config import (
    FILE_RETENTION_DAYS,
    MAX_TASKS,
    MYBOOKS_DIR,
    TASK_DB_PATH,
    validate_startup_config,
)
from src.db.library_registry import LibraryRegistry
from src.db.task_store import TaskStore
from src.http_api.routes.library import router as library_router
from src.http_api.routes.tasks import router as tasks_router
from src.services.task_service import TaskService
from src.utils.retention import cleanup_expired_files
from src.workers.retention_worker import run_retention_worker
from src.workers.task_worker import TaskWorker, restore_tasks


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        validate_startup_config()
        tasks = OrderedDict()
        queue: asyncio.Queue[str] = asyncio.Queue()
        task_store = TaskStore(TASK_DB_PATH)
        library_registry = LibraryRegistry(TASK_DB_PATH)
        app.state.task_service = TaskService(tasks, queue, task_store, MAX_TASKS)
        app.state.library_registry = library_registry

        await task_store.initialize()
        await library_registry.initialize()
        await asyncio.to_thread(
            cleanup_expired_files, MYBOOKS_DIR, FILE_RETENTION_DAYS
        )
        await library_registry.prune_missing_local_files()
        await library_registry.index_local_files(MYBOOKS_DIR)
        await restore_tasks(task_store, tasks, queue)

        task_worker = asyncio.create_task(TaskWorker(tasks, queue, task_store).run())
        retention_worker = asyncio.create_task(
            run_retention_worker(MYBOOKS_DIR, FILE_RETENTION_DAYS, library_registry)
        )
        try:
            yield
        finally:
            task_worker.cancel()
            retention_worker.cancel()
            await asyncio.gather(
                task_worker, retention_worker, return_exceptions=True
            )

    app = FastAPI(title="YaBooks Downloader API", lifespan=lifespan)
    app.include_router(tasks_router)
    app.include_router(library_router)
    return app


app = create_app()
