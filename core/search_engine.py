from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from core.planner import is_sensitive_file


@dataclass(frozen=True, slots=True)
class SearchRecord:
    """Normalized cached file entry built from a ScanReport and optional OrganizationPlan."""

    filename: str
    filename_lower: str
    path: str
    path_lower: str
    parent_folder: str
    parent_lower: str
    extension: str
    category: str
    category_lower: str
    size: int
    modified_timestamp: float
    modified_date_str: str
    status: str
    is_protected: bool
    is_skipped: bool
    reason: str = ""
    destination: str = ""


@dataclass(slots=True)
class SearchCriteria:
    """Unified filter criteria evaluated purely in memory."""

    query: str = ""
    extension: str = ""
    category: str = ""
    min_size_bytes: int | None = None
    max_size_bytes: int | None = None
    modified_after: datetime | date | float | str | None = None
    modified_before: datetime | date | float | str | None = None
    folder_contains: str = ""
    status_filter: str = "all"
    sort_by: str = "size_desc"


def _parse_bound_timestamp(value: datetime | date | float | int | str | None, *, end_of_day: bool = False) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, date):
        dt = datetime.combine(value, time.max if end_of_day else time.min)
        return dt.timestamp()
    text = str(value).strip()
    if not text:
        return None
    # ISO date YYYY-MM-DD
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        parsed_date = date.fromisoformat(text)
        dt = datetime.combine(parsed_date, time.max if end_of_day else time.min)
        return dt.timestamp()
    parsed_dt = datetime.fromisoformat(text)
    return parsed_dt.timestamp()


def _parse_modified_timestamp(raw_modified: Any) -> tuple[float, str]:
    if isinstance(raw_modified, (int, float)):
        ts = float(raw_modified)
        return ts, datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    if isinstance(raw_modified, datetime):
        return raw_modified.timestamp(), raw_modified.strftime("%Y-%m-%d %H:%M")
    text = str(raw_modified or "").strip()
    if text:
        for fmt in ("%d %b %Y, %I:%M %p", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.strptime(text, fmt)
                return dt.timestamp(), text
            except ValueError:
                continue
        try:
            dt = datetime.fromisoformat(text)
            return dt.timestamp(), dt.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass
    return 0.0, text or "-"


def _normalize_extension(ext: str) -> str:
    cleaned = str(ext or "").strip().lower()
    if not cleaned or cleaned in {"all", "all extensions"}:
        return ""
    if not cleaned.startswith("."):
        cleaned = f".{cleaned}"
    return cleaned


class SearchIndex:
    """Pre-indexed in-memory view of scanned files for instantaneous search updates."""

    def __init__(self, records: tuple[SearchRecord, ...] = (), root_folder: str = "") -> None:
        self.records: tuple[SearchRecord, ...] = records
        self.root_folder: str = root_folder

    @classmethod
    def from_scan(cls, report: Any, plan: Any | None = None) -> SearchIndex:
        """Build an in-memory SearchIndex from an existing ScanReport and optional plan."""
        if report is None:
            return cls((), "")
        return cls.from_scans([report], plan=plan)

    @classmethod
    def from_scans(cls, reports: list[Any] | tuple[Any, ...], plan: Any | None = None) -> SearchIndex:
        """Build a unified SearchIndex across one or more ScanReports without re-scanning."""
        valid_reports = [r for r in reports if r is not None]
        if not valid_reports:
            return cls((), "")

        moves_by_source: dict[str, Any] = {}
        if plan is not None:
            for move in getattr(plan, "moves", []):
                moves_by_source[str(move.source).casefold()] = move

        skipped_reasons_by_name: dict[str, str] = {}
        if plan is not None:
            for entry in getattr(plan, "skipped", []):
                if ":" in entry:
                    fname, msg = entry.split(":", 1)
                    skipped_reasons_by_name[fname.strip().casefold()] = msg.strip()

        seen_paths: set[str] = set()
        records: list[SearchRecord] = []
        for report in valid_reports:
            for f in getattr(report, "files", []):
                src_str = str(f.path)
                key = src_str.casefold()
                if key in seen_paths:
                    continue
                seen_paths.add(key)
                src_path = Path(src_str)
                move = moves_by_source.get(key)
                sensitive = is_sensitive_file(src_path)

                if move is not None:
                    status = str(move.status)
                    category = str(move.category)
                    reason = str(getattr(move, "reason", "") or "")
                    destination = str(move.destination)
                    is_skipped = False
                elif sensitive:
                    status = "Protected"
                    category = str(f.category)
                    reason = skipped_reasons_by_name.get(
                        f.name.casefold(),
                        "Protected sensitive file",
                    )
                    destination = ""
                    is_skipped = True
                else:
                    skip_msg = skipped_reasons_by_name.get(f.name.casefold(), "")
                    if skip_msg:
                        status = "Skipped"
                        reason = skip_msg
                        is_skipped = True
                    else:
                        status = "Scanned"
                        reason = ""
                        is_skipped = False
                    category = str(f.category)
                    destination = ""

                mod_ts, mod_str = _parse_modified_timestamp(getattr(f, "modified", ""))
                raw_ext = getattr(f, "extension", "") or ""
                if raw_ext == "No extension":
                    ext = ""
                else:
                    ext = (raw_ext or src_path.suffix or "").lower()
                parent = str(src_path.parent)
                records.append(
                    SearchRecord(
                        filename=f.name,
                        filename_lower=f.name.lower(),
                        path=src_str,
                        path_lower=src_str.lower(),
                        parent_folder=parent,
                        parent_lower=parent.lower(),
                        extension=ext,
                        category=category,
                        category_lower=category.lower(),
                        size=int(getattr(f, "size", 0) or 0),
                        modified_timestamp=mod_ts,
                        modified_date_str=mod_str,
                        status=status,
                        is_protected=sensitive,
                        is_skipped=is_skipped,
                        reason=reason,
                        destination=destination,
                    )
                )

        return cls(tuple(records), str(getattr(valid_reports[0], "folder", "") or ""))

    def search(self, criteria: SearchCriteria | None = None) -> list[SearchRecord]:
        """Evaluate SearchCriteria against cached records without filesystem I/O."""
        return filter_search_records(self.records, criteria or SearchCriteria())


def filter_search_records(
    records: tuple[SearchRecord, ...] | list[SearchRecord],
    criteria: SearchCriteria,
) -> list[SearchRecord]:
    """Filter and sort cached SearchRecords purely in memory."""
    query = (criteria.query or "").strip().lower()
    ext = _normalize_extension(criteria.extension)
    raw_cat = (criteria.category or "").strip()
    cat_lower = "" if raw_cat.lower() in {"", "all", "all categories"} else raw_cat.lower()
    folder_sub = (criteria.folder_contains or "").strip().lower()
    status_filter = (criteria.status_filter or "all").strip().lower()

    after_ts = _parse_bound_timestamp(criteria.modified_after, end_of_day=False)
    before_ts = _parse_bound_timestamp(criteria.modified_before, end_of_day=True)

    results: list[SearchRecord] = []
    for rec in records:
        if query and (
            query not in rec.filename_lower
            and query not in rec.path_lower
            and query not in rec.extension
        ):
            continue
        if ext and rec.extension != ext:
            continue
        if cat_lower and rec.category_lower != cat_lower:
            continue
        if criteria.min_size_bytes is not None and rec.size < int(criteria.min_size_bytes):
            continue
        if criteria.max_size_bytes is not None and rec.size > int(criteria.max_size_bytes):
            continue
        if after_ts is not None and rec.modified_timestamp < after_ts:
            continue
        if before_ts is not None and rec.modified_timestamp > before_ts:
            continue
        if folder_sub and folder_sub not in rec.parent_lower:
            continue

        if status_filter not in {"", "all"}:
            if status_filter == "protected":
                if not rec.is_protected:
                    continue
            elif status_filter == "skipped":
                if not rec.is_skipped:
                    continue
            elif status_filter == "ready":
                if "ready" not in rec.status.lower():
                    continue
            elif status_filter not in rec.status.lower():
                continue

        results.append(rec)

    sort_by = (criteria.sort_by or "size_desc").strip().lower()
    if sort_by == "name_asc":
        results.sort(key=lambda r: (r.filename_lower, r.path_lower))
    elif sort_by == "name_desc":
        results.sort(key=lambda r: (r.filename_lower, r.path_lower), reverse=True)
    elif sort_by == "size_asc":
        results.sort(key=lambda r: (r.size, r.filename_lower))
    elif sort_by == "modified_desc":
        results.sort(key=lambda r: (r.modified_timestamp, r.filename_lower), reverse=True)
    elif sort_by == "modified_asc":
        results.sort(key=lambda r: (r.modified_timestamp, r.filename_lower))
    elif sort_by == "category_asc":
        results.sort(key=lambda r: (r.category_lower, r.filename_lower))
    else:  # size_desc
        results.sort(key=lambda r: (-r.size, r.filename_lower))

    return results
