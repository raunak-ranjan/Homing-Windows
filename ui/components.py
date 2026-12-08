"""Reusable Fluent-inspired UI components for Homing 0.6.0."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from ui.icons import make_icon
from ui.theme import CATEGORY_COLORS, ThemePalette


STANDARD_CATEGORIES = [
    "Documents",
    "Images",
    "Videos",
    "Audio",
    "Archives",
    "Installers",
    "Others",
]


class SectionHeader(QWidget):
    """Consistent page/section heading with subtitle and optional right actions."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(4)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("heading")
        text_col.addWidget(self.title_label)

        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName("muted")
        self.subtitle_label.setWordWrap(True)
        if not subtitle:
            self.subtitle_label.setVisible(False)
        text_col.addWidget(self.subtitle_label)

        root.addLayout(text_col, 1)

        self.actions_layout = QHBoxLayout()
        self.actions_layout.setContentsMargins(0, 0, 0, 0)
        self.actions_layout.setSpacing(8)
        root.addLayout(self.actions_layout)


class MetricCard(QFrame):
    """Dashboard and history metric card with icon, label, value, and supporting hint."""

    def __init__(
        self,
        title: str,
        value: str = "—",
        description: str = "",
        icon_name: str = "files",
        accent_role: str = "accent",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("metric_card")
        self._icon_name = icon_name
        self._accent_role = accent_role

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("card_title")

        self.icon_badge = QLabel()
        self.icon_badge.setFixedSize(28, 28)
        self.icon_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        top_row.addWidget(self.title_label, 1)
        top_row.addWidget(self.icon_badge)
        layout.addLayout(top_row)

        self.value_label = QLabel(value)
        self.value_label.setObjectName("card_value")
        layout.addWidget(self.value_label)

        self.description_label = QLabel(description)
        self.description_label.setObjectName("muted_small")
        self.description_label.setWordWrap(True)
        if not description:
            self.description_label.setVisible(False)
        layout.addWidget(self.description_label)

    def apply_palette(self, p: ThemePalette) -> None:
        role_map = {
            "accent": (p.accent, p.accent_soft),
            "success": (p.success, p.success_soft),
            "warning": (p.warning, p.warning_soft),
            "error": (p.error, p.error_soft),
            "muted": (p.muted, p.hover),
        }
        fg, bg = role_map.get(self._accent_role, (p.accent, p.accent_soft))
        icon = make_icon(self._icon_name, fg, size=15)
        self.icon_badge.setPixmap(icon.pixmap(QSize(15, 15)))
        self.icon_badge.setStyleSheet(
            f"background-color: {bg}; border-radius: 7px;"
        )


def status_colors(raw_status: str, p: ThemePalette) -> tuple[str, str]:
    """Return (foreground, background) hex colours for a given status string."""
    normalized = (raw_status or "").strip().upper()
    if normalized in ("COMPLETED", "SUCCESS", "MOVED", "UNDONE"):
        return p.success, p.success_soft
    if normalized in ("FAILED", "UNDO_FAILED", "ERROR"):
        return p.error, p.error_soft
    if normalized in (
        "PARTIAL",
        "PARTIALLY_UNDONE",
        "NEEDS_RECOVERY",
        "AMBIGUOUS",
        "IN_PROGRESS",
        "SKIPPED",
        "PROTECTED",
    ):
        return p.warning, p.warning_soft
    if normalized in ("READY", "READY FOR REVIEW"):
        return p.accent, p.accent_soft
    return p.muted, p.hover


class StatusBadge(QLabel):
    """Rounded semantic pill label for table cells and activity items."""

    def __init__(
        self,
        text: str,
        raw_status: str,
        palette: ThemePalette,
        parent: QWidget | None = None,
    ):
        super().__init__(text, parent)
        self._raw_status = raw_status
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMargin(0)
        self.apply_palette(palette)

    def apply_palette(self, p: ThemePalette) -> None:
        fg, bg = status_colors(self._raw_status, p)
        self.setStyleSheet(
            f"color: {fg}; background-color: {bg}; "
            "border-radius: 6px; padding: 3px 9px; "
            "font-size: 11px; font-weight: 600;"
        )


class StatusBadgeDelegate(QStyledItemDelegate):
    """Paint crisp rounded status pill badges inside QTableWidget cells without child widgets."""

    def __init__(self, palette: ThemePalette, parent: QWidget | None = None):
        super().__init__(parent)
        self._palette = palette

    def set_palette(self, palette: ThemePalette) -> None:
        self._palette = palette

    def _badge_font(self, base_font: QFont) -> QFont:
        font = QFont(base_font)
        font.setPointSize(9)
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def sizeHint(self, option, index) -> QSize:
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        metrics = QFontMetrics(self._badge_font(option.font))
        return QSize(metrics.horizontalAdvance(text) + 32, 32)

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Let standard row background / selection highlight paint cleanly underneath
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect, QColor(self._palette.selected))

        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        raw_status = str(index.data(Qt.ItemDataRole.UserRole) or text)
        fg, bg = status_colors(raw_status, self._palette)

        badge_font = self._badge_font(option.font)
        painter.setFont(badge_font)
        metrics = QFontMetrics(badge_font)
        pill_w = min(option.rect.width() - 10, metrics.horizontalAdvance(text) + 20)
        pill_h = 22
        x = option.rect.x() + max(5, (option.rect.width() - pill_w) // 2)
        y = option.rect.y() + (option.rect.height() - pill_h) // 2
        pill_rect = QRectF(x, y, pill_w, pill_h)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(pill_rect, 6, 6)

        painter.setPen(QColor(fg))
        painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()


class StackedBarWidget(QWidget):
    """Horizontal proportional stacked bar rendered smoothly via QPainter."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedHeight(14)
        self._segments: list[tuple[str, int, str]] = []
        self._track_color = "#E5E9F0"

    def set_data(
        self,
        segments: list[tuple[str, int, str]],
        track_color: str,
    ) -> None:
        self._segments = [(name, val, col) for name, val, col in segments if val > 0]
        self._track_color = track_color
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(0, 0, self.width(), self.height())
        clip = QPainterPath()
        clip.addRoundedRect(rect, 6, 6)
        painter.setClipPath(clip)

        painter.fillRect(rect, QColor(self._track_color))

        total = sum(val for _, val, _ in self._segments)
        if total <= 0:
            painter.end()
            return

        x = 0.0
        w = float(self.width())
        for idx, (_, val, color) in enumerate(self._segments):
            seg_w = (val / total) * w
            if idx == len(self._segments) - 1:
                seg_w = w - x
            if seg_w > 0.5:
                painter.fillRect(QRectF(x, 0, seg_w, self.height()), QColor(color))
            x += seg_w

        painter.end()


class CategoryDistributionWidget(QFrame):
    """Dashboard storage/category distribution card with bar chart and legend."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("card")
        self._counts: dict[str, int] = {}
        self._palette: ThemePalette | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("Storage distribution")
        title.setObjectName("section_heading")
        self.total_label = QLabel("No scan data yet")
        self.total_label.setObjectName("muted_small")
        header.addWidget(title)
        header.addStretch()
        header.addWidget(self.total_label)
        layout.addLayout(header)

        self.bar = StackedBarWidget()
        layout.addWidget(self.bar)

        self.legend_container = QWidget()
        self.legend_grid = QGridLayout(self.legend_container)
        self.legend_grid.setContentsMargins(0, 4, 0, 0)
        self.legend_grid.setHorizontalSpacing(16)
        self.legend_grid.setVerticalSpacing(8)
        layout.addWidget(self.legend_container)

        self.empty_label = QLabel(
            "Scan a folder to inspect file distribution across Documents, "
            "Images, Videos, Audio, Archives, Installers, and Others."
        )
        self.empty_label.setObjectName("muted")
        self.empty_label.setWordWrap(True)
        layout.addWidget(self.empty_label)
        layout.addStretch()

        self.set_categories({})

    def apply_palette(self, p: ThemePalette) -> None:
        self._palette = p
        self.set_categories(self._counts)

    def set_categories(self, categories: dict[str, int]) -> None:
        self._counts = dict(categories or {})
        total = sum(self._counts.values())

        while self.legend_grid.count():
            item = self.legend_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        track_color = self._palette.hover if self._palette else "#E5E9F0"

        if total <= 0:
            self.total_label.setText("No scan data yet")
            self.bar.set_data([], track_color)
            self.legend_container.setVisible(False)
            self.empty_label.setVisible(True)
            return

        self.empty_label.setVisible(False)
        self.legend_container.setVisible(True)
        self.total_label.setText(f"{total} files categorised")

        ordered_names = list(STANDARD_CATEGORIES)
        for extra in sorted(self._counts):
            if extra not in ordered_names:
                ordered_names.append(extra)

        segments = [
            (name, self._counts.get(name, 0), CATEGORY_COLORS.get(name, "#94A3B8"))
            for name in ordered_names
        ]
        self.bar.set_data(segments, track_color)

        for idx, (name, count, color) in enumerate(segments):
            row_widget = QWidget()
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)

            dot = QLabel()
            dot.setFixedSize(10, 10)
            dot.setStyleSheet(
                f"background-color: {color}; border-radius: 5px;"
            )

            name_lbl = QLabel(name)
            pct = (count / total * 100.0) if total else 0.0
            val_lbl = QLabel(f"{count} ({pct:.0f}%)")
            val_lbl.setObjectName("muted_small")

            row_layout.addWidget(dot)
            row_layout.addWidget(name_lbl)
            row_layout.addStretch()
            row_layout.addWidget(val_lbl)

            self.legend_grid.addWidget(row_widget, idx // 2, idx % 2)


class EmptyStateWidget(QFrame):
    """Calm centered empty-state card with icon, explanation, and optional CTA."""

    def __init__(
        self,
        title: str,
        message: str,
        icon_name: str = "files",
        action_text: str | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("card")
        self._icon_name = icon_name

        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 32, 32, 32)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.icon_label = QLabel()
        self.icon_label.setFixedSize(44, 44)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("section_heading")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.message_label = QLabel(message)
        self.message_label.setObjectName("muted")
        self.message_label.setWordWrap(True)
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message_label.setMaximumWidth(460)

        layout.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title_label)
        layout.addWidget(self.message_label)

        self.action_button: QPushButton | None = None
        if action_text:
            self.action_button = QPushButton(action_text)
            self.action_button.setObjectName("primary")
            self.action_button.setCursor(Qt.CursorShape.PointingHandCursor)
            layout.addSpacing(6)
            layout.addWidget(
                self.action_button, 0, Qt.AlignmentFlag.AlignCenter
            )

    def apply_palette(self, p: ThemePalette) -> None:
        icon = make_icon(self._icon_name, p.accent, size=22)
        self.icon_label.setPixmap(icon.pixmap(QSize(22, 22)))
        self.icon_label.setStyleSheet(
            f"background-color: {p.accent_soft}; border-radius: 12px;"
        )


class ProgressPanel(QFrame):
    """Consistent progress card for batch organisation and session undo."""

    def __init__(self, title: str = "Operation in progress", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("large_panel")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)

        top = QHBoxLayout()
        self.title_label = QLabel(title)
        self.title_label.setObjectName("section_heading")
        self.count_label = QLabel("0 / 0")
        self.count_label.setObjectName("muted")
        top.addWidget(self.title_label)
        top.addStretch()
        top.addWidget(self.count_label)
        layout.addLayout(top)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        layout.addWidget(self.progress_bar)

        self.file_label = QLabel("Preparing...")
        self.file_label.setObjectName("muted")
        layout.addWidget(self.file_label)

        self.stats_label = QLabel("")
        self.stats_label.setObjectName("muted_small")
        layout.addWidget(self.stats_label)

    def start(self, title: str, total: int) -> None:
        self.title_label.setText(title)
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(0)
        self.count_label.setText(f"0 / {total}")
        self.file_label.setText("Starting safely...")
        self.stats_label.setText("Collision protection and SHA-256 verification active.")

    def update_progress(self, current: int, total: int, filename: str) -> None:
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(current)
        self.count_label.setText(f"{current} / {total}")
        self.file_label.setText(f"Processing: {filename}")


class OrganiseConfirmationDialog(QDialog):
    """Fluent confirmation dialog that defaults safely to Cancel/No."""

    def __init__(
        self,
        *,
        selected_count: int,
        total_size_text: str,
        destination_folder: str,
        categories_text: str,
        excluded_count: int,
        hidden_selected_count: int,
        palette: ThemePalette,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Confirm file organisation")
        self.setModal(True)
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(12)
        icon_lbl = QLabel()
        icon_lbl.setFixedSize(36, 36)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_lbl.setPixmap(make_icon("organise", palette.accent, size=18).pixmap(QSize(18, 18)))
        icon_lbl.setStyleSheet(
            f"background-color: {palette.accent_soft}; border-radius: 10px;"
        )

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel(f"Organise {selected_count} selected file(s)?")
        title.setObjectName("section_heading")
        subtitle = QLabel("Files will be moved into category subfolders inside the selected folder.")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        title_col.addWidget(title)
        title_col.addWidget(subtitle)

        header.addWidget(icon_lbl)
        header.addLayout(title_col, 1)
        layout.addLayout(header)

        summary_card = QFrame()
        summary_card.setObjectName("card")
        card_layout = QVBoxLayout(summary_card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(6)

        for label_text in (
            f"Folder: {destination_folder}",
            f"Total selected size: {total_size_text}",
            f"Proposed categories: {categories_text}",
            f"Protected / skipped excluded: {excluded_count}",
        ):
            row = QLabel(label_text)
            row.setWordWrap(True)
            card_layout.addWidget(row)

        layout.addWidget(summary_card)

        if hidden_selected_count > 0:
            warn_card = QFrame()
            warn_card.setObjectName("banner_warning")
            warn_layout = QVBoxLayout(warn_card)
            warn_layout.setContentsMargins(14, 10, 14, 10)
            warn_lbl = QLabel(
                f"Note: {hidden_selected_count} of your selected file(s) are currently "
                "hidden by an active search or category filter."
            )
            warn_lbl.setWordWrap(True)
            warn_layout.addWidget(warn_lbl)
            layout.addWidget(warn_card)

        safety_note = QLabel(
            "Existing files are never overwritten, sensitive files stay protected, "
            "and you can undo moved files from Organisation & Undo."
        )
        safety_note.setObjectName("muted_small")
        safety_note.setWordWrap(True)
        layout.addWidget(safety_note)

        buttons = QHBoxLayout()
        buttons.addStretch()

        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("secondary")
        self.cancel_button.setDefault(True)
        self.cancel_button.setAutoDefault(True)
        self.cancel_button.clicked.connect(self.reject)

        self.confirm_button = QPushButton(f"Move {selected_count} file(s)")
        self.confirm_button.setObjectName("primary")
        self.confirm_button.setAutoDefault(False)
        self.confirm_button.clicked.connect(self.accept)

        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.confirm_button)
        layout.addLayout(buttons)

        self.cancel_button.setFocus()
