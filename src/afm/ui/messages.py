"""Cuadros de mensaje con un único punto de entrada (los tests los sustituyen)."""
from __future__ import annotations

from PySide6.QtWidgets import QMessageBox, QWidget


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
