import asyncio
import os
import tempfile
import zipfile
import unittest
from unittest import mock
from pathlib import Path

import httpx
from pydantic import ValidationError

from src.api import YandexBooksApi
from src.downloaders.base import YandexBooksDownloader
from src.errors import AuthenticationError, DownloadError
from src.application import YaBooksApp
from src.utils.utils import format_series_position, sanitize_filename
from src.utils.auth import extract_token, save_token_to_env
from src.auth import get_auth_token_async
from server import stop_process


class SecurityFixTests(unittest.TestCase):
    def test_async_auth_lookup_ignores_legacy_token_file_and_never_prompts(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                (Path(directory) / "token.txt").write_text("legacy-secret", encoding="utf-8")
                with (
                    mock.patch.dict(os.environ, {"YABOOK_AUTH_TOKEN": ""}),
                    mock.patch("pathlib.Path.cwd", return_value=Path(directory)),
                    mock.patch.dict("src.auth.HEADERS", {"auth-token": ""}),
                    mock.patch("src.auth.run_auth_webview") as webview,
                    mock.patch("builtins.input") as input_prompt,
                ):
                    with self.assertRaises(AuthenticationError):
                        await get_auth_token_async()
                    webview.assert_not_called()
                    input_prompt.assert_not_called()

        asyncio.run(run())

    def test_async_auth_lookup_reads_configured_environment_token(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                with (
                    mock.patch.dict(os.environ, {"YABOOK_AUTH_TOKEN": "configured-token"}),
                    mock.patch("pathlib.Path.cwd", return_value=Path(directory)),
                    mock.patch.dict("src.auth.HEADERS", {"auth-token": ""}),
                ):
                    self.assertEqual(await get_auth_token_async(), "configured-token")

        asyncio.run(run())

    def test_stop_process_terminates_and_reaps_child(self):
        async def run():
            process = await asyncio.create_subprocess_exec(
                __import__("sys").executable,
                "-c",
                "import time; time.sleep(30)",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await stop_process(process)
            self.assertIsNotNone(process.returncode)

        asyncio.run(run())

    def test_task_url_accepts_only_books_yandex_ru(self):
        from server import TaskCreateRequest

        request = TaskCreateRequest(url="https://books.yandex.ru/books/UUID")
        self.assertEqual(request.url, "https://books.yandex.ru/books/UUID")

        for invalid_url in (
            "http://books.yandex.ru/books/UUID",
            "https://example.com/books/UUID",
            "https://books.yandex.ru.evil.test/books/UUID",
        ):
            with self.subTest(url=invalid_url):
                with self.assertRaises(ValidationError):
                    TaskCreateRequest(url=invalid_url)

    def test_extract_token_from_redirect_url_and_raw_token(self):
        token = "y0_test-token-that-is-long-enough"
        self.assertEqual(
            extract_token(f"https://example.test/callback#access_token={token}&token_type=Bearer"),
            token,
        )
        self.assertEqual(extract_token(token), token)
        with self.assertRaises(ValueError):
            extract_token("https://example.test/callback")
        with self.assertRaises(ValueError):
            extract_token("y0_short")

    def test_save_token_updates_env_file(self):
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / ".env"
            env_path.write_text("YABOOK_LANG=en\nYABOOK_AUTH_TOKEN=old\n", encoding="utf-8")
            save_token_to_env("y0_new-token", env_path)
            content = env_path.read_text(encoding="utf-8")
            self.assertIn("YABOOK_AUTH_TOKEN=y0_new-token", content)
            self.assertIn("YABOOK_LANG=en", content)
            self.assertEqual(env_path.stat().st_mode & 0o777, 0o600)

    def test_download_file_sends_token_only_to_api_host(self):
        async def run():
            seen_headers = {}

            async def handler(request: httpx.Request) -> httpx.Response:
                seen_headers[request.url.host] = dict(request.headers)
                return httpx.Response(200, content=b"download")

            transport = httpx.MockTransport(handler)
            with tempfile.TemporaryDirectory() as directory:
                downloader = YandexBooksDownloader()
                downloader.api.token = "secret"
                downloader.client = httpx.AsyncClient(
                    transport=transport,
                    follow_redirects=False,
                )
                api_path = Path(directory) / "book.epub"
                external_path = Path(directory) / "page.bin"
                await downloader.download_file(
                    "https://api.bookmate.yandex.net/api/v5/books/test/content/v4",
                    api_path,
                )
                await downloader.download_file(
                    "https://cdn.example.test/page.bin",
                    external_path,
                )
                self.assertEqual(seen_headers["api.bookmate.yandex.net"].get("auth-token"), "secret")
                self.assertNotIn("auth-token", seen_headers["cdn.example.test"])
                await downloader.client.aclose()

        asyncio.run(run())

    def test_sanitize_filename_rejects_parent_components(self):
        self.assertNotIn("..", sanitize_filename(".."))
        self.assertEqual(sanitize_filename("/tmp"), "tmp")
        self.assertNotIn("..", sanitize_filename("../../outside"))

    def test_format_series_position_sanitizes_text(self):
        formatted = format_series_position("../outside")
        self.assertNotIn("..", formatted)
        self.assertIn("outside", formatted)
        self.assertEqual(format_series_position(12), "12")

    def test_download_path_must_remain_inside_library(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                library = Path(directory) / "MyBooks"
                library.mkdir()
                with mock.patch("src.downloaders.base.MYBOOKS_DIR", library):
                    downloader = YandexBooksDownloader()
                    path = downloader.build_book_path(
                        "..",
                        "Book",
                        None,
                        None,
                        ext=".epub",
                        resource_uuid="test",
                    )
                    self.assertTrue(path.resolve().is_relative_to(library.resolve()))

        asyncio.run(run())

    def test_api_token_is_not_sent_after_external_redirect(self):
        async def run():
            seen_headers = {}

            def handler(request: httpx.Request) -> httpx.Response:
                host = request.url.host
                seen_headers[host] = dict(request.headers)
                if host == "api.bookmate.yandex.net":
                    return httpx.Response(
                        302,
                        headers={"location": "https://cdn.example.test/file"},
                        request=request,
                    )
                return httpx.Response(200, json={"ok": True}, request=request)

            api = YandexBooksApi()
            api.token = "secret"
            api.client = httpx.AsyncClient(
                transport=httpx.MockTransport(handler),
                follow_redirects=False,
            )
            try:
                result = await api.get("https://api.bookmate.yandex.net/api/v5/test")
                self.assertEqual(result, {"ok": True})
                self.assertEqual(
                    seen_headers["api.bookmate.yandex.net"].get("auth-token"),
                    "secret",
                )
                self.assertNotIn("auth-token", seen_headers["cdn.example.test"])
            finally:
                await api.close()

        asyncio.run(run())

    def test_forbidden_api_response_is_not_retried(self):
        async def run():
            calls = 0

            def handler(request: httpx.Request) -> httpx.Response:
                nonlocal calls
                calls += 1
                return httpx.Response(403, request=request)

            api = YandexBooksApi()
            api.token = "secret"
            api.client = httpx.AsyncClient(
                transport=httpx.MockTransport(handler),
                follow_redirects=False,
            )
            try:
                with self.assertRaises(DownloadError):
                    await api.get("https://api.bookmate.yandex.net/api/v5/test")
                self.assertEqual(calls, 1)
            finally:
                await api.close()

        asyncio.run(run())

    def test_bad_request_is_permanent_error(self):
        async def run():
            calls = 0

            def handler(request: httpx.Request) -> httpx.Response:
                nonlocal calls
                calls += 1
                return httpx.Response(400, request=request)

            api = YandexBooksApi()
            api.token = "secret"
            api.client = httpx.AsyncClient(
                transport=httpx.MockTransport(handler),
                follow_redirects=False,
            )
            try:
                with self.assertRaises(DownloadError):
                    await api.get("https://api.bookmate.yandex.net/api/v5/test")
                self.assertEqual(calls, 1)
            finally:
                await api.close()

        asyncio.run(run())

    def test_http_redirect_is_rejected(self):
        async def run():
            def handler(request: httpx.Request) -> httpx.Response:
                if request.url.host == "api.bookmate.yandex.net":
                    return httpx.Response(
                        302,
                        headers={"location": "http://api.bookmate.yandex.net/file"},
                        request=request,
                    )
                raise AssertionError("HTTP redirect should not be requested")

            api = YandexBooksApi()
            api.token = "secret"
            api.client = httpx.AsyncClient(
                transport=httpx.MockTransport(handler),
                follow_redirects=False,
            )
            try:
                with self.assertRaises(Exception):
                    await api.get("https://api.bookmate.yandex.net/api/v5/test")
            finally:
                await api.close()

        asyncio.run(run())

    def test_batch_failure_is_recorded_for_cli_status(self):
        async def run():
            items = [
                {"uuid": "1", "title": "One"},
                {"uuid": "2", "title": "Two"},
                {"uuid": "3", "title": "Three"},
            ]

            async def download_resource(resource, content_type):
                return resource["uuid"] != "2"

            with tempfile.TemporaryDirectory() as directory:
                with mock.patch("src.application.MYBOOKS_DIR", Path(directory)):
                    app = YaBooksApp()
                    app.download_resource = download_resource
                    succeeded, failed = await app._download_batch(items, "book", "books")
                    self.assertEqual(succeeded, 2)
                    self.assertEqual(failed, ["Two"])
                    self.assertTrue(app.batch_failed)

        asyncio.run(run())

    def test_empty_and_html_files_are_not_valid_archives(self):
        with tempfile.TemporaryDirectory() as directory:
            empty = Path(directory) / "empty.zip"
            empty.write_bytes(b"")
            html = Path(directory) / "html.zip"
            html.write_text("<html></html>", encoding="utf-8")
            valid = Path(directory) / "valid.zip"
            with zipfile.ZipFile(valid, "w") as archive:
                archive.writestr("Comic/Page 001.jpg", b"data")

            self.assertFalse(zipfile.is_zipfile(empty))
            self.assertFalse(zipfile.is_zipfile(html))
            self.assertTrue(zipfile.is_zipfile(valid))


if __name__ == "__main__":
    unittest.main()
