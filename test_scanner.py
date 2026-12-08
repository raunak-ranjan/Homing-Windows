"""Isolated unit tests for core.scanner."""

import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from core.planner import create_organization_plan
from core.scanner import _is_symlink_or_reparse_point, format_size, scan_folder


class TestScanner(unittest.TestCase):
    """Verify folder scanning without accessing real user directories."""

    def test_scan_folder_categorizes_and_skips_subdirectories_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir()

            samples = {
                "photo.jpg": b"jpg",
                "clip.mp4": b"mp4",
                "song.mp3": b"mp3",
                "report.pdf": b"pdf",
                "bundle.zip": b"zip",
                "setup.exe": b"exe",
                "script.py": b"py",
                "notes.xyz": b"xyz",
            }
            for name, payload in samples.items():
                (workspace / name).write_bytes(payload)

            nested = workspace / "Subfolder"
            nested.mkdir()
            (nested / "nested.txt").write_bytes(b"ignore-me")

            symlink_path = workspace / "alias.txt"
            try:
                symlink_path.symlink_to(workspace / "report.pdf")
            except OSError:
                pass

            report = scan_folder(str(workspace))

            self.assertEqual(Path(report.folder), workspace.resolve())
            self.assertTrue(Path(report.folder).is_relative_to(Path(tmp).resolve()))
            self.assertEqual(report.total_files, len(samples))
            self.assertEqual(report.total_size, sum(len(v) for v in samples.values()))
            self.assertEqual(report.errors, [])
            self.assertEqual(
                report.categories,
                {
                    "Images": 1,
                    "Videos": 1,
                    "Audio": 1,
                    "Documents": 1,
                    "Archives": 1,
                    "Installers": 1,
                    "Code": 1,
                    "Others": 1,
                },
            )
            names = [f.name for f in report.files]
            self.assertEqual(names, sorted(samples.keys(), key=str.lower))
            self.assertNotIn("nested.txt", names)
            self.assertNotIn("alias.txt", names)

    def test_scan_folder_rejects_missing_or_non_directory_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist"
            with self.assertRaises(FileNotFoundError):
                scan_folder(str(missing))

            regular_file = Path(tmp) / "file.txt"
            regular_file.write_bytes(b"data")
            with self.assertRaises(NotADirectoryError):
                scan_folder(str(regular_file))

    def test_format_size_units(self) -> None:
        self.assertEqual(format_size(0), "0.00 B")
        self.assertEqual(format_size(512), "512.00 B")
        self.assertEqual(format_size(1024), "1.00 KB")
        self.assertEqual(format_size(1024 * 1024), "1.00 MB")

    def test_scan_folder_excludes_symlinks_and_windows_reparse_points(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir()
            normal = workspace / "normal.txt"
            normal.write_bytes(b"ok")
            reparse_file = workspace / "cloud_placeholder.txt"
            reparse_file.write_bytes(b"reparse")
            symlink_mock_file = workspace / "symlink_mock.txt"
            symlink_mock_file.write_bytes(b"sym")

            if os.name == "nt":
                target_dir = Path(tmp) / "junction_target"
                target_dir.mkdir()
                (target_dir / "inside.txt").write_bytes(b"target")
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(workspace / "JunctionDir"), str(target_dir)],
                    capture_output=True,
                    text=True,
                )

            reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
            orig_lstat = os.lstat

            class _FakeReparseStat:
                st_file_attributes = reparse_flag

            def fake_lstat(path, *args, **kwargs):
                if Path(path).name == "cloud_placeholder.txt":
                    return _FakeReparseStat()
                return orig_lstat(path, *args, **kwargs)

            orig_is_symlink = Path.is_symlink

            def fake_is_symlink(self_path: Path) -> bool:
                if self_path.name == "symlink_mock.txt":
                    return True
                return orig_is_symlink(self_path)

            with (
                patch("core.scanner.stat.FILE_ATTRIBUTE_REPARSE_POINT", reparse_flag, create=True),
                patch("core.scanner.os.lstat", side_effect=fake_lstat),
                patch.object(Path, "is_symlink", fake_is_symlink),
            ):
                self.assertTrue(_is_symlink_or_reparse_point(reparse_file))
                self.assertTrue(_is_symlink_or_reparse_point(symlink_mock_file))
                self.assertFalse(_is_symlink_or_reparse_point(normal))

                report = scan_folder(str(workspace))
                plan = create_organization_plan(report)

            self.assertEqual([f.name for f in report.files], ["normal.txt"])
            self.assertEqual([m.filename for m in plan.moves], ["normal.txt"])
            self.assertEqual(report.total_files, 1)


if __name__ == "__main__":
    unittest.main()
