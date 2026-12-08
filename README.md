# Homing for Windows (`0.6.0`)

A local-first Windows desktop utility built with Python 3.11, PySide6, and SQLite to inspect, search, categorise, and safely organise cluttered user folders (**Downloads** and **Desktop**) without cloud uploads, telemetry, or unapproved file changes.

> **Experimental Portable Build Warning**: `0.6.0` remains **experimental**. Local automated regression tests (`82` tests across 11 modules: `81` passed, `1` skipped due to Windows symlink creation privilege `WinError 1314`) have passed, and the prior `0.5.0` CI pipeline (run `48154903055`) verified PyInstaller `--onedir` packaging and frozen `Homing.exe --smoke-test` startup; a fresh `0.6.0` Windows CI build will run on push, and **manual interactive testing on an end-user Windows machine is still pending**. `Homing.exe` is **unsigned**, and Windows Application Control (`WinError 4551`) may block unsigned executables on protected systems; do **not** disable Windows security protections to run unsigned binaries.

---

## Main Features

- **Dashboard & Storage Insights**: Displays `Total Files`, `Total Storage`, `Ready to Organise`, and `Protected / Skipped` metrics alongside category storage distribution, recent activity, top largest files, duplicate potential savings vs. confirmed recoverable space (`0 B` in read-only mode), and empty folder counts.
- **File Preview & Smart Categorisation**: Reviews proposed moves across `Documents`, `Images`, `Videos`, `Audio`, `Archives`, `Installers`, `Code`, and `Others` with an explainable `Why / Rule` column and non-destructive per-file `Override Category` / `Reset Category` controls (changing only target folder destination, never extensions or contents).
- **Unified Advanced Search**: Cached in-memory `SearchIndex` supporting responsive filtering in **File Preview** across filename, extension, category, minimum/maximum size, modified date range, folder path, and `Ready for review` / `Protected / Sensitive` / `Skipped` status without re-scanning drives per keystroke.
- **Duplicate Finder**: Read-only exact duplicate scanner using file-size pre-grouping, streaming 1 MB SHA-256 verification, in-memory hash caching, symlink/protected-file exclusion, scan cancellation, group SHA-256 re-verification, and review-only copy marking.
- **Large File Finder**: Scans for oversized files via size presets (`> 100 MB`, `> 500 MB`, `> 1 GB`, `> 5 GB`) or custom MB thresholds with in-memory search, category filtering, sorting, and cancellation.
- **Empty Folder Analyzer**: Read-only detection of completely empty folders and nested-only-empty directory trees with nesting depth reporting (inaccessible, protected, system, symlink/reparse, and active DB directories are excluded).
- **Custom Organisation Rules**: SQLite-persisted priority-ordered rules supporting custom/nested relative target folders (with path-traversal validation), conflict visibility, and non-destructive preview against the active scan.
- **Asynchronous Folder Scanning & Responsive UI**: Runs folder scanning, rule loading, organisation planning, `SearchIndex` construction, and scan-history recording in a background `QThread` (`_TaskWorker`) with progress updates, cancellation support, overlapping-scan prevention, and background post-organisation refresh.
- **Safe Organisation, Undo & Crash Recovery**: Requires explicit checkbox approval and modal confirmation before moving files; resolves destination collisions automatically; stages cross-volume moves with SHA-256 verification; supports individual and full-session Undo; and reconciles interrupted operations on startup.
- **Light, Dark & System Themes**: Supports **System (Follow Windows)**, **Light**, and **Dark** themes with Electric Blue accents via `QSettings`.

---

## Screenshots

*(No screenshots are committed to this repository yet. Placeholders below mark the primary UI views.)*

- **[Placeholder]** Dashboard & Storage Insights (Light / Dark theme)
- **[Placeholder]** File Preview with Advanced Search & `Why / Rule` explanations
- **[Placeholder]** Duplicate Finder / Large Files / Empty Folders / Custom Rules

---

## Technology Stack

- **Language**: Python 3.11
- **GUI Framework**: PySide6 (QtWidgets / QtGui / QtCore)
- **Database**: SQLite 3 (local persistent history, transaction logs, Undo state, and custom rules)
- **Packaging**: PyInstaller `6.22.3` (`--onedir` Windows GUI specification in `Homing.spec`)

---

## System Requirements

- **Operating System**: Windows 10 or Windows 11 (64-bit / x64)
- **Privileges**: Standard user account (`requestedExecutionLevel="asInvoker"`; administrator rights are not required)
- **Running from Source**: Python 3.11+ and `PySide6`

---

## Installation & Launch

### Running from Source

1. Clone the repository and open a PowerShell prompt inside the project folder:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install PySide6
   ```
2. Launch Homing:
   ```powershell
   .\.venv\Scripts\python.exe main.py
   ```
   In development mode, the SQLite database is stored locally at `database/homing.db` (or at the path set via `HOMING_DB_PATH`).

### Experimental Portable Package (`Homing-v0.6.0-Portable-x64.zip`)

- Always extract the **entire** ZIP folder to a permanent writable user location before launching, keeping `Homing.exe` and the `_internal\` directory side-by-side.
- Do **not** launch `Homing.exe` directly from inside the ZIP file in Windows Explorer.
- In packaged mode, user history and custom rules are stored per user outside the application directory at:
  `%LOCALAPPDATA%\Homing\homing.db`
- See `release/docs/v0.6.0/README.txt`, `release/docs/v0.6.0/USER_GUIDE.pdf`, and `release/docs/v0.6.0/SECURITY_AND_LIMITATIONS.txt` for full `0.6.0` portable setup and update instructions.

---

## Running Tests

Run the full automated regression suite (`82` tests across 11 test modules — `81` passed, `1` skipped when Windows does not grant symlink creation privilege `WinError 1314`) using `unittest`:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

> **Note**: All unit tests — including filesystem mutation, scanner, planner, database, packaging, and Stage 2 suites — run exclusively inside isolated temporary directories and do not access your real `Downloads` or `Desktop` folders.

---

## Privacy & Security Approach

- **100% Local Processing**: No cloud uploads, analytics, update network calls, or telemetry exist in the codebase.
- **No Automatic Changes**: Launching Homing or running a scan never moves, renames, or deletes user files.
- **Sensitive-File Protection**: Automatically skips protected extensions (`.pem`, `.key`, `.p12`, `.pfx`, `.kdbx`, `.env`, `.asc`, `.gpg`), `.env.*` files, symlinks/Windows reparse points, and sensitive filename patterns (passwords, credentials, recovery/backup codes, API tokens/keys, SSH keys, etc.).
- **Atomic & Verified Moves**: Same-volume moves avoid overwrites via collision renaming; cross-volume moves copy to a tracked temporary file, verify SHA-256 integrity, publish atomically, and only then remove the source.

---

## Important Limitations

- **Experimental Compiled EXE Execution Status**: Automated Windows CI (`0.5.0` run `48154903055`) previously verified PyInstaller `--onedir` packaging and frozen `Homing.exe --smoke-test` startup with isolated `LOCALAPPDATA` SQLite checks; a fresh `0.6.0` CI build is triggered upon push. **Manual interactive testing on an end-user Windows machine is still pending**, and `Homing.exe` is **unsigned** (Windows Application Control / Smart App Control, e.g. `WinError 4551`, may block unsigned binaries; never disable Windows security protections).
- **Read-Only Inspection Scopes**: Duplicate Finder (copy marking only) and Empty Folder Analyzer are strictly read-only in `0.6.0` and do not delete files or folders.
- **Undo Limitations**: Undo verifies file integrity and destination safety before restoring. If an organised file was externally modified (size, SHA-256, or timestamp change), deleted, moved elsewhere, or collides with another file at its original path, Undo refuses silent overwrite and reports the issue cleanly (ambiguous recovery items are surfaced for explicit manual resolution).

---

## Project Structure

```text
Homing-Windows-Public/
├── .gitignore
├── CONTRIBUTING.md
├── Homing.spec
├── README.md
├── main.py
├── assets/
│   └── icons/
│       └── homing.ico
├── core/
│   ├── database.py
│   ├── duplicate_finder.py
│   ├── folder_analyzer.py
│   ├── large_file_finder.py
│   ├── organizer.py
│   ├── planner.py
│   ├── rules_engine.py
│   ├── scanner.py
│   └── search_engine.py
├── release/
│   ├── SHA256SUMS.txt
│   └── docs/
│       ├── README.txt            (0.5.0 historical docs)
│       ├── RELEASE_NOTES.md      (0.5.0 historical notes)
│       ├── SECURITY_AND_LIMITATIONS.txt
│       ├── USER_GUIDE.pdf
│       └── v0.6.0/
│           ├── README.txt
│           ├── RELEASE_NOTES.md
│           ├── SECURITY_AND_LIMITATIONS.txt
│           └── USER_GUIDE.pdf
├── ui/
│   ├── components.py
│   ├── dashboard.py
│   ├── icons.py
│   ├── stage2_pages.py
│   └── theme.py
└── test_*.py               (11 unit test modules)
```

---

## License

No license has been selected yet. All rights reserved.
