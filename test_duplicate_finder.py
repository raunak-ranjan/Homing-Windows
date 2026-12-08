"""Isolated tests for core.duplicate_finder using temporary directories."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.duplicate_finder import (
    find_duplicates,
    revalidate_duplicate_group,
)


class TestDuplicateFinder(unittest.TestCase):
    """Test suite for read-only SHA-256 duplicate detection."""

    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self._temp_dir.name) / "workspace"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._temp_dir.cleanup()

    def _make_file(self, rel_path: str, content: bytes) -> Path:
        target = self.root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target

    def test_01_identical_files_and_potential_savings_without_double_counting(self) -> None:
        payload = b"duplicate-binary-payload-" * 20
        f1 = self._make_file("a.pdf", payload)
        f2 = self._make_file("sub/b.pdf", payload)
        f3 = self._make_file("sub/deep/a.pdf", payload)
        unique = self._make_file("unique.txt", b"unique-content")

        report = find_duplicates(str(self.root))
        self.assertFalse(report.cancelled)
        self.assertEqual(report.total_files_examined, 4)
        self.assertEqual(len(report.duplicate_groups), 1)

        group = report.duplicate_groups[0]
        self.assertEqual(group.file_count, 3)
        self.assertEqual(group.extra_copies, 2)
        self.assertEqual(group.potential_savings, len(payload) * 2)
        self.assertEqual(report.duplicate_files_count, 3)
        self.assertEqual(report.extra_copies_count, 2)
        self.assertEqual(report.potential_savings, len(payload) * 2)

        # Read-only: all original files remain untouched
        self.assertTrue(f1.is_file() and f2.is_file() and f3.is_file() and unique.is_file())

    def test_02_same_size_different_content_not_marked_duplicate(self) -> None:
        self._make_file("file_one.bin", b"AAAA1111")
        self._make_file("file_two.bin", b"BBBB2222")
        self._make_file("sub/file_one.bin", b"CCCC3333")

        report = find_duplicates(str(self.root))
        self.assertEqual(report.total_files_examined, 3)
        self.assertEqual(report.duplicate_groups, [])
        self.assertEqual(report.potential_savings, 0)

    def test_03_large_multi_chunk_streaming_and_hash_cache(self) -> None:
        big_payload = b"X" * (2 * 1024 * 1024 + 123)
        self._make_file("big1.bin", big_payload)
        self._make_file("big2.bin", big_payload)

        progress_events = []
        report1 = find_duplicates(
            str(self.root),
            progress_callback=lambda c, t, m: progress_events.append((c, t, m)),
        )
        self.assertEqual(len(report1.duplicate_groups), 1)
        self.assertTrue(len(progress_events) >= 2)
        self.assertEqual(len(report1.hash_cache), 2)

        # Second scan reuses hash_cache without re-hashing unchanged files
        with patch("core.duplicate_finder._hash_file_streaming") as mock_hash:
            report2 = find_duplicates(
                str(self.root), hash_cache=report1.hash_cache
            )
            mock_hash.assert_not_called()
        self.assertEqual(len(report2.duplicate_groups), 1)

        # Modifying one file invalidates cache for that file
        (self.root / "big2.bin").write_bytes(b"Y" * (2 * 1024 * 1024 + 123))
        report3 = find_duplicates(str(self.root), hash_cache=report1.hash_cache)
        self.assertEqual(report3.duplicate_groups, [])

    def test_04_excludes_protected_files_and_symlinks_or_reparse(self) -> None:
        secret = b"SECRET_KEY_VALUE"
        self._make_file(".env", secret)
        self._make_file("copy/.env", secret)
        self._make_file("id_rsa_backup.txt", secret)
        self._make_file("copy/id_rsa_backup.txt", secret)

        reparse_target = self._make_file("real.txt", b"normal-dup-data")
        reparse_dup = self._make_file("link_like.txt", b"normal-dup-data")

        def fake_reparse(path: Path) -> bool:
            return path == reparse_dup

        with patch("core.duplicate_finder._is_symlink_or_reparse_point", side_effect=fake_reparse):
            report = find_duplicates(str(self.root))

        self.assertEqual(report.skipped_protected, 4)
        self.assertEqual(report.duplicate_groups, [])
        self.assertTrue((self.root / ".env").is_file() and (self.root / "copy" / ".env").is_file())
        self.assertTrue(reparse_target.is_file() and reparse_dup.is_file())

    def test_05_handles_unreadable_file_and_changing_file(self) -> None:
        self._make_file("good1.txt", b"same-data")
        self._make_file("good2.txt", b"same-data")
        bad = self._make_file("locked.txt", b"same-data")

        orig_open = Path.open

        def flaky_open(self_path: Path, *args, **kwargs):
            if self_path == bad:
                raise PermissionError("Access denied")
            return orig_open(self_path, *args, **kwargs)

        with patch.object(Path, "open", flaky_open):
            report = find_duplicates(str(self.root))

        self.assertEqual(len(report.duplicate_groups), 1)
        self.assertEqual(report.duplicate_groups[0].file_count, 2)
        self.assertTrue(any("locked.txt" in err for err in report.errors))

    def test_06_cancellation_and_revalidation(self) -> None:
        payload = b"cancel-test-payload"
        f1 = self._make_file("c1.txt", payload)
        f2 = self._make_file("c2.txt", payload)

        calls = 0

        def cancel_after_one() -> bool:
            nonlocal calls
            calls += 1
            return calls > 3

        cancelled_report = find_duplicates(
            str(self.root), cancel_check=cancel_after_one
        )
        self.assertTrue(cancelled_report.cancelled)

        # Full scan + revalidation after mutating one copy
        full_report = find_duplicates(str(self.root))
        self.assertEqual(len(full_report.duplicate_groups), 1)
        f2.write_bytes(b"changed-later")
        verified = revalidate_duplicate_group(full_report.duplicate_groups[0])
        self.assertEqual([Path(v.path) for v in verified], [f1.resolve()])


if __name__ == "__main__":
    unittest.main()
