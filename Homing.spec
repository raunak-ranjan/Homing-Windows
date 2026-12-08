# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for Homing 0.6.0 (Windows onedir GUI build)."""

from pathlib import Path

block_cipher = None

PROJECT_ROOT = Path(SPECPATH).resolve()

EXCLUDED_MODULES = [
    # Unused PySide6 modules (prevents QtWebEngine / QtPdf bloat)
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQml",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtBluetooth",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    # Unused development / test modules
    "tkinter",
    "unittest",
    "pydoc",
    "doctest",
    "test_async_scan",
    "test_database",
    "test_duplicate_finder",
    "test_folder_analyzer",
    "test_large_file_finder",
    "test_organizer",
    "test_packaging_foundation",
    "test_planner",
    "test_rules_engine",
    "test_scanner",
    "test_search_engine",
]

a = Analysis(
    [str(PROJECT_ROOT / "main.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=[
        (str(PROJECT_ROOT / "assets"), "assets"),
    ],
    hiddenimports=[
        "shiboken6",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDED_MODULES,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# Defense-in-depth: never bundle local databases, caches, or test artifacts
a.datas = [
    entry
    for entry in a.datas
    if not entry[0].lower().endswith((".db", ".sqlite", ".sqlite3", ".log", ".pyc"))
    and "database" not in Path(entry[0]).parts
]

# Remove genuinely unused Qt plugins (Virtual Keyboard, PDF image reader, TUIO touch)
# and the transitive QtQuick / QtQml / QtPdf / QtVirtualKeyboard / QtOpenGL libraries
# they pull in via PySide6's QtGui plugin hooks.
_EXCLUDED_BINARY_NAMES = {
    "qtvirtualkeyboardplugin.dll",
    "qt6virtualkeyboard.dll",
    "qt6quick.dll",
    "qt6qml.dll",
    "qt6qmlmeta.dll",
    "qt6qmlmodels.dll",
    "qt6qmlworkerscript.dll",
    "qpdf.dll",
    "qt6pdf.dll",
    "qtuiotouchplugin.dll",
    "qt6opengl.dll",
}

a.binaries = [
    entry
    for entry in a.binaries
    if Path(entry[0]).name.lower() not in _EXCLUDED_BINARY_NAMES
]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Homing",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(PROJECT_ROOT / "assets" / "icons" / "homing.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Homing",
)
