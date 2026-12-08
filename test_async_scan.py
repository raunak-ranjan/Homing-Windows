"""Isolated UI & worker tests for asynchronous folder scanning in HomingDashboard."""

from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from core.database import create_rule, get_recent_events, get_recent_scans, initialize_database
from core.organizer import OrganizationResult
from core.planner import OrganizationPlan, create_organization_plan
from core.scanner import ScanReport, scan_folder
from core.search_engine import SearchIndex
from ui.components import OrganiseConfirmationDialog
from ui.dashboard import HomingDashboard


def _pump_until(app: QApplication, predicate, timeout_sec: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return predicate()


class TestAsyncFolderScan(unittest.TestCase):
    """Verify non-blocking background folder scanning in isolated temp dirs."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self._temp_dir.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.db_path = self.root / "db" / "homing_async_test.db"
        initialize_database(self.db_path)
        self.window = HomingDashboard(db_path=self.db_path)

    def tearDown(self) -> None:
        if self.window._active_worker is not None and self.window._active_worker.isRunning():
            if getattr(self.window._active_worker, "_pass_cancel_check", False):
                self.window._active_worker.request_cancel()
            self.window._active_worker.wait(3000)
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self._temp_dir.cleanup()

    def test_01_background_scan_completes_updates_dashboard_and_persists_history(self) -> None:
        (self.workspace / "invoice_jan.pdf").write_bytes(b"%PDF-1.4")
        (self.workspace / "photo.png").write_bytes(b"\x89PNG")
        (self.workspace / ".env").write_bytes(b"SECRET=1")
        create_rule(
            "PDFs",
            "Documents/PDFs",
            priority=10,
            extension=".pdf",
            db_path=self.db_path,
        )

        self.window.scan_selected_folder(folder_override=str(self.workspace))
        finished = _pump_until(
            self.app, lambda: self.window._active_worker is None, timeout_sec=5.0
        )
        self.assertTrue(finished, "Background scan did not finish in time")

        self.assertIsNotNone(self.window.report)
        self.assertIsNotNone(self.window.plan)
        self.assertEqual(self.window.report.total_files, 3)
        self.assertEqual(self.window.plan.total_files, 2)
        self.assertEqual(len(self.window.plan.skipped), 1)
        self.assertIsNotNone(self.window.current_scan_id)

        # Custom rule applied in background planning
        by_name = {m.filename: m for m in self.window.plan.moves}
        self.assertEqual(by_name["invoice_jan.pdf"].category, "Documents/PDFs")

        # Dashboard cards, search index, and status updated
        self.assertEqual(self.window.files_card.value_label.text(), "3")
        self.assertEqual(self.window.ready_card.value_label.text(), "2")
        self.assertEqual(self.window.protected_card.value_label.text(), "1")
        self.assertEqual(len(self.window._search_index.records), 3)
        self.assertIn("Scan complete. 2 files ready for review", self.window.status_label.text())
        self.assertTrue(self.window.cancel_scan_button.isHidden())
        self.assertTrue(self.window.scan_button.isEnabled())

        # Scan history persisted to SQLite
        scans = get_recent_scans(db_path=self.db_path)
        self.assertEqual(len(scans), 1)
        self.assertEqual(scans[0]["status"], "COMPLETED")
        self.assertEqual(scans[0]["total_files"], 3)
        self.assertEqual(scans[0]["ready_files"], 2)
        self.assertEqual(scans[0]["skipped_files"], 1)
        events = get_recent_events(db_path=self.db_path)
        self.assertEqual(events[0]["event_type"], "SCAN_COMPLETED")

    def test_02_gui_remains_responsive_and_overlapping_scans_blocked(self) -> None:
        (self.workspace / "alpha.txt").write_bytes(b"hello")
        second_dir = self.root / "second_workspace"
        second_dir.mkdir()
        (second_dir / "beta.txt").write_bytes(b"world")

        # Complete an initial scan first so we can verify previous dashboard state stays intact
        self.window.scan_selected_folder(folder_override=str(self.workspace))
        self.assertTrue(_pump_until(self.app, lambda: self.window._active_worker is None))
        initial_report = self.window.report
        initial_plan = self.window.plan
        initial_scan_id = self.window.current_scan_id

        entered = threading.Event()
        release = threading.Event()
        call_count = 0

        def gated_scan(folder_path: str, *, progress_callback=None, cancel_check=None):
            nonlocal call_count
            call_count += 1
            entered.set()
            release.wait(timeout=3.0)
            return scan_folder(
                folder_path,
                progress_callback=progress_callback,
                cancel_check=cancel_check,
            )

        with patch("ui.dashboard.scan_folder", side_effect=gated_scan):
            self.window.scan_selected_folder(folder_override=str(second_dir))
            self.assertTrue(_pump_until(self.app, entered.is_set, timeout_sec=2.0))

            # GUI remains responsive and buttons are locked against overlapping scans
            self.assertFalse(self.window.scan_button.isEnabled())
            self.assertFalse(self.window.quick_scan_btn.isEnabled())
            self.assertFalse(self.window.folder_select.isEnabled())
            self.assertFalse(self.window.cancel_scan_button.isHidden())

            self.window.navigate("File preview")
            self.app.processEvents()
            self.assertEqual(self.window.current_page, "File preview")

            # Previous scan results remain available while new scan is running
            self.assertIs(self.window.report, initial_report)
            self.assertIs(self.window.plan, initial_plan)
            self.assertEqual(self.window.current_scan_id, initial_scan_id)

            # Second simultaneous call must be ignored
            self.window.scan_selected_folder(folder_override=str(self.workspace))
            self.assertEqual(call_count, 1)

            release.set()
            self.assertTrue(
                _pump_until(self.app, lambda: self.window._active_worker is None, timeout_sec=5.0)
            )

        self.assertEqual(self.window.report.folder, str(second_dir.resolve()))
        self.assertTrue(self.window.scan_button.isEnabled())

    def test_03_scan_cancellation_preserves_previous_state_and_history(self) -> None:
        (self.workspace / "keep.txt").write_bytes(b"keep")
        self.window.scan_selected_folder(folder_override=str(self.workspace))
        self.assertTrue(_pump_until(self.app, lambda: self.window._active_worker is None))
        prev_report = self.window.report
        prev_plan = self.window.plan
        prev_scan_id = self.window.current_scan_id
        prev_scans_count = len(get_recent_scans(db_path=self.db_path))

        cancel_dir = self.root / "cancel_workspace"
        cancel_dir.mkdir()
        (cancel_dir / "item1.txt").write_bytes(b"1")
        (cancel_dir / "item2.txt").write_bytes(b"2")

        entered = threading.Event()
        proceed = threading.Event()

        def cancellable_scan(folder_path: str, *, progress_callback=None, cancel_check=None):
            entered.set()
            proceed.wait(timeout=3.0)
            return scan_folder(
                folder_path,
                progress_callback=progress_callback,
                cancel_check=cancel_check,
            )

        with patch("ui.dashboard.scan_folder", side_effect=cancellable_scan):
            self.window.scan_selected_folder(folder_override=str(cancel_dir))
            self.assertTrue(_pump_until(self.app, entered.is_set, timeout_sec=2.0))

            self.window.cancel_folder_scan()
            self.assertEqual(self.window.status_label.text(), "Cancelling scan...")
            proceed.set()

            self.assertTrue(
                _pump_until(self.app, lambda: self.window._active_worker is None, timeout_sec=5.0)
            )

        self.assertIs(self.window.report, prev_report)
        self.assertIs(self.window.plan, prev_plan)
        self.assertEqual(self.window.current_scan_id, prev_scan_id)
        self.assertIn("cancelled", self.window.status_label.text().lower())
        self.assertEqual(len(get_recent_scans(db_path=self.db_path)), prev_scans_count)
        self.assertTrue(self.window.cancel_scan_button.isHidden())
        self.assertTrue(self.window.scan_button.isEnabled())

    def test_04_missing_or_inaccessible_folder_reports_error_without_crashing(self) -> None:
        missing_dir = self.root / "does_not_exist"

        with patch.object(QMessageBox, "critical") as mock_critical:
            self.window.scan_selected_folder(folder_override=str(missing_dir))
            self.assertTrue(
                _pump_until(self.app, lambda: self.window._active_worker is None, timeout_sec=5.0)
            )

        mock_critical.assert_called_once()
        self.assertEqual(mock_critical.call_args[0][1], "Scan failed")
        self.assertEqual(self.window.status_label.text(), "Scan failed.")
        self.assertIsNone(self.window.current_scan_id)
        self.assertTrue(self.window.scan_button.isEnabled())
        self.assertTrue(self.window.cancel_scan_button.isHidden())

        scans = get_recent_scans(db_path=self.db_path)
        self.assertEqual(len(scans), 1)
        self.assertEqual(scans[0]["status"], "FAILED")
        events = get_recent_events(db_path=self.db_path)
        self.assertEqual(events[0]["event_type"], "SCAN_FAILED")

    def test_05_late_cancellation_during_planning_skips_persistence(self) -> None:
        (self.workspace / "keep.txt").write_bytes(b"keep")
        self.window.scan_selected_folder(folder_override=str(self.workspace))
        self.assertTrue(_pump_until(self.app, lambda: self.window._active_worker is None))
        prev_report = self.window.report
        prev_plan = self.window.plan
        prev_scan_id = self.window.current_scan_id

        second_dir = self.root / "late_cancel_dir"
        second_dir.mkdir()
        (second_dir / "new.txt").write_bytes(b"new")

        def cancel_during_plan(report, **kwargs):
            if self.window._active_worker is not None:
                self.window._active_worker.request_cancel()
            return create_organization_plan(report, **kwargs)

        with patch("ui.dashboard.create_organization_plan", side_effect=cancel_during_plan):
            self.window.scan_selected_folder(folder_override=str(second_dir))
            self.assertTrue(
                _pump_until(self.app, lambda: self.window._active_worker is None, timeout_sec=5.0)
            )

        self.assertIs(self.window.report, prev_report)
        self.assertIs(self.window.plan, prev_plan)
        self.assertEqual(self.window.current_scan_id, prev_scan_id)
        self.assertEqual(len(get_recent_scans(db_path=self.db_path)), 1)
        self.assertIn("cancelled", self.window.status_label.text().lower())

    def test_06_failed_second_scan_preserves_previous_report_plan_and_scan_id(self) -> None:
        (self.workspace / "keep.txt").write_bytes(b"keep")
        self.window.scan_selected_folder(folder_override=str(self.workspace))
        self.assertTrue(_pump_until(self.app, lambda: self.window._active_worker is None))
        prev_report = self.window.report
        prev_plan = self.window.plan
        prev_scan_id = self.window.current_scan_id
        self.assertIsNotNone(prev_scan_id)

        missing_dir = self.root / "missing_second"
        with patch.object(QMessageBox, "critical") as mock_critical:
            self.window.scan_selected_folder(folder_override=str(missing_dir))
            self.assertTrue(
                _pump_until(self.app, lambda: self.window._active_worker is None, timeout_sec=5.0)
            )

        mock_critical.assert_called_once()
        self.assertIs(self.window.report, prev_report)
        self.assertIs(self.window.plan, prev_plan)
        self.assertEqual(self.window.current_scan_id, prev_scan_id)
        self.assertEqual(self.window.status_label.text(), "Scan failed.")

    def test_07_stale_progress_signals_ignored_after_cancellation(self) -> None:
        (self.workspace / "file1.txt").write_bytes(b"1")
        entered = threading.Event()
        release = threading.Event()

        def gated_scan(folder_path: str, *, progress_callback=None, cancel_check=None):
            entered.set()
            release.wait(timeout=3.0)
            return scan_folder(
                folder_path,
                progress_callback=progress_callback,
                cancel_check=cancel_check,
            )

        with patch("ui.dashboard.scan_folder", side_effect=gated_scan):
            self.window.scan_selected_folder(folder_override=str(self.workspace))
            self.assertTrue(_pump_until(self.app, entered.is_set, timeout_sec=2.0))

            self.window.cancel_folder_scan()
            self.assertEqual(self.window.status_label.text(), "Cancelling scan...")
            self.window._on_scan_progress(25, 0, "stale_item.txt")
            self.assertEqual(self.window.status_label.text(), "Cancelling scan...")

            release.set()
            self.assertTrue(
                _pump_until(self.app, lambda: self.window._active_worker is None, timeout_sec=5.0)
            )

    def test_08_post_organize_background_refresh_and_error_handling(self) -> None:
        (self.workspace / "alpha.pdf").write_bytes(b"pdf")
        (self.workspace / "beta.png").write_bytes(b"png")

        self.window.scan_selected_folder(folder_override=str(self.workspace))
        self.assertTrue(_pump_until(self.app, lambda: self.window._active_worker is None))

        # Approve only alpha.pdf via preview table checkbox
        for row in range(self.window.preview_table.rowCount()):
            chk = self.window.preview_table.item(row, 0)
            name_item = self.window.preview_table.item(row, 1)
            if chk is not None and name_item is not None and name_item.text() == "alpha.pdf":
                chk.setCheckState(Qt.CheckState.Checked)
        with (
            patch.object(
                OrganiseConfirmationDialog,
                "exec",
                return_value=OrganiseConfirmationDialog.DialogCode.Accepted,
            ),
            patch.object(QMessageBox, "information"),
        ):
            self.window.organize_selected_files()
            self.assertTrue(
                _pump_until(self.app, lambda: self.window._active_worker is None, timeout_sec=5.0)
            )

        self.assertTrue((self.workspace / "Documents" / "alpha.pdf").is_file())
        self.assertIsNotNone(self.window._last_org_result)
        self.assertEqual(self.window._last_org_result.status, "COMPLETED")
        self.assertEqual(self.window.report.total_files, 1)
        self.assertEqual([f.name for f in self.window.report.files], ["beta.png"])
        self.assertEqual(self.window.plan.total_files, 1)
        self.assertEqual([r.filename for r in self.window._search_index.records], ["beta.png"])

        # Refresh failure after successful organization must not lose OrganizationResult
        (self.workspace / "gamma.txt").write_bytes(b"gamma")
        self.window.scan_selected_folder(folder_override=str(self.workspace))
        self.assertTrue(_pump_until(self.app, lambda: self.window._active_worker is None))
        for row in range(self.window.preview_table.rowCount()):
            chk = self.window.preview_table.item(row, 0)
            name_item = self.window.preview_table.item(row, 1)
            if chk is not None and name_item is not None and name_item.text() == "gamma.txt":
                chk.setCheckState(Qt.CheckState.Checked)

        with (
            patch("ui.dashboard.scan_folder", side_effect=OSError("Simulated refresh error")),
            patch.object(
                OrganiseConfirmationDialog,
                "exec",
                return_value=OrganiseConfirmationDialog.DialogCode.Accepted,
            ),
            patch.object(QMessageBox, "information"),
        ):
            self.window.organize_selected_files()
            self.assertTrue(
                _pump_until(self.app, lambda: self.window._active_worker is None, timeout_sec=5.0)
            )

        self.assertTrue((self.workspace / "Documents" / "gamma.txt").is_file())
        self.assertIn("Refresh warning: Simulated refresh error", self.window.status_label.text())

    def test_09_repeated_scans_and_worker_cleanup(self) -> None:
        dirs = []
        for idx in range(3):
            d = self.root / f"repeat_{idx}"
            d.mkdir()
            (d / f"file_{idx}.txt").write_bytes(b"data")
            dirs.append(d)

        for idx, d in enumerate(dirs):
            self.window.scan_selected_folder(folder_override=str(d))
            self.assertTrue(
                _pump_until(self.app, lambda: self.window._active_worker is None, timeout_sec=5.0)
            )
            self.assertEqual([f.name for f in self.window.report.files], [f"file_{idx}.txt"])
            self.assertTrue(self.window.scan_button.isEnabled())
            self.assertTrue(self.window.cancel_scan_button.isHidden())

        self.assertEqual(len(get_recent_scans(db_path=self.db_path)), 3)

    def test_10_non_oserror_post_organize_refresh_preserves_success(self) -> None:
        (self.workspace / "report.txt").write_bytes(b"payload")
        self.window.scan_selected_folder(folder_override=str(self.workspace))
        self.assertTrue(_pump_until(self.app, lambda: self.window._active_worker is None))

        for row in range(self.window.preview_table.rowCount()):
            chk = self.window.preview_table.item(row, 0)
            name_item = self.window.preview_table.item(row, 1)
            if chk is not None and name_item is not None and name_item.text() == "report.txt":
                chk.setCheckState(Qt.CheckState.Checked)

        with (
            patch(
                "ui.dashboard.create_organization_plan",
                side_effect=RuntimeError("Unexpected planning failure"),
            ),
            patch.object(
                OrganiseConfirmationDialog,
                "exec",
                return_value=OrganiseConfirmationDialog.DialogCode.Accepted,
            ),
            patch.object(QMessageBox, "information") as mock_info,
            patch.object(QMessageBox, "critical") as mock_critical,
        ):
            self.window.organize_selected_files()
            self.assertTrue(
                _pump_until(self.app, lambda: self.window._active_worker is None, timeout_sec=5.0)
            )

        self.assertTrue((self.workspace / "Documents" / "report.txt").is_file())
        self.assertIsNotNone(self.window._last_org_result)
        self.assertEqual(self.window._last_org_result.status, "COMPLETED")
        mock_info.assert_called_once()
        mock_critical.assert_not_called()
        self.assertIn("Refresh warning: Unexpected planning failure", self.window.status_label.text())
        self.assertIn("Refresh warning: Unexpected planning failure", self.window.preview_status.text())

    def test_11_empty_refreshed_index_applied_without_gui_rebuild(self) -> None:
        class _FalsyEmptyIndex(SearchIndex):
            def __len__(self) -> int:
                return len(self.records)

        empty_report = ScanReport(
            folder=str(self.workspace),
            files=[],
            categories={},
            total_files=0,
            total_size=0,
            errors=[],
        )
        empty_plan = OrganizationPlan(
            moves=[],
            skipped=[],
            category_counts={},
            total_files=0,
        )
        empty_index = _FalsyEmptyIndex((), str(self.workspace))
        self.assertFalse(bool(empty_index))

        org_result = OrganizationResult(
            transaction_id=1,
            operation_type="ORGANIZE",
            status="COMPLETED",
            total_files=1,
            successful_files=1,
            failed_files=0,
            skipped_files=0,
            items=[],
            details="Transaction #1: 1 moved, 0 failed, 0 skipped.",
        )

        with (
            patch.object(SearchIndex, "from_scan", side_effect=AssertionError("Should not rebuild on GUI thread")),
            patch.object(QMessageBox, "information"),
        ):
            self.window._on_organize_succeeded(
                {
                    "result": org_result,
                    "report": empty_report,
                    "plan": empty_plan,
                    "search_index": empty_index,
                    "refresh_error": None,
                }
            )

        self.assertIs(self.window._search_index, empty_index)
        self.assertIs(self.window.report, empty_report)
        self.assertIs(self.window.plan, empty_plan)


if __name__ == "__main__":
    unittest.main()
