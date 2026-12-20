"""Diálogos pequeños de la página «Movimientos»: etiquetas, categoría y fila original."""
from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.db.models import Category, Tag, Transaction
from afm.db.taxonomy import category_label, ordered_categories
from afm.ui.icons import color_dot_icon

ID_ROLE = Qt.UserRole
NO_CATEGORY = 0  # ids de SQLite empiezan en 1


def _buttons(dialog: QDialog) -> QDialogButtonBox:
    box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    box.button(QDialogButtonBox.Ok).setText(dialog.tr("Aceptar"))
    box.button(QDialogButtonBox.Cancel).setText(dialog.tr("Cancelar"))
    box.accepted.connect(dialog.accept)
    box.rejected.connect(dialog.reject)
    return box


def fill_category_combo(combo: QComboBox, categories: list[Category], *, empty_text: str,
                        current_id: int | None = None) -> None:
    """Rellena `combo` con «sin categoría» (dato `NO_CATEGORY`) y las categorías con su color.

    Cada principal va seguida de sus subcategorías, que se muestran como «Padre › Hija»."""
    combo.clear()
    combo.addItem(empty_text, NO_CATEGORY)
    by_id = {c.id: c for c in categories}
    for c in ordered_categories(categories):
        combo.addItem(color_dot_icon(c.color), category_label(c, by_id), c.id)
    idx = combo.findData(current_id if current_id is not None else NO_CATEGORY)
    combo.setCurrentIndex(max(idx, 0))


class CategoryDialog(QDialog):
    """Elige la categoría que se asignará a los movimientos seleccionados."""

    def __init__(self, categories: list[Category], count: int, parent: QWidget | None = None
                 ) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Asignar categoría"))
        self.combo = QComboBox()
        fill_category_combo(self.combo, categories, empty_text=self.tr("Sin categoría"))
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(self.tr("Categoría para %n movimiento(s):", "", count)))
        layout.addWidget(self.combo)
        layout.addWidget(_buttons(self))

    def category_id(self) -> int | None:
        value = self.combo.currentData()
        return None if value in (None, NO_CATEGORY) else int(value)


class TagsDialog(QDialog):
    """Selección múltiple de etiquetas. Con `bulk` pregunta si se añaden o se sustituyen."""

    def __init__(self, tags: list[Tag], selected_ids: list[int], count: int = 1,
                 parent: QWidget | None = None, *, bulk: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Etiquetas"))
        self.list = QListWidget()
        for t in tags:
            item = QListWidgetItem(color_dot_icon(t.color), t.name)
            item.setData(ID_ROLE, t.id)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if t.id in selected_ids else Qt.Unchecked)
            self.list.addItem(item)
        layout = QVBoxLayout(self)
        if bulk:
            layout.addWidget(QLabel(self.tr("Etiquetas para %n movimiento(s):", "", count)))
        layout.addWidget(self.list, 1)
        if not tags:
            layout.addWidget(QLabel(self.tr(
                "No hay etiquetas. Créalas en «Categorías y etiquetas».")))
        self.add_radio = QRadioButton(self.tr("Añadir a las etiquetas que ya tienen"))
        self.replace_radio = QRadioButton(self.tr("Sustituir las etiquetas que ya tienen"))
        self.add_radio.setChecked(True)
        if bulk:
            layout.addWidget(self.add_radio)
            layout.addWidget(self.replace_radio)
        layout.addWidget(_buttons(self))

    def selected_ids(self) -> list[int]:
        return [self.list.item(i).data(ID_ROLE) for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked]

    def replace(self) -> bool:
        return self.replace_radio.isChecked()


def raw_rows(raw_json: str) -> list[tuple[str, str]]:
    """Pares (columna, valor) de la fila original del banco."""
    try:
        data: Any = json.loads(raw_json)
    except ValueError:
        return [("", raw_json)]
    if isinstance(data, dict):
        return [(str(k), "" if v is None else str(v)) for k, v in data.items()]
    if isinstance(data, list):
        return [(str(i + 1), "" if v is None else str(v)) for i, v in enumerate(data)]
    return [("", str(data))]


class RawRowDialog(QDialog):
    """Muestra el `raw_json` de un movimiento como tabla columna → valor."""

    def __init__(self, tx: Transaction, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Fila original del banco"))
        self.resize(520, 360)
        rows = raw_rows(tx.raw_json)
        self.table = QTableWidget(len(rows), 2)
        self.table.setHorizontalHeaderLabels([self.tr("Columna"), self.tr("Valor")])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setStretchLastSection(True)
        for i, (key, value) in enumerate(rows):
            self.table.setItem(i, 0, QTableWidgetItem(key))
            self.table.setItem(i, 1, QTableWidgetItem(value))
        self.table.resizeColumnToContents(0)
        form = QFormLayout()
        form.addRow(self.tr("Concepto original:"), QLabel(tx.original_concept))
        box = QDialogButtonBox(QDialogButtonBox.Close)
        box.button(QDialogButtonBox.Close).setText(self.tr("Cerrar"))
        box.rejected.connect(self.reject)
        box.accepted.connect(self.accept)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.table, 1)
        layout.addWidget(box)
