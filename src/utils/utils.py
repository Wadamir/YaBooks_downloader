"""Shared utilities."""
import re
from pathlib import Path
from src.i18n import t

class SystemExitException(Exception):
    """Exception used to exit the application."""
    pass


def sanitize_filename(name: str) -> str:
    """Sanitize a filename and replace unsupported characters safely."""
    if not name:
        return t("unknown")
    name = str(name)
    name = name.replace("..", "-")
    if name.startswith(("/", "\\")):
        name = name.lstrip("/\\")
    replacements = {
        '\\': '-',
        '/': '-',
        ':': ';',
        '*': 'x',
        '?': '!',
        '"': "'",
        '<': '(',
        '>': ')',
        '|': '-',
    }
    for forbidden, replacement in replacements.items():
        name = name.replace(forbidden, replacement)
    name = re.sub(r'\s+', ' ', name)
    name = name.strip()
    if not name or name in {".", ".."}:
        return t("unknown")
    return name


def format_series_position(position) -> str:
    """Format a series position with leading zeroes.

    Used by all downloaders (books, audiobooks, and comics) to avoid duplicating
    the same formatting logic.
    """
    try:
        pos_num = int(float(position))
    except (ValueError, TypeError):
        return sanitize_filename(str(position))
    return f"{pos_num:03d}" if pos_num >= 100 else f"{pos_num:02d}"
