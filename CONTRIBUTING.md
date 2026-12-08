# Contributing to Homing

Thank you for your interest in Homing for Windows. Please note that no specific support response time or maintenance schedule is promised for issues or pull requests.

---

## Reporting Bugs

When opening a bug report, please include:

- Your Windows version and architecture (e.g., Windows 11 x64).
- Whether you ran from source (include Python and PySide6 versions) or from a portable build.
- Clear steps to reproduce the issue and expected vs. actual behavior.
- Any traceback or error text — **scrub personal usernames, real folder contents, and private file paths** before posting.

---

## Requesting Features

- Describe the file-management workflow problem clearly before proposing UI or engine changes.
- Proposals must align with Homing's local-first, non-destructive design: no automatic unapproved file moves, no silent deletion, and no cloud/telemetry integrations.

---

## Development Setup

1. Create and activate an isolated Python 3.11+ virtual environment inside the cloned directory:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install PySide6
   ```
2. Run the application from source:
   ```powershell
   .\.venv\Scripts\python.exe main.py
   ```
   To keep your normal `database/homing.db` separate while testing UI changes, set `HOMING_DB_PATH` to a temporary path before launching.

---

## Running Tests

Run the full automated test suite before submitting changes:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

Also verify Python bytecode compilation and Git formatting checks:

```powershell
.\.venv\Scripts\python.exe -m py_compile main.py core/*.py ui/*.py test_*.py
git diff --check
```

All filesystem, organisation, Undo, recovery, and packaging tests must use `tempfile.TemporaryDirectory()` and isolated SQLite databases — never modify real user files in tests.

---

## Code Quality Expectations

- Keep changes focused, modular, and single-purpose with clear docstrings and early returns.
- Preserve existing sensitive-file protections, symlink/reparse checks, collision protection, and SQLite transaction logging.
- Avoid duplicating safety logic across modules; reuse helpers from `core/` (`core/database.py`, `core/organizer.py`, `core/rules_engine.py`, `core/planner.py`).
- Keep UI updates consistent with `ui/theme.py` (both Light and Dark modes) and avoid blocking the Qt event loop on long scans.

---

## Privacy & Security Expectations

- Homing is 100% local-first: do not introduce telemetry, analytics, external network requests, or cloud storage dependencies.
- Never commit `.venv/`, `database/*.db`, `__pycache__/`, `.env*`, `.log` files, `build/`, `dist/`, `*.zip`, screenshots containing real personal files, or secrets/credentials.
- If you discover a safety or security flaw (such as path traversal, symlink bypass, or accidental overwrite risk), report it clearly without exploiting real user data.
