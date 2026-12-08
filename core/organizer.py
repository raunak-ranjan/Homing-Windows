"""Safe file organisation engine with write-ahead persistence, SHA-256 cross-volume verification, undo, and crash recovery."""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
import errno
import hashlib
import os
from pathlib import Path
import shutil
import stat
import sys
from typing import Any, Callable, Sequence
import uuid

from core.database import (
    create_transaction,
    get_interrupted_transactions,
    get_transaction_by_id,
    get_transaction_item_by_id,
    get_transaction_items,
    initialize_database,
    record_event,
    update_transaction,
    update_transaction_item,
)
from core.planner import PlannedMove, get_unique_destination, is_sensitive_file


VALID_RESOLUTIONS = ("keep_source", "keep_destination", "dismiss")
SHA256_RECORD_MAX_BYTES = 100 * 1024 * 1024  # 100 MB threshold for eager hashing
_HASH_CHUNK_BYTES = 1024 * 1024  # 1 MB streaming read buffer


@dataclass
class ItemOutcome:
    item_id: int
    filename: str
    source: str
    destination: str
    category: str
    status: str
    error: str | None = None


@dataclass
class OrganizationResult:
    transaction_id: int
    operation_type: str
    status: str
    total_files: int
    successful_files: int
    failed_files: int
    skipped_files: int
    items: list[ItemOutcome]
    details: str


@dataclass
class RecoverySummary:
    transaction_id: int
    previous_status: str
    new_status: str
    reconciled_moved: int
    reconciled_failed: int
    reconciled_skipped: int
    ambiguous_count: int
    details: str


def _compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest using bounded streaming reads."""
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _is_protected_file(file_path: Path) -> bool:
    """Defense-in-depth check for sensitive credential and environment files."""
    name = file_path.name.lower()
    if name == ".env" or name.startswith(".env."):
        return True
    return is_sensitive_file(file_path)


def _is_symlink_or_reparse_point(path: Path) -> bool:
    """Detect symlinks and Windows reparse points (junctions/mount points)."""
    try:
        if path.is_symlink():
            return True
        lstat = os.lstat(path)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        file_attrs = getattr(lstat, "st_file_attributes", 0)
        if reparse_flag and (file_attrs & reparse_flag):
            return True
    except OSError:
        return False
    return False


def _abspath_long_no_follow(path: Path) -> Path:
    """Return an absolute path with Windows 8.3 short segments expanded without following links."""
    abs_path = Path(os.path.abspath(str(path)))
    if sys.platform != "win32":
        return abs_path

    # Walk up to the deepest existing entry (lexists preserves symlinks/junctions)
    # so trailing not-yet-created subdirectories are kept intact while existing
    # 8.3 short segments are normalized to their long names.
    tail: list[str] = []
    current = abs_path
    while not os.path.lexists(current) and current != current.parent:
        tail.append(current.name)
        current = current.parent

    if not os.path.lexists(current):
        return abs_path

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetLongPathNameW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_uint32,
    ]
    kernel32.GetLongPathNameW.restype = ctypes.c_uint32

    buf_size = max(1024, len(str(current)) + 256)
    buf = ctypes.create_unicode_buffer(buf_size)
    rc = kernel32.GetLongPathNameW(str(current), buf, buf_size)
    if rc >= buf_size:
        buf = ctypes.create_unicode_buffer(rc + 1)
        rc = kernel32.GetLongPathNameW(str(current), buf, rc + 1)
    if rc == 0:
        raise ctypes.WinError(ctypes.get_last_error())

    normalized = Path(buf.value)
    for part in reversed(tail):
        normalized = normalized / part
    return normalized


def _validate_within_root(
    target: Path,
    root: Path,
    *,
    allow_root: bool = False,
) -> bool:
    """Ensure target stays inside root without traversal or reparse-point escape."""
    try:
        root_abs = _abspath_long_no_follow(root)
        target_abs = _abspath_long_no_follow(target)

        # The approved root itself must never be a symlink or reparse point.
        if _is_symlink_or_reparse_point(root_abs):
            return False

        root_resolved = root_abs.resolve(strict=False)
        if _is_symlink_or_reparse_point(root_resolved):
            return False

        if target_abs.is_relative_to(root_abs):
            base_root = root_abs
        elif (
            os.path.lexists(root_abs)
            and root_resolved != root_abs
            and target_abs.is_relative_to(root_resolved)
        ):
            # Allow paths already canonicalized past an ancestor symlink/junction
            # above root (e.g., from scan_folder().resolve()), while still checking
            # every segment inside root_resolved for internal reparse points.
            base_root = root_resolved
        else:
            return False

        if not allow_root and target_abs == base_root:
            return False

        # Check every existing segment inside the approved root for symlinks/reparse points.
        rel = target_abs.relative_to(base_root)
        current = base_root
        for part in rel.parts:
            current = current / part
            if os.path.lexists(current) and _is_symlink_or_reparse_point(current):
                return False

        target_resolved = target_abs.resolve(strict=False)
        if not target_resolved.is_relative_to(root_resolved):
            return False
        if not allow_root and target_resolved == root_resolved:
            return False
        return True
    except (OSError, ValueError):
        return False


def _safe_move_file(
    source: Path,
    destination: Path,
    reserved: set[str],
    base_destination: Path | None = None,
    expected_sha256: str | None = None,
    on_temp_created: Callable[[str], None] | None = None,
    on_published: Callable[[str], None] | None = None,
) -> Path:
    """Move a file safely with collision protection and verified cross-volume staging."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    candidate = destination
    fallback_base = base_destination or destination

    for _ in range(10):
        if candidate.exists() or str(candidate).casefold() in reserved:
            candidate = get_unique_destination(fallback_base, reserved)

        reserved.add(str(candidate).casefold())
        try:
            source.rename(candidate)
            return candidate
        except FileExistsError:
            candidate = get_unique_destination(fallback_base, reserved)
            continue
        except OSError as error:
            if error.errno != errno.EXDEV:
                raise

            # Cross-volume safe staging:
            # 1. Copy to tracked temp file in destination parent
            # 2. Verify size and SHA-256
            # 3. Atomically publish temp file to candidate (retry on collision)
            # 4. Only then remove source
            source_stat = source.stat()
            expected_size = source_stat.st_size
            source_hash = expected_sha256 or _compute_sha256(source)

            tmp_name = f".homing_tmp_{uuid.uuid4().hex}_{candidate.name}"
            tmp_path = candidate.parent / tmp_name
            if on_temp_created is not None:
                on_temp_created(str(tmp_path))

            published = False
            try:
                shutil.copy2(str(source), str(tmp_path))
                copied_size = tmp_path.stat().st_size
                if copied_size != expected_size:
                    raise OSError(
                        "Cross-volume copy size verification failed; original preserved."
                    )
                copied_hash = _compute_sha256(tmp_path)
                if copied_hash != source_hash:
                    raise OSError(
                        "Cross-volume SHA-256 verification failed; original preserved."
                    )

                for _ in range(10):
                    if candidate.exists():
                        candidate = get_unique_destination(fallback_base, reserved)
                        reserved.add(str(candidate).casefold())
                        continue
                    try:
                        tmp_path.rename(candidate)
                        published = True
                        break
                    except FileExistsError:
                        candidate = get_unique_destination(fallback_base, reserved)
                        reserved.add(str(candidate).casefold())
                        continue

                if not published:
                    raise FileExistsError(
                        f"Could not publish '{destination.name}' without overwriting."
                    )

                if on_published is not None:
                    on_published(str(candidate))

                source.unlink()
                return candidate
            finally:
                if not published and tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass

    raise FileExistsError(
        f"Could not find a free destination filename for '{destination.name}'."
    )


def _cleanup_empty_category_dir(category_dir: Path, root_dir: Path) -> None:
    """Remove empty category subfolders walking upward inside root_dir."""
    try:
        current = category_dir.resolve()
        resolved_root = root_dir.resolve()
        while current != resolved_root and current.is_relative_to(resolved_root):
            if current.is_dir() and not any(current.iterdir()):
                current.rmdir()
                current = current.parent
            else:
                break
    except OSError:
        pass


def execute_organization_plan(
    approved_moves: Sequence[PlannedMove],
    scan_id: int | None = None,
    folder: str | None = None,
    db_path: Path | str | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> OrganizationResult:
    """Execute only explicitly approved file moves with full SQLite tracking."""
    moves = list(approved_moves)
    if not moves:
        raise ValueError("No approved files provided for organisation.")

    initialize_database(db_path)

    root_folder = folder or str(Path(moves[0].source).parent)
    root_path = Path(root_folder)

    initial_items: list[dict[str, Any]] = []
    for move in moves:
        src_path = Path(move.source)
        file_size: int | None = None
        file_mtime_ns: int | None = None
        try:
            if src_path.is_file() and not _is_symlink_or_reparse_point(src_path):
                st = src_path.stat()
                file_size = st.st_size
                file_mtime_ns = st.st_mtime_ns
        except OSError:
            file_size = None
            file_mtime_ns = None

        initial_items.append(
            {
                "source_path": move.source,
                "destination_path": move.destination,
                "status": "PENDING",
                "file_size": file_size,
                "file_mtime_ns": file_mtime_ns,
                "category": move.category,
            }
        )

    tx_id, item_ids = create_transaction(
        operation_type="ORGANIZE",
        total_files=len(moves),
        status="IN_PROGRESS",
        details=f"Organising {len(moves)} approved file(s).",
        scan_id=scan_id,
        folder=root_folder,
        items=initial_items,
        db_path=db_path,
    )

    record_event(
        event_type="ORGANIZATION_STARTED",
        status="IN_PROGRESS",
        scan_id=scan_id,
        source=root_folder,
        details=f"Transaction #{tx_id}: started organising {len(moves)} approved file(s).",
        db_path=db_path,
    )

    reserved_destinations: set[str] = set()
    outcomes: list[ItemOutcome] = []
    successful_files = 0
    failed_files = 0
    skipped_files = 0
    total_moves = len(moves)

    for index, (move, item_id) in enumerate(zip(moves, item_ids), start=1):
        if progress_callback is not None:
            progress_callback(index, total_moves, move.filename)

        source = Path(move.source)
        destination = Path(move.destination)

        # Defense-in-depth sensitive file check
        if _is_protected_file(source) or _is_protected_file(destination):
            reason = "Blocked: potentially sensitive file"
            update_transaction_item(
                item_id, "SKIPPED", error_message=reason, db_path=db_path
            )
            skipped_files += 1
            outcomes.append(
                ItemOutcome(
                    item_id=item_id,
                    filename=move.filename,
                    source=move.source,
                    destination=move.destination,
                    category=move.category,
                    status="SKIPPED",
                    error=reason,
                )
            )
            continue

        # Symlink / reparse point check
        if _is_symlink_or_reparse_point(source) or _is_symlink_or_reparse_point(destination):
            reason = "Skipped: symbolic links and reparse points are not moved"
            update_transaction_item(
                item_id, "SKIPPED", error_message=reason, db_path=db_path
            )
            skipped_files += 1
            outcomes.append(
                ItemOutcome(
                    item_id=item_id,
                    filename=move.filename,
                    source=move.source,
                    destination=move.destination,
                    category=move.category,
                    status="SKIPPED",
                    error=reason,
                )
            )
            continue

        # Root boundary and path traversal check
        if not _validate_within_root(source, root_path) or not _validate_within_root(
            destination, root_path
        ):
            reason = "Blocked: path escapes approved root directory"
            update_transaction_item(
                item_id, "FAILED", error_message=reason, db_path=db_path
            )
            failed_files += 1
            outcomes.append(
                ItemOutcome(
                    item_id=item_id,
                    filename=move.filename,
                    source=move.source,
                    destination=move.destination,
                    category=move.category,
                    status="FAILED",
                    error=reason,
                )
            )
            continue

        if not source.exists():
            reason = "Source file no longer exists"
            update_transaction_item(
                item_id, "FAILED", error_message=reason, db_path=db_path
            )
            failed_files += 1
            outcomes.append(
                ItemOutcome(
                    item_id=item_id,
                    filename=move.filename,
                    source=move.source,
                    destination=move.destination,
                    category=move.category,
                    status="FAILED",
                    error=reason,
                )
            )
            continue

        if not source.is_file():
            reason = "Skipped: not a regular file"
            update_transaction_item(
                item_id, "SKIPPED", error_message=reason, db_path=db_path
            )
            skipped_files += 1
            outcomes.append(
                ItemOutcome(
                    item_id=item_id,
                    filename=move.filename,
                    source=move.source,
                    destination=move.destination,
                    category=move.category,
                    status="SKIPPED",
                    error=reason,
                )
            )
            continue

        if source.parent.resolve() == destination.parent.resolve():
            reason = "Skipped: already in destination folder"
            update_transaction_item(
                item_id, "SKIPPED", error_message=reason, db_path=db_path
            )
            skipped_files += 1
            outcomes.append(
                ItemOutcome(
                    item_id=item_id,
                    filename=move.filename,
                    source=move.source,
                    destination=move.destination,
                    category=move.category,
                    status="SKIPPED",
                    error=reason,
                )
            )
            continue

        # Revalidate file metadata against stale preview
        try:
            current_stat = source.stat()
        except OSError as error:
            reason = f"Unable to read source metadata: {error}"
            update_transaction_item(
                item_id, "FAILED", error_message=reason, db_path=db_path
            )
            failed_files += 1
            outcomes.append(
                ItemOutcome(
                    item_id=item_id,
                    filename=move.filename,
                    source=move.source,
                    destination=move.destination,
                    category=move.category,
                    status="FAILED",
                    error=reason,
                )
            )
            continue

        if (
            move.expected_size is not None
            and current_stat.st_size != move.expected_size
        ) or (
            move.expected_mtime_ns is not None
            and current_stat.st_mtime_ns != move.expected_mtime_ns
        ):
            reason = "File changed since preview was generated; rescan required"
            update_transaction_item(
                item_id, "FAILED", error_message=reason, db_path=db_path
            )
            failed_files += 1
            outcomes.append(
                ItemOutcome(
                    item_id=item_id,
                    filename=move.filename,
                    source=move.source,
                    destination=move.destination,
                    category=move.category,
                    status="FAILED",
                    error=reason,
                )
            )
            continue

        source_sha256: str | None = None
        if current_stat.st_size <= SHA256_RECORD_MAX_BYTES:
            try:
                source_sha256 = _compute_sha256(source)
            except OSError:
                source_sha256 = None

        base_destination = destination.parent / source.name
        if destination.exists() or str(destination).casefold() in reserved_destinations:
            final_destination = get_unique_destination(
                base_destination, reserved_destinations
            )
        else:
            final_destination = destination

        # Write-ahead intent before modifying the filesystem
        update_transaction_item(
            item_id,
            "MOVING",
            destination_path=str(final_destination),
            file_size=current_stat.st_size,
            file_mtime_ns=current_stat.st_mtime_ns,
            file_sha256=source_sha256,
            db_path=db_path,
        )

        try:
            actual_destination = _safe_move_file(
                source,
                final_destination,
                reserved_destinations,
                base_destination=base_destination,
                expected_sha256=source_sha256,
                on_temp_created=lambda tmp: update_transaction_item(
                    item_id, "MOVING", temp_path=tmp, db_path=db_path
                ),
                on_published=lambda pub: update_transaction_item(
                    item_id,
                    "MOVING",
                    destination_path=pub,
                    clear_temp_path=True,
                    db_path=db_path,
                ),
            )
            final_stat = actual_destination.stat()
            update_transaction_item(
                item_id,
                "MOVED",
                destination_path=str(actual_destination),
                file_size=final_stat.st_size,
                file_mtime_ns=final_stat.st_mtime_ns,
                clear_error=True,
                clear_temp_path=True,
                db_path=db_path,
            )
            successful_files += 1
            outcomes.append(
                ItemOutcome(
                    item_id=item_id,
                    filename=move.filename,
                    source=move.source,
                    destination=str(actual_destination),
                    category=move.category,
                    status="MOVED",
                )
            )
        except (OSError, shutil.Error) as error:
            reason = str(error)
            update_transaction_item(
                item_id,
                "FAILED",
                error_message=reason,
                clear_temp_path=True,
                db_path=db_path,
            )
            failed_files += 1
            outcomes.append(
                ItemOutcome(
                    item_id=item_id,
                    filename=move.filename,
                    source=move.source,
                    destination=str(final_destination),
                    category=move.category,
                    status="FAILED",
                    error=reason,
                )
            )

    if successful_files == len(moves):
        tx_status = "COMPLETED"
        event_type = "ORGANIZATION_COMPLETED"
    elif successful_files > 0:
        tx_status = "PARTIAL"
        event_type = "ORGANIZATION_COMPLETED"
    else:
        tx_status = "FAILED"
        event_type = "ORGANIZATION_FAILED"

    summary_details = (
        f"Transaction #{tx_id}: {successful_files} moved, "
        f"{failed_files} failed, {skipped_files} skipped."
    )
    update_transaction(
        transaction_id=tx_id,
        status=tx_status,
        successful_files=successful_files,
        failed_files=failed_files + skipped_files,
        details=summary_details,
        db_path=db_path,
    )

    record_event(
        event_type=event_type,
        status=tx_status,
        scan_id=scan_id,
        source=root_folder,
        details=summary_details,
        db_path=db_path,
    )

    return OrganizationResult(
        transaction_id=tx_id,
        operation_type="ORGANIZE",
        status=tx_status,
        total_files=len(moves),
        successful_files=successful_files,
        failed_files=failed_files,
        skipped_files=skipped_files,
        items=outcomes,
        details=summary_details,
    )


def _execute_single_undo(
    original_item: dict[str, Any],
    undo_item_id: int,
    rename_on_collision: bool,
    allow_modified: bool = False,
    reserved: set[str] | None = None,
    root_folder: str | None = None,
    db_path: Path | str | None = None,
) -> ItemOutcome:
    """Restore one previously moved transaction item back to its source path."""
    current_path = Path(original_item["destination_path"])
    original_path = Path(original_item["source_path"])
    filename = original_path.name
    category = original_item.get("category") or ""
    reserved_paths = reserved if reserved is not None else set()

    if _is_protected_file(current_path) or _is_protected_file(original_path):
        reason = "Blocked: potentially sensitive file"
        update_transaction_item(
            undo_item_id, "SKIPPED", error_message=reason, db_path=db_path
        )
        return ItemOutcome(
            item_id=original_item["id"],
            filename=filename,
            source=str(current_path),
            destination=str(original_path),
            category=category,
            status="UNDO_FAILED",
            error=reason,
        )

    if _is_symlink_or_reparse_point(current_path) or _is_symlink_or_reparse_point(
        original_path
    ):
        reason = "Skipped: symbolic links and reparse points are not moved"
        update_transaction_item(
            undo_item_id, "SKIPPED", error_message=reason, db_path=db_path
        )
        return ItemOutcome(
            item_id=original_item["id"],
            filename=filename,
            source=str(current_path),
            destination=str(original_path),
            category=category,
            status="UNDO_FAILED",
            error=reason,
        )

    if root_folder:
        root_path = Path(root_folder)
        if not _validate_within_root(
            current_path, root_path
        ) or not _validate_within_root(original_path, root_path):
            reason = "Blocked: undo path escapes approved root directory"
            update_transaction_item(
                undo_item_id, "FAILED", error_message=reason, db_path=db_path
            )
            return ItemOutcome(
                item_id=original_item["id"],
                filename=filename,
                source=str(current_path),
                destination=str(original_path),
                category=category,
                status="UNDO_FAILED",
                error=reason,
            )

    if not current_path.exists():
        reason = "Organized file no longer exists at destination"
        update_transaction_item(
            undo_item_id, "FAILED", error_message=reason, db_path=db_path
        )
        return ItemOutcome(
            item_id=original_item["id"],
            filename=filename,
            source=str(current_path),
            destination=str(original_path),
            category=category,
            status="UNDO_FAILED",
            error=reason,
        )

    # Detect whether the organized file was modified after organisation
    try:
        dest_stat = current_path.stat()
    except OSError as error:
        reason = f"Unable to inspect organized file: {error}"
        update_transaction_item(
            undo_item_id, "FAILED", error_message=reason, db_path=db_path
        )
        return ItemOutcome(
            item_id=original_item["id"],
            filename=filename,
            source=str(current_path),
            destination=str(original_path),
            category=category,
            status="UNDO_FAILED",
            error=reason,
        )

    recorded_size = original_item.get("file_size")
    recorded_mtime = original_item.get("file_mtime_ns")
    recorded_sha256 = original_item.get("file_sha256")

    if not allow_modified:
        modified_reason = None
        if recorded_size is not None and dest_stat.st_size != recorded_size:
            modified_reason = (
                "Destination file was modified after organisation (size changed)"
            )
        elif recorded_sha256 is not None:
            try:
                if _compute_sha256(current_path) != recorded_sha256:
                    modified_reason = (
                        "Destination file was modified after organisation (checksum changed)"
                    )
            except OSError as error:
                modified_reason = f"Unable to verify destination checksum: {error}"
        elif recorded_mtime is not None and dest_stat.st_mtime_ns != recorded_mtime:
            modified_reason = (
                "Destination file was modified after organisation (timestamp changed)"
            )

        if modified_reason is not None:
            update_transaction_item(
                undo_item_id, "FAILED", error_message=modified_reason, db_path=db_path
            )
            return ItemOutcome(
                item_id=original_item["id"],
                filename=filename,
                source=str(current_path),
                destination=str(original_path),
                category=category,
                status="UNDO_FAILED",
                error=modified_reason,
            )

    target_path = original_path
    if original_path.exists() or str(original_path).casefold() in reserved_paths:
        if not rename_on_collision:
            reason = (
                "Cannot restore: another file already exists at the original location"
            )
            update_transaction_item(
                undo_item_id, "FAILED", error_message=reason, db_path=db_path
            )
            return ItemOutcome(
                item_id=original_item["id"],
                filename=filename,
                source=str(current_path),
                destination=str(original_path),
                category=category,
                status="UNDO_FAILED",
                error=reason,
            )
        target_path = get_unique_destination(original_path, reserved_paths)

    update_transaction_item(
        undo_item_id,
        "MOVING",
        destination_path=str(target_path),
        file_size=dest_stat.st_size,
        file_mtime_ns=dest_stat.st_mtime_ns,
        file_sha256=recorded_sha256,
        db_path=db_path,
    )

    try:
        actual_restored = _safe_move_file(
            current_path,
            target_path,
            reserved_paths,
            expected_sha256=recorded_sha256,
            on_temp_created=lambda tmp: update_transaction_item(
                undo_item_id, "MOVING", temp_path=tmp, db_path=db_path
            ),
            on_published=lambda pub: update_transaction_item(
                undo_item_id,
                "MOVING",
                destination_path=pub,
                clear_temp_path=True,
                db_path=db_path,
            ),
        )
        update_transaction_item(
            undo_item_id,
            "MOVED",
            destination_path=str(actual_restored),
            clear_error=True,
            clear_temp_path=True,
            db_path=db_path,
        )
        update_transaction_item(
            original_item["id"],
            "UNDONE",
            clear_error=True,
            db_path=db_path,
        )
        _cleanup_empty_category_dir(
            current_path.parent, original_path.parent
        )
        return ItemOutcome(
            item_id=original_item["id"],
            filename=filename,
            source=str(current_path),
            destination=str(actual_restored),
            category=category,
            status="UNDONE",
        )
    except (OSError, shutil.Error) as error:
        reason = str(error)
        update_transaction_item(
            undo_item_id,
            "FAILED",
            error_message=reason,
            clear_temp_path=True,
            db_path=db_path,
        )
        return ItemOutcome(
            item_id=original_item["id"],
            filename=filename,
            source=str(current_path),
            destination=str(target_path),
            category=category,
            status="UNDO_FAILED",
            error=reason,
        )


def _refresh_parent_transaction_after_undo(
    parent_tx_id: int,
    db_path: Path | str | None = None,
) -> str:
    """Recompute the parent transaction status after one or more items are undone."""
    items = get_transaction_items(parent_tx_id, db_path=db_path)
    statuses = [it["status"].upper() for it in items]

    if any(s == "AMBIGUOUS" for s in statuses):
        new_status = "NEEDS_RECOVERY"
    elif statuses and all(s == "UNDONE" for s in statuses):
        new_status = "UNDONE"
    elif any(s == "UNDONE" for s in statuses):
        if any(s == "MOVED" for s in statuses):
            new_status = "PARTIALLY_UNDONE"
        else:
            new_status = "UNDONE"
    elif any(s == "MOVED" for s in statuses):
        if any(s in ("FAILED", "SKIPPED") for s in statuses):
            new_status = "PARTIAL"
        else:
            new_status = "COMPLETED"
    else:
        new_status = "FAILED"

    update_transaction(parent_tx_id, status=new_status, db_path=db_path)
    return new_status


def undo_item(
    item_id: int,
    rename_on_collision: bool = False,
    allow_modified: bool = False,
    db_path: Path | str | None = None,
) -> OrganizationResult:
    """Undo a single moved transaction item safely."""
    initialize_database(db_path)
    item = get_transaction_item_by_id(item_id, db_path=db_path)
    if item is None:
        raise ValueError(f"Transaction item #{item_id} was not found.")

    if item["status"].upper() != "MOVED":
        raise ValueError(
            f"Item #{item_id} cannot be undone (status: {item['status']})."
        )

    parent_tx = get_transaction_by_id(
        item["transaction_id"], db_path=db_path
    )
    scan_id = parent_tx["scan_id"] if parent_tx else None
    folder = parent_tx["folder"] if parent_tx else str(Path(item["source_path"]).parent)

    undo_tx_id, undo_item_ids = create_transaction(
        operation_type="UNDO_ITEM",
        total_files=1,
        status="IN_PROGRESS",
        details=f"Undoing item #{item_id} from transaction #{item['transaction_id']}.",
        scan_id=scan_id,
        folder=folder,
        items=[
            {
                "source_path": item["destination_path"],
                "destination_path": item["source_path"],
                "status": "PENDING",
                "file_size": item.get("file_size"),
                "file_mtime_ns": item.get("file_mtime_ns"),
                "file_sha256": item.get("file_sha256"),
                "category": item.get("category"),
            }
        ],
        db_path=db_path,
    )

    outcome = _execute_single_undo(
        item,
        undo_item_ids[0],
        rename_on_collision=rename_on_collision,
        allow_modified=allow_modified,
        root_folder=folder,
        db_path=db_path,
    )

    if outcome.status == "UNDONE":
        undo_status = "COMPLETED"
        success_count = 1
        fail_count = 0
        details = f"Undid '{outcome.filename}' back to '{outcome.destination}'."
        _refresh_parent_transaction_after_undo(
            item["transaction_id"], db_path=db_path
        )
        event_type = "UNDO_COMPLETED"
    else:
        undo_status = "FAILED"
        success_count = 0
        fail_count = 1
        details = (
            f"Could not undo '{outcome.filename}': {outcome.error or 'Unknown error'}"
        )
        event_type = "ORGANIZATION_FAILED"

    update_transaction(
        transaction_id=undo_tx_id,
        status=undo_status,
        successful_files=success_count,
        failed_files=fail_count,
        details=details,
        db_path=db_path,
    )

    record_event(
        event_type=event_type,
        status=undo_status,
        scan_id=scan_id,
        source=outcome.source,
        destination=outcome.destination,
        details=details,
        db_path=db_path,
    )

    return OrganizationResult(
        transaction_id=undo_tx_id,
        operation_type="UNDO_ITEM",
        status=undo_status,
        total_files=1,
        successful_files=success_count,
        failed_files=fail_count,
        skipped_files=0,
        items=[outcome],
        details=details,
    )


def undo_transaction(
    transaction_id: int,
    rename_on_collision: bool = False,
    allow_modified: bool = False,
    db_path: Path | str | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> OrganizationResult:
    """Undo all remaining moved files from an organisation session in reverse order."""
    initialize_database(db_path)
    parent_tx = get_transaction_by_id(transaction_id, db_path=db_path)
    if parent_tx is None:
        raise ValueError(f"Transaction #{transaction_id} was not found.")

    items = get_transaction_items(transaction_id, db_path=db_path)
    moved_items = [
        it for it in reversed(items) if it["status"].upper() == "MOVED"
    ]
    if not moved_items:
        raise ValueError(
            f"Transaction #{transaction_id} has no moved files left to undo."
        )

    undo_tx_id, undo_item_ids = create_transaction(
        operation_type="UNDO_SESSION",
        total_files=len(moved_items),
        status="IN_PROGRESS",
        details=f"Undoing session #{transaction_id} ({len(moved_items)} file(s)).",
        scan_id=parent_tx.get("scan_id"),
        folder=parent_tx.get("folder"),
        items=[
            {
                "source_path": it["destination_path"],
                "destination_path": it["source_path"],
                "status": "PENDING",
                "file_size": it.get("file_size"),
                "file_mtime_ns": it.get("file_mtime_ns"),
                "file_sha256": it.get("file_sha256"),
                "category": it.get("category"),
            }
            for it in moved_items
        ],
        db_path=db_path,
    )

    outcomes: list[ItemOutcome] = []
    success_count = 0
    fail_count = 0
    reserved_paths: set[str] = set()
    total_items = len(moved_items)
    root_folder = parent_tx.get("folder")

    for index, (original_item, undo_item_id) in enumerate(
        zip(moved_items, undo_item_ids), start=1
    ):
        if progress_callback is not None:
            progress_callback(
                index, total_items, Path(original_item["source_path"]).name
            )

        outcome = _execute_single_undo(
            original_item,
            undo_item_id,
            rename_on_collision=rename_on_collision,
            allow_modified=allow_modified,
            reserved=reserved_paths,
            root_folder=root_folder,
            db_path=db_path,
        )
        outcomes.append(outcome)
        if outcome.status == "UNDONE":
            success_count += 1
        else:
            fail_count += 1

    _refresh_parent_transaction_after_undo(transaction_id, db_path=db_path)

    if success_count == len(moved_items):
        undo_status = "COMPLETED"
        event_type = "UNDO_COMPLETED"
    elif success_count > 0:
        undo_status = "PARTIAL"
        event_type = "UNDO_COMPLETED"
    else:
        undo_status = "FAILED"
        event_type = "ORGANIZATION_FAILED"

    details = (
        f"Session #{transaction_id} undo: {success_count} restored, "
        f"{fail_count} failed."
    )

    update_transaction(
        transaction_id=undo_tx_id,
        status=undo_status,
        successful_files=success_count,
        failed_files=fail_count,
        details=details,
        db_path=db_path,
    )

    record_event(
        event_type=event_type,
        status=undo_status,
        scan_id=parent_tx.get("scan_id"),
        source=parent_tx.get("folder"),
        details=details,
        db_path=db_path,
    )

    return OrganizationResult(
        transaction_id=undo_tx_id,
        operation_type="UNDO_SESSION",
        status=undo_status,
        total_files=len(moved_items),
        successful_files=success_count,
        failed_files=fail_count,
        skipped_files=0,
        items=outcomes,
        details=details,
    )


def _cleanup_orphan_temp_file(temp_path_str: str | None) -> None:
    """Delete an incomplete staging temp file ONLY when caller verified source is intact."""
    if not temp_path_str:
        return
    try:
        tmp = Path(temp_path_str)
        if tmp.is_file() and tmp.name.startswith(".homing_tmp_"):
            tmp.unlink()
    except OSError:
        pass


def recover_interrupted_transactions(
    db_path: Path | str | None = None,
) -> list[RecoverySummary]:
    """Reconcile any IN_PROGRESS transactions left behind after an unexpected crash."""
    initialize_database(db_path)
    interrupted = [
        tx
        for tx in get_interrupted_transactions(db_path=db_path)
        if tx["status"].upper() == "IN_PROGRESS"
    ]
    summaries: list[RecoverySummary] = []

    for tx in interrupted:
        tx_id = tx["id"]
        items = get_transaction_items(tx_id, db_path=db_path)
        reconciled_moved = 0
        reconciled_failed = 0
        reconciled_skipped = 0
        ambiguous_count = 0

        for item in items:
            status = item["status"].upper()
            if status == "PENDING":
                update_transaction_item(
                    item["id"],
                    "SKIPPED",
                    error_message="Interrupted before move started",
                    clear_temp_path=True,
                    db_path=db_path,
                )
                reconciled_skipped += 1
            elif status == "MOVING":
                src = Path(item["source_path"])
                dst = Path(item["destination_path"])
                tmp_str = item.get("temp_path")
                tmp_exists = bool(tmp_str and Path(tmp_str).exists())
                src_exists = src.exists()
                dst_exists = dst.exists()

                if not src_exists and dst_exists:
                    recorded_size = item.get("file_size")
                    recorded_sha256 = item.get("file_sha256")
                    if recorded_size is None:
                        update_transaction_item(
                            item["id"],
                            "AMBIGUOUS",
                            error_message=(
                                "Ambiguous recovery: destination exists and source is "
                                "missing, but original size was not recorded"
                            ),
                            db_path=db_path,
                        )
                        ambiguous_count += 1
                        continue

                    if dst.is_file():
                        actual_size = dst.stat().st_size
                        if actual_size != recorded_size:
                            update_transaction_item(
                                item["id"],
                                "AMBIGUOUS",
                                error_message=(
                                    "Ambiguous recovery: destination size "
                                    f"({actual_size} B) does not match recorded "
                                    f"source size ({recorded_size} B)"
                                ),
                                db_path=db_path,
                            )
                            ambiguous_count += 1
                            continue
                        if recorded_sha256 is not None:
                            try:
                                actual_hash = _compute_sha256(dst)
                            except OSError:
                                actual_hash = None
                            if actual_hash != recorded_sha256:
                                update_transaction_item(
                                    item["id"],
                                    "AMBIGUOUS",
                                    error_message=(
                                        "Ambiguous recovery: destination SHA-256 "
                                        "does not match recorded checksum"
                                    ),
                                    db_path=db_path,
                                )
                                ambiguous_count += 1
                                continue

                    update_transaction_item(
                        item["id"],
                        "MOVED",
                        error_message="Recovered: move completed prior to interruption",
                        clear_temp_path=True,
                        db_path=db_path,
                    )
                    reconciled_moved += 1
                elif src_exists and not dst_exists:
                    # Source is verified intact; safe to remove incomplete staging temp file
                    _cleanup_orphan_temp_file(tmp_str)
                    msg = (
                        "Interrupted during cross-volume copy; original preserved"
                        if tmp_exists
                        else "Interrupted before move completed; original preserved"
                    )
                    update_transaction_item(
                        item["id"],
                        "FAILED",
                        error_message=msg,
                        clear_temp_path=True,
                        db_path=db_path,
                    )
                    reconciled_failed += 1
                elif src_exists and dst_exists:
                    update_transaction_item(
                        item["id"],
                        "AMBIGUOUS",
                        error_message=(
                            "Ambiguous recovery: file exists at both source and destination"
                        ),
                        db_path=db_path,
                    )
                    ambiguous_count += 1
                else:
                    msg = (
                        "Ambiguous recovery: source and destination missing while staged temporary file exists"
                        if tmp_exists
                        else "Ambiguous recovery: file missing from both source and destination"
                    )
                    update_transaction_item(
                        item["id"],
                        "AMBIGUOUS",
                        error_message=msg,
                        db_path=db_path,
                    )
                    ambiguous_count += 1

        refreshed_items = get_transaction_items(tx_id, db_path=db_path)
        total_moved = sum(
            1 for it in refreshed_items if it["status"].upper() == "MOVED"
        )
        total_ambiguous = sum(
            1 for it in refreshed_items if it["status"].upper() == "AMBIGUOUS"
        )
        total_not_moved = sum(
            1
            for it in refreshed_items
            if it["status"].upper() in ("FAILED", "SKIPPED")
        )

        if total_ambiguous > 0:
            new_status = "NEEDS_RECOVERY"
            event_type = "ORGANIZATION_FAILED"
        elif total_moved == len(refreshed_items) and len(refreshed_items) > 0:
            new_status = "COMPLETED"
            event_type = "ORGANIZATION_COMPLETED"
        elif total_moved > 0:
            new_status = "PARTIAL"
            event_type = "ORGANIZATION_COMPLETED"
        else:
            new_status = "FAILED"
            event_type = "ORGANIZATION_FAILED"

        details = (
            f"Recovered interrupted transaction #{tx_id}: "
            f"{total_moved} moved, {total_not_moved} failed/skipped, "
            f"{total_ambiguous} ambiguous."
        )

        update_transaction(
            transaction_id=tx_id,
            status=new_status,
            successful_files=total_moved,
            failed_files=total_not_moved + total_ambiguous,
            details=details,
            db_path=db_path,
        )

        record_event(
            event_type=event_type,
            status=new_status,
            scan_id=tx.get("scan_id"),
            source=tx.get("folder"),
            details=details,
            db_path=db_path,
        )

        summaries.append(
            RecoverySummary(
                transaction_id=tx_id,
                previous_status=tx["status"],
                new_status=new_status,
                reconciled_moved=reconciled_moved,
                reconciled_failed=reconciled_failed,
                reconciled_skipped=reconciled_skipped,
                ambiguous_count=total_ambiguous,
                details=details,
            )
        )

    return summaries


def resolve_ambiguous_item(
    item_id: int,
    resolution: str,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Explicitly resolve an AMBIGUOUS transaction item without deleting user files."""
    if resolution not in VALID_RESOLUTIONS:
        raise ValueError(
            f"Invalid resolution '{resolution}'. Expected one of {VALID_RESOLUTIONS}."
        )

    initialize_database(db_path)
    item = get_transaction_item_by_id(item_id, db_path=db_path)
    if item is None:
        raise ValueError(f"Transaction item #{item_id} was not found.")
    if item["status"].upper() != "AMBIGUOUS":
        raise ValueError(
            f"Item #{item_id} is not ambiguous (status: {item['status']})."
        )

    if resolution == "keep_source":
        if not Path(item["source_path"]).exists():
            raise FileNotFoundError(
                f"Source file does not exist: {item['source_path']}"
            )
        new_item_status = "SKIPPED"
        note = "Resolved by user: kept source file"
    elif resolution == "keep_destination":
        if not Path(item["destination_path"]).exists():
            raise FileNotFoundError(
                f"Destination file does not exist: {item['destination_path']}"
            )
        new_item_status = "MOVED"
        note = "Resolved by user: confirmed destination file"
    else:
        new_item_status = "FAILED"
        note = "Resolved by user: dismissed ambiguous entry"

    update_transaction_item(
        item_id,
        new_item_status,
        error_message=note,
        clear_temp_path=True,
        db_path=db_path,
    )

    tx_id = item["transaction_id"]
    items = get_transaction_items(tx_id, db_path=db_path)
    still_ambiguous = any(it["status"].upper() == "AMBIGUOUS" for it in items)
    moved_count = sum(1 for it in items if it["status"].upper() == "MOVED")
    undone_count = sum(1 for it in items if it["status"].upper() == "UNDONE")
    failed_or_skipped = sum(
        1 for it in items if it["status"].upper() in ("FAILED", "SKIPPED")
    )

    if still_ambiguous:
        tx_status = "NEEDS_RECOVERY"
    elif moved_count == len(items):
        tx_status = "COMPLETED"
    elif undone_count == len(items):
        tx_status = "UNDONE"
    elif moved_count > 0 or undone_count > 0:
        tx_status = "PARTIAL"
    else:
        tx_status = "FAILED"

    update_transaction(
        transaction_id=tx_id,
        status=tx_status,
        successful_files=moved_count + undone_count,
        failed_files=failed_or_skipped,
        details=f"Transaction #{tx_id} updated after user resolution: {note}.",
        db_path=db_path,
    )

    tx = get_transaction_by_id(tx_id, db_path=db_path)
    record_event(
        event_type="ORGANIZATION_COMPLETED" if not still_ambiguous else "ORGANIZATION_FAILED",
        status=tx_status,
        scan_id=tx.get("scan_id") if tx else None,
        source=item["source_path"],
        destination=item["destination_path"],
        details=note,
        db_path=db_path,
    )

    return {
        "item_id": item_id,
        "item_status": new_item_status,
        "transaction_id": tx_id,
        "transaction_status": tx_status,
        "note": note,
    }
