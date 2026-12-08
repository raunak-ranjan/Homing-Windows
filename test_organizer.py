"""Isolated safety and integration tests for Homing's file organisation engine."""

from contextlib import closing
import ctypes
import errno
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from core.database import (
    create_transaction,
    get_ambiguous_transaction_items,
    get_connection,
    get_recent_events,
    get_recent_transactions,
    get_transaction_by_id,
    get_transaction_items,
    initialize_database,
    record_scan,
)
from core.organizer import (
    execute_organization_plan,
    recover_interrupted_transactions,
    resolve_ambiguous_item,
    undo_item,
    undo_transaction,
)
from core.planner import PlannedMove, create_organization_plan
from core.scanner import scan_folder


class TestOrganizer(unittest.TestCase):
    """Test suite for core.organizer using isolated temporary directories."""

    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self._temp_dir.name) / "workspace"
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = Path(self._temp_dir.name) / "db" / "homing_test.db"
        initialize_database(self.db_path)

    def tearDown(self) -> None:
        self._temp_dir.cleanup()

    def _make_file(self, rel_path: str, content: bytes = b"sample data") -> Path:
        target = self.root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target

    def test_01_individual_and_bulk_approval_only_moves_selected(self) -> None:
        self._make_file("alpha.pdf", b"pdf-content")
        self._make_file("beta.png", b"png-content")
        self._make_file("gamma.mp3", b"mp3-content")
        self._make_file("delta.txt", b"txt-content")

        report = scan_folder(str(self.root))
        plan = create_organization_plan(report)
        self.assertEqual(plan.total_files, 4)

        # Empty approval must be rejected
        with self.assertRaises(ValueError):
            execute_organization_plan([], db_path=self.db_path)

        # Approve only alpha.pdf and beta.png
        approved = [m for m in plan.moves if m.filename in ("alpha.pdf", "beta.png")]
        result = execute_organization_plan(
            approved, folder=str(self.root), db_path=self.db_path
        )

        self.assertEqual(result.status, "COMPLETED")
        self.assertEqual(result.successful_files, 2)
        self.assertEqual(result.failed_files, 0)
        self.assertEqual(result.skipped_files, 0)

        self.assertFalse((self.root / "alpha.pdf").exists())
        self.assertFalse((self.root / "beta.png").exists())
        self.assertTrue((self.root / "Documents" / "alpha.pdf").is_file())
        self.assertTrue((self.root / "Images" / "beta.png").is_file())

        # Unapproved files must remain untouched
        self.assertTrue((self.root / "gamma.mp3").is_file())
        self.assertTrue((self.root / "delta.txt").is_file())

    def test_02_collision_protection_planner_and_live_race(self) -> None:
        existing_doc = self._make_file("Documents/report.pdf", b"original-in-docs")
        self._make_file("report.pdf", b"new-report")

        report = scan_folder(str(self.root))
        plan = create_organization_plan(report)
        self.assertEqual(len(plan.moves), 1)
        self.assertTrue(plan.moves[0].destination.endswith("report (1).pdf"))

        # Simulate another file appearing at report (1).pdf after planning
        concurrent_doc = self._make_file(
            "Documents/report (1).pdf", b"concurrent-arrival"
        )

        result = execute_organization_plan(
            plan.moves, folder=str(self.root), db_path=self.db_path
        )
        self.assertEqual(result.status, "COMPLETED")
        self.assertEqual(result.successful_files, 1)

        final_path = Path(result.items[0].destination)
        self.assertEqual(final_path.name, "report (2).pdf")
        self.assertTrue(final_path.is_file())
        self.assertEqual(final_path.read_bytes(), b"new-report")

        # Existing files must never be overwritten
        self.assertEqual(existing_doc.read_bytes(), b"original-in-docs")
        self.assertEqual(concurrent_doc.read_bytes(), b"concurrent-arrival")

        # Database item must record the actual resolved destination
        db_items = get_transaction_items(result.transaction_id, db_path=self.db_path)
        self.assertEqual(db_items[0]["destination_path"], str(final_path))
        self.assertEqual(db_items[0]["status"], "MOVED")

    def test_03_sensitive_file_protection_defense_in_depth(self) -> None:
        env_file = self._make_file(".env", b"SECRET=123")
        env_local_file = self._make_file(".env.local", b"LOCAL_SECRET=456")
        env_prod_file = self._make_file(".env.production", b"PROD_SECRET=789")
        recovery_file = self._make_file("my_recovery code.txt", b"1234-5678")
        pem_file = self._make_file("server.pem", b"PRIVATE KEY")
        safe_file = self._make_file("notes.txt", b"hello")

        # Even if manually passed as PlannedMove, organizer must block sensitive files
        manual_moves = [
            PlannedMove(
                filename=".env",
                source=str(env_file),
                destination=str(self.root / "Others" / ".env"),
                category="Others",
                status="Ready for review",
            ),
            PlannedMove(
                filename=".env.local",
                source=str(env_local_file),
                destination=str(self.root / "Others" / ".env.local"),
                category="Others",
                status="Ready for review",
            ),
            PlannedMove(
                filename=".env.production",
                source=str(env_prod_file),
                destination=str(self.root / "Others" / ".env.production"),
                category="Others",
                status="Ready for review",
            ),
            PlannedMove(
                filename="my_recovery code.txt",
                source=str(recovery_file),
                destination=str(self.root / "Documents" / "my_recovery code.txt"),
                category="Documents",
                status="Ready for review",
            ),
            PlannedMove(
                filename="server.pem",
                source=str(pem_file),
                destination=str(self.root / "Others" / "server.pem"),
                category="Others",
                status="Ready for review",
            ),
            PlannedMove(
                filename="notes.txt",
                source=str(safe_file),
                destination=str(self.root / "Documents" / "notes.txt"),
                category="Documents",
                status="Ready for review",
            ),
        ]

        result = execute_organization_plan(
            manual_moves, folder=str(self.root), db_path=self.db_path
        )
        self.assertEqual(result.status, "PARTIAL")
        self.assertEqual(result.successful_files, 1)
        self.assertEqual(result.skipped_files, 5)

        self.assertTrue(env_file.is_file())
        self.assertTrue(env_local_file.is_file())
        self.assertTrue(env_prod_file.is_file())
        self.assertFalse((self.root / "Others" / ".env.local").exists())
        self.assertFalse((self.root / "Others" / ".env.production").exists())
        self.assertTrue(recovery_file.is_file())
        self.assertTrue(pem_file.is_file())
        self.assertFalse(safe_file.exists())
        self.assertTrue((self.root / "Documents" / "notes.txt").is_file())

    def test_04_missing_source_produces_partial_result(self) -> None:
        self._make_file("keep.txt", b"ok")
        missing = self.root / "ghost.txt"

        moves = [
            PlannedMove(
                filename="ghost.txt",
                source=str(missing),
                destination=str(self.root / "Documents" / "ghost.txt"),
                category="Documents",
                status="Ready for review",
            ),
            PlannedMove(
                filename="keep.txt",
                source=str(self.root / "keep.txt"),
                destination=str(self.root / "Documents" / "keep.txt"),
                category="Documents",
                status="Ready for review",
            ),
        ]

        result = execute_organization_plan(
            moves, folder=str(self.root), db_path=self.db_path
        )
        self.assertEqual(result.status, "PARTIAL")
        self.assertEqual(result.successful_files, 1)
        self.assertEqual(result.failed_files, 1)
        self.assertEqual(result.items[0].status, "FAILED")
        self.assertEqual(result.items[1].status, "MOVED")

    def test_05_individual_undo_restores_single_file(self) -> None:
        self._make_file("doc.pdf", b"pdf")
        self._make_file("pic.png", b"png")

        report = scan_folder(str(self.root))
        plan = create_organization_plan(report)
        org_result = execute_organization_plan(
            plan.moves, folder=str(self.root), db_path=self.db_path
        )
        self.assertEqual(org_result.status, "COMPLETED")

        pdf_item = next(
            it for it in org_result.items if it.filename == "doc.pdf"
        )
        undo_res = undo_item(pdf_item.item_id, db_path=self.db_path)

        self.assertEqual(undo_res.status, "COMPLETED")
        self.assertEqual(undo_res.successful_files, 1)
        self.assertTrue((self.root / "doc.pdf").is_file())
        self.assertFalse((self.root / "Documents" / "doc.pdf").exists())
        # Empty Documents folder should be cleaned up; Images still holds pic.png
        self.assertFalse((self.root / "Documents").exists())
        self.assertTrue((self.root / "Images" / "pic.png").is_file())

        parent_tx = get_transaction_by_id(
            org_result.transaction_id, db_path=self.db_path
        )
        self.assertEqual(parent_tx["status"], "PARTIALLY_UNDONE")

        # Undoing an already-undone item must be rejected
        with self.assertRaises(ValueError):
            undo_item(pdf_item.item_id, db_path=self.db_path)

    def test_06_full_session_undo_restores_all_remaining_files(self) -> None:
        self._make_file("one.pdf", b"1")
        self._make_file("two.png", b"2")
        self._make_file("three.zip", b"3")

        report = scan_folder(str(self.root))
        plan = create_organization_plan(report)
        org_result = execute_organization_plan(
            plan.moves, folder=str(self.root), db_path=self.db_path
        )

        # Undo one file first, then undo the remaining session
        first_item = org_result.items[0]
        undo_item(first_item.item_id, db_path=self.db_path)

        session_undo = undo_transaction(
            org_result.transaction_id, db_path=self.db_path
        )
        self.assertEqual(session_undo.status, "COMPLETED")
        self.assertEqual(session_undo.total_files, 2)
        self.assertEqual(session_undo.successful_files, 2)

        self.assertTrue((self.root / "one.pdf").is_file())
        self.assertTrue((self.root / "two.png").is_file())
        self.assertTrue((self.root / "three.zip").is_file())

        parent_tx = get_transaction_by_id(
            org_result.transaction_id, db_path=self.db_path
        )
        self.assertEqual(parent_tx["status"], "UNDONE")

        # Repeating full undo when nothing remains must raise ValueError
        with self.assertRaises(ValueError):
            undo_transaction(org_result.transaction_id, db_path=self.db_path)

    def test_07_undo_collision_protection_never_overwrites(self) -> None:
        src = self._make_file("note.txt", b"organized-version")
        report = scan_folder(str(self.root))
        plan = create_organization_plan(report)
        org_result = execute_organization_plan(
            plan.moves, folder=str(self.root), db_path=self.db_path
        )

        # Place a new file at original location after organization
        src.write_bytes(b"new-file-at-root")

        blocked_undo = undo_item(
            org_result.items[0].item_id,
            rename_on_collision=False,
            db_path=self.db_path,
        )
        self.assertEqual(blocked_undo.status, "FAILED")
        self.assertEqual(src.read_bytes(), b"new-file-at-root")
        self.assertTrue((self.root / "Documents" / "note.txt").is_file())

        # Optional collision-safe rename preserves both files
        safe_undo = undo_item(
            org_result.items[0].item_id,
            rename_on_collision=True,
            db_path=self.db_path,
        )
        self.assertEqual(safe_undo.status, "COMPLETED")
        self.assertEqual(src.read_bytes(), b"new-file-at-root")
        self.assertTrue((self.root / "note (1).txt").is_file())
        self.assertEqual(
            (self.root / "note (1).txt").read_bytes(), b"organized-version"
        )

    def test_08_persistent_sqlite_operation_history(self) -> None:
        self._make_file("photo.jpg", b"jpg-bytes")
        scan_id = record_scan(
            folder=str(self.root),
            total_files=1,
            total_size=9,
            ready_files=1,
            skipped_files=0,
            status="COMPLETED",
            db_path=self.db_path,
        )
        report = scan_folder(str(self.root))
        plan = create_organization_plan(report)
        org_result = execute_organization_plan(
            plan.moves, scan_id=scan_id, folder=str(self.root), db_path=self.db_path
        )
        undo_transaction(org_result.transaction_id, db_path=self.db_path)

        txs = get_recent_transactions(db_path=self.db_path)
        self.assertEqual(len(txs), 2)
        self.assertEqual(txs[0]["operation_type"], "UNDO_SESSION")
        self.assertEqual(txs[1]["operation_type"], "ORGANIZE")
        self.assertEqual(txs[1]["status"], "UNDONE")

        events = get_recent_events(db_path=self.db_path)
        event_types = {ev["event_type"] for ev in events}
        self.assertTrue(
            {
                "ORGANIZATION_STARTED",
                "ORGANIZATION_COMPLETED",
                "UNDO_COMPLETED",
            }.issubset(event_types)
        )

    def test_09_crash_recovery_reconciles_interrupted_transactions(self) -> None:
        # Item 1: already moved before crash (missing at source, size matches at dest)
        dst1 = self._make_file("Documents/moved_before_crash.pdf", b"123456")
        src1 = self.root / "moved_before_crash.pdf"

        # Item 2: not moved before crash (still at source, missing at dest)
        src2 = self._make_file("not_moved_yet.png", b"abcdef")
        dst2 = self.root / "Images" / "not_moved_yet.png"

        # Item 3: never started (PENDING)
        src3 = self._make_file("still_pending.txt", b"pending")
        dst3 = self.root / "Documents" / "still_pending.txt"

        tx_id, _ = create_transaction(
            operation_type="ORGANIZE",
            total_files=3,
            status="IN_PROGRESS",
            folder=str(self.root),
            items=[
                {
                    "source_path": str(src1),
                    "destination_path": str(dst1),
                    "status": "MOVING",
                    "file_size": 6,
                    "category": "Documents",
                },
                {
                    "source_path": str(src2),
                    "destination_path": str(dst2),
                    "status": "MOVING",
                    "file_size": 6,
                    "category": "Images",
                },
                {
                    "source_path": str(src3),
                    "destination_path": str(dst3),
                    "status": "PENDING",
                    "file_size": 7,
                    "category": "Documents",
                },
            ],
            db_path=self.db_path,
        )

        summaries = recover_interrupted_transactions(db_path=self.db_path)
        self.assertEqual(len(summaries), 1)
        summary = summaries[0]
        self.assertEqual(summary.transaction_id, tx_id)
        self.assertEqual(summary.new_status, "PARTIAL")
        self.assertEqual(summary.reconciled_moved, 1)
        self.assertEqual(summary.reconciled_failed, 1)
        self.assertEqual(summary.reconciled_skipped, 1)
        self.assertEqual(summary.ambiguous_count, 0)

        items = get_transaction_items(tx_id, db_path=self.db_path)
        self.assertEqual([it["status"] for it in items], ["MOVED", "FAILED", "SKIPPED"])

    def test_10_ambiguous_recovery_and_explicit_resolution(self) -> None:
        # Case A: Both source and destination exist
        src_a = self._make_file("dup.txt", b"source-copy")
        dst_a = self._make_file("Documents/dup.txt", b"dest-copy")

        # Case B: Neither source nor destination exists
        src_b = self.root / "vanished.pdf"
        dst_b = self.root / "Documents" / "vanished.pdf"

        # Case C: Size mismatch at destination
        src_c = self.root / "truncated.bin"
        dst_c = self._make_file("Others/truncated.bin", b"short")

        tx_id, item_ids = create_transaction(
            operation_type="ORGANIZE",
            total_files=3,
            status="IN_PROGRESS",
            folder=str(self.root),
            items=[
                {
                    "source_path": str(src_a),
                    "destination_path": str(dst_a),
                    "status": "MOVING",
                    "file_size": len(b"source-copy"),
                    "category": "Documents",
                },
                {
                    "source_path": str(src_b),
                    "destination_path": str(dst_b),
                    "status": "MOVING",
                    "file_size": 100,
                    "category": "Documents",
                },
                {
                    "source_path": str(src_c),
                    "destination_path": str(dst_c),
                    "status": "MOVING",
                    "file_size": 9999,
                    "category": "Others",
                },
            ],
            db_path=self.db_path,
        )

        summaries = recover_interrupted_transactions(db_path=self.db_path)
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0].new_status, "NEEDS_RECOVERY")
        self.assertEqual(summaries[0].ambiguous_count, 3)

        # Neither file A copy was deleted automatically
        self.assertTrue(src_a.is_file())
        self.assertTrue(dst_a.is_file())

        ambiguous = get_ambiguous_transaction_items(db_path=self.db_path)
        self.assertEqual(len(ambiguous), 3)

        # Resolve all 3 explicitly
        r1 = resolve_ambiguous_item(item_ids[0], "keep_source", db_path=self.db_path)
        self.assertEqual(r1["transaction_status"], "NEEDS_RECOVERY")

        r2 = resolve_ambiguous_item(item_ids[1], "dismiss", db_path=self.db_path)
        self.assertEqual(r2["transaction_status"], "NEEDS_RECOVERY")

        r3 = resolve_ambiguous_item(
            item_ids[2], "keep_destination", db_path=self.db_path
        )
        self.assertEqual(r3["item_status"], "MOVED")
        self.assertEqual(r3["transaction_status"], "PARTIAL")
        self.assertEqual(get_ambiguous_transaction_items(db_path=self.db_path), [])

    def test_11_migration_of_0_3_0_database_schema(self) -> None:
        legacy_db = Path(self._temp_dir.name) / "legacy_030.db"
        with closing(sqlite3.connect(str(legacy_db))) as conn:
            with conn:
                conn.executescript(
                    """
                    CREATE TABLE scans (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        scanned_at TEXT NOT NULL,
                        folder TEXT NOT NULL,
                        total_files INTEGER NOT NULL DEFAULT 0,
                        total_size INTEGER NOT NULL DEFAULT 0,
                        ready_files INTEGER NOT NULL DEFAULT 0,
                        skipped_files INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL
                    );
                    CREATE TABLE events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        scan_id INTEGER NULL,
                        created_at TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        source TEXT NULL,
                        destination TEXT NULL,
                        status TEXT NOT NULL,
                        details TEXT NULL
                    );
                    CREATE TABLE organization_transactions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT NOT NULL,
                        operation_type TEXT NOT NULL,
                        status TEXT NOT NULL,
                        total_files INTEGER NOT NULL DEFAULT 0,
                        successful_files INTEGER NOT NULL DEFAULT 0,
                        failed_files INTEGER NOT NULL DEFAULT 0,
                        details TEXT NULL
                    );
                    CREATE TABLE transaction_items (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        transaction_id INTEGER NOT NULL,
                        source_path TEXT NOT NULL,
                        destination_path TEXT NOT NULL,
                        status TEXT NOT NULL,
                        error_message TEXT NULL
                    );
                    INSERT INTO scans (scanned_at, folder, total_files, total_size, ready_files, skipped_files, status)
                    VALUES ('2026-12-08T10:00:00Z', 'C:/Users/Test/Downloads', 190, 1000, 189, 1, 'COMPLETED');
                    """
                )

        initialize_database(legacy_db)

        with closing(get_connection(legacy_db)) as conn:
            tx_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(organization_transactions);").fetchall()
            }
            item_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(transaction_items);").fetchall()
            }
            scan_count = conn.execute("SELECT COUNT(*) FROM scans;").fetchone()[0]

        self.assertTrue({"scan_id", "folder", "updated_at"}.issubset(tx_cols))
        self.assertTrue(
            {
                "file_size",
                "file_mtime_ns",
                "file_sha256",
                "temp_path",
                "category",
                "updated_at",
            }.issubset(item_cols)
        )
        self.assertEqual(scan_count, 1)

    def test_12_cross_volume_staged_sha256_copy_publish_and_collision(self) -> None:
        existing_dest = self._make_file("Documents/cross.pdf", b"existing-doc")
        src = self._make_file("cross.pdf", b"cross-volume-payload-12345")
        expected_hash = hashlib.sha256(b"cross-volume-payload-12345").hexdigest()

        report = scan_folder(str(self.root))
        plan = create_organization_plan(report)
        self.assertEqual(len(plan.moves), 1)
        # Collision resolved to cross (1).pdf
        self.assertTrue(plan.moves[0].destination.endswith("cross (1).pdf"))

        orig_rename = Path.rename
        seen_temps = []

        def fake_rename(self_path: Path, target: Path):
            # Force EXDEV on source -> candidate, allow .homing_tmp_* -> candidate
            if self_path.resolve(strict=False) == src.resolve(strict=False):
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            if self_path.name.startswith(".homing_tmp_"):
                seen_temps.append(self_path.name)
            return orig_rename(self_path, target)

        with patch.object(Path, "rename", fake_rename):
            result = execute_organization_plan(
                plan.moves, folder=str(self.root), db_path=self.db_path
            )

        self.assertEqual(result.status, "COMPLETED")
        self.assertEqual(len(seen_temps), 1)
        self.assertFalse(src.exists())
        final_dest = Path(result.items[0].destination)
        self.assertEqual(final_dest.name, "cross (1).pdf")
        self.assertEqual(final_dest.read_bytes(), b"cross-volume-payload-12345")
        self.assertEqual(existing_dest.read_bytes(), b"existing-doc")

        # No leftover staging temp files
        leftover_tmps = list((self.root / "Documents").glob(".homing_tmp_*"))
        self.assertEqual(leftover_tmps, [])

        db_item = get_transaction_items(result.transaction_id, db_path=self.db_path)[0]
        self.assertEqual(db_item["file_sha256"], expected_hash)
        self.assertIsNone(db_item["temp_path"])

    def test_13_cross_volume_sha256_mismatch_preserves_source(self) -> None:
        src = self._make_file("important.pdf", b"exact-bytes-1234")
        report = scan_folder(str(self.root))
        plan = create_organization_plan(report)

        orig_rename = Path.rename

        def force_exdev(self_path: Path, target: Path):
            if self_path.resolve(strict=False) == src.resolve(strict=False):
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return orig_rename(self_path, target)

        def corrupt_copy(src_str: str, dst_str: str):
            # Same length, corrupted content -> size passes, SHA-256 must catch it
            Path(dst_str).write_bytes(b"CORRUPTED!!12345")
            return dst_str

        with (
            patch.object(Path, "rename", force_exdev),
            patch("core.organizer.shutil.copy2", side_effect=corrupt_copy),
        ):
            result = execute_organization_plan(
                plan.moves, folder=str(self.root), db_path=self.db_path
            )

        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.failed_files, 1)
        self.assertIn("SHA-256", result.items[0].error or "")
        # Original file preserved untouched, destination never published, temp cleaned
        self.assertTrue(src.is_file())
        self.assertEqual(src.read_bytes(), b"exact-bytes-1234")
        self.assertFalse((self.root / "Documents" / "important.pdf").exists())
        self.assertEqual(list((self.root / "Documents").glob(".homing_tmp_*")), [])

    def test_14_crash_recovery_cross_volume_and_unverifiable_stages(self) -> None:
        # 1. Interrupted mid cross-volume copy (source intact, orphan temp present)
        src1 = self._make_file("copy_midflight.txt", b"hello")
        dst1 = self.root / "Documents" / "copy_midflight.txt"
        tmp1 = self._make_file("Documents/.homing_tmp_abc_copy_midflight.txt", b"he")

        # 2. Interrupted after source removal with matching size + SHA-256
        payload2 = b"verified-moved-bytes"
        dst2 = self._make_file("Documents/post_unlink.txt", payload2)
        src2 = self.root / "post_unlink.txt"
        hash2 = hashlib.sha256(payload2).hexdigest()

        # 3. Source missing, dest exists, but file_size is None -> MUST NOT guess
        dst3 = self._make_file("Documents/unknown_size.txt", b"mystery")
        src3 = self.root / "unknown_size.txt"

        # 4. Source missing, dest missing, temp exists -> AMBIGUOUS (never delete temp)
        src4 = self.root / "only_temp.txt"
        dst4 = self.root / "Documents" / "only_temp.txt"
        tmp4 = self._make_file("Documents/.homing_tmp_xyz_only_temp.txt", b"only-copy")

        tx_id, _ = create_transaction(
            operation_type="ORGANIZE",
            total_files=4,
            status="IN_PROGRESS",
            folder=str(self.root),
            items=[
                {
                    "source_path": str(src1),
                    "destination_path": str(dst1),
                    "status": "MOVING",
                    "file_size": 5,
                    "temp_path": str(tmp1),
                    "category": "Documents",
                },
                {
                    "source_path": str(src2),
                    "destination_path": str(dst2),
                    "status": "MOVING",
                    "file_size": len(payload2),
                    "file_sha256": hash2,
                    "category": "Documents",
                },
                {
                    "source_path": str(src3),
                    "destination_path": str(dst3),
                    "status": "MOVING",
                    "file_size": None,
                    "category": "Documents",
                },
                {
                    "source_path": str(src4),
                    "destination_path": str(dst4),
                    "status": "MOVING",
                    "file_size": 9,
                    "temp_path": str(tmp4),
                    "category": "Documents",
                },
            ],
            db_path=self.db_path,
        )

        summaries = recover_interrupted_transactions(db_path=self.db_path)
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0].new_status, "NEEDS_RECOVERY")
        self.assertEqual(summaries[0].reconciled_failed, 1)
        self.assertEqual(summaries[0].reconciled_moved, 1)
        self.assertEqual(summaries[0].ambiguous_count, 2)

        items = get_transaction_items(tx_id, db_path=self.db_path)
        self.assertEqual(
            [it["status"] for it in items],
            ["FAILED", "MOVED", "AMBIGUOUS", "AMBIGUOUS"],
        )
        # Orphan temp1 cleaned safely because src1 intact; tmp4 NOT deleted
        self.assertTrue(src1.is_file())
        self.assertFalse(tmp1.exists())
        self.assertTrue(tmp4.is_file())

        # Repeated startup recovery must be idempotent
        self.assertEqual(recover_interrupted_transactions(db_path=self.db_path), [])

    def test_15_undo_reverse_order_and_modified_or_missing_destination(self) -> None:
        self._make_file("first.txt", b"111")
        self._make_file("second.txt", b"222")
        self._make_file("third.txt", b"333")

        report = scan_folder(str(self.root))
        plan = create_organization_plan(report)
        org = execute_organization_plan(
            plan.moves, folder=str(self.root), db_path=self.db_path
        )

        # Modify first.txt after organisation; delete second.txt at destination
        first_dest = Path(org.items[0].destination)
        first_dest.write_bytes(b"USER_EDITED_CONTENT")
        second_dest = Path(org.items[1].destination)
        second_dest.unlink()

        session_undo = undo_transaction(
            org.transaction_id, db_path=self.db_path
        )
        # Reverse order: third.txt -> second.txt -> first.txt
        self.assertEqual(
            [it.filename for it in session_undo.items],
            ["third.txt", "second.txt", "first.txt"],
        )
        self.assertEqual(session_undo.status, "PARTIAL")
        self.assertEqual(session_undo.successful_files, 1)
        self.assertEqual(session_undo.failed_files, 2)

        # Modified file was preserved, never overwritten or discarded
        self.assertTrue(first_dest.is_file())
        self.assertEqual(first_dest.read_bytes(), b"USER_EDITED_CONTENT")
        self.assertIn("modified", (session_undo.items[2].error or "").lower())
        self.assertIn("no longer exists", (session_undo.items[1].error or "").lower())
        self.assertTrue((self.root / "third.txt").is_file())

        # Repeating undo when only modified/missing items remain fails cleanly for modified
        retry = undo_item(
            org.items[0].item_id, allow_modified=True, db_path=self.db_path
        )
        self.assertEqual(retry.status, "COMPLETED")
        self.assertEqual((self.root / "first.txt").read_bytes(), b"USER_EDITED_CONTENT")

    def test_16_path_traversal_reparse_point_and_stale_preview(self) -> None:
        outside = Path(self._temp_dir.name) / "outside_secret.txt"
        outside.write_bytes(b"outside")
        inside = self._make_file("normal.txt", b"initial")

        # Scan inside root so normal.txt has expected_size / expected_mtime_ns
        report = scan_folder(str(self.root))
        plan = create_organization_plan(report)

        # Mutate normal.txt after planning -> stale preview must be rejected
        inside.write_bytes(b"modified-after-scan")

        reparse_src = self._make_file("reparse.txt", b"link-data")

        crafted_moves = [
            plan.moves[0],  # stale normal.txt
            PlannedMove(
                filename="escape.txt",
                source=str(self._make_file("escape.txt", b"esc")),
                destination=str(self.root / ".." / "escaped.txt"),
                category="Documents",
                status="Ready for review",
            ),
            PlannedMove(
                filename="outside_secret.txt",
                source=str(outside),
                destination=str(self.root / "Documents" / "outside_secret.txt"),
                category="Documents",
                status="Ready for review",
            ),
            PlannedMove(
                filename="reparse.txt",
                source=str(reparse_src),
                destination=str(self.root / "Documents" / "reparse.txt"),
                category="Documents",
                status="Ready for review",
            ),
        ]

        orig_reparse_check = __import__("core.organizer", fromlist=["_is_symlink_or_reparse_point"])._is_symlink_or_reparse_point

        def fake_reparse(path: Path) -> bool:
            if path.resolve(strict=False) == reparse_src.resolve(strict=False):
                return True
            return orig_reparse_check(path)

        with patch("core.organizer._is_symlink_or_reparse_point", side_effect=fake_reparse):
            result = execute_organization_plan(
                crafted_moves, folder=str(self.root), db_path=self.db_path
            )

        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.successful_files, 0)
        self.assertIn("rescan required", (result.items[0].error or "").lower())
        self.assertIn("escapes", (result.items[1].error or "").lower())
        self.assertIn("escapes", (result.items[2].error or "").lower())
        self.assertIn("reparse", (result.items[3].error or "").lower())
        self.assertFalse((Path(self._temp_dir.name) / "escaped.txt").exists())
        self.assertTrue(outside.is_file())
        self.assertTrue(inside.is_file())
        self.assertTrue(reparse_src.is_file())

    def test_17_scanner_and_planner_on_isolated_temp_dir(self) -> None:
        self._make_file("photo.png", b"img")
        self._make_file("notes.pdf", b"doc")
        self._make_file("api_token_backup.txt", b"secret")
        self._make_file("Nested/ignore_me.txt", b"nested")

        report = scan_folder(str(self.root))
        plan = create_organization_plan(report)

        self.assertEqual(report.total_files, 3)
        self.assertEqual(plan.total_files, 2)
        self.assertEqual(len(plan.skipped), 1)
        self.assertTrue((self.root / "Nested" / "ignore_me.txt").is_file())

    def _create_short_path_workspace(self, name: str = "very_long_windows_workspace_name") -> tuple[Path, str]:
        if os.name != "nt":
            self.skipTest("Windows-only 8.3 short path test")
        long_dir = (Path(self._temp_dir.name) / name)
        long_dir.mkdir(parents=True, exist_ok=True)
        long_dir = long_dir.resolve()
        buf = ctypes.create_unicode_buffer(1024)
        rc = ctypes.windll.kernel32.GetShortPathNameW(str(long_dir), buf, len(buf))
        short_path = buf.value if rc > 0 else ""
        if not short_path or short_path.casefold() == str(long_dir).casefold():
            self.skipTest("8.3 short-name generation is unavailable on this volume")
        return long_dir, short_path

    @unittest.skipUnless(os.name == "nt", "Windows-only 8.3 short path test")
    def test_18_windows_short_path_scan_organize_and_undo(self) -> None:
        long_root, short_root = self._create_short_path_workspace()
        (long_root / "doc.pdf").write_bytes(b"pdf-bytes")
        (long_root / "pic.png").write_bytes(b"png-bytes")

        report = scan_folder(short_root)
        plan = create_organization_plan(report)
        self.assertEqual(plan.total_files, 2)

        org = execute_organization_plan(
            plan.moves, folder=short_root, db_path=self.db_path
        )
        self.assertEqual(org.status, "COMPLETED")
        self.assertEqual(org.successful_files, 2)
        self.assertTrue((long_root / "Documents" / "doc.pdf").is_file())
        self.assertTrue((long_root / "Images" / "pic.png").is_file())

        undo_res = undo_transaction(org.transaction_id, db_path=self.db_path)
        self.assertEqual(undo_res.status, "COMPLETED")
        self.assertEqual(undo_res.successful_files, 2)
        self.assertTrue((long_root / "doc.pdf").is_file())
        self.assertTrue((long_root / "pic.png").is_file())

    @unittest.skipUnless(os.name == "nt", "Windows-only 8.3 short path test")
    def test_19_windows_short_path_category_override(self) -> None:
        long_root, short_root = self._create_short_path_workspace("short_override_workspace_dir")
        shot_long = long_root / "Screenshot 2026.png"
        shot_long.write_bytes(b"png-shot")
        shot_short = str(Path(short_root) / "Screenshot 2026.png")

        report = scan_folder(short_root)
        plan = create_organization_plan(
            report,
            category_overrides={shot_short: "Work/Captures"},
        )
        self.assertEqual(len(plan.moves), 1)
        self.assertEqual(plan.moves[0].category, "Work/Captures")

        org = execute_organization_plan(
            plan.moves, folder=short_root, db_path=self.db_path
        )
        self.assertEqual(org.status, "COMPLETED")
        self.assertTrue((long_root / "Work" / "Captures" / "Screenshot 2026.png").is_file())

        undo_res = undo_transaction(org.transaction_id, db_path=self.db_path)
        self.assertEqual(undo_res.status, "COMPLETED")
        self.assertTrue(shot_long.is_file())

    @unittest.skipUnless(os.name == "nt", "Windows-only 8.3 short path security test")
    def test_20_windows_short_path_traversal_outside_junction_and_api_failure(self) -> None:
        from core.organizer import _validate_within_root

        long_root, short_root = self._create_short_path_workspace("short_security_workspace_dir")
        inside = long_root / "safe_file.txt"
        inside.write_bytes(b"safe")
        outside = Path(self._temp_dir.name).resolve() / "outside_secret.txt"
        outside.write_bytes(b"outside")

        # Create a real directory junction inside root pointing to an inner directory
        real_inner = long_root / "RealInner"
        real_inner.mkdir()
        junc_dir = long_root / "JunctionLink"
        mklink = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junc_dir), str(real_inner)],
            capture_output=True,
            text=True,
        )
        if mklink.returncode != 0:
            self.skipTest(f"Unable to create directory junction: {mklink.stderr.strip()}")
        (real_inner / "linked.txt").write_bytes(b"via-junction")

        moves = [
            PlannedMove(
                filename="safe_file.txt",
                source=str(inside),
                destination=str(Path(short_root) / ".." / "escaped.txt"),
                category="Documents",
                status="Ready for review",
            ),
            PlannedMove(
                filename="outside_secret.txt",
                source=str(outside),
                destination=str(Path(short_root) / "Documents" / "outside_secret.txt"),
                category="Documents",
                status="Ready for review",
            ),
            PlannedMove(
                filename="linked.txt",
                source=str(Path(short_root) / "JunctionLink" / "linked.txt"),
                destination=str(Path(short_root) / "Documents" / "linked.txt"),
                category="Documents",
                status="Ready for review",
            ),
            PlannedMove(
                filename="safe_file.txt",
                source=str(inside),
                destination=str(Path(short_root) / "JunctionLink" / "safe_file.txt"),
                category="JunctionLink",
                status="Ready for review",
            ),
        ]

        res = execute_organization_plan(moves, folder=short_root, db_path=self.db_path)
        self.assertEqual(res.status, "FAILED")
        self.assertEqual(res.successful_files, 0)
        for item in res.items:
            self.assertIn("escapes", (item.error or "").lower())
        self.assertTrue(inside.is_file())
        self.assertTrue(outside.is_file())
        self.assertFalse((long_root.parent / "escaped.txt").exists())

        # Failed GetLongPathNameW normalization must fail closed (never allow move)
        class _FailingKernel32:
            class _Fn:
                argtypes = None
                restype = None

                def __call__(self, *args):
                    return 0

            GetLongPathNameW = _Fn()

        with patch("core.organizer.ctypes.WinDLL", return_value=_FailingKernel32()):
            self.assertFalse(_validate_within_root(inside, Path(short_root)))

    @unittest.skipUnless(os.name == "nt", "Windows-only path casing test")
    def test_21_windows_mixed_drive_and_directory_casing(self) -> None:
        self._make_file("mixed_case.pdf", b"case-data")
        resolved_root = str(self.root.resolve())
        drive, rest = os.path.splitdrive(resolved_root)
        mixed_root = drive.lower() + rest.swapcase()

        report = scan_folder(str(self.root))
        plan = create_organization_plan(
            report,
            category_overrides={
                str(Path(mixed_root) / "mixed_case.pdf"): "Custom/CaseTest"
            },
        )
        self.assertEqual(plan.moves[0].category, "Custom/CaseTest")

        org = execute_organization_plan(
            plan.moves, folder=mixed_root, db_path=self.db_path
        )
        self.assertEqual(org.status, "COMPLETED")
        self.assertTrue((self.root / "Custom" / "CaseTest" / "mixed_case.pdf").is_file())

        undo_res = undo_transaction(org.transaction_id, db_path=self.db_path)
        self.assertEqual(undo_res.status, "COMPLETED")
        self.assertTrue((self.root / "mixed_case.pdf").is_file())

    def test_22_non_windows_abspath_fallback_preserves_containment(self) -> None:
        from core.organizer import _abspath_long_no_follow, _validate_within_root

        inside = self._make_file("posix_like.txt", b"ok")
        outside = Path(self._temp_dir.name) / "outside_posix.txt"
        outside.write_bytes(b"no")

        with patch("core.organizer.sys.platform", "linux"):
            self.assertEqual(_abspath_long_no_follow(inside), Path(os.path.abspath(str(inside))))
            self.assertTrue(_validate_within_root(inside.resolve(), self.root.resolve()))
            self.assertFalse(_validate_within_root(outside.resolve(), self.root.resolve()))
            self.assertFalse(_validate_within_root(self.root / ".." / "escape.txt", self.root))

    @unittest.skipUnless(os.name == "nt", "Windows-only directory junction test")
    def test_23_ancestor_junction_allowed_while_internal_outside_and_root_junctions_blocked(self) -> None:
        from core.organizer import _validate_within_root

        base = Path(self._temp_dir.name).resolve()
        real_base = base / "real_base"
        real_workspace = real_base / "ApprovedWorkspace"
        real_workspace.mkdir(parents=True)
        real_outside = base / "real_outside"
        real_outside.mkdir()

        alias_parent = base / "alias_parent"
        mklink_parent = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(alias_parent), str(real_base)],
            capture_output=True,
            text=True,
        )
        if mklink_parent.returncode != 0:
            self.skipTest(f"Unable to create ancestor junction: {mklink_parent.stderr.strip()}")

        alias_root = alias_parent / "ApprovedWorkspace"
        doc = real_workspace / "doc.pdf"
        doc.write_bytes(b"pdf-payload")
        shot = real_workspace / "Screenshot 2026.png"
        shot.write_bytes(b"png-payload")

        # 1. Legitimate scan/plan/organize/undo when approved root is beneath an ancestor junction
        report = scan_folder(str(alias_root))
        plan = create_organization_plan(
            report,
            category_overrides={str(alias_root / "Screenshot 2026.png"): "Work/Captures"},
        )
        self.assertEqual(plan.total_files, 2)
        by_name = {m.filename: m for m in plan.moves}
        self.assertEqual(by_name["Screenshot 2026.png"].category, "Work/Captures")

        org = execute_organization_plan(
            plan.moves, folder=str(alias_root), db_path=self.db_path
        )
        self.assertEqual(org.status, "COMPLETED")
        self.assertEqual(org.successful_files, 2)
        self.assertTrue((real_workspace / "Documents" / "doc.pdf").is_file())
        self.assertTrue((real_workspace / "Work" / "Captures" / "Screenshot 2026.png").is_file())

        undo_res = undo_transaction(org.transaction_id, db_path=self.db_path)
        self.assertEqual(undo_res.status, "COMPLETED")
        self.assertTrue(doc.is_file())
        self.assertTrue(shot.is_file())

        # 2. Internal junction (inside ApprovedWorkspace -> inner dir) must still be blocked
        inner_target = real_workspace / "InnerTarget"
        inner_target.mkdir()
        (inner_target / "inner.txt").write_bytes(b"inner")
        internal_junc = real_workspace / "InternalJunc"
        mklink_inner = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(internal_junc), str(inner_target)],
            capture_output=True,
            text=True,
        )
        if mklink_inner.returncode != 0:
            self.skipTest(f"Unable to create internal junction: {mklink_inner.stderr.strip()}")

        # 3. Outside-root junction (inside ApprovedWorkspace -> real_outside) must be blocked
        outside_secret = real_outside / "secret.txt"
        outside_secret.write_bytes(b"top-secret")
        outside_junc = real_workspace / "OutsideJunc"
        mklink_out = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(outside_junc), str(real_outside)],
            capture_output=True,
            text=True,
        )
        if mklink_out.returncode != 0:
            self.skipTest(f"Unable to create outside-root junction: {mklink_out.stderr.strip()}")

        # Verify containment helper rejects every unsafe path even under ancestor junction
        self.assertFalse(_validate_within_root(alias_root / "InternalJunc" / "inner.txt", alias_root))
        self.assertFalse(_validate_within_root(real_workspace / "InternalJunc" / "inner.txt", alias_root))
        self.assertFalse(_validate_within_root(alias_root / "OutsideJunc" / "secret.txt", alias_root))
        self.assertFalse(_validate_within_root(real_workspace / "OutsideJunc" / "secret.txt", alias_root))
        self.assertFalse(_validate_within_root(outside_secret, alias_root))
        self.assertFalse(_validate_within_root(alias_root / ".." / "escape.txt", alias_root))
        self.assertFalse(_validate_within_root(real_workspace / ".." / "escape.txt", alias_root))
        # Junction itself as approved root must remain rejected
        self.assertFalse(_validate_within_root(alias_parent / "ApprovedWorkspace" / "doc.pdf", alias_parent))
        # Path routed through external alias junction when root is direct real_workspace must be rejected
        self.assertFalse(_validate_within_root(alias_root / "doc.pdf", real_workspace))

        unsafe_moves = [
            PlannedMove(
                filename="inner.txt",
                source=str(real_workspace / "InternalJunc" / "inner.txt"),
                destination=str(real_workspace / "Documents" / "inner.txt"),
                category="Documents",
                status="Ready for review",
            ),
            PlannedMove(
                filename="secret.txt",
                source=str(alias_root / "OutsideJunc" / "secret.txt"),
                destination=str(alias_root / "Documents" / "secret.txt"),
                category="Documents",
                status="Ready for review",
            ),
            PlannedMove(
                filename="doc.pdf",
                source=str(doc),
                destination=str(alias_root / ".." / "escaped.pdf"),
                category="Documents",
                status="Ready for review",
            ),
        ]
        blocked = execute_organization_plan(unsafe_moves, folder=str(alias_root), db_path=self.db_path)
        self.assertEqual(blocked.status, "FAILED")
        self.assertEqual(blocked.successful_files, 0)
        for outcome in blocked.items:
            self.assertIn("escapes", (outcome.error or "").lower())
        self.assertTrue(doc.is_file())
        self.assertTrue(outside_secret.is_file())
        self.assertFalse((real_base / "escaped.pdf").exists())
        self.assertFalse((alias_parent / "escaped.pdf").exists())

    def test_24_ancestor_symlink_allowed_while_internal_and_outside_symlinks_blocked(self) -> None:
        from core.organizer import _validate_within_root

        base = Path(self._temp_dir.name).resolve()
        real_base = base / "sym_real_base"
        real_workspace = real_base / "ApprovedWorkspace"
        real_workspace.mkdir(parents=True)
        real_outside = base / "sym_real_outside"
        real_outside.mkdir()

        alias_parent = base / "sym_alias_parent"
        try:
            alias_parent.symlink_to(real_base, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Directory symlinks unavailable in current environment: {exc}")

        alias_root = alias_parent / "ApprovedWorkspace"
        sample = real_workspace / "note.txt"
        sample.write_bytes(b"hello")

        report = scan_folder(str(alias_root))
        plan = create_organization_plan(report)
        org = execute_organization_plan(plan.moves, folder=str(alias_root), db_path=self.db_path)
        self.assertEqual(org.status, "COMPLETED")
        undo_res = undo_transaction(org.transaction_id, db_path=self.db_path)
        self.assertEqual(undo_res.status, "COMPLETED")

        inner_target = real_workspace / "InnerDir"
        inner_target.mkdir()
        (inner_target / "inner.txt").write_bytes(b"inner")
        (real_workspace / "InternalSym").symlink_to(inner_target, target_is_directory=True)
        (real_outside / "secret.txt").write_bytes(b"secret")
        (real_workspace / "OutsideSym").symlink_to(real_outside, target_is_directory=True)

        self.assertFalse(_validate_within_root(real_workspace / "InternalSym" / "inner.txt", alias_root))
        self.assertFalse(_validate_within_root(real_workspace / "OutsideSym" / "secret.txt", alias_root))
        self.assertFalse(_validate_within_root(real_outside / "secret.txt", alias_root))
        self.assertFalse(_validate_within_root(alias_root / ".." / "escape.txt", alias_root))
        self.assertFalse(_validate_within_root(alias_root / "note.txt", alias_parent))


if __name__ == "__main__":
    unittest.main()
