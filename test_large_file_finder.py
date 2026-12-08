"""Isolated tests for core.large_file_finder using temporary directories."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.large_file_finder import (
    SIZE_PRESETS_BYTES,
    filter_large_files,
    find_large_files,
)


class TestLargeFileFinder(unittest.TestCase):
    """Test suite for read-only large file scanning and filtering."""

    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self._temp_dir.name) / "workspace"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._temp_dir.cleanup()

    def _make_file(self, rel_path: str, size_bytes: int) -> Path:
        target = self.root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"A" * size_bytes)
        return target

    def test_01_finds_and_sorts_large_files_by_size(self) -> None:
        self._make_file("tiny.txt", 100)
        self._make_file("medium.pdf", 2048)
        self._make_file("sub/big_video.mp4", 8192)
        self._make_file("archive.zip", 4096)

        report = find_large_files(str(self.root), min_size_bytes=2048)
        self.assertFalse(report.cancelled)
        self.assertEqual(report.total_files_scanned, 4)
        self.assertEqual(report.total_scanned_size, 100 + 2048 + 8192 + 4096)
        self.assertEqual(report.total_large_size, 2048 + 8192 + 4096)
        self.assertEqual(
            [f.name for f in report.files],
            ["big_video.mp4", "archive.zip", "medium.pdf"],
        )
        self.assertIn("100 MB", " ".join(SIZE_PRESETS_BYTES.keys()))

    def test_02_filtering_by_size_category_and_search(self) -> None:
        self._make_file("report_big.pdf", 3000)
        self._make_file("movie.mp4", 9000)
        self._make_file("photo.png", 5000)

        report = find_large_files(str(self.root), min_size_bytes=1000)

        only_videos = filter_large_files(
            report.files, min_size_bytes=4000, category="Videos"
        )
        self.assertEqual([f.name for f in only_videos], ["movie.mp4"])

        search_res = filter_large_files(
            report.files, query="report", sort_by="name_asc"
        )
        self.assertEqual([f.name for f in search_res], ["report_big.pdf"])

        asc_res = filter_large_files(report.files, sort_by="size_asc")
        self.assertEqual(
            [f.name for f in asc_res],
            ["report_big.pdf", "photo.png", "movie.mp4"],
        )

    def test_03_handles_inaccessible_files_and_symlinks(self) -> None:
        self._make_file("ok.bin", 4096)
        bad = self._make_file("inaccessible.bin", 4096)
        sym = self._make_file("symlink_like.bin", 4096)

        orig_stat = Path.stat

        def flaky_stat(self_path: Path, *args, **kwargs):
            if self_path == bad:
                raise PermissionError("Access denied")
            return orig_stat(self_path, *args, **kwargs)

        def fake_reparse(path: Path) -> bool:
            return path == sym

        with (
            patch.object(Path, "stat", flaky_stat),
            patch("core.large_file_finder._is_symlink_or_reparse_point", side_effect=fake_reparse),
        ):
            report = find_large_files(str(self.root), min_size_bytes=1024)

        self.assertEqual([f.name for f in report.files], ["ok.bin"])
        self.assertTrue(any("inaccessible.bin" in err for err in report.errors))

    def test_04_cancellation_and_progress(self) -> None:
        for i in range(30):
            self._make_file(f"file_{i}.bin", 2048)

        progress_calls = []
        checks = 0

        def cancel_soon() -> bool:
            nonlocal checks
            checks += 1
            return checks > 10

        report = find_large_files(
            str(self.root),
            min_size_bytes=1024,
            progress_callback=lambda c, t, m: progress_calls.append((c, t, m)),
            cancel_check=cancel_soon,
        )
        self.assertTrue(report.cancelled)
        self.assertLess(report.total_files_scanned, 30)


if __name__ == "__main__":
    unittest.main()
