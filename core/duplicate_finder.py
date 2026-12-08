"""Read-only SHA-256 duplicate file finder with streaming hashing and caching."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import os
from pathlib import Path
from typing import Callable

from core.database import get_default_db_path
from core.organizer import _is_protected_file, _is_symlink_or_reparse_point
from core.scanner import get_category


_HASH_CHUNK_BYTES = 1024 * 1024
_EXCLUDED_DIR_NAMES = {
    ".git",
    ".venv",
    "__pycache__",
    "$recycle.bin",
    "system volume information",
}


class ScanCancelledError(Exception):
    """Raised internally when a cancellable scan is aborted by the user."""


@dataclass
class DuplicateFile:
    name: str
    path: str
    folder: str
    category: str
    size: int
    mtime_ns: int
    modified: str
    sha256: str


@dataclass
class DuplicateGroup:
    sha256: str
    size: int
    files: list[DuplicateFile]

    @property
    def file_count(self) -> int:
        return len(self.files)

    @property
    def extra_copies(self) -> int:
        return max(0, len(self.files) - 1)

    @property
    def potential_savings(self) -> int:
        return self.size * self.extra_copies


@dataclass
class DuplicateScanReport:
    folder: str
    total_files_examined: int
    duplicate_groups: list[DuplicateGroup]
    duplicate_files_count: int
    extra_copies_count: int
    potential_savings: int
    errors: list[str] = field(default_factory=list)
    skipped_protected: int = 0
    cancelled: bool = False
    hash_cache: dict[str, tuple[int, int, str]] = field(default_factory=dict)


def _hash_file_streaming(
    file_path: Path,
    expected_size: int,
    expected_mtime_ns: int,
    cancel_check: Callable[[], bool] | None = None,
) -> str:
    """Stream SHA-256 while checking cancellation and detecting mid-read mutations."""
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        while True:
            if cancel_check is not None and cancel_check():
                raise ScanCancelledError("Duplicate scan cancelled.")
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)

    after_stat = file_path.stat()
    if (
        after_stat.st_size != expected_size
        or after_stat.st_mtime_ns != expected_mtime_ns
    ):
        raise OSError("File changed while computing SHA-256; skipped.")
    return digest.hexdigest()


def _should_skip_directory(dir_path: Path, db_dir: Path | None) -> bool:
    if _is_symlink_or_reparse_point(dir_path):
        return True
    if dir_path.name.lower() in _EXCLUDED_DIR_NAMES:
        return True
    if db_dir is not None:
        try:
            if dir_path.resolve() == db_dir.resolve():
                return True
        except OSError:
            pass
    return False


def _collect_regular_files(
    root: Path,
    include_subfolders: bool,
    min_size: int,
    errors: list[str],
    cancel_check: Callable[[], bool] | None,
    progress_callback: Callable[[int, int, str], None] | None,
) -> tuple[list[tuple[Path, os.stat_result]], int]:
    """Walk folder safely without following symlinks or reparse points."""
    candidates: list[tuple[Path, os.stat_result]] = []
    skipped_protected = 0
    db_dir = get_default_db_path().parent

    stack: list[Path] = [root]
    scanned = 0

    while stack:
        if cancel_check is not None and cancel_check():
            raise ScanCancelledError("Duplicate scan cancelled.")

        current_dir = stack.pop()
        try:
            entries = sorted(current_dir.iterdir(), key=lambda p: p.name.lower())
        except (OSError, PermissionError) as error:
            errors.append(f"{current_dir}: {error}")
            continue

        for entry in entries:
            if cancel_check is not None and cancel_check():
                raise ScanCancelledError("Duplicate scan cancelled.")

            if _is_symlink_or_reparse_point(entry):
                continue

            try:
                if entry.is_dir():
                    if include_subfolders and not _should_skip_directory(
                        entry, db_dir
                    ):
                        stack.append(entry)
                    continue

                if not entry.is_file():
                    continue

                scanned += 1
                if progress_callback is not None and scanned % 25 == 0:
                    progress_callback(0, 0, f"Scanning files ({scanned})...")

                if _is_protected_file(entry):
                    skipped_protected += 1
                    continue

                st = entry.stat()
                if st.st_size < min_size:
                    continue
                candidates.append((entry, st))
            except (OSError, PermissionError) as error:
                errors.append(f"{entry.name}: {error}")

    return candidates, skipped_protected


def find_duplicates(
    folder_path: str,
    *,
    include_subfolders: bool = True,
    min_size: int = 1,
    hash_cache: dict[str, tuple[int, int, str]] | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> DuplicateScanReport:
    """Find true duplicate files using size grouping followed by SHA-256 verification."""
    root = Path(folder_path).expanduser()
    if not root.exists():
        raise FileNotFoundError(f"Folder not found: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Not a folder: {root}")
    if _is_symlink_or_reparse_point(root):
        raise PermissionError(f"Refusing to scan symlink/reparse root: {root}")

    errors: list[str] = []
    cache: dict[str, tuple[int, int, str]] = (
        dict(hash_cache) if hash_cache is not None else {}
    )

    try:
        candidates, skipped_protected = _collect_regular_files(
            root=root,
            include_subfolders=include_subfolders,
            min_size=max(0, int(min_size)),
            errors=errors,
            cancel_check=cancel_check,
            progress_callback=progress_callback,
        )
    except ScanCancelledError:
        return DuplicateScanReport(
            folder=str(root.resolve()),
            total_files_examined=0,
            duplicate_groups=[],
            duplicate_files_count=0,
            extra_copies_count=0,
            potential_savings=0,
            errors=errors,
            skipped_protected=0,
            cancelled=True,
            hash_cache=cache,
        )

    size_buckets: dict[int, list[tuple[Path, os.stat_result]]] = defaultdict(list)
    for entry, st in candidates:
        size_buckets[st.st_size].append((entry, st))

    to_hash = [
        item
        for bucket in size_buckets.values()
        if len(bucket) >= 2
        for item in bucket
    ]

    hash_buckets: dict[tuple[int, str], list[DuplicateFile]] = defaultdict(list)
    total_to_hash = len(to_hash)
    cancelled = False

    for idx, (entry, st) in enumerate(to_hash, start=1):
        if cancel_check is not None and cancel_check():
            cancelled = True
            break

        if progress_callback is not None:
            progress_callback(idx, total_to_hash, entry.name)

        resolved_key = str(entry.resolve(strict=False))
        cached = cache.get(resolved_key)
        sha256_hex: str | None = None

        try:
            current_stat = entry.stat()
            if (
                current_stat.st_size != st.st_size
                or current_stat.st_mtime_ns != st.st_mtime_ns
            ):
                errors.append(f"{entry.name}: File changed during scan; skipped.")
                continue

            if (
                cached is not None
                and cached[0] == current_stat.st_size
                and cached[1] == current_stat.st_mtime_ns
            ):
                sha256_hex = cached[2]
            else:
                sha256_hex = _hash_file_streaming(
                    entry,
                    expected_size=current_stat.st_size,
                    expected_mtime_ns=current_stat.st_mtime_ns,
                    cancel_check=cancel_check,
                )
                cache[resolved_key] = (
                    current_stat.st_size,
                    current_stat.st_mtime_ns,
                    sha256_hex,
                )

            dup_file = DuplicateFile(
                name=entry.name,
                path=str(entry.resolve()),
                folder=str(entry.parent.resolve()),
                category=get_category(entry.suffix),
                size=current_stat.st_size,
                mtime_ns=current_stat.st_mtime_ns,
                modified=datetime.fromtimestamp(current_stat.st_mtime).strftime(
                    "%d %b %Y, %I:%M %p"
                ),
                sha256=sha256_hex,
            )
            hash_buckets[(current_stat.st_size, sha256_hex)].append(dup_file)
        except ScanCancelledError:
            cancelled = True
            break
        except (OSError, PermissionError) as error:
            errors.append(f"{entry.name}: {error}")

    groups: list[DuplicateGroup] = []
    for (file_size, sha256_hex), files in hash_buckets.items():
        if len(files) >= 2:
            sorted_files = sorted(files, key=lambda f: f.path.lower())
            groups.append(
                DuplicateGroup(
                    sha256=sha256_hex,
                    size=file_size,
                    files=sorted_files,
                )
            )

    groups.sort(key=lambda g: (g.potential_savings, g.size), reverse=True)

    duplicate_files_count = sum(g.file_count for g in groups)
    extra_copies_count = sum(g.extra_copies for g in groups)
    potential_savings = sum(g.potential_savings for g in groups)

    return DuplicateScanReport(
        folder=str(root.resolve()),
        total_files_examined=len(candidates),
        duplicate_groups=groups,
        duplicate_files_count=duplicate_files_count,
        extra_copies_count=extra_copies_count,
        potential_savings=potential_savings,
        errors=errors,
        skipped_protected=skipped_protected,
        cancelled=cancelled,
        hash_cache=cache,
    )


def revalidate_duplicate_group(group: DuplicateGroup) -> list[DuplicateFile]:
    """Re-verify every file in a duplicate group before any later user action."""
    verified: list[DuplicateFile] = []
    for item in group.files:
        p = Path(item.path)
        try:
            if not p.exists() or not p.is_file() or _is_symlink_or_reparse_point(p):
                continue
            if _is_protected_file(p):
                continue
            st = p.stat()
            if st.st_size != item.size:
                continue
            current_hash = _hash_file_streaming(p, st.st_size, st.st_mtime_ns)
            if current_hash == group.sha256:
                verified.append(item)
        except OSError:
            continue
    return verified
