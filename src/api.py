"""HTTP API transport for Yandex Books."""

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from src.config import (
    BASE_URL,
    HEADERS,
    HTTP_TIMEOUT,
    MAX_HTTP_CONNECTIONS,
    MAX_KEEPALIVE_CONNECTIONS,
)
from src.errors import (
    NetworkError,
    ResourceNotFoundError,
    YabooksError,
)


def _should_retry(exc: BaseException) -> bool:
    if isinstance(exc, NetworkError):
        return True
    if isinstance(exc, YabooksError):
        return False
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in {408, 429} or exc.response.status_code >= 500
    return False


class YandexBooksApi:
    """Owns the HTTP client and Yandex Books API requests."""

    def __init__(self) -> None:
        self.client: httpx.AsyncClient | None = None

    async def initialize(self, token: str) -> None:
        HEADERS["auth-token"] = token
        self.client = httpx.AsyncClient(
            headers=HEADERS,
            timeout=httpx.Timeout(HTTP_TIMEOUT),
            follow_redirects=True,
            http2=True,
            verify=False,
            limits=httpx.Limits(
                max_connections=MAX_HTTP_CONNECTIONS,
                max_keepalive_connections=MAX_KEEPALIVE_CONNECTIONS,
            ),
        )

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=5),
        retry=retry_if_exception(_should_retry),
        reraise=True,
    )
    async def get(self, url: str) -> dict:
        if self.client is None:
            raise NetworkError("API client is not initialized")

        try:
            response = await self.client.get(url)
            if response.status_code == 401:
                from src.auth import get_auth_token_async

                new_token = await get_auth_token_async()
                if new_token:
                    HEADERS["auth-token"] = new_token
                    self.client.headers["auth-token"] = new_token
                    response = await self.client.get(url)
            if response.status_code == 404:
                raise ResourceNotFoundError(url)
            if response.status_code == 429:
                raise NetworkError("Too many requests")
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise ResourceNotFoundError(url) from exc
            raise NetworkError(str(exc)) from exc
        except httpx.RequestError as exc:
            raise NetworkError(str(exc)) from exc
