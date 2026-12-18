import asyncio
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, List, Tuple

import aiofiles
from rich.console import Console

from src.config import FFMPEG_TIMEOUT, MAX_CONCURRENT_FFPROBES, URLS
from .base import YandexBooksDownloader
from ..utils.progress import console_output_file, emit
from ..i18n import t
from ..errors import ChapterDownloadFailed, DownloadError, NetworkError, ResourceUnavailableError
from ..stages import DownloadStage

console = Console(file=console_output_file())


class AudiobooksDownloader:
    def __init__(self, downloader: YandexBooksDownloader):
        self.downloader = downloader

    def ask_bitrate(self) -> str:
        return "min_bit_rate"

    async def download(
        self,
        resource: dict,
        metadata: Optional[dict] = None,
        verbose: bool = False,
        context=None,
    ) -> bool:
        uuid = resource["uuid"]
        if not metadata:
            info, metadata = await self.downloader.get_resource_info(uuid, "audiobook")
            if info and not self.downloader.check_availability(info, "audiobook"):
                title = metadata.get('title', t('unknown'))
                if verbose:
                    console.print(f"[red]{t('skipped')}:[/red] {title}")
                else:
                    console.print(f"[red]   ✗   {t('unavailable')}[/red]")
                raise ResourceUnavailableError(title)
        
        if metadata.get("series_list"):
            series_uuid = metadata["series_list"][0].get("uuid")
            if series_uuid:
                try:
                    series_books = await self.downloader.get_series_books(series_uuid)
                    for series in metadata["series_list"]:
                        if series.get("uuid") == series_uuid:
                            series["total_parts"] = len(series_books)
                            for i, book in enumerate(series_books, start=1):
                                if book.get("uuid") == uuid:
                                    series["position_label"] = str(i)
                                    break
                except Exception as exc:
                    raise DownloadError(str(exc)) from exc

        if context is not None:
            context.metadata = metadata
        
        playlist_url = URLS["audiobook_playlist"].format(uuid=uuid)
        playlist_data = await self.downloader.api_get(playlist_url)
        
        tracks = playlist_data.get("tracks", [])
        if not tracks:
            raise ResourceUnavailableError(t("audio.tracks_not_found"))
        
        tracks.sort(key=lambda x: x.get("number", 0))
        
        chapters_info = []
        for track in tracks:
            offline = track.get("offline", {})
            bitrate_data = offline.get(self.downloader.bitrate_mode, {})
            url = bitrate_data.get("url")
            
            if not url:
                alt_mode = "min_bit_rate" if self.downloader.bitrate_mode == "max_bit_rate" else "max_bit_rate"
                bitrate_data = offline.get(alt_mode, {})
                url = bitrate_data.get("url")
            
            if url:
                url = url.replace(".m3u8", ".m4a")
                chapter_number = track.get("number", len(chapters_info) + 1)
                chapter_title = track.get("title", f"{t('chapter')} {chapter_number:02d}")
                
                duration_info = track.get("duration", {})
                chapters_info.append({
                    "url": url,
                    "number": chapter_number,
                    "title": chapter_title,
                    "offset": duration_info.get("offset", 0),
                    "duration": duration_info.get("seconds", 0),
                })
        
        if not chapters_info:
            raise ResourceUnavailableError(t("audio.links_not_found"))

        playlist_duration = sum(
            float(chapter.get("duration") or 0) for chapter in chapters_info
        )
        metadata["duration"] = playlist_duration
        metadata["duration_seconds"] = playlist_duration
        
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
            ext=".m4b",
            resource_uuid=uuid,
            is_series_root=is_series_root,
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        
        m4b_path = Path(str(path) + ".m4b")
        
        cover_url = metadata.get("cover_url")
        if not cover_url:
            cover_url = resource.get("cover", {}).get("large")
        
        cover_data = None
        if cover_url:
            cover_data = await self.downloader.download_file_content(cover_url)
        
        temp_dir = Path(tempfile.mkdtemp(prefix="chapters_", dir=path.parent))

        authors = metadata.get("authors") or []
        narrators = metadata.get("narrators") or []
        if context is not None:
            context.on_progress(
                DownloadStage.INFO_READY,
                {
                    "title": metadata.get("title") or title,
                    "author": ", ".join(str(author) for author in authors),
                    "duration": sum(int(chapter.get("duration", 0)) for chapter in chapters_info),
                    "description": metadata.get("annotation"),
                    "cover_url": cover_url,
                    "series": (metadata.get("series_list") or [{}])[0].get("title")
                    if metadata.get("series_list") else None,
                    "publisher": (metadata.get("publishers") or [None])[0],
                    "isbn": metadata.get("isbn"),
                    "genres": metadata.get("genres"),
                    "year": self._extract_year(metadata.get("publication_date")),
                    "narrator": ", ".join(narrators) if narrators else None,
                },
            )
            context.on_progress(
                DownloadStage.DOWNLOADING,
                {
                    "done": 0,
                    "total": len(chapters_info),
                    "downloaded_bytes": 0,
                    "percent": 0.0,
                    "eta_seconds": None,
                },
            )
        
        if not verbose:
            console.print()
        console.print(f"   [cyan]{t('audio.downloading_chapters')} ({len(chapters_info)} {t('main.items')})...[/cyan]")
        audio_files, successful_chapters = await self._download_chapters(chapters_info, temp_dir, context)
        
        if not audio_files:
            shutil.rmtree(temp_dir, ignore_errors=True)
            emit(
                "download_lifecycle",
                kind="audiobook",
                status="finish",
                success=False,
                title=title,
                file_path=None,
                size_bytes=0,
                message=t("audio.no_chapters"),
            )
            raise DownloadError(t("audio.no_chapters"))
        
        console.print(f"   [cyan]{t('audio.merging')}[/cyan]")
        if context is not None:
            context.on_progress(DownloadStage.MERGING)
        try:
            success = await self.merge_chapters(audio_files, successful_chapters, m4b_path, cover_data, metadata)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
        
        if success and m4b_path.exists():
            file_size = m4b_path.stat().st_size
            console.print(f"[green]{t('audio.downloaded')}   ✓   ({file_size / 1024 / 1024:.1f} MB)[/green]")
            if context is not None:
                context.output_path = m4b_path
            emit(
                "download_lifecycle",
                kind="audiobook",
                status="finish",
                success=True,
                title=title,
                file_path=str(m4b_path),
                size_bytes=file_size,
                message="Audiobook downloaded",
            )
            return True
        else:
            emit(
                "download_lifecycle",
                kind="audiobook",
                status="finish",
                success=False,
                title=title,
                file_path=str(m4b_path),
                size_bytes=0,
                message=t("audio.create_m4b_error"),
            )
            raise DownloadError(t("audio.create_m4b_error"))

    async def _download_chapters(
        self,
        chapters_info: List[dict],
        temp_dir: Path,
        context=None,
    ) -> Tuple[List[Path], List[dict]]:
        total = len(chapters_info)
        done_count = 0
        download_started_at = asyncio.get_running_loop().time()
        downloaded_bytes = 0
        failed_exceptions = {}

        async def _download_one(chapter: dict):
            nonlocal done_count
            nonlocal downloaded_bytes
            nonlocal failed_exceptions
            async with self.downloader.download_semaphore:
                chapter_num = chapter["number"]
                chapter_file = temp_dir / f"{t('chapter_prefix')}_{chapter_num:02d}.m4a"
                chapter_downloaded_bytes = 0
                result = None
                last_error = None

                def account_chapter_bytes(size: int) -> None:
                    nonlocal downloaded_bytes, chapter_downloaded_bytes
                    size = max(int(size), 0)
                    downloaded_bytes += size - chapter_downloaded_bytes
                    chapter_downloaded_bytes = size

                emit(
                    "chapter_started",
                    number=chapter_num,
                    chapter=chapter["title"],
                )
                emit(
                    "download_lifecycle",
                    kind="chapter",
                    status="start",
                    number=chapter_num,
                    chapter=chapter["title"],
                    bytes=0,
                )
                for attempt in range(1, 4):
                    try:
                        download_stats = await self.downloader.download_file_sequential(
                            chapter["url"],
                            chapter_file,
                        )
                        if chapter_file.exists() and chapter_file.stat().st_size > 0:
                            result = (chapter_file, chapter)
                            account_chapter_bytes(chapter_file.stat().st_size)
                            if isinstance(download_stats, dict):
                                elapsed = max(
                                    asyncio.get_running_loop().time() - download_started_at,
                                    0.001,
                                )
                            break
                    except Exception as e:
                        last_error = e
                        if not isinstance(e, (NetworkError, asyncio.TimeoutError)):
                            break
                        part_file = chapter_file.with_suffix(chapter_file.suffix + ".part")
                        if part_file.exists():
                            account_chapter_bytes(part_file.stat().st_size)
                        else:
                            account_chapter_bytes(0)
                        if context is not None:
                            context.downloaded_bytes = downloaded_bytes
                            context.on_progress(
                                DownloadStage.DOWNLOADING,
                                {
                                    "done": done_count,
                                    "total": total,
                                    "downloaded_bytes": downloaded_bytes,
                                    "percent": round(done_count / total * 100.0, 2),
                                    "eta_seconds": None,
                                },
                            )
                        if attempt < 3:
                            emit(
                                "chapter_retry",
                                number=chapter_num,
                                chapter=chapter["title"],
                                attempt=attempt + 1,
                                error=str(e),
                            )
                        if attempt == 1:
                            console.print(
                                f"\n   [yellow]{t('audio.retry_download')} {chapter['title']}...[/yellow]"
                            )
                if result is None:
                    console.print(
                        f"\n   [yellow]{t('audio.download_error')} {chapter['title']}:[/yellow] "
                        f"{last_error or 'empty chapter file'}"
                    )
                    error = last_error or DownloadError("empty chapter file")
                    emit(
                        "chapter_failed",
                        number=chapter_num,
                        chapter=chapter["title"],
                    )
                    emit(
                        "download_lifecycle",
                        kind="chapter",
                        status="finish",
                        number=chapter_num,
                        chapter=chapter["title"],
                        success=False,
                        bytes=0,
                    )
                    failed_exceptions[chapter_num] = error
                    return None, {
                        "chapter": chapter,
                        "number": chapter["number"],
                        "title": chapter["title"],
                        "error": str(error),
                        "total": total,
                    }
                else:
                    done_count += 1
                    chapter_bytes = chapter_file.stat().st_size
                    if isinstance(download_stats, dict):
                        speed = float(download_stats.get("bytes_per_second", 0.0))
                        elapsed = float(download_stats.get("elapsed_seconds", 0.0))
                    else:
                        speed = 0.0
                        elapsed = 0.0
                    emit(
                        "chapter_completed",
                        number=chapter_num,
                        chapter=chapter["title"],
                        bytes=chapter_bytes,
                    )
                    emit(
                        "chapter_speed",
                        number=chapter_num,
                        chapter=chapter["title"],
                        bytes_per_second=round(speed, 2),
                        average_bytes_per_second=round(speed, 2),
                        elapsed_seconds=round(elapsed, 2),
                    )
                    emit(
                        "download_lifecycle",
                        kind="chapter",
                        status="finish",
                        number=chapter_num,
                        chapter=chapter["title"],
                        success=True,
                        bytes=chapter_bytes,
                    )
                    console.print(f"   [dim]{t('chapters_downloaded')}: {done_count}/{total}[/dim]", end='\r')
                    if context is not None:
                        context.downloaded_bytes = downloaded_bytes
                        elapsed = max(
                            asyncio.get_running_loop().time() - download_started_at,
                            0.001,
                        )
                        percent = done_count / total * 100.0
                        eta = ((elapsed / done_count) * (total - done_count)) if done_count else None
                        context.on_progress(
                            DownloadStage.DOWNLOADING,
                            {
                                "done": done_count,
                                "total": total,
                                "downloaded_bytes": downloaded_bytes,
                                "percent": round(percent, 2),
                                "eta_seconds": round(eta, 2) if eta is not None else None,
                            },
                        )
                return result

        results = await asyncio.gather(*[_download_one(c) for c in chapters_info])
        console.print(" " * 40, end='\r')

        audio_files = [r[0] for r in results if r and r[0]]
        successful_chapters = [r[1] for r in results if r and r[0]]
        failed_chapters = [r[1] for r in results if r and r[0] is None]

        if failed_chapters:
            first_chapter_number = failed_chapters[0]["number"]
            first_failure = failed_exceptions[first_chapter_number]
            error = ChapterDownloadFailed(failed_chapters, first_failure)
            console.print(
                f"\n   [red]{error}[/red]"
            )
            raise error

        return audio_files, successful_chapters

    @staticmethod
    def _chapter_number_from_filename(path: Path) -> int:
        match = re.search(rf"{re.escape(t('chapter_prefix'))}_(\d+)\.m4a", path.name)
        return int(match.group(1)) if match else 0

    @staticmethod
    async def _get_audio_duration(path: Path) -> float:
        cmd = [
            'ffprobe', '-v', 'error',
            '-show_entries', 'format=duration',
            '-of', 'default=noprint_wrappers=1:nokey=1',
            str(path),
        ]
        try:
            process = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            stdout, _ = await asyncio.wait_for(
                process.communicate(), timeout=min(FFMPEG_TIMEOUT, 30.0)
            )
            return float(stdout.decode().strip())
        except asyncio.TimeoutError:
            if "process" in locals() and process.returncode is None:
                process.kill()
                await process.communicate()
            raise DownloadError(f"Could not read audio duration: timed out: {path}")
        except asyncio.CancelledError:
            if "process" in locals() and process.returncode is None:
                process.kill()
                await process.communicate()
            raise
        except Exception:
            raise DownloadError(f"Could not read audio duration: {path}")

    async def _resolve_chapter_durations(
        self, audio_files: List[Path], ordered_chapters: List[dict]
    ) -> list[float]:
        durations = []
        missing = []
        for index, chapter in enumerate(ordered_chapters):
            try:
                duration = float(chapter.get("duration") or 0)
            except (TypeError, ValueError):
                duration = 0
            durations.append(duration if duration > 0 else 0.0)
            if duration <= 0:
                missing.append(index)

        if not missing:
            return durations

        queue: asyncio.Queue[int] = asyncio.Queue()
        for index in missing:
            queue.put_nowait(index)
        completed = 0

        async def probe_worker() -> None:
            nonlocal completed
            while True:
                try:
                    index = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    durations[index] = await self._get_audio_duration(audio_files[index])
                    completed += 1
                finally:
                    queue.task_done()

        workers = [
            asyncio.create_task(probe_worker())
            for _ in range(min(MAX_CONCURRENT_FFPROBES, len(missing)))
        ]
        started = asyncio.get_running_loop().time()
        last_report = started
        try:
            while not all(worker.done() for worker in workers):
                await asyncio.sleep(1)
                now = asyncio.get_running_loop().time()
                if now - last_report >= 10:
                    console.print(
                        f"   [dim]{t('ffmpeg.probe_progress', completed=completed, total=len(missing), elapsed=self._format_time(now - started))}[/dim]"
                    )
                    emit(
                        "merge_progress",
                        phase="probe_durations",
                        completed=completed,
                        total=len(missing),
                        elapsed_seconds=round(now - started),
                    )
                    last_report = now
            await asyncio.gather(*workers)
        except BaseException:
            for worker in workers:
                if not worker.done():
                    worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise
        return durations

    @staticmethod
    async def _read_ffmpeg_progress(stream, state: dict[str, str]) -> None:
        while line := await stream.readline():
            key, separator, value = line.decode(errors="replace").strip().partition("=")
            if separator:
                state[key] = value

    @staticmethod
    async def _read_stderr_tail(stream) -> str:
        tail: list[str] = []
        while line := await stream.readline():
            tail.append(line.decode(errors="replace"))
            if len(tail) > 40:
                del tail[0]
        return "".join(tail)

    @staticmethod
    def _time_seconds(value: str | None) -> float | None:
        if not value or value == "N/A":
            return None
        try:
            hours, minutes, seconds = value.split(":")
            return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        except (ValueError, TypeError):
            return None

    async def _report_merge_heartbeat(
        self,
        progress_state: dict[str, str],
        output_path: Path,
        total_duration: float,
        elapsed: float,
        chapter_count: int,
    ) -> None:
        output_time = progress_state.get("out_time")
        output_seconds = self._time_seconds(output_time)
        percent = (
            min(100.0, output_seconds / total_duration * 100)
            if output_seconds is not None and total_duration > 0
            else None
        )
        output_size = output_path.stat().st_size if output_path.exists() else 0
        if percent is None:
            status = t(
                "ffmpeg.merge_progress_unknown",
                chapters=chapter_count,
                size_mb=output_size / 1024 / 1024,
                elapsed=self._format_time(elapsed),
            )
        else:
            status = t(
                "ffmpeg.merge_progress",
                percent=percent,
                out_time=output_time,
                total_time=self._format_time(total_duration),
                size_mb=output_size / 1024 / 1024,
                elapsed=self._format_time(elapsed),
            )
        message = f"   [dim]{status}[/dim]"
        console.print(message)
        emit(
            "merge_progress",
            phase="muxing",
            percent=round(percent, 1) if percent is not None else None,
            output_time=output_time,
            total_duration_seconds=round(total_duration, 2),
            elapsed_seconds=round(elapsed),
            output_size_bytes=output_size,
            chapters=chapter_count,
        )

    @staticmethod
    def _format_time(seconds: float) -> str:
        total_seconds = max(0, int(seconds))
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours:02}:{minutes:02}:{seconds:02}"

    async def merge_chapters(
        self, 
        audio_files: List[Path], 
        chapters_info: List[dict],
        output_path: Path, 
        cover_data: Optional[bytes], 
        metadata: dict
    ) -> bool:
        emit(
            "merge_started",
            chapters=len(audio_files),
        )
        emit(
            "download_lifecycle",
            kind="merge",
            status="start",
            chapters=len(audio_files),
        )
        temp_dir = Path(tempfile.mkdtemp(prefix="merge_", dir=output_path.parent))
        
        filelist_path = temp_dir / "chapters_list.txt"
        chapters_metadata_path = temp_dir / "chapters_metadata.txt"
        cover_path = temp_dir / "cover.jpg"
        temp_output = temp_dir / "output.m4b"
        
        try:
            if cover_data:
                async with aiofiles.open(cover_path, "wb") as f:
                    await f.write(cover_data)
            
            audio_files = sorted(audio_files, key=self._chapter_number_from_filename)

            chapters_by_number = {c.get("number"): c for c in chapters_info}
            ordered_chapters = [
                chapters_by_number.get(self._chapter_number_from_filename(f), {})
                for f in audio_files
            ]
            durations = await self._resolve_chapter_durations(
                audio_files, ordered_chapters
            )
            total_duration = sum(duration for duration in durations if duration > 0)
            metadata["duration"] = total_duration
            metadata["duration_seconds"] = total_duration
            
            async with aiofiles.open(filelist_path, 'w', encoding='utf-8') as f:
                for chapter_file in audio_files:
                    abs_path = str(chapter_file.absolute()).replace("'", "'\"'\"'")
                    await f.write(f"file '{abs_path}'\n")
            
            async with aiofiles.open(chapters_metadata_path, 'w', encoding='utf-8') as f:
                await f.write(";FFMETADATA1\n")
                
                if metadata:
                    if metadata.get("title"):
                        await f.write(f"title={self._escape(metadata['title'])}\n")

                    authors = metadata.get("authors") or []
                    if authors:
                        authors_str = ", ".join(authors)
                        await f.write(f"artist={self._escape(authors_str)}\n")
                        await f.write(f"author={self._escape(authors_str)}\n")

                    narrators = metadata.get("narrators") or []
                    if narrators:
                        narrators_str = ", ".join(narrators)
                        await f.write(f"composer={self._escape(narrators_str)}\n")
                        await f.write(f"album_artist={self._escape(narrators_str)}\n")
                    
                    if metadata.get("annotation"):
                        desc = metadata["annotation"].replace("\n", " ").replace("\r", " ")[:500]
                        await f.write(f"description={self._escape(desc)}\n")
                    
                    if metadata.get("genres"):
                        await f.write(f"genre={self._escape(', '.join(metadata['genres']))}\n")
                    
                    if metadata.get("language"):
                        await f.write(f"language={metadata['language']}\n")
                    
                    year = self._extract_year(metadata.get("publication_date"))
                    await f.write(f"date={year}\n")
                    
                    if metadata.get("owner_catalog_title"):
                        await f.write(f"copyright={self._escape(metadata['owner_catalog_title'])}\n")
                    
                    if metadata.get("age_restriction"):
                        await f.write(f"rating={metadata['age_restriction']}\n")
                    
                    if metadata.get("publishers"):
                        await f.write(f"publisher={self._escape(metadata['publishers'][0])}\n")
                    
                    if metadata.get("series_list"):
                        series = metadata["series_list"][0]
                        if series.get("title"):
                            await f.write(f"album={self._escape(series['title'])}\n")
                        if series.get("position_label"):
                            try:
                                track_num = int(float(series["position_label"]))
                                total = series.get("total_parts", 0)
                                if total > 0:
                                    await f.write(f"track={track_num}/{total}\n")
                                else:
                                    await f.write(f"track={track_num}\n")
                            except (ValueError, TypeError):
                                pass

                cumulative_offset = 0.0
                for chapter_file, chapter, duration in zip(audio_files, ordered_chapters, durations):
                    if duration <= 0:
                        duration = float(chapter.get("duration", 0) or 0)

                    chapter_title = chapter.get("title") or f"{t('chapter')} {chapter.get('number', '')}"
                    start_ms = int(round(cumulative_offset * 1000))
                    end_ms = int(round((cumulative_offset + duration) * 1000))

                    await f.write("\n[CHAPTER]\n")
                    await f.write("TIMEBASE=1/1000\n")
                    await f.write(f"START={start_ms}\n")
                    await f.write(f"END={end_ms}\n")
                    await f.write(f"title={self._escape(chapter_title)}\n")

                    cumulative_offset += duration
            
            cmd = ['ffmpeg', '-y', '-nostats', '-stats_period', '5',
                   '-progress', 'pipe:1', '-f', 'concat', '-safe', '0',
                   '-i', str(filelist_path), '-i', str(chapters_metadata_path)]
            
            if cover_path.exists():
                cmd.extend(['-i', str(cover_path), '-c:v', 'copy', '-c:a', 'copy',
                           '-disposition:v:0', 'attached_pic', '-map_metadata', '1'])
            else:
                cmd.extend(['-c', 'copy', '-map_metadata', '1'])
            
            if metadata and metadata.get("source"):
                cmd.extend(['-metadata', f'URL={metadata["source"]}'])
            
            cmd.append(str(temp_output))
            
            total_duration = sum(duration for duration in durations if duration > 0)
            process = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            progress_state: dict[str, str] = {}
            progress_reader = asyncio.create_task(
                self._read_ffmpeg_progress(process.stdout, progress_state)
            )
            stderr_reader = asyncio.create_task(self._read_stderr_tail(process.stderr))
            wait_task = asyncio.create_task(process.wait())
            started = asyncio.get_running_loop().time()
            try:
                while not wait_task.done():
                    elapsed = asyncio.get_running_loop().time() - started
                    remaining = FFMPEG_TIMEOUT - elapsed
                    if remaining <= 0:
                        raise asyncio.TimeoutError
                    try:
                        await asyncio.wait_for(
                            asyncio.shield(wait_task), timeout=min(10.0, remaining)
                        )
                    except asyncio.TimeoutError:
                        await self._report_merge_heartbeat(
                            progress_state,
                            temp_output,
                            total_duration,
                            elapsed,
                            len(audio_files),
                        )
                returncode = await wait_task
                await progress_reader
                stderr_tail = await stderr_reader
            except BaseException as exc:
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                await wait_task
                for task in (progress_reader, stderr_reader):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(progress_reader, stderr_reader, return_exceptions=True)
                if isinstance(exc, asyncio.TimeoutError):
                    raise DownloadError(t("ffmpeg.timeout")) from exc
                raise
            
            if returncode == 0 and temp_output.exists() and temp_output.stat().st_size > 0:
                if output_path.exists():
                    output_path.unlink()
                temp_output.rename(output_path)
                size_bytes = output_path.stat().st_size
                emit(
                    "merge_completed",
                    file_path=str(output_path),
                    size_bytes=size_bytes,
                )
                emit(
                    "download_lifecycle",
                    kind="merge",
                    status="finish",
                    chapters=len(audio_files),
                    success=True,
                    file_path=str(output_path),
                    size_bytes=size_bytes,
                )
                return True
            else:
                raise DownloadError(
                    "FFmpeg merge failed with exit code "
                    f"{returncode}: {stderr_tail[-3000:]}"
                )
                    
        except Exception as e:
            emit(
                "download_lifecycle",
                kind="merge",
                status="finish",
                chapters=len(audio_files),
                success=False,
                file_path=str(output_path),
                size_bytes=0,
            )
            if isinstance(e, DownloadError):
                raise
            raise DownloadError(f"{t('ffmpeg.merge_error')}: {e}") from e
        finally:
            for temp_file in [filelist_path, chapters_metadata_path, cover_path, temp_output]:
                if temp_file.exists():
                    try:
                        temp_file.unlink()
                    except Exception:
                        pass
            if temp_dir.exists():
                try:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                except Exception:
                    pass

    @staticmethod
    def _extract_year(pub_date) -> str:
        if pub_date:
            if isinstance(pub_date, str):
                candidate = pub_date.split("-")[0].strip()
                if candidate.isdigit():
                    return candidate
            elif isinstance(pub_date, (int, float)):
                try:
                    ts = pub_date / 1000 if pub_date > 1e12 else pub_date
                    return str(datetime.fromtimestamp(ts, timezone.utc).year)
                except (ValueError, OSError, OverflowError):
                    pass
        return str(datetime.now().year)

    @staticmethod
    def _escape(value: str) -> str:
        return str(value).replace('=', '\\=').replace(';', '\\;').replace('#', '\\#').replace('\\', '\\\\')
