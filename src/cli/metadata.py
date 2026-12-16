"""CLI and JSON presentation for resource metadata."""

import json
import sys

from src.utils.progress import emit, json_events_enabled


def print_metadata(metadata: dict, output_format: str) -> None:
    if json_events_enabled():
        authors = metadata.get("authors") or []
        narrators = metadata.get("narrators") or []
        publishers = metadata.get("publishers") or []
        series_list = metadata.get("series_list") or []
        year = metadata.get("original_year")
        if year is None:
            publication_date = metadata.get("publication_date")
            if isinstance(publication_date, (int, float)):
                year = str(int(publication_date))
            elif isinstance(publication_date, str):
                year = publication_date[:4] or None

        emit(
            "metadata",
            title=metadata.get("title"),
            author=", ".join(str(author) for author in authors),
            description=metadata.get("annotation"),
            cover_url=metadata.get("cover_url"),
            series=series_list[0].get("title") if series_list else None,
            publisher=publishers[0] if publishers else None,
            isbn=metadata.get("isbn"),
            genres=metadata.get("genres"),
            year=str(year) if year is not None else None,
            narrator=", ".join(str(narrator) for narrator in narrators),
        )
        return

    if output_format == "json":
        sys.stdout.write(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
        sys.stdout.flush()
        return

    for key, value in metadata.items():
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        sys.stdout.write(f"{key}: {value if value is not None else ''}\n")
    sys.stdout.flush()
