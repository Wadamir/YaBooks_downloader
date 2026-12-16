"""Cleanup for expired files in the download library."""

import time
from pathlib import Path
from typing import Optional


def cleanup_expired_files(
    library: Path,
    retention_days: int,
    *,
    now: Optional[float] = None,
) -> int:
    """Delete regular files older than the configured age; zero disables cleanup."""
    if retention_days <= 0 or not library.is_dir():
        return 0

    cutoff = (time.time() if now is None else now) - retention_days * 24 * 60 * 60
    deleted = 0
    for path in library.rglob("*"):
        try:
            if path.is_symlink() or not path.is_file():
                continue
            if path.stat().st_mtime < cutoff:
                path.unlink()
                deleted += 1
        except OSError:
            continue
    return deleted
