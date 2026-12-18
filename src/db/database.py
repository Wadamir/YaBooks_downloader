"""SQLite connection management, schema creation, and legacy migrations."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Generator


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    @contextmanager
    def connect(self) -> Generator[sqlite3.Connection, None, None]:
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
                    resource_id TEXT REFERENCES library_resources(resource_id),
                    storage_backend TEXT NOT NULL,
                    object_key TEXT,
                    file_path TEXT,
                    title TEXT NOT NULL,
                    author TEXT,
                    resource_uuid TEXT,
                    content_type TEXT,
                    format TEXT,
                    size_bytes INTEGER NOT NULL,
                    uploaded_at TEXT NOT NULL,
                    metadata_json TEXT
                );
                CREATE TABLE IF NOT EXISTS library_resources (
                    resource_id TEXT PRIMARY KEY,
                    resource_uuid TEXT,
                    content_type TEXT,
                    title TEXT NOT NULL,
                    source_url TEXT,
                    original_year INTEGER,
                    language TEXT,
                    metadata_json TEXT,
                    UNIQUE(content_type, resource_uuid)
                );
                CREATE TABLE IF NOT EXISTS library_resource_people (
                    resource_id TEXT NOT NULL REFERENCES library_resources(resource_id)
                        ON DELETE CASCADE,
                    person_id INTEGER NOT NULL REFERENCES library_people(person_id),
                    role TEXT NOT NULL CHECK(role IN ('author', 'narrator')),
                    position INTEGER NOT NULL,
                    PRIMARY KEY(resource_id, role, position),
                    UNIQUE(resource_id, role, person_id)
                );
                CREATE TABLE IF NOT EXISTS library_resource_genres (
                    resource_id TEXT NOT NULL REFERENCES library_resources(resource_id)
                        ON DELETE CASCADE,
                    genre_id INTEGER NOT NULL REFERENCES library_genres(genre_id),
                    position INTEGER NOT NULL,
                    PRIMARY KEY(resource_id, position),
                    UNIQUE(resource_id, genre_id)
                );
                CREATE TABLE IF NOT EXISTS library_resource_series (
                    resource_id TEXT NOT NULL REFERENCES library_resources(resource_id)
                        ON DELETE CASCADE,
                    series_id INTEGER NOT NULL REFERENCES library_series(series_id),
                    position_label TEXT,
                    position_number REAL,
                    ordinal INTEGER NOT NULL,
                    PRIMARY KEY(resource_id, ordinal)
                );
                CREATE TABLE IF NOT EXISTS library_people (
                    person_id INTEGER PRIMARY KEY,
                    identity_key TEXT NOT NULL UNIQUE,
                    source_id TEXT,
                    name TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS library_genres (
                    genre_id INTEGER PRIMARY KEY,
                    identity_key TEXT NOT NULL UNIQUE,
                    source_id TEXT,
                    name TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS library_series (
                    series_id INTEGER PRIMARY KEY,
                    identity_key TEXT NOT NULL UNIQUE,
                    source_id TEXT,
                    title TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS library_s3_key
                    ON library_items(storage_backend, object_key)
                    WHERE object_key IS NOT NULL;
                CREATE UNIQUE INDEX IF NOT EXISTS library_local_path
                    ON library_items(storage_backend, file_path)
                    WHERE file_path IS NOT NULL;
                """
            )
            library_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(library_items)")
            }
            if "metadata_json" not in library_columns:
                connection.execute("ALTER TABLE library_items ADD COLUMN metadata_json TEXT")
            if "resource_id" not in library_columns:
                connection.execute("ALTER TABLE library_items ADD COLUMN resource_id TEXT")
            connection.executescript(
                """
                CREATE INDEX IF NOT EXISTS library_resources_original_year
                    ON library_resources(original_year);
                CREATE INDEX IF NOT EXISTS library_resources_content_type
                    ON library_resources(content_type);
                CREATE INDEX IF NOT EXISTS library_resources_language
                    ON library_resources(language);
                CREATE INDEX IF NOT EXISTS library_resource_people_filter
                    ON library_resource_people(role, person_id, resource_id);
                CREATE INDEX IF NOT EXISTS library_resource_people_by_resource
                    ON library_resource_people(resource_id, role, position);
                CREATE INDEX IF NOT EXISTS library_resource_genres_filter
                    ON library_resource_genres(genre_id, resource_id);
                CREATE INDEX IF NOT EXISTS library_resource_genres_by_resource
                    ON library_resource_genres(resource_id, position);
                CREATE INDEX IF NOT EXISTS library_resource_series_filter
                    ON library_resource_series(series_id, position_number, resource_id);
                CREATE INDEX IF NOT EXISTS library_resource_series_by_resource
                    ON library_resource_series(resource_id, ordinal);
                CREATE INDEX IF NOT EXISTS library_people_name
                    ON library_people(name COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS library_genres_name
                    ON library_genres(name COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS library_series_title
                    ON library_series(title COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS library_items_resource_id
                    ON library_items(resource_id);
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
