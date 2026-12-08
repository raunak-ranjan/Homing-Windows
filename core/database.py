"""Persistent SQLite storage for Homing scan and activity history."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def is_frozen_app() -> bool:
    """Return True when running from a frozen executable bundle (e.g. PyInstaller)."""
    return bool(getattr(sys, "frozen", False))


def get_default_db_path() -> Path:
    """Resolve the active writable SQLite database path for dev or frozen execution.

    Priority:
    1. Explicit ``HOMING_DB_PATH`` environment variable override (when non-empty).
    2. Frozen Windows builds: ``%LOCALAPPDATA%\\Homing\\homing.db`` (fallback
       ``Path.home() / "AppData" / "Local" / "Homing" / "homing.db"``).
    3. Development mode: ``PROJECT_ROOT / "database" / "homing.db"``.
    """
    env_override = os.environ.get("HOMING_DB_PATH", "").strip()
    if env_override:
        return Path(env_override).expanduser()

    if is_frozen_app():
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        base_dir = (
            Path(local_app_data)
            if local_app_data
            else Path.home() / "AppData" / "Local"
        )
        return base_dir / "Homing" / "homing.db"

    return PROJECT_ROOT / "database" / "homing.db"


DEFAULT_DB_PATH = get_default_db_path()

VALID_EVENT_TYPES = (
    "SCAN_COMPLETED",
    "SCAN_FAILED",
    "PLAN_GENERATED",
    "ORGANIZATION_STARTED",
    "ORGANIZATION_COMPLETED",
    "ORGANIZATION_FAILED",
    "UNDO_COMPLETED",
)


class DatabaseError(Exception):
    """Raised when a database operation fails."""


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO 8601 format."""
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _resolve_db_path(db_path: Path | str | None = None) -> Path:
    """Resolve the SQLite database path and ensure its directory exists."""
    path = Path(db_path) if db_path is not None else get_default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def get_connection(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with foreign keys and row mapping enabled."""
    resolved_path = _resolve_db_path(db_path)
    try:
        conn = sqlite3.connect(str(resolved_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn
    except (sqlite3.Error, OSError) as error:
        raise DatabaseError(
            f"Unable to connect to database at '{resolved_path}': {error}"
        ) from error


def initialize_database(db_path: Path | str | None = None) -> Path:
    """Create the database file, required tables, and indexes if missing."""
    resolved_path = _resolve_db_path(db_path)
    try:
        with closing(get_connection(resolved_path)) as conn:
            with conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS scans (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        scanned_at TEXT NOT NULL,
                        folder TEXT NOT NULL,
                        total_files INTEGER NOT NULL DEFAULT 0 CHECK (total_files >= 0),
                        total_size INTEGER NOT NULL DEFAULT 0 CHECK (total_size >= 0),
                        ready_files INTEGER NOT NULL DEFAULT 0 CHECK (ready_files >= 0),
                        skipped_files INTEGER NOT NULL DEFAULT 0 CHECK (skipped_files >= 0),
                        status TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        scan_id INTEGER NULL,
                        created_at TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        source TEXT NULL,
                        destination TEXT NULL,
                        status TEXT NOT NULL,
                        details TEXT NULL,
                        FOREIGN KEY (scan_id) REFERENCES scans(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS organization_transactions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT NOT NULL,
                        operation_type TEXT NOT NULL,
                        status TEXT NOT NULL,
                        total_files INTEGER NOT NULL DEFAULT 0 CHECK (total_files >= 0),
                        successful_files INTEGER NOT NULL DEFAULT 0 CHECK (successful_files >= 0),
                        failed_files INTEGER NOT NULL DEFAULT 0 CHECK (failed_files >= 0),
                        details TEXT NULL,
                        scan_id INTEGER NULL,
                        folder TEXT NULL,
                        updated_at TEXT NULL
                    );

                    CREATE TABLE IF NOT EXISTS transaction_items (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        transaction_id INTEGER NOT NULL,
                        source_path TEXT NOT NULL,
                        destination_path TEXT NOT NULL,
                        status TEXT NOT NULL,
                        error_message TEXT NULL,
                        file_size INTEGER NULL,
                        file_mtime_ns INTEGER NULL,
                        file_sha256 TEXT NULL,
                        temp_path TEXT NULL,
                        category TEXT NULL,
                        updated_at TEXT NULL,
                        FOREIGN KEY (transaction_id)
                            REFERENCES organization_transactions(id)
                            ON DELETE CASCADE
                    );

                    CREATE INDEX IF NOT EXISTS idx_scans_scanned_at
                        ON scans(scanned_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_scans_status
                        ON scans(status);

                    CREATE INDEX IF NOT EXISTS idx_events_scan_id
                        ON events(scan_id);
                    CREATE INDEX IF NOT EXISTS idx_events_created_at
                        ON events(created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_events_type_status
                        ON events(event_type, status);

                    CREATE INDEX IF NOT EXISTS idx_transactions_created_at
                        ON organization_transactions(created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_transaction_items_tx_id
                        ON transaction_items(transaction_id);
                    CREATE INDEX IF NOT EXISTS idx_transaction_items_status
                        ON transaction_items(status);

                    CREATE TABLE IF NOT EXISTS organization_rules (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        priority INTEGER NOT NULL DEFAULT 100,
                        enabled INTEGER NOT NULL DEFAULT 1,
                        extension TEXT NULL,
                        name_pattern TEXT NULL,
                        min_size_bytes INTEGER NULL,
                        max_size_bytes INTEGER NULL,
                        source_category TEXT NULL,
                        target_category TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_rules_priority
                        ON organization_rules(priority ASC, id ASC);
                    """
                )
                _ensure_column_migrations(conn)
        return resolved_path
    except DatabaseError:
        raise
    except (sqlite3.Error, OSError) as error:
        raise DatabaseError(f"Failed to initialize database: {error}") from error


def _ensure_column_migrations(conn: sqlite3.Connection) -> None:
    """Safely add 0.4.0 metadata columns to existing 0.3.0 databases."""
    migrations = {
        "organization_transactions": {
            "scan_id": "INTEGER NULL",
            "folder": "TEXT NULL",
            "updated_at": "TEXT NULL",
        },
        "transaction_items": {
            "file_size": "INTEGER NULL",
            "file_mtime_ns": "INTEGER NULL",
            "file_sha256": "TEXT NULL",
            "temp_path": "TEXT NULL",
            "category": "TEXT NULL",
            "updated_at": "TEXT NULL",
        },
    }
    for table, columns in migrations.items():
        existing = {
            row["name"]
            for row in conn.execute(f"PRAGMA table_info({table});").fetchall()
        }
        for col_name, col_def in columns.items():
            if col_name not in existing:
                conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def};"
                )


def _validate_non_negative_int(value: int, field_name: str) -> int:
    """Validate that an integer metric is non-negative."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer.")
    return value


def _insert_scan(
    conn: sqlite3.Connection,
    folder: str,
    total_files: int,
    total_size: int,
    ready_files: int,
    skipped_files: int,
    status: str,
    scanned_at: str | None = None,
) -> int:
    """Insert a scan record using an active connection and return its ID."""
    clean_folder = (folder or "").strip()
    if not clean_folder:
        raise ValueError("folder must be a non-empty string.")

    clean_status = (status or "").strip()
    if not clean_status:
        raise ValueError("status must be a non-empty string.")

    total_files = _validate_non_negative_int(total_files, "total_files")
    total_size = _validate_non_negative_int(total_size, "total_size")
    ready_files = _validate_non_negative_int(ready_files, "ready_files")
    skipped_files = _validate_non_negative_int(skipped_files, "skipped_files")

    timestamp = scanned_at or utc_now_iso()

    cursor = conn.execute(
        """
        INSERT INTO scans (
            scanned_at,
            folder,
            total_files,
            total_size,
            ready_files,
            skipped_files,
            status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            timestamp,
            clean_folder,
            total_files,
            total_size,
            ready_files,
            skipped_files,
            clean_status,
        ),
    )
    return int(cursor.lastrowid)


def _insert_event(
    conn: sqlite3.Connection,
    event_type: str,
    status: str,
    scan_id: int | None = None,
    source: str | None = None,
    destination: str | None = None,
    details: str | None = None,
    created_at: str | None = None,
) -> int:
    """Insert an activity event using an active connection and return its ID."""
    clean_type = (event_type or "").strip()
    if not clean_type:
        raise ValueError("event_type must be a non-empty string.")

    clean_status = (status or "").strip()
    if not clean_status:
        raise ValueError("status must be a non-empty string.")

    timestamp = created_at or utc_now_iso()

    cursor = conn.execute(
        """
        INSERT INTO events (
            scan_id,
            created_at,
            event_type,
            source,
            destination,
            status,
            details
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            scan_id,
            timestamp,
            clean_type,
            source,
            destination,
            clean_status,
            details,
        ),
    )
    return int(cursor.lastrowid)


def record_scan(
    folder: str,
    total_files: int,
    total_size: int,
    ready_files: int,
    skipped_files: int,
    status: str = "COMPLETED",
    scanned_at: str | None = None,
    db_path: Path | str | None = None,
) -> int:
    """Persist a scan record in SQLite and return the created scan ID."""
    try:
        with closing(get_connection(db_path)) as conn:
            with conn:
                return _insert_scan(
                    conn=conn,
                    folder=folder,
                    total_files=total_files,
                    total_size=total_size,
                    ready_files=ready_files,
                    skipped_files=skipped_files,
                    status=status,
                    scanned_at=scanned_at,
                )
    except (ValueError, DatabaseError):
        raise
    except sqlite3.Error as error:
        raise DatabaseError(f"Failed to record scan: {error}") from error


def record_event(
    event_type: str,
    status: str,
    scan_id: int | None = None,
    source: str | None = None,
    destination: str | None = None,
    details: str | None = None,
    created_at: str | None = None,
    db_path: Path | str | None = None,
) -> int:
    """Persist an activity event in SQLite and return the created event ID."""
    try:
        with closing(get_connection(db_path)) as conn:
            with conn:
                return _insert_event(
                    conn=conn,
                    event_type=event_type,
                    status=status,
                    scan_id=scan_id,
                    source=source,
                    destination=destination,
                    details=details,
                    created_at=created_at,
                )
    except (ValueError, DatabaseError, sqlite3.IntegrityError):
        raise
    except sqlite3.Error as error:
        raise DatabaseError(f"Failed to record event: {error}") from error


def record_scan_with_event(
    folder: str,
    total_files: int,
    total_size: int,
    ready_files: int,
    skipped_files: int,
    scan_status: str,
    event_type: str,
    event_details: str | None = None,
    timestamp: str | None = None,
    db_path: Path | str | None = None,
) -> tuple[int, int]:
    """Atomically record a scan and its corresponding activity event."""
    occurred_at = timestamp or utc_now_iso()
    try:
        with closing(get_connection(db_path)) as conn:
            with conn:
                scan_id = _insert_scan(
                    conn=conn,
                    folder=folder,
                    total_files=total_files,
                    total_size=total_size,
                    ready_files=ready_files,
                    skipped_files=skipped_files,
                    status=scan_status,
                    scanned_at=occurred_at,
                )
                event_id = _insert_event(
                    conn=conn,
                    event_type=event_type,
                    status=scan_status,
                    scan_id=scan_id,
                    source=folder,
                    destination=None,
                    details=event_details,
                    created_at=occurred_at,
                )
                return scan_id, event_id
    except (ValueError, DatabaseError, sqlite3.IntegrityError):
        raise
    except sqlite3.Error as error:
        raise DatabaseError(
            f"Failed to record scan and event: {error}"
        ) from error


def get_recent_scans(
    limit: int = 50,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Return recent scan records ordered newest first."""
    safe_limit = max(1, int(limit))
    try:
        with closing(get_connection(db_path)) as conn:
            rows = conn.execute(
                """
                SELECT
                    id,
                    scanned_at,
                    folder,
                    total_files,
                    total_size,
                    ready_files,
                    skipped_files,
                    status
                FROM scans
                ORDER BY scanned_at DESC, id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            return [dict(row) for row in rows]
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(f"Failed to fetch recent scans: {error}") from error


def get_scan_by_id(
    scan_id: int,
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    """Return a single scan record by ID, or None if not found."""
    if isinstance(scan_id, bool) or not isinstance(scan_id, int) or scan_id <= 0:
        return None

    try:
        with closing(get_connection(db_path)) as conn:
            row = conn.execute(
                """
                SELECT
                    id,
                    scanned_at,
                    folder,
                    total_files,
                    total_size,
                    ready_files,
                    skipped_files,
                    status
                FROM scans
                WHERE id = ?
                """,
                (scan_id,),
            ).fetchone()
            return dict(row) if row is not None else None
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(f"Failed to fetch scan {scan_id}: {error}") from error


def get_recent_events(
    limit: int = 100,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Return recent activity events ordered newest first."""
    safe_limit = max(1, int(limit))
    try:
        with closing(get_connection(db_path)) as conn:
            rows = conn.execute(
                """
                SELECT
                    id,
                    scan_id,
                    created_at,
                    event_type,
                    source,
                    destination,
                    status,
                    details
                FROM events
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            return [dict(row) for row in rows]
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(f"Failed to fetch recent events: {error}") from error


def get_recent_transactions(
    limit: int = 50,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Return recent organization transactions ordered newest first."""
    safe_limit = max(1, int(limit))
    try:
        with closing(get_connection(db_path)) as conn:
            rows = conn.execute(
                """
                SELECT
                    id,
                    created_at,
                    operation_type,
                    status,
                    total_files,
                    successful_files,
                    failed_files,
                    details,
                    scan_id,
                    folder,
                    updated_at
                FROM organization_transactions
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            return [dict(row) for row in rows]
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(
            f"Failed to fetch recent transactions: {error}"
        ) from error


def create_transaction(
    operation_type: str,
    total_files: int,
    status: str = "IN_PROGRESS",
    details: str | None = None,
    scan_id: int | None = None,
    folder: str | None = None,
    items: list[dict[str, Any]] | None = None,
    created_at: str | None = None,
    db_path: Path | str | None = None,
) -> tuple[int, list[int]]:
    """Create a transaction and optional initial transaction items atomically."""
    clean_op = (operation_type or "").strip()
    if not clean_op:
        raise ValueError("operation_type must be a non-empty string.")
    clean_status = (status or "").strip()
    if not clean_status:
        raise ValueError("status must be a non-empty string.")
    total_files = _validate_non_negative_int(total_files, "total_files")
    now = created_at or utc_now_iso()

    try:
        with closing(get_connection(db_path)) as conn:
            with conn:
                cursor = conn.execute(
                    """
                    INSERT INTO organization_transactions (
                        created_at,
                        operation_type,
                        status,
                        total_files,
                        successful_files,
                        failed_files,
                        details,
                        scan_id,
                        folder,
                        updated_at
                    )
                    VALUES (?, ?, ?, ?, 0, 0, ?, ?, ?, ?)
                    """,
                    (
                        now,
                        clean_op,
                        clean_status,
                        total_files,
                        details,
                        scan_id,
                        folder,
                        now,
                    ),
                )
                tx_id = int(cursor.lastrowid)
                item_ids: list[int] = []
                for item in items or []:
                    item_cursor = conn.execute(
                        """
                        INSERT INTO transaction_items (
                            transaction_id,
                            source_path,
                            destination_path,
                            status,
                            error_message,
                            file_size,
                            file_mtime_ns,
                            file_sha256,
                            temp_path,
                            category,
                            updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            tx_id,
                            str(item["source_path"]),
                            str(item["destination_path"]),
                            str(item.get("status", "PENDING")),
                            item.get("error_message"),
                            item.get("file_size"),
                            item.get("file_mtime_ns"),
                            item.get("file_sha256"),
                            item.get("temp_path"),
                            item.get("category"),
                            now,
                        ),
                    )
                    item_ids.append(int(item_cursor.lastrowid))
                return tx_id, item_ids
    except (ValueError, DatabaseError):
        raise
    except sqlite3.Error as error:
        raise DatabaseError(f"Failed to create transaction: {error}") from error


def update_transaction(
    transaction_id: int,
    status: str,
    successful_files: int | None = None,
    failed_files: int | None = None,
    details: str | None = None,
    db_path: Path | str | None = None,
) -> None:
    """Update a transaction's status, counters, and details."""
    clean_status = (status or "").strip()
    if not clean_status:
        raise ValueError("status must be a non-empty string.")
    now = utc_now_iso()

    try:
        with closing(get_connection(db_path)) as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE organization_transactions
                    SET
                        status = ?,
                        successful_files = COALESCE(?, successful_files),
                        failed_files = COALESCE(?, failed_files),
                        details = COALESCE(?, details),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_status,
                        successful_files,
                        failed_files,
                        details,
                        now,
                        transaction_id,
                    ),
                )
    except (ValueError, DatabaseError):
        raise
    except sqlite3.Error as error:
        raise DatabaseError(
            f"Failed to update transaction {transaction_id}: {error}"
        ) from error


def update_transaction_item(
    item_id: int,
    status: str,
    destination_path: str | None = None,
    error_message: str | None = None,
    clear_error: bool = False,
    file_size: int | None = None,
    file_mtime_ns: int | None = None,
    file_sha256: str | None = None,
    temp_path: str | None = None,
    clear_temp_path: bool = False,
    db_path: Path | str | None = None,
) -> None:
    """Update an individual transaction item's state and optional metadata."""
    clean_status = (status or "").strip()
    if not clean_status:
        raise ValueError("status must be a non-empty string.")
    now = utc_now_iso()

    try:
        with closing(get_connection(db_path)) as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE transaction_items
                    SET
                        status = ?,
                        destination_path = COALESCE(?, destination_path),
                        error_message = CASE
                            WHEN ? THEN NULL
                            WHEN ? IS NOT NULL THEN ?
                            ELSE error_message
                        END,
                        file_size = COALESCE(?, file_size),
                        file_mtime_ns = COALESCE(?, file_mtime_ns),
                        file_sha256 = COALESCE(?, file_sha256),
                        temp_path = CASE
                            WHEN ? THEN NULL
                            WHEN ? IS NOT NULL THEN ?
                            ELSE temp_path
                        END,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_status,
                        destination_path,
                        1 if clear_error else 0,
                        error_message,
                        error_message,
                        file_size,
                        file_mtime_ns,
                        file_sha256,
                        1 if clear_temp_path else 0,
                        temp_path,
                        temp_path,
                        now,
                        item_id,
                    ),
                )
    except (ValueError, DatabaseError):
        raise
    except sqlite3.Error as error:
        raise DatabaseError(
            f"Failed to update transaction item {item_id}: {error}"
        ) from error


def get_transaction_by_id(
    transaction_id: int,
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    """Return a single transaction by ID, or None if not found."""
    if (
        isinstance(transaction_id, bool)
        or not isinstance(transaction_id, int)
        or transaction_id <= 0
    ):
        return None

    try:
        with closing(get_connection(db_path)) as conn:
            row = conn.execute(
                """
                SELECT
                    id,
                    created_at,
                    operation_type,
                    status,
                    total_files,
                    successful_files,
                    failed_files,
                    details,
                    scan_id,
                    folder,
                    updated_at
                FROM organization_transactions
                WHERE id = ?
                """,
                (transaction_id,),
            ).fetchone()
            return dict(row) if row is not None else None
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(
            f"Failed to fetch transaction {transaction_id}: {error}"
        ) from error


def get_transaction_items(
    transaction_id: int,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Return all items belonging to a transaction ordered by item ID."""
    if (
        isinstance(transaction_id, bool)
        or not isinstance(transaction_id, int)
        or transaction_id <= 0
    ):
        return []

    try:
        with closing(get_connection(db_path)) as conn:
            rows = conn.execute(
                """
                SELECT
                    id,
                    transaction_id,
                    source_path,
                    destination_path,
                    status,
                    error_message,
                    file_size,
                    file_mtime_ns,
                    file_sha256,
                    temp_path,
                    category,
                    updated_at
                FROM transaction_items
                WHERE transaction_id = ?
                ORDER BY id ASC
                """,
                (transaction_id,),
            ).fetchall()
            return [dict(row) for row in rows]
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(
            f"Failed to fetch items for transaction {transaction_id}: {error}"
        ) from error


def get_transaction_item_by_id(
    item_id: int,
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    """Return a single transaction item by ID, or None if not found."""
    if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id <= 0:
        return None

    try:
        with closing(get_connection(db_path)) as conn:
            row = conn.execute(
                """
                SELECT
                    id,
                    transaction_id,
                    source_path,
                    destination_path,
                    status,
                    error_message,
                    file_size,
                    file_mtime_ns,
                    file_sha256,
                    temp_path,
                    category,
                    updated_at
                FROM transaction_items
                WHERE id = ?
                """,
                (item_id,),
            ).fetchone()
            return dict(row) if row is not None else None
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(
            f"Failed to fetch transaction item {item_id}: {error}"
        ) from error


def get_interrupted_transactions(
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Return transactions that are still IN_PROGRESS or NEEDS_RECOVERY."""
    try:
        with closing(get_connection(db_path)) as conn:
            rows = conn.execute(
                """
                SELECT
                    id,
                    created_at,
                    operation_type,
                    status,
                    total_files,
                    successful_files,
                    failed_files,
                    details,
                    scan_id,
                    folder,
                    updated_at
                FROM organization_transactions
                WHERE UPPER(status) IN ('IN_PROGRESS', 'NEEDS_RECOVERY')
                ORDER BY created_at DESC, id DESC
                """
            ).fetchall()
            return [dict(row) for row in rows]
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(
            f"Failed to fetch interrupted transactions: {error}"
        ) from error


def get_ambiguous_transaction_items(
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Return all transaction items marked AMBIGUOUS needing explicit resolution."""
    try:
        with closing(get_connection(db_path)) as conn:
            rows = conn.execute(
                """
                SELECT
                    ti.id,
                    ti.transaction_id,
                    ti.source_path,
                    ti.destination_path,
                    ti.status,
                    ti.error_message,
                    ti.file_size,
                    ti.file_mtime_ns,
                    ti.file_sha256,
                    ti.temp_path,
                    ti.category,
                    ti.updated_at,
                    ot.operation_type,
                    ot.folder
                FROM transaction_items ti
                JOIN organization_transactions ot
                    ON ot.id = ti.transaction_id
                WHERE UPPER(ti.status) = 'AMBIGUOUS'
                ORDER BY ti.id ASC
                """
            ).fetchall()
            return [dict(row) for row in rows]
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(
            f"Failed to fetch ambiguous items: {error}"
        ) from error


def get_history_summary(
    db_path: Path | str | None = None,
) -> dict[str, int]:
    """Return aggregate scan counters for the Activity History summary cards."""
    try:
        with closing(get_connection(db_path)) as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_scans,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN UPPER(status) IN ('COMPLETED', 'SUCCESS') THEN 1
                                ELSE 0
                            END
                        ),
                        0
                    ) AS successful_scans,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN UPPER(status) = 'FAILED' THEN 1
                                ELSE 0
                            END
                        ),
                        0
                    ) AS failed_scans,
                    COALESCE(SUM(total_files), 0) AS total_files_scanned
                FROM scans
                """
            ).fetchone()
            return {
                "total_scans": int(row["total_scans"]),
                "successful_scans": int(row["successful_scans"]),
                "failed_scans": int(row["failed_scans"]),
                "total_files_scanned": int(row["total_files_scanned"]),
            }
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(
            f"Failed to compute history summary: {error}"
        ) from error


def create_rule(
    name: str,
    target_category: str,
    *,
    priority: int = 100,
    enabled: bool = True,
    extension: str | None = None,
    name_pattern: str | None = None,
    min_size_bytes: int | None = None,
    max_size_bytes: int | None = None,
    source_category: str | None = None,
    db_path: Path | str | None = None,
) -> int:
    """Persist a custom organisation rule in SQLite and return its ID."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Rule name must be non-empty.")
    clean_target = (target_category or "").strip()
    if not clean_target:
        raise ValueError("Target category must be non-empty.")
    now = utc_now_iso()

    try:
        with closing(get_connection(db_path)) as conn:
            with conn:
                cursor = conn.execute(
                    """
                    INSERT INTO organization_rules (
                        name,
                        priority,
                        enabled,
                        extension,
                        name_pattern,
                        min_size_bytes,
                        max_size_bytes,
                        source_category,
                        target_category,
                        created_at,
                        updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_name,
                        int(priority),
                        1 if enabled else 0,
                        (extension or "").strip() or None,
                        (name_pattern or "").strip() or None,
                        min_size_bytes,
                        max_size_bytes,
                        (source_category or "").strip() or None,
                        clean_target,
                        now,
                        now,
                    ),
                )
                return int(cursor.lastrowid)
    except (ValueError, DatabaseError):
        raise
    except sqlite3.Error as error:
        raise DatabaseError(f"Failed to create rule: {error}") from error


def get_rules(
    enabled_only: bool = False,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Return custom organisation rules ordered by priority (lowest number first)."""
    query = """
        SELECT
            id,
            name,
            priority,
            enabled,
            extension,
            name_pattern,
            min_size_bytes,
            max_size_bytes,
            source_category,
            target_category,
            created_at,
            updated_at
        FROM organization_rules
    """
    if enabled_only:
        query += " WHERE enabled = 1"
    query += " ORDER BY priority ASC, id ASC"

    try:
        with closing(get_connection(db_path)) as conn:
            rows = conn.execute(query).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["enabled"] = bool(item["enabled"])
                result.append(item)
            return result
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(f"Failed to fetch rules: {error}") from error


def set_rule_enabled(
    rule_id: int,
    enabled: bool,
    db_path: Path | str | None = None,
) -> None:
    """Enable or disable a custom organisation rule."""
    now = utc_now_iso()
    try:
        with closing(get_connection(db_path)) as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE organization_rules
                    SET enabled = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (1 if enabled else 0, now, rule_id),
                )
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(f"Failed to update rule {rule_id}: {error}") from error


def delete_rule(
    rule_id: int,
    db_path: Path | str | None = None,
) -> None:
    """Delete a custom organisation rule by ID."""
    try:
        with closing(get_connection(db_path)) as conn:
            with conn:
                conn.execute(
                    "DELETE FROM organization_rules WHERE id = ?",
                    (rule_id,),
                )
    except DatabaseError:
        raise
    except sqlite3.Error as error:
        raise DatabaseError(f"Failed to delete rule {rule_id}: {error}") from error
