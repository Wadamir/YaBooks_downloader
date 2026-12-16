"""Outbound HTTP client for the Yandex Books API."""

from urllib.parse import urljoin, urlparse

import httpx

from src.config import (
    BASE_URL,
    HEADERS,
    HTTP_TIMEOUT,
    MAX_HTTP_CONNECTIONS,
    MAX_KEEPALIVE_CONNECTIONS,
)
from src.errors import (
    AuthenticationError,
    DownloadError,
    NetworkError,
    ResourceNotFoundError,
)


class YandexBooksApi:
    """Owns the HTTP client and Yandex Books API requests."""

    def __init__(self) -> None:
        self.client: httpx.AsyncClient | None = None
        self.token = ""

    async def initialize(self, token: str) -> None:
        self.token = token
        HEADERS["auth-token"] = token
        self.client = httpx.AsyncClient(
            headers={key: value for key, value in HEADERS.items() if key != "auth-token"},
            timeout=httpx.Timeout(HTTP_TIMEOUT),
            follow_redirects=False,
            http2=True,
            verify=True,
            limits=httpx.Limits(
                max_connections=MAX_HTTP_CONNECTIONS,
                max_keepalive_connections=MAX_KEEPALIVE_CONNECTIONS,
            ),
        )

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()

    @staticmethod
    def _is_trusted_api_url(url: str) -> bool:
        parsed = urlparse(url)
        api = urlparse(BASE_URL)
        return (
            parsed.scheme.lower() == "https"
            and parsed.hostname == api.hostname
            and (parsed.port or 443) == (api.port or 443)
        )

    async def get(self, url: str) -> dict:
        if self.client is None:
            raise NetworkError("API client is not initialized")

        try:
            current_url = url
            response = None
            for _ in range(5):
                headers = {}
                if self._is_trusted_api_url(current_url):
                    headers["auth-token"] = self.token
                response = await self.client.get(current_url, headers=headers)

                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        break
                    current_url = urljoin(str(response.url), location)
                    current = urlparse(current_url)
                    if current.scheme.lower() != "https":
                        raise NetworkError("Redirect requires HTTPS")
                    continue
                break
            else:
                raise NetworkError("Too many redirects")

            if response.status_code == 401:
                from src.auth import get_auth_token_async

                old_token = self.token
                new_token = await get_auth_token_async()
                if not new_token or new_token == old_token:
                    raise AuthenticationError("Authentication token is missing or unchanged")
                self.token = new_token
                HEADERS["auth-token"] = new_token

                headers = {}
                if self._is_trusted_api_url(current_url):
                    headers["auth-token"] = new_token
                response = await self.client.get(current_url, headers=headers)
            if response.status_code == 404:
                raise ResourceNotFoundError(url)
            if response.status_code == 429:
                raise NetworkError("Too many requests")
            if response.status_code == 403:
                raise DownloadError("API access forbidden")
            if response.status_code == 401:
                raise AuthenticationError("Authentication failed")
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise ResourceNotFoundError(url) from exc
            if exc.response.status_code == 401:
                raise AuthenticationError("Authentication failed") from exc
            if exc.response.status_code == 403:
                raise DownloadError("API access forbidden") from exc
            if exc.response.status_code == 429:
                raise NetworkError("Too many requests") from exc
            if 400 <= exc.response.status_code < 500:
                raise DownloadError(str(exc)) from exc
            if exc.response.status_code >= 500:
                raise NetworkError(str(exc)) from exc
            raise NetworkError(str(exc)) from exc
        except httpx.RequestError as exc:
            raise NetworkError(str(exc)) from exc
