#!/usr/bin/env python3
"""Downloader for Yandex Books."""
import asyncio
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional, Tuple

sys.path.insert(0, str(Path(__file__).parent))

from rich.console import Console

from src.config import (
    BASE_URL,
    URLS,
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
from src.utils.progress import json_events_enabled, console_output_file
from src.utils.utils import SystemExitException
from src.utils.logger import setup_logger
from src.utils.retention import cleanup_expired_files
from src.db.library_registry import LibraryRegistry
from src.i18n import t
from src.context import DownloadContext
from src.pipeline.engine import DownloadEngine
from src.cli.collections import CollectionWorkflow
from src.cli.metadata import print_metadata
from src.cli.progress import ProgressReporter
from src.errors import (
    DownloadError,
    FFmpegNotAvailableError,
    ResourceNotFoundError,
    ResourceUnavailableError,
    YabooksError,
)

console = Console(
    file=console_output_file()
)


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
        self.progress_reporter = ProgressReporter()
        self.collections = CollectionWorkflow(
            self.downloader, self.download_resource, self.ensure_audio_ready
        )

    @staticmethod
    def _candidate_ffmpeg_dirs() -> list[Path]:
        dirs: list[Path] = []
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
            on_progress_callback=self.progress_reporter.on_progress,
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
            on_progress_callback=self.progress_reporter.on_progress,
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
        self.collections.batch_failed = False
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
            print_metadata(metadata, metadata_format)
            return 0

        type_name = RESOURCE_TYPE_NAMES.get(content_type, content_type)
        console.print(f"[cyan]{t('main.type_detected')}: {type_name}[/cyan]")
        if self.bitrate_set:
            name = t("main.maximum") if self.downloader.bitrate_mode == "max_bit_rate" else t("main.minimum")
            console.print(f"[cyan]{t('main.audio_quality')}: {name}[/cyan]")

        try:
            if content_type == "authors":
                await self.collections.process_author(uuid)
            elif content_type == "series":
                await self.collections.process_series(uuid)
            elif content_type in ("book", "audiobook", "comicbook"):
                await self.process_single_resource(uuid, content_type)
            else:
                console.print(f"[red]{t('main.unsupported_type')}: {content_type}[/red]")
                raise ResourceUnavailableError(content_type)
        except SystemExitException:
            console.print(f"[yellow]{t('exit')}...[/yellow]")
        return 1 if self.collections.batch_failed else 0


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
