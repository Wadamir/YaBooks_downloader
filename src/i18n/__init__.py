import json
import os
import sys
from pathlib import Path
from typing import Any


SUPPORTED_LANGUAGES = ("ru", "en")
_LANGUAGE = "ru"


def _current_language() -> str:
    if "--lang" in sys.argv:
        index = sys.argv.index("--lang")
        if index + 1 < len(sys.argv):
            return sys.argv[index + 1].strip().lower()

    for arg in sys.argv:
        if arg.startswith("--lang="):
            return arg.split("=", 1)[1].strip().lower()

    return os.getenv("YABOOK_LANG", "en").strip().lower()


def set_language(language: str) -> str:
    global _LANGUAGE
    normalized = language.strip().lower()
    _LANGUAGE = normalized if normalized in SUPPORTED_LANGUAGES else "ru"
    return _LANGUAGE


def get_language() -> str:
    return _LANGUAGE


def _load_catalog(language: str) -> dict[str, Any]:
    catalog_path = Path(__file__).with_name(f"{language}.json")
    with catalog_path.open("r", encoding="utf-8") as catalog_file:
        return json.load(catalog_file)


_CATALOGS = {
    language: _load_catalog(language)
    for language in SUPPORTED_LANGUAGES
}

set_language(_current_language())


def t(key: str, **values: Any) -> str:
    language = get_language()
    catalog = _CATALOGS.get(language, _CATALOGS["ru"])

    value: Any = catalog
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            value = None
            break
        value = value[part]

    if not isinstance(value, str):
        fallback = _CATALOGS["ru"]
        for part in key.split("."):
            if not isinstance(fallback, dict) or part not in fallback:
                return key
            fallback = fallback[part]
        value = fallback if isinstance(fallback, str) else key

    try:
        return value.format(**values)
    except (KeyError, ValueError):
        return value
