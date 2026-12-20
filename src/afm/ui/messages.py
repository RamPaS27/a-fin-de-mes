"""Cuadros de mensaje con un único punto de entrada (los tests los sustituyen)."""
from __future__ import annotations

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QFileDialog, QLabel, QMessageBox, QWidget

from afm.ui.theme import current_theme, theme_manager

MESSAGE_KINDS = ("error", "warning", "success", "muted")


def message_color(kind: str) -> str:
    """Color del tema para un tipo de mensaje (`error`, `warning`, `success`, `muted`)."""
    theme = current_theme()
    return {"error": theme.error, "warning": theme.warning, "success": theme.success,
            "muted": theme.text_secondary}[kind]


class _MessageStyler(QObject):
    """Repinta una etiqueta de mensaje cuando cambia el tema."""

    def __init__(self, label: QLabel) -> None:
        super().__init__(label)
        self._label = label
        self.kind = ""
        theme_manager().theme_changed.connect(self.refresh)

    def refresh(self, *_args: object) -> None:
        self._label.setStyleSheet(f"color: {message_color(self.kind)};" if self.kind else "")


def set_message_style(label: QLabel, kind: str = "") -> None:
    """Da a `label` el color semántico del tema para `kind` ('' lo quita) y lo mantiene
    al cambiar de tema."""
    if kind and kind not in MESSAGE_KINDS:
        raise ValueError(kind)
    styler = label.findChild(_MessageStyler)
    if styler is None:
        if not kind:
            label.setStyleSheet("")
            return
        styler = _MessageStyler(label)
    styler.kind = kind
    styler.refresh()


def confirm(parent: QWidget | None, title: str, text: str) -> bool:
    """Pregunta Sí/No (por defecto No)."""
    box = QMessageBox(QMessageBox.Question, title, text,
                      QMessageBox.Yes | QMessageBox.No, parent)
    box.setDefaultButton(QMessageBox.No)
    box.button(QMessageBox.Yes).setText(box.tr("Sí"))
    box.button(QMessageBox.No).setText(box.tr("No"))
    return box.exec() == QMessageBox.Yes


def warn(parent: QWidget | None, title: str, text: str) -> None:
    QMessageBox.warning(parent, title, text)


def ask_save_file(parent: QWidget | None, title: str, default_name: str, name_filter: str
                  ) -> str | None:
    """Pide dónde guardar un archivo; devuelve la ruta o None si se cancela."""
    path, _ = QFileDialog.getSaveFileName(parent, title, default_name, name_filter)
    return path or None


def info(parent: QWidget | None, title: str, text: str) -> None:
    QMessageBox.information(parent, title, text)


def ask_open_file(parent: QWidget | None, title: str, name_filter: str) -> str | None:
    """Pide un archivo existente; devuelve la ruta o None si se cancela."""
    path, _ = QFileDialog.getOpenFileName(parent, title, "", name_filter)
    return path or None
