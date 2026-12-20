"""Ventana para elegir qué movimientos duplicados se importan de todas formas."""
from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.i18n import format_date, format_money
from afm.importing.pipeline import ExistingMatch, PreviewRow
from afm.ui.icons import amount_color
from afm.ui.theme import Theme, current_theme, theme_manager
from afm.ui.widgets.buttons import make_button

COL_CHECK, COL_DATE, COL_AMOUNT, COL_CONCEPT, COL_EXISTS = range(5)


class DuplicatesDialog(QDialog):
    """Lista los duplicados con una casilla cada uno. Aceptar guarda las casillas en `row.force`."""

    def __init__(self, rows: Sequence[PreviewRow], existing: dict[str, ExistingMatch],
                 categories: dict[int, str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows = list(rows)
        self._existing = existing
        self._categories = categories
        self.setWindowTitle(self.tr("Movimientos duplicados"))
        self.resize(800, 500)

        intro = QLabel(self.tr(
            "Estos movimientos ya están en la cuenta. Marca los que quieras importar otra vez."))
        intro.setWordWrap(True)

        self.table = QTableWidget(len(self._rows), 5)
        self.table.setHorizontalHeaderLabels([
            self.tr("Importar"), self.tr("Fecha"), self.tr("Importe"),
            self.tr("Concepto"), self.tr("Ya existe")])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(COL_CHECK, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(COL_DATE, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(COL_AMOUNT, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(COL_CONCEPT, QHeaderView.Stretch)
        header.setSectionResizeMode(COL_EXISTS, QHeaderView.ResizeToContents)
        self._fill()
        self.table.itemChanged.connect(self._update_counter)

        self.check_all_button = make_button(self.tr("Marcar todos"), "square-check")
        self.uncheck_all_button = make_button(self.tr("Desmarcar todos"), "square")
        self.check_all_button.clicked.connect(lambda: self.set_all(True))
        self.uncheck_all_button.clicked.connect(lambda: self.set_all(False))
        self.counter_label = QLabel()
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText(self.tr("Aplicar"))
        self.buttons.button(QDialogButtonBox.Cancel).setText(self.tr("Cancelar"))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        tools = QHBoxLayout()
        tools.addWidget(self.check_all_button)
        tools.addWidget(self.uncheck_all_button)
        tools.addStretch(1)
        tools.addWidget(self.counter_label)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.table, 1)
        layout.addLayout(tools)
        layout.addWidget(self.buttons)

        self._update_counter()
        self._refresh_colors()
        theme_manager().theme_changed.connect(self._refresh_colors)

    # -------------------------------------------------------------- contenido
    def _fill(self) -> None:
        self.table.blockSignals(True)
        for i, row in enumerate(self._rows):
            p = row.parsed
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            check.setCheckState(Qt.Checked if row.force else Qt.Unchecked)
            amount = p.amount_cents if p.amount_cents is not None else 0
            amount_item = QTableWidgetItem(format_money(amount))
            amount_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            amount_item.setForeground(QColor(amount_color(amount)))
            self.table.setItem(i, COL_CHECK, check)
            self.table.setItem(i, COL_DATE,
                               QTableWidgetItem(format_date(p.op_date) if p.op_date else ""))
            self.table.setItem(i, COL_AMOUNT, amount_item)
            concept = QTableWidgetItem(p.original_concept)
            concept.setToolTip(p.original_concept)
            self.table.setItem(i, COL_CONCEPT, concept)
            self.table.setItem(i, COL_EXISTS, self._exists_item(row))
        self.table.blockSignals(False)

    def _exists_item(self, row: PreviewRow) -> QTableWidgetItem:
        match = self._existing.get(row.dedupe_key or "")
        if match is None:
            return QTableWidgetItem("")
        item = QTableWidgetItem(self.tr("Importado el {} desde «{}»").format(
            format_date(match.imported_at[:10]), match.filename))
        details = [match.display_concept]
        if match.category_id is not None and match.category_id in self._categories:
            details.append(self._categories[match.category_id])
        item.setToolTip(" · ".join(d for d in details if d))
        return item

    def _indicator_style(self, theme: Theme) -> str:
        # Las casillas por defecto casi no se distinguen del fondo en los temas oscuros.
        return (
            "QTableWidget::indicator { width: 16px; height: 16px; border-radius: 3px; "
            f"border: 2px solid {theme.text_secondary}; background: {theme.base}; }}\n"
            "QTableWidget::indicator:checked { "
            f"border: 2px solid {theme.accent}; background: {theme.accent}; }}")

    def _refresh_colors(self, *_args: object) -> None:
        self.table.setStyleSheet(self._indicator_style(current_theme()))
        for i, row in enumerate(self._rows):
            item = self.table.item(i, COL_AMOUNT)
            if item is not None:
                cents = row.parsed.amount_cents or 0
                item.setForeground(QColor(amount_color(cents)))

    # --------------------------------------------------------------- casillas
    def is_checked(self, index: int) -> bool:
        return self.table.item(index, COL_CHECK).checkState() == Qt.Checked

    def checked_count(self) -> int:
        return sum(self.is_checked(i) for i in range(len(self._rows)))

    def set_all(self, checked: bool) -> None:
        state = Qt.Checked if checked else Qt.Unchecked
        self.table.blockSignals(True)
        for i in range(len(self._rows)):
            self.table.item(i, COL_CHECK).setCheckState(state)
        self.table.blockSignals(False)
        self._update_counter()

    def _update_counter(self, *_args: object) -> None:
        self.counter_label.setText(
            self.tr("{} de {} marcados para importar").format(
                self.checked_count(), len(self._rows)))

    def accept(self) -> None:
        for i, row in enumerate(self._rows):
            row.force = self.is_checked(i)
        super().accept()
