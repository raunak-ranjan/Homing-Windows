========================================================================
HOMING FOR WINDOWS — VERSION 0.5.0 (EXPERIMENTAL PORTABLE BUILD - x64)
========================================================================

STATUS NOTICE — EXPERIMENTAL PORTABLE BUILD
-------------------------------------------
Homing 0.5.0 Portable (Windows 10/11 x64) is an EXPERIMENTAL PORTABLE
BUILD. All 57 automated source-level unit tests passed, and static
bundle inspection succeeded. However, live execution of the compiled
Homing.exe could NOT be verified on the build machine because Windows
Application Control blocks unsigned executables (WinError 4551).

Do NOT treat this portable build as a fully runtime-tested public
release. Read SECURITY_AND_LIMITATIONS.txt before running.


1. WHAT IS HOMING?
------------------
Homing is a local-first Windows desktop utility that helps you inspect,
categorise, search, and safely organise clutter in your Downloads and
Desktop folders without cloud uploads, telemetry, or automatic unapproved
changes.


2. MAIN FEATURES IN 0.5.0
-------------------------
* Dashboard & Storage Insights: Overview metrics, category storage
  breakdown, recent activity, largest files, and read-only space insights.
* File Preview & Smart Categorisation: Preview proposed moves across
  Documents, Images, Videos, Audio, Archives, Installers, Code, and
  Others with explainable "Why / Rule" reasons and non-destructive
  category overrides.
* Advanced Search: Cached in-memory filtering by filename, extension,
  category, minimum/maximum file size, modified date range, folder path,
  and Protected/Skipped/Ready status.
* Duplicate Finder: Read-only byte-for-byte SHA-256 duplicate detection
  with size pre-filtering and review-only copy marking.
* Large File Finder: Threshold-based scanning (>100 MB, >500 MB, >1 GB,
  >5 GB, or custom MB) with instant in-memory filtering and sorting.
* Empty Folder Analyzer: Read-only detection of empty and nested-empty
  directories (no automatic deletion).
* Custom Organisation Rules: Priority-ordered rules and custom target
  categories with conflict resolution and live preview.
* Safe File Organisation & Undo: Explicit approval and confirmation
  required before any move; collision protection; cross-volume SHA-256
  staged moves; individual and full-session Undo; startup crash recovery.
* Light, Dark, and Windows System-aware themes.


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
1. Right-click Homing-v0.5.0-Portable-x64.zip and select "Extract All..."
2. Extract the COMPLETE folder to a permanent writable user location,
   such as:
     C:\Users\<YourName>\Apps\Homing-v0.5.0-Portable-x64\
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
    HKEY_CURRENT_USER\Software\Homing\HomingForWindows


6. HOW TO CLOSE HOMING SAFELY
-----------------------------
Close the main window normally using the window close button (X). If a
file organisation or Undo batch is currently running, Homing will ask you
to wait for it to finish cleanly so transactions are never left partial.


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
* USER_GUIDE.pdf                Complete illustrated workflow & safety guide
* RELEASE_NOTES.md              Detailed 0.5.0 changelog & build status
* SECURITY_AND_LIMITATIONS.txt  Security disclosures & experimental limits
========================================================================
