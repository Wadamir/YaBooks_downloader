"""Persistent catalog of downloaded books, independent of storage backend."""

import asyncio
import hashlib
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


class LibraryRegistry:
    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path)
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

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database_path, timeout=5)
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize_sync(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS library_items (
                    object_id TEXT PRIMARY KEY,
                    storage_backend TEXT NOT NULL,
                    object_key TEXT,
                    file_path TEXT,
                    title TEXT NOT NULL,
                    author TEXT,
                    resource_uuid TEXT,
                    content_type TEXT,
                    format TEXT,
                    size_bytes INTEGER NOT NULL,
                    uploaded_at TEXT NOT NULL
                )"""
            )
            connection.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS library_s3_key
                   ON library_items(storage_backend, object_key)
                   WHERE object_key IS NOT NULL"""
            )
            connection.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS library_local_path
                   ON library_items(storage_backend, file_path)
                   WHERE file_path IS NOT NULL"""
            )

            # Migrate catalog entries created by the earlier S3-only implementation.
            legacy = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='s3_library'"
            ).fetchone()
            if legacy:
                columns = {
                    row[1]
                    for row in connection.execute("PRAGMA table_info(s3_library)")
                }
                if "format" not in columns:
                    connection.execute("ALTER TABLE s3_library ADD COLUMN format TEXT")
                connection.execute(
                    """INSERT OR IGNORE INTO library_items (
                           object_id, storage_backend, object_key, file_path, title,
                           author, resource_uuid, content_type, format, size_bytes,
                           uploaded_at
                       ) SELECT object_id, 's3', object_key, NULL, title, author,
                                resource_uuid, content_type, format, size_bytes,
                                uploaded_at FROM s3_library"""
                )

    def register_sync(self, item: dict[str, Any]) -> None:
        self._initialize_sync()
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO library_items (
                       object_id, storage_backend, object_key, file_path, title,
                       author, resource_uuid, content_type, format, size_bytes,
                       uploaded_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(object_id) DO UPDATE SET
                       object_key=excluded.object_key,
                       file_path=excluded.file_path,
                       title=excluded.title,
                       author=excluded.author,
                       resource_uuid=excluded.resource_uuid,
                       content_type=excluded.content_type,
                       format=excluded.format,
                       size_bytes=excluded.size_bytes,
                       uploaded_at=excluded.uploaded_at""",
                (
                    item["object_id"],
                    item["storage_backend"],
                    item.get("object_key"),
                    item.get("file_path"),
                    item["title"],
                    item.get("author"),
                    item.get("resource_uuid"),
                    item.get("content_type"),
                    item.get("format"),
                    item["size_bytes"],
                    item["uploaded_at"],
                ),
            )

    async def list_items(self, *, limit: int, offset: int) -> dict[str, Any]:
        return await self._run(self._list_items_sync, limit, offset)

    def _list_items_sync(self, limit: int, offset: int) -> dict[str, Any]:
        with self._connect() as connection:
            total = connection.execute(
                "SELECT COUNT(*) FROM library_items"
            ).fetchone()[0]
            rows = connection.execute(
                """SELECT object_id, storage_backend, object_key, file_path,
                          title, author, resource_uuid, content_type, format,
                          size_bytes, uploaded_at
                   FROM library_items ORDER BY uploaded_at DESC, object_id
                   LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()
        return {"total": total, "items": [self._row_to_item(row) for row in rows]}

    async def get_item(self, object_id: str) -> dict[str, Any] | None:
        return await self._run(self._get_item_sync, object_id)

    def _get_item_sync(self, object_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT object_id, storage_backend, object_key, file_path,
                          title, author, resource_uuid, content_type, format,
                          size_bytes, uploaded_at
                   FROM library_items WHERE object_id = ?""",
                (object_id,),
            ).fetchone()
        return self._row_to_item(row) if row else None

    async def index_local_files(self, library_root: str | Path) -> None:
        await self._run(self._index_local_files_sync, Path(library_root))

    def _index_local_files_sync(self, library_root: Path) -> None:
        if not library_root.is_dir():
            return
        for path in library_root.rglob("*"):
            if path.is_symlink() or not path.is_file() or path.suffix.lower() not in {
                ".epub", ".cbz", ".m4b"
            }:
                continue
            resolved_path = path.resolve()
            with self._connect() as connection:
                exists = connection.execute(
                    """SELECT 1 FROM library_items
                       WHERE storage_backend='local' AND file_path=?""",
                    (str(resolved_path),),
                ).fetchone()
            if exists:
                continue
            stat = resolved_path.stat()
            object_id = hashlib.sha256(f"local:{resolved_path}".encode()).hexdigest()[:32]
            self.register_sync(
                {
                    "object_id": object_id,
                    "storage_backend": "local",
                    "file_path": str(resolved_path),
                    "title": resolved_path.stem,
                    "author": resolved_path.parent.name or None,
                    "format": resolved_path.suffix.lower().lstrip("."),
                    "size_bytes": stat.st_size,
                    "uploaded_at": datetime.fromtimestamp(
                        stat.st_mtime, timezone.utc
                    ).isoformat(),
                }
            )

    async def prune_missing_local_files(self) -> None:
        await self._run(self._prune_missing_local_files_sync)

    def _prune_missing_local_files_sync(self) -> None:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT object_id, file_path FROM library_items "
                "WHERE storage_backend='local'"
            ).fetchall()
            missing = [object_id for object_id, file_path in rows if not Path(file_path).is_file()]
            connection.executemany(
                "DELETE FROM library_items WHERE object_id = ?",
                ((object_id,) for object_id in missing),
            )

    @staticmethod
    def _row_to_item(row: tuple[Any, ...]) -> dict[str, Any]:
        fields = (
            "object_id", "storage_backend", "object_key", "file_path", "title",
            "author", "resource_uuid", "content_type", "format", "size_bytes",
            "uploaded_at",
        )
        return dict(zip(fields, row))
