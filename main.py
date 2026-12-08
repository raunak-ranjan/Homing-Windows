
import ctypes
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from ui.dashboard import APP_VERSION, HomingDashboard
from ui.icons import get_app_icon


APP_USER_MODEL_ID = "Homing.ForWindows"


def _configure_windows_identity() -> None:
    """Register a stable Windows AppUserModelID cleanly without requiring admin rights."""
    if sys.platform != "win32":
        return
    try:
        shell32 = getattr(ctypes, "windll", None)
        if shell32 is not None and hasattr(shell32, "shell32"):
            shell32.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (AttributeError, OSError):
        pass


def main():
    smoke_test = "--smoke-test" in sys.argv[1:]
    qt_args = [arg for arg in sys.argv if arg != "--smoke-test"]

    _configure_windows_identity()

    app = QApplication(qt_args)
    app.setOrganizationName("Homing")
    app.setApplicationName("Homing")
    app.setApplicationDisplayName("Homing")
    app.setApplicationVersion(APP_VERSION)
    app.setWindowIcon(get_app_icon())

    window = HomingDashboard()
    if smoke_test:
        if not window.db_available:
            print("Smoke test failed: database was not initialized.", file=sys.stderr)
            sys.exit(2)
        QTimer.singleShot(150, app.quit)
        exit_code = app.exec()
        window.close()
        window.deleteLater()
        app.processEvents()
        sys.exit(exit_code)

    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
