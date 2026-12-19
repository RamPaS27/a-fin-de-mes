"""Cuadros de mensaje con un único punto de entrada (los tests los sustituyen)."""
from __future__ import annotations

from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget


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
