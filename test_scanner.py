"""Isolated unit tests for core.scanner."""

from pathlib import Path
import tempfile
import unittest

from core.scanner import format_size, scan_folder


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


if __name__ == "__main__":
    unittest.main()
