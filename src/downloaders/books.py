import os
import zipfile
import asyncio
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from ebooklib import epub
from rich.console import Console

from src.config import URLS
from src.i18n import t
from src.errors import DownloadError, ResourceUnavailableError
from src.stages import DownloadStage
from src.utils.progress import console_output_file
from .base import YandexBooksDownloader

console = Console(file=console_output_file())


class BooksDownloader:
    def __init__(self, downloader: YandexBooksDownloader):
        self.downloader = downloader

    async def download(
        self,
        resource: dict,
        metadata: Optional[dict] = None,
        verbose: bool = False,
        context=None,
    ) -> bool:
        uuid = resource["uuid"]
        
        info = None
        if metadata is None:
            if verbose:
                console.print(f"[dim]{t('books.getting_info')}[/dim]")
            info, metadata = await self.downloader.get_resource_info(uuid, "book")
        else:
            info, _ = await self.downloader.get_resource_info(uuid, "book")

        if metadata is None:
            metadata = {}
        if context is not None:
            context.metadata = metadata
        
        if info and not self.downloader.check_availability(info, "book"):
            title = metadata.get('title', t('unknown')) if metadata else resource.get('title', t('unknown'))
            if verbose:
                console.print(f"[red]{t('skipped')}:[/red] {title}")
            else:
                console.print(f"[red]   ✗   {t('unavailable')}[/red]")
            raise ResourceUnavailableError(title)
        
        title = metadata.get("title", t("unknown_title"))
        default_author = metadata.get("authors", [t("unknown_author")])[0] if metadata.get("authors") else t("unknown_author")
        cover_url = metadata.get("cover_url")
        if not cover_url:
            resource_cover = resource.get("cover")
            if isinstance(resource_cover, dict):
                cover_url = resource_cover.get("large")
        if context is not None:
            authors = metadata.get("authors") or []
            series_list = metadata.get("series_list")
            series_title = None
            if isinstance(series_list, list) and series_list:
                first_series = series_list[0]
                if isinstance(first_series, dict):
                    value = first_series.get("title")
                    if isinstance(value, str):
                        series_title = value
            context.on_progress(
                DownloadStage.INFO_READY,
                {
                    "title": title,
                    "author": ", ".join(str(author) for author in authors),
                    "duration": 0,
                    "description": metadata.get("annotation"),
                    "cover_url": cover_url,
                    "series": series_title,
                    "publisher": (metadata.get("publishers") or [None])[0],
                    "isbn": metadata.get("isbn"),
                    "genres": metadata.get("genres"),
                    "year": metadata.get("publication_date"),
                    "narrator": ", ".join(
                        str(narrator)
                        for narrator in (metadata.get("narrators") or [])
                    ),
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
            ext=".epub",
            resource_uuid=uuid,
            is_series_root=is_series_root,
        )
        path.parent.mkdir(parents=True, exist_ok=True)

        fd, temp_name = tempfile.mkstemp(prefix="download_", suffix=".epub", dir=path.parent)
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            content_url = URLS["book_content"].format(uuid=uuid)
            if verbose:
                console.print(f"[dim]{t('books.downloading')}[/dim]")
            await self.downloader.download_file(content_url, temp_path)
            
            if not temp_path.exists():
                if verbose:
                    console.print(f"[red]{t('books.download_error')}[/red]")
                raise DownloadError(t("books.download_error"))
            if temp_path.stat().st_size == 0 or not zipfile.is_zipfile(temp_path):
                if verbose:
                    console.print(f"[red]{t('books.download_error')}[/red]")
                raise DownloadError(t("books.download_error"))

            if context is not None:
                context.on_progress(DownloadStage.PROCESS)
            
            cover_data = None
            if cover_url:
                if verbose:
                    console.print(f"[dim]{t('books.getting_cover')}[/dim]")
                cover_data = await self.downloader.download_file_content(cover_url)
            
            if cover_data:
                if verbose:
                    console.print(f"[dim]{t('books.replacing_cover')}[/dim]")
                await asyncio.to_thread(self.replace_cover, temp_path, cover_data)
            
            if verbose:
                console.print(f"[dim]{t('books.updating_metadata')}[/dim]")
            await asyncio.to_thread(self.update_metadata, temp_path, metadata, info)
            
            epub_path = Path(str(path) + ".epub")
            if epub_path.exists():
                epub_path.unlink()
            temp_path.rename(epub_path)
            if context is not None:
                file_size = epub_path.stat().st_size
                context.output_path = epub_path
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
                console.print(f"[green]{t('books.downloaded')}   ✓[/green]")
            return True
        finally:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except (ET.ParseError, KeyError, TypeError) as e:
                    raise DownloadError(str(e)) from e

    def _remove_missing_images_from_manifest(self, epub_path: Path):
        import shutil
        with zipfile.ZipFile(str(epub_path), 'r') as zf:
            real_files = set(zf.namelist())
            opf_name = None
            for name in real_files:
                if name.endswith('.opf'):
                    opf_name = name
                    break
            if not opf_name:
                return

            opf_content = zf.read(opf_name)
            root = ET.fromstring(opf_content)
            ns = {'opf': 'http://www.idpf.org/2007/opf'}
            manifest = root.find('.//opf:manifest', ns)
            if manifest is None:
                return

            opf_dir = str(os.path.dirname(opf_name))
            items_to_remove = []
            for item in manifest.findall('opf:item', ns):
                href = item.get('href')
                if not href:
                    continue
                full_path = os.path.normpath(
                    os.path.join(str(opf_dir), str(href))
                ).replace('\\', '/')
                if full_path not in real_files:
                    items_to_remove.append(item)
            if not items_to_remove:
                return

            for item in items_to_remove:
                manifest.remove(item)

            modified_opf = ET.tostring(root, encoding='utf-8', xml_declaration=True)
            tmp_fd, tmp_epub = tempfile.mkstemp(suffix='.epub')
            os.close(tmp_fd)
            with zipfile.ZipFile(str(epub_path), 'r') as zin:
                with zipfile.ZipFile(tmp_epub, 'w') as zout:
                    for entry in zin.infolist():
                        data = zin.read(entry.filename)
                        if entry.filename == opf_name:
                            zout.writestr(entry, modified_opf)
                        else:
                            zout.writestr(entry, data)
            shutil.move(tmp_epub, str(epub_path))

    def update_metadata(
        self,
        epub_path: Path,
        metadata: dict,
        book_info: Optional[dict] = None,
    ):
        try:
            if not epub_path.exists():
                return

            self._remove_missing_images_from_manifest(epub_path)

            original = epub.read_epub(str(epub_path))
            new_book = epub.EpubBook()

            new_book.spine = original.spine
            new_book.toc = original.toc
            new_book.guide = original.guide
            new_book.items = original.items

            if metadata.get("title"):
                new_book.set_title(metadata["title"])

            authors = metadata.get("authors", [])
            if authors:
                new_book.add_author(authors[0])
                for author in authors[1:]:
                    new_book.add_metadata("DC", "contributor", author)

            if metadata.get("annotation"):
                new_book.add_metadata("DC", "description", metadata["annotation"])

            for publisher in metadata.get("publishers", []):
                new_book.add_metadata("DC", "publisher", publisher)

            for genre in metadata.get("genres", []):
                new_book.add_metadata("DC", "subject", genre)

            for series in metadata.get("series_list", []):
                if not isinstance(series, dict):
                    continue
                series_title = series.get("title")
                if isinstance(series_title, str) and series_title:
                    series_info = f"{t('books.series')}: {series_title}"
                    position_label = series.get("position_label")
                    if isinstance(position_label, str) and position_label:
                        series_info += f", {t('books.number')}: {position_label}"
                    new_book.add_metadata("DC", "relation", series_info)

            if metadata.get("source"):
                new_book.add_metadata("DC", "source", metadata["source"])

            if metadata.get("original_year"):
                new_book.add_metadata("DC", "date", str(metadata["original_year"]))

            if metadata.get("owner_catalog_title"):
                new_book.add_metadata("DC", "rights", metadata["owner_catalog_title"])

            has_cover_image = any(
                (isinstance(item, epub.EpubItem) and item.file_name == 'cover.jpg')
                for item in new_book.items
            )
            if has_cover_image:
                found_meta = False
                for item in new_book.metadata:
                    if isinstance(item, tuple) and len(item) >= 2 and item[1] == 'meta':
                        if len(item) > 3:
                            attrs = item[3]
                            if isinstance(attrs, dict) and attrs.get('name') == 'cover':
                                found_meta = True
                                break
                if not found_meta:
                    new_book.add_metadata(None, 'meta', '', {'name': 'cover', 'content': 'cover_image'})

            epub.write_epub(str(epub_path), new_book)

        except Exception as e:
            raise DownloadError(f"{t('main.metadata_update_error')}: {e}") from e

    def replace_cover(self, epub_path: Path, cover_data: bytes):
        import shutil
        try:
            if not epub_path.exists():
                raise DownloadError(t("main.epub_not_found"))

            if not cover_data or len(cover_data) < 100:
                raise DownloadError(t("main.cover_too_small"))

            tmp_fd, tmp_path = tempfile.mkstemp(suffix=".epub")
            os.close(tmp_fd)

            cover_replaced = False
            with zipfile.ZipFile(epub_path, "r") as zin:
                with zipfile.ZipFile(tmp_path, "w") as zout:
                    for item in zin.infolist():
                        data = zin.read(item.filename)
                        if (item.filename.lower().endswith("cover.jpg") or 
                            item.filename.lower().endswith("cover.jpeg") or
                            item.filename.lower().endswith("cover.png")):
                            data = cover_data
                            cover_replaced = True
                        if item.filename == "mimetype":
                            zout.writestr(item, data, compress_type=zipfile.ZIP_STORED)
                        else:
                            zout.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED)

            if cover_replaced:
                shutil.move(tmp_path, epub_path)
                return
            
            os.unlink(tmp_path)
            
            try:
                book = epub.read_epub(str(epub_path))
                book.set_cover("cover.jpg", cover_data)
                epub.write_epub(str(epub_path), book)
                return
            except Exception as e:
                raise DownloadError(f"{t('main.cover_replace_error')}: {e}") from e
            
            self._add_cover_manually(epub_path, cover_data)
            
        except Exception as e:
            if 'tmp_path' in locals() and os.path.exists(tmp_path):
                os.unlink(tmp_path)
            if isinstance(e, DownloadError):
                raise
            raise DownloadError(f"{t('main.cover_replace_error')}: {e}") from e

    def _add_cover_manually(self, epub_path: Path, cover_data: bytes):
        import shutil
        import xml.etree.ElementTree as ET
        
        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".epub")
        os.close(tmp_fd)
        
        try:
            with zipfile.ZipFile(epub_path, "r") as zin:
                with zipfile.ZipFile(tmp_path, "w") as zout:
                    for item in zin.infolist():
                        data = zin.read(item.filename)
                        
                        if item.filename.lower().endswith("content.opf"):
                            try:
                                root = ET.fromstring(data)
                                ns = {'opf': 'http://www.idpf.org/2007/opf'}
                                ET.register_namespace('', 'http://www.idpf.org/2007/opf')
                                
                                manifest = root.find('.//opf:manifest', ns)
                                if manifest is not None:
                                    has_cover = any(
                                        item_elem.get('id') == 'cover' or 
                                        item_elem.get('properties') == 'cover-image'
                                        for item_elem in manifest.findall('opf:item', ns)
                                    )
                                    
                                    if not has_cover:
                                        cover_item = ET.SubElement(manifest, '{http://www.idpf.org/2007/opf}item')
                                        cover_item.set('id', 'cover')
                                        cover_item.set('href', 'cover.jpg')
                                        cover_item.set('media-type', 'image/jpeg')
                                        cover_item.set('properties', 'cover-image')
                                        
                                        metadata_elem = root.find('.//opf:metadata', ns)
                                        if metadata_elem is not None:
                                            meta = ET.SubElement(metadata_elem, '{http://www.idpf.org/2007/opf}meta')
                                            meta.set('name', 'cover')
                                            meta.set('content', 'cover_image')
                                        
                                        guide = root.find('.//opf:guide', ns)
                                        if guide is None:
                                            guide = ET.SubElement(root, '{http://www.idpf.org/2007/opf}guide')
                                        reference = ET.SubElement(guide, '{http://www.idpf.org/2007/opf}reference')
                                        reference.set('type', 'cover')
                                        reference.set('title', 'Cover')
                                        reference.set('href', 'cover.jpg')
                                        
                                        data = ET.tostring(root, encoding='utf-8', xml_declaration=True)
                            except Exception:
                                pass
                        
                        if item.filename == "mimetype":
                            zout.writestr(item, data, compress_type=zipfile.ZIP_STORED)
                        else:
                            zout.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED)
                    
                    cover_info = zipfile.ZipInfo("OEBPS/cover.jpg")
                    zout.writestr(cover_info, cover_data, compress_type=zipfile.ZIP_DEFLATED)
            
            shutil.move(tmp_path, epub_path)
        except Exception as e:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise DownloadError(str(e)) from e
