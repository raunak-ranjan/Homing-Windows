"""Isolated unit tests for core.planner."""

from pathlib import Path
import tempfile
import unittest

from core.planner import create_organization_plan, is_sensitive_file
from core.scanner import scan_folder


class TestPlanner(unittest.TestCase):
    """Verify organization planning in isolated temporary directories."""

    def test_plan_assigns_categories_skips_sensitive_and_handles_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir()

            (workspace / "invoice.pdf").write_bytes(b"new-pdf")
            (workspace / "avatar.png").write_bytes(b"png-bytes")
            (workspace / "song.aac").write_bytes(b"aac-bytes")
            (workspace / "unknown.dat").write_bytes(b"bin-bytes")
            (workspace / "normal.txt").write_bytes(b"plain-text")
            (workspace / ".env").write_bytes(b"SECRET=1")
            (workspace / ".env.local").write_bytes(b"LOCAL=1")
            (workspace / ".env.production").write_bytes(b"PROD=1")
            (workspace / "my_recovery code.txt").write_bytes(b"code")
            (workspace / "cert.pem").write_bytes(b"key")

            docs_dir = workspace / "Documents"
            docs_dir.mkdir()
            existing = docs_dir / "invoice.pdf"
            existing.write_bytes(b"existing-pdf")

            report = scan_folder(str(workspace))
            self.assertTrue(Path(report.folder).is_relative_to(Path(tmp).resolve()))

            plan = create_organization_plan(report)

            self.assertEqual(plan.total_files, 5)
            self.assertEqual(len(plan.skipped), 5)
            self.assertEqual(
                plan.category_counts,
                {
                    "Documents": 2,
                    "Images": 1,
                    "Audio": 1,
                    "Others": 1,
                },
            )

            by_name = {move.filename: move for move in plan.moves}
            self.assertEqual(
                set(by_name.keys()),
                {"invoice.pdf", "avatar.png", "song.aac", "unknown.dat", "normal.txt"},
            )
            self.assertTrue(by_name["invoice.pdf"].destination.endswith("invoice (1).pdf"))
            self.assertEqual(by_name["avatar.png"].category, "Images")
            self.assertEqual(by_name["song.aac"].category, "Audio")
            self.assertEqual(by_name["unknown.dat"].category, "Others")
            for move in plan.moves:
                self.assertEqual(move.status, "Ready for review")

            # Planning must be strictly non-destructive
            self.assertTrue((workspace / "invoice.pdf").is_file())
            self.assertEqual(existing.read_bytes(), b"existing-pdf")
            self.assertFalse((workspace / "Images").exists())

    def test_is_sensitive_file_detection(self) -> None:
        self.assertTrue(is_sensitive_file(Path(".env")))
        self.assertTrue(is_sensitive_file(Path(".env.local")))
        self.assertTrue(is_sensitive_file(Path(".env.production")))
        self.assertTrue(is_sensitive_file(Path("secrets.env")))
        self.assertTrue(is_sensitive_file(Path("wallet.pem")))
        self.assertTrue(is_sensitive_file(Path("private.key")))
        self.assertTrue(is_sensitive_file(Path("service_api_token.json")))
        self.assertTrue(is_sensitive_file(Path("my_password.txt")))
        self.assertTrue(is_sensitive_file(Path("id_rsa")))
        self.assertFalse(is_sensitive_file(Path("semester_notes.pdf")))
        self.assertFalse(is_sensitive_file(Path("normal.txt")))


if __name__ == "__main__":
    unittest.main()
