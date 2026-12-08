"""Read-only large file scanner and filtering utilities."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Sequence

from core.database import get_default_db_path
from core.duplicate_finder import _should_skip_directory
from core.organizer import _is_symlink_or_reparse_point
from core.scanner import get_category


SIZE_PRESETS_BYTES = {
    "Larger than 100 MB": 100 * 1024 * 1024,
    "Larger than 500 MB": 500 * 1024 * 1024,
    "Larger than 1 GB": 1024 * 1024 * 1024,
    "Larger than 5 GB": 5 * 1024 * 1024 * 1024,
}


@dataclass
class LargeFileEntry:
    name: str
    path: str
    folder: str
    extension: str
    category: str
    size: int
    mtime_ns: int
    modified: str


@dataclass
class LargeFileReport:
    folder: str
    min_size_bytes: int
    files: list[LargeFileEntry]
    total_files_scanned: int
    total_scanned_size: int
    total_large_size: int
    errors: list[str] = field(default_factory=list)
    cancelled: bool = False


def find_large_files(
    folder_path: str,
    *,
    min_size_bytes: int = 100 * 1024 * 1024,
    include_subfolders: bool = True,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> LargeFileReport:
    """Scan a folder (read-only) for files at or above min_size_bytes."""
    root = Path(folder_path).expanduser()
    if not root.exists():
        raise FileNotFoundError(f"Folder not found: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Not a folder: {root}")
    if _is_symlink_or_reparse_point(root):
        raise PermissionError(f"Refusing to scan symlink/reparse root: {root}")

    threshold = max(0, int(min_size_bytes))
    db_dir = get_default_db_path().parent

    entries_found: list[LargeFileEntry] = []
    errors: list[str] = []
    total_files_scanned = 0
    total_scanned_size = 0
    total_large_size = 0
    cancelled = False

    stack: list[Path] = [root]
    while stack:
        if cancel_check is not None and cancel_check():
            cancelled = True
            break

        current_dir = stack.pop()
        try:
            children = sorted(current_dir.iterdir(), key=lambda p: p.name.lower())
        except (OSError, PermissionError) as error:
            errors.append(f"{current_dir}: {error}")
            continue

        for item in children:
            if cancel_check is not None and cancel_check():
                cancelled = True
                break

            if _is_symlink_or_reparse_point(item):
                continue

            try:
                if item.is_dir():
                    if include_subfolders and not _should_skip_directory(item, db_dir):
                        stack.append(item)
                    continue

                if not item.is_file():
                    continue

                st = item.stat()
                total_files_scanned += 1
                total_scanned_size += st.st_size

                if progress_callback is not None and total_files_scanned % 25 == 0:
                    progress_callback(total_files_scanned, 0, item.name)

                if st.st_size >= threshold:
                    ext = item.suffix.lower()
                    entries_found.append(
                        LargeFileEntry(
                            name=item.name,
                            path=str(item.resolve()),
                            folder=str(item.parent.resolve()),
                            extension=ext or "No extension",
                            category=get_category(ext),
                            size=st.st_size,
                            mtime_ns=st.st_mtime_ns,
                            modified=datetime.fromtimestamp(st.st_mtime).strftime(
                                "%d %b %Y, %I:%M %p"
                            ),
                        )
                    )
                    total_large_size += st.st_size
            except (OSError, PermissionError) as error:
                errors.append(f"{item.name}: {error}")

        if cancelled:
            break

    entries_found.sort(key=lambda f: (f.size, f.name.lower()), reverse=True)

    return LargeFileReport(
        folder=str(root.resolve()),
        min_size_bytes=threshold,
        files=entries_found,
        total_files_scanned=total_files_scanned,
        total_scanned_size=total_scanned_size,
        total_large_size=total_large_size,
        errors=errors,
        cancelled=cancelled,
    )


def filter_large_files(
    files: Sequence[LargeFileEntry],
    *,
    min_size_bytes: int = 0,
    category: str = "All categories",
    query: str = "",
    sort_by: str = "size_desc",
) -> list[LargeFileEntry]:
    """Filter and sort large-file results in memory without rescanning disk."""
    clean_query = (query or "").strip().lower()
    clean_cat = (category or "All categories").strip()

    filtered = [
        f
        for f in files
        if f.size >= min_size_bytes
        and (clean_cat == "All categories" or f.category == clean_cat)
        and (
            not clean_query
            or clean_query in f.name.lower()
            or clean_query in f.folder.lower()
        )
    ]

    if sort_by == "size_asc":
        filtered.sort(key=lambda f: (f.size, f.name.lower()))
    elif sort_by == "name_asc":
        filtered.sort(key=lambda f: f.name.lower())
    elif sort_by == "name_desc":
        filtered.sort(key=lambda f: f.name.lower(), reverse=True)
    elif sort_by == "date_desc":
        filtered.sort(key=lambda f: (f.mtime_ns, f.size), reverse=True)
    elif sort_by == "date_asc":
        filtered.sort(key=lambda f: (f.mtime_ns, f.size))
    else:
        filtered.sort(key=lambda f: (f.size, f.name.lower()), reverse=True)

    return filtered
