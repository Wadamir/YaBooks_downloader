"""Periodic cleanup worker for expired local files."""

import asyncio
from pathlib import Path
from typing import Any

from src.utils.retention import cleanup_expired_files


async def run_retention_worker(
    library_dir: Path,
    retention_days: int,
    registry: Any,
    interval_seconds: int = 24 * 60 * 60,
) -> None:
    while True:
        await asyncio.to_thread(
            cleanup_expired_files, library_dir, retention_days
        )
        await registry.prune_missing_local_files()
        await asyncio.sleep(interval_seconds)
