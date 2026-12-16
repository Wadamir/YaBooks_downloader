"""Interactive workflows for downloading series and author catalogs."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from rich.console import Console
from rich.prompt import Prompt
from rich.table import Table

from src.config import BASE_URL, URLS
from src.errors import ResourceNotFoundError, ResourceUnavailableError
from src.i18n import t
from src.utils.progress import console_output_file

console = Console(file=console_output_file())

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

DownloadResource = Callable[[dict[str, Any], str], Awaitable[bool]]
EnsureAudioReady = Callable[[], Awaitable[bool]]


def pad_number(num: int, total: int) -> str:
    return f"{num:0{len(str(total))}d}"


class CollectionWorkflow:
    def __init__(
        self,
        downloader: Any,
        download_resource: DownloadResource,
        ensure_audio_ready: EnsureAudioReady,
    ):
        self.downloader = downloader
        self.download_resource = download_resource
        self.ensure_audio_ready = ensure_audio_ready
        self.batch_failed = False

    async def download_batch(
        self, items: list[dict[str, Any]], content_type: str, plural: str
    ) -> tuple[int, list[str]]:
        label = CONTENT_TYPE_LABELS.get(content_type, t("book"))
        total = len(items)
        console.print(
            f"\n[cyan]{t('main.downloading')} {plural} "
            f"({total} {t('main.items')})...[/cyan]"
        )

        async def download_one(index: int, item: dict[str, Any]) -> tuple[bool, str]:
            title = item.get("title", t("unknown"))
            console.print(
                f"[cyan]{label} {pad_number(index, total)}/{total}: {title}[/cyan]",
                end="",
            )
            succeeded = await self.download_resource(item, content_type)
            if succeeded and content_type != "audiobook":
                console.print("   [green]✓[/green]")
            return succeeded, title

        async with asyncio.TaskGroup() as task_group:
            tasks = [
                task_group.create_task(download_one(index, item))
                for index, item in enumerate(items, 1)
            ]

        results = [task.result() for task in tasks]
        succeeded = sum(ok for ok, _ in results)
        failed = [title for ok, title in results if not ok]
        if failed:
            self.batch_failed = True
        return succeeded, failed

    @staticmethod
    def print_batch_summary(succeeded: int, total: int, failed: list[str]) -> None:
        if failed:
            console.print(
                f"\n[yellow]{t('main.done')}: {succeeded}/{total}. "
                f"{t('main.failed')}:[/yellow]"
            )
            for title in failed:
                console.print(f"  [red]✗[/red] {title}")
        else:
            console.print(f"[bold green]✓ {t('main.all_downloaded')}[/bold green]")

    async def process_series(self, series_uuid: str) -> None:
        series_data = await self.downloader.api_get(
            f"{BASE_URL}/series/{series_uuid}"
        )
        series = series_data.get("series", series_data)
        title_prefix = (
            f'"{series["title"]}" '
            if isinstance(series, dict) and series.get("title")
            else ""
        )
        console.print(f"[dim]{t('main.series_list')} {title_prefix}...[/dim]")
        books = await self.downloader.get_series_books(series_uuid)
        if not books:
            console.print(f"[red]{t('main.series_not_found')}[/red]")
            raise ResourceNotFoundError(f"Series not found: {series_uuid}")

        unique_authors = {
            self.downloader.format_author_name(book["authors"][0]).strip().lower()
            for book in books
            if book.get("authors") and book["authors"][0].strip()
        }
        if len(unique_authors) > 1:
            series_title = await self.downloader.get_series_title(series_uuid, books)
            for book in books:
                book["multi_author_series"] = series_title
                book["multi_author_series_uuid"] = series_uuid

        books_by_type: dict[str, list[dict[str, Any]]] = {}
        for book in books:
            content_type = book.get("resource_type")
            if content_type:
                books_by_type.setdefault(content_type, []).append(book)
        if not books_by_type:
            console.print(f"[red]{t('main.types_not_found')}[/red]")
            raise ResourceUnavailableError(
                f"No downloadable resources in series: {series_uuid}"
            )

        console.print(f"\n[bold]{t('main.series_composition')}[/bold]")
        for content_type, items in books_by_type.items():
            console.print(
                f"  {TYPE_NAMES_ICON.get(content_type, content_type)}: "
                f"{len(items)} {t('main.items')}"
            )

        if len(books_by_type) == 1:
            content_type = next(iter(books_by_type))
            filtered = books_by_type[content_type]
            console.print(
                f"\n[cyan]{t('main.series_only')} "
                f"{TYPE_NAMES_ICON.get(content_type, content_type)}[/cyan]"
            )
        else:
            choices: list[str] = []
            display_map: dict[str, str] = {}
            for index, (content_type, items) in enumerate(books_by_type.items(), 1):
                console.print(
                    f"{index}. {TYPE_NAMES_ICON.get(content_type, content_type)} "
                    f"({len(items)} {t('main.items')})"
                )
                display_map[str(index)] = content_type
                choices.append(str(index))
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
        table = Table(
            title=f"{t('main.series_table')} ({len(filtered)} {t('main.items')})"
        )
        table.add_column(t("main.number"), justify="right", style="cyan")
        table.add_column(t("main.title"), style="green")
        for index, book in enumerate(filtered, 1):
            authors = book.get("authors", [])
            author = authors[0] if authors else ""
            table.add_row(
                str(index),
                f"{book.get('series_position', '--')} - "
                f"{book.get('title', t('unknown'))} ({author})",
            )
        console.print(table)

        console.print(f"\n[bold]{t('main.options')}[/bold]")
        console.print(f"[yellow]*[/yellow] - {t('main.download_all')}")
        console.print(f"[yellow]0[/yellow] - {t('exit').lower()}")
        console.print(f"{t('main.enter_book_number')} (1-{len(filtered)})")
        selected = Prompt.ask(t("main.select"))
        if selected == "0":
            return
        if selected == "*":
            succeeded, failed = await self.download_batch(
                filtered, content_type, plural
            )
            self.print_batch_summary(succeeded, len(filtered), failed)
            return

        try:
            index = int(selected) - 1
            if not 0 <= index < len(filtered):
                console.print(f"[red]{t('main.invalid_book_number')}[/red]")
                return
            selected_book = filtered[index]
            label = CONTENT_TYPE_LABELS.get(content_type, t("book"))
            console.print(
                f"[cyan]{label}: {selected_book.get('title', t('unknown'))}[/cyan]",
                end="",
            )
            succeeded = await self.download_resource(selected_book, content_type)
            if succeeded and content_type != "audiobook":
                console.print("   [green]✓[/green]")
        except ValueError:
            console.print(f"[red]{t('main.invalid_choice')}[/red]")

    async def process_author(self, author_uuid: str) -> None:
        console.print(f"[dim]{t('main.author_list')}[/dim]")
        type_config = {
            "book": ("📚 EPUB", URLS["author_books"].format(uuid=author_uuid), "books"),
            "audiobook": (
                f"🎧 {t('audiobook')}",
                URLS["author_audiobooks"].format(uuid=author_uuid),
                "audiobooks",
            ),
            "comicbook": (
                f"🎨 {t('comic')}",
                URLS["author_comicbooks"].format(uuid=author_uuid),
                "comicbooks",
            ),
        }
        books_count = {}
        for content_type, (name, url, item_key) in type_config.items():
            items = await self.downloader.get_paginated_items(url, item_key)
            books_count[content_type] = {
                "count": len(items), "type_name": name, "items": items
            }

        total = sum(value["count"] for value in books_count.values())
        if total == 0:
            console.print(f"[red]{t('main.author_not_found')}[/red]")
            raise ResourceNotFoundError(f"Author not found: {author_uuid}")

        console.print(f"\n[bold]{t('main.author_found')} {total}[/bold]")
        choices: list[str] = []
        display_map: dict[str, tuple[str, list[dict[str, Any]]]] = {}
        available = [
            (content_type, value)
            for content_type, value in books_count.items()
            if value["count"] > 0
        ]
        for index, (content_type, info) in enumerate(available, 1):
            console.print(
                f"{index}. {info['type_name']} "
                f"({info['count']} {t('main.items')})"
            )
            display_map[str(index)] = (content_type, info["items"])
            choices.append(str(index))
        console.print(f"0. {t('exit')}")
        choices.append("0")
        selected = Prompt.ask(
            f"\n[bold]{t('main.select_content')}[/bold]", choices=choices
        )
        if selected == "0":
            return
        content_type, items = display_map[selected]
        if content_type == "audiobook" and not await self.ensure_audio_ready():
            return

        plural = CONTENT_TYPE_PLURAL.get(content_type, t("book_plural"))
        books = []
        seen_uuids = set()
        for item in items:
            resource = (
                item.get("book")
                or item.get("audiobook")
                or item.get("comicbook")
                or item
            )
            resource_uuid = resource.get("uuid", "")
            if not resource_uuid or resource_uuid in seen_uuids:
                continue
            seen_uuids.add(resource_uuid)
            books.append(
                {
                    "uuid": resource_uuid,
                    "title": resource.get("title", t("unknown")),
                    "authors": self.downloader.extract_authors(resource),
                    "resource_type": content_type,
                }
            )

        succeeded, failed = await self.download_batch(books, content_type, plural)
        self.print_batch_summary(succeeded, len(books), failed)
