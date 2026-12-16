"""Request schemas and API input normalization."""

from typing import Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, field_validator


class TaskCreateRequest(BaseModel):
    url: str
    min_bitrate: bool = False
    max_bitrate: bool = False
    lang: Optional[str] = None

    @field_validator("url")
    @classmethod
    def validate_yandex_books_url(cls, url: str) -> str:
        parsed = urlsplit(url.strip())
        hostname = parsed.hostname.lower() if parsed.hostname else ""
        if parsed.scheme != "https" or hostname != "books.yandex.ru":
            raise ValueError("URL must use https://books.yandex.ru")
        if parsed.username or parsed.password:
            raise ValueError("URL must not contain credentials")
        return url.strip()
