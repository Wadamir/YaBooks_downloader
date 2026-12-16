"""Language selection helpers shared by CLI and API code."""

from typing import Optional

from src.config import DEFAULT_LANGUAGE


def resolve_language(requested: Optional[str], configured: Optional[str] = None) -> str:
    """Use a supported requested language, then configured language, then English."""
    supported = {"ru", "en"}
    requested_language = requested.strip().lower() if requested else ""
    if requested_language in supported:
        return requested_language

    configured_language = (configured or DEFAULT_LANGUAGE).strip().lower()
    return configured_language if configured_language in supported else "en"
