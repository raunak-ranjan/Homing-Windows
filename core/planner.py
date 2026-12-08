
import os
from pathlib import Path, PurePosixPath
from dataclasses import dataclass, field
from collections import Counter

from core.rules_engine import (
    OrganisationRule,
    evaluate_rules_for_file,
    validate_target_category,
)


# Extensions that commonly contain sensitive credentials
PROTECTED_EXTENSIONS = {
    ".pem", ".key", ".p12", ".pfx",
    ".kdbx", ".env", ".asc", ".gpg"
}

# Sensitive filename patterns
PROTECTED_PATTERNS = {
    "password",
    "credential",
    "recovery code",
    "backup code",
    "api key",
    "api_token",
    "access token",
    "private key",
    "ssh key",
    "secret key",
    "authenticator",
    "id_rsa",
    "id_ed25519",
    ".npmrc",
    ".pypirc",
    ".netrc"
}


@dataclass
class PlannedMove:
    filename: str
    source: str
    destination: str
    category: str
    status: str
    expected_size: int | None = None
    expected_mtime_ns: int | None = None
    reason: str = ""
    matched_rule: str | None = None
    conflicting_rules: list[str] = field(default_factory=list)


@dataclass
class OrganizationPlan:
    moves: list
    skipped: list
    category_counts: dict
    total_files: int


def is_sensitive_file(file_path: Path) -> bool:
    """Conservatively identify potentially sensitive files."""

    path = Path(file_path)
    name = path.name.lower()

    if name == ".env" or name.startswith(".env."):
        return True

    if path.suffix.lower() in PROTECTED_EXTENSIONS:
        return True

    if name in PROTECTED_PATTERNS:
        return True

    if any(pattern in name for pattern in PROTECTED_PATTERNS):
        return True

    return False


def get_unique_destination(destination: Path, reserved: set) -> Path:
    """Find a destination that will not overwrite another file."""

    candidate = destination
    counter = 1

    while (
        candidate.exists()
        or str(candidate).casefold() in reserved
    ):
        candidate = destination.with_name(
            f"{destination.stem} ({counter}){destination.suffix}"
        )
        counter += 1

    return candidate


def explain_base_category(filename: str, extension: str, category: str) -> str:
    """Return a concise explanation for the default category assignment."""
    lower_name = (filename or "").lower()
    ext_label = (extension or "").lower() or "(no extension)"

    if category == "Images" and ("screenshot" in lower_name or "screen shot" in lower_name):
        return f"Screenshot filename + {ext_label} -> Images"
    if category == "Documents" and any(
        token in lower_name for token in ("invoice", "receipt", "statement", "tax", "resume", "cv")
    ):
        return f"Document keyword + {ext_label} -> Documents"
    if category == "Installers" and any(token in lower_name for token in ("setup", "installer")):
        return f"Installer package ({ext_label}) -> Installers"
    if category == "Archives" and any(token in lower_name for token in ("backup", "archive")):
        return f"Archive filename + {ext_label} -> Archives"
    if category == "Others":
        return f"Unmapped extension {ext_label} -> Others"
    return f"Extension {ext_label} -> {category}"


def _normalize_override_path_key(path: Path | str) -> str:
    """Normalize a file path for consistent override lookup across short/long paths."""
    try:
        resolved = Path(path).expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        resolved = Path(os.path.abspath(str(path)))
    return os.path.normcase(str(resolved)).casefold()


def create_organization_plan(
    report,
    *,
    rules: list[OrganisationRule] | None = None,
    category_overrides: dict[str, str] | None = None,
) -> OrganizationPlan:
    """Generate a safe organisation preview without moving files."""

    root = Path(report.folder)

    planned_moves = []
    skipped_files = []
    category_counts = Counter()
    reserved_destinations = set()

    normalized_overrides: dict[str, str] = {}
    if category_overrides:
        for raw_src, raw_cat in category_overrides.items():
            normalized_overrides[_normalize_override_path_key(raw_src)] = raw_cat

    active_rules = [rule for rule in (rules or []) if getattr(rule, "enabled", True)]

    for file in report.files:

        source = Path(file.path)

        if not source.exists():
            skipped_files.append(
                f"{file.name}: Source no longer exists"
            )
            continue

        if source.is_symlink() or not source.is_file():
            skipped_files.append(
                f"{file.name}: Not a regular file"
            )
            continue

        # Protect potentially sensitive files
        if is_sensitive_file(source):
            skipped_files.append(
                f"{file.name}: Potentially sensitive file"
            )
            continue

        target_category = file.category
        reason = explain_base_category(file.name, file.extension, file.category)
        matched_rule_name: str | None = None
        conflicting_rules: list[str] = []

        override_cat = normalized_overrides.get(_normalize_override_path_key(source))
        if override_cat is not None:
            try:
                target_category = validate_target_category(override_cat)
                reason = f"User category override -> '{target_category}'"
            except ValueError as exc:
                skipped_files.append(f"{file.name}: Invalid category override ({exc})")
                continue
        elif active_rules:
            evaluation = evaluate_rules_for_file(
                active_rules,
                filename=file.name,
                extension=file.extension,
                size_bytes=int(getattr(file, "size", 0) or 0),
                base_category=file.category,
            )
            if evaluation.winning_rule is not None:
                try:
                    target_category = validate_target_category(evaluation.winning_rule.target_category)
                    matched_rule_name = evaluation.winning_rule.name
                    conflicting_rules = [r.name for r in evaluation.matched_rules[1:]]
                    reason = evaluation.reason
                except ValueError as exc:
                    skipped_files.append(f"{file.name}: Invalid rule destination ({exc})")
                    continue

        category_folder = root.joinpath(*PurePosixPath(target_category).parts)

        destination = category_folder / file.name

        if source.parent == category_folder:
            skipped_files.append(
                f"{file.name}: Already organised"
            )
            continue

        try:
            source_stat = source.stat()
        except OSError:
            skipped_files.append(
                f"{file.name}: Unable to read file metadata"
            )
            continue

        destination = get_unique_destination(
            destination,
            reserved_destinations
        )

        reserved_destinations.add(
            str(destination).casefold()
        )

        planned_moves.append(
            PlannedMove(
                filename=file.name,
                source=str(source),
                destination=str(destination),
                category=target_category,
                status="Ready for review",
                expected_size=source_stat.st_size,
                expected_mtime_ns=source_stat.st_mtime_ns,
                reason=reason,
                matched_rule=matched_rule_name,
                conflicting_rules=conflicting_rules,
            )
        )

        category_counts[target_category] += 1

    return OrganizationPlan(
        moves=planned_moves,
        skipped=skipped_files,
        category_counts=dict(category_counts),
        total_files=len(planned_moves)
    )
