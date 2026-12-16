#!/usr/bin/env python3
"""Downloader for Yandex Books."""
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional, List, Tuple

sys.path.insert(0, str(Path(__file__).parent))

from rich.console import Console
from rich.prompt import Prompt
from rich.table import Table

from src.config import (
    BASE_URL,
    URLS,
    TITLE_MAX_LENGTH,
    MYBOOKS_DIR,
    DOWNLOAD_RETRY_ATTEMPTS,
    DOWNLOAD_RETRY_DELAY,
    MAX_CONCURRENT_DOWNLOADS,
    LOG_LEVEL,
    LOG_JSON,
    FILE_RETENTION_DAYS,
    TASK_DB_PATH,
    validate_storage_config,
)
from src.auth import get_auth_token
from src.downloaders.base import YandexBooksDownloader
from src.downloaders.books import BooksDownloader
from src.downloaders.audiobooks import AudiobooksDownloader
from src.downloaders.comics import ComicsDownloader
from src.utils.progress import emit, json_events_enabled, console_output_file
from src.utils.utils import SystemExitException
from src.utils.logger import setup_logger
from src.utils.retention import cleanup_expired_files
from src.db.library_registry import LibraryRegistry
from src.i18n import t, set_language
from src.context import DownloadContext, DownloadProgress
from src.pipeline.engine import DownloadEngine
from src.errors import (
    DownloadError,
    FFmpegNotAvailableError,
    ResourceNotFoundError,
    ResourceUnavailableError,
    YabooksError,
)
from src.stages import DownloadStage

console = Console(
    file=console_output_file()
)


TYPE_NAMES_ICON = {
    "book": f"📚 EPUB ({t('book')})",
    "audiobook": f"🎧 {t('audiobook')}",
    "comicbook": f"🎨 {t('comic')}",
}
CONTENT_TYPE_LABELS = {
    "book": t("book"),
    "audiobook": t("audiobook"),
    "comicbook": t("comic"),
}
CONTENT_TYPE_PLURAL = {
    "book": t("book_plural"),
    "audiobook": t("audiobook_plural"),
    "comicbook": t("comic_plural"),
}
DOWNLOAD_TYPE_NAMES = {
    "audiobook": t("audiobook_plural"),
    "book": t("book_plural"),
    "comicbook": t("comic_plural"),
}
RESOURCE_TYPE_NAMES = {
    "book": t("book").lower(),
    "audiobook": t("audiobook").lower(),
    "comicbook": t("comic").lower(),
    "series": t("series").lower(),
    "authors": t("authors").lower(),
}


def pad_title(title: str) -> str:
    if len(title) > TITLE_MAX_LENGTH:
        title = title[:TITLE_MAX_LENGTH-3] + "..."
    return title.ljust(TITLE_MAX_LENGTH)


def pad_number(num: int, total: int) -> str:
    width = len(str(total))
    return f"{num:0{width}d}"


class YaBooksApp:
    def __init__(self):
        MYBOOKS_DIR.mkdir(parents=True, exist_ok=True)
        self.downloader = YandexBooksDownloader()
        self.books = BooksDownloader(self.downloader)
        self.audiobooks = AudiobooksDownloader(self.downloader)
        self.comics = ComicsDownloader(self.downloader)
        self.engine = DownloadEngine(
            max_concurrent_downloads=MAX_CONCURRENT_DOWNLOADS,
            retry_attempts=DOWNLOAD_RETRY_ATTEMPTS,
            retry_delay=DOWNLOAD_RETRY_DELAY,
        )
        self.bitrate_set = False
        self.ffmpeg_available = False
        self.batch_failed = False

    def progress_callback(
        self,
        stage: DownloadStage,
        data: DownloadProgress,
        context: DownloadContext | None = None,
    ) -> None:
        if stage == DownloadStage.FETCHING_INFO:
            if context is not None and context.fetching_info_emitted:
                return
            if context is not None:
                context.fetching_info_emitted = True
            emit("progress", stage="reading_info")
        elif stage == DownloadStage.INFO_READY:
            if context is not None and context.metadata_emitted:
                return
            if context is not None:
                context.metadata_emitted = True
            emit(
                "metadata",
                title=data.get("title"),
                author=data.get("author"),
                description=data.get("description"),
                cover_url=data.get("cover_url"),
                series=data.get("series"),
                publisher=data.get("publisher"),
                isbn=data.get("isbn"),
                genres=data.get("genres"),
                year=data.get("year"),
                narrator=data.get("narrator"),
            )
        elif stage == DownloadStage.DOWNLOADING:
            if context is not None and context.content_type == "audiobook":
                emit("progress", stage="downloading_chapters", **data)
            else:
                emit("progress", stage="downloading", **data)
        elif stage == DownloadStage.MERGING:
            if context is not None and context.content_type == "audiobook":
                emit("progress", stage="merging_audiobook")
            else:
                emit("progress", stage="merging")
        elif stage == DownloadStage.UPLOADING:
            emit("storage_uploading", storage_backend="s3")
        elif stage == DownloadStage.FINISHED:
            emit(
                "completed",
                file_path=data.get("file_path"),
                size_bytes=data.get("size_bytes"),
                storage_backend=data.get("storage_backend", "local"),
                object_id=data.get("object_id"),
                object_key=data.get("object_key"),
                download_url=data.get("download_url"),
                url_expires_in=data.get("url_expires_in"),
                title=data.get("title"),
                author=data.get("author"),
            )

    @staticmethod
    def _candidate_ffmpeg_dirs() -> List[Path]:
        dirs: List[Path] = []
        local_appdata = os.environ.get("LOCALAPPDATA")
        program_data = os.environ.get("PROGRAMDATA")
        user_profile = os.environ.get("USERPROFILE")

        if local_appdata:
            dirs.append(Path(local_appdata) / "Microsoft" / "WinGet" / "Links")
            packages_dir = Path(local_appdata) / "Microsoft" / "WinGet" / "Packages"
            if packages_dir.exists():
                for pkg_dir in packages_dir.glob("Gyan.FFmpeg*"):
                    dirs.extend(pkg_dir.glob("*/bin"))
                    dirs.extend(pkg_dir.glob("bin"))

        if program_data:
            dirs.append(Path(program_data) / "chocolatey" / "bin")

        if user_profile:
            dirs.append(Path(user_profile) / "scoop" / "shims")

        return [d for d in dirs if d.exists()]

    @classmethod
    def _check_ffmpeg_sync(cls) -> bool:
        def _exists(cmd):
            try:
                subprocess.run([cmd, '-version'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                return True
            except (FileNotFoundError, subprocess.CalledProcessError):
                return False

        if _exists('ffmpeg') and _exists('ffprobe'):
            return True

        for directory in cls._candidate_ffmpeg_dirs():
            has_ffmpeg = (directory / "ffmpeg.exe").exists()
            has_ffprobe = (directory / "ffprobe.exe").exists()
            if has_ffmpeg and has_ffprobe:
                os.environ["PATH"] = str(directory) + os.pathsep + os.environ.get("PATH", "")
                if _exists('ffmpeg') and _exists('ffprobe'):
                    return True

        return False

    @staticmethod
    def _print_no_ffmpeg():
        console.print(f"\n[red]{t('ffmpeg.not_found')}[/red]")
        console.print(f"[yellow]{t('ffmpeg.required')}[/yellow]")
        console.print(f"[yellow]{t('ffmpeg.download')}[/yellow] [link]https://www.ffmpeg.org/download.html[/link]")
        console.print(f"[yellow]{t('ffmpeg.windows')}[/yellow]")
        console.print(f"[yellow]{t('ffmpeg.retry')}[/yellow]")

    async def ensure_audio_ready(self) -> bool:
        if not self.ffmpeg_available:
            self._print_no_ffmpeg()
            raise FFmpegNotAvailableError(
                "FFmpeg and ffprobe are required to download audiobooks"
            )
        if not self.bitrate_set:
            self.downloader.bitrate_mode = "min_bit_rate"
            self.bitrate_set = True
        return True

    async def initialize(self):
        validate_storage_config()
        await asyncio.to_thread(
            cleanup_expired_files, MYBOOKS_DIR, FILE_RETENTION_DAYS
        )
        registry = LibraryRegistry(TASK_DB_PATH)
        await registry.initialize()
        await registry.prune_missing_local_files()
        await registry.index_local_files(MYBOOKS_DIR)
        token = get_auth_token()
        await self.downloader.initialize(token)
        self.ffmpeg_available = await asyncio.to_thread(self._check_ffmpeg_sync)

    async def close(self):
        await self.downloader.close()

    @staticmethod
    def print_metadata(metadata: dict, output_format: str) -> None:
        if json_events_enabled():
            authors = metadata.get("authors") or []
            narrators = metadata.get("narrators") or []
            publishers = metadata.get("publishers") or []
            series_list = metadata.get("series_list") or []
            year = metadata.get("original_year")
            if year is None:
                publication_date = metadata.get("publication_date")
                if isinstance(publication_date, (int, float)):
                    year = str(int(publication_date))
                elif isinstance(publication_date, str):
                    year = publication_date[:4] or None

            emit(
                "metadata",
                title=metadata.get("title"),
                author=", ".join(str(author) for author in authors),
                description=metadata.get("annotation"),
                cover_url=metadata.get("cover_url"),
                series=series_list[0].get("title") if series_list else None,
                publisher=publishers[0] if publishers else None,
                isbn=metadata.get("isbn"),
                genres=metadata.get("genres"),
                year=str(year) if year is not None else None,
                narrator=", ".join(str(narrator) for narrator in narrators),
            )
            return

        if output_format == "json":
            sys.stdout.write(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
            sys.stdout.flush()
            return

        for key, value in metadata.items():
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            sys.stdout.write(f"{key}: {value if value is not None else ''}\n")
        sys.stdout.flush()

    @staticmethod
    def _extract_uuid_from_slug(raw_id: str) -> str:
        if '-' in raw_id:
            candidate = raw_id.rsplit('-', 1)[-1]
            if 6 <= len(candidate) <= 12:
                return candidate
        return raw_id

    def parse_input_url(self, url: str) -> Tuple[Optional[str], Optional[str]]:
        url = url.strip()
        if '?' in url:
            url = url.split('?')[0]
        url = url.rstrip('/')
        patterns = {
            'authors': r'books\.yandex\.ru/authors/([A-Za-z0-9_-]+)',
            'series': r'books\.yandex\.ru/series/([A-Za-z0-9_-]+)',
            'book': r'books\.yandex\.ru/books/([A-Za-z0-9_-]+)',
            'audiobook': r'books\.yandex\.ru/audiobooks/([A-Za-z0-9_-]+)',
            'comicbook': r'books\.yandex\.ru/comicbooks/([A-Za-z0-9_-]+)',
        }
        for content_type, pattern in patterns.items():
            match = re.search(pattern, url)
            if match:
                return content_type, self._extract_uuid_from_slug(match.group(1))
        if re.match(r'^[A-Za-z0-9_-]+$', url):
            return None, self._extract_uuid_from_slug(url)
        return None, None

    async def determine_resource_type(self, uuid: str) -> Optional[str]:
        tests = [
            ("book", URLS["books_info"].format(uuid=uuid)),
            ("audiobook", URLS["audiobooks_info"].format(uuid=uuid)),
            ("comicbook", URLS["comicbooks_info"].format(uuid=uuid)),
            ("series", URLS["series_parts"].format(uuid=uuid)),
        ]
        for rtype, url in tests:
            try:
                info = await self.downloader.api_get(url)
                if rtype == "series" and info.get("parts") is not None:
                    return "series"
                elif info.get(rtype):
                    return rtype
            except ResourceNotFoundError:
                continue
        return None

    async def process_single_resource(self, uuid: str, content_type: str):
        if content_type == "audiobook" and not await self.ensure_audio_ready():
            return

        info, metadata = await self.downloader.get_resource_info(uuid, content_type)
        if not self.downloader.check_availability(info, content_type):
            title = metadata.get("title", t("unknown"))
            raise ResourceUnavailableError(title)

        resource = {
            "uuid": uuid,
            "resource_type": content_type,
            "title": metadata.get("title", ""),
            "authors": metadata.get("authors", []),
            "series_list": metadata.get("series_list", []),
        }

        series_list = metadata.get("series_list", [])
        title = metadata.get("title", t("unknown"))
        series_info = ""
        if series_list:
            s = series_list[0]
            if s.get("title"):
                series_info = f" ({t('main.series_label')} \"{s.get('title', '')}\")"

        console.print(f"\n[cyan]{t('main.loading')} {DOWNLOAD_TYPE_NAMES.get(content_type, content_type)}: {title}{series_info}[/cyan]")

        context = DownloadContext(
            resource=resource,
            content_type=content_type,
            metadata=metadata,
            on_progress_callback=self.progress_callback,
        )

        async def operation(download_context: DownloadContext) -> bool:
            if download_context.attempt > 1:
                console.print(
                    f"[yellow]{t('retry')} {download_context.attempt}/{DOWNLOAD_RETRY_ATTEMPTS}...[/yellow]"
                )
            if content_type == "comicbook":
                return await self.comics.download(resource, verbose=True, context=download_context)
            if content_type == "audiobook":
                return await self.audiobooks.download(resource, metadata, verbose=True, context=download_context)
            return await self.books.download(resource, metadata, verbose=True, context=download_context)

        await self.engine.download(context, operation)

    async def _download_batch(self, items: List[dict], content_type: str, plural: str) -> Tuple[int, List[str]]:
        label = CONTENT_TYPE_LABELS.get(content_type, t("book"))
        total = len(items)

        console.print(f"\n[cyan]{t('main.downloading')} {plural} ({total} {t('main.items')})...[/cyan]")
        async def download_one(i: int, book: dict) -> tuple[bool, str]:
            book_title = book.get('title', t('unknown'))
            console.print(f"[cyan]{label} {pad_number(i, total)}/{total}: {book_title}[/cyan]", end='')
            ok = await self.download_resource(book, content_type)
            if ok:
                if content_type != "audiobook":
                    console.print("   [green]✓[/green]")
            return ok, book_title

        async with asyncio.TaskGroup() as task_group:
            tasks = [
                task_group.create_task(download_one(i, book))
                for i, book in enumerate(items, 1)
            ]

        results = [task.result() for task in tasks]
        succeeded = sum(ok for ok, _ in results)
        failed = [title for ok, title in results if not ok]
        if failed:
            self.batch_failed = True
        return succeeded, failed

    @staticmethod
    def _print_batch_summary(succeeded: int, total: int, failed: List[str]):
        if failed:
            console.print(f"\n[yellow]{t('main.done')}: {succeeded}/{total}. {t('main.failed')}:[/yellow]")
            for title in failed:
                console.print(f"  [red]✗[/red] {title}")
        else:
            console.print(f"[bold green]✓ {t('main.all_downloaded')}[/bold green]")

    async def process_series(self, series_uuid: str):
        temp_title = ""
        series_meta_data = await self.downloader.api_get(f"{BASE_URL}/series/{series_uuid}")
        s_obj = series_meta_data.get("series", series_meta_data)
        if isinstance(s_obj, dict) and s_obj.get("title"):
            temp_title = f"\"{s_obj['title']}\" "

        console.print(f"[dim]{t('main.series_list')} {temp_title}...[/dim]")
        books = await self.downloader.get_series_books(series_uuid)
        if not books:
            console.print(f"[red]{t('main.series_not_found')}[/red]")
            raise ResourceNotFoundError(f"Series not found: {series_uuid}")

        unique_authors = {
            self.downloader.format_author_name(b["authors"][0]).strip().lower()
            for b in books
            if b.get("authors") and b["authors"][0].strip()
        }
        is_multi_author = len(unique_authors) > 1
        if is_multi_author:
            series_title = await self.downloader.get_series_title(series_uuid, books)
            for b in books:
                b["multi_author_series"] = series_title
                b["multi_author_series_uuid"] = series_uuid

        books_by_type = {}
        for book in books:
            rtype = book.get("resource_type")
            if not rtype:
                continue
            books_by_type.setdefault(rtype, []).append(book)
        if not books_by_type:
            console.print(f"[red]{t('main.types_not_found')}[/red]")
            raise ResourceUnavailableError(f"No downloadable resources in series: {series_uuid}")

        console.print(f"\n[bold]{t('main.series_composition')}[/bold]")
        for rtype, items in books_by_type.items():
            console.print(f"  {TYPE_NAMES_ICON.get(rtype, rtype)}: {len(items)} {t('main.items')}")

        if len(books_by_type) == 1:
            content_type = list(books_by_type.keys())[0]
            filtered = books_by_type[content_type]
            console.print(f"\n[cyan]{t('main.series_only')} {TYPE_NAMES_ICON.get(content_type, content_type)}[/cyan]")
        else:
            choices = []
            display_map = {}
            for i, (rtype, items) in enumerate(books_by_type.items(), 1):
                console.print(f"{i}. {TYPE_NAMES_ICON.get(rtype, rtype)} ({len(items)} {t('main.items')})")
                display_map[str(i)] = rtype
                choices.append(str(i))
            console.print(f"0. {t('exit')}")
            choices.append("0")
            selected = Prompt.ask(t("main.select_type"), choices=choices)
            if selected == "0":
                return
            content_type = display_map[selected]
            filtered = books_by_type[content_type]

        if content_type == "audiobook" and not await self.ensure_audio_ready():
            return

        plural = CONTENT_TYPE_PLURAL.get(content_type, t("book_plural"))

        table = Table(title=f"{t('main.series_table')} ({len(filtered)} {t('main.items')})")
        table.add_column(t("main.number"), justify="right", style="cyan")
        table.add_column(t("main.title"), style="green")
        for i, book in enumerate(filtered, 1):
            authors = book.get("authors", [])
            table.add_row(str(i), f"{book.get('series_position', '--')} - {book.get('title', t('unknown'))} ({authors[0] if authors else ''})")
        console.print(table)

        console.print(f"\n[bold]{t('main.options')}[/bold]")
        console.print(f"[yellow]*[/yellow] - {t('main.download_all')}")
        console.print(f"[yellow]0[/yellow] - {t('exit').lower()}")
        console.print(f"{t('main.enter_book_number')} (1-{len(filtered)})")
        selected = Prompt.ask(t("main.select"))
        if selected == "0":
            return

        if selected == "*":
            succeeded, failed = await self._download_batch(filtered, content_type, plural)
            self._print_batch_summary(succeeded, len(filtered), failed)
            return

        try:
            index = int(selected) - 1
            if 0 <= index < len(filtered):
                selected_book = filtered[index]
                label = CONTENT_TYPE_LABELS.get(content_type, t("book"))
                console.print(f"[cyan]{label}: {selected_book.get('title', t('unknown'))}[/cyan]", end='')
                ok = await self.download_resource(selected_book, content_type)
                if ok and content_type != "audiobook":
                    console.print("   [green]✓[/green]")
            else:
                console.print(f"[red]{t('main.invalid_book_number')}[/red]")
        except ValueError:
            console.print(f"[red]{t('main.invalid_choice')}[/red]")

    async def process_author(self, author_uuid: str):
        console.print(f"[dim]{t('main.author_list')}[/dim]")
        type_config = {
            "book": ("📚 EPUB", URLS["author_books"].format(uuid=author_uuid), "books"),
            "audiobook": (f"🎧 {t('audiobook')}", URLS["author_audiobooks"].format(uuid=author_uuid), "audiobooks"),
            "comicbook": (f"🎨 {t('comic')}", URLS["author_comicbooks"].format(uuid=author_uuid), "comicbooks"),
        }

        books_count = {}
        for rtype, (name, url, item_key) in type_config.items():
            items = await self.downloader.get_paginated_items(url, item_key)
            count = len(items)
            books_count[rtype] = {"count": count, "type_name": name, "items": items}

        total = sum(v["count"] for v in books_count.values())
        if total == 0:
            console.print(f"[red]{t('main.author_not_found')}[/red]")
            raise ResourceNotFoundError(f"Author not found: {author_uuid}")

        console.print(f"\n[bold]{t('main.author_found')} {total}[/bold]")
        choices = []
        display_map = {}
        for i, (rtype, info) in enumerate([(k, v) for k, v in books_count.items() if v["count"] > 0], 1):
            console.print(f"{i}. {info['type_name']} ({info['count']} {t('main.items')})")
            display_map[str(i)] = (rtype, info["items"])
            choices.append(str(i))
        console.print(f"0. {t('exit')}")
        choices.append("0")
        selected = Prompt.ask(f"\n[bold]{t('main.select_content')}[/bold]", choices=choices)
        if selected == "0":
            return
        content_type, items = display_map[selected]

        if content_type == "audiobook" and not await self.ensure_audio_ready():
            return

        plural = CONTENT_TYPE_PLURAL.get(content_type, t("book_plural"))

        books = []
        seen_uuids = set()
        for item in items:
            resource = item.get("book") or item.get("audiobook") or item.get("comicbook") or item
            res_uuid = resource.get("uuid", "")
            if not res_uuid or res_uuid in seen_uuids:
                continue
            seen_uuids.add(res_uuid)
            books.append({
                "uuid": res_uuid,
                "title": resource.get("title", t("unknown")),
                "authors": self.downloader.extract_authors(resource),
                "resource_type": content_type,
            })

        succeeded, failed = await self._download_batch(books, content_type, plural)
        self._print_batch_summary(succeeded, len(books), failed)

    async def _download_once(self, resource: dict, content_type: str, context: DownloadContext | None = None) -> bool:
        if content_type == "book":
            return await self.books.download(resource, context=context)
        elif content_type == "audiobook":
            return await self.audiobooks.download(resource, context=context)
        elif content_type == "comicbook":
            return await self.comics.download(resource, context=context)
        else:
            console.print(f"[yellow]{t('unknown_type')}: {content_type}[/yellow]")
            raise ResourceUnavailableError(content_type)

    async def download_resource(self, resource: dict, content_type: str) -> bool:
        context = DownloadContext(
            resource=resource,
            content_type=content_type,
            on_progress_callback=self.progress_callback,
        )

        async def operation(download_context: DownloadContext) -> bool:
            if download_context.attempt > 1:
                title = download_context.title or t("unknown")
                console.print(
                    f"[yellow]  {t('main.download_retry')} {download_context.attempt}/{DOWNLOAD_RETRY_ATTEMPTS} "
                    f"{t('main.retry_for')} \"{title}\"...[/yellow]",
                    end='',
                )
            return await self._download_once(resource, content_type, download_context)

        try:
            result = await self.engine.download(context, operation)
            return result.success
        except asyncio.CancelledError:
            raise
        except YabooksError as exc:
            title = resource.get("title", t("unknown"))
            console.print(f"\n[red]{title}: {exc}[/red]")
            return False
        except Exception as exc:
            title = resource.get("title", t("unknown"))
            console.print(f"\n[red]{title}: {exc}[/red]")
            return False

    async def run(
        self,
        url: Optional[str] = None,
        *,
        metadata_only: bool = False,
        metadata_format: str = "json",
    ) -> int:
        self.batch_failed = False
        if url:
            value = url
        else:
            console.print(f"[bold]{t('main.usage')}[/bold] python main.py [OPTIONS] [UUID or LINK]\n")
            console.print(f"[bold]{t('main.parameters')}[/bold]")
            console.print(f"  --lang ru|en      Language")
            console.print(f"  --max_bitrate    {t('main.max_bitrate')}")
            console.print(f"  --min_bitrate    {t('main.min_bitrate')}")
            console.print(f"  --metadata-only  {t('main.metadata_only')}")
            console.print(f"  --metadata-format json|text  {t('main.metadata_format')}")
            console.print(f"\n[bold]{t('main.link_may_be')}[/bold]")
            console.print(f"  {t('book').lower()}        https://books.yandex.ru/books/UUID")
            if self.ffmpeg_available:
                console.print(f"  {t('audiobook').lower()}   https://books.yandex.ru/audiobooks/UUID")
            else:
                console.print(f"  audiobook   https://books.yandex.ru/audiobooks/UUID [red]- {t('main.ffmpeg_required')}[/red]")
            console.print(f"  {t('comic').lower()}       https://books.yandex.ru/comicbooks/UUID")
            console.print("  series       https://books.yandex.ru/series/UUID")
            console.print("  author       https://books.yandex.ru/authors/UUID")
            console.print(f"\n[bold]{t('main.examples')}[/bold]")
            console.print("  python main.py AbCd1234")
            console.print("  python main.py --min_bitrate https://books.yandex.ru/audiobooks/AbCd1234")
            console.print(f"  python main.py ({t('main.interactive')})\n")
            value = input("> ").strip()
            if not value:
                return 0

        content_type, uuid = self.parse_input_url(value)
        if not uuid:
            console.print(f"[red]{t('main.resource_not_recognized')}[/red]")
            raise ResourceNotFoundError(value)
        if not content_type:
            content_type = await self.determine_resource_type(uuid)
            if not content_type:
                console.print(f"[red]{t('main.resource_type_not_found')}[/red]")
                raise ResourceNotFoundError(value)

        if metadata_format not in ("json", "text"):
            console.print("[red]Invalid metadata format. Use json or text.[/red]")
            raise DownloadError("Invalid metadata format")

        if metadata_only:
            info, metadata = await self.downloader.get_resource_info(uuid, content_type)
            if not info:
                console.print(f"[red]{t('main.resource_type_not_found')}[/red]")
                raise ResourceNotFoundError(value)
            self.print_metadata(metadata, metadata_format)
            return 0

        type_name = RESOURCE_TYPE_NAMES.get(content_type, content_type)
        console.print(f"[cyan]{t('main.type_detected')}: {type_name}[/cyan]")
        if self.bitrate_set:
            name = t("main.maximum") if self.downloader.bitrate_mode == "max_bit_rate" else t("main.minimum")
            console.print(f"[cyan]{t('main.audio_quality')}: {name}[/cyan]")

        try:
            if content_type == "authors":
                await self.process_author(uuid)
            elif content_type == "series":
                await self.process_series(uuid)
            elif content_type in ("book", "audiobook", "comicbook"):
                await self.process_single_resource(uuid, content_type)
            else:
                console.print(f"[red]{t('main.unsupported_type')}: {content_type}[/red]")
                raise ResourceUnavailableError(content_type)
        except SystemExitException:
            console.print(f"[yellow]{t('exit')}...[/yellow]")
        return 1 if self.batch_failed else 0


async def main():
    log_level = getattr(logging, LOG_LEVEL, logging.INFO)
    if not isinstance(log_level, int):
        log_level = logging.INFO
    metadata_mode = "--metadata-only" in sys.argv
    if metadata_mode:
        root_logger = logging.getLogger()
        root_logger.handlers.clear()
        root_logger.addHandler(logging.NullHandler())
        logging.disable(logging.CRITICAL)
    else:
        setup_logger(log_json=LOG_JSON or json_events_enabled(), level=log_level)

    app = YaBooksApp()
    await app.initialize()
    try:
        await app.run()
    finally:
        await app.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        console.print(f"\n[yellow]{t('main.stopped')}[/yellow]")
    except SystemExitException:
        console.print(f"[yellow]{t('exit')}...[/yellow]")
    except Exception as e:
        console.print(f"\n[red]{t('main.critical_error')}: {e}[/red]")
