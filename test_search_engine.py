from datetime import datetime, timedelta
import os
from pathlib import Path
import tempfile
import unittest

from core.planner import create_organization_plan
from core.scanner import scan_folder
from core.search_engine import SearchCriteria, SearchIndex


class SearchEngineTests(unittest.TestCase):
    def test_unified_search_filters_and_sorting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Downloads"
            sub = root / "Projects"
            root.mkdir()
            sub.mkdir()

            f1 = root / "alpha_report.pdf"
            f1.write_bytes(b"a" * 1024)
            f2 = sub / "beta_photo.png"
            f2.write_bytes(b"b" * 4096)
            f3 = root / "api_token_backup.txt"
            f3.write_bytes(b"secret")

            now = datetime.now()
            old_ts = (now - timedelta(days=10)).timestamp()
            os.utime(f1, (old_ts, old_ts))

            report_root = scan_folder(str(root))
            report_sub = scan_folder(str(sub))
            plan = create_organization_plan(report_root)
            index = SearchIndex.from_scans([report_root, report_sub], plan=plan)

            self.assertEqual(len(index.records), 3)

            # Extension filter
            pdfs = index.search(SearchCriteria(extension=".pdf"))
            self.assertEqual([r.filename for r in pdfs], ["alpha_report.pdf"])

            # Size range filter
            large = index.search(SearchCriteria(min_size_bytes=2000, max_size_bytes=5000))
            self.assertEqual([r.filename for r in large], ["beta_photo.png"])

            # Folder filter
            in_proj = index.search(SearchCriteria(folder_contains="projects"))
            self.assertEqual([r.filename for r in in_proj], ["beta_photo.png"])

            # Modified date range (last 2 days excludes f1 which is 10 days old)
            recent_after = (now - timedelta(days=2)).strftime("%Y-%m-%d")
            recent = index.search(SearchCriteria(modified_after=recent_after, sort_by="name_asc"))
            self.assertEqual([r.filename for r in recent], ["api_token_backup.txt", "beta_photo.png"])

            # Protected / skipped status filter
            protected = index.search(SearchCriteria(status_filter="protected"))
            self.assertEqual([r.filename for r in protected], ["api_token_backup.txt"])
            self.assertTrue(protected[0].is_protected)

            skipped = index.search(SearchCriteria(status_filter="skipped"))
            self.assertEqual([r.filename for r in skipped], ["api_token_backup.txt"])

            ready = index.search(SearchCriteria(status_filter="ready", sort_by="size_desc"))
            self.assertEqual([r.filename for r in ready], ["alpha_report.pdf"])

    def test_preview_and_search_consistency_for_env_and_sensitive_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            root.mkdir()

            (root / ".env").write_bytes(b"KEY=1")
            (root / ".env.local").write_bytes(b"KEY=2")
            (root / ".env.production").write_bytes(b"KEY=3")
            (root / "wallet.pem").write_bytes(b"PEM")
            (root / "api_token.txt").write_bytes(b"TOK")
            (root / "normal.txt").write_bytes(b"hello")

            report = scan_folder(str(root))
            plan = create_organization_plan(report)
            index = SearchIndex.from_scan(report, plan=plan)

            self.assertEqual([m.filename for m in plan.moves], ["normal.txt"])
            self.assertEqual(len(plan.skipped), 5)

            protected = index.search(SearchCriteria(status_filter="protected", sort_by="name_asc"))
            self.assertEqual(
                [r.filename for r in protected],
                [".env", ".env.local", ".env.production", "api_token.txt", "wallet.pem"],
            )
            self.assertTrue(all(r.is_protected and r.is_skipped and r.status == "Protected" for r in protected))

            ready = index.search(SearchCriteria(status_filter="ready"))
            self.assertEqual([r.filename for r in ready], ["normal.txt"])


if __name__ == "__main__":
    unittest.main()
