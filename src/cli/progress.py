"""Translate download pipeline stages into CLI JSON events."""

from src.context import DownloadContext, DownloadProgress
from src.stages import DownloadStage
from src.utils.progress import emit


class ProgressReporter:
    def on_progress(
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
            progress_stage = (
                "downloading_chapters"
                if context is not None and context.content_type == "audiobook"
                else "downloading"
            )
            emit("progress", stage=progress_stage, **data)
        elif stage == DownloadStage.MERGING:
            progress_stage = (
                "merging_audiobook"
                if context is not None and context.content_type == "audiobook"
                else "merging"
            )
            emit("progress", stage=progress_stage)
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
