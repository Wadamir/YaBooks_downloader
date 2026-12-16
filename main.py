#!/usr/bin/env python3
"""Thin CLI adapter."""

import argparse
import asyncio
import logging

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Yandex Books downloader")
    parser.add_argument("url", nargs="?", help="UUID or Yandex Books URL")
    parser.add_argument("--lang", "--language", choices=("ru", "en"), default=None)
    parser.add_argument("--json-events", action="store_true")
    parser.add_argument(
        "--include-logs",
        action="store_true",
        help="Include HTTP/application logs on stderr",
    )
    parser.add_argument("--max_bitrate", action="store_true")
    parser.add_argument("--min_bitrate", action="store_true")
    parser.add_argument("--metadata-only", dest="metadata_only", action="store_true")
    parser.add_argument("--metadata-format", choices=("json", "text"), default="json")
    parser.add_argument("--auth", action="store_true", help="Authenticate with Yandex Books")
    return parser


def error_code(exc: BaseException) -> str:
    from src.errors import (
        AuthenticationError,
        ChapterDownloadFailed,
        DownloadError,
        FFmpegNotAvailableError,
        NetworkError,
        ResourceNotFoundError,
        ResourceUnavailableError,
        StageError,
    )

    while isinstance(exc, StageError):
        exc = exc.cause
    if isinstance(exc, FFmpegNotAvailableError):
        return "ffmpeg_not_available"
    if isinstance(exc, AuthenticationError):
        return "authentication_failed"
    if isinstance(exc, ResourceNotFoundError):
        return "resource_not_found"
    if isinstance(exc, ResourceUnavailableError):
        return "resource_unavailable"
    if isinstance(exc, ChapterDownloadFailed):
        return "chapter_download_failed"
    if isinstance(exc, NetworkError):
        return "network_error"
    if isinstance(exc, DownloadError):
        return "download_failed"
    return "unexpected_error"


async def run() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.auth:
        try:
            from src.utils.auth import fetch_token_interactive, save_token_to_env
            from src.config import set_auth_token_env

            token = fetch_token_interactive()
            save_token_to_env(token)
            set_auth_token_env(token)
            return 0
        except (KeyboardInterrupt, EOFError):
            print("Authorization cancelled")
            return 130
        except ValueError as exc:
            print(f"Authorization failed: {exc}")
            return 1

    from src.application import YaBooksApp
    from src.i18n import set_language
    from src.utils.logger import setup_logger
    from src.utils.progress import emit, json_events_enabled

    if args.lang:
        set_language(args.lang)
    if args.json_events:
        from src.config import set_json_events_enabled
        set_json_events_enabled(True)

    from src.config import env_bool
    include_logs = args.include_logs or env_bool("YABOOK_INCLUDE_LOGS")

    if json_events_enabled() and not include_logs:
        root_logger = logging.getLogger()
        root_logger.handlers.clear()
        root_logger.addHandler(logging.NullHandler())
        logging.disable(logging.CRITICAL)
    elif include_logs:
        setup_logger(log_json=json_events_enabled(), level=getattr(logging, "INFO"))
    else:
        setup_logger(log_json=False)

    app = YaBooksApp()
    try:
        await app.initialize()

        if args.max_bitrate:
            app.downloader.bitrate_mode = "max_bit_rate"
            app.bitrate_set = True
        elif args.min_bitrate:
            app.downloader.bitrate_mode = "min_bit_rate"
            app.bitrate_set = True

        status = await app.run(
            args.url,
            metadata_only=args.metadata_only,
            metadata_format=args.metadata_format,
        )
        return status
    except (KeyboardInterrupt, asyncio.CancelledError):
        if json_events_enabled():
            emit("failed", error_code="cancelled", error="Download cancelled")
        return 130
    except Exception as exc:
        if json_events_enabled():
            emit("failed", error_code=error_code(exc), error=str(exc))
        else:
            raise
        return 1
    finally:
        await app.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
