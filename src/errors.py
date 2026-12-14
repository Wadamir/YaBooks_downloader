from .stages import DownloadStage


class YabooksError(Exception):
    """Base exception for downloader operations."""


class AuthenticationError(YabooksError):
    """Authentication failed or the token is missing."""


class NetworkError(YabooksError):
    """A network or HTTP request failed."""


class ResourceNotFoundError(YabooksError, LookupError):
    """The requested resource does not exist."""


class ResourceUnavailableError(YabooksError):
    """The resource exists but cannot be downloaded."""


class DownloadError(YabooksError):
    """A resource download or processing operation failed."""


class FFmpegNotAvailableError(YabooksError):
    """FFmpeg or ffprobe is unavailable for audiobook processing."""


class ChapterDownloadFailed(DownloadError):
    """One or more audiobook chapters could not be downloaded."""

    def __init__(self, failed_chapters: list[dict], cause: BaseException):
        self.failed_chapters = []
        for chapter in failed_chapters:
            if not isinstance(chapter, dict):
                continue
            serializable_chapter = dict(chapter)
            serializable_chapter.pop("exception", None)
            self.failed_chapters.append(serializable_chapter)
        self.cause = cause
        super().__init__(
            f"Could not download {len(failed_chapters)} of "
            f"{self._total_chapters(failed_chapters)} chapters"
        )

    @staticmethod
    def _total_chapters(failed_chapters: list[dict]) -> int:
        totals = {
            chapter["total"]
            for chapter in failed_chapters
            if isinstance(chapter.get("total"), int)
        }
        return next(iter(totals), len(failed_chapters)) if totals else len(failed_chapters)


class StageError(YabooksError):
    """An operation failed while executing a specific download stage."""

    def __init__(self, stage: DownloadStage, cause: BaseException):
        super().__init__(str(cause))
        self.stage = stage
        self.cause = cause
