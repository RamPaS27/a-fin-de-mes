"""Etiqueta de color y selector de color con paleta predefinida."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog, QLabel, QPushButton, QWidget

from afm.i18n import tr
from afm.ui.icons import contrast_text_color

# 16 colores bien diferenciables (ligeramente apagados para que el texto se lea encima).
PALETTE: tuple[str, ...] = (
    "#E53935", "#F4511E", "#FB8C00", "#FDD835",
    "#C0CA33", "#7CB342", "#43A047", "#00897B",
    "#00ACC1", "#1E88E5", "#3949AB", "#5E35B1",
    "#8E24AA", "#D81B60", "#6D4C41", "#757575",
)
DEFAULT_COLOR = "#9E9E9E"


def normalize_color(color: str | QColor) -> str:
    """`#RRGGBB` en mayúsculas, como lo guarda la base de datos."""
    return QColor(color).name().upper()


def choose_color(parent: QWidget | None, initial: str = DEFAULT_COLOR) -> str | None:
    """Abre `QColorDialog` con la paleta predefinida; devuelve `#RRGGBB` o None si se cancela."""
    dialog = QColorDialog(QColor(initial), parent)
    dialog.setWindowTitle(tr("ColorWidgets", "Elegir color"))
    for i, color in enumerate(PALETTE):
        dialog.setCustomColor(i, QColor(color))
    if dialog.exec() != QColorDialog.Accepted:
        return None
    return normalize_color(dialog.selectedColor())


class ColorLabel(QLabel):
    """Etiqueta con fondo de color y texto legible (blanco o negro según el fondo)."""

    def __init__(self, text: str = "", color: str = DEFAULT_COLOR,
                 parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._color = DEFAULT_COLOR
        self.setAlignment(Qt.AlignCenter)
        self.set_color(color)

    def color(self) -> str:
        return self._color

    def set_color(self, color: str) -> None:
        self._color = normalize_color(color)
        fg = contrast_text_color(self._color).name()
        self.setStyleSheet(
            f"background-color: {self._color}; color: {fg}; border-radius: 8px; padding: 1px 8px;")


class ColorPickerButton(QPushButton):
    """Botón que muestra el color actual y abre el selector de color al pulsarlo."""

    color_changed = Signal(str)

    def __init__(self, color: str = DEFAULT_COLOR, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = DEFAULT_COLOR
        self.set_color(color)
        self.clicked.connect(self.pick)

    def color(self) -> str:
        return self._color

    def set_color(self, color: str) -> None:
        self._color = normalize_color(color)
        fg = contrast_text_color(self._color).name()
        self.setText(self._color)
        self.setStyleSheet(f"background-color: {self._color}; color: {fg};")

    def pick(self) -> None:
        chosen = choose_color(self, self._color)
        if chosen and chosen != self._color:
            self.set_color(chosen)
            self.color_changed.emit(chosen)
