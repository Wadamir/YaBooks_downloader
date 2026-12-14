"""Authentication helpers."""
import os
from pathlib import Path
from typing import Any, Optional
from rich.console import Console

from src.config import HEADERS, BASE_URL
from src.i18n import t
from src.utils.progress import console_output_file

console = Console(file=console_output_file())


def get_auth_token() -> str:
    """Get the authentication token."""
    env_token = os.getenv("YABOOK_AUTH_TOKEN", "").strip()
    if env_token:
        return env_token

    token_file = Path("token.txt")
    
    if token_file.exists():
        token = token_file.read_text(encoding="utf-8").strip()
        if token:
            return token
    
    if HEADERS.get('auth-token'):
        return HEADERS['auth-token']
    
    console.print(f"[yellow]{t('auth.token_missing')}[/yellow]")
    auth_token = run_auth_webview()
    
    if auth_token:
        token_file.write_text(auth_token, encoding="utf-8")
        console.print(f"[green]{t('auth.token_saved')}[/green]")
    else:
        console.print(f"[red]{t('auth.token_failed')}[/red]")
        console.print(f"[yellow]{t('auth.enter_token')}[/yellow]")
        auth_token = input("> ").strip()
        if auth_token:
            token_file.write_text(auth_token, encoding="utf-8")
    
    return auth_token


def run_auth_webview() -> Optional[str]:
    """Open the authentication window and obtain a token."""
    try:
        import urllib.parse
        import webview as webview_module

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
        return None
    except Exception as e:
        console.print(f"[red]{t('auth.window_error')}: {e}[/red]")
        return None