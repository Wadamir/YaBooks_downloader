import asyncio
import json
import unittest

from src.context import DownloadContext
from src.pipeline.engine import DownloadEngine
from src.errors import ChapterDownloadFailed, DownloadError, NetworkError


class DownloadEngineTests(unittest.TestCase):
    def setUp(self):
        self.context = DownloadContext(
            resource={"uuid": "test"},
            content_type="audiobook",
        )

    def test_retries_network_chapter_failure(self):
        async def run():
            calls = 0

            async def operation(context):
                nonlocal calls
                calls += 1
                raise ChapterDownloadFailed(
                    [{"chapter": "Chapter 1", "total": 1}],
                    NetworkError("connection lost"),
                )

            engine = DownloadEngine(
                max_concurrent_downloads=1,
                retry_attempts=3,
                retry_delay=0,
            )
            with self.assertRaises(ChapterDownloadFailed):
                await engine.download(self.context, operation)
            self.assertEqual(calls, 3)

        asyncio.run(run())

    def test_stops_after_permanent_chapter_failure(self):
        async def run():
            calls = 0

            async def operation(context):
                nonlocal calls
                calls += 1
                raise ChapterDownloadFailed(
                    [{"chapter": "Chapter 1", "total": 1}],
                    DownloadError("invalid chapter"),
                )

            engine = DownloadEngine(
                max_concurrent_downloads=1,
                retry_attempts=3,
                retry_delay=0,
            )
            with self.assertRaises(ChapterDownloadFailed):
                await engine.download(self.context, operation)
            self.assertEqual(calls, 1)

        asyncio.run(run())

    def test_does_not_retry_unexpected_exception(self):
        async def run():
            calls = 0

            async def operation(context):
                nonlocal calls
                calls += 1
                raise ValueError("unexpected data shape")

            engine = DownloadEngine(
                max_concurrent_downloads=1,
                retry_attempts=3,
                retry_delay=0,
            )
            with self.assertRaisesRegex(ValueError, "unexpected data shape"):
                await engine.download(self.context, operation)
            self.assertEqual(calls, 1)

        asyncio.run(run())

    def test_chapter_failure_contains_only_serializable_fields(self):
        cause = NetworkError("connection lost")
        failed_chapters = [{
            "chapter": {"number": 1, "title": "Chapter 1"},
            "number": 1,
            "title": "Chapter 1",
            "error": str(cause),
            "exception": cause,
            "total": 1,
        }]

        error = ChapterDownloadFailed(failed_chapters, cause)

        self.assertNotIn("exception", error.failed_chapters[0])
        json.dumps(error.failed_chapters)


if __name__ == "__main__":
    unittest.main()
