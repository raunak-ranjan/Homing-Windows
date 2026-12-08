"""Lucide-style vector icons rendered via QPainter for consistent HiDPI visuals."""

from __future__ import annotations

from pathlib import Path
import sys

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap


def get_resource_path(relative_path: str | Path) -> Path:
    """Resolve a bundled asset path safely in both source and frozen PyInstaller runs."""
    rel = Path(relative_path)
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    else:
        base = Path(__file__).resolve().parent.parent
    return base / rel


def get_app_icon() -> QIcon:
    """Load the Windows multi-resolution app icon, falling back to vector home glyph."""
    ico_path = get_resource_path(Path("assets") / "icons" / "homing.ico")
    if ico_path.is_file():
        icon = QIcon(str(ico_path))
        if not icon.isNull():
            return icon
    return make_icon("home", "#2563EB", size=64)


def make_icon(
    name: str,
    color: str,
    size: int = 18,
    stroke_width: float = 1.75,
) -> QIcon:
    """Render a crisp Lucide-style vector QIcon tinted with the given colour."""
    scale = 2  # Supersample 2x for crisp edges on HiDPI displays
    px = size * scale
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(px / 24.0, px / 24.0)

    pen = QPen(QColor(color))
    pen.setWidthF(stroke_width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    _draw_glyph(painter, name)
    painter.end()

    icon = QIcon()
    icon.addPixmap(pixmap)
    return icon


def _draw_glyph(p: QPainter, name: str) -> None:
    """Draw normalized 24x24 Lucide-style vector paths."""
    if name == "home":
        p.drawPolyline([
            QPointF(3, 10.5),
            QPointF(12, 3),
            QPointF(21, 10.5),
        ])
        p.drawPolyline([
            QPointF(5, 9.5),
            QPointF(5, 20),
            QPointF(19, 20),
            QPointF(19, 9.5),
        ])
        p.drawPolyline([
            QPointF(9.5, 20),
            QPointF(9.5, 13.5),
            QPointF(14.5, 13.5),
            QPointF(14.5, 20),
        ])

    elif name == "dashboard":
        p.drawRoundedRect(QRectF(3, 3, 8, 8), 1.5, 1.5)
        p.drawRoundedRect(QRectF(13, 3, 8, 8), 1.5, 1.5)
        p.drawRoundedRect(QRectF(3, 13, 8, 8), 1.5, 1.5)
        p.drawRoundedRect(QRectF(13, 13, 8, 8), 1.5, 1.5)

    elif name == "files":
        p.drawPolyline([
            QPointF(3, 6.5),
            QPointF(3, 19),
            QPointF(21, 19),
            QPointF(21, 8.5),
            QPointF(12, 8.5),
            QPointF(10, 6),
            QPointF(3, 6),
        ])

    elif name == "organise":
        p.drawRoundedRect(QRectF(4, 4, 16, 16), 3, 3)
        p.drawLine(QPointF(8, 12), QPointF(16, 12))
        p.drawPolyline([QPointF(12.5, 8.5), QPointF(16, 12), QPointF(12.5, 15.5)])

    elif name == "history":
        p.drawArc(QRectF(3.5, 3.5, 17, 17), 0, 360 * 16)
        p.drawPolyline([QPointF(12, 7.5), QPointF(12, 12), QPointF(15.5, 14)])

    elif name == "undo":
        p.drawPolyline([QPointF(8, 7), QPointF(4, 11), QPointF(8, 15)])
        p.drawLine(QPointF(4.5, 11), QPointF(14.5, 11))
        p.drawArc(QRectF(10, 11, 9, 8), 0, 90 * 16)
        p.drawArc(QRectF(10, 11, 9, 8), -90 * 16, 90 * 16)

    elif name == "settings":
        p.drawEllipse(QPointF(12, 12), 3.2, 3.2)
        p.drawEllipse(QPointF(12, 12), 7.5, 7.5)
        for dx, dy in [(0, -9.5), (0, 9.5), (-9.5, 0), (9.5, 0)]:
            p.drawLine(QPointF(12 + dx * 0.78, 12 + dy * 0.78), QPointF(12 + dx, 12 + dy))

    elif name == "shield":
        p.drawPolyline([
            QPointF(12, 3),
            QPointF(19, 6),
            QPointF(19, 12.5),
            QPointF(12, 20.5),
            QPointF(5, 12.5),
            QPointF(5, 6),
            QPointF(12, 3),
        ])
        p.drawPolyline([QPointF(9, 12), QPointF(11.2, 14.2), QPointF(15.2, 9.8)])

    elif name == "search":
        p.drawEllipse(QPointF(10.5, 10.5), 6.5, 6.5)
        p.drawLine(QPointF(15.5, 15.5), QPointF(20.5, 20.5))

    elif name == "refresh":
        p.drawArc(QRectF(4, 4, 16, 16), 30 * 16, 280 * 16)
        p.drawPolyline([QPointF(16, 4.5), QPointF(19.5, 6.5), QPointF(17.5, 10)])

    elif name == "sun":
        p.drawEllipse(QPointF(12, 12), 4.2, 4.2)
        for dx, dy in [
            (0, -8.5), (0, 8.5), (-8.5, 0), (8.5, 0),
            (-6, -6), (6, 6), (-6, 6), (6, -6),
        ]:
            p.drawLine(QPointF(12 + dx * 0.75, 12 + dy * 0.75), QPointF(12 + dx, 12 + dy))

    elif name == "moon":
        p.drawArc(QRectF(4, 4, 16, 16), 100 * 16, 230 * 16)
        p.drawArc(QRectF(9, 4, 11, 11), 195 * 16, 155 * 16)

    elif name == "storage":
        p.drawEllipse(QRectF(4, 4.5, 16, 5))
        p.drawLine(QPointF(4, 7), QPointF(4, 17))
        p.drawLine(QPointF(20, 7), QPointF(20, 17))
        p.drawArc(QRectF(4, 14.5, 16, 5), 180 * 16, 180 * 16)
        p.drawArc(QRectF(4, 9.5, 16, 5), 180 * 16, 180 * 16)

    elif name == "check":
        p.drawPolyline([QPointF(5, 12.5), QPointF(9.8, 17.2), QPointF(19, 7.5)])

    elif name == "alert":
        p.drawPolyline([QPointF(12, 3.5), QPointF(21, 19.5), QPointF(3, 19.5), QPointF(12, 3.5)])
        p.drawLine(QPointF(12, 9.5), QPointF(12, 14))
        p.drawPoint(QPointF(12, 16.8))

    elif name == "duplicates":
        p.drawRoundedRect(QRectF(8, 8, 12, 12), 2.2, 2.2)
        p.drawPolyline([
            QPointF(16, 8),
            QPointF(16, 5.5),
            QPointF(14.5, 4),
            QPointF(5.5, 4),
            QPointF(4, 5.5),
            QPointF(4, 14.5),
            QPointF(5.5, 16),
            QPointF(8, 16),
        ])

    elif name == "folder_empty":
        p.drawPolyline([
            QPointF(3, 6.5),
            QPointF(3, 19),
            QPointF(21, 19),
            QPointF(21, 8.5),
            QPointF(12, 8.5),
            QPointF(10, 6),
            QPointF(3, 6),
        ])
        p.drawLine(QPointF(9, 13.8), QPointF(15, 13.8))

    elif name == "sliders":
        for y, knob_x in [(6.5, 9.0), (12.0, 15.0), (17.5, 10.5)]:
            p.drawLine(QPointF(4, y), QPointF(knob_x - 2.2, y))
            p.drawLine(QPointF(knob_x + 2.2, y), QPointF(20, y))
            p.drawEllipse(QPointF(knob_x, y), 2.0, 2.0)
