# Homing 0.5.0 Release Notes (Experimental Portable x64)

- **Release Version**: `0.5.0`
- **Platform**: Windows 10 / Windows 11 (x64 Portable)
- **Git Commit**: `a925e2c` (`Homing 0.5.0 - Optimize Windows Bundle`)
- **Release Status**: **Experimental Portable Build** (frozen `Homing.exe` runtime verification pending due to Windows Application Control `WinError 4551` on unsigned executables on the build host)

---

## Highlights in Homing 0.5.0

### Stage 1 — Premium Windows UI/UX Redesign
- Clean Windows 11-inspired visual design with electric-blue (`#2563EB` / `#3B82F6`) accent styling.
- Dynamic **System (Follow Windows)**, **Light**, and **Dark** theme support with instant sidebar switching and persisted user preference.
- Lucide-style vector icon system (`ui/icons.py`), polished metric cards, category storage distribution bars, custom table status delegates, empty states, and confirmation/progress panels.

### Stage 2 — Advanced File Management Engine
- **Dashboard & Storage Insights**: Real scan-grounded insights panel showing top largest files, files requiring review, empty folder counts, and clear separation between *Potential duplicate savings* and *Confirmed recoverable space (0 B in read-only mode)*.
- **Duplicate Finder**: Read-only exact duplicate scanner using file-size pre-grouping, streaming 1 MB SHA-256 hashing, in-memory hash caching, symlink/protected-file exclusion, cancellation, and group SHA-256 re-verification. Includes review-only copy marking without deletion.
- **Large File Finder**: Identifies oversized files using built-in presets (`> 100 MB`, `> 500 MB`, `> 1 GB`, `> 5 GB`) or custom MB thresholds, with responsive in-memory search, category filtering, sorting, and scan cancellation.
- **Empty Folder Analyzer**: Read-only detector for completely empty directories and nested-only-empty directory trees with depth reporting. Never flags inaccessible, protected, system, symlink/reparse, or active database folders; automatic and bulk deletion remain disabled.
- **Custom Organisation Rules & Smart Categorisation**: SQLite-persisted priority-ordered rules (extension, filename pattern/glob, min/max size, base category) supporting custom/nested destination folders, conflict resolution visibility, path-traversal validation, explainable `Why / Rule` reasoning in File Preview, and non-destructive per-file category overrides.
- **Advanced Search**: Cached in-memory `SearchIndex` powering responsive filtering in File Preview across filename, extension, category, min/max size, modified date range, folder path, and `Ready` / `Protected` / `Skipped` status without re-scanning drives per keystroke.
- **Safe Organisation & Undo**: Retains strict explicit-approval workflow, confirmation dialog, collision protection, SHA-256-verified cross-volume staged moves, individual and full-session Undo, startup crash recovery, and ambiguous state resolution.

### Windows Packaging & Optimization
- Central frozen-safe database path resolver (`%LOCALAPPDATA%\Homing\homing.db` in frozen mode; project-local DB preserved in development mode).
- Multi-resolution Windows icon (`assets/icons/homing.ico`, 16x16–256x256), `asInvoker` manifest, and Windows `AppUserModelID` (`Homing.ForWindows`).
- PyInstaller `6.22.3` `--onedir` GUI build via `Homing.spec`.
- Optimized Qt exclusions removing unused Virtual Keyboard (`qtvirtualkeyboardplugin.dll`), PDF image (`qpdf.dll`), TUIO touch (`qtuiotouchplugin.dll`), `Qt6Quick.dll`, `Qt6Qml*.dll`, `Qt6Pdf.dll`, and `Qt6OpenGL.dll` — reducing bundle size from **114.07 MB (213 files)** to **94.48 MB (202 files)** (**17.17% reduction**).

---

## Verification Status

| Check | Result |
| --- | --- |
| Automated unit test suite (`unittest discover -v`) | **57/57 passed** |
| PE header, GUI subsystem, icon & manifest audit | **Passed** |
| Bundled DLL / plugin dependency check & relocation copy | **Passed** |
| Frozen `Homing.exe` live startup & runtime UI verification | **Pending** (blocked on build host by Windows Application Control `WinError 4551` on unsigned `.exe`) |
