"""Botones de ayuda con interrogante."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QToolButton, QToolTip, QWidget

from afm.ui.icons import icon


def help_button(text: str) -> QToolButton:
    """Botón plano con «?» que muestra `text` como tooltip, también al pulsarlo."""
    btn = QToolButton()
    btn.setAutoRaise(True)
    btn.setIcon(icon("circle-help"))
    btn.setIconSize(QSize(16, 16))
    btn.setCursor(Qt.WhatsThisCursor)
    btn.setToolTip(text)
    btn.setFocusPolicy(Qt.NoFocus)

    def show() -> None:
        QToolTip.showText(btn.mapToGlobal(btn.rect().bottomLeft()), text, btn)

    btn.clicked.connect(show)
    return btn


def with_help(label: str, text: str) -> QWidget:
    """Etiqueta con botón de ayuda, para usar como etiqueta de fila de un QFormLayout."""
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lbl = QLabel(label)
    lbl.setToolTip(text)
    lay.addWidget(lbl)
    lay.addWidget(help_button(text))
    lay.addStretch(1)
    return w
