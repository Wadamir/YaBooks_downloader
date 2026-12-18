import asyncio
import time
from pathlib import Path
from typing import Optional, List, Dict, Tuple

import aiofiles
import httpx
from rich.console import Console

from src.config import (
    BASE_URL,
    URLS,
    MYBOOKS_DIR,
    MAX_CONCURRENT_DOWNLOADS,
    PAGE_SIZE,
    DOWNLOAD_CHUNK_SIZE,
    AUDIO_CHUNK_SIZE,
)
from src.utils.utils import sanitize_filename, format_series_position
from src.i18n import t
from src.errors import (
    AuthenticationError,
    DownloadError,
    NetworkError,
    ResourceNotFoundError,
)

from src.utils.progress import console_output_file, emit
from src.transport.yandex_books_api import YandexBooksApi

console = Console(file=console_output_file())


class YandexBooksDownloader:
    def __init__(self):
        self.client: Optional[httpx.AsyncClient] = None
        self.api = YandexBooksApi()
        self.download_semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)
        self.bitrate_mode = "min_bit_rate"
        self.downloaded_edition_uuids: Dict[Path, str] = {}

    async def initialize(self, token: str):
        await self.api.initialize(token)
        self.client = self.api.client

    async def close(self):
        await self.api.close()
        self.client = None

    def _require_client(self) -> httpx.AsyncClient:
        if self.client is None:
            raise NetworkError("HTTP client is not initialized")
        return self.client

    def _download_headers(self, url: str) -> dict[str, str]:
        if self.api._is_trusted_api_url(url) and self.api.token:
            return {"auth-token": self.api.token}
        return {}

    async def api_get(self, url: str) -> dict:
        return await self.api.get(url)

    @staticmethod
    def _extract_item_uuid(item: dict) -> str:
        res = (
            item.get("resource")
            or item.get("book")
            or item.get("audiobook")
            or item.get("comicbook")
            or item
        )
        return res.get("uuid", "") if isinstance(res, dict) else ""

    def _add_unique_items(self, items: List[dict], all_items: List[dict], seen_uuids: set) -> int:
        added = 0
        for item in items:
            item_uuid = self._extract_item_uuid(item)
            if item_uuid:
                if item_uuid in seen_uuids:
                    continue
                seen_uuids.add(item_uuid)
            all_items.append(item)
            added += 1
        return added

    async def get_paginated_items(self, base_url: str, item_key: str, page_size: int = PAGE_SIZE) -> List[dict]:
        all_items: List[dict] = []
        seen_uuids = set()
        sep = "&" if "?" in base_url else "?"

        page = 1
        emit("download_lifecycle", kind="page", status="start", page=page, url=base_url)
        data = await self.api_get(base_url)
        emit("download_lifecycle", kind="page", status="finish", page=page, url=base_url)
        items = data.get(item_key, [])
        if not items:
            return all_items

        self._add_unique_items(items, all_items, seen_uuids)

        next_page = data.get("next_page") or data.get("next")
        if isinstance(next_page, str) and next_page:
            page_number = 2
            while next_page:
                next_url = next_page if next_page.startswith("http") else f"{BASE_URL}/{next_page.lstrip('/')}"
                emit("download_lifecycle", kind="page", status="start", page=page_number, url=next_url)
                data = await self.api_get(next_url)
                emit("download_lifecycle", kind="page", status="finish", page=page_number, url=next_url)
                items = data.get(item_key, [])
                if not items:
                    break
                if self._add_unique_items(items, all_items, seen_uuids) == 0:
                    break
                next_page = data.get("next_page") or data.get("next")
                page_number += 1
            return all_items

        page = 2
        pagination_mode = "page"
        offset = page_size

        while True:
            if pagination_mode == "page":
                url = f"{base_url}{sep}page={page}"
            else:
                url = f"{base_url}{sep}offset={offset}"

            emit("download_lifecycle", kind="page", status="start", page=page, url=url)
            data = await self.api_get(url)
            emit("download_lifecycle", kind="page", status="finish", page=page, url=url)

            items = data.get(item_key, [])
            if not items:
                break

            added = self._add_unique_items(items, all_items, seen_uuids)

            if added == 0:
                if pagination_mode == "page" and page == 2:
                    pagination_mode = "offset"
                    offset = page_size
                    continue
                break

            if pagination_mode == "page":
                page += 1
            else:
                offset += page_size

        return all_items

    async def download_file(self, url: str, filepath: Path):
        filepath.parent.mkdir(parents=True, exist_ok=True)
        if filepath.exists() and filepath.stat().st_size > 0:
            return

        temp_path = filepath.with_suffix(filepath.suffix + ".part")
        try:
            client = self._require_client()
            async with client.stream("GET", url, headers=self._download_headers(url)) as response:
                response.raise_for_status()
                async with aiofiles.open(temp_path, "wb") as f:
                    async for chunk in response.aiter_bytes(DOWNLOAD_CHUNK_SIZE):
                        await f.write(chunk)
            temp_path.replace(filepath)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise ResourceNotFoundError(url) from exc
            if exc.response.status_code == 401:
                raise AuthenticationError("Authentication failed") from exc
            if exc.response.status_code == 403:
                raise DownloadError("Download access forbidden") from exc
            if exc.response.status_code == 429:
                raise NetworkError("Too many requests") from exc
            if 400 <= exc.response.status_code < 500:
                raise DownloadError(str(exc)) from exc
            raise NetworkError(str(exc)) from exc
        except httpx.RequestError as exc:
            raise NetworkError(str(exc)) from exc
        except OSError as exc:
            raise DownloadError(str(exc)) from exc
        except Exception as e:
            if temp_path.exists():
                temp_path.unlink()
            raise DownloadError(str(e)) from e

    async def download_file_sequential(self, url: str, filepath: Path, chunk_size: int = AUDIO_CHUNK_SIZE):
        filepath.parent.mkdir(parents=True, exist_ok=True)
        if filepath.exists() and filepath.stat().st_size > 0:
            return
        temp_path = filepath.with_suffix(filepath.suffix + ".part")
        started_at = time.monotonic()
        downloaded_bytes = 0
        try:
            client = self._require_client()
            async with client.stream("GET", url, headers=self._download_headers(url)) as response:
                response.raise_for_status()
                async with aiofiles.open(temp_path, "wb") as f:
                    async for chunk in response.aiter_bytes(chunk_size):
                        await f.write(chunk)
                        downloaded_bytes += len(chunk)
            elapsed = max(time.monotonic() - started_at, 0.001)
            temp_path.replace(filepath)
            return {
                "bytes": downloaded_bytes,
                "elapsed_seconds": elapsed,
                "bytes_per_second": downloaded_bytes / elapsed,
            }
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise ResourceNotFoundError(url) from exc
            if exc.response.status_code == 401:
                raise AuthenticationError("Authentication failed") from exc
            if exc.response.status_code == 403:
                raise DownloadError("Download access forbidden") from exc
            if exc.response.status_code == 429:
                raise NetworkError("Too many requests") from exc
            if 400 <= exc.response.status_code < 500:
                raise DownloadError(str(exc)) from exc
            raise NetworkError(str(exc)) from exc
        except httpx.RequestError as exc:
            raise NetworkError(str(exc)) from exc
        except OSError as exc:
            raise DownloadError(str(exc)) from exc
        except Exception as e:
            if isinstance(e, (ResourceNotFoundError, NetworkError, DownloadError)):
                raise
            raise DownloadError(str(e)) from e

    async def download_file_content(self, url: str) -> bytes:
        try:
            client = self._require_client()
            response = await client.get(url, headers=self._download_headers(url))
            response.raise_for_status()
            return response.content
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise ResourceNotFoundError(url) from exc
            if exc.response.status_code == 401:
                raise AuthenticationError("Authentication failed") from exc
            if exc.response.status_code == 403:
                raise DownloadError("Download access forbidden") from exc
            if exc.response.status_code == 429:
                raise NetworkError("Too many requests") from exc
            if 400 <= exc.response.status_code < 500:
                raise DownloadError(str(exc)) from exc
            raise NetworkError(str(exc)) from exc
        except httpx.RequestError as exc:
            raise NetworkError(str(exc)) from exc

    def resolve_book_hierarchy(
        self,
        resource: dict,
        metadata: Optional[dict],
        default_author: str,
    ) -> Tuple[str, Optional[str], Optional[str], bool]:
        multi_series_title = resource.get("multi_author_series")
        multi_series_uuid = resource.get("multi_author_series_uuid")
        series_list = metadata.get("series_list", []) if metadata else []

        if multi_series_title:
            subseries = None
            main_series_entry = None
            for s in series_list:
                if not isinstance(s, dict) or not s.get("title"):
                    continue
                s_uuid = s.get("uuid")
                s_title = s.get("title", "")
                if (multi_series_uuid and s_uuid == multi_series_uuid) or s_title.strip().lower() == multi_series_title.strip().lower():
                    main_series_entry = s
                elif subseries is None:
                    subseries = s

            if subseries:
                pos = subseries.get("position_label") or "1"
                return multi_series_title, subseries.get("title"), format_series_position(pos), True

            pos = resource.get("series_position")
            if not pos and main_series_entry:
                raw_pos = main_series_entry.get("position_label") or "1"
                pos = format_series_position(raw_pos)
            return multi_series_title, None, pos, True

        series_name = None
        series_position = None
        if series_list and isinstance(series_list[0], dict):
            first_series = series_list[0]
            series_name = first_series.get("title")
            position = first_series.get("position_label", "1")
            series_position = format_series_position(position)

        return default_author, series_name, series_position, False

    def build_book_path(
        self,
        author_name: str,
        title: str,
        series_name: Optional[str] = None,
        series_position: Optional[str] = None,
        ext: str = "",
        resource_uuid: Optional[str] = None,
        is_series_root: bool = False,
    ) -> Path:
        if not is_series_root:
            author_name = self.format_author_name(author_name)
        root_folder = sanitize_filename(author_name)
        title = sanitize_filename(title)

        if series_name:
            series_name = sanitize_filename(series_name)
            base = MYBOOKS_DIR / root_folder / series_name
            base_filename = f"{series_position} - {title}" if series_position else title
        else:
            base = MYBOOKS_DIR / root_folder
            base_filename = f"{series_position} - {title}" if (is_series_root and series_position) else title

        if not ext:
            candidate = (base / base_filename).resolve()
            library_root = MYBOOKS_DIR.resolve()
            try:
                candidate.relative_to(library_root)
            except ValueError as exc:
                raise DownloadError("Resolved download path is outside the library directory") from exc
            return candidate

        edition = 1
        while True:
            filename = base_filename if edition == 1 else f"{base_filename} ({t('edition')} {edition})"
            candidate_base = base / filename
            final_file = Path(f"{candidate_base}{ext}")
            resolved_candidate = final_file.resolve()
            library_root = MYBOOKS_DIR.resolve()
            try:
                resolved_candidate.relative_to(library_root)
            except ValueError as exc:
                raise DownloadError("Resolved download path is outside the library directory") from exc

            recorded_uuid = self.downloaded_edition_uuids.get(final_file)
            if recorded_uuid == resource_uuid:
                return candidate_base

            if not final_file.exists() and recorded_uuid is None:
                if resource_uuid:
                    self.downloaded_edition_uuids[final_file] = resource_uuid
                return candidate_base

            edition += 1

    def check_availability(self, info: dict, content_type: str) -> bool:
        resource = info.get(content_type, info)
        can_be_read = resource.get("can_be_read", True)
        return can_be_read is not False

    @staticmethod
    def format_author_name(name: str) -> str:
        parts = name.strip().split()
        if len(parts) == 2:
            return f"{parts[1]} {parts[0]}"
        elif len(parts) == 3:
            return f"{parts[2]} {parts[0]} {parts[1]}"
        return name

    def extract_authors(self, data: dict) -> List[str]:
        authors = []
        for author_obj in data.get("authors_objects", []):
            if isinstance(author_obj, dict):
                name = author_obj.get("name") or author_obj.get("title", "")
                if name and name not in authors:
                    authors.append(name)

        authors_field = data.get("authors", [])
        if isinstance(authors_field, str) and authors_field:
            for author in authors_field.split(","):
                author = author.strip()
                if author and author not in authors:
                    authors.append(author)
        elif isinstance(authors_field, list):
            for author in authors_field:
                name = author.get("name") if isinstance(author, dict) else author
                if name and name not in authors:
                    authors.append(name)

        return authors

    def extract_narrators(self, data: dict) -> List[str]:
        narrators = []
        for narrator_obj in data.get("narrators_objects", []):
            if isinstance(narrator_obj, dict):
                name = narrator_obj.get("name") or narrator_obj.get("title", "")
                if name and name not in narrators:
                    narrators.append(name)

        narrators_field = data.get("narrators", [])
        if isinstance(narrators_field, str) and narrators_field:
            for narrator in narrators_field.split(","):
                narrator = narrator.strip()
                if narrator and narrator not in narrators:
                    narrators.append(narrator)
        elif isinstance(narrators_field, list):
            for narrator in narrators_field:
                name = narrator.get("name") if isinstance(narrator, dict) else narrator
                if name and name not in narrators:
                    narrators.append(name)

        return narrators

    @staticmethod
    def extract_named_entities(data: dict, book_data: dict, field: str) -> list[dict]:
        entities: list[dict] = []
        for source in (data, book_data):
            candidates = []
            object_values = source.get(f"{field}_objects", [])
            field_values = source.get(field, [])
            candidates.extend(object_values if isinstance(object_values, list) else [])
            if isinstance(field_values, str):
                candidates.extend(field_values.split(","))
            elif isinstance(field_values, list):
                candidates.extend(field_values)
            for candidate in candidates:
                if isinstance(candidate, dict):
                    name = candidate.get("name") or candidate.get("title")
                    source_id = candidate.get("uuid") or candidate.get("id")
                else:
                    name = candidate
                    source_id = None
                if not isinstance(name, str) or not name.strip():
                    continue
                name = name.strip()
                existing = next(
                    (entry for entry in entities if entry["name"].casefold() == name.casefold()),
                    None,
                )
                if existing is None:
                    entities.append(
                        {"name": name, "uuid": str(source_id) if source_id else None}
                    )
                elif not existing.get("uuid") and source_id:
                    existing["uuid"] = str(source_id)
        return entities

    async def get_resource_info(self, uuid: str, content_type: str) -> Tuple[dict, dict]:
        urls = {
            "book": URLS["books_info"].format(uuid=uuid),
            "audiobook": URLS["audiobooks_info"].format(uuid=uuid),
            "comicbook": URLS["comicbooks_info"].format(uuid=uuid),
        }
        url = urls.get(content_type)
        if not url:
            raise ValueError(f"{t('unknown_type')}: {content_type}")
        
        info = await self.api_get(url)
        metadata = self.extract_metadata(info, content_type)
        return info, metadata

    def extract_metadata(self, data: dict, content_type: str = "book") -> dict:
        book_data = data.get(content_type, data)

        uuid = book_data.get("uuid", "")
        title = book_data.get("title", t("unknown"))
        authors = self.extract_authors(data) or self.extract_authors(book_data)
        narrators = self.extract_narrators(data) or self.extract_narrators(book_data)
        author_entities = self.extract_named_entities(data, book_data, "authors")
        narrator_entities = self.extract_named_entities(data, book_data, "narrators")
        annotation = book_data.get("annotation", "")

        EXCLUDED_TOPICS = {t("excluded_virtual_narrator"), t("excluded_audio")}
        topics = book_data.get("topics", [])
        genres = []
        genre_entities = []
        if isinstance(topics, list):
            for topic in topics:
                if isinstance(topic, dict):
                    name = topic.get("title") or topic.get("name") or ""
                    if name and name not in EXCLUDED_TOPICS:
                        genres.append(name)
                        genre_entities.append(
                            {
                                "name": name,
                                "uuid": str(topic.get("uuid") or topic.get("id"))
                                if topic.get("uuid") or topic.get("id")
                                else None,
                            }
                        )
                elif isinstance(topic, str) and topic not in EXCLUDED_TOPICS:
                    genres.append(topic)
                    genre_entities.append({"name": topic, "uuid": None})

        publishers_data = book_data.get("publishers", [])
        publishers = []
        if isinstance(publishers_data, list):
            for publisher in publishers_data:
                if isinstance(publisher, dict):
                    name = publisher.get("title") or publisher.get("name") or ""
                    if name:
                        publishers.append(name)
                elif isinstance(publisher, str):
                    publishers.append(publisher)

        series_data = book_data.get("series_list") or data.get("series_list", [])
        series_list = []
        if isinstance(series_data, list):
            for series in series_data:
                if isinstance(series, dict):
                    series_info = {
                        "title": series.get("title", ""),
                        "position_label": series.get("position_label") or series.get("position", ""),
                        "uuid": series.get("uuid", ""),
                    }
                    series_list.append(series_info)

        cover_data = data.get("cover") or book_data.get("cover", {})
        cover_url = None
        if isinstance(cover_data, dict):
            cover_url = cover_data.get("large") or cover_data.get("medium") or cover_data.get("small")

        original_year = book_data.get("original_year")
        page_count = (
            book_data.get("pages_count")
            or book_data.get("page_count")
            or book_data.get("paper_page_count")
            or book_data.get("pages")
            or data.get("pages_count")
            or data.get("page_count")
            or data.get("paper_page_count")
            or data.get("pages")
        )
        duration_seconds = None
        duration_data = book_data.get("duration") or data.get("duration")
        if isinstance(duration_data, dict):
            duration_seconds = duration_data.get("seconds")
        elif duration_data is not None:
            duration_seconds = duration_data
        if duration_seconds is not None:
            try:
                duration_seconds = float(duration_seconds)
            except (TypeError, ValueError):
                duration_seconds = None
        owner_catalog_title = book_data.get("owner_catalog_title")
        language = book_data.get("language")
        age_restriction = book_data.get("age_restriction")
        publication_date = book_data.get("publication_date")
        isbn = book_data.get("isbn")

        type_url_map = {"book": "books", "audiobook": "audiobooks", "comicbook": "comicbooks"}
        url_type = type_url_map.get(content_type, "books")
        source = f"https://books.yandex.ru/{url_type}/{uuid}"

        metadata = {
            "title": title,
            "authors": authors,
            "author_entities": author_entities,
            "narrators": narrators,
            "narrator_entities": narrator_entities,
            "annotation": annotation,
            "genres": genres,
            "genre_entities": genre_entities,
            "publishers": publishers,
            "series_list": series_list,
            "cover_url": cover_url,
            "uuid": uuid,
            "content_type": content_type,
            "source": source,
            "original_year": original_year,
            "page_count": page_count,
            "duration": duration_seconds,
            "duration_seconds": duration_seconds,
            "owner_catalog_title": owner_catalog_title,
            "language": language,
            "age_restriction": age_restriction,
            "publication_date": publication_date,
            "isbn": isbn,
        }

        return metadata

    async def get_series_title(self, series_uuid: str, books: List[dict]) -> str:
        data = await self.api_get(f"{BASE_URL}/series/{series_uuid}")
        series_obj = data.get("series", data)
        if isinstance(series_obj, dict) and series_obj.get("title"):
            return series_obj["title"]

        for b in books:
            b_uuid = b.get("uuid")
            rtype = b.get("resource_type", "book")
            if not b_uuid:
                continue
            _, meta = await self.get_resource_info(b_uuid, rtype)
            for s in meta.get("series_list", []):
                if s.get("uuid") == series_uuid and s.get("title"):
                    return s["title"]
            if meta.get("series_list") and meta["series_list"][0].get("title"):
                return meta["series_list"][0]["title"]

        return f"{t('series')} {series_uuid}"

    async def get_series_books(self, series_uuid: str) -> List[dict]:
        url = URLS["series_parts"].format(uuid=series_uuid)
        parts = await self.get_paginated_items(url, "parts")
        
        books = []
        for idx, part in enumerate(parts, start=1):
            resource = part.get("resource") or part.get("book") or part.get("audiobook") or part.get("comicbook")
            if not resource:
                continue
            
            position = part.get("position_label") or part.get("position") or idx
            series_position = format_series_position(position)
            
            books.append({
                "uuid": resource.get("uuid", ""),
                "title": resource.get("title", t("unknown")),
                "authors": self.extract_authors(resource),
                "resource_type": part.get("resource_type", "book"),
                "series_position": series_position,
            })
        
        return books
