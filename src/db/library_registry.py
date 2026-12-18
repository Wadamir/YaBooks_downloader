"""Persistent catalog of downloaded books, independent of storage backend."""

import asyncio
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.db.database import Database


class LibraryRegistry:
    def __init__(self, database_path: str | Path):
        self.database = Database(database_path)
        self.database_path = self.database.path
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

    def _initialize_sync(self) -> None:
        self.database.initialize_sync()

    def register_sync(self, item: dict[str, Any]) -> None:
        self._initialize_sync()
        resource_id = self._resource_id(item)
        item["resource_id"] = resource_id
        with self.database.connect() as connection:
            self._register_resource_sync(connection, resource_id, item)
            connection.execute(
                """INSERT INTO library_items (
                       object_id, resource_id, storage_backend, object_key, file_path, title,
                       author, resource_uuid, content_type, format, size_bytes,
                       uploaded_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(object_id) DO UPDATE SET
                       resource_id=excluded.resource_id,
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
                    resource_id,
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

    @staticmethod
    def _resource_id(item: dict[str, Any]) -> str:
        content_type = item.get("content_type") or "unknown"
        resource_uuid = item.get("resource_uuid")
        identity = (
            f"{content_type}:{resource_uuid}"
            if resource_uuid
            else f"file:{item['object_id']}"
        )
        return hashlib.sha256(identity.encode()).hexdigest()[:32]

    def _register_resource_sync(
        self, connection, resource_id: str, item: dict[str, Any]
    ) -> None:
        metadata = item.get("metadata")
        metadata_json = (
            json.dumps(metadata, ensure_ascii=False) if metadata is not None else None
        )
        original_year = self._year_value(
            metadata.get("original_year") if isinstance(metadata, dict) else None
        )
        language = metadata.get("language") if isinstance(metadata, dict) else None
        if isinstance(language, dict):
            language = language.get("code") or language.get("id") or language.get("name")
        if language is not None:
            language = str(language).strip() or None
        connection.execute(
            """INSERT INTO library_resources (
                   resource_id, resource_uuid, content_type, title, source_url,
                   original_year, language, metadata_json
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(resource_id) DO UPDATE SET
                   resource_uuid=excluded.resource_uuid,
                   content_type=excluded.content_type,
                   title=excluded.title,
                   source_url=COALESCE(excluded.source_url, library_resources.source_url),
                   original_year=COALESCE(excluded.original_year, library_resources.original_year),
                   language=COALESCE(excluded.language, library_resources.language),
                   metadata_json=COALESCE(excluded.metadata_json, library_resources.metadata_json)""",
            (
                resource_id,
                item.get("resource_uuid") or None,
                item.get("content_type"),
                item["title"],
                metadata.get("source") if isinstance(metadata, dict) else None,
                original_year,
                language,
                metadata_json,
            ),
        )
        if not isinstance(metadata, dict):
            return

        for table in (
            "library_resource_people",
            "library_resource_genres",
            "library_resource_series",
        ):
            connection.execute(f"DELETE FROM {table} WHERE resource_id = ?", (resource_id,))

        for role, field, entities_field in (
            ("author", "authors", "author_entities"),
            ("narrator", "narrators", "narrator_entities"),
        ):
            for index, (name, source_id) in enumerate(
                self._named_entities(metadata.get(entities_field) or metadata.get(field))
            ):
                person_id = self._get_or_create_entity(
                    connection, "library_people", "person_id", "name", name, source_id
                )
                connection.execute(
                    """INSERT INTO library_resource_people
                       (resource_id, role, person_id, position) VALUES (?, ?, ?, ?)""",
                    (resource_id, role, person_id, index),
                )

        for index, (name, source_id) in enumerate(
            self._named_entities(metadata.get("genre_entities") or metadata.get("genres"))
        ):
            genre_id = self._get_or_create_entity(
                connection, "library_genres", "genre_id", "name", name, source_id
            )
            connection.execute(
                """INSERT INTO library_resource_genres
                   (resource_id, genre_id, position) VALUES (?, ?, ?)""",
                (resource_id, genre_id, index),
            )

        series_rows = []
        for index, series in enumerate(metadata.get("series_list") or []):
            if not isinstance(series, dict):
                continue
            title = str(series.get("title") or "").strip()
            if not title:
                continue
            position_label = series.get("position_label") or series.get("position")
            match = re.search(r"-?\d+(?:[.,]\d+)?", str(position_label or ""))
            position_number = (
                float(match.group().replace(",", ".")) if match else None
            )
            series_uuid = series.get("uuid") or None
            series_id = self._get_or_create_entity(
                connection,
                "library_series",
                "series_id",
                "title",
                title,
                series_uuid,
            )
            series_rows.append(
                (
                    resource_id,
                    series_id,
                    str(position_label) if position_label is not None else None,
                    position_number,
                    index,
                )
            )
        connection.executemany(
            """INSERT INTO library_resource_series
               (resource_id, series_id, position_label, position_number, ordinal)
               VALUES (?, ?, ?, ?, ?)""",
            series_rows,
        )

    @staticmethod
    def _get_or_create_entity(
        connection, table: str, id_column: str, name_column: str,
        name: str, source_id: str | None,
    ) -> int:
        identity_key = f"source:{source_id}" if source_id else f"name:{name.casefold()}"
        connection.execute(
            f"INSERT OR IGNORE INTO {table} (identity_key, source_id, {name_column}) "
            "VALUES (?, ?, ?)",
            (identity_key, source_id, name),
        )
        return connection.execute(
            f"SELECT {id_column} FROM {table} WHERE identity_key = ?",
            (identity_key,),
        ).fetchone()[0]

    @staticmethod
    def _year_value(value: Any) -> int | None:
        if value is None:
            return None
        match = re.search(r"\b(\d{4})\b", str(value))
        return int(match.group(1)) if match else None

    @staticmethod
    def _named_entities(value: Any) -> list[tuple[str, str | None]]:
        if isinstance(value, str):
            values = [value]
        elif isinstance(value, list):
            values = value
        else:
            values = []
        entities = []
        for entry in values:
            name = entry.get("name") if isinstance(entry, dict) else entry
            source_id = None
            if isinstance(entry, dict):
                source_id = entry.get("uuid") or entry.get("id")
            if isinstance(name, str) and name.strip():
                entity = (name.strip(), str(source_id) if source_id else None)
                if entity not in entities:
                    entities.append(entity)
        return entities

    async def list_items(
        self,
        *,
        limit: int,
        offset: int,
        author: str | None = None,
        genre: str | None = None,
        original_year: int | None = None,
        content_type: str | None = None,
        language: str | None = None,
        series: str | None = None,
        narrator: str | None = None,
    ) -> dict[str, Any]:
        return await self._run(
            self._list_items_sync,
            limit,
            offset,
            author,
            genre,
            original_year,
            content_type,
            language,
            series,
            narrator,
        )

    def _list_items_sync(
        self,
        limit: int,
        offset: int,
        author: str | None,
        genre: str | None,
        original_year: int | None,
        content_type: str | None,
        language: str | None,
        series: str | None,
        narrator: str | None,
    ) -> dict[str, Any]:
        conditions = []
        values: list[Any] = []
        if author:
            conditions.append(
                "EXISTS (SELECT 1 FROM library_resource_people p "
                "WHERE p.resource_id=i.resource_id AND p.role='author' "
                "AND EXISTS (SELECT 1 FROM library_people pe "
                "WHERE pe.person_id=p.person_id AND pe.name = ? COLLATE NOCASE))"
            )
            values.append(author.strip())
        if narrator:
            conditions.append(
                "EXISTS (SELECT 1 FROM library_resource_people p "
                "WHERE p.resource_id=i.resource_id AND p.role='narrator' "
                "AND EXISTS (SELECT 1 FROM library_people pe "
                "WHERE pe.person_id=p.person_id AND pe.name = ? COLLATE NOCASE))"
            )
            values.append(narrator.strip())
        if genre:
            conditions.append(
                "EXISTS (SELECT 1 FROM library_resource_genres g "
                "JOIN library_genres ge ON ge.genre_id=g.genre_id "
                "WHERE g.resource_id=i.resource_id AND ge.name = ? COLLATE NOCASE)"
            )
            values.append(genre.strip())
        if original_year is not None:
            conditions.append("r.original_year = ?")
            values.append(original_year)
        if content_type:
            conditions.append("r.content_type = ? COLLATE NOCASE")
            values.append(content_type.strip())
        if language:
            conditions.append("r.language = ? COLLATE NOCASE")
            values.append(language.strip())
        if series:
            conditions.append(
                "EXISTS (SELECT 1 FROM library_resource_series s "
                "JOIN library_series se ON se.series_id=s.series_id "
                "WHERE s.resource_id=i.resource_id AND se.title = ? COLLATE NOCASE)"
            )
            values.append(series.strip())
        where_sql = " WHERE " + " AND ".join(conditions) if conditions else ""
        with self.database.connect() as connection:
            total = connection.execute(
                "SELECT COUNT(*) FROM library_items AS i "
                "LEFT JOIN library_resources AS r ON r.resource_id=i.resource_id"
                + where_sql,
                values,
            ).fetchone()[0]
            query = (
                """SELECT i.object_id, i.resource_id, i.storage_backend,
                          i.object_key, i.file_path, COALESCE(r.title, i.title),
                          i.author, COALESCE(r.resource_uuid, i.resource_uuid),
                          COALESCE(r.content_type, i.content_type), i.format,
                          i.size_bytes, i.uploaded_at, r.original_year, r.language,
                          r.source_url, COALESCE(r.metadata_json, i.metadata_json)
                   FROM library_items AS i
                   LEFT JOIN library_resources AS r ON r.resource_id = i.resource_id"""
                + where_sql
                + " ORDER BY i.uploaded_at DESC, i.object_id LIMIT ? OFFSET ?"
            )
            rows = connection.execute(
                query,
                (*values, limit, offset),
            ).fetchall()
            items = [self._row_to_item(row) for row in rows]
            self._populate_facets(connection, items)
        return {"total": total, "items": items}

    async def get_item(self, object_id: str) -> dict[str, Any] | None:
        return await self._run(self._get_item_sync, object_id)

    def _get_item_sync(self, object_id: str) -> dict[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT i.object_id, i.resource_id, i.storage_backend,
                          i.object_key, i.file_path, COALESCE(r.title, i.title),
                          i.author, COALESCE(r.resource_uuid, i.resource_uuid),
                          COALESCE(r.content_type, i.content_type), i.format,
                          i.size_bytes, i.uploaded_at, r.original_year, r.language,
                          r.source_url, COALESCE(r.metadata_json, i.metadata_json)
                   FROM library_items AS i
                   LEFT JOIN library_resources AS r ON r.resource_id = i.resource_id
                   WHERE i.object_id = ?""",
                (object_id,),
            ).fetchone()
            if row is None:
                return None
            item = self._row_to_item(row)
            self._populate_facets(connection, [item])
        return item

    @staticmethod
    def _populate_facets(connection, items: list[dict[str, Any]]) -> None:
        resource_ids = list(
            dict.fromkeys(item["resource_id"] for item in items if item.get("resource_id"))
        )
        for item in items:
            item["authors"] = []
            item["narrators"] = []
            item["genres"] = []
            item["series"] = []
        if not resource_ids:
            return

        placeholders = ",".join("?" for _ in resource_ids)
        for resource_id, role, name in connection.execute(
            f"""SELECT rp.resource_id, rp.role, p.name
                FROM library_resource_people rp
                JOIN library_people p ON p.person_id=rp.person_id
                WHERE rp.resource_id IN ({placeholders}) ORDER BY rp.position""",
            resource_ids,
        ):
            for item in items:
                if item.get("resource_id") == resource_id:
                    item["authors" if role == "author" else "narrators"].append(name)
        for resource_id, name in connection.execute(
            f"""SELECT rg.resource_id, g.name
                FROM library_resource_genres rg
                JOIN library_genres g ON g.genre_id=rg.genre_id
                WHERE rg.resource_id IN ({placeholders}) ORDER BY rg.position""",
            resource_ids,
        ):
            for item in items:
                if item.get("resource_id") == resource_id:
                    item["genres"].append(name)
        for resource_id, series_uuid, title, position_label, position_number in connection.execute(
            f"""SELECT rs.resource_id, s.source_id, s.title, rs.position_label,
                       rs.position_number
                FROM library_resource_series rs
                JOIN library_series s ON s.series_id=rs.series_id
                WHERE rs.resource_id IN ({placeholders}) ORDER BY rs.ordinal""",
            resource_ids,
        ):
            for item in items:
                if item.get("resource_id") == resource_id:
                    item["series"].append(
                        {
                            "uuid": series_uuid,
                            "title": title,
                            "position_label": position_label,
                            "position_number": position_number,
                        }
                    )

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
            with self.database.connect() as connection:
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
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT object_id, file_path FROM library_items "
                "WHERE storage_backend='local'"
            ).fetchall()
            missing = [object_id for object_id, file_path in rows if not Path(file_path).is_file()]
            connection.executemany(
                "DELETE FROM library_items WHERE object_id = ?",
                ((object_id,) for object_id in missing),
            )

    async def delete_item(self, object_id: str) -> bool:
        return await self._run(self._delete_item_sync, object_id)

    def _delete_item_sync(self, object_id: str) -> bool:
        with self.database.connect() as connection:
            cursor = connection.execute(
                "DELETE FROM library_items WHERE object_id = ?",
                (object_id,),
            )
            return cursor.rowcount > 0

    @staticmethod
    def _row_to_item(row: tuple[Any, ...]) -> dict[str, Any]:
        serialized_metadata = row[15]
        item: dict[str, Any] = {
            "object_id": row[0],
            "resource_id": row[1],
            "storage_backend": row[2],
            "object_key": row[3],
            "file_path": row[4],
            "title": row[5],
            "author": row[6],
            "resource_uuid": row[7],
            "content_type": row[8],
            "format": row[9],
            "size_bytes": row[10],
            "uploaded_at": row[11],
            "original_year": row[12],
            "language": row[13],
            "source_url": row[14],
            "metadata": (
            json.loads(serialized_metadata) if serialized_metadata is not None else None
            ),
        }
        return item
