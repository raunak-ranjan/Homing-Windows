"""Unit tests for Homing's SQLite persistence layer."""

from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
import tempfile
import unittest

from core.database import (
    DatabaseError,
    create_transaction,
    get_connection,
    get_history_summary,
    get_recent_events,
    get_recent_scans,
    get_recent_transactions,
    get_scan_by_id,
    get_transaction_by_id,
    get_transaction_item_by_id,
    get_transaction_items,
    initialize_database,
    record_event,
    record_scan,
    record_scan_with_event,
)


class TestDatabase(unittest.TestCase):
    """Test suite for core.database using isolated temporary databases."""

    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._temp_dir.name) / "nested" / "test_homing.db"

    def tearDown(self) -> None:
        self._temp_dir.cleanup()

    def test_01_database_initialisation_and_directory_creation(self) -> None:
        resolved = initialize_database(self.db_path)
        self.assertEqual(resolved, self.db_path)
        self.assertTrue(self.db_path.parent.is_dir())

        # Re-running initialisation must be idempotent
        initialize_database(self.db_path)

    def test_02_database_file_creation(self) -> None:
        self.assertFalse(self.db_path.exists())
        initialize_database(self.db_path)
        self.assertTrue(self.db_path.is_file())
        self.assertGreater(self.db_path.stat().st_size, 0)

    def test_03_table_creation(self) -> None:
        initialize_database(self.db_path)
        expected_tables = {
            "scans",
            "events",
            "organization_transactions",
            "transaction_items",
        }
        with closing(get_connection(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
            actual_tables = {row["name"] for row in rows}
        self.assertTrue(expected_tables.issubset(actual_tables))

    def test_04_record_scan(self) -> None:
        initialize_database(self.db_path)
        scan_id = record_scan(
            folder="C:/Users/Test/Downloads",
            total_files=190,
            total_size=31740000000,
            ready_files=189,
            skipped_files=1,
            status="COMPLETED",
            db_path=self.db_path,
        )
        self.assertIsInstance(scan_id, int)
        self.assertGreater(scan_id, 0)

        saved = get_scan_by_id(scan_id, db_path=self.db_path)
        self.assertIsNotNone(saved)
        self.assertEqual(saved["folder"], "C:/Users/Test/Downloads")
        self.assertEqual(saved["total_files"], 190)
        self.assertEqual(saved["total_size"], 31740000000)
        self.assertEqual(saved["ready_files"], 189)
        self.assertEqual(saved["skipped_files"], 1)
        self.assertEqual(saved["status"], "COMPLETED")
        # Verify UTC ISO 8601 timestamp parses cleanly
        parsed_ts = datetime.fromisoformat(
            saved["scanned_at"].replace("Z", "+00:00")
        )
        self.assertIsNotNone(parsed_ts.tzinfo)

    def test_05_retrieve_scan_history(self) -> None:
        initialize_database(self.db_path)
        record_scan(
            folder="C:/Users/Test/Downloads",
            total_files=10,
            total_size=1024,
            ready_files=9,
            skipped_files=1,
            status="COMPLETED",
            scanned_at="2026-12-08T10:00:00Z",
            db_path=self.db_path,
        )
        record_scan(
            folder="C:/Users/Test/Desktop",
            total_files=5,
            total_size=512,
            ready_files=5,
            skipped_files=0,
            status="COMPLETED",
            scanned_at="2026-12-08T11:00:00Z",
            db_path=self.db_path,
        )

        scans = get_recent_scans(limit=50, db_path=self.db_path)
        self.assertEqual(len(scans), 2)
        self.assertEqual(scans[0]["folder"], "C:/Users/Test/Desktop")
        self.assertEqual(scans[1]["folder"], "C:/Users/Test/Downloads")

    def test_06_record_activity_event(self) -> None:
        initialize_database(self.db_path)
        scan_id = record_scan(
            folder="C:/Users/Test/Downloads",
            total_files=12,
            total_size=2048,
            ready_files=11,
            skipped_files=1,
            status="COMPLETED",
            db_path=self.db_path,
        )
        event_id = record_event(
            event_type="SCAN_COMPLETED",
            status="COMPLETED",
            scan_id=scan_id,
            source="C:/Users/Test/Downloads",
            destination=None,
            details="12 files scanned",
            db_path=self.db_path,
        )
        self.assertIsInstance(event_id, int)
        self.assertGreater(event_id, 0)

    def test_07_retrieve_events(self) -> None:
        initialize_database(self.db_path)
        scan_id = record_scan(
            folder="C:/Users/Test/Downloads",
            total_files=3,
            total_size=300,
            ready_files=3,
            skipped_files=0,
            status="COMPLETED",
            db_path=self.db_path,
        )
        record_event(
            event_type="SCAN_COMPLETED",
            status="COMPLETED",
            scan_id=scan_id,
            source="C:/Users/Test/Downloads",
            details="First event",
            created_at="2026-12-08T09:00:00Z",
            db_path=self.db_path,
        )
        record_event(
            event_type="PLAN_GENERATED",
            status="COMPLETED",
            scan_id=scan_id,
            source="C:/Users/Test/Downloads",
            details="Second event",
            created_at="2026-12-08T09:05:00Z",
            db_path=self.db_path,
        )

        events = get_recent_events(limit=100, db_path=self.db_path)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["event_type"], "PLAN_GENERATED")
        self.assertEqual(events[1]["event_type"], "SCAN_COMPLETED")

    def test_08_foreign_key_integrity(self) -> None:
        initialize_database(self.db_path)
        with closing(get_connection(self.db_path)) as conn:
            fk_enabled = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
            self.assertEqual(fk_enabled, 1)

        with self.assertRaises(sqlite3.IntegrityError):
            record_event(
                event_type="SCAN_COMPLETED",
                status="COMPLETED",
                scan_id=999999,
                source="C:/Nonexistent",
                db_path=self.db_path,
            )

        with self.assertRaises(sqlite3.IntegrityError):
            with closing(get_connection(self.db_path)) as conn:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO transaction_items (
                            transaction_id, source_path, destination_path, status
                        )
                        VALUES (?, ?, ?, ?)
                        """,
                        (999999, "a.txt", "b.txt", "PENDING"),
                    )

    def test_09_database_persistence_after_reconnecting(self) -> None:
        initialize_database(self.db_path)
        scan_id, event_id = record_scan_with_event(
            folder="C:/Users/Test/Downloads",
            total_files=42,
            total_size=4096,
            ready_files=40,
            skipped_files=2,
            scan_status="COMPLETED",
            event_type="SCAN_COMPLETED",
            event_details="Persisted scan",
            db_path=self.db_path,
        )

        # Open a brand-new connection via high-level APIs and verify data remains
        persisted_scan = get_scan_by_id(scan_id, db_path=self.db_path)
        persisted_events = get_recent_events(db_path=self.db_path)
        self.assertIsNotNone(persisted_scan)
        self.assertEqual(persisted_scan["total_files"], 42)
        self.assertEqual(len(persisted_events), 1)
        self.assertEqual(persisted_events[0]["id"], event_id)
        self.assertEqual(persisted_events[0]["scan_id"], scan_id)

    def test_10_handling_invalid_scan_ids(self) -> None:
        initialize_database(self.db_path)
        self.assertIsNone(get_scan_by_id(999999, db_path=self.db_path))
        self.assertIsNone(get_scan_by_id(0, db_path=self.db_path))
        self.assertIsNone(get_scan_by_id(-5, db_path=self.db_path))

    def test_11_handling_empty_history(self) -> None:
        initialize_database(self.db_path)
        self.assertEqual(get_recent_scans(db_path=self.db_path), [])
        self.assertEqual(get_recent_events(db_path=self.db_path), [])
        self.assertEqual(get_recent_transactions(db_path=self.db_path), [])
        summary = get_history_summary(db_path=self.db_path)
        self.assertEqual(
            summary,
            {
                "total_scans": 0,
                "successful_scans": 0,
                "failed_scans": 0,
                "total_files_scanned": 0,
            },
        )

    def test_12_multiple_consecutive_scans(self) -> None:
        initialize_database(self.db_path)
        scan_ids = []
        for idx in range(5):
            scan_id, _ = record_scan_with_event(
                folder=f"C:/Users/Test/Folder_{idx}",
                total_files=10 + idx,
                total_size=1000 * (idx + 1),
                ready_files=9 + idx,
                skipped_files=1,
                scan_status="COMPLETED",
                event_type="SCAN_COMPLETED",
                event_details=f"Scan #{idx}",
                db_path=self.db_path,
            )
            scan_ids.append(scan_id)

        # Add one failed scan to verify summary counts
        failed_id, _ = record_scan_with_event(
            folder="C:/Users/Test/Missing",
            total_files=0,
            total_size=0,
            ready_files=0,
            skipped_files=0,
            scan_status="FAILED",
            event_type="SCAN_FAILED",
            event_details="Folder not found",
            db_path=self.db_path,
        )
        scan_ids.append(failed_id)

        self.assertEqual(len(set(scan_ids)), 6)
        scans = get_recent_scans(limit=10, db_path=self.db_path)
        events = get_recent_events(limit=10, db_path=self.db_path)
        self.assertEqual(len(scans), 6)
        self.assertEqual(len(events), 6)

        summary = get_history_summary(db_path=self.db_path)
        self.assertEqual(summary["total_scans"], 6)
        self.assertEqual(summary["successful_scans"], 5)
        self.assertEqual(summary["failed_scans"], 1)
        self.assertEqual(summary["total_files_scanned"], 10 + 11 + 12 + 13 + 14)

    def test_atomic_rollback_and_validation(self) -> None:
        initialize_database(self.db_path)
        with self.assertRaises(ValueError):
            record_scan_with_event(
                folder="C:/Users/Test/Downloads",
                total_files=5,
                total_size=500,
                ready_files=5,
                skipped_files=0,
                scan_status="COMPLETED",
                event_type="",
                db_path=self.db_path,
            )
        # Scan insert must have rolled back when event validation failed
        self.assertEqual(get_recent_scans(db_path=self.db_path), [])

        # Invalid database path (pointing to an existing directory) raises DatabaseError
        with self.assertRaises(DatabaseError):
            initialize_database(self._temp_dir.name)

    def test_transaction_invalid_ids_and_rollback(self) -> None:
        initialize_database(self.db_path)
        self.assertIsNone(get_transaction_by_id(999999, db_path=self.db_path))
        self.assertIsNone(get_transaction_by_id(0, db_path=self.db_path))
        self.assertIsNone(get_transaction_by_id(-1, db_path=self.db_path))
        self.assertEqual(get_transaction_items(-1, db_path=self.db_path), [])
        self.assertIsNone(get_transaction_item_by_id(999999, db_path=self.db_path))

        # Malformed second item must roll back the transaction header insert
        with self.assertRaises(KeyError):
            create_transaction(
                operation_type="ORGANIZE",
                total_files=2,
                items=[
                    {"source_path": "a.txt", "destination_path": "Docs/a.txt"},
                    {"source_path": "b.txt"},  # missing destination_path
                ],
                db_path=self.db_path,
            )
        self.assertEqual(get_recent_transactions(db_path=self.db_path), [])

        # Repeated startup initialisations preserve existing records
        tx_id, _ = create_transaction(
            operation_type="ORGANIZE",
            total_files=1,
            status="COMPLETED",
            db_path=self.db_path,
        )
        initialize_database(self.db_path)
        initialize_database(self.db_path)
        self.assertIsNotNone(get_transaction_by_id(tx_id, db_path=self.db_path))


if __name__ == "__main__":
    unittest.main()
