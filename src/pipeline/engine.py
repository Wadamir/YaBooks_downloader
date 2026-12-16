import asyncio
import shutil
from collections.abc import Awaitable, Callable
from typing import Any

from src.context import DownloadContext, DownloadResult
from src.errors import (
    ChapterDownloadFailed,
    DownloadError,
    NetworkError,
    YabooksError,
)
from src.stages import DownloadStage
from src.config import STORAGE_BACKEND
from src.storage.backends import register_local_file, upload_completed_file

DownloadOperation = Callable[[DownloadContext], Awaitable[bool]]


class DownloadEngine:
    def __init__(
        self,
        *,
        max_concurrent_downloads: int,
        retry_attempts: int,
        retry_delay: float,
    ):
        self.semaphore = asyncio.Semaphore(max_concurrent_downloads)
        self.retry_attempts = retry_attempts
        self.retry_delay = retry_delay

    async def download(
        self,
        context: DownloadContext,
        operation: DownloadOperation,
    ) -> DownloadResult:
        last_error: BaseException | None = None

        try:
            context.on_progress(DownloadStage.INITIALIZE)
            async with self.semaphore:
                for attempt in range(1, self.retry_attempts + 1):
                    if context.cancelled.is_set():
                        raise asyncio.CancelledError()

                    context.attempt = attempt
                    context.on_progress(DownloadStage.RESOLVE_RESOURCE)
                    context.on_progress(DownloadStage.FETCHING_INFO)
                    try:
                        success = await operation(context)
                        if success:
                            context.on_progress(DownloadStage.VERIFY)
                            output_path = context.output_path
                            if output_path is None or not output_path.exists():
                                raise DownloadError(
                                    f"Output file was not created: {output_path}"
                                )
                            size_bytes = output_path.stat().st_size
                            title = context.title
                            author = ", ".join(
                                str(author)
                                for author in context.metadata.get("authors", [])
                                if author
                            ) or None
                            if STORAGE_BACKEND == "s3":
                                context.on_progress(DownloadStage.UPLOADING)
                                storage_info = await asyncio.to_thread(
                                    upload_completed_file,
                                    output_path,
                                    title=title,
                                    author=author,
                                    resource_uuid=context.uuid,
                                    content_type=context.content_type,
                                )
                                await asyncio.to_thread(
                                    output_path.unlink, missing_ok=True
                                )
                            else:
                                storage_info = await asyncio.to_thread(
                                    register_local_file,
                                    output_path,
                                    title=title,
                                    author=author,
                                    resource_uuid=context.uuid,
                                    content_type=context.content_type,
                                )
                            context.on_progress(
                                DownloadStage.FINISHED,
                                {
                                    "size_bytes": size_bytes,
                                    **storage_info,
                                },
                            )
                            return DownloadResult(True, context)
                        raise DownloadError(
                            f"Download operation failed: {context.title or context.uuid}"
                        )
                    except asyncio.CancelledError:
                        context.cancelled.set()
                        raise
                    except ChapterDownloadFailed as exc:
                        if isinstance(exc.cause, NetworkError):
                            last_error = exc
                        else:
                            raise
                    except NetworkError as exc:
                        last_error = exc
                    except YabooksError:
                        raise

                    if attempt < self.retry_attempts:
                        await asyncio.sleep(self.retry_delay)

            if last_error is not None:
                raise last_error
            raise DownloadError(f"Download failed: {context.title or context.uuid}")
        finally:
            await self.cleanup(context)

    async def cleanup(self, context: DownloadContext) -> None:
        context.on_progress(DownloadStage.CLEANUP)
        for temp_path in context.temp_paths:
            await asyncio.to_thread(self._remove_path, temp_path)

        if context.temp_dir is not None:
            await asyncio.to_thread(self._remove_path, context.temp_dir)

    @staticmethod
    def _remove_path(path: Any) -> None:
        if not path.exists():
            return
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
