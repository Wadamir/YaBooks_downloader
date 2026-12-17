import os
import tempfile
import zipfile
from pathlib import Path
import httpx
from rich.console import Console

from src.config import URLS
from src.i18n import t
from src.errors import DownloadError, ResourceUnavailableError
from src.stages import DownloadStage
from src.utils.progress import console_output_file
from .base import YandexBooksDownloader

console = Console(file=console_output_file())


class ComicsDownloader:
    def __init__(self, downloader: YandexBooksDownloader):
        self.downloader = downloader

    async def download(self, resource: dict, verbose: bool = False, context=None) -> bool:
        uuid = resource["uuid"]
        
        meta_url = URLS["comicbook_meta"].format(uuid=uuid)
        meta_data = await self.downloader.api_get(meta_url)
        
        uris = meta_data.get("uris", {})
        download_url = uris.get("zip")
        if not download_url:
            raise ResourceUnavailableError(resource.get("title", t("unknown")))
        
        info, metadata = await self.downloader.get_resource_info(uuid, "comicbook")
        if context is not None:
            context.metadata = metadata
        
        title = resource.get("title", t("unknown_title"))
        authors = resource.get("authors", [])
        default_author = authors[0] if authors else t("unknown_author")
        if context is not None:
            context.on_progress(
                DownloadStage.INFO_READY,
                {
                    "title": metadata.get("title") or title,
                    "author": ", ".join(str(author) for author in (metadata.get("authors") or authors)),
                    "duration": 0,
                    "description": metadata.get("annotation"),
                    "cover_url": metadata.get("cover_url") or resource.get("cover", {}).get("large"),
                    "series": (metadata.get("series_list") or [{}])[0].get("title")
                    if metadata.get("series_list") else None,
                    "publisher": (metadata.get("publishers") or [None])[0],
                    "isbn": metadata.get("isbn"),
                    "genres": metadata.get("genres"),
                    "year": metadata.get("publication_date"),
                    "narrator": None,
                },
            )
            context.on_progress(
                DownloadStage.DOWNLOADING,
                {
                    "done": 0,
                    "total": 1,
                    "downloaded_bytes": 0,
                    "percent": 0.0,
                    "eta_seconds": None,
                },
            )
        
        root_folder, series_name, series_position, is_series_root = self.downloader.resolve_book_hierarchy(
            resource, metadata, default_author
        )
        
        path = self.downloader.build_book_path(
            root_folder,
            title,
            series_name,
            series_position,
            ext=".cbz",
            resource_uuid=uuid,
            is_series_root=is_series_root,
        )
        
        cbz_path = Path(str(path) + ".cbz")
        path.parent.mkdir(parents=True, exist_ok=True)

        fd, temp_name = tempfile.mkstemp(prefix="download_", suffix=".cbz", dir=path.parent)
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            await self.downloader.download_file(download_url, temp_path)

            if not temp_path.exists() or temp_path.stat().st_size == 0 or not zipfile.is_zipfile(temp_path):
                raise DownloadError(t("comics.download_error"))
            
            if temp_path.exists():
                if temp_path != cbz_path:
                    if cbz_path.exists():
                        cbz_path.unlink()
                    temp_path.rename(cbz_path)
            
            if cbz_path.exists():
                file_size = cbz_path.stat().st_size
                if context is not None:
                    context.output_path = cbz_path
                    context.on_progress(
                        DownloadStage.DOWNLOADING,
                        {
                            "done": 1,
                            "total": 1,
                            "downloaded_bytes": file_size,
                            "percent": 100.0,
                            "eta_seconds": 0.0,
                        },
                    )
                if verbose:
                    console.print(f"[green]{t('comics.downloaded')}   ✓   ({file_size / 1024 / 1024:.1f} MB)[/green]")
                return True
            else:
                console.print(f"\n[red]{t('comics.download_error')}[/red]")
                raise DownloadError(t("comics.download_error"))
        finally:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except Exception:
                    pass
