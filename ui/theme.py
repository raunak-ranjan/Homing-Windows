"""Central theme palette, tokens, and stylesheet manager for Homing 0.5.0."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QObject, QSettings, Qt, Signal
from PySide6.QtGui import QGuiApplication, QPalette


@dataclass(frozen=True)
class ThemePalette:
    name: str
    bg: str
    surface: str
    sidebar_bg: str
    text: str
    muted: str
    border: str
    accent: str
    accent_hover: str
    accent_soft: str
    hover: str
    selected: str
    success: str
    success_soft: str
    warning: str
    warning_soft: str
    error: str
    error_soft: str
    row_alt: str
    input_bg: str


LIGHT_PALETTE = ThemePalette(
    name="light",
    bg="#F5F7FA",
    surface="#FFFFFF",
    sidebar_bg="#FFFFFF",
    text="#172033",
    muted="#667085",
    border="#E5E9F0",
    accent="#2563EB",
    accent_hover="#1D4ED8",
    accent_soft="#EFF6FF",
    hover="#EEF2F7",
    selected="#DBEAFE",
    success="#16A36A",
    success_soft="#ECFDF5",
    warning="#D99020",
    warning_soft="#FFFBEB",
    error="#DC4545",
    error_soft="#FEF2F2",
    row_alt="#F9FAFC",
    input_bg="#FFFFFF",
)

DARK_PALETTE = ThemePalette(
    name="dark",
    bg="#111318",
    surface="#191D25",
    sidebar_bg="#151922",
    text="#F3F5F9",
    muted="#9BA5B5",
    border="#2A303C",
    accent="#4C8DFF",
    accent_hover="#6AA0FF",
    accent_soft="#1B2A47",
    hover="#212734",
    selected="#243554",
    success="#35C98A",
    success_soft="#132A22",
    warning="#E8AD4A",
    warning_soft="#2D2313",
    error="#F07171",
    error_soft="#2F191C",
    row_alt="#1D222C",
    input_bg="#151922",
)

# Consistent muted category colours across Light & Dark themes
CATEGORY_COLORS = {
    "Documents": "#2563EB",
    "Images": "#0EA5E9",
    "Videos": "#6366F1",
    "Audio": "#16A36A",
    "Archives": "#D99020",
    "Installers": "#64748B",
    "Code": "#0D9488",
    "Others": "#94A3B8",
}


class ThemeManager(QObject):
    """Manage Light, Dark, and Windows System themes with persisted preferences."""

    theme_changed = Signal(str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._settings = QSettings("Homing", "HomingForWindows")
        saved_mode = str(self._settings.value("ui/theme_mode", "system")).lower()
        if saved_mode not in ("system", "light", "dark"):
            saved_mode = "system"
        self._mode = saved_mode

        try:
            QGuiApplication.styleHints().colorSchemeChanged.connect(
                self._on_system_scheme_changed
            )
        except Exception:
            pass

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        normalized = (mode or "system").strip().lower()
        if normalized not in ("system", "light", "dark"):
            normalized = "system"
        self._mode = normalized
        self._settings.setValue("ui/theme_mode", normalized)
        self.theme_changed.emit(self.resolved_theme_name())

    def toggle_light_dark(self) -> str:
        """Toggle between light and dark explicitly."""
        new_mode = "light" if self.is_dark_mode() else "dark"
        self.set_mode(new_mode)
        return new_mode

    def is_dark_mode(self) -> bool:
        if self._mode == "dark":
            return True
        if self._mode == "light":
            return False
        return self._system_is_dark()

    def resolved_theme_name(self) -> str:
        return "dark" if self.is_dark_mode() else "light"

    def palette(self) -> ThemePalette:
        return DARK_PALETTE if self.is_dark_mode() else LIGHT_PALETTE

    def get_default_folder(self) -> str:
        folder = str(self._settings.value("scan/default_folder", "Downloads"))
        return folder if folder in ("Downloads", "Desktop") else "Downloads"

    def set_default_folder(self, folder_name: str) -> None:
        if folder_name in ("Downloads", "Desktop"):
            self._settings.setValue("scan/default_folder", folder_name)

    @staticmethod
    def _system_is_dark() -> bool:
        hints = QGuiApplication.styleHints()
        scheme = hints.colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            return True
        if scheme == Qt.ColorScheme.Light:
            return False
        palette = QGuiApplication.palette()
        return palette.color(QPalette.ColorRole.Window).lightness() < 128

    def _on_system_scheme_changed(self, *args) -> None:
        if self._mode == "system":
            self.theme_changed.emit(self.resolved_theme_name())


def build_stylesheet(p: ThemePalette) -> str:
    """Generate the global Windows 11 Fluent-inspired QSS stylesheet."""
    return f"""
        QMainWindow, QWidget#main {{
            background-color: {p.bg};
            color: {p.text};
            font-family: "Segoe UI", "Segoe UI Variable", sans-serif;
            font-size: 13px;
        }}

        QDialog {{
            background-color: {p.surface};
            color: {p.text};
            font-family: "Segoe UI", "Segoe UI Variable", sans-serif;
            font-size: 13px;
        }}

        QWidget#sidebar {{
            background-color: {p.sidebar_bg};
            border-right: 1px solid {p.border};
        }}

        QLabel {{
            color: {p.text};
            background: transparent;
        }}

        QLabel#brand {{
            color: {p.text};
            font-size: 20px;
            font-weight: 700;
            letter-spacing: -0.3px;
        }}

        QLabel#sidebar_subtitle {{
            color: {p.muted};
            font-size: 10px;
            font-weight: 600;
            letter-spacing: 0.8px;
        }}

        QLabel#sidebar_footer {{
            color: {p.muted};
            font-size: 11px;
        }}

        QLabel#heading {{
            font-size: 22px;
            font-weight: 700;
            color: {p.text};
        }}

        QLabel#section_heading {{
            font-size: 15px;
            font-weight: 600;
            color: {p.text};
        }}

        QLabel#muted {{
            color: {p.muted};
            font-size: 13px;
        }}

        QLabel#muted_small {{
            color: {p.muted};
            font-size: 11px;
        }}

        QLabel#card_title {{
            color: {p.muted};
            font-size: 12px;
            font-weight: 500;
        }}

        QLabel#card_value {{
            color: {p.text};
            font-size: 25px;
            font-weight: 700;
        }}

        QFrame#card, QFrame#panel {{
            background-color: {p.surface};
            border: 1px solid {p.border};
            border-radius: 12px;
        }}

        QFrame#large_panel {{
            background-color: {p.surface};
            border: 1px solid {p.border};
            border-radius: 14px;
        }}

        QFrame#metric_card {{
            background-color: {p.surface};
            border: 1px solid {p.border};
            border-radius: 12px;
        }}

        QFrame#metric_card:hover {{
            border: 1px solid {p.accent};
        }}

        QFrame#banner_warning {{
            background-color: {p.warning_soft};
            border: 1px solid {p.warning};
            border-radius: 12px;
        }}

        QFrame#banner_info {{
            background-color: {p.accent_soft};
            border: 1px solid {p.accent};
            border-radius: 12px;
        }}

        QFrame#divider {{
            background-color: {p.border};
            max-height: 1px;
            min-height: 1px;
            border: none;
        }}

        QPushButton#nav {{
            background-color: transparent;
            color: {p.muted};
            text-align: left;
            padding: 10px 12px;
            border: none;
            border-radius: 8px;
            font-size: 13px;
            font-weight: 500;
            min-height: 20px;
        }}

        QPushButton#nav:hover {{
            background-color: {p.hover};
            color: {p.text};
        }}

        QPushButton#nav[active="true"] {{
            background-color: {p.accent_soft};
            color: {p.accent};
            font-weight: 600;
        }}

        QPushButton#nav:focus {{
            outline: none;
            border: 1px solid {p.accent};
        }}

        QPushButton#primary {{
            background-color: {p.accent};
            color: #FFFFFF;
            padding: 9px 18px;
            border: 1px solid {p.accent};
            border-radius: 8px;
            font-weight: 600;
            min-height: 20px;
        }}

        QPushButton#primary:hover {{
            background-color: {p.accent_hover};
            border-color: {p.accent_hover};
        }}

        QPushButton#primary:pressed {{
            background-color: {p.accent_hover};
        }}

        QPushButton#primary:disabled {{
            background-color: {p.border};
            border-color: {p.border};
            color: {p.muted};
        }}

        QPushButton#primary:focus {{
            border: 2px solid {p.text};
        }}

        QPushButton#secondary {{
            background-color: {p.surface};
            color: {p.text};
            border: 1px solid {p.border};
            padding: 8px 14px;
            border-radius: 8px;
            font-weight: 500;
            min-height: 20px;
        }}

        QPushButton#secondary:hover {{
            background-color: {p.hover};
            border-color: {p.accent};
        }}

        QPushButton#secondary:disabled {{
            background-color: {p.bg};
            color: {p.muted};
            border-color: {p.border};
        }}

        QPushButton#secondary:focus {{
            border: 1px solid {p.accent};
        }}

        QPushButton#link_button {{
            background-color: transparent;
            color: {p.accent};
            border: none;
            padding: 4px 8px;
            border-radius: 6px;
            font-weight: 600;
        }}

        QPushButton#link_button:hover {{
            background-color: {p.accent_soft};
        }}

        QLineEdit, QComboBox, QSpinBox {{
            color: {p.text};
            background-color: {p.input_bg};
            border: 1px solid {p.border};
            border-radius: 8px;
            padding: 8px 10px;
            min-height: 20px;
        }}

        QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
            border: 1px solid {p.accent};
        }}

        QSpinBox::up-button, QSpinBox::down-button {{
            background-color: transparent;
            border: none;
            width: 18px;
        }}

        QSplitter::handle {{
            background-color: {p.border};
            margin: 4px 0px;
        }}

        QSplitter::handle:vertical {{
            height: 2px;
        }}

        QComboBox::drop-down {{
            border: none;
            width: 24px;
        }}

        QComboBox QAbstractItemView {{
            color: {p.text};
            background-color: {p.surface};
            border: 1px solid {p.border};
            selection-background-color: {p.selected};
            selection-color: {p.text};
            padding: 4px;
        }}

        QTableWidget {{
            color: {p.text};
            background-color: {p.surface};
            alternate-background-color: {p.row_alt};
            border: 1px solid {p.border};
            border-radius: 12px;
            gridline-color: {p.border};
            selection-background-color: {p.selected};
            selection-color: {p.text};
            outline: none;
        }}

        QTableWidget::item {{
            padding: 8px 10px;
            border-bottom: 1px solid {p.border};
        }}

        QTableWidget::item:selected {{
            background-color: {p.selected};
            color: {p.text};
        }}

        QHeaderView::section {{
            background-color: {p.surface};
            color: {p.muted};
            padding: 10px;
            border: none;
            border-bottom: 1px solid {p.border};
            font-size: 12px;
            font-weight: 600;
        }}

        QCheckBox {{
            color: {p.text};
            spacing: 8px;
        }}

        QCheckBox::indicator {{
            width: 16px;
            height: 16px;
            border-radius: 4px;
            border: 1.5px solid {p.muted};
            background-color: {p.input_bg};
        }}

        QCheckBox::indicator:hover {{
            border-color: {p.accent};
        }}

        QCheckBox::indicator:checked {{
            background-color: {p.accent};
            border-color: {p.accent};
        }}

        QTableWidget::indicator {{
            width: 15px;
            height: 15px;
            border-radius: 4px;
            border: 1.5px solid {p.muted};
            background-color: {p.input_bg};
        }}

        QTableWidget::indicator:hover {{
            border-color: {p.accent};
        }}

        QTableWidget::indicator:checked {{
            background-color: {p.accent};
            border-color: {p.accent};
        }}

        QProgressBar {{
            background-color: {p.hover};
            border: none;
            border-radius: 6px;
            min-height: 10px;
            max-height: 10px;
            text-align: center;
        }}

        QProgressBar::chunk {{
            background-color: {p.accent};
            border-radius: 6px;
        }}

        QScrollArea {{
            border: none;
            background: transparent;
        }}

        QScrollBar:vertical {{
            background: transparent;
            width: 8px;
            margin: 2px;
        }}

        QScrollBar::handle:vertical {{
            background: {p.border};
            border-radius: 4px;
            min-height: 28px;
        }}

        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0px;
        }}

        QScrollBar:horizontal {{
            background: transparent;
            height: 8px;
            margin: 2px;
        }}

        QScrollBar::handle:horizontal {{
            background: {p.border};
            border-radius: 4px;
            min-width: 28px;
        }}

        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
            width: 0px;
        }}
    """
