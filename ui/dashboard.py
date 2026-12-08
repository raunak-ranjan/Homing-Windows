"""Main application window and UI workflow coordinator for Homing 0.5.0."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
import platform
import threading

from PySide6.QtCore import QSize, Qt, QThread, Signal, qVersion
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.database import (
    DatabaseError,
    VALID_EVENT_TYPES,
    get_ambiguous_transaction_items,
    get_default_db_path,
    get_history_summary,
    get_recent_events,
    get_recent_scans,
    get_recent_transactions,
    get_transaction_items,
    initialize_database,
    record_scan_with_event,
)
from core.organizer import (
    execute_organization_plan,
    recover_interrupted_transactions,
    resolve_ambiguous_item,
    undo_item,
    undo_transaction,
)
from core.planner import (
    PROTECTED_EXTENSIONS,
    PROTECTED_PATTERNS,
    create_organization_plan,
)
from core.rules_engine import load_rules, validate_target_category
from core.scanner import format_size, scan_folder
from core.search_engine import SearchCriteria, SearchIndex
from ui.components import (
    CategoryDistributionWidget,
    EmptyStateWidget,
    MetricCard,
    OrganiseConfirmationDialog,
    ProgressPanel,
    SectionHeader,
    StatusBadge,
    StatusBadgeDelegate,
)
from ui.icons import get_app_icon, make_icon
from ui.stage2_pages import Stage2PagesMixin
from ui.theme import ThemeManager, ThemePalette, build_stylesheet


APP_VERSION = "0.5.0"

_PAGE_ALIASES = {
    "Dashboard": "Dashboard",
    "File preview": "File preview",
    "File Preview": "File preview",
    "Duplicates": "Duplicates",
    "Duplicate Finder": "Duplicates",
    "Large files": "Large files",
    "Large Files": "Large files",
    "Empty folders": "Empty folders",
    "Empty Folders": "Empty folders",
    "Custom rules": "Custom rules",
    "Custom Rules": "Custom rules",
    "Organise": "Organise",
    "Activity history": "Activity history",
    "Activity History": "Activity history",
    "Organisation & Undo": "Organisation & Undo",
    "Settings": "Settings",
}


class _TaskWorker(QThread):
    """Run batch organisation, scanning, or undo operations without blocking the UI thread."""

    progress = Signal(int, int, str)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, *args, pass_cancel_check: bool = False, **kwargs):
        super().__init__()
        self._fn = fn
        self._args = args
        self._pass_cancel_check = pass_cancel_check
        self._cancel_event = threading.Event()
        self._kwargs = kwargs

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def run(self):
        try:
            call_kwargs = dict(self._kwargs)
            if self._pass_cancel_check:
                call_kwargs["cancel_check"] = self._cancel_event.is_set
            result = self._fn(
                *self._args,
                progress_callback=self._emit_progress,
                **call_kwargs,
            )
            self.succeeded.emit(result)
        except Exception as error:
            self.failed.emit(str(error))

    def _emit_progress(self, current: int, total: int, filename: str):
        self.progress.emit(current, total, filename)


class HomingDashboard(QMainWindow, Stage2PagesMixin):
    """Homing 0.5.0 main desktop window."""

    def __init__(self, db_path: Path | None = None):
        super().__init__()

        self.setWindowTitle(f"Homing {APP_VERSION}")
        self.setWindowIcon(get_app_icon())
        self.resize(1280, 840)
        self.setMinimumSize(960, 660)

        self._db_path = db_path
        self.theme_manager = ThemeManager(self)
        self.report = None
        self.plan = None
        self._search_index = SearchIndex()
        self._category_overrides: dict[str, str] = {}
        self.current_scan_id = None
        self.navigation_buttons: dict[str, QPushButton] = {}
        self._nav_icon_names: dict[str, str] = {}
        self.current_page = "Dashboard"

        self.history_scans: list[dict] = []
        self.history_events: list[dict] = []
        self.history_transactions: list[dict] = []
        self.selected_tx_items: list[dict] = []
        self.ambiguous_items: list[dict] = []
        self.recovery_summaries = []
        self._active_worker: _TaskWorker | None = None
        self._preview_checked_sources: set[str] = set()
        self._last_org_result = None
        self.db_available = False
        self._init_stage2_state()

        self._init_database()
        self._run_startup_recovery()
        self.build_ui()
        self.apply_theme()
        self.refresh_history()
        self.refresh_rules_view()
        self._sync_dashboard_last_scan_from_db()

        self.theme_manager.theme_changed.connect(self.apply_theme)

    def _init_database(self):
        """Initialise persistent SQLite storage gracefully."""
        try:
            initialize_database(self._db_path)
            self.db_available = True
        except DatabaseError:
            self.db_available = False

    def _run_startup_recovery(self):
        """Reconcile interrupted IN_PROGRESS transactions left from an unexpected exit."""
        if not self.db_available:
            return
        try:
            self.recovery_summaries = recover_interrupted_transactions(db_path=self._db_path)
            self.ambiguous_items = get_ambiguous_transaction_items(db_path=self._db_path)
        except (DatabaseError, OSError):
            self.recovery_summaries = []
            self.ambiguous_items = []

    # ==================================================
    # THEME MANAGEMENT
    # ==================================================

    def is_dark_mode(self) -> bool:
        return self.theme_manager.is_dark_mode()

    def current_palette(self) -> ThemePalette:
        return self.theme_manager.palette()

    def apply_theme(self, *args):
        p = self.current_palette()
        self.setStyleSheet(build_stylesheet(p))

        # Sidebar brand, privacy & navigation icons
        if hasattr(self, "brand_icon_label"):
            self.brand_icon_label.setPixmap(
                make_icon("home", p.accent, size=18).pixmap(QSize(18, 18))
            )
            self.brand_icon_label.setStyleSheet(
                f"background-color: {p.accent_soft}; border-radius: 9px;"
            )

        if hasattr(self, "privacy_icon_label"):
            self.privacy_icon_label.setPixmap(
                make_icon("shield", p.success, size=13).pixmap(QSize(13, 13))
            )

        self._update_navigation_icons()

        if hasattr(self, "sidebar_theme_button"):
            if self.is_dark_mode():
                self.sidebar_theme_button.setText("  Light mode")
                self.sidebar_theme_button.setIcon(make_icon("sun", p.text, size=16))
            else:
                self.sidebar_theme_button.setText("  Dark mode")
                self.sidebar_theme_button.setIcon(make_icon("moon", p.text, size=16))

        if hasattr(self, "scan_button"):
            self.scan_button.setIcon(make_icon("search", "#FFFFFF", size=15))

        if hasattr(self, "refresh_preview_button"):
            self.refresh_preview_button.setIcon(make_icon("refresh", p.text, size=15))
        if hasattr(self, "refresh_history_button"):
            self.refresh_history_button.setIcon(make_icon("refresh", p.text, size=15))
        if hasattr(self, "refresh_undo_button"):
            self.refresh_undo_button.setIcon(make_icon("refresh", p.text, size=15))
        if hasattr(self, "rules_refresh_btn"):
            self.rules_refresh_btn.setIcon(make_icon("refresh", p.text, size=15))

        for card in getattr(self, "_metric_cards", []):
            card.apply_palette(p)

        for empty in getattr(self, "_empty_states", []):
            empty.apply_palette(p)

        if hasattr(self, "distribution_card"):
            self.distribution_card.apply_palette(p)

        if hasattr(self, "accent_swatch"):
            self.accent_swatch.setStyleSheet(
                f"background-color: {p.accent}; border-radius: 6px;"
            )
            self.accent_code_label.setText(f"Electric Blue ({p.accent})")

        if hasattr(self, "settings_theme_combo"):
            self._sync_settings_controls()

        if hasattr(self, "history_scans_table"):
            self._apply_history_theme_colors()

        if hasattr(self, "preview_table") and self.plan is not None:
            self._refresh_preview_badges()
        for tbl_name in ("dup_copies_table", "rules_table", "rules_preview_table"):
            tbl = getattr(self, tbl_name, None)
            if tbl is not None:
                tbl.viewport().update()

        if hasattr(self, "recent_activity_list"):
            self._populate_dashboard_recent_activity()

    def _toggle_theme_from_sidebar(self):
        self.theme_manager.toggle_light_dark()

    def _on_settings_theme_changed(self, index: int):
        modes = ["system", "light", "dark"]
        if 0 <= index < len(modes):
            self.theme_manager.set_mode(modes[index])

    def _on_default_folder_changed(self, folder_name: str):
        self.theme_manager.set_default_folder(folder_name)
        for combo_name in (
            "folder_select",
            "dup_folder_combo",
            "large_folder_combo",
            "empty_folder_combo",
        ):
            combo = getattr(self, combo_name, None)
            if combo is not None and combo.currentText() != folder_name:
                combo.setCurrentText(folder_name)

    def _sync_settings_controls(self):
        if hasattr(self, "settings_theme_combo"):
            mode_index = {"system": 0, "light": 1, "dark": 2}.get(
                self.theme_manager.mode, 0
            )
            self.settings_theme_combo.blockSignals(True)
            self.settings_theme_combo.setCurrentIndex(mode_index)
            self.settings_theme_combo.blockSignals(False)

        if hasattr(self, "settings_default_folder_combo"):
            self.settings_default_folder_combo.blockSignals(True)
            self.settings_default_folder_combo.setCurrentText(
                self.theme_manager.get_default_folder()
            )
            self.settings_default_folder_combo.blockSignals(False)

    # ==================================================
    # UI HELPERS
    # ==================================================

    def make_card(self, title: str, value: str, description: str = "", icon_name: str = "files", accent_role: str = "accent") -> MetricCard:
        card = MetricCard(
            title=title,
            value=value,
            description=description,
            icon_name=icon_name,
            accent_role=accent_role,
        )
        self._metric_cards.append(card)
        return card

    def make_heading(self, title: str, subtitle: str) -> QVBoxLayout:
        layout = QVBoxLayout()
        layout.setSpacing(4)
        heading = QLabel(title)
        heading.setObjectName("heading")
        description = QLabel(subtitle)
        description.setObjectName("muted")
        description.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(description)
        return layout

    def configure_table(self, table: QTableWidget) -> None:
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(38)
        table.setWordWrap(False)
        table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        table.setShowGrid(False)
        table.horizontalHeader().setStretchLastSection(True)

    def _attach_status_delegate(self, table: QTableWidget, column: int) -> None:
        delegate = StatusBadgeDelegate(self.current_palette(), table)
        table.setItemDelegateForColumn(column, delegate)
        self._status_delegates.append(delegate)

    # ==================================================
    # MAIN LAYOUT
    # ==================================================

    def build_ui(self):
        self._metric_cards: list[MetricCard] = []
        self._empty_states: list[EmptyStateWidget] = []
        self._status_delegates: list[StatusBadgeDelegate] = []

        root = QWidget()
        root.setObjectName("main")

        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.build_sidebar(root_layout)

        self.pages = QStackedWidget()

        self.dashboard_page = self.build_dashboard_page()
        self.preview_page = self.build_preview_page()
        self.duplicates_page = self.build_duplicates_page()
        self.large_files_page = self.build_large_files_page()
        self.empty_folders_page = self.build_empty_folders_page()
        self.rules_page = self.build_rules_page()
        self.organise_page = self.build_organise_page()
        self.history_page = self.build_history_page()
        self.undo_page = self.build_undo_page()
        self.settings_page = self.build_settings_page()

        self.pages.addWidget(self.dashboard_page)
        self.pages.addWidget(self.preview_page)
        self.pages.addWidget(self.duplicates_page)
        self.pages.addWidget(self.large_files_page)
        self.pages.addWidget(self.empty_folders_page)
        self.pages.addWidget(self.rules_page)
        self.pages.addWidget(self.organise_page)
        self.pages.addWidget(self.history_page)
        self.pages.addWidget(self.undo_page)
        self.pages.addWidget(self.settings_page)

        root_layout.addWidget(self.pages, 1)
        self.setCentralWidget(root)

        self.update_navigation("Dashboard")

    # ==================================================
    # SIDEBAR & NAVIGATION
    # ==================================================

    def build_sidebar(self, root_layout: QHBoxLayout):
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(242)

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(16, 18, 16, 16)
        layout.setSpacing(3)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)

        self.brand_icon_label = QLabel()
        self.brand_icon_label.setFixedSize(34, 34)
        self.brand_icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        brand_text_col = QVBoxLayout()
        brand_text_col.setSpacing(1)
        brand = QLabel("Homing")
        brand.setObjectName("brand")
        subtitle = QLabel("YOUR FILES, IN ORDER")
        subtitle.setObjectName("sidebar_subtitle")
        brand_text_col.addWidget(brand)
        brand_text_col.addWidget(subtitle)

        brand_row.addWidget(self.brand_icon_label)
        brand_row.addLayout(brand_text_col, 1)
        layout.addLayout(brand_row)
        layout.addSpacing(12)

        navigation = [
            ("Dashboard", "Dashboard", "dashboard"),
            ("File preview", "File Preview", "files"),
            ("Duplicates", "Duplicate Finder", "duplicates"),
            ("Large files", "Large Files", "storage"),
            ("Empty folders", "Empty Folders", "folder_empty"),
            ("Custom rules", "Custom Rules", "sliders"),
            ("Organise", "Organise", "organise"),
            ("Activity history", "Activity History", "history"),
            ("Organisation & Undo", "Organisation && Undo", "undo"),
            ("Settings", "Settings", "settings"),
        ]

        for key, label, icon_name in navigation:
            button = QPushButton(f"  {label}")
            button.setObjectName("nav")
            button.setProperty("active", False)
            button.setIconSize(QSize(17, 17))
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(
                lambda checked=False, page=key: self.navigate(page)
            )
            layout.addWidget(button)
            self.navigation_buttons[key] = button
            self._nav_icon_names[key] = icon_name

        layout.addStretch()

        divider = QFrame()
        divider.setObjectName("divider")
        layout.addWidget(divider)
        layout.addSpacing(8)

        self.sidebar_theme_button = QPushButton("  Dark mode")
        self.sidebar_theme_button.setObjectName("secondary")
        self.sidebar_theme_button.setIconSize(QSize(16, 16))
        self.sidebar_theme_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sidebar_theme_button.setToolTip("Switch between Light and Dark themes")
        self.sidebar_theme_button.clicked.connect(self._toggle_theme_from_sidebar)
        layout.addWidget(self.sidebar_theme_button)

        layout.addSpacing(8)

        version_lbl = QLabel(f"Homing {APP_VERSION}")
        version_lbl.setObjectName("sidebar_footer")
        layout.addWidget(version_lbl)

        privacy_row = QHBoxLayout()
        privacy_row.setSpacing(6)
        self.privacy_icon_label = QLabel()
        self.privacy_icon_label.setFixedSize(14, 14)
        privacy_lbl = QLabel("Files stay on your device")
        privacy_lbl.setObjectName("sidebar_footer")
        privacy_row.addWidget(self.privacy_icon_label)
        privacy_row.addWidget(privacy_lbl, 1)
        layout.addLayout(privacy_row)

        root_layout.addWidget(sidebar)

    def navigate(self, page: str):
        canonical = _PAGE_ALIASES.get(page)
        page_indexes = {
            "Dashboard": 0,
            "File preview": 1,
            "Duplicates": 2,
            "Large files": 3,
            "Empty folders": 4,
            "Custom rules": 5,
            "Organise": 6,
            "Activity history": 7,
            "Organisation & Undo": 8,
            "Settings": 9,
        }
        if canonical not in page_indexes:
            return

        self.current_page = canonical
        self.pages.setCurrentIndex(page_indexes[canonical])
        self.update_navigation(canonical)

        if canonical == "File preview" and self.report is None:
            self.preview_status.setText(
                "Scan a folder from the Dashboard to see its preview."
            )
        elif canonical == "Custom rules":
            self.refresh_rules_view()
        elif canonical == "Organise":
            self._refresh_organise_page()
        elif canonical in ("Activity history", "Organisation & Undo"):
            self.refresh_history()

    def update_navigation(self, active_page: str):
        for name, button in self.navigation_buttons.items():
            is_active = name == active_page
            button.setProperty("active", is_active)
            button.style().unpolish(button)
            button.style().polish(button)
        self._update_navigation_icons()

    def _update_navigation_icons(self):
        p = self.current_palette()
        for name, button in self.navigation_buttons.items():
            icon_name = self._nav_icon_names.get(name, "files")
            color = p.accent if name == self.current_page else p.muted
            button.setIcon(make_icon(icon_name, color, size=17))

    # ==================================================
    # DASHBOARD PAGE
    # ==================================================

    def build_dashboard_page(self) -> QWidget:
        outer = QWidget()
        outer_layout = QVBoxLayout(outer)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 26, 32, 24)
        layout.setSpacing(16)

        # Compact Header
        header = SectionHeader(
            "Welcome to Homing",
            "Your files, organised and under control.",
        )

        folder_label = QLabel("Folder:")
        folder_label.setObjectName("muted")

        self.folder_select = QComboBox()
        self.folder_select.addItems(["Downloads", "Desktop"])
        self.folder_select.setCurrentText(self.theme_manager.get_default_folder())
        self.folder_select.setMinimumWidth(130)

        self.scan_button = QPushButton("Scan Files")
        self.scan_button.setObjectName("primary")
        self.scan_button.setIconSize(QSize(15, 15))
        self.scan_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scan_button.clicked.connect(self.scan_selected_folder)

        self.cancel_scan_button = QPushButton("Cancel")
        self.cancel_scan_button.setObjectName("secondary")
        self.cancel_scan_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_scan_button.setVisible(False)
        self.cancel_scan_button.clicked.connect(self.cancel_folder_scan)

        header.actions_layout.addWidget(folder_label)
        header.actions_layout.addWidget(self.folder_select)
        header.actions_layout.addWidget(self.scan_button)
        header.actions_layout.addWidget(self.cancel_scan_button)
        layout.addWidget(header)

        # Scan location & last scan bar
        meta_bar = QFrame()
        meta_bar.setObjectName("card")
        meta_layout = QHBoxLayout(meta_bar)
        meta_layout.setContentsMargins(16, 10, 16, 10)
        meta_layout.setSpacing(12)

        self.dashboard_location_label = QLabel("Ready to scan your selected folder.")
        self.dashboard_location_label.setObjectName("muted")
        self.dashboard_last_scan_label = QLabel("No scan recorded yet")
        self.dashboard_last_scan_label.setObjectName("muted_small")

        meta_layout.addWidget(self.dashboard_location_label, 1)
        meta_layout.addWidget(self.dashboard_last_scan_label)
        layout.addWidget(meta_bar)

        # 4 Overview Metric Cards
        stats_row = QHBoxLayout()
        stats_row.setSpacing(14)

        self.files_card = self.make_card(
            "Total Files", "—", "Files detected in folder", "files", "accent"
        )
        self.size_card = self.make_card(
            "Total Storage", "—", "Combined size of scanned files", "storage", "accent"
        )
        self.ready_card = self.make_card(
            "Ready to Organise", "—", "Files queued for review", "organise", "success"
        )
        self.protected_card = self.make_card(
            "Protected / Skipped", "—", "Sensitive or already organised", "shield", "warning"
        )

        for card in (
            self.files_card,
            self.size_card,
            self.ready_card,
            self.protected_card,
        ):
            stats_row.addWidget(card)
        layout.addLayout(stats_row)

        # Middle split: Storage distribution + Recent activity
        mid_row = QHBoxLayout()
        mid_row.setSpacing(16)

        self.distribution_card = CategoryDistributionWidget()
        mid_row.addWidget(self.distribution_card, 3)

        recent_card = QFrame()
        recent_card.setObjectName("card")
        recent_layout = QVBoxLayout(recent_card)
        recent_layout.setContentsMargins(18, 16, 18, 16)
        recent_layout.setSpacing(10)

        recent_header = QHBoxLayout()
        recent_title = QLabel("Recent activity")
        recent_title.setObjectName("section_heading")
        self.view_all_history_button = QPushButton("View All")
        self.view_all_history_button.setObjectName("link_button")
        self.view_all_history_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.view_all_history_button.clicked.connect(
            lambda: self.navigate("Activity history")
        )
        recent_header.addWidget(recent_title)
        recent_header.addStretch()
        recent_header.addWidget(self.view_all_history_button)
        recent_layout.addLayout(recent_header)

        self.recent_activity_list = QWidget()
        self.recent_activity_layout = QVBoxLayout(self.recent_activity_list)
        self.recent_activity_layout.setContentsMargins(0, 0, 0, 0)
        self.recent_activity_layout.setSpacing(8)
        recent_layout.addWidget(self.recent_activity_list, 1)

        mid_row.addWidget(recent_card, 2)
        layout.addLayout(mid_row, 1)

        # Storage Insights Panel (grounded strictly in real scan & Stage 2 results)
        insights_card = QFrame()
        insights_card.setObjectName("card")
        insights_layout = QVBoxLayout(insights_card)
        insights_layout.setContentsMargins(18, 14, 18, 14)
        insights_layout.setSpacing(10)

        insights_header = QHBoxLayout()
        insights_title = QLabel("Storage Insights")
        insights_title.setObjectName("section_heading")
        self.insights_badge_label = QLabel("Scan-grounded • Read-only")
        self.insights_badge_label.setObjectName("muted_small")
        insights_header.addWidget(insights_title)
        insights_header.addStretch()
        insights_header.addWidget(self.insights_badge_label)
        insights_layout.addLayout(insights_header)

        insights_grid = QHBoxLayout()
        insights_grid.setSpacing(14)

        self.insights_largest_label = QLabel(
            "Largest files: Scan a folder on Dashboard or run Large Files to view top items."
        )
        self.insights_largest_label.setObjectName("muted_small")
        self.insights_largest_label.setWordWrap(True)

        self.insights_savings_label = QLabel(
            "Potential duplicate savings: Not scanned yet  •  Confirmed recoverable space: 0 B"
        )
        self.insights_savings_label.setObjectName("muted_small")
        self.insights_savings_label.setWordWrap(True)

        self.insights_empty_label = QLabel(
            "Empty folders detected: Not scanned yet  •  Files requiring review: —"
        )
        self.insights_empty_label.setObjectName("muted_small")
        self.insights_empty_label.setWordWrap(True)

        insights_cols = QVBoxLayout()
        insights_cols.setSpacing(4)
        insights_cols.addWidget(self.insights_largest_label)
        insights_cols.addWidget(self.insights_savings_label)
        insights_cols.addWidget(self.insights_empty_label)
        insights_grid.addLayout(insights_cols, 1)

        insights_btns = QHBoxLayout()
        insights_btns.setSpacing(8)
        self.insight_dup_btn = QPushButton("Duplicate Finder")
        self.insight_dup_btn.setObjectName("secondary")
        self.insight_dup_btn.clicked.connect(lambda: self.navigate("Duplicates"))
        self.insight_large_btn = QPushButton("Large Files")
        self.insight_large_btn.setObjectName("secondary")
        self.insight_large_btn.clicked.connect(lambda: self.navigate("Large files"))
        self.insight_empty_btn = QPushButton("Empty Folders")
        self.insight_empty_btn.setObjectName("secondary")
        self.insight_empty_btn.clicked.connect(lambda: self.navigate("Empty folders"))
        insights_btns.addWidget(self.insight_dup_btn)
        insights_btns.addWidget(self.insight_large_btn)
        insights_btns.addWidget(self.insight_empty_btn)
        insights_grid.addLayout(insights_btns)

        insights_layout.addLayout(insights_grid)
        layout.addWidget(insights_card)

        # Quick Actions Bar
        actions_card = QFrame()
        actions_card.setObjectName("card")
        actions_layout = QHBoxLayout(actions_card)
        actions_layout.setContentsMargins(16, 12, 16, 12)
        actions_layout.setSpacing(10)

        quick_label = QLabel("Quick actions")
        quick_label.setObjectName("section_heading")
        actions_layout.addWidget(quick_label)
        actions_layout.addStretch()

        self.quick_scan_btn = QPushButton("Scan Folder")
        self.quick_scan_btn.setObjectName("secondary")
        self.quick_scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.quick_scan_btn.clicked.connect(self.scan_selected_folder)

        self.quick_review_btn = QPushButton("Review Files")
        self.quick_review_btn.setObjectName("secondary")
        self.quick_review_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.quick_review_btn.clicked.connect(lambda: self.navigate("File preview"))

        self.quick_history_btn = QPushButton("View History")
        self.quick_history_btn.setObjectName("secondary")
        self.quick_history_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.quick_history_btn.clicked.connect(
            lambda: self.navigate("Activity history")
        )

        self.resume_review_button = QPushButton("Resume Organisation Review")
        self.resume_review_button.setObjectName("primary")
        self.resume_review_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.resume_review_button.setVisible(False)
        self.resume_review_button.clicked.connect(self._resume_organisation_review)

        for btn in (
            self.quick_scan_btn,
            self.quick_review_btn,
            self.quick_history_btn,
            self.resume_review_button,
        ):
            actions_layout.addWidget(btn)

        layout.addWidget(actions_card)

        self.status_label = QLabel(
            "Ready. Choose a folder and click Scan Files to inspect your files safely."
        )
        self.status_label.setObjectName("muted")
        layout.addWidget(self.status_label)

        scroll.setWidget(page)
        outer_layout.addWidget(scroll)
        return outer

    def _resume_organisation_review(self):
        if self.ambiguous_items:
            self.navigate("Organisation & Undo")
            self._focus_recovery_tab()
        elif self.get_approved_moves():
            self.navigate("Organise")
        else:
            self.navigate("File preview")

    def _sync_dashboard_last_scan_from_db(self):
        if self.history_scans:
            latest = self.history_scans[0]
            self.dashboard_location_label.setText(f"Last scanned: {latest['folder']}")
            self.dashboard_last_scan_label.setText(
                f"{self.format_timestamp(latest['scanned_at'])} • "
                f"{latest['total_files']} files ({self.format_status_label(latest['status'])})"
            )

    def _populate_dashboard_recent_activity(self):
        while self.recent_activity_layout.count():
            item = self.recent_activity_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        p = self.current_palette()
        events = self.history_events[:5]
        if not events:
            empty = QLabel(
                "No scans or file operations yet. Completed scans, moves, "
                "and undo actions will appear here."
            )
            empty.setObjectName("muted")
            empty.setWordWrap(True)
            self.recent_activity_layout.addWidget(empty)
            self.recent_activity_layout.addStretch()
            return

        for ev in events:
            row_frame = QFrame()
            row_frame.setObjectName("panel")
            row_layout = QHBoxLayout(row_frame)
            row_layout.setContentsMargins(12, 8, 12, 8)
            row_layout.setSpacing(10)

            text_col = QVBoxLayout()
            text_col.setSpacing(2)
            ev_title = QLabel(self._friendly_event_name(ev["event_type"]))
            ev_title.setStyleSheet("font-weight: 600; font-size: 12px;")
            ev_meta = QLabel(
                f"{self.format_timestamp(ev['created_at'])}"
                + (f"  •  {Path(ev['source']).name}" if ev.get("source") else "")
            )
            ev_meta.setObjectName("muted_small")
            if ev.get("details"):
                row_frame.setToolTip(ev["details"])

            text_col.addWidget(ev_title)
            text_col.addWidget(ev_meta)

            badge = StatusBadge(
                self.format_status_label(ev["status"]),
                ev["status"],
                p,
            )

            row_layout.addLayout(text_col, 1)
            row_layout.addWidget(badge)
            self.recent_activity_layout.addWidget(row_frame)

        self.recent_activity_layout.addStretch()

    # ==================================================
    # FILE PREVIEW PAGE
    # ==================================================

    def build_preview_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 26, 32, 24)
        layout.setSpacing(14)

        header = SectionHeader(
            "File Preview",
            "Review files and explicitly approve what you want to organise.",
        )

        self.refresh_preview_button = QPushButton("Refresh")
        self.refresh_preview_button.setObjectName("secondary")
        self.refresh_preview_button.setIconSize(QSize(15, 15))
        self.refresh_preview_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_preview_button.clicked.connect(self.refresh_preview)
        header.actions_layout.addWidget(self.refresh_preview_button)
        layout.addWidget(header)

        self.preview_summary = QLabel("No scan available yet.")
        self.preview_summary.setObjectName("muted")
        layout.addWidget(self.preview_summary)

        # Search, category, file type & sorting toolbar
        filters = QHBoxLayout()
        filters.setSpacing(10)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search filenames...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self.filter_preview)

        self.category_filter = QComboBox()
        self.category_filter.addItem("All categories")
        self.category_filter.currentTextChanged.connect(self.filter_preview)

        self.type_filter = QComboBox()
        self.type_filter.addItem("All types")
        self.type_filter.currentTextChanged.connect(self.filter_preview)

        self.sort_select = QComboBox()
        self.sort_select.addItems([
            "Name (A–Z)",
            "Name (Z–A)",
            "Size (Largest)",
            "Size (Smallest)",
            "Modified (Newest)",
            "Modified (Oldest)",
        ])
        self.sort_select.currentTextChanged.connect(self.refresh_preview)

        filters.addWidget(self.search_input, 2)
        filters.addWidget(self.category_filter, 1)
        filters.addWidget(self.type_filter, 1)
        filters.addWidget(self.sort_select, 1)
        layout.addLayout(filters)

        # Advanced search filters row (size, date range, folder location, status)
        adv_filters = QHBoxLayout()
        adv_filters.setSpacing(8)

        self.preview_min_size_combo = QComboBox()
        self.preview_min_size_combo.addItems([
            "Min size: Any",
            ">= 100 KB",
            ">= 1 MB",
            ">= 10 MB",
            ">= 100 MB",
        ])
        self.preview_min_size_combo.currentTextChanged.connect(self.filter_preview)

        self.preview_max_size_combo = QComboBox()
        self.preview_max_size_combo.addItems([
            "Max size: Any",
            "<= 1 MB",
            "<= 10 MB",
            "<= 100 MB",
            "<= 500 MB",
        ])
        self.preview_max_size_combo.currentTextChanged.connect(self.filter_preview)

        self.preview_date_combo = QComboBox()
        self.preview_date_combo.addItems([
            "Modified: Any time",
            "Last 24 hours",
            "Last 7 days",
            "Last 30 days",
            "Older than 30 days",
        ])
        self.preview_date_combo.currentTextChanged.connect(self.filter_preview)

        self.preview_folder_input = QLineEdit()
        self.preview_folder_input.setPlaceholderText("Filter by folder path...")
        self.preview_folder_input.setClearButtonEnabled(True)
        self.preview_folder_input.textChanged.connect(self.filter_preview)

        self.preview_status_combo = QComboBox()
        self.preview_status_combo.addItems([
            "Status: All",
            "Ready for review",
            "Protected / Sensitive",
            "Skipped",
        ])
        self.preview_status_combo.currentTextChanged.connect(self._on_preview_status_filter_changed)

        self.preview_clear_filters_btn = QPushButton("Reset Filters")
        self.preview_clear_filters_btn.setObjectName("link_button")
        self.preview_clear_filters_btn.clicked.connect(self._clear_preview_filters)

        adv_filters.addWidget(self.preview_min_size_combo, 1)
        adv_filters.addWidget(self.preview_max_size_combo, 1)
        adv_filters.addWidget(self.preview_date_combo, 1)
        adv_filters.addWidget(self.preview_folder_input, 2)
        adv_filters.addWidget(self.preview_status_combo, 1)
        adv_filters.addWidget(self.preview_clear_filters_btn)
        layout.addLayout(adv_filters)

        # Selection & Category Override controls
        actions = QHBoxLayout()
        actions.setSpacing(10)

        self.select_all_checkbox = QCheckBox("Select all visible")
        self.select_all_checkbox.toggled.connect(self.select_visible_files)

        self.clear_selection_button = QPushButton("Clear selection")
        self.clear_selection_button.setObjectName("link_button")
        self.clear_selection_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_selection_button.clicked.connect(self.clear_preview_selection)

        self.show_protected_checkbox = QCheckBox("Show protected / skipped")
        self.show_protected_checkbox.setChecked(False)
        self.show_protected_checkbox.toggled.connect(self.refresh_preview)

        self.override_category_combo = QComboBox()
        self.override_category_combo.setEditable(True)
        self.override_category_combo.setMinimumWidth(150)
        self.override_category_combo.addItems([
            "Documents",
            "Images",
            "Videos",
            "Audio",
            "Archives",
            "Installers",
            "Code",
            "Others",
            "Documents/PDFs",
            "Work/Invoices",
        ])

        self.apply_override_btn = QPushButton("Override Category")
        self.apply_override_btn.setObjectName("secondary")
        self.apply_override_btn.setToolTip(
            "Override target category folder for checked or highlighted file(s) without modifying extensions."
        )
        self.apply_override_btn.clicked.connect(self._apply_category_override)

        self.clear_override_btn = QPushButton("Reset Category")
        self.clear_override_btn.setObjectName("link_button")
        self.clear_override_btn.clicked.connect(self._clear_category_override)

        self.selection_count = QLabel("0 files selected")
        self.selection_count.setObjectName("muted")

        actions.addWidget(self.select_all_checkbox)
        actions.addWidget(self.clear_selection_button)
        actions.addWidget(self.show_protected_checkbox)
        actions.addWidget(self.override_category_combo)
        actions.addWidget(self.apply_override_btn)
        actions.addWidget(self.clear_override_btn)
        actions.addStretch()
        actions.addWidget(self.selection_count)
        layout.addLayout(actions)

        # Preview Empty State
        self.preview_empty_state = EmptyStateWidget(
            "No files to preview yet",
            "Scan a folder from the Dashboard or adjust your active filters to view files.",
            icon_name="files",
            action_text="Go to Dashboard",
        )
        self._empty_states.append(self.preview_empty_state)
        self.preview_empty_state.action_button.clicked.connect(
            lambda: self.navigate("Dashboard")
        )
        layout.addWidget(self.preview_empty_state)

        # 8-column Preview Table (with explainable Why / Rule column)
        self.preview_table = QTableWidget(0, 8)
        self.preview_table.setHorizontalHeaderLabels([
            "Select",
            "File name",
            "Category",
            "Size",
            "Modified",
            "Proposed destination",
            "Why / Rule",
            "Status",
        ])
        self.configure_table(self.preview_table)
        self._attach_status_delegate(self.preview_table, 7)
        self._configure_preview_columns()
        self.preview_table.itemChanged.connect(self._on_preview_item_changed)
        self.preview_table.setVisible(False)
        layout.addWidget(self.preview_table, 1)

        self.preview_status = QLabel(
            "No scan available. Return to Dashboard to scan."
        )
        self.preview_status.setObjectName("muted")
        layout.addWidget(self.preview_status)

        footer = QHBoxLayout()
        footer.setSpacing(12)

        self.protected_label = QLabel("")
        self.protected_label.setObjectName("muted_small")
        self.protected_label.setWordWrap(True)

        self.organize_button = QPushButton("Review && Organise")
        self.organize_button.setObjectName("primary")
        self.organize_button.setEnabled(False)
        self.organize_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.organize_button.clicked.connect(lambda: self.navigate("Organise"))

        footer.addWidget(self.protected_label, 1)
        footer.addWidget(self.organize_button)
        layout.addLayout(footer)

        return page

    @staticmethod
    def _wrap_layout_if_needed(widget: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(widget)
        return row

    def _configure_preview_columns(self):
        header = self.preview_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)

        self.preview_table.setColumnWidth(1, 200)
        self.preview_table.setColumnWidth(4, 145)
        self.preview_table.setColumnWidth(6, 210)
        self.preview_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )

    # ==================================================
    # ORGANISE PAGE
    # ==================================================

    def build_organise_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 26, 32, 24)
        layout.setSpacing(18)

        header = SectionHeader(
            "Organise Files",
            "Review your selected files, monitor safe execution, and inspect results.",
        )
        layout.addWidget(header)

        self.organise_stack = QStackedWidget()

        # State 0: Nothing selected yet
        self.organise_empty_state = EmptyStateWidget(
            "No files selected for organisation",
            "Select one or more files in File Preview before reviewing and starting organisation.",
            icon_name="organise",
            action_text="Open File Preview",
        )
        self._empty_states.append(self.organise_empty_state)
        self.organise_empty_state.action_button.clicked.connect(
            lambda: self.navigate("File preview")
        )
        self.organise_stack.addWidget(self.organise_empty_state)

        # State 1: Pre-execution review summary
        review_widget = QWidget()
        review_layout = QVBoxLayout(review_widget)
        review_layout.setContentsMargins(0, 0, 0, 0)
        review_layout.setSpacing(16)

        review_cards = QHBoxLayout()
        review_cards.setSpacing(14)
        self.org_selected_card = self.make_card("Selected Files", "0", "Files you explicitly approved", "files", "accent")
        self.org_size_card = self.make_card("Total Size", "0 B", "Combined size to move", "storage", "accent")
        self.org_protected_card = self.make_card("Protected Excluded", "0", "Kept untouched at source", "shield", "warning")
        for c in (self.org_selected_card, self.org_size_card, self.org_protected_card):
            review_cards.addWidget(c)
        review_layout.addLayout(review_cards)

        summary_panel = QFrame()
        summary_panel.setObjectName("large_panel")
        sp_layout = QVBoxLayout(summary_panel)
        sp_layout.setContentsMargins(20, 18, 20, 18)
        sp_layout.setSpacing(10)

        sp_title = QLabel("Pre-organisation review summary")
        sp_title.setObjectName("section_heading")
        self.org_folder_label = QLabel("Destination folder: —")
        self.org_categories_label = QLabel("Proposed categories: —")
        self.org_categories_label.setWordWrap(True)
        self.org_hidden_note_label = QLabel("")
        self.org_hidden_note_label.setObjectName("muted")
        self.org_hidden_note_label.setWordWrap(True)
        self.org_hidden_note_label.setVisible(False)

        safety_hint = QLabel(
            "Explicit confirmation is required. Same-volume moves are atomic without "
            "overwriting, and cross-volume moves verify SHA-256 before removing sources."
        )
        safety_hint.setObjectName("muted_small")
        safety_hint.setWordWrap(True)

        sp_layout.addWidget(sp_title)
        sp_layout.addWidget(self.org_folder_label)
        sp_layout.addWidget(self.org_categories_label)
        sp_layout.addWidget(self.org_hidden_note_label)
        sp_layout.addWidget(safety_hint)
        review_layout.addWidget(summary_panel)

        btn_row = QHBoxLayout()
        self.org_back_button = QPushButton("Back to File Preview")
        self.org_back_button.setObjectName("secondary")
        self.org_back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.org_back_button.clicked.connect(lambda: self.navigate("File preview"))

        self.org_confirm_button = QPushButton("Confirm && Organise")
        self.org_confirm_button.setObjectName("primary")
        self.org_confirm_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.org_confirm_button.clicked.connect(self.organize_selected_files)

        btn_row.addWidget(self.org_back_button)
        btn_row.addStretch()
        btn_row.addWidget(self.org_confirm_button)
        review_layout.addLayout(btn_row)
        review_layout.addStretch()

        self.organise_stack.addWidget(review_widget)

        # State 2: Active Progress Panel
        progress_container = QWidget()
        prog_layout = QVBoxLayout(progress_container)
        prog_layout.setContentsMargins(0, 0, 0, 0)
        prog_layout.setSpacing(14)
        self.org_progress_panel = ProgressPanel("Organising approved files")
        prog_layout.addWidget(self.org_progress_panel)
        prog_layout.addStretch()
        self.organise_stack.addWidget(progress_container)

        # State 3: Completion Summary
        done_widget = QWidget()
        done_layout = QVBoxLayout(done_widget)
        done_layout.setContentsMargins(0, 0, 0, 0)
        done_layout.setSpacing(16)

        done_panel = QFrame()
        done_panel.setObjectName("large_panel")
        dp_layout = QVBoxLayout(done_panel)
        dp_layout.setContentsMargins(22, 20, 22, 20)
        dp_layout.setSpacing(10)

        self.org_done_title = QLabel("Organisation complete")
        self.org_done_title.setObjectName("section_heading")
        self.org_done_details = QLabel("")
        self.org_done_details.setWordWrap(True)
        self.org_done_breakdown = QLabel("")
        self.org_done_breakdown.setObjectName("muted")
        self.org_done_breakdown.setWordWrap(True)

        dp_layout.addWidget(self.org_done_title)
        dp_layout.addWidget(self.org_done_details)
        dp_layout.addWidget(self.org_done_breakdown)
        done_layout.addWidget(done_panel)

        done_actions = QHBoxLayout()
        self.org_view_history_btn = QPushButton("View Operation History")
        self.org_view_history_btn.setObjectName("primary")
        self.org_view_history_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.org_view_history_btn.clicked.connect(
            lambda: self.navigate("Organisation & Undo")
        )

        self.org_return_preview_btn = QPushButton("Return to File Preview")
        self.org_return_preview_btn.setObjectName("secondary")
        self.org_return_preview_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.org_return_preview_btn.clicked.connect(
            lambda: self.navigate("File preview")
        )

        done_actions.addWidget(self.org_return_preview_btn)
        done_actions.addStretch()
        done_actions.addWidget(self.org_view_history_btn)
        done_layout.addLayout(done_actions)
        done_layout.addStretch()

        self.organise_stack.addWidget(done_widget)

        layout.addWidget(self.organise_stack, 1)
        return page

    def _refresh_organise_page(self):
        if self._active_worker is not None and self._active_worker.isRunning():
            self.organise_stack.setCurrentIndex(2)
            return

        approved = self.get_approved_moves()
        if not approved:
            if self._last_org_result is not None:
                self.organise_stack.setCurrentIndex(3)
            else:
                self.organise_stack.setCurrentIndex(0)
            return

        self._last_org_result = None
        total_bytes = sum(self._safe_file_bytes(m.source) for m in approved)
        cat_counts = Counter(m.category for m in approved)
        cat_text = ", ".join(
            f"{cat}: {cnt}" for cat, cnt in sorted(cat_counts.items())
        )
        excluded_count = len(self.plan.skipped) if self.plan else 0
        hidden_selected = self._count_hidden_selected()

        self.org_selected_card.value_label.setText(str(len(approved)))
        self.org_size_card.value_label.setText(format_size(total_bytes))
        self.org_protected_card.value_label.setText(str(excluded_count))

        folder_text = self.report.folder if self.report else str(Path(approved[0].source).parent)
        self.org_folder_label.setText(f"Destination root: {folder_text}")
        self.org_categories_label.setText(f"Proposed categories: {cat_text}")

        if hidden_selected > 0:
            self.org_hidden_note_label.setText(
                f"Note: {hidden_selected} selected file(s) are currently hidden "
                "by active filters on File Preview."
            )
            self.org_hidden_note_label.setVisible(True)
        else:
            self.org_hidden_note_label.setVisible(False)

        self.organise_stack.setCurrentIndex(1)

    # ==================================================
    # ACTIVITY HISTORY PAGE
    # ==================================================

    def build_history_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 26, 32, 24)
        layout.setSpacing(14)

        header = SectionHeader(
            "Activity History",
            "Track scans, file operations, undo events, and recovery records.",
        )

        self.open_undo_from_history_btn = QPushButton("Organisation && Undo")
        self.open_undo_from_history_btn.setObjectName("secondary")
        self.open_undo_from_history_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_undo_from_history_btn.clicked.connect(
            lambda: self.navigate("Organisation & Undo")
        )

        self.refresh_history_button = QPushButton("Refresh")
        self.refresh_history_button.setObjectName("secondary")
        self.refresh_history_button.setIconSize(QSize(15, 15))
        self.refresh_history_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_history_button.clicked.connect(self.refresh_history)

        header.actions_layout.addWidget(self.open_undo_from_history_btn)
        header.actions_layout.addWidget(self.refresh_history_button)
        layout.addWidget(header)

        # Summary cards
        summary_row = QHBoxLayout()
        summary_row.setSpacing(14)

        self.history_total_scans_card = self.make_card("Total Scans", "0", "Recorded scan runs", "dashboard", "accent")
        self.history_success_scans_card = self.make_card("Successful Scans", "0", "Completed without error", "check", "success")
        self.history_failed_scans_card = self.make_card("Failed Scans", "0", "Errors recorded", "alert", "error")
        self.history_total_files_card = self.make_card("Files Scanned", "0", "Cumulative inspected files", "files", "accent")

        for card in (
            self.history_total_scans_card,
            self.history_success_scans_card,
            self.history_failed_scans_card,
            self.history_total_files_card,
        ):
            summary_row.addWidget(card)
        layout.addLayout(summary_row)

        # Recovery banner
        self.recovery_banner = QFrame()
        self.recovery_banner.setObjectName("banner_warning")
        banner_layout = QHBoxLayout(self.recovery_banner)
        banner_layout.setContentsMargins(16, 10, 16, 10)
        banner_layout.setSpacing(12)

        self.recovery_banner_label = QLabel("")
        self.recovery_banner_label.setWordWrap(True)
        self.review_recovery_button = QPushButton("Review Recovery")
        self.review_recovery_button.setObjectName("secondary")
        self.review_recovery_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.review_recovery_button.clicked.connect(self._focus_recovery_tab)

        banner_layout.addWidget(self.recovery_banner_label, 1)
        banner_layout.addWidget(self.review_recovery_button)
        self.recovery_banner.setVisible(False)
        layout.addWidget(self.recovery_banner)

        # Filters
        controls = QHBoxLayout()
        controls.setSpacing(10)

        self.history_search_input = QLineEdit()
        self.history_search_input.setPlaceholderText(
            "Search folder, event type, status, or details..."
        )
        self.history_search_input.setClearButtonEnabled(True)
        self.history_search_input.textChanged.connect(self.filter_history)

        self.history_event_filter = QComboBox()
        self.history_event_filter.addItem("All events")
        self.history_event_filter.addItems(list(VALID_EVENT_TYPES))
        self.history_event_filter.currentTextChanged.connect(self.filter_history)

        self.history_status_filter = QComboBox()
        self.history_status_filter.addItems([
            "All statuses",
            "Completed",
            "Failed",
            "Undone",
            "Needs recovery",
        ])
        self.history_status_filter.currentTextChanged.connect(self.filter_history)

        controls.addWidget(self.history_search_input, 2)
        controls.addWidget(self.history_event_filter, 1)
        controls.addWidget(self.history_status_filter, 1)
        layout.addLayout(controls)

        # Empty state
        self.history_empty_state = EmptyStateWidget(
            "No activity history yet",
            "Completed scans, file organisation runs, and undo events will appear here and persist between sessions.",
            icon_name="history",
            action_text="Scan a Folder",
        )
        self._empty_states.append(self.history_empty_state)
        self.history_empty_state.action_button.clicked.connect(
            lambda: self.navigate("Dashboard")
        )
        layout.addWidget(self.history_empty_state)

        # Main tables + detail inspector
        self.history_content = QWidget()
        content_layout = QVBoxLayout(self.history_content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(10)

        scans_heading = QLabel("Scan history")
        scans_heading.setObjectName("section_heading")
        content_layout.addWidget(scans_heading)

        self.history_scans_table = QTableWidget(0, 7)
        self.history_scans_table.setHorizontalHeaderLabels([
            "Scan ID",
            "Date & Time",
            "Folder",
            "Files",
            "Ready",
            "Skipped",
            "Status",
        ])
        self.configure_table(self.history_scans_table)
        self._attach_status_delegate(self.history_scans_table, 6)
        self._configure_history_scans_columns()
        content_layout.addWidget(self.history_scans_table, 1)

        events_heading = QLabel("Activity timeline")
        events_heading.setObjectName("section_heading")
        content_layout.addWidget(events_heading)

        self.history_events_table = QTableWidget(0, 5)
        self.history_events_table.setHorizontalHeaderLabels([
            "Time",
            "Event",
            "Source / Folder",
            "Status",
            "Details",
        ])
        self.configure_table(self.history_events_table)
        self._attach_status_delegate(self.history_events_table, 3)
        self._configure_history_events_columns()
        self.history_events_table.itemSelectionChanged.connect(
            self._on_history_event_selected
        )
        content_layout.addWidget(self.history_events_table, 1)

        self.history_detail_panel = QFrame()
        self.history_detail_panel.setObjectName("card")
        self.history_detail_panel.setMinimumHeight(64)
        dp_layout = QVBoxLayout(self.history_detail_panel)
        dp_layout.setContentsMargins(14, 12, 14, 12)
        dp_layout.setSpacing(4)
        self.history_detail_label = QLabel(
            "Select an activity row above to inspect full paths, UTC timestamp, and operation details."
        )
        self.history_detail_label.setObjectName("muted_small")
        self.history_detail_label.setWordWrap(True)
        dp_layout.addWidget(self.history_detail_label)
        content_layout.addWidget(self.history_detail_panel)

        layout.addWidget(self.history_content, 1)

        self.history_status_label = QLabel("")
        self.history_status_label.setObjectName("muted_small")
        layout.addWidget(self.history_status_label)

        return page

    def _on_history_event_selected(self):
        rows = self.history_events_table.selectionModel().selectedRows()
        if not rows:
            return
        row = rows[0].row()
        if 0 <= row < len(self.history_events):
            ev = self.history_events[row]
            line1 = (
                f"{ev['event_type']} ({self.format_status_label(ev['status'])})  •  "
                f"{self.format_timestamp(ev['created_at'])} [UTC: {ev['created_at']}]"
            )
            extras = []
            if ev.get("source"):
                extras.append(f"Source: {ev['source']}")
            if ev.get("destination"):
                extras.append(f"Destination: {ev['destination']}")
            if ev.get("details"):
                extras.append(f"Details: {ev['details']}")
            line2 = "  •  ".join(extras)
            self.history_detail_label.setText(f"{line1}\n{line2}" if line2 else line1)

    def _configure_history_scans_columns(self):
        header = self.history_scans_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.history_scans_table.setColumnWidth(1, 180)
        self.history_scans_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )

    def _configure_history_events_columns(self):
        header = self.history_events_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.history_events_table.setColumnWidth(0, 180)
        self.history_events_table.setColumnWidth(2, 210)
        self.history_events_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )

    # ==================================================
    # ORGANISATION & UNDO PAGE
    # ==================================================

    def build_undo_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 26, 32, 24)
        layout.setSpacing(14)

        header = SectionHeader(
            "Organisation & Undo",
            "Inspect organisation sessions, restore individual or full sessions, and resolve recovery items.",
        )
        self.refresh_undo_button = QPushButton("Refresh")
        self.refresh_undo_button.setObjectName("secondary")
        self.refresh_undo_button.setIconSize(QSize(15, 15))
        self.refresh_undo_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_undo_button.clicked.connect(self.refresh_history)
        header.actions_layout.addWidget(self.refresh_undo_button)
        layout.addWidget(header)

        self.undo_recovery_banner = QFrame()
        self.undo_recovery_banner.setObjectName("banner_warning")
        urb_layout = QHBoxLayout(self.undo_recovery_banner)
        urb_layout.setContentsMargins(16, 10, 16, 10)
        self.undo_recovery_banner_label = QLabel("")
        self.undo_recovery_banner_label.setWordWrap(True)
        urb_layout.addWidget(self.undo_recovery_banner_label, 1)
        self.undo_recovery_banner.setVisible(False)
        layout.addWidget(self.undo_recovery_banner)

        self.undo_empty_state = EmptyStateWidget(
            "No organisation sessions yet",
            "Once you approve and organise files from File Preview, each session and its individual Undo controls will appear here.",
            icon_name="undo",
            action_text="Go to File Preview",
        )
        self._empty_states.append(self.undo_empty_state)
        self.undo_empty_state.action_button.clicked.connect(
            lambda: self.navigate("File preview")
        )
        layout.addWidget(self.undo_empty_state)

        self.undo_content = QWidget()
        uc_layout = QVBoxLayout(self.undo_content)
        uc_layout.setContentsMargins(0, 0, 0, 0)
        uc_layout.setSpacing(10)

        tx_header_row = QHBoxLayout()
        tx_heading = QLabel("Organisation sessions")
        tx_heading.setObjectName("section_heading")
        self.undo_session_button = QPushButton("Undo Entire Session")
        self.undo_session_button.setObjectName("secondary")
        self.undo_session_button.setEnabled(False)
        self.undo_session_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_session_button.clicked.connect(self.undo_selected_session)
        tx_header_row.addWidget(tx_heading)
        tx_header_row.addStretch()
        tx_header_row.addWidget(self.undo_session_button)
        uc_layout.addLayout(tx_header_row)

        self.history_transactions_table = QTableWidget(0, 9)
        self.history_transactions_table.setHorizontalHeaderLabels([
            "ID",
            "Date & Time",
            "Operation",
            "Folder",
            "Files",
            "Moved",
            "Failed",
            "Status",
            "Undo",
        ])
        self.configure_table(self.history_transactions_table)
        self._attach_status_delegate(self.history_transactions_table, 7)
        self._configure_history_transactions_columns()
        self.history_transactions_table.itemSelectionChanged.connect(
            self._on_transaction_selected
        )
        uc_layout.addWidget(self.history_transactions_table, 1)

        items_header_row = QHBoxLayout()
        items_heading = QLabel("Session file operations")
        items_heading.setObjectName("section_heading")

        self.resolve_keep_source_button = QPushButton("Keep Source")
        self.resolve_keep_source_button.setObjectName("secondary")
        self.resolve_keep_source_button.setVisible(False)
        self.resolve_keep_source_button.clicked.connect(
            lambda: self.resolve_selected_ambiguous("keep_source")
        )

        self.resolve_keep_dest_button = QPushButton("Confirm Destination")
        self.resolve_keep_dest_button.setObjectName("secondary")
        self.resolve_keep_dest_button.setVisible(False)
        self.resolve_keep_dest_button.clicked.connect(
            lambda: self.resolve_selected_ambiguous("keep_destination")
        )

        self.resolve_dismiss_button = QPushButton("Dismiss")
        self.resolve_dismiss_button.setObjectName("secondary")
        self.resolve_dismiss_button.setVisible(False)
        self.resolve_dismiss_button.clicked.connect(
            lambda: self.resolve_selected_ambiguous("dismiss")
        )

        self.undo_item_button = QPushButton("Undo Selected File")
        self.undo_item_button.setObjectName("secondary")
        self.undo_item_button.setEnabled(False)
        self.undo_item_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_item_button.clicked.connect(self.undo_selected_file)

        items_header_row.addWidget(items_heading)
        items_header_row.addStretch()
        items_header_row.addWidget(self.resolve_keep_source_button)
        items_header_row.addWidget(self.resolve_keep_dest_button)
        items_header_row.addWidget(self.resolve_dismiss_button)
        items_header_row.addWidget(self.undo_item_button)
        uc_layout.addLayout(items_header_row)

        self.history_tx_items_table = QTableWidget(0, 6)
        self.history_tx_items_table.setHorizontalHeaderLabels([
            "Item ID",
            "Filename",
            "Source",
            "Destination",
            "Status",
            "Notes",
        ])
        self.configure_table(self.history_tx_items_table)
        self._attach_status_delegate(self.history_tx_items_table, 4)
        self._configure_history_tx_items_columns()
        self.history_tx_items_table.itemSelectionChanged.connect(
            self._update_item_action_buttons
        )
        uc_layout.addWidget(self.history_tx_items_table, 1)

        self.undo_progress_panel = ProgressPanel("Restoring moved files")
        self.undo_progress_panel.setVisible(False)
        uc_layout.addWidget(self.undo_progress_panel)

        layout.addWidget(self.undo_content, 1)

        self.undo_status_label = QLabel("")
        self.undo_status_label.setObjectName("muted_small")
        layout.addWidget(self.undo_status_label)

        return page

    def _configure_history_transactions_columns(self):
        header = self.history_transactions_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)
        self.history_transactions_table.setColumnWidth(1, 175)
        self.history_transactions_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )

    def _configure_history_tx_items_columns(self):
        header = self.history_tx_items_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.history_tx_items_table.setColumnWidth(1, 165)
        self.history_tx_items_table.setColumnWidth(2, 185)
        self.history_tx_items_table.setColumnWidth(3, 200)
        self.history_tx_items_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )

    # ==================================================
    # SETTINGS PAGE
    # ==================================================

    def build_settings_page(self) -> QWidget:
        outer = QWidget()
        outer_layout = QVBoxLayout(outer)
        outer_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(32, 26, 32, 24)
        layout.setSpacing(16)

        layout.addWidget(
            SectionHeader(
                "Settings",
                "Appearance, organisation defaults, privacy guarantees, and system information.",
            )
        )

        # 1. Appearance Card
        app_card = QFrame()
        app_card.setObjectName("card")
        app_layout = QVBoxLayout(app_card)
        app_layout.setContentsMargins(20, 18, 20, 18)
        app_layout.setSpacing(12)

        app_title = QLabel("Appearance")
        app_title.setObjectName("section_heading")
        app_layout.addWidget(app_title)

        theme_row = QHBoxLayout()
        theme_lbl = QLabel("Application theme")
        self.settings_theme_combo = QComboBox()
        self.settings_theme_combo.addItems([
            "System (Follow Windows)",
            "Light",
            "Dark",
        ])
        self.settings_theme_combo.setMinimumWidth(210)
        self.settings_theme_combo.currentIndexChanged.connect(
            self._on_settings_theme_changed
        )
        theme_row.addWidget(theme_lbl)
        theme_row.addStretch()
        theme_row.addWidget(self.settings_theme_combo)
        app_layout.addLayout(theme_row)

        accent_row = QHBoxLayout()
        accent_lbl = QLabel("Accent colour")
        self.accent_swatch = QLabel()
        self.accent_swatch.setFixedSize(20, 20)
        self.accent_code_label = QLabel("Electric Blue")
        self.accent_code_label.setObjectName("muted")
        accent_row.addWidget(accent_lbl)
        accent_row.addStretch()
        accent_row.addWidget(self.accent_swatch)
        accent_row.addWidget(self.accent_code_label)
        app_layout.addLayout(accent_row)

        layout.addWidget(app_card)

        # 2. File Organisation Card
        org_card = QFrame()
        org_card.setObjectName("card")
        org_layout = QVBoxLayout(org_card)
        org_layout.setContentsMargins(20, 18, 20, 18)
        org_layout.setSpacing(10)

        org_title = QLabel("File organisation")
        org_title.setObjectName("section_heading")
        org_layout.addWidget(org_title)

        default_folder_row = QHBoxLayout()
        df_lbl = QLabel("Default scan folder")
        self.settings_default_folder_combo = QComboBox()
        self.settings_default_folder_combo.addItems(["Downloads", "Desktop"])
        self.settings_default_folder_combo.setMinimumWidth(210)
        self.settings_default_folder_combo.currentTextChanged.connect(
            self._on_default_folder_changed
        )
        default_folder_row.addWidget(df_lbl)
        default_folder_row.addStretch()
        default_folder_row.addWidget(self.settings_default_folder_combo)
        org_layout.addLayout(default_folder_row)

        prot_exts = ", ".join(sorted(PROTECTED_EXTENSIONS))
        prot_info = QLabel(
            f"Protected extensions always excluded: {prot_exts}\n"
            f"Sensitive filename patterns ({len(PROTECTED_PATTERNS)} rules) and "
            "environment files (.env, .env.*) are automatically skipped."
        )
        prot_info.setObjectName("muted")
        prot_info.setWordWrap(True)
        org_layout.addWidget(prot_info)

        layout.addWidget(org_card)

        # 3. Privacy & Security Card
        priv_card = QFrame()
        priv_card.setObjectName("card")
        priv_layout = QVBoxLayout(priv_card)
        priv_layout.setContentsMargins(20, 18, 20, 18)
        priv_layout.setSpacing(8)

        priv_title = QLabel("Privacy & security")
        priv_title.setObjectName("section_heading")
        priv_body = QLabel(
            "• 100% local processing — no cloud uploads, telemetry, or external calls.\n"
            "• Files are never moved automatically; every batch requires explicit approval and confirmation.\n"
            "• Same-volume moves never overwrite existing files; cross-volume moves stage to a tracked "
            "temporary file, verify SHA-256 checksums, publish atomically, and only then remove the source.\n"
            "• SQLite write-ahead logging enables startup crash recovery and individual/session Undo."
        )
        priv_body.setObjectName("muted")
        priv_body.setWordWrap(True)
        priv_layout.addWidget(priv_title)
        priv_layout.addWidget(priv_body)
        layout.addWidget(priv_card)

        # 4. About Homing Card
        about_card = QFrame()
        about_card.setObjectName("card")
        about_layout = QVBoxLayout(about_card)
        about_layout.setContentsMargins(20, 18, 20, 18)
        about_layout.setSpacing(6)

        about_title = QLabel("About Homing")
        about_title.setObjectName("section_heading")
        active_db_path = self._db_path if self._db_path is not None else get_default_db_path()
        about_body = QLabel(
            f"Homing for Windows — Version {APP_VERSION}\n"
            "A local-first Windows file organisation desktop application.\n\n"
            f"Python: {platform.python_version()}   •   Qt: {qVersion()}\n"
            f"Local SQLite database: {active_db_path}"
        )
        about_body.setObjectName("muted")
        about_body.setWordWrap(True)
        about_layout.addWidget(about_title)
        about_layout.addWidget(about_body)
        layout.addWidget(about_card)

        layout.addStretch()
        scroll.setWidget(content)
        outer_layout.addWidget(scroll)

        self._sync_settings_controls()
        return outer

    # ==================================================
    # SCAN FILES
    # ==================================================

    def _recompute_plan_from_scan(self):
        """Build OrganisationPlan and in-memory SearchIndex from the current ScanReport."""
        if not self.report:
            return
        try:
            active_rules = (
                load_rules(enabled_only=True, db_path=self._db_path)
                if self.db_available
                else []
            )
        except Exception:
            active_rules = []
        self.plan = create_organization_plan(
            self.report,
            rules=active_rules,
            category_overrides=self._category_overrides,
        )
        self._search_index = SearchIndex.from_scan(self.report, self.plan)
        self.update_dashboard()
        self.refresh_preview()

    @staticmethod
    def _run_folder_scan_task(
        folder: str,
        *,
        db_path: Path | None,
        db_available: bool,
        progress_callback=None,
        cancel_check=None,
    ) -> dict:
        """Run folder scan, rule loading, planning, indexing, and DB logging off the UI thread."""
        try:
            report = scan_folder(
                folder,
                progress_callback=progress_callback,
                cancel_check=cancel_check,
            )
            if report.cancelled or (cancel_check is not None and cancel_check()):
                return {"cancelled": True, "folder": folder}

            try:
                if not db_available:
                    initialize_database(db_path)
                    db_available = True
                active_rules = load_rules(enabled_only=True, db_path=db_path)
            except Exception:
                active_rules = []

            plan = create_organization_plan(
                report,
                rules=active_rules,
                category_overrides={},
            )
            search_index = SearchIndex.from_scan(report, plan)

            details = (
                f"{report.total_files} files detected "
                f"({format_size(report.total_size)}), "
                f"{plan.total_files} ready for review, "
                f"{len(plan.skipped)} skipped."
            )
            if report.errors:
                details += f" {len(report.errors)} item warning(s)."

            if cancel_check is not None and cancel_check():
                return {"cancelled": True, "folder": folder}

            scan_id: int | None = None
            try:
                if not db_available:
                    initialize_database(db_path)
                    db_available = True
                scan_id, _ = record_scan_with_event(
                    folder=report.folder,
                    total_files=report.total_files,
                    total_size=report.total_size,
                    ready_files=plan.total_files,
                    skipped_files=len(plan.skipped),
                    scan_status="COMPLETED",
                    event_type="SCAN_COMPLETED",
                    event_details=details,
                    db_path=db_path,
                )
            except (DatabaseError, OSError, ValueError):
                scan_id = None

            return {
                "cancelled": False,
                "folder": report.folder,
                "report": report,
                "plan": plan,
                "search_index": search_index,
                "scan_id": scan_id,
                "db_available": db_available,
            }
        except Exception as error:
            try:
                if not db_available:
                    initialize_database(db_path)
                record_scan_with_event(
                    folder=folder,
                    total_files=0,
                    total_size=0,
                    ready_files=0,
                    skipped_files=0,
                    scan_status="FAILED",
                    event_type="SCAN_FAILED",
                    event_details=str(error),
                    db_path=db_path,
                )
            except (DatabaseError, OSError, ValueError):
                pass
            raise

    def scan_selected_folder(self, folder_override: str | None = None):
        if self._active_worker is not None and self._active_worker.isRunning():
            return

        if folder_override:
            folder = Path(folder_override)
        else:
            folder_name = self.folder_select.currentText()
            home = Path.home()
            folder = home / "Downloads" if folder_name == "Downloads" else home / "Desktop"

        self._set_busy(True)
        self.cancel_scan_button.setEnabled(True)
        self.cancel_scan_button.setVisible(True)
        self.status_label.setText(f"Scanning {folder}...")

        worker = _TaskWorker(
            self._run_folder_scan_task,
            str(folder),
            db_path=self._db_path,
            db_available=self.db_available,
            pass_cancel_check=True,
        )
        self._active_worker = worker
        worker.progress.connect(self._on_scan_progress)
        worker.succeeded.connect(self._on_scan_succeeded)
        worker.failed.connect(self._on_scan_failed)
        worker.finished.connect(self._clear_active_worker)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def cancel_folder_scan(self):
        if (
            self._active_worker is not None
            and self._active_worker.isRunning()
            and getattr(self._active_worker, "_pass_cancel_check", False)
        ):
            self._active_worker.request_cancel()
            self.cancel_scan_button.setEnabled(False)
            self.status_label.setText("Cancelling scan...")

    def _on_scan_progress(self, current: int, _total: int, filename: str):
        if self._active_worker is not None and self._active_worker.is_cancelled():
            return
        self.status_label.setText(f"Scanning... {current} file(s) ({filename})")

    def _on_scan_succeeded(self, payload: dict):
        if payload.get("cancelled"):
            self.status_label.setText("Scan cancelled. Previous scan results remain active.")
            return

        if payload.get("db_available"):
            self.db_available = True

        self.report = payload["report"]
        self._category_overrides.clear()
        self._preview_checked_sources.clear()
        self._last_org_result = None
        self.plan = payload["plan"]
        self._search_index = payload["search_index"]
        self.current_scan_id = payload["scan_id"]

        self.update_dashboard()
        self.refresh_preview()
        self.refresh_history()

        if self.current_scan_id is not None:
            self.status_label.setText(
                f"Scan complete. {self.plan.total_files} "
                "files ready for review. Nothing was moved."
            )
        else:
            self.status_label.setText(
                f"Scan complete. {self.plan.total_files} "
                "files ready for review. Nothing was moved (history unavailable)."
            )

        self.navigate("Dashboard")

    def _on_scan_failed(self, error_message: str):
        if self.report is None and self.plan is None:
            self.current_scan_id = None
        self.refresh_history()
        QMessageBox.critical(self, "Scan failed", error_message)
        self.status_label.setText("Scan failed.")

    def _record_scan_safely(
        self,
        folder: str,
        total_files: int,
        total_size: int,
        ready_files: int,
        skipped_files: int,
        scan_status: str,
        event_type: str,
        event_details: str | None = None,
    ) -> int | None:
        """Persist scan and event metadata without disrupting the UI on error."""
        try:
            if not self.db_available:
                initialize_database(self._db_path)
                self.db_available = True

            scan_id, _ = record_scan_with_event(
                folder=folder,
                total_files=total_files,
                total_size=total_size,
                ready_files=ready_files,
                skipped_files=skipped_files,
                scan_status=scan_status,
                event_type=event_type,
                event_details=event_details,
                db_path=self._db_path,
            )
            return scan_id
        except (DatabaseError, ValueError, OSError):
            self.db_available = False
            return None

    # ==================================================
    # UPDATE DASHBOARD
    # ==================================================

    def update_dashboard(self):
        if not self.report or not self.plan:
            return

        self.files_card.value_label.setText(str(self.report.total_files))
        self.size_card.value_label.setText(format_size(self.report.total_size))
        self.ready_card.value_label.setText(str(self.plan.total_files))
        self.protected_card.value_label.setText(str(len(self.plan.skipped)))

        self.dashboard_location_label.setText(f"Current folder: {self.report.folder}")
        self.dashboard_last_scan_label.setText(
            f"Scanned just now • {self.report.total_files} files ({format_size(self.report.total_size)})"
        )

        self.distribution_card.set_categories(self.report.categories)
        self._update_resume_button()
        self.refresh_storage_insights()

    def refresh_storage_insights(self):
        """Update Storage Insights strictly from observed scan and Stage 2 reports."""
        if not hasattr(self, "insights_largest_label"):
            return

        top_files = []
        if self.large_file_report and self.large_file_report.files:
            top_files = sorted(
                self.large_file_report.files, key=lambda f: f.size, reverse=True
            )[:3]
        elif self.report and self.report.files:
            top_files = sorted(self.report.files, key=lambda f: f.size, reverse=True)[:3]

        if top_files:
            top_summary = ", ".join(
                f"{f.name} ({format_size(f.size)})" for f in top_files
            )
            self.insights_largest_label.setText(f"Top largest files: {top_summary}")
        else:
            self.insights_largest_label.setText(
                "Largest files: Scan a folder on Dashboard or run Large Files to view top items."
            )

        if self.duplicate_report is not None:
            size_by_path = {
                df.path: grp.size
                for grp in self.duplicate_report.duplicate_groups
                for df in grp.files
            }
            marked_bytes = sum(size_by_path.get(p, 0) for p in self._marked_duplicate_paths)
            self.insights_savings_label.setText(
                f"Potential duplicate savings: {format_size(self.duplicate_report.potential_savings)} "
                f"({self.duplicate_report.extra_copies_count} extra copies)  •  "
                f"Confirmed recoverable space: 0 B (read-only; marked for review: {format_size(marked_bytes)})"
            )
        else:
            self.insights_savings_label.setText(
                "Potential duplicate savings: Not scanned yet  •  Confirmed recoverable space: 0 B"
            )

        review_text = (
            f"{self.plan.total_files} ready, {len(self.plan.skipped)} protected/skipped"
            if self.plan is not None
            else "—"
        )
        if self.folder_analysis_report is not None:
            empty_count = len(self.folder_analysis_report.empty_folders)
            empty_text = (
                f"{empty_count} empty ({self.folder_analysis_report.completely_empty_count} direct, "
                f"{self.folder_analysis_report.nested_empty_count} nested)"
            )
        else:
            empty_text = "Not scanned yet"

        self.insights_empty_label.setText(
            f"Empty folders detected: {empty_text}  •  Files requiring review: {review_text}"
        )

    def _update_resume_button(self):
        can_resume = bool(
            self.ambiguous_items
            or (self.plan is not None and self.plan.total_files > 0)
        )
        self.resume_review_button.setVisible(can_resume)
        if self.ambiguous_items:
            self.resume_review_button.setText(
                f"Review Recovery ({len(self.ambiguous_items)})"
            )
        else:
            self.resume_review_button.setText("Resume Organisation Review")

    # ==================================================
    # REFRESH & FILTER FILE PREVIEW
    # ==================================================

    def _build_scan_lookup(self) -> dict[str, object]:
        if not self.report:
            return {}
        return {f.path: f for f in self.report.files}

    def refresh_preview(self):
        if not self.plan:
            self.preview_table.setVisible(False)
            self.preview_empty_state.setVisible(True)
            self.update_selection_count()
            return

        file_lookup = self._build_scan_lookup()

        # Populate filter dropdowns cleanly without resetting user's choice if still valid
        categories = sorted(self.plan.category_counts.keys())
        current_cat = self.category_filter.currentText()
        self.category_filter.blockSignals(True)
        self.category_filter.clear()
        self.category_filter.addItem("All categories")
        self.category_filter.addItems(categories)
        if current_cat in categories:
            self.category_filter.setCurrentText(current_cat)
        self.category_filter.blockSignals(False)

        extensions = sorted({
            (file_lookup[m.source].extension if m.source in file_lookup else Path(m.filename).suffix.lower() or "No extension")
            for m in self.plan.moves
        })
        current_ext = self.type_filter.currentText()
        self.type_filter.blockSignals(True)
        self.type_filter.clear()
        self.type_filter.addItem("All types")
        self.type_filter.addItems(extensions)
        if current_ext in extensions:
            self.type_filter.setCurrentText(current_ext)
        self.type_filter.blockSignals(False)

        # Prepare sorted rows (preserving original index into self.plan.moves!)
        indexed_moves = list(enumerate(self.plan.moves))
        sort_mode = self.sort_select.currentText()

        def _sort_key(pair):
            _, m = pair
            sf = file_lookup.get(m.source)
            if sort_mode.startswith("Size"):
                return (sf.size if sf else 0, m.filename.lower())
            if sort_mode.startswith("Modified"):
                try:
                    return (Path(m.source).stat().st_mtime_ns, m.filename.lower())
                except OSError:
                    return (0, m.filename.lower())
            return (m.filename.lower(),)

        reverse = sort_mode in (
            "Name (Z–A)",
            "Size (Largest)",
            "Modified (Newest)",
        )
        indexed_moves.sort(key=_sort_key, reverse=reverse)

        show_skipped = self.show_protected_checkbox.isChecked()
        skipped_entries = list(self.plan.skipped) if show_skipped else []

        total_rows = len(indexed_moves) + len(skipped_entries)
        p = self.current_palette()

        self.preview_table.blockSignals(True)
        self.preview_table.setRowCount(total_rows)

        row_idx = 0
        for move_index, move in indexed_moves:
            sf = file_lookup.get(move.source)
            ext = sf.extension if sf else (Path(move.filename).suffix.lower() or "No extension")
            size_text = format_size(sf.size) if sf else self.get_file_size(move.source)
            modified_text = sf.modified if sf else "—"

            checkbox_item = QTableWidgetItem()
            checkbox_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable
            )
            is_checked = move.source in self._preview_checked_sources
            checkbox_item.setCheckState(
                Qt.CheckState.Checked if is_checked else Qt.CheckState.Unchecked
            )
            checkbox_item.setData(Qt.ItemDataRole.UserRole, move_index)

            name_item = QTableWidgetItem(move.filename)
            name_item.setToolTip(f"Source: {move.source}")
            name_item.setData(Qt.ItemDataRole.UserRole, ext)

            cat_item = QTableWidgetItem(move.category)
            cat_item.setData(Qt.ItemDataRole.UserRole, move.source)
            size_item = QTableWidgetItem(size_text)
            mod_item = QTableWidgetItem(modified_text)

            dest_rel = f"{Path(move.destination).parent.name}\\{Path(move.destination).name}"
            dest_item = QTableWidgetItem(dest_rel)
            dest_item.setToolTip(f"Full destination:\n{move.destination}")

            why_text = getattr(move, "reason", "") or f"Extension {ext} -> {move.category}"
            why_item = QTableWidgetItem(why_text)
            why_item.setToolTip(why_text)

            status_item = QTableWidgetItem(move.status)
            status_item.setData(Qt.ItemDataRole.UserRole, "READY FOR REVIEW")

            self.preview_table.setItem(row_idx, 0, checkbox_item)
            self.preview_table.setItem(row_idx, 1, name_item)
            self.preview_table.setItem(row_idx, 2, cat_item)
            self.preview_table.setItem(row_idx, 3, size_item)
            self.preview_table.setItem(row_idx, 4, mod_item)
            self.preview_table.setItem(row_idx, 5, dest_item)
            self.preview_table.setItem(row_idx, 6, why_item)
            self.preview_table.setItem(row_idx, 7, status_item)
            row_idx += 1

        for skipped_msg in skipped_entries:
            filename, _, reason = skipped_msg.partition(": ")
            checkbox_item = QTableWidgetItem()
            checkbox_item.setFlags(Qt.ItemFlag.NoItemFlags)
            checkbox_item.setData(Qt.ItemDataRole.UserRole, None)

            name_item = QTableWidgetItem(filename)
            name_item.setToolTip(skipped_msg)
            name_item.setData(Qt.ItemDataRole.UserRole, Path(filename).suffix.lower() or "No extension")

            cat_item = QTableWidgetItem("Excluded")
            cat_item.setData(Qt.ItemDataRole.UserRole, None)
            size_item = QTableWidgetItem("—")
            mod_item = QTableWidgetItem("—")
            dest_item = QTableWidgetItem(reason or "Skipped")
            dest_item.setToolTip(skipped_msg)

            why_item = QTableWidgetItem(reason or "Skipped safely")
            why_item.setToolTip(skipped_msg)

            is_prot_row = "sensitive" in (reason or "").lower() or "protected" in (reason or "").lower()
            status_item = QTableWidgetItem("Protected" if is_prot_row else "Skipped")
            status_item.setData(
                Qt.ItemDataRole.UserRole,
                "PROTECTED" if is_prot_row else "SKIPPED",
            )

            self.preview_table.setItem(row_idx, 0, checkbox_item)
            self.preview_table.setItem(row_idx, 1, name_item)
            self.preview_table.setItem(row_idx, 2, cat_item)
            self.preview_table.setItem(row_idx, 3, size_item)
            self.preview_table.setItem(row_idx, 4, mod_item)
            self.preview_table.setItem(row_idx, 5, dest_item)
            self.preview_table.setItem(row_idx, 6, why_item)
            self.preview_table.setItem(row_idx, 7, status_item)
            row_idx += 1

        self.preview_table.blockSignals(False)

        self.select_all_checkbox.blockSignals(True)
        self.select_all_checkbox.setChecked(False)
        self.select_all_checkbox.blockSignals(False)

        folder_display = self.report.folder if self.report else "Selected folder"
        total_detected = self.report.total_files if self.report else self.plan.total_files
        self.preview_summary.setText(
            f"{folder_display}  •  {total_detected} total files  •  "
            f"{self.plan.total_files} ready to organise  •  {len(self.plan.skipped)} protected/skipped"
        )
        self.preview_status.setText(
            f"Preview ready. Check individual files or click Select all visible to approve movements."
        )
        self.protected_label.setText(
            f"Protected / skipped excluded: {len(self.plan.skipped)} file(s)."
        )

        self.filter_preview()
        self.update_selection_count()

    def _refresh_preview_badges(self):
        p = self.current_palette()
        for delegate in getattr(self, "_status_delegates", []):
            delegate.set_palette(p)
        self.preview_table.viewport().update()

    def _on_preview_status_filter_changed(self, text: str):
        if text in ("Protected / Sensitive", "Skipped") and not self.show_protected_checkbox.isChecked():
            self.show_protected_checkbox.setChecked(True)
            return
        self.filter_preview()

    def _clear_preview_filters(self):
        self.search_input.blockSignals(True)
        self.search_input.clear()
        self.search_input.blockSignals(False)
        for combo in (
            self.category_filter,
            self.type_filter,
            self.preview_min_size_combo,
            self.preview_max_size_combo,
            self.preview_date_combo,
            self.preview_status_combo,
        ):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self.preview_folder_input.blockSignals(True)
        self.preview_folder_input.clear()
        self.preview_folder_input.blockSignals(False)
        self.filter_preview()

    def _build_preview_search_criteria(self) -> SearchCriteria:
        min_map = {
            ">= 100 KB": 100 * 1024,
            ">= 1 MB": 1024 * 1024,
            ">= 10 MB": 10 * 1024 * 1024,
            ">= 100 MB": 100 * 1024 * 1024,
        }
        max_map = {
            "<= 1 MB": 1024 * 1024,
            "<= 10 MB": 10 * 1024 * 1024,
            "<= 100 MB": 100 * 1024 * 1024,
            "<= 500 MB": 500 * 1024 * 1024,
        }
        now = datetime.now()
        date_choice = self.preview_date_combo.currentText()
        mod_after = None
        mod_before = None
        if date_choice == "Last 24 hours":
            mod_after = now - timedelta(hours=24)
        elif date_choice == "Last 7 days":
            mod_after = now - timedelta(days=7)
        elif date_choice == "Last 30 days":
            mod_after = now - timedelta(days=30)
        elif date_choice == "Older than 30 days":
            mod_before = now - timedelta(days=30)

        status_choice = self.preview_status_combo.currentText()
        status_map = {
            "Ready for review": "ready",
            "Protected / Sensitive": "protected",
            "Skipped": "skipped",
        }

        ext_text = self.type_filter.currentText()
        if ext_text in ("All types", "No extension"):
            ext_text = ""

        return SearchCriteria(
            query=self.search_input.text(),
            extension=ext_text,
            category=self.category_filter.currentText(),
            min_size_bytes=min_map.get(self.preview_min_size_combo.currentText()),
            max_size_bytes=max_map.get(self.preview_max_size_combo.currentText()),
            modified_after=mod_after,
            modified_before=mod_before,
            folder_contains=self.preview_folder_input.text(),
            status_filter=status_map.get(status_choice, "all"),
        )

    def filter_preview(self, *args):
        if not self.plan:
            self.preview_table.setVisible(False)
            self.preview_empty_state.setVisible(True)
            return

        query = self.search_input.text().strip().lower()
        category = self.category_filter.currentText()
        file_type = self.type_filter.currentText()
        status_choice = self.preview_status_combo.currentText()
        folder_sub = self.preview_folder_input.text().strip().lower()
        use_index = bool(self._search_index.records)

        matched_paths: set[str] = set()
        matched_skipped_names: set[str] = set()
        if use_index:
            criteria = self._build_preview_search_criteria()
            results = self._search_index.search(criteria)
            matched_paths = {r.path.casefold() for r in results}
            matched_skipped_names = {r.filename_lower for r in results if r.is_skipped}

        visible_count = 0
        for row in range(self.preview_table.rowCount()):
            name_item = self.preview_table.item(row, 1)
            cat_item = self.preview_table.item(row, 2)
            filename = name_item.text() if name_item else ""
            file_category = cat_item.text() if cat_item else ""
            ext = str(name_item.data(Qt.ItemDataRole.UserRole) or "") if name_item else ""
            source_path = str(cat_item.data(Qt.ItemDataRole.UserRole) or "") if cat_item else ""

            if source_path and use_index:
                visible = source_path.casefold() in matched_paths
                if visible and file_type == "No extension":
                    visible = ext == "No extension"
            elif source_path:
                matches_search = not query or query in filename.lower()
                matches_category = category == "All categories" or file_category == category
                matches_type = file_type == "All types" or ext == file_type
                matches_folder = not folder_sub or folder_sub in source_path.lower()
                visible = matches_search and matches_category and matches_type and matches_folder
            else:
                # Skipped / Protected row
                if use_index:
                    visible = filename.lower() in matched_skipped_names
                    if status_choice == "Ready for review":
                        visible = False
                else:
                    visible = (not query or query in filename.lower()) and (
                        category == "All categories"
                    )

            self.preview_table.setRowHidden(row, not visible)
            if visible:
                visible_count += 1

        self.preview_table.setVisible(visible_count > 0)
        self.preview_empty_state.setVisible(visible_count == 0)
        if visible_count == 0:
            self.preview_empty_state.title_label.setText("No matching files")
            self.preview_empty_state.message_label.setText(
                "No files matched your active search, category, size, date, or folder filters."
            )

        self.update_selection_count()

    def _selected_or_checked_preview_sources(self) -> list[str]:
        sources: list[str] = []
        if self._preview_checked_sources:
            sources.extend(sorted(self._preview_checked_sources))
        else:
            row = self.preview_table.currentRow()
            if row >= 0:
                cat_item = self.preview_table.item(row, 2)
                src = cat_item.data(Qt.ItemDataRole.UserRole) if cat_item else None
                if isinstance(src, str) and src:
                    sources.append(src)
        return sources

    def _apply_category_override(self):
        if not self.report:
            return
        sources = self._selected_or_checked_preview_sources()
        if not sources:
            QMessageBox.information(
                self,
                "Select a file first",
                "Check or highlight one or more ready files before assigning a category override.",
            )
            return
        raw_target = self.override_category_combo.currentText()
        try:
            safe_cat = validate_target_category(raw_target)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid category", str(exc))
            return

        for src in sources:
            self._category_overrides[src] = safe_cat
        self._recompute_plan_from_scan()
        self.preview_status.setText(
            f"Category overridden to '{safe_cat}' for {len(sources)} file(s). Nothing moved yet."
        )

    def _clear_category_override(self):
        if not self.report:
            return
        sources = self._selected_or_checked_preview_sources()
        removed = 0
        for src in sources:
            if src in self._category_overrides:
                del self._category_overrides[src]
                removed += 1
        if removed:
            self._recompute_plan_from_scan()
            self.preview_status.setText(f"Cleared category override for {removed} file(s).")

    # ==================================================
    # FILE SELECTION & APPROVAL
    # ==================================================

    def _on_preview_item_changed(self, item: QTableWidgetItem):
        if item.column() == 0 and self.plan:
            move_idx = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(move_idx, int) and 0 <= move_idx < len(self.plan.moves):
                src = self.plan.moves[move_idx].source
                if item.checkState() == Qt.CheckState.Checked:
                    self._preview_checked_sources.add(src)
                else:
                    self._preview_checked_sources.discard(src)
        self.update_selection_count()

    def select_visible_files(self, checked: bool):
        if not self.plan:
            return
        self.preview_table.blockSignals(True)
        for row in range(self.preview_table.rowCount()):
            if self.preview_table.isRowHidden(row):
                continue
            item = self.preview_table.item(row, 0)
            if item is None:
                continue
            move_idx = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(move_idx, int):
                continue
            item.setCheckState(
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            )
            src = self.plan.moves[move_idx].source
            if checked:
                self._preview_checked_sources.add(src)
            else:
                self._preview_checked_sources.discard(src)
        self.preview_table.blockSignals(False)
        self.update_selection_count()

    def clear_preview_selection(self):
        self._preview_checked_sources.clear()
        self.preview_table.blockSignals(True)
        for row in range(self.preview_table.rowCount()):
            item = self.preview_table.item(row, 0)
            if item is not None and isinstance(
                item.data(Qt.ItemDataRole.UserRole), int
            ):
                item.setCheckState(Qt.CheckState.Unchecked)
        self.preview_table.blockSignals(False)
        self.select_all_checkbox.blockSignals(True)
        self.select_all_checkbox.setChecked(False)
        self.select_all_checkbox.blockSignals(False)
        self.update_selection_count()

    def update_selection_count(self, *args):
        if not self.plan:
            self.selection_count.setText("0 files selected")
            self.organize_button.setEnabled(False)
            self.organize_button.setText("Review && Organise")
            return

        selected = len(self.get_approved_moves())
        self.selection_count.setText(
            f"{selected} of {self.plan.total_files} files selected"
        )
        self.organize_button.setEnabled(selected > 0)
        self.organize_button.setText(
            f"Review && Organise ({selected})"
            if selected > 0
            else "Review && Organise"
        )
        if self.current_page == "Organise":
            self._refresh_organise_page()

    def get_approved_moves(self):
        """Return only PlannedMove entries explicitly checked by the user."""
        if not self.plan:
            return []

        approved = []
        seen_indices = set()
        for row in range(self.preview_table.rowCount()):
            item = self.preview_table.item(row, 0)
            if item is None or item.checkState() != Qt.CheckState.Checked:
                continue
            move_idx = item.data(Qt.ItemDataRole.UserRole)
            if (
                isinstance(move_idx, int)
                and 0 <= move_idx < len(self.plan.moves)
                and move_idx not in seen_indices
            ):
                seen_indices.add(move_idx)
                approved.append(self.plan.moves[move_idx])
        return approved

    def _count_hidden_selected(self) -> int:
        count = 0
        for row in range(self.preview_table.rowCount()):
            if not self.preview_table.isRowHidden(row):
                continue
            item = self.preview_table.item(row, 0)
            if (
                item is not None
                and isinstance(item.data(Qt.ItemDataRole.UserRole), int)
                and item.checkState() == Qt.CheckState.Checked
            ):
                count += 1
        return count

    def _set_busy(self, busy: bool):
        self.folder_select.setEnabled(not busy)
        self.scan_button.setEnabled(not busy)
        self.quick_scan_btn.setEnabled(not busy)
        self.refresh_preview_button.setEnabled(not busy)
        self.refresh_history_button.setEnabled(not busy)
        self.refresh_undo_button.setEnabled(not busy)
        if hasattr(self, "org_confirm_button"):
            self.org_confirm_button.setEnabled(not busy)
            self.org_back_button.setEnabled(not busy)
        if busy:
            self.organize_button.setEnabled(False)
            self.undo_session_button.setEnabled(False)
            self.undo_item_button.setEnabled(False)
        else:
            self.update_selection_count()
            self._update_item_action_buttons()

    def closeEvent(self, event):
        if (self._active_worker is not None and self._active_worker.isRunning()) or self._stage2_scan_running():
            if self._active_worker is not None and self._active_worker.isRunning() and getattr(
                self._active_worker, "_pass_cancel_check", False
            ):
                self._active_worker.request_cancel()
            if self._stage2_scan_running():
                self.cancel_stage2_scan()
            QMessageBox.information(
                self,
                "Operation in progress",
                "Please wait for the current file operation to finish before closing.",
            )
            event.ignore()
            return
        super().closeEvent(event)

    def organize_selected_files(self):
        """Show confirmation dialog (default Cancel/No) and run worker if confirmed."""
        if not self.report or not self.plan:
            return
        if self._active_worker is not None and self._active_worker.isRunning():
            return

        approved_moves = self.get_approved_moves()
        if not approved_moves:
            QMessageBox.information(
                self,
                "No files selected",
                "Select at least one file in File Preview before organising.",
            )
            return

        total_bytes = sum(self._safe_file_bytes(m.source) for m in approved_moves)
        cat_counts = Counter(m.category for m in approved_moves)
        cat_text = ", ".join(f"{cat}: {cnt}" for cat, cnt in sorted(cat_counts.items()))
        hidden_selected = self._count_hidden_selected()

        dialog = OrganiseConfirmationDialog(
            selected_count=len(approved_moves),
            total_size_text=format_size(total_bytes),
            destination_folder=self.report.folder,
            categories_text=cat_text,
            excluded_count=len(self.plan.skipped),
            hidden_selected_count=hidden_selected,
            palette=self.current_palette(),
            parent=self,
        )
        if dialog.exec() != OrganiseConfirmationDialog.DialogCode.Accepted:
            return

        self._set_busy(True)
        self.navigate("Organise")
        self.organise_stack.setCurrentIndex(2)
        self.org_progress_panel.start(
            "Organising approved files", len(approved_moves)
        )
        self.preview_status.setText(
            f"Organising 0 of {len(approved_moves)} file(s)..."
        )

        worker = _TaskWorker(
            self._run_organize_task,
            approved_moves=approved_moves,
            scan_id=self.current_scan_id,
            folder=self.report.folder,
            db_path=self._db_path,
            db_available=self.db_available,
        )
        self._active_worker = worker
        worker.progress.connect(self._on_organize_progress)
        worker.succeeded.connect(self._on_organize_succeeded)
        worker.failed.connect(self._on_organize_failed)
        worker.finished.connect(self._clear_active_worker)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    @staticmethod
    def _run_organize_task(
        approved_moves,
        *,
        scan_id: int | None,
        folder: str,
        db_path: Path | None,
        db_available: bool,
        progress_callback=None,
    ) -> dict:
        """Execute approved file moves and refresh scan/plan/search state off the UI thread."""
        result = execute_organization_plan(
            approved_moves,
            scan_id=scan_id,
            folder=folder,
            db_path=db_path,
            progress_callback=progress_callback,
        )

        refreshed_report = None
        refreshed_plan = None
        refreshed_index = None
        refresh_error: str | None = None
        try:
            refreshed_report = scan_folder(folder)
            try:
                active_rules = (
                    load_rules(enabled_only=True, db_path=db_path)
                    if db_available
                    else []
                )
            except Exception:
                active_rules = []
            refreshed_plan = create_organization_plan(
                refreshed_report,
                rules=active_rules,
                category_overrides={},
            )
            refreshed_index = SearchIndex.from_scan(refreshed_report, refreshed_plan)
        except Exception as error:
            refresh_error = str(error)

        return {
            "result": result,
            "report": refreshed_report,
            "plan": refreshed_plan,
            "search_index": refreshed_index,
            "refresh_error": refresh_error,
        }

    def _clear_active_worker(self):
        self._active_worker = None
        if hasattr(self, "cancel_scan_button"):
            self.cancel_scan_button.setVisible(False)
            self.cancel_scan_button.setEnabled(True)
        self.undo_progress_panel.setVisible(False)
        self._set_busy(False)

    def _on_organize_progress(self, current: int, total: int, filename: str):
        self.org_progress_panel.update_progress(current, total, filename)
        self.preview_status.setText(f"Organising {current} of {total}: {filename}")

    def _on_organize_succeeded(self, payload):
        if isinstance(payload, dict):
            result = payload["result"]
            refreshed_report = payload.get("report")
            refreshed_plan = payload.get("plan")
            refreshed_index = payload.get("search_index")
            refresh_error = payload.get("refresh_error")
        else:
            result = payload
            refreshed_report = None
            refreshed_plan = None
            refreshed_index = None
            refresh_error = None

        self._last_org_result = result
        self._preview_checked_sources.clear()

        if refreshed_report is not None and refreshed_plan is not None:
            self.report = refreshed_report
            self._category_overrides.clear()
            self.plan = refreshed_plan
            self._search_index = (
                refreshed_index
                if refreshed_index is not None
                else SearchIndex.from_scan(refreshed_report, refreshed_plan)
            )
            self.update_dashboard()
            self.refresh_preview()
        else:
            for row in range(self.preview_table.rowCount()):
                chk = self.preview_table.item(row, 0)
                if chk is not None and chk.checkState() == Qt.CheckState.Checked:
                    chk.setCheckState(Qt.CheckState.Unchecked)

        self.refresh_history()

        self.org_done_title.setText(
            f"Organisation {self.format_status_label(result.status)}"
        )
        self.org_done_details.setText(result.details)
        self.org_done_breakdown.setText(
            f"Successfully moved: {result.successful_files}   •   "
            f"Failed: {result.failed_files}   •   "
            f"Skipped / protected: {result.skipped_files}   •   "
            f"Recovery required: {len(self.ambiguous_items)}"
        )
        self.organise_stack.setCurrentIndex(3)

        status_text = result.details
        if refresh_error:
            status_text = f"{result.details} (Refresh warning: {refresh_error})"
        self.status_label.setText(status_text)
        self.preview_status.setText(status_text)

        summary_msg = (
            f"Organisation finished ({self.format_status_label(result.status)}).\n\n"
            f"Moved: {result.successful_files}\n"
            f"Failed: {result.failed_files}\n"
            f"Skipped / protected: {result.skipped_files}"
        )
        if result.failed_files > 0 or result.status == "FAILED":
            QMessageBox.warning(self, "Organisation complete", summary_msg)
        else:
            QMessageBox.information(self, "Organisation complete", summary_msg)

    def _on_organize_failed(self, error_message: str):
        self.organise_stack.setCurrentIndex(1)
        QMessageBox.critical(self, "Organisation failed", error_message)
        self.preview_status.setText("Organisation failed.")
        self.refresh_history()

    # ==================================================
    # ACTIVITY HISTORY, ORGANISATION & UNDO
    # ==================================================

    def refresh_history(self):
        """Load persisted scan, event, and transaction history from SQLite."""
        try:
            if not self.db_available:
                initialize_database(self._db_path)
                self.db_available = True

            summary = get_history_summary(db_path=self._db_path)
            self.history_scans = get_recent_scans(limit=50, db_path=self._db_path)
            self.history_events = get_recent_events(limit=100, db_path=self._db_path)
            self.history_transactions = get_recent_transactions(limit=50, db_path=self._db_path)
            self.ambiguous_items = get_ambiguous_transaction_items(db_path=self._db_path)
        except DatabaseError:
            self.db_available = False
            summary = {
                "total_scans": 0,
                "successful_scans": 0,
                "failed_scans": 0,
                "total_files_scanned": 0,
            }
            self.history_scans = []
            self.history_events = []
            self.history_transactions = []
            self.ambiguous_items = []

        self.history_total_scans_card.value_label.setText(str(summary["total_scans"]))
        self.history_success_scans_card.value_label.setText(
            str(summary["successful_scans"])
        )
        self.history_failed_scans_card.value_label.setText(str(summary["failed_scans"]))
        self.history_total_files_card.value_label.setText(
            str(summary["total_files_scanned"])
        )

        self._update_recovery_banner()

        has_activity = bool(self.history_scans or self.history_events)
        self.history_empty_state.setVisible(not has_activity)
        self.history_content.setVisible(has_activity)

        has_txs = bool(self.history_transactions)
        self.undo_empty_state.setVisible(not has_txs)
        self.undo_content.setVisible(has_txs)

        self._populate_history_scans_table()
        self._populate_history_events_table()
        self._populate_history_transactions_table()
        self._populate_dashboard_recent_activity()
        self._apply_history_theme_colors()
        self._update_resume_button()

        if self.report is None:
            self._sync_dashboard_last_scan_from_db()

        if has_activity or has_txs:
            self.filter_history()
        elif not self.db_available:
            self.history_status_label.setText("History database is unavailable.")
            self.undo_status_label.setText("History database is unavailable.")
        else:
            self.history_status_label.setText("No scans or activity recorded yet.")
            self.undo_status_label.setText("No organisation sessions recorded yet.")

    def _update_recovery_banner(self):
        ambiguous_count = len(self.ambiguous_items)
        if ambiguous_count > 0:
            msg = (
                f"Recovery attention needed: {ambiguous_count} ambiguous file "
                "operation(s) detected after an interrupted session. "
                "Review and resolve them explicitly in Organisation & Undo."
            )
            self.recovery_banner_label.setText(msg)
            self.recovery_banner.setVisible(True)
            self.undo_recovery_banner_label.setText(msg)
            self.undo_recovery_banner.setVisible(True)
        elif self.recovery_summaries:
            msg = (
                f"Startup recovery reconciled {len(self.recovery_summaries)} "
                "interrupted operation(s) automatically."
            )
            self.recovery_banner_label.setText(msg)
            self.recovery_banner.setVisible(True)
            self.undo_recovery_banner_label.setText(msg)
            self.undo_recovery_banner.setVisible(True)
        else:
            self.recovery_banner.setVisible(False)
            self.undo_recovery_banner.setVisible(False)

    def _focus_recovery_tab(self):
        self.navigate("Organisation & Undo")
        for row in range(self.history_transactions_table.rowCount()):
            status_item = self.history_transactions_table.item(row, 7)
            if (
                status_item
                and str(status_item.data(Qt.ItemDataRole.UserRole) or "").upper()
                == "NEEDS_RECOVERY"
            ):
                self.history_transactions_table.selectRow(row)
                break

    def _populate_history_scans_table(self):
        p = self.current_palette()
        self.history_scans_table.setRowCount(len(self.history_scans))

        for row, scan in enumerate(self.history_scans):
            scan_id_item = QTableWidgetItem(f"#{scan['id']}")
            scan_id_item.setData(Qt.ItemDataRole.UserRole, scan["id"])

            time_item = QTableWidgetItem(self.format_timestamp(scan["scanned_at"]))
            time_item.setToolTip(f"UTC: {scan['scanned_at']}")

            folder_item = QTableWidgetItem(scan["folder"])
            folder_item.setToolTip(scan["folder"])

            files_item = QTableWidgetItem(str(scan["total_files"]))
            ready_item = QTableWidgetItem(str(scan["ready_files"]))
            skipped_item = QTableWidgetItem(str(scan["skipped_files"]))

            raw_status = str(scan["status"])
            status_item = QTableWidgetItem(self.format_status_label(raw_status))
            status_item.setData(Qt.ItemDataRole.UserRole, raw_status)

            self.history_scans_table.setItem(row, 0, scan_id_item)
            self.history_scans_table.setItem(row, 1, time_item)
            self.history_scans_table.setItem(row, 2, folder_item)
            self.history_scans_table.setItem(row, 3, files_item)
            self.history_scans_table.setItem(row, 4, ready_item)
            self.history_scans_table.setItem(row, 5, skipped_item)
            self.history_scans_table.setItem(row, 6, status_item)

    def _populate_history_events_table(self):
        self.history_events_table.setRowCount(len(self.history_events))

        for row, event in enumerate(self.history_events):
            time_item = QTableWidgetItem(self.format_timestamp(event["created_at"]))
            time_item.setToolTip(f"UTC: {event['created_at']}")

            event_item = QTableWidgetItem(event["event_type"])
            event_item.setData(Qt.ItemDataRole.UserRole, event.get("scan_id"))

            source_text = event.get("source") or "—"
            source_item = QTableWidgetItem(source_text)
            if event.get("destination"):
                source_item.setToolTip(
                    f"Source: {source_text}\nDestination: {event['destination']}"
                )
            elif event.get("source"):
                source_item.setToolTip(source_text)

            raw_status = str(event["status"])
            status_item = QTableWidgetItem(self.format_status_label(raw_status))
            status_item.setData(Qt.ItemDataRole.UserRole, raw_status)

            details_text = event.get("details") or "—"
            details_item = QTableWidgetItem(details_text)
            details_item.setToolTip(details_text)

            self.history_events_table.setItem(row, 0, time_item)
            self.history_events_table.setItem(row, 1, event_item)
            self.history_events_table.setItem(row, 2, source_item)
            self.history_events_table.setItem(row, 3, status_item)
            self.history_events_table.setItem(row, 4, details_item)

    def _populate_history_transactions_table(self):
        prev_tx_id = self._selected_transaction_id()
        self.history_transactions_table.blockSignals(True)
        self.history_transactions_table.setRowCount(len(self.history_transactions))

        selected_row = -1
        for row, tx in enumerate(self.history_transactions):
            tx_id = tx["id"]
            if prev_tx_id is not None and tx_id == prev_tx_id:
                selected_row = row

            id_item = QTableWidgetItem(f"#{tx_id}")
            id_item.setData(Qt.ItemDataRole.UserRole, tx_id)

            time_item = QTableWidgetItem(self.format_timestamp(tx["created_at"]))
            time_item.setToolTip(f"UTC: {tx['created_at']}")

            op_item = QTableWidgetItem(tx["operation_type"])
            op_item.setData(Qt.ItemDataRole.UserRole, tx["operation_type"])

            folder_text = tx.get("folder") or "—"
            folder_item = QTableWidgetItem(folder_text)
            folder_item.setToolTip(folder_text)

            total_item = QTableWidgetItem(str(tx["total_files"]))
            ok_item = QTableWidgetItem(str(tx["successful_files"]))
            fail_item = QTableWidgetItem(str(tx["failed_files"]))

            raw_status = str(tx["status"])
            status_item = QTableWidgetItem(self.format_status_label(raw_status))
            status_item.setData(Qt.ItemDataRole.UserRole, raw_status)
            if tx.get("details"):
                status_item.setToolTip(tx["details"])

            undo_text = self._undo_availability_label(tx)
            undo_item = QTableWidgetItem(undo_text)

            self.history_transactions_table.setItem(row, 0, id_item)
            self.history_transactions_table.setItem(row, 1, time_item)
            self.history_transactions_table.setItem(row, 2, op_item)
            self.history_transactions_table.setItem(row, 3, folder_item)
            self.history_transactions_table.setItem(row, 4, total_item)
            self.history_transactions_table.setItem(row, 5, ok_item)
            self.history_transactions_table.setItem(row, 6, fail_item)
            self.history_transactions_table.setItem(row, 7, status_item)
            self.history_transactions_table.setItem(row, 8, undo_item)

        self.history_transactions_table.blockSignals(False)

        if selected_row >= 0:
            self.history_transactions_table.selectRow(selected_row)
        elif self.history_transactions:
            self.history_transactions_table.selectRow(0)
        else:
            self.selected_tx_items = []
            self.history_tx_items_table.setRowCount(0)
            self.undo_session_button.setEnabled(False)
            self._update_item_action_buttons()

        self._on_transaction_selected()

    def _selected_transaction_id(self) -> int | None:
        rows = self.history_transactions_table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.history_transactions_table.item(rows[0].row(), 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _on_transaction_selected(self, *args):
        tx_id = self._selected_transaction_id()
        if tx_id is None:
            self.selected_tx_items = []
            self.history_tx_items_table.setRowCount(0)
            self.undo_session_button.setEnabled(False)
            self._update_item_action_buttons()
            return

        try:
            self.selected_tx_items = get_transaction_items(tx_id, db_path=self._db_path)
        except DatabaseError:
            self.selected_tx_items = []

        tx_row = next(
            (tx for tx in self.history_transactions if tx["id"] == tx_id), None
        )
        can_undo_session = bool(
            tx_row
            and tx_row["operation_type"] == "ORGANIZE"
            and any(it["status"].upper() == "MOVED" for it in self.selected_tx_items)
        )
        self.undo_session_button.setEnabled(can_undo_session)

        self.history_tx_items_table.setRowCount(len(self.selected_tx_items))
        for row, tx_item in enumerate(self.selected_tx_items):
            item_id = tx_item["id"]
            id_cell = QTableWidgetItem(f"#{item_id}")
            id_cell.setData(Qt.ItemDataRole.UserRole, item_id)

            src_path = Path(tx_item["source_path"])
            dst_path = Path(tx_item["destination_path"])

            name_cell = QTableWidgetItem(src_path.name)
            src_cell = QTableWidgetItem(str(src_path))
            src_cell.setToolTip(str(src_path))
            dst_cell = QTableWidgetItem(str(dst_path))
            dst_cell.setToolTip(str(dst_path))

            raw_status = str(tx_item["status"])
            status_cell = QTableWidgetItem(self.format_status_label(raw_status))
            status_cell.setData(Qt.ItemDataRole.UserRole, raw_status)

            note_text = tx_item.get("error_message") or "—"
            note_cell = QTableWidgetItem(note_text)
            note_cell.setToolTip(note_text)

            self.history_tx_items_table.setItem(row, 0, id_cell)
            self.history_tx_items_table.setItem(row, 1, name_cell)
            self.history_tx_items_table.setItem(row, 2, src_cell)
            self.history_tx_items_table.setItem(row, 3, dst_cell)
            self.history_tx_items_table.setItem(row, 4, status_cell)
            self.history_tx_items_table.setItem(row, 5, note_cell)

        self._update_item_action_buttons()

    def _selected_tx_item(self) -> dict | None:
        rows = self.history_tx_items_table.selectionModel().selectedRows()
        if not rows:
            return None
        row = rows[0].row()
        if 0 <= row < len(self.selected_tx_items):
            return self.selected_tx_items[row]
        return None

    def _update_item_action_buttons(self, *args):
        selected = self._selected_tx_item()
        tx_id = self._selected_transaction_id()
        tx_row = next(
            (tx for tx in self.history_transactions if tx["id"] == tx_id), None
        )
        is_organize_tx = bool(tx_row and tx_row["operation_type"] == "ORGANIZE")

        can_undo_item = bool(
            selected and is_organize_tx and selected["status"].upper() == "MOVED"
        )
        is_ambiguous = bool(
            selected and selected["status"].upper() == "AMBIGUOUS"
        )

        self.undo_item_button.setEnabled(can_undo_item)
        self.resolve_keep_source_button.setVisible(is_ambiguous)
        self.resolve_keep_dest_button.setVisible(is_ambiguous)
        self.resolve_dismiss_button.setVisible(is_ambiguous)

    def undo_selected_file(self):
        """Undo a single moved file after explicit user confirmation."""
        selected = self._selected_tx_item()
        if not selected or selected["status"].upper() != "MOVED":
            return

        filename = Path(selected["source_path"]).name
        reply = QMessageBox.question(
            self,
            "Confirm file undo",
            f"Restore '{filename}' back to:\n{selected['source_path']}\n\n"
            "Existing files at the original path will never be overwritten.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            result = undo_item(selected["id"], db_path=self._db_path)
            self._post_undo_refresh(result)
        except Exception as error:
            QMessageBox.critical(self, "Undo failed", str(error))
            self.refresh_history()

    def undo_selected_session(self):
        """Undo all remaining moved files in the selected organisation session."""
        if self._active_worker is not None and self._active_worker.isRunning():
            return
        tx_id = self._selected_transaction_id()
        if tx_id is None:
            return

        moved_count = sum(
            1 for it in self.selected_tx_items if it["status"].upper() == "MOVED"
        )
        if moved_count == 0:
            return

        reply = QMessageBox.question(
            self,
            "Confirm full-session undo",
            f"Restore {moved_count} moved file(s) from session #{tx_id} "
            "back to their original locations?\n\n"
            "Existing files at original locations will never be overwritten.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._set_busy(True)
        self.undo_progress_panel.setVisible(True)
        self.undo_progress_panel.start(
            f"Restoring session #{tx_id}", moved_count
        )
        self.undo_status_label.setText(f"Restoring 0 of {moved_count} file(s)...")

        worker = _TaskWorker(undo_transaction, tx_id, db_path=self._db_path)
        self._active_worker = worker
        worker.progress.connect(self._on_undo_progress)
        worker.succeeded.connect(self._post_undo_refresh)
        worker.failed.connect(self._on_undo_failed)
        worker.finished.connect(self._clear_active_worker)
        worker.start()

    def _on_undo_progress(self, current: int, total: int, filename: str):
        self.undo_progress_panel.update_progress(current, total, filename)
        self.undo_status_label.setText(f"Restoring {current} of {total}: {filename}")

    def _on_undo_failed(self, error_message: str):
        QMessageBox.critical(self, "Session undo failed", error_message)
        self.refresh_history()

    def _post_undo_refresh(self, result):
        if self.report is not None:
            try:
                self.report = scan_folder(self.report.folder)
                self._recompute_plan_from_scan()
            except OSError:
                pass

        self.refresh_history()
        self.history_status_label.setText(result.details)
        self.undo_status_label.setText(result.details)

        if result.failed_files > 0 or result.status == "FAILED":
            QMessageBox.warning(self, "Undo result", result.details)
        else:
            QMessageBox.information(self, "Undo complete", result.details)

    def resolve_selected_ambiguous(self, resolution: str):
        selected = self._selected_tx_item()
        if not selected or selected["status"].upper() != "AMBIGUOUS":
            return

        try:
            outcome = resolve_ambiguous_item(selected["id"], resolution, db_path=self._db_path)
            self.recovery_summaries = []
            self.refresh_history()
            QMessageBox.information(self, "Recovery updated", outcome["note"])
        except Exception as error:
            QMessageBox.critical(self, "Resolution failed", str(error))
            self.refresh_history()

    def filter_history(self, *args):
        if (
            not self.history_scans
            and not self.history_events
            and not self.history_transactions
        ):
            return

        query = self.history_search_input.text().strip().lower()
        event_filter = self.history_event_filter.currentText()
        status_filter = self.history_status_filter.currentText()

        matching_scan_ids = None
        if event_filter != "All events":
            matching_scan_ids = {
                event["scan_id"]
                for event in self.history_events
                if event["event_type"] == event_filter
                and event.get("scan_id") is not None
            }

        visible_scans = 0
        for row in range(self.history_scans_table.rowCount()):
            scan_id = self.history_scans_table.item(row, 0).data(
                Qt.ItemDataRole.UserRole
            )
            time_text = self.history_scans_table.item(row, 1).text()
            folder_text = self.history_scans_table.item(row, 2).text()
            status_item = self.history_scans_table.item(row, 6)
            raw_status = str(status_item.data(Qt.ItemDataRole.UserRole) or "")

            searchable = " ".join([
                f"#{scan_id}",
                time_text,
                folder_text,
                self.format_status_label(raw_status),
                raw_status,
            ]).lower()

            matches_query = not query or query in searchable
            matches_status = self._status_matches(raw_status, status_filter)
            matches_event = matching_scan_ids is None or scan_id in matching_scan_ids

            is_visible = matches_query and matches_status and matches_event
            self.history_scans_table.setRowHidden(row, not is_visible)
            if is_visible:
                visible_scans += 1

        visible_events = 0
        for row in range(self.history_events_table.rowCount()):
            time_text = self.history_events_table.item(row, 0).text()
            event_type = self.history_events_table.item(row, 1).text()
            source_text = self.history_events_table.item(row, 2).text()
            status_item = self.history_events_table.item(row, 3)
            raw_status = str(status_item.data(Qt.ItemDataRole.UserRole) or "")
            details_text = self.history_events_table.item(row, 4).text()

            searchable = " ".join([
                time_text,
                event_type,
                source_text,
                self.format_status_label(raw_status),
                raw_status,
                details_text,
            ]).lower()

            matches_query = not query or query in searchable
            matches_event = event_filter == "All events" or event_type == event_filter
            matches_status = self._status_matches(raw_status, status_filter)

            is_visible = matches_query and matches_event and matches_status
            self.history_events_table.setRowHidden(row, not is_visible)
            if is_visible:
                visible_events += 1

        visible_txs = 0
        for row in range(self.history_transactions_table.rowCount()):
            tx_id = self.history_transactions_table.item(row, 0).text()
            time_text = self.history_transactions_table.item(row, 1).text()
            op_text = self.history_transactions_table.item(row, 2).text()
            folder_text = self.history_transactions_table.item(row, 3).text()
            status_item = self.history_transactions_table.item(row, 7)
            raw_status = str(status_item.data(Qt.ItemDataRole.UserRole) or "")

            searchable = " ".join([
                tx_id,
                time_text,
                op_text,
                folder_text,
                self.format_status_label(raw_status),
                raw_status,
            ]).lower()

            matches_query = not query or query in searchable
            matches_status = self._status_matches(raw_status, status_filter)
            is_visible = matches_query and matches_status
            self.history_transactions_table.setRowHidden(row, not is_visible)
            if is_visible:
                visible_txs += 1

        self.history_status_label.setText(
            f"Showing {visible_scans} of {self.history_scans_table.rowCount()} scans • "
            f"{visible_events} of {self.history_events_table.rowCount()} events."
        )
        self.undo_status_label.setText(
            f"Showing {visible_txs} of {self.history_transactions_table.rowCount()} organisation sessions."
        )

    def _apply_history_theme_colors(self):
        p = self.current_palette()
        for delegate in getattr(self, "_status_delegates", []):
            delegate.set_palette(p)
        for table in (
            self.history_scans_table,
            self.history_events_table,
            self.history_transactions_table,
            self.history_tx_items_table,
        ):
            table.viewport().update()

    # ==================================================
    # UTILITIES
    # ==================================================

    @staticmethod
    def _undo_availability_label(tx: dict) -> str:
        op = (tx.get("operation_type") or "").upper()
        status = (tx.get("status") or "").upper()
        if op != "ORGANIZE":
            return "—"
        if status == "UNDONE":
            return "Already undone"
        if status in ("COMPLETED", "PARTIAL", "PARTIALLY_UNDONE") and tx.get("successful_files", 0) > 0:
            return "Available"
        if status == "NEEDS_RECOVERY":
            return "Resolve recovery first"
        return "Unavailable"

    @staticmethod
    def _friendly_event_name(event_type: str) -> str:
        labels = {
            "SCAN_COMPLETED": "Folder scan completed",
            "SCAN_FAILED": "Folder scan failed",
            "PLAN_GENERATED": "Organisation plan generated",
            "ORGANIZATION_STARTED": "Organisation started",
            "ORGANIZATION_COMPLETED": "Organisation completed",
            "ORGANIZATION_FAILED": "Organisation failed",
            "UNDO_COMPLETED": "Undo completed",
        }
        return labels.get(event_type, event_type.replace("_", " ").title())

    @staticmethod
    def _status_matches(raw_status: str, selected_filter: str) -> bool:
        if selected_filter == "All statuses":
            return True
        normalized = (raw_status or "").strip().upper()
        if selected_filter == "Completed":
            return normalized in ("COMPLETED", "SUCCESS", "MOVED")
        if selected_filter == "Failed":
            return normalized in ("FAILED", "UNDO_FAILED")
        if selected_filter == "Undone":
            return normalized in ("UNDONE", "PARTIALLY_UNDONE")
        if selected_filter == "Needs recovery":
            return normalized in ("NEEDS_RECOVERY", "AMBIGUOUS", "IN_PROGRESS")
        return normalized == selected_filter.strip().upper()

    @staticmethod
    def format_status_label(status: str) -> str:
        normalized = (status or "").strip().upper()
        if normalized in ("COMPLETED", "SUCCESS"):
            return "Completed"
        if normalized == "FAILED":
            return "Failed"
        return (status or "Unknown").replace("_", " ").title()

    @staticmethod
    def format_timestamp(iso_timestamp: str) -> str:
        if not iso_timestamp:
            return "—"
        try:
            parsed = datetime.fromisoformat(
                iso_timestamp.replace("Z", "+00:00")
            )
            return parsed.astimezone().strftime("%d %b %Y, %I:%M:%S %p")
        except ValueError:
            return iso_timestamp

    @staticmethod
    def _safe_file_bytes(file_path: str) -> int:
        try:
            return Path(file_path).stat().st_size
        except OSError:
            return 0

    @staticmethod
    def get_file_size(file_path: str) -> str:
        try:
            return format_size(Path(file_path).stat().st_size)
        except OSError:
            return "Unavailable"
