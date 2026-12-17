import json
import os
import sys
from datetime import datetime, timezone
from io import TextIOBase
from typing import Any, TextIO, cast
from src.config import env_bool


JSON_EVENTS_ENV = "YABOOK_JSON_EVENTS"


def json_events_enabled() -> bool:
    env_enabled = env_bool(JSON_EVENTS_ENV)
    return env_enabled or "--json-events" in sys.argv


class JsonConsoleOutput(TextIOBase):
    def __init__(self):
        super().__init__()
        self._buffer = ""

    def write(self, text: str) -> int:
        if not text:
            return 0
        self._buffer += text
        return len(text)

    def flush(self) -> None:
        message = self._buffer.strip()
        self._buffer = ""
        if message:
            emit("console", level="info", message=message)

    def isatty(self) -> bool:
        return False


def console_output_file() -> TextIO:
    if json_events_enabled():
        return cast(TextIO, JsonConsoleOutput())
    return cast(TextIO, sys.stdout)


def emit(event: str, **data: Any) -> None:
    if not json_events_enabled():
        return
    if event not in {
        "stage",
        "metadata",
        "progress",
        "storage_uploading",
        "download_lifecycle",
        "chapter_started",
        "chapter_retry",
        "chapter_completed",
        "chapter_failed",
        "chapter_speed",
        "merge_started",
        "merge_progress",
        "merge_completed",
        "console",
        "completed",
        "failed",
    }:
        return
    payload = {
        "event": event,
        **data,
    }
    os.write(1, (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
