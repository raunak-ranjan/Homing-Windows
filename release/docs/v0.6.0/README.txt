========================================================================
HOMING FOR WINDOWS — VERSION 0.6.0 (EXPERIMENTAL PORTABLE BUILD - x64)
========================================================================

STATUS NOTICE — EXPERIMENTAL PORTABLE BUILD
-------------------------------------------
Homing 0.6.0 Portable (Windows 10/11 x64) is an EXPERIMENTAL PORTABLE
BUILD (Git commit 34b022b). All 82 automated unit tests (81 passed,
1 skipped due to Windows symlink creation privilege WinError 1314) and
Windows GitHub Actions CI (run 48181836138) passed — including the
PyInstaller 6.22.3 --onedir build, frozen Homing.exe --smoke-test
with isolated LOCALAPPDATA SQLite initialization and integrity checks,
and portable artifact packaging/upload. However, full manual interactive
UI testing on an end-user Windows PC remains pending.

Do NOT treat this portable build as a fully runtime-tested public
release. Read SECURITY_AND_LIMITATIONS.txt before running.


1. WHAT IS HOMING?
------------------
Homing is a local-first Windows desktop utility that helps you inspect,
categorise, search, and safely organise clutter in your Downloads and
Desktop folders without cloud uploads, telemetry, or automatic unapproved
changes.


2. WHAT'S NEW & MAIN FEATURES IN 0.6.0
--------------------------------------
* Asynchronous Folder Scanning: Folder scanning, custom rule loading,
  organisation planning, SearchIndex construction, and scan-history
  recording run in a background QThread (_TaskWorker) with progress
  updates, cancellation support, and overlapping-scan prevention.
* Background Post-Organisation Refresh: After approved files are moved,
  the folder rescan, plan recomputation, and SearchIndex refresh run
  off the GUI thread with resilient warning handling.
* Unified Sensitive-File & Reparse-Point Protection: Canonical detection
  now flags bare .env and .env.* files consistently across preview,
  search, duplicate detection, and execution, and scan_folder() excludes
  Windows junctions and reparse-point files.
* Windows 8.3 Short-Path & Ancestor-Junction Compatibility: Safe
  non-dereferencing GetLongPathNameW normalization and containment
  checks preserve symlink/junction protection under Windows short paths.
* Dashboard, File Preview, Search, Stage 2 Scanners (Duplicate Finder,
  Large File Finder, Empty Folder Analyzer), Custom Rules, Safe
  Organisation & Undo, Crash Recovery, and Light/Dark/System themes.


3. SUPPORTED ARCHITECTURE
-------------------------
* Operating System: Windows 10 / Windows 11 (64-bit / x64)
* Runtime: Self-contained portable package (Python 3.11 + PySide6
  bundled inside the _internal directory; no separate Python needed)


4. HOW TO EXTRACT AND START HOMING
----------------------------------
IMPORTANT: Do NOT run Homing.exe directly from inside the ZIP file in
Windows Explorer. Windows runs ZIP entries from a temporary folder
without the required _internal directory alongside the executable.

To run Homing properly:
1. Right-click Homing-v0.6.0-Portable-x64.zip and select "Extract All..."
2. Extract the COMPLETE folder to a permanent writable user location,
   such as:
     C:\Users\<YourName>\Apps\Homing-v0.6.0-Portable-x64\
3. Keep Homing.exe and the entire _internal\ folder together in the
   same directory. Do not move Homing.exe out on its own.
4. Open the extracted folder and double-click Homing.exe.
5. Note: Because this experimental build is unsigned, Windows SmartScreen
   or Windows Application Control may display a warning or block launch
   on machines enforcing signed-only execution policies. Do NOT disable
   Windows security protections to run it.


5. WHERE USER DATA AND DATABASE ARE STORED
------------------------------------------
Homing never stores writable user data inside the portable program
folder or temporary extraction directories.

* SQLite Database (scans, events, Undo history, custom rules):
    %LOCALAPPDATA%\Homing\homing.db
  (typically C:\Users\<YourName>\AppData\Local\Homing\homing.db)

* Appearance & Default Folder Preferences:
  Stored per user in Windows Registry via Qt Settings under:
    HKEY_CURRENT_USER\Software\Homing\Homing


6. HOW TO CLOSE HOMING SAFELY
-----------------------------
Close the main window normally using the window close button (X). If a
folder scan, file organisation, or Undo batch is currently running,
Homing will cancel read-only scans or ask you to wait for active file
operations to finish cleanly so transactions are never left partial.


7. PRESERVING USER DATA WHEN UPDATING
-------------------------------------
Because your SQLite database (%LOCALAPPDATA%\Homing\homing.db) and
settings live outside the extracted application folder:
1. Back up %LOCALAPPDATA%\Homing\homing.db before updating.
2. Close Homing completely.
3. Replace or extract the new Homing portable folder cleanly.
4. Launch the new version — Homing preserves your existing history,
   Undo records, and custom rules automatically via additive schema checks.


8. DOCUMENTATION INCLUDED
-------------------------
* README.txt                    Quick-start and installation overview
* USER_GUIDE.pdf                Complete workflow & safety guide (0.6.0)
* RELEASE_NOTES.md              Detailed 0.6.0 changelog & build status
* SECURITY_AND_LIMITATIONS.txt  Security disclosures & experimental limits
========================================================================
