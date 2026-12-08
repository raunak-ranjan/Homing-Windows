
import os
from pathlib import Path
from dataclasses import dataclass
from datetime import datetime
from collections import defaultdict
import stat
from typing import Callable


# File categories and their extensions
FILE_CATEGORIES = {
    "Images": {
        ".jpg", ".jpeg", ".png", ".gif", ".bmp",
        ".webp", ".svg", ".tiff", ".ico", ".heic"
    },

    "Videos": {
        ".mp4", ".mkv", ".mov", ".avi", ".wmv",
        ".flv", ".webm", ".m4v"
    },

    "Audio": {
        ".mp3", ".wav", ".aac", ".flac", ".ogg",
        ".m4a", ".wma"
    },

    "Documents": {
        ".pdf", ".doc", ".docx", ".txt", ".rtf",
        ".odt", ".xls", ".xlsx", ".csv", ".ppt",
        ".pptx", ".md"
    },

    "Archives": {
        ".zip", ".rar", ".7z", ".tar", ".gz",
        ".bz2", ".xz"
    },

    "Installers": {
        ".exe", ".msi", ".msix", ".appx", ".iso"
    },

    "Code": {
        ".py", ".js", ".ts", ".html", ".css",
        ".java", ".cpp", ".c", ".cs", ".json",
        ".xml", ".yaml", ".yml", ".sql", ".php"
    }
}


@dataclass
class ScannedFile:
    name: str
    path: str
    extension: str
    category: str
    size: int
    modified: str


@dataclass
class ScanReport:
    folder: str
    files: list
    categories: dict
    total_files: int
    total_size: int
    errors: list
    cancelled: bool = False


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


def get_category(extension: str) -> str:
    """Identify a file category using its extension."""

    extension = extension.lower()

    for category, extensions in FILE_CATEGORIES.items():
        if extension in extensions:
            return category

    return "Others"


def format_size(size: int) -> str:
    """Convert bytes into a readable size."""

    units = ["B", "KB", "MB", "GB", "TB"]

    value = float(size)

    for unit in units:
        if value < 1024 or unit == "TB":
            return f"{value:.2f} {unit}"

        value /= 1024

    return f"{value:.2f} TB"


def scan_folder(
    folder_path: str,
    *,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> ScanReport:
    """
    Scan files directly inside a folder.

    Safety:
    - Does not move files.
    - Does not delete files.
    - Does not modify files.
    - Does not enter subdirectories.
    - Skips symbolic links and reparse points.
    """

    folder = Path(folder_path).expanduser()

    scanned_files = []
    errors = []
    category_counts = defaultdict(int)
    total_size = 0
    cancelled = False

    if not folder.exists():
        raise FileNotFoundError(f"Folder not found: {folder}")

    if not folder.is_dir():
        raise NotADirectoryError(f"Not a folder: {folder}")

    try:
        for item in folder.iterdir():
            if cancel_check is not None and cancel_check():
                cancelled = True
                break

            try:
                if _is_symlink_or_reparse_point(item) or not item.is_file():
                    continue

                stats = item.stat()
                extension = item.suffix.lower()

                category = get_category(extension)

                file_info = ScannedFile(
                    name=item.name,
                    path=str(item.resolve()),
                    extension=extension or "No extension",
                    category=category,
                    size=stats.st_size,
                    modified=datetime.fromtimestamp(
                        stats.st_mtime
                    ).strftime("%d %b %Y, %I:%M %p")
                )

                scanned_files.append(file_info)

                category_counts[category] += 1
                total_size += stats.st_size

                if progress_callback is not None and (
                    len(scanned_files) == 1 or len(scanned_files) % 25 == 0
                ):
                    progress_callback(len(scanned_files), 0, item.name)

            except (OSError, PermissionError) as error:
                errors.append(f"{item.name}: {error}")

    except (OSError, PermissionError) as error:
        errors.append(f"Folder access error: {error}")

    scanned_files.sort(
        key=lambda file: file.name.lower()
    )

    return ScanReport(
        folder=str(folder.resolve()),
        files=scanned_files,
        categories=dict(category_counts),
        total_files=len(scanned_files),
        total_size=total_size,
        errors=errors,
        cancelled=cancelled,
    )
