import asyncio
import tempfile
import zipfile
import unittest
from unittest import mock
from pathlib import Path

import httpx

from src.api import YandexBooksApi
from src.downloaders.base import YandexBooksDownloader
from src.errors import DownloadError
from src.application import YaBooksApp
from src.utils.utils import format_series_position, sanitize_filename


class SecurityFixTests(unittest.TestCase):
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
