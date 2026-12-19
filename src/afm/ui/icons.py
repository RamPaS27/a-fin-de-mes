"""Iconos y colores pequeños dibujados en código (puntos de color, insignias, texto legible)."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap

INCOME_COLOR = "#2E7D32"
EXPENSE_COLOR = "#C62828"
MUTED_COLOR = "#757575"


def contrast_text_color(background: str | QColor) -> QColor:
    """Blanco o negro, el que se lea mejor sobre `background`."""
    c = QColor(background)
    luminance = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
    return QColor("#000000") if luminance > 150 else QColor("#FFFFFF")


@lru_cache(maxsize=256)
def color_dot_icon(color: str, size: int = 12) -> QIcon:
    """Círculo relleno del color dado."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return QIcon(pm)


@lru_cache(maxsize=32)
def badge_icon(letter: str, color: str, size: int = 14) -> QIcon:
    """Cuadrado redondeado de color con una letra."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawRoundedRect(QRectF(0.5, 0.5, size - 1, size - 1), 3, 3)
    font = QFont()
    font.setBold(True)
    font.setPixelSize(max(6, size - 5))
    p.setFont(font)
    p.setPen(contrast_text_color(color))
    p.drawText(QRectF(0, 0, size, size), Qt.AlignCenter, letter)
    p.end()
    return QIcon(pm)
