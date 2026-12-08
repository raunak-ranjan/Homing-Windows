# Homing 0.6.0 Release Notes (Experimental Portable x64)

- **Release Version**: `0.6.0`
- **Platform**: Windows 10 / Windows 11 (x64 Portable)
- **Git Commit**: `34b022b` (`34b022b31a79397376b093574580893df139b1f4`)
- **Release Status**: **Experimental Portable Build** (unsigned `Homing.exe`; automated regression tests (`82` total: `81` passed, `1` skipped for `WinError 1314`) and Windows GitHub Actions CI (run `48181836138`) passed PyInstaller `6.22.3` build and frozen `Homing.exe --smoke-test`; manual interactive UI testing on an end-user PC remains pending)

---

## Highlights in Homing 0.6.0

### Asynchronous Folder Scanning & Responsive UI
- Moved folder scanning, custom rule loading, organisation planning, `SearchIndex` construction, and SQLite scan-history recording off the Qt GUI thread into `_TaskWorker` (`QThread`).
- Added live progress updates, overlapping-scan prevention, and safe scan cancellation (`cancel_folder_scan()`), preserving previous scan results and `current_scan_id` when a scan is cancelled or fails.
- Moved post-organisation folder rescan, plan recomputation, and `SearchIndex` refresh into `_run_organize_task()` off the GUI thread, preserving successful `OrganizationResult` summaries even if a post-refresh error occurs.

### Safety, Protection & Windows Path Hardening
- **Unified Sensitive-File Detection**: Canonical `is_sensitive_file()` predicate shared across planning, `SearchIndex`, organisation execution, and duplicate detection, consistently protecting bare `.env`, `.env.*` (`.env.local`, `.env.production`, etc.), protected extensions, and sensitive filename patterns.
- **Windows Reparse-Point Filtering in Scanner**: `scan_folder()` now uses `_is_symlink_or_reparse_point()` so Windows junctions and reparse-point files are excluded before previewing.
- **Windows 8.3 Short-Path & Ancestor-Junction Compatibility**: `_abspath_long_no_follow()` uses Win32 `GetLongPathNameW` without dereferencing symlinks or junctions, preserving traversal, internal-junction, and outside-root-junction protections.

### Retained Features from 0.5.0
- Windows 11-inspired Light / Dark / System theme UI, Dashboard Storage Insights, read-only Duplicate Finder (streaming 1 MB SHA-256), Large File Finder, read-only Empty Folder Analyzer, SQLite-persisted Custom Rules, cached `SearchIndex`, and Safe Organisation / Undo / Crash Recovery.

---

## Verification Status

| Check | Result |
| --- | --- |
| Automated unit test suite (`unittest discover -v`) | **82 tests: 81 passed, 1 skipped** (`test_24` skipped due to Windows symlink creation privilege `WinError 1314`) |
| Windows CI build (`windows-latest`, run `48181836138`, commit `34b022b`) | **Passed** — built `--onedir` executable via `PyInstaller 6.22.3` (`Homing.spec`) |
| Frozen `Homing.exe` CI smoke test (`--smoke-test`) | **Passed** — launched actual frozen `Homing.exe` with isolated `LOCALAPPDATA`, verified SQLite database initialization and `PRAGMA integrity_check` |
| Portable CI artifact packaging & upload | **Passed** (`Homing-0.6.0-Windows-x64-CI`) |
| Manual interactive UI testing on an end-user Windows PC | **Pending** (unsigned `Homing.exe`; local build host blocks unsigned `.exe` via Windows Application Control `WinError 4551`) |
