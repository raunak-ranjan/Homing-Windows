# Homing 0.6.0 Release Notes (Experimental Portable x64)

- **Release Version**: `0.6.0`
- **Platform**: Windows 10 / Windows 11 (x64 Portable)
- **Release Status**: **Experimental Portable Build** (unsigned `Homing.exe`; local automated regression tests pass (`82` tests: `81` passed, `1` skipped for `WinError 1314`); `0.6.0` Windows CI build & `--smoke-test` pending push; manual interactive UI testing on an end-user PC pending)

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
| Windows CI build & `--smoke-test` (`windows-latest`) | **Pending `0.6.0` push** (prior `0.5.0` CI run `48154903055` passed PyInstaller `6.22.3` build and frozen `Homing.exe --smoke-test`) |
| Manual interactive UI testing on an end-user Windows PC | **Pending** (unsigned `Homing.exe`; local build host blocks unsigned `.exe` via Windows Application Control `WinError 4551`) |
