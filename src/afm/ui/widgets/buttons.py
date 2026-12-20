"""Botones con icono y cabeceras de página con un estilo común."""
from __future__ import annotations

from PySide6.QtCore import QObject, QSize, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from afm.ui.icons import icon
from afm.ui.theme import Theme, current_theme, theme_manager

BUTTON_ICON_SIZE = 20
HEADER_ICON_SIZE = 28
ROLES = ("normal", "primary", "danger")


class _PrimaryIconUpdater(QObject):
    """Repinta el icono de un botón `primary` con el `accent_text` del tema vigente."""

    def __init__(self, button: QPushButton, icon_name: str) -> None:
        super().__init__(button)
        self._button = button
        self._icon_name = icon_name
        self.refresh(current_theme())
        theme_manager().theme_changed.connect(self.refresh)

    def refresh(self, theme: Theme) -> None:
        self._button.setIcon(icon(self._icon_name, theme.accent_text))


def make_button(text: str, icon_name: str, *, role: str = "normal",
                tooltip: str | None = None) -> QPushButton:
    """Botón con icono Lucide. `role`: `normal`, `primary` o `danger` (lo estiliza el tema)."""
    if role not in ROLES:
        raise ValueError(role)
    button = QPushButton(text)
    button.setIconSize(QSize(BUTTON_ICON_SIZE, BUTTON_ICON_SIZE))
    button.setProperty("role", role)
    button.setCursor(Qt.PointingHandCursor)
    if role == "primary":
        _PrimaryIconUpdater(button, icon_name)
    else:
        button.setIcon(icon(icon_name))
    if tooltip:
        button.setToolTip(tooltip)
    return button


def page_header(title: str, icon_name: str, subtitle: str | None = None) -> QWidget:
    """Icono de 28 px y título grande en negrita (con subtítulo opcional debajo)."""
    header = QWidget()
    header.setObjectName("page_header")
    row = QHBoxLayout(header)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(10)
    icon_label = QLabel()
    icon_label.setPixmap(icon(icon_name).pixmap(QSize(HEADER_ICON_SIZE, HEADER_ICON_SIZE)))
    icon_label.setFixedSize(HEADER_ICON_SIZE, HEADER_ICON_SIZE)
    title_label = QLabel(title)
    font = title_label.font()
    font.setPointSize(font.pointSize() + 6)
    font.setBold(True)
    title_label.setFont(font)
    row.addWidget(icon_label)
    if subtitle:
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(title_label)
        sub = QLabel(subtitle)
        sub.setEnabled(False)
        col.addWidget(sub)
        row.addLayout(col)
    else:
        row.addWidget(title_label)
    row.addStretch(1)
    return header
