import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.downloaders.audiobooks import AudiobooksDownloader
from src.downloaders.base import YandexBooksDownloader


class FFmpegMergeProgressTests(unittest.TestCase):
    def test_book_metadata_contains_page_count(self):
        downloader = YandexBooksDownloader()

        metadata = downloader.extract_metadata(
            {
                "book": {
                    "uuid": "book-1",
                    "title": "Test book",
                    "pages_count": 321,
                }
            },
            "book",
        )

        self.assertEqual(metadata["page_count"], 321)

    def test_audiobook_metadata_contains_duration_seconds(self):
        downloader = YandexBooksDownloader()

        metadata = downloader.extract_metadata(
            {
                "audiobook": {
                    "uuid": "audio-1",
                    "title": "Test audiobook",
                    "duration": {"seconds": 7321},
                }
            },
            "audiobook",
        )

        self.assertEqual(metadata["duration"], 7321.0)
        self.assertEqual(metadata["duration_seconds"], 7321.0)

    def test_missing_chapter_durations_are_probed_with_limit_of_two(self):
        async def run():
            downloader = AudiobooksDownloader(mock.Mock())
            active = 0
            maximum_active = 0

            async def probe(_path):
                del _path
                nonlocal active, maximum_active
                active += 1
                maximum_active = max(maximum_active, active)
                await asyncio.sleep(0.01)
                active -= 1
                return 42.0

            audio_files = [Path(f"chapter-{index}.m4a") for index in range(7)]
            chapters = [{"duration": 0} for _ in audio_files]
            with mock.patch.object(
                downloader,
                "_get_audio_duration",
                new=mock.AsyncMock(side_effect=probe),
            ) as duration_probe:
                durations = await downloader._resolve_chapter_durations(
                    audio_files, chapters
                )

            self.assertEqual(durations, [42.0] * len(audio_files))
            self.assertEqual(duration_probe.await_count, len(audio_files))
            self.assertLessEqual(maximum_active, 2)

        asyncio.run(run())

    def test_known_playlist_durations_skip_ffprobe(self):
        async def run():
            downloader = AudiobooksDownloader(mock.Mock())
            chapters = [{"duration": 12}, {"duration": "8.5"}]
            with mock.patch.object(
                downloader,
                "_get_audio_duration",
                new=mock.AsyncMock(side_effect=AssertionError("unexpected ffprobe")),
            ) as duration_probe:
                durations = await downloader._resolve_chapter_durations(
                    [Path("one.m4a"), Path("two.m4a")], chapters
                )

            self.assertEqual(durations, [12.0, 8.5])
            duration_probe.assert_not_awaited()

        asyncio.run(run())

    def test_ffprobe_parallelism_uses_configured_limit(self):
        async def run():
            downloader = AudiobooksDownloader(mock.Mock())
            active = 0
            maximum_active = 0

            async def probe(_path):
                del _path
                nonlocal active, maximum_active
                active += 1
                maximum_active = max(maximum_active, active)
                await asyncio.sleep(0.02)
                active -= 1
                return 10.0

            with (
                mock.patch(
                    "src.downloaders.audiobooks.MAX_CONCURRENT_FFPROBES", 3
                ),
                mock.patch.object(
                    downloader,
                    "_get_audio_duration",
                    new=mock.AsyncMock(side_effect=probe),
                ),
            ):
                durations = await downloader._resolve_chapter_durations(
                    [Path(f"chapter-{index}.m4a") for index in range(6)],
                    [{"duration": 0} for _ in range(6)],
                )

            self.assertEqual(durations, [10.0] * 6)
            self.assertEqual(maximum_active, 3)

        asyncio.run(run())

    def test_merge_heartbeat_reports_ffmpeg_time_and_output_size(self):
        async def run():
            downloader = AudiobooksDownloader(mock.Mock())
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "output.m4b"
                output.write_bytes(b"audio-data")
                with (
                    mock.patch("src.downloaders.audiobooks.console.print"),
                    mock.patch("src.downloaders.audiobooks.emit") as emit,
                ):
                    await downloader._report_merge_heartbeat(
                        {"out_time": "00:00:50.000000"},
                        output,
                        total_duration=100,
                        elapsed=15,
                        chapter_count=4,
                    )

            event_args, event = emit.call_args
            self.assertEqual(event_args, ("merge_progress",))
            self.assertEqual(event["phase"], "muxing")
            self.assertEqual(event["percent"], 50.0)
            self.assertEqual(event["output_size_bytes"], len(b"audio-data"))
            self.assertEqual(event["chapters"], 4)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
