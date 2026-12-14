import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Callable
from typing import Any, TypedDict, NotRequired

from .stages import DownloadStage


class DownloadProgress(TypedDict, total=False):
    title: str
    author: NotRequired[str]
    duration: NotRequired[int | float]
    done: int
    total: int
    downloaded_bytes: NotRequired[int]
    total_bytes: NotRequired[int]
    percent: float
    eta_seconds: NotRequired[float | None]
    description: NotRequired[str | None]
    cover_url: NotRequired[str | None]
    series: NotRequired[str | None]
    publisher: NotRequired[str | None]
    isbn: NotRequired[str | None]
    genres: NotRequired[list[str] | None]
    year: NotRequired[str | None]
    narrator: NotRequired[str | None]
    file_path: NotRequired[str]
    size_bytes: NotRequired[int]


ProgressCallback = Callable[[DownloadStage, DownloadProgress, "DownloadContext"], None]


@dataclass(slots=True)
class DownloadContext:
    resource: dict[str, Any]
    content_type: str
    metadata: dict[str, Any] = field(default_factory=dict)
    output_path: Path | None = None
    temp_dir: Path | None = None
    temp_paths: list[Path] = field(default_factory=list)
    stage: DownloadStage = DownloadStage.INITIALIZE
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    attempt: int = 0
    downloaded_bytes: int = 0
    on_progress_callback: ProgressCallback | None = None
    fetching_info_emitted: bool = False
    metadata_emitted: bool = False

    def on_progress(self, stage: DownloadStage, data: DownloadProgress | None = None) -> None:
        """Synchronously update the context and notify a lightweight progress callback."""
        if not isinstance(stage, DownloadStage):
            raise TypeError("stage must be a DownloadStage")
        self.stage = stage
        if self.on_progress_callback is not None:
            self.on_progress_callback(stage, data or {}, self)

    @property
    def uuid(self) -> str:
        return str(self.resource.get("uuid", ""))

    @property
    def title(self) -> str:
        return str(self.resource.get("title") or self.metadata.get("title") or "")


@dataclass(slots=True)
class DownloadResult:
    success: bool
    context: DownloadContext
    error: BaseException | None = None
