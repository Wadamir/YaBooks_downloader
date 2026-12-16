"""Authentication helpers."""
import asyncio
from typing import Any, Optional
from rich.console import Console

from src.config import (
    BASE_URL,
    HEADERS,
    get_auth_token_env,
    set_auth_token_env,
)
from src.i18n import t
from src.utils.progress import console_output_file
from src.errors import AuthenticationError

console = Console(file=console_output_file())


async def get_auth_token_async() -> str:
    """Read an already configured token without interactive authentication."""
    token = await asyncio.to_thread(get_configured_auth_token)
    if not token:
        raise AuthenticationError("No authentication token is configured")
    return token


def get_configured_auth_token() -> str:
    """Return a token from the environment or current API headers."""
    env_token = get_auth_token_env()
    if env_token:
        return env_token
    return HEADERS.get("auth-token", "").strip()


def get_auth_token() -> str:
    """Get the authentication token."""
    token = get_configured_auth_token()
    if token:
        return token

    console.print(f"[yellow]{t('auth.token_missing')}[/yellow]")
    auth_token = run_auth_webview()
    
    if auth_token:
        _save_auth_token(auth_token)
        console.print(f"[green]{t('auth.token_saved')}[/green]")
    else:
        console.print(f"[red]{t('auth.token_failed')}[/red]")
        console.print(f"[yellow]{t('auth.enter_token')}[/yellow]")
        auth_token = input("> ").strip()
        if auth_token:
            _save_auth_token(auth_token)
    
    return auth_token


def _save_auth_token(token: str) -> None:
    from src.utils.auth import save_token_to_env

    save_token_to_env(token)
    set_auth_token_env(token)


def run_auth_webview() -> Optional[str]:
    """Open the authentication window and obtain a token."""
    try:
        import urllib.parse
        # Import dynamically so optional pywebview does not trigger a static
        # unresolved-import diagnostic when it is not installed.
        import importlib

        webview_module = importlib.import_module("webview")

        def on_loaded(window: Any) -> None:
            if "yx4483e97bab6e486a9822973109a14d05.oauth.yandex.ru" in urllib.parse.urlparse(window.get_current_url()).netloc:
                url = urllib.parse.urlparse(window.get_current_url())
                try:
                    window.auth_token = urllib.parse.parse_qs(url.fragment)['access_token'][0]
                    window.destroy()
                except (AttributeError, KeyError, IndexError):
                    pass

        window: Any = webview_module.create_window(
            t('auth.webview_title'),
            'https://oauth.yandex.ru/authorize?response_type=token&client_id=4483e97bab6e486a9822973109a14d05'
        )
        events: Any = getattr(window, "events", None)
        if events is None:
            raise RuntimeError("The webview window events API is unavailable")
        events.loaded += on_loaded
        setattr(window, "auth_token", None)
        webview_module.start()
        return getattr(window, "auth_token", None)
    except ImportError:
        console.print(f"[yellow]{t('auth.pywebview_missing')}[/yellow]")
        raise AuthenticationError(t("auth.pywebview_missing"))
    except Exception as e:
        console.print(f"[red]{t('auth.window_error')}: {e}[/red]")
        raise AuthenticationError(f"{t('auth.window_error')}: {e}") from e
