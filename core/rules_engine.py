from __future__ import annotations

from dataclasses import dataclass, field
import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any

from core.database import (
    create_rule,
    delete_rule,
    get_rules,
    set_rule_enabled,
)


_INVALID_SEGMENT_CHARS = set('<>:"|?*')
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


@dataclass(slots=True)
class OrganisationRule:
    """User-defined priority-based rule mapping matching files to a category folder."""

    id: int | None
    name: str
    target_category: str
    priority: int = 100
    enabled: bool = True
    extension: str | None = None
    name_pattern: str | None = None
    min_size_bytes: int | None = None
    max_size_bytes: int | None = None
    source_category: str | None = None
    created_at: str | None = None

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> OrganisationRule:
        """Build an OrganisationRule from a database dictionary."""
        return cls(
            id=row.get("id"),
            name=str(row.get("name", "")).strip(),
            target_category=str(row.get("target_category", "")).strip(),
            priority=int(row.get("priority", 100)),
            enabled=bool(row.get("enabled", True)),
            extension=row.get("extension") or None,
            name_pattern=row.get("name_pattern") or None,
            min_size_bytes=row.get("min_size_bytes"),
            max_size_bytes=row.get("max_size_bytes"),
            source_category=row.get("source_category") or None,
            created_at=row.get("created_at"),
        )


@dataclass(slots=True)
class RuleEvaluation:
    """Outcome of evaluating all enabled rules against a single file."""

    winning_rule: OrganisationRule | None
    matched_rules: list[OrganisationRule] = field(default_factory=list)
    has_conflict: bool = False
    reason: str = ""


@dataclass(slots=True)
class RulePreviewItem:
    """Non-destructive rule preview entry for a single scanned file."""

    filename: str
    source: str
    destination: str
    target_category: str
    matched_rule: str
    conflicting_rules: list[str]
    reason: str
    status: str


@dataclass(slots=True)
class RulePreviewReport:
    """Result of previewing rules across a ScanReport without touching disk."""

    items: list[RulePreviewItem]
    conflicts_count: int
    skipped: list[str]
    total_files: int


def validate_target_category(target_category: str) -> str:
    """Validate and normalize a relative category folder path inside the scanned root.

    Rejects empty strings, drive letters, absolute paths, parent traversals (..),
    reserved Windows device names, and invalid filename characters.
    """
    raw = str(target_category or "").strip()
    if not raw:
        raise ValueError("Target category cannot be empty.")

    if raw.startswith(("/", "\\")) or ":" in raw:
        raise ValueError(f"Target category must be relative, got: {target_category!r}")

    normalized_slashes = raw.replace("\\", "/")
    parts = [part.strip() for part in normalized_slashes.split("/")]
    if any(not part for part in parts):
        raise ValueError(f"Target category contains empty path segments: {target_category!r}")

    cleaned_parts: list[str] = []
    for part in parts:
        if part in {".", ".."}:
            raise ValueError(f"Path traversal is not allowed in target category: {target_category!r}")
        if any(ord(ch) < 32 or ch in _INVALID_SEGMENT_CHARS for ch in part):
            raise ValueError(f"Target category contains invalid characters: {part!r}")
        if part.endswith(".") or part.endswith(" "):
            raise ValueError(f"Target category segment cannot end with dot or space: {part!r}")
        stem = part.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            raise ValueError(f"Target category uses reserved Windows name: {part!r}")
        cleaned_parts.append(part)

    return str(PurePosixPath(*cleaned_parts))


def _normalize_extensions(extension_spec: str | None) -> list[str]:
    if not extension_spec:
        return []
    tokens = []
    for part in str(extension_spec).split(","):
        cleaned = part.strip().lower()
        if not cleaned:
            continue
        if not cleaned.startswith("."):
            cleaned = f".{cleaned}"
        tokens.append(cleaned)
    return tokens


def rule_matches_file(
    rule: OrganisationRule,
    *,
    filename: str,
    extension: str,
    size_bytes: int,
    base_category: str,
) -> bool:
    """Return True if an enabled rule matches all specified file attributes."""
    if not rule.enabled:
        return False

    has_condition = False

    ext_list = _normalize_extensions(rule.extension)
    if ext_list:
        has_condition = True
        if (extension or "").lower() not in ext_list:
            return False

    if rule.name_pattern and rule.name_pattern.strip():
        has_condition = True
        pattern = rule.name_pattern.strip().lower()
        fname_lower = (filename or "").lower()
        if any(token in pattern for token in ("*", "?", "[")):
            if not fnmatch.fnmatch(fname_lower, pattern):
                return False
        elif pattern not in fname_lower:
            return False

    if rule.min_size_bytes is not None:
        has_condition = True
        if size_bytes < int(rule.min_size_bytes):
            return False

    if rule.max_size_bytes is not None:
        has_condition = True
        if size_bytes > int(rule.max_size_bytes):
            return False

    if rule.source_category and rule.source_category.strip():
        has_condition = True
        if (base_category or "").strip().lower() != rule.source_category.strip().lower():
            return False

    return has_condition


def _describe_rule_match(rule: OrganisationRule) -> str:
    criteria: list[str] = []
    if rule.extension:
        criteria.append(f"ext={rule.extension}")
    if rule.name_pattern:
        criteria.append(f"name~{rule.name_pattern}")
    if rule.min_size_bytes is not None:
        criteria.append(f"size>={rule.min_size_bytes}B")
    if rule.max_size_bytes is not None:
        criteria.append(f"size<={rule.max_size_bytes}B")
    if rule.source_category:
        criteria.append(f"category={rule.source_category}")
    summary = ", ".join(criteria) if criteria else "matched"
    return f"Rule '{rule.name}' (priority {rule.priority}: {summary})"


def evaluate_rules_for_file(
    rules: list[OrganisationRule],
    *,
    filename: str,
    extension: str,
    size_bytes: int,
    base_category: str,
) -> RuleEvaluation:
    """Evaluate rules in priority order and expose any conflicting matches."""
    ordered = sorted(
        rules,
        key=lambda r: (int(r.priority), r.id if r.id is not None else 10**9, r.name.lower()),
    )
    matched = [
        rule
        for rule in ordered
        if rule_matches_file(
            rule,
            filename=filename,
            extension=extension,
            size_bytes=size_bytes,
            base_category=base_category,
        )
    ]
    if not matched:
        return RuleEvaluation(winning_rule=None, matched_rules=[], has_conflict=False, reason="")

    winner = matched[0]
    conflicting_targets = {
        r.target_category for r in matched[1:] if r.target_category != winner.target_category
    }
    has_conflict = len(matched) > 1 and bool(conflicting_targets)
    reason = _describe_rule_match(winner)
    if has_conflict:
        others = ", ".join(
            f"'{r.name}' -> {r.target_category} (p{r.priority})" for r in matched[1:]
        )
        reason = f"{reason}; overrides conflicting rule(s): {others}"

    return RuleEvaluation(
        winning_rule=winner,
        matched_rules=matched,
        has_conflict=has_conflict,
        reason=reason,
    )


def save_rule(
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
    db_path: Path | None = None,
) -> int:
    """Validate and persist a custom organisation rule in SQLite."""
    cleaned_name = str(name or "").strip()
    if not cleaned_name:
        raise ValueError("Rule name cannot be empty.")

    safe_target = validate_target_category(target_category)

    if min_size_bytes is not None and min_size_bytes < 0:
        raise ValueError("Minimum size must be non-negative.")
    if max_size_bytes is not None and max_size_bytes < 0:
        raise ValueError("Maximum size must be non-negative.")
    if (
        min_size_bytes is not None
        and max_size_bytes is not None
        and min_size_bytes > max_size_bytes
    ):
        raise ValueError("Minimum size cannot exceed maximum size.")

    normalized_ext = ", ".join(_normalize_extensions(extension)) if extension else None
    cleaned_pattern = name_pattern.strip() if name_pattern and name_pattern.strip() else None
    cleaned_source_cat = (
        source_category.strip() if source_category and source_category.strip() else None
    )

    if not any(
        [
            normalized_ext,
            cleaned_pattern,
            min_size_bytes is not None,
            max_size_bytes is not None,
            cleaned_source_cat,
        ]
    ):
        raise ValueError("Rule must specify at least one matching condition.")

    return create_rule(
        cleaned_name,
        safe_target,
        priority=int(priority),
        enabled=bool(enabled),
        extension=normalized_ext,
        name_pattern=cleaned_pattern,
        min_size_bytes=min_size_bytes,
        max_size_bytes=max_size_bytes,
        source_category=cleaned_source_cat,
        db_path=db_path,
    )


def load_rules(
    *,
    enabled_only: bool = False,
    db_path: Path | None = None,
) -> list[OrganisationRule]:
    """Load persisted rules ordered by priority."""
    rows = get_rules(enabled_only=enabled_only, db_path=db_path)
    return [OrganisationRule.from_dict(row) for row in rows]


def toggle_rule(rule_id: int, enabled: bool, db_path: Path | None = None) -> None:
    """Enable or disable a stored rule."""
    set_rule_enabled(rule_id, enabled, db_path=db_path)


def remove_rule(rule_id: int, db_path: Path | None = None) -> None:
    """Delete a stored rule."""
    delete_rule(rule_id, db_path=db_path)


def preview_rules(
    report: Any,
    rules: list[OrganisationRule] | None = None,
    *,
    db_path: Path | None = None,
) -> RulePreviewReport:
    """Preview which scanned files match rules and highlight rule conflicts without moving files."""
    from core.organizer import (
        _is_protected_file,
        _is_symlink_or_reparse_point,
        _validate_within_root,
    )

    active_rules = (
        [r for r in rules if r.enabled]
        if rules is not None
        else load_rules(enabled_only=True, db_path=db_path)
    )
    root = Path(report.folder)
    items: list[RulePreviewItem] = []
    skipped: list[str] = []
    conflicts_count = 0

    for scanned in getattr(report, "files", []):
        source = Path(scanned.path)
        if _is_protected_file(source) or _is_symlink_or_reparse_point(source):
            skipped.append(f"{scanned.name}: Protected or symlink file skipped")
            continue

        evaluation = evaluate_rules_for_file(
            active_rules,
            filename=scanned.name,
            extension=scanned.extension,
            size_bytes=int(scanned.size),
            base_category=scanned.category,
        )
        if evaluation.winning_rule is None:
            continue

        try:
            safe_target = validate_target_category(evaluation.winning_rule.target_category)
        except ValueError as exc:
            skipped.append(f"{scanned.name}: Invalid rule target ({exc})")
            continue

        target_folder = root.joinpath(*PurePosixPath(safe_target).parts)
        destination = target_folder / scanned.name
        try:
            _validate_within_root(source, root)
            _validate_within_root(destination, root)
        except ValueError as exc:
            skipped.append(f"{scanned.name}: Unsafe path ({exc})")
            continue

        if evaluation.has_conflict:
            conflicts_count += 1

        if source.parent == target_folder:
            status = "Already in target"
        elif evaluation.has_conflict:
            status = "Rule conflict resolved"
        else:
            status = "Rule matched"

        items.append(
            RulePreviewItem(
                filename=scanned.name,
                source=str(source),
                destination=str(destination),
                target_category=safe_target,
                matched_rule=evaluation.winning_rule.name,
                conflicting_rules=[r.name for r in evaluation.matched_rules[1:]],
                reason=evaluation.reason,
                status=status,
            )
        )

    return RulePreviewReport(
        items=items,
        conflicts_count=conflicts_count,
        skipped=skipped,
        total_files=len(getattr(report, "files", [])),
    )
