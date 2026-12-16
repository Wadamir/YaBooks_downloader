"""SQLite connection management, schema creation, and legacy migrations."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = None
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize_sync(self) -> None:
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS task_events (
                    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
                    sequence INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (task_id, sequence)
                );
                CREATE TABLE IF NOT EXISTS library_items (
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
                );
                CREATE UNIQUE INDEX IF NOT EXISTS library_s3_key
                    ON library_items(storage_backend, object_key)
                    WHERE object_key IS NOT NULL;
                CREATE UNIQUE INDEX IF NOT EXISTS library_local_path
                    ON library_items(storage_backend, file_path)
                    WHERE file_path IS NOT NULL;
                """
            )
            self._migrate_legacy_s3_catalog(connection)

    @staticmethod
    def _migrate_legacy_s3_catalog(connection: sqlite3.Connection) -> None:
        legacy = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='s3_library'"
        ).fetchone()
        if not legacy:
            return

        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(s3_library)")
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
