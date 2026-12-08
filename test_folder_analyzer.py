"""Isolated tests for core.folder_analyzer using temporary directories."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.folder_analyzer import analyze_empty_folders


class TestFolderAnalyzer(unittest.TestCase):
    """Test suite for read-only empty folder detection."""

    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self._temp_dir.name) / "workspace"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._temp_dir.cleanup()

    def test_01_detects_empty_and_deeply_nested_empty_folders(self) -> None:
        (self.root / "empty_one").mkdir()
        (self.root / "nested_parent" / "child_a" / "grandchild").mkdir(parents=True)
        (self.root / "non_empty").mkdir()
        (self.root / "non_empty" / "keep.txt").write_bytes(b"data")

        report = analyze_empty_folders(str(self.root))
        self.assertFalse(report.cancelled)
        self.assertEqual(report.completely_empty_count, 2)  # empty_one, grandchild
        self.assertEqual(report.nested_empty_count, 2)  # nested_parent, child_a

        paths_by_name = {e.name: e for e in report.empty_folders}
        self.assertIn("empty_one", paths_by_name)
        self.assertIn("grandchild", paths_by_name)
        self.assertIn("child_a", paths_by_name)
        self.assertIn("nested_parent", paths_by_name)
        self.assertNotIn("non_empty", paths_by_name)

        self.assertEqual(paths_by_name["empty_one"].depth, 1)
        self.assertEqual(paths_by_name["grandchild"].depth, 3)
        self.assertEqual(
            paths_by_name["nested_parent"].kind, "Contains only empty subfolders"
        )

        # Read-only: all folders remain intact on disk
        self.assertTrue((self.root / "empty_one").is_dir())
        self.assertTrue((self.root / "nested_parent" / "child_a" / "grandchild").is_dir())

    def test_02_inaccessible_folder_never_classified_as_empty(self) -> None:
        locked_parent = self.root / "locked_parent"
        locked_child = locked_parent / "secret_dir"
        locked_child.mkdir(parents=True)

        orig_iterdir = Path.iterdir

        def flaky_iterdir(self_path: Path):
            if self_path == locked_child:
                raise PermissionError("Access denied")
            return orig_iterdir(self_path)

        with patch.object(Path, "iterdir", flaky_iterdir):
            report = analyze_empty_folders(str(self.root))

        self.assertEqual(report.empty_folders, [])
        self.assertTrue(any("secret_dir" in err for err in report.errors))

    def test_03_excludes_symlinks_reparse_points_and_protected_dirs(self) -> None:
        (self.root / "database").mkdir()  # system/protected-like or custom test
        reparse_dir = self.root / "junction_dir"
        reparse_dir.mkdir()
        sys_dir = self.root / "AppData"
        sys_dir.mkdir()
        real_empty = self.root / "truly_empty"
        real_empty.mkdir()

        def fake_reparse(path: Path) -> bool:
            return path == reparse_dir

        with patch(
            "core.folder_analyzer._is_symlink_or_reparse_point",
            side_effect=fake_reparse,
        ):
            report = analyze_empty_folders(str(self.root))

        names = {e.name for e in report.empty_folders}
        self.assertIn("truly_empty", names)
        self.assertNotIn("junction_dir", names)
        self.assertNotIn("AppData", names)

    def test_04_cancellation(self) -> None:
        for i in range(15):
            (self.root / f"dir_{i}").mkdir()

        checks = 0

        def cancel_quickly() -> bool:
            nonlocal checks
            checks += 1
            return checks > 4

        report = analyze_empty_folders(str(self.root), cancel_check=cancel_quickly)
        self.assertTrue(report.cancelled)


if __name__ == "__main__":
    unittest.main()
