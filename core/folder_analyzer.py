"""Read-only empty and nested-empty folder analyzer."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from core.database import get_default_db_path
from core.organizer import _is_symlink_or_reparse_point


_SYSTEM_AND_PROTECTED_DIR_NAMES = {
    ".git",
    ".venv",
    "__pycache__",
    "$recycle.bin",
    "system volume information",
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "appdata",
    "recovery",
    "boot",
}


@dataclass
class EmptyFolderEntry:
    name: str
    path: str
    depth: int
    kind: str  # "Empty" or "Contains only empty subfolders"
    child_folders: int = 0


@dataclass
class FolderAnalysisReport:
    folder: str
    total_folders_scanned: int
    empty_folders: list[EmptyFolderEntry]
    completely_empty_count: int
    nested_empty_count: int
    errors: list[str] = field(default_factory=list)
    cancelled: bool = False


def _is_protected_directory(dir_path: Path, db_dir: Path) -> bool:
    """Return True if a directory is protected, system, symlink, or Homing's DB."""
    if _is_symlink_or_reparse_point(dir_path):
        return True
    if dir_path.name.lower() in _SYSTEM_AND_PROTECTED_DIR_NAMES:
        return True
    try:
        if dir_path.resolve() == db_dir.resolve():
            return True
    except OSError:
        return True
    return False


def analyze_empty_folders(
    folder_path: str,
    *,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> FolderAnalysisReport:
    """Detect empty folders and nested-only-empty folder trees (read-only)."""
    root = Path(folder_path).expanduser()
    if not root.exists():
        raise FileNotFoundError(f"Folder not found: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Not a folder: {root}")
    if _is_symlink_or_reparse_point(root):
        raise PermissionError(f"Refusing to analyze symlink/reparse root: {root}")

    db_dir = get_default_db_path().parent
    if _is_protected_directory(root, db_dir):
        raise PermissionError(f"Protected directory cannot be analyzed: {root}")

    errors: list[str] = []
    empty_entries: list[EmptyFolderEntry] = []
    total_folders_scanned = 0
    cancelled = False

    def _inspect_dir(current: Path, depth: int) -> tuple[bool, bool]:
        """
        Recursively inspect a directory bottom-up.

        Returns (is_effectively_empty, contains_only_empty_subfolders).
        Inaccessible, symlinked, or protected folders ALWAYS return (False, False)
        so neither they nor their parent folders are ever falsely flagged as empty.
        """
        nonlocal total_folders_scanned, cancelled

        if cancel_check is not None and cancel_check():
            cancelled = True
            return False, False

        if depth > 0:
            total_folders_scanned += 1
            if progress_callback is not None and total_folders_scanned % 10 == 0:
                progress_callback(total_folders_scanned, 0, current.name)

        try:
            entries = sorted(current.iterdir(), key=lambda p: p.name.lower())
        except (OSError, PermissionError) as error:
            errors.append(f"{current}: {error}")
            return False, False

        if not entries:
            if depth > 0:
                empty_entries.append(
                    EmptyFolderEntry(
                        name=current.name,
                        path=str(current.resolve()),
                        depth=depth,
                        kind="Empty",
                        child_folders=0,
                    )
                )
            return True, False

        has_non_empty_content = False
        child_dir_count = 0

        for entry in entries:
            if cancel_check is not None and cancel_check():
                cancelled = True
                return False, False

            if _is_symlink_or_reparse_point(entry):
                has_non_empty_content = True
                continue

            try:
                if entry.is_dir():
                    child_dir_count += 1
                    if _is_protected_directory(entry, db_dir):
                        has_non_empty_content = True
                        continue
                    child_empty, _ = _inspect_dir(entry, depth + 1)
                    if not child_empty:
                        has_non_empty_content = True
                else:
                    has_non_empty_content = True
            except (OSError, PermissionError) as error:
                errors.append(f"{entry}: {error}")
                has_non_empty_content = True

        if cancelled:
            return False, False

        if not has_non_empty_content and child_dir_count > 0:
            if depth > 0:
                empty_entries.append(
                    EmptyFolderEntry(
                        name=current.name,
                        path=str(current.resolve()),
                        depth=depth,
                        kind="Contains only empty subfolders",
                        child_folders=child_dir_count,
                    )
                )
            return True, True

        return False, False

    _inspect_dir(root, 0)

    empty_entries.sort(key=lambda e: (e.depth, e.path.lower()), reverse=True)
    completely_empty = sum(1 for e in empty_entries if e.kind == "Empty")
    nested_empty = sum(
        1 for e in empty_entries if e.kind == "Contains only empty subfolders"
    )

    return FolderAnalysisReport(
        folder=str(root.resolve()),
        total_folders_scanned=total_folders_scanned,
        empty_folders=empty_entries,
        completely_empty_count=completely_empty,
        nested_empty_count=nested_empty,
        errors=errors,
        cancelled=cancelled,
    )
