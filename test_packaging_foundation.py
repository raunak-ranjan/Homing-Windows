from contextlib import closing
import gc
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from core.database import (
    PROJECT_ROOT,
    create_rule,
    get_default_db_path,
    get_recent_events,
    get_recent_scans,
    get_recent_transactions,
    get_rules,
    get_transaction_items,
    initialize_database,
    record_scan_with_event,
)
from core.duplicate_finder import find_duplicates
from core.folder_analyzer import analyze_empty_folders
from core.large_file_finder import find_large_files
from core.organizer import create_transaction
from main import _configure_windows_identity
from ui.dashboard import HomingDashboard
from ui.icons import get_app_icon, get_resource_path


class TestPackagingFoundation(unittest.TestCase):
    def test_01_development_mode_database_path(self):
        env = {k: v for k, v in os.environ.items() if k != "HOMING_DB_PATH"}
        with patch.dict(os.environ, env, clear=True), patch.object(
            sys, "frozen", False, create=True
        ):
            self.assertEqual(
                get_default_db_path(),
                PROJECT_ROOT / "database" / "homing.db",
            )

    def test_02_frozen_mode_database_path_uses_localappdata(self):
        with tempfile.TemporaryDirectory() as tmp:
            local_app = Path(tmp) / "LocalAppData"
            meipass = Path(tmp) / "_MEI99999"
            env = {k: v for k, v in os.environ.items() if k != "HOMING_DB_PATH"}
            env["LOCALAPPDATA"] = str(local_app)

            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(sys, "frozen", True, create=True),
                patch.object(sys, "_MEIPASS", str(meipass), create=True),
            ):
                resolved = get_default_db_path()
                self.assertEqual(resolved, local_app / "Homing" / "homing.db")
                self.assertNotIn("_MEI99999", str(resolved))

    def test_03_frozen_mode_localappdata_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "UserHome"
            env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("HOMING_DB_PATH", "LOCALAPPDATA")
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(sys, "frozen", True, create=True),
                patch.object(Path, "home", return_value=fake_home),
            ):
                resolved = get_default_db_path()
                self.assertEqual(
                    resolved, fake_home / "AppData" / "Local" / "Homing" / "homing.db"
                )

    def test_04_explicit_db_path_and_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_db = Path(tmp) / "custom_env" / "homing_override.db"
            explicit_db = Path(tmp) / "explicit" / "homing_direct.db"

            with (
                patch.dict(os.environ, {"HOMING_DB_PATH": str(env_db)}),
                patch.object(sys, "frozen", True, create=True),
            ):
                self.assertEqual(get_default_db_path(), env_db)

            initialize_database(explicit_db)
            self.assertTrue(explicit_db.is_file())
            self.assertFalse(env_db.exists())

    def test_05_existing_database_preserved_on_reinitialize(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "existing.db"
            initialize_database(db_path)

            scan_id, event_id = record_scan_with_event(
                folder=str(Path(tmp) / "Dummy"),
                total_files=5,
                total_size=5000,
                ready_files=4,
                skipped_files=1,
                scan_status="COMPLETED",
                event_type="SCAN_COMPLETED",
                event_details="baseline",
                db_path=db_path,
            )
            tx_id, _ = create_transaction(
                operation_type="ORGANIZE",
                total_files=1,
                status="COMPLETED",
                details="tx preserved",
                scan_id=scan_id,
                folder=str(Path(tmp) / "Dummy"),
                items=[
                    {
                        "source_path": str(Path(tmp) / "Dummy" / "a.txt"),
                        "destination_path": str(Path(tmp) / "Dummy" / "Documents" / "a.txt"),
                        "status": "MOVED",
                        "category": "Documents",
                    }
                ],
                db_path=db_path,
            )
            rule_id = create_rule(
                "Keep Rule",
                "Documents/Keep",
                extension=".pdf",
                db_path=db_path,
            )

            # Re-running initialize_database must preserve all records cleanly
            initialize_database(db_path)
            self.assertEqual(len(get_recent_scans(db_path=db_path)), 1)
            self.assertEqual(get_recent_events(db_path=db_path)[0]["id"], event_id)
            self.assertEqual(get_recent_transactions(db_path=db_path)[0]["id"], tx_id)
            self.assertEqual(len(get_transaction_items(tx_id, db_path=db_path)), 1)
            self.assertEqual(get_rules(db_path=db_path)[0]["id"], rule_id)

    def test_06_scanners_exclude_active_database_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "scan_root"
            root.mkdir()
            active_db_dir = root / "HomingData"
            active_db_dir.mkdir()
            active_db_path = active_db_dir / "homing.db"

            # Put identical large-ish files inside both root and active DB dir;
            # because active_db_dir is excluded, duplicate & large scanners must ignore it.
            payload = b"X" * 4096
            (root / "normal.bin").write_bytes(payload)
            (active_db_dir / "dup_in_db_dir.bin").write_bytes(payload)
            empty_sub = active_db_dir / "nested_empty"
            empty_sub.mkdir()
            initialize_database(active_db_path)

            with patch.dict(os.environ, {"HOMING_DB_PATH": str(active_db_path)}):
                dup_report = find_duplicates(str(root), min_size=1)
                self.assertEqual(dup_report.duplicate_groups, [])
                self.assertEqual(dup_report.total_files_examined, 1)

                large_report = find_large_files(str(root), min_size_bytes=1024)
                self.assertEqual([f.name for f in large_report.files], ["normal.bin"])

                folder_report = analyze_empty_folders(str(root))
                self.assertEqual(folder_report.empty_folders, [])

                with self.assertRaises(PermissionError):
                    analyze_empty_folders(str(active_db_dir))

    def test_07_safe_startup_without_existing_packaged_database_and_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            local_app = Path(tmp) / "LocalAppData"
            env = {k: v for k, v in os.environ.items() if k != "HOMING_DB_PATH"}
            env["LOCALAPPDATA"] = str(local_app)

            app = QApplication.instance() or QApplication([])
            _configure_windows_identity()

            ico_path = get_resource_path(Path("assets") / "icons" / "homing.ico")
            self.assertTrue(ico_path.is_file())
            self.assertFalse(get_app_icon().isNull())

            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(sys, "frozen", True, create=True),
            ):
                expected_db = get_default_db_path()
                self.assertFalse(expected_db.exists())

                win = HomingDashboard()
                app.processEvents()
                self.assertTrue(expected_db.is_file())
                self.assertTrue(win.db_available)
                self.assertIsNone(win.report)
                self.assertIsNone(win.plan)
                win.close()
                win.deleteLater()
                app.processEvents()

            with closing(sqlite3.connect(expected_db)) as conn:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
            gc.collect()
            self.assertTrue(
                {
                    "scans",
                    "events",
                    "organization_transactions",
                    "transaction_items",
                    "organization_rules",
                }.issubset(tables)
            )


if __name__ == "__main__":
    unittest.main()
