import json
import os
import sys
from datetime import datetime, timezone
from typing import Any


JSON_EVENTS_ENV = "YABOOK_JSON_EVENTS"


def json_events_enabled() -> bool:
    return os.getenv(JSON_EVENTS_ENV, "").strip().lower() in {"1", "true", "yes"}


def emit(event: str, **data: Any) -> None:
    if not json_events_enabled():
        return
    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "event": event,
        **data,
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
