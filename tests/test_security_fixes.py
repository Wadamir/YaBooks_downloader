import asyncio
import os
import sqlite3
import tempfile
import zipfile
import unittest
from collections import OrderedDict
from contextlib import closing
from types import SimpleNamespace
from unittest import mock
from pathlib import Path

import httpx
from pydantic import ValidationError
from fastapi.responses import FileResponse

from src.transport.yandex_books_api import YandexBooksApi
from src.downloaders.base import YandexBooksDownloader
from src.errors import AuthenticationError, DownloadError
from src.application import YaBooksApp
from src.utils.utils import format_series_position, sanitize_filename
from src.utils.auth import extract_token, save_token_to_env
from src.auth import get_auth_token_async
from server import (
    download_library_file,
    get_library_download_link,
    resolve_language,
    restore_tasks,
    stop_process,
)
from src.db.task_store import TaskStore
from src.utils.retention import cleanup_expired_files
from src.storage.backends import upload_completed_file
from src.db.library_registry import LibraryRegistry
from src.config import validate_storage_config


class SecurityFixTests(unittest.TestCase):
    def test_s3_configuration_requires_bucket_and_credentials(self):
        with (
            mock.patch("src.config.STORAGE_BACKEND", "s3"),
            mock.patch("src.config.S3_ENDPOINT_URL", "https://s3.test"),
            mock.patch("src.config.S3_BUCKET", ""),
            mock.patch("src.config.S3_ACCESS_KEY", ""),
            mock.patch("src.config.S3_SECRET_KEY", ""),
        ):
            with self.assertRaisesRegex(ValueError, "YABOOK_S3_BUCKET"):
                validate_storage_config()

    def test_s3_upload_returns_presigned_download_link(self):
        with tempfile.TemporaryDirectory() as directory:
            library = Path(directory) / "MyBooks"
            book = library / "Author" / "Book.epub"
            book.parent.mkdir(parents=True)
            book.write_bytes(b"epub")
            client = mock.Mock()
            client.generate_presigned_url.return_value = "https://s3.test/signed"
            with (
                mock.patch("src.storage.backends.MYBOOKS_DIR", library),
                mock.patch("src.storage.backends.S3_BUCKET", "books-bucket"),
                mock.patch("src.storage.backends.S3_PREFIX", "library"),
                mock.patch("src.storage.backends.S3_PRESIGNED_URL_TTL", 3600),
                mock.patch("src.storage.backends.PUBLIC_SERVER", "https://books.test"),
                mock.patch("src.storage.backends.TASK_DB_PATH", Path(directory) / "tasks.sqlite3"),
                mock.patch("src.storage.backends.validate_storage_config"),
                mock.patch("src.storage.backends.create_s3_client", return_value=client),
            ):
                result = upload_completed_file(
                    book,
                    title="Book",
                    author="Author",
                    resource_uuid="book-1",
                    content_type="book",
                )

            client.upload_file.assert_called_once_with(
                str(book.resolve()),
                "books-bucket",
                "library/Author/Book.epub",
                ExtraArgs={"ContentType": "application/epub+zip"},
            )
            client.generate_presigned_url.assert_called_once_with(
                "get_object",
                Params={
                    "Bucket": "books-bucket",
                    "Key": "library/Author/Book.epub",
                },
                ExpiresIn=3600,
                HttpMethod="GET",
            )
            self.assertEqual(
                result["download_url"],
                "https://s3.test/signed",
            )
            self.assertEqual(result["url_expires_in"], 3600)
            self.assertEqual(result["title"], "Book")
            self.assertEqual(result["format"], "epub")
            self.assertEqual(result["storage_backend"], "s3")
            self.assertIsNone(result["file_path"])

    def test_s3_library_registry_persists_and_lists_objects(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                registry = LibraryRegistry(Path(directory) / "library.sqlite3")
                await registry.initialize()
                registry.register_sync({
                    "object_id": "object-1",
                    "storage_backend": "s3",
                    "object_key": "books/Author/Book.epub",
                    "file_path": None,
                    "title": "Book",
                    "author": "Author",
                    "resource_uuid": "book-1",
                    "content_type": "book",
                    "format": "epub",
                    "size_bytes": 4,
                    "uploaded_at": "2026-01-01T00:00:00+00:00",
                })
                # A new registry instance models an API process after restart.
                restarted_registry = LibraryRegistry(registry.database_path)
                listing = await restarted_registry.list_items(limit=50, offset=0)
                item = await restarted_registry.get_item("object-1")
                self.assertEqual(listing["total"], 1)
                self.assertEqual(listing["items"][0]["object_key"], "books/Author/Book.epub")
                self.assertIsNotNone(item)
                assert item is not None
                self.assertEqual(item["title"], "Book")
            self.assertEqual(item["storage_backend"], "s3")

        asyncio.run(run())

    def test_library_registry_migrates_existing_s3_catalog(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                database_path = Path(directory) / "tasks.sqlite3"
                with closing(sqlite3.connect(database_path)) as connection:
                    connection.execute(
                        """CREATE TABLE s3_library (
                               object_id TEXT PRIMARY KEY,
                               object_key TEXT NOT NULL UNIQUE,
                               title TEXT NOT NULL,
                               author TEXT,
                               resource_uuid TEXT,
                               content_type TEXT,
                               size_bytes INTEGER NOT NULL,
                               uploaded_at TEXT NOT NULL
                           )"""
                    )
                    connection.execute(
                        """INSERT INTO s3_library VALUES
                           ('old-1', 'books/Old.epub', 'Old', 'Author', 'uuid',
                            'book', 10, '2026-01-01T00:00:00+00:00')"""
                    )
                    connection.commit()

                registry = LibraryRegistry(database_path)
                await registry.initialize()
                item = await registry.get_item("old-1")
                self.assertIsNotNone(item)
                assert item is not None
                self.assertEqual(item["storage_backend"], "s3")
                self.assertEqual(item["object_key"], "books/Old.epub")
                self.assertIsNone(item["format"])

        asyncio.run(run())

    def test_s3_library_link_endpoint_returns_presigned_url(self):
        async def run():
            item = {
                "object_id": "object-1",
                "storage_backend": "s3",
                "object_key": "books/Book.epub",
            }
            registry = mock.AsyncMock()
            registry.get_item.return_value = item
            request = mock.Mock()
            request.app.state = SimpleNamespace(library_registry=registry)
            with (
                mock.patch(
                    "src.storage.backends.create_s3_download_url",
                    side_effect=["https://s3.test/signed-1", "https://s3.test/signed-2"],
                ),
            ):
                first = await get_library_download_link("object-1", request)
                second = await get_library_download_link("object-1", request)

            self.assertEqual(
                first["download_url"], "https://s3.test/signed-1"
            )
            self.assertEqual(
                second["download_url"], "https://s3.test/signed-2"
            )
            self.assertEqual(first["url_expires_in"], 86400)

        asyncio.run(run())

    def test_s3_download_endpoint_redirects_to_presigned_url(self):
        async def run():
            item = {
                "object_id": "object-1",
                "storage_backend": "s3",
                "object_key": "books/Book.epub",
            }
            registry = mock.AsyncMock()
            registry.get_item.return_value = item
            request = mock.Mock()
            request.app.state = SimpleNamespace(library_registry=registry)
            with mock.patch(
                "src.storage.backends.create_s3_download_url",
                return_value="https://s3.test/signed",
            ) as create_url:
                response = await download_library_file("object-1", request)

            create_url.assert_called_once_with("books/Book.epub")
            self.assertEqual(response.status_code, 307)
            self.assertEqual(response.headers["location"], "https://s3.test/signed")

        asyncio.run(run())

    def test_local_files_are_indexed_and_have_a_stable_library_download_url(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "MyBooks"
                book = root / "Author" / "Local Book.epub"
                book.parent.mkdir(parents=True)
                book.write_bytes(b"epub")
                registry = LibraryRegistry(Path(directory) / "tasks.sqlite3")
                await registry.initialize()
                await registry.index_local_files(root)
                listing = await registry.list_items(limit=50, offset=0)
                item = listing["items"][0]
                request = mock.Mock()
                request.app.state = SimpleNamespace(library_registry=registry)
                request.url_for.return_value = (
                    "http://localhost:8000/library/" + item["object_id"] + "/download"
                )

                with (
                    mock.patch("src.http_api.routes.library.MYBOOKS_DIR", root),
                ):
                    result = await get_library_download_link(item["object_id"], request)
                    response = await download_library_file(item["object_id"], request)

                self.assertEqual(listing["total"], 1)
                self.assertEqual(item["storage_backend"], "local")
                self.assertEqual(item["title"], "Local Book")
                self.assertEqual(result["download_url"], request.url_for.return_value)
                self.assertIsNone(result["url_expires_in"])
                self.assertIsInstance(response, FileResponse)
                self.assertIsInstance(response, FileResponse)
                assert isinstance(response, FileResponse)
                self.assertEqual(Path(response.path), book.resolve())

        asyncio.run(run())

    def test_retention_deletes_only_files_older_than_configured_days(self):
        with tempfile.TemporaryDirectory() as directory:
            library = Path(directory) / "MyBooks"
            library.mkdir()
            old_file = library / "old.epub"
            recent_file = library / "recent.epub"
            old_file.write_text("old", encoding="utf-8")
            recent_file.write_text("recent", encoding="utf-8")
            now = 2_000_000_000
            os.utime(old_file, (now - 2 * 86400, now - 2 * 86400))
            os.utime(recent_file, (now - 3600, now - 3600))

            deleted = cleanup_expired_files(library, 1, now=now)

            self.assertEqual(deleted, 1)
            self.assertFalse(old_file.exists())
            self.assertTrue(recent_file.exists())

    def test_retention_zero_disables_deletion(self):
        with tempfile.TemporaryDirectory() as directory:
            library = Path(directory)
            old_file = library / "old.epub"
            old_file.write_text("old", encoding="utf-8")
            now = 2_000_000_000
            os.utime(old_file, (now - 100 * 86400, now - 100 * 86400))

            self.assertEqual(cleanup_expired_files(library, 0, now=now), 0)
            self.assertTrue(old_file.exists())

    def test_task_store_persists_task_and_events(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                database = Path(directory) / "state" / "tasks.sqlite3"
                store = TaskStore(database)
                await store.initialize()
                task = {
                    "task_id": "task-1",
                    "url": "https://books.yandex.ru/books/UUID",
                    "lang": "en",
                    "status": "queued",
                    "events": [],
                    "result": None,
                    "error": None,
                }
                await store.save_task(task)
                event = {"event": "progress", "stage": "reading_info"}
                await store.add_event(task["task_id"], event)
                restored = await TaskStore(database).load_tasks()
                self.assertEqual(len(restored), 1)
                self.assertEqual(restored[0]["status"], "queued")
                self.assertEqual(restored[0]["events"], [event])

        asyncio.run(run())

    def test_startup_requeues_queued_and_marks_running_as_interrupted(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                store = TaskStore(Path(directory) / "tasks.sqlite3")
                await store.initialize()
                for task_id, status in (("queued", "queued"), ("running", "running")):
                    await store.save_task({
                        "task_id": task_id,
                        "url": "https://books.yandex.ru/books/UUID",
                        "lang": "en",
                        "status": status,
                        "events": [],
                        "result": None,
                        "error": None,
                    })

                restored = OrderedDict()
                queue = asyncio.Queue()
                await restore_tasks(store, restored, queue)

                self.assertEqual(await queue.get(), "queued")
                self.assertEqual(restored["queued"]["status"], "queued")
                self.assertEqual(restored["running"]["status"], "failed")
                self.assertEqual(restored["running"]["events"][0]["error_code"], "interrupted")

        asyncio.run(run())

    def test_language_falls_back_to_supported_config_or_english(self):
        self.assertEqual(resolve_language("ru", "en"), "ru")
        self.assertEqual(resolve_language("invalid", "ru"), "ru")
        self.assertEqual(resolve_language("invalid", "unsupported"), "en")
        self.assertEqual(resolve_language(None, "EN"), "en")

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
                del content_type
                return resource["uuid"] != "2"

            with tempfile.TemporaryDirectory() as directory:
                with mock.patch("src.application.MYBOOKS_DIR", Path(directory)):
                    app = YaBooksApp()
                    app.download_resource = download_resource
                    app.collections.download_resource = download_resource
                    succeeded, failed = await app.collections.download_batch(
                        items, "book", "books"
                    )
                    self.assertEqual(succeeded, 2)
                    self.assertEqual(failed, ["Two"])
                    self.assertTrue(app.collections.batch_failed)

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
