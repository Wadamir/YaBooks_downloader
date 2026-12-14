from pathlib import Path
import httpx
from rich.console import Console

from src.config import URLS
from src.i18n import t
from src.utils.progress import console_output_file
from .base import YandexBooksDownloader

console = Console(file=console_output_file())


class ComicsDownloader:
    def __init__(self, downloader: YandexBooksDownloader):
        self.downloader = downloader

    async def download(self, resource: dict, verbose: bool = False) -> bool:
        uuid = resource["uuid"]
        
        meta_url = URLS["comicbook_meta"].format(uuid=uuid)
        try:
            meta_data = await self.downloader.api_get(meta_url)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                raise
            if verbose:
                console.print(f"[red]{t('skipped')}:[/red] {resource.get('title', t('unknown'))}")
            else:
                console.print(f"[red]   ✗   {t('unavailable')}[/red]")
            return False
        except Exception:
            if verbose:
                console.print(f"[red]{t('skipped')}:[/red] {resource.get('title', t('unknown'))}")
            else:
                console.print(f"[red]   ✗   {t('unavailable')}[/red]")
            return False
        
        uris = meta_data.get("uris", {})
        download_url = uris.get("zip")
        if not download_url:
            if verbose:
                console.print(f"[red]{t('skipped')}:[/red] {resource.get('title', t('unknown'))}")
            else:
                console.print(f"[red]   ✗   {t('unavailable')}[/red]")
            return False
        
        metadata = None
        try:
            info, metadata = await self.downloader.get_resource_info(uuid, "comicbook")
        except Exception:
            pass
        
        title = resource.get("title", t("unknown_title"))
        authors = resource.get("authors", [])
        default_author = authors[0] if authors else t("unknown_author")
        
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
        
        temp_path = path.parent / f"temp_{uuid}.cbz"
        try:
            await self.downloader.download_file(download_url, temp_path)
            
            if temp_path.exists():
                if temp_path != cbz_path:
                    if cbz_path.exists():
                        cbz_path.unlink()
                    temp_path.rename(cbz_path)
            
            if cbz_path.exists():
                file_size = cbz_path.stat().st_size
                if verbose:
                    console.print(f"[green]{t('comics.downloaded')}   ✓   ({file_size / 1024 / 1024:.1f} MB)[/green]")
                return True
            else:
                console.print(f"\n[red]{t('comics.download_error')}[/red]")
                return False
        finally:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except Exception:
                    pass