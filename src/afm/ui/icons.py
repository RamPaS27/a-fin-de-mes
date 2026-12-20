"""Iconos de la aplicación: SVG de Lucide que se adaptan a la paleta, y pequeños iconos dibujados
en código (puntos de color, insignias, texto legible)."""
from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QIconEngine,
    QImage,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

from afm.db import paths
from afm.ui.theme import current_theme


def income_color() -> str:
    """Color de ingresos del tema vigente."""
    return current_theme().income


def expense_color() -> str:
    """Color de gastos del tema vigente."""
    return current_theme().expense


def muted_color() -> str:
    """Color de texto atenuado del tema vigente."""
    return current_theme().text_secondary


def amount_color(cents: int) -> str:
    """Ingreso, gasto o atenuado (importe cero) según el signo."""
    return income_color() if cents > 0 else expense_color() if cents < 0 else muted_color()


_COMPAT = {"INCOME_COLOR": income_color, "EXPENSE_COLOR": expense_color,
           "MUTED_COLOR": muted_color}


def __getattr__(name: str) -> str:
    # Compatibilidad: las antiguas constantes devuelven el color del tema en el momento de leerlas.
    if name in _COMPAT:
        return _COMPAT[name]()
    raise AttributeError(name)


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


def _dot_with_icon_pixmap(dot_color: str, icon_name: str, icon_color: str, ring_color: str,
                          size: int) -> QPixmap:
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.fill(Qt.transparent)
    pm.setDevicePixelRatio(dpr)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    icon(icon_name, icon_color).paint(p, QRect(0, 0, size, size))
    d = size * 0.56
    rect = QRectF(size - d, size - d, d, d)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ring_color))
    p.drawEllipse(rect.adjusted(-1.2, -1.2, 1.2, 1.2).intersected(QRectF(0, 0, size, size)))
    p.setBrush(QColor(dot_color))
    p.drawEllipse(rect)
    p.end()
    return pm


@lru_cache(maxsize=256)
def color_dot_with_icon(dot_color: str, icon_name: str, icon_color: str, ring_color: str,
                        selected_icon_color: str, selected_ring_color: str,
                        size: int = 16) -> QIcon:
    """Icono Lucide de `icon_color` con un punto de color en la esquina inferior derecha
    (rodeado de un anillo de `ring_color` para separarlo del trazo). En filas seleccionadas
    (modo `Selected`) usa `selected_icon_color` y `selected_ring_color`."""
    out = QIcon()
    out.addPixmap(_dot_with_icon_pixmap(dot_color, icon_name, icon_color, ring_color, size),
                  QIcon.Normal)
    out.addPixmap(_dot_with_icon_pixmap(dot_color, icon_name, selected_icon_color,
                                        selected_ring_color, size), QIcon.Selected)
    return out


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


def sparkline_icon(values: Sequence[int], color: str, width: int = 72, height: int = 18) -> QIcon:
    """Minigráfico de la evolución de `values`: polilínea de 1,5 px con un punto en el último
    valor (línea plana, a media altura, si todos son iguales)."""
    dpr = 2  # nítido también en pantallas de alta densidad
    pm = QPixmap(width * dpr, height * dpr)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    radius, margin = 2.0, 3.0
    low, high = (min(values), max(values)) if values else (0, 0)
    n = len(values)
    pts = []
    for i, v in enumerate(values):
        x = margin + (width - 2 * margin) * (i / (n - 1) if n > 1 else 1.0)
        frac = (v - low) / (high - low) if high > low else 0.5
        pts.append(QPointF(x, height - margin - (height - 2 * margin) * frac))
    qcolor = QColor(color)
    if len(pts) > 1:
        p.setPen(QPen(qcolor, 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline(QPolygonF(pts))
    if pts:
        p.setPen(Qt.NoPen)
        p.setBrush(qcolor)
        p.drawEllipse(pts[-1], radius, radius)
    p.end()
    return QIcon(pm)


# --- Iconos SVG que siguen la paleta -------------------------------------------------------------

_ICON_ROLES = {
    QIcon.Normal: (QPalette.Active, QPalette.ButtonText),
    QIcon.Active: (QPalette.Active, QPalette.ButtonText),
    QIcon.Disabled: (QPalette.Disabled, QPalette.ButtonText),
    QIcon.Selected: (QPalette.Active, QPalette.HighlightedText),
}
_SVG_CACHE: dict[str, str] = {}
_PIXMAP_CACHE: dict[tuple, QPixmap] = {}
_PIXMAP_CACHE_LIMIT = 512


def icons_dir() -> Path:
    return paths.resource_dir() / "resources" / "icons"


def _svg_source(name: str) -> str:
    """Texto del SVG (leído una sola vez). `KeyError` si el icono no existe."""
    try:
        return _SVG_CACHE[name]
    except KeyError:
        pass
    path = icons_dir() / f"{name}.svg"
    if not name or "/" in name or "\\" in name or not path.is_file():
        raise KeyError(name)
    _SVG_CACHE[name] = path.read_text(encoding="utf-8")
    return _SVG_CACHE[name]


def _mode_color(mode: QIcon.Mode) -> QColor:
    group, role = _ICON_ROLES.get(mode, _ICON_ROLES[QIcon.Normal])
    return QApplication.palette().color(group, role)


class _SvgIconEngine(QIconEngine):
    """Pinta el SVG con el color de la paleta vigente en cada momento (o con un color fijo)."""

    def __init__(self, name: str, color: str | None = None) -> None:
        super().__init__()
        self._name = name
        self._color = color
        self._svg = _svg_source(name)

    def _render(self, size: QSize, mode: QIcon.Mode, dpr: float) -> QPixmap:
        color = QColor(self._color) if self._color else _mode_color(mode)
        key = (self._name, size.width(), size.height(), mode.value, color.name(QColor.HexRgb), dpr)
        pm = _PIXMAP_CACHE.get(key)
        if pm is None:
            data = QByteArray(self._svg.replace("currentColor", color.name(QColor.HexRgb)).encode())
            renderer = QSvgRenderer(data)
            image = QImage(
                max(1, round(size.width() * dpr)), max(1, round(size.height() * dpr)),
                QImage.Format_ARGB32_Premultiplied)
            image.fill(Qt.transparent)
            p = QPainter(image)
            renderer.render(p, QRectF(image.rect()))
            p.end()
            pm = QPixmap.fromImage(image)
            pm.setDevicePixelRatio(dpr)
            if len(_PIXMAP_CACHE) >= _PIXMAP_CACHE_LIMIT:
                _PIXMAP_CACHE.clear()
            _PIXMAP_CACHE[key] = pm
        return pm

    def paint(self, painter: QPainter, rect: QRect, mode: QIcon.Mode, state: QIcon.State) -> None:
        dpr = painter.device().devicePixelRatioF() if painter.device() else 1.0
        painter.drawPixmap(rect.topLeft(), self._render(rect.size(), mode, dpr))

    def pixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QPixmap:
        return self._render(size, mode, 1.0)

    def scaledPixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State, scale: float) -> QPixmap:
        return self._render(size, mode, scale)

    def actualSize(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QSize:
        return size

    def clone(self) -> QIconEngine:
        return _SvgIconEngine(self._name, self._color)


def icon(name: str, color: str | None = None) -> QIcon:
    """Icono Lucide `resources/icons/<name>.svg`. Sin `color`, usa la paleta de la aplicación
    (ButtonText, deshabilitado o HighlightedText según el modo). `KeyError` si no existe."""
    return QIcon(_SvgIconEngine(name, color))
