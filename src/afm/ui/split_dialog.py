"""Diálogo para dividir un movimiento en partes (importe, categoría y nota).

Los importes se escriben en positivo y el diálogo aplica el signo del movimiento. Lo que no se
reparte es el «resto»: una última fila fija que se recalcula al escribir y cuya categoría es la
del propio movimiento. El diálogo no guarda nada: quien lo abre lee `parts()` y
`remainder_category_id()` y lo guarda a través del modelo.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.db.models import Category, Transaction
from afm.db.splits import NewSplit
from afm.i18n import cents_to_text, format_date, format_money, parse_money
from afm.ui.messages import set_message_style
from afm.ui.transaction_dialogs import NO_CATEGORY, fill_category_combo
from afm.ui.widgets.buttons import make_button

COL_AMOUNT, COL_CATEGORY, COL_NOTES = range(3)
ROW_HEIGHT = 34


class SplitDialog(QDialog):
    """Edita las partes de un movimiento. `categories` son todas las del usuario; se ofrecen
    las activas y las archivadas que el movimiento ya usa."""

    def __init__(self, tx: Transaction, categories: list[Category],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Dividir movimiento"))
        self.resize(720, 460)
        self._tx = tx
        self._sign = -1 if tx.amount_cents < 0 else 1
        self._total = abs(tx.amount_cents)
        in_use = {tx.category_id, *(s.category_id for s in tx.splits)}
        self._categories = [c for c in categories if not c.archived or c.id in in_use]
        self._errors: list[str] = []
        self._parts: list[NewSplit] = []
        self._remainder = self._total

        # --- cabecera: fecha, concepto e importe total
        form = QFormLayout()
        self.date_label = QLabel(format_date(tx.op_date))
        self.concept_label = QLabel(tx.display_concept)
        self.concept_label.setWordWrap(True)
        self.concept_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.total_label = QLabel(format_money(tx.amount_cents))
        font = self.total_label.font()
        font.setBold(True)
        self.total_label.setFont(font)
        form.addRow(self.tr("Fecha:"), self.date_label)
        form.addRow(self.tr("Concepto:"), self.concept_label)
        form.addRow(self.tr("Importe total:"), self.total_label)

        hint = QLabel(self.tr("Escribe los importes en positivo: se aplica el signo del "
                              "movimiento. Lo que no repartas queda en «Resto», con la "
                              "categoría del movimiento."))
        hint.setWordWrap(True)
        set_message_style(hint, "muted")

        # --- tabla de partes (la última fila, «Resto», es fija)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(
            [self.tr("Importe"), self.tr("Categoría"), self.tr("Nota")])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        vheader = self.table.verticalHeader()
        vheader.setDefaultSectionSize(ROW_HEIGHT)
        vheader.setSectionResizeMode(QHeaderView.Fixed)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(COL_AMOUNT, QHeaderView.Fixed)
        header.setSectionResizeMode(COL_CATEGORY, QHeaderView.Fixed)
        header.setSectionResizeMode(COL_NOTES, QHeaderView.Stretch)
        self.table.setColumnWidth(COL_AMOUNT, 130)
        self.table.setColumnWidth(COL_CATEGORY, 240)

        self.add_button = make_button(self.tr("Añadir parte"), "plus")
        self.remove_button = make_button(self.tr("Quitar parte"), "x")
        self.clear_button = make_button(
            self.tr("Quitar división"), "trash-2",
            tooltip=self.tr("Borra todas las partes; al aceptar el movimiento queda sin dividir"))
        buttons = QHBoxLayout()
        buttons.addWidget(self.add_button)
        buttons.addWidget(self.remove_button)
        buttons.addStretch(1)
        buttons.addWidget(self.clear_button)

        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        set_message_style(self.error_label, "error")

        self.button_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok_button: QPushButton = self.button_box.button(QDialogButtonBox.Ok)
        self.ok_button.setText(self.tr("Aceptar"))
        self.button_box.button(QDialogButtonBox.Cancel).setText(self.tr("Cancelar"))
        self.button_box.accepted.connect(self.accept)
        self.button_box.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(hint)
        layout.addWidget(self.table, 1)
        layout.addLayout(buttons)
        layout.addWidget(self.error_label)
        layout.addWidget(self.button_box)

        # --- fila fija «Resto»
        self.table.setRowCount(1)
        self._remainder_item = QTableWidgetItem()
        self._remainder_item.setFlags(Qt.ItemIsEnabled)
        self._remainder_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        font = self._remainder_item.font()
        font.setBold(True)
        self._remainder_item.setFont(font)
        self.table.setItem(0, COL_AMOUNT, self._remainder_item)
        self.remainder_combo = self._new_category_combo(tx.category_id)
        self.table.setCellWidget(0, COL_CATEGORY, self.remainder_combo)
        self.remainder_status = QLabel()
        self.remainder_status.setContentsMargins(6, 0, 0, 0)
        self.table.setCellWidget(0, COL_NOTES, self.remainder_status)

        for s in tx.splits:
            self.add_part(cents_to_text(abs(s.amount_cents)), s.category_id, s.notes or "",
                          focus=False)
        self.add_button.clicked.connect(lambda: self.add_part())
        self.remove_button.clicked.connect(lambda: self.remove_part())
        self.clear_button.clicked.connect(self.clear_parts)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self._refresh()

    # ------------------------------------------------------------ filas
    def _new_category_combo(self, current_id: int | None) -> QComboBox:
        combo = QComboBox()
        fill_category_combo(combo, self._categories, empty_text=self.tr("Sin categoría"),
                            current_id=current_id)
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        return combo

    def part_count(self) -> int:
        return self.table.rowCount() - 1

    def amount_edit(self, i: int) -> QLineEdit:
        return self.table.cellWidget(i, COL_AMOUNT)  # type: ignore[return-value]

    def category_combo(self, i: int) -> QComboBox:
        return self.table.cellWidget(i, COL_CATEGORY)  # type: ignore[return-value]

    def notes_edit(self, i: int) -> QLineEdit:
        return self.table.cellWidget(i, COL_NOTES)  # type: ignore[return-value]

    def add_part(self, amount_text: str = "", category_id: int | None = None, notes: str = "",
                 *, focus: bool = True) -> int:
        """Añade una parte justo encima de «Resto» y devuelve su fila."""
        row = self.part_count()
        self.table.insertRow(row)
        amount = QLineEdit(amount_text)
        amount.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        amount.setPlaceholderText("0,00")
        note = QLineEdit(notes)
        note.setPlaceholderText(self.tr("Nota (opcional)"))
        combo = self._new_category_combo(category_id)
        self.table.setCellWidget(row, COL_AMOUNT, amount)
        self.table.setCellWidget(row, COL_CATEGORY, combo)
        self.table.setCellWidget(row, COL_NOTES, note)
        amount.textChanged.connect(self._refresh)
        combo.currentIndexChanged.connect(self._refresh)
        note.textChanged.connect(self._refresh)
        self._refresh()
        if focus:
            self.table.selectRow(row)
            amount.setFocus()
        return row

    def remove_part(self, row: int | None = None) -> None:
        """Quita la parte indicada, la seleccionada o, sin ninguna, la última."""
        if self.part_count() == 0:
            return
        if row is None:
            current = self.table.currentRow()
            row = current if 0 <= current < self.part_count() else self.part_count() - 1
        self.table.removeRow(row)
        if self.part_count():
            self.table.selectRow(min(row, self.part_count() - 1))
        self._refresh()

    def clear_parts(self) -> None:
        """«Quitar división»: borra todas las partes (se guarda al aceptar)."""
        while self.part_count():
            self.table.removeRow(0)
        self._refresh()

    # ----------------------------------------------------------- cálculo
    def _refresh(self, *_args: object) -> None:
        """Recalcula partes, resto y errores a partir de lo escrito."""
        errors: list[str] = []
        parts: list[NewSplit] = []
        used = 0
        for i in range(self.part_count()):
            n = i + 1
            try:
                cents = parse_money(self.amount_edit(i).text())
            except ValueError:
                cents = -1
            if cents < 0:
                errors.append(self.tr("El importe de la parte {} no es válido.").format(n))
                continue
            if cents == 0:
                errors.append(self.tr("La parte {} no puede valer 0.").format(n))
                continue
            used += cents
            cid = self.category_combo(i).currentData()
            parts.append(NewSplit(self._sign * cents, None if cid in (None, NO_CATEGORY) else cid,
                                  self.notes_edit(i).text().strip() or None))
        remainder = self._total - used
        if remainder < 0:
            errors.append(self.tr("Las partes suman {} más que el movimiento.").format(
                format_money(-remainder)))
        self._errors, self._parts, self._remainder = errors, parts, remainder

        self._remainder_item.setText(format_money(remainder))
        done = remainder == 0 and self.part_count() > 0 and not errors
        self.remainder_status.setText(self.tr("Todo repartido") if done else "")
        set_message_style(self.remainder_status, "success" if done else "")
        self.table.setVerticalHeaderLabels(
            [str(i + 1) for i in range(self.part_count())] + [self.tr("Resto")])
        self.error_label.setText("\n".join(errors))
        self.error_label.setVisible(bool(errors))
        self.ok_button.setEnabled(not errors)
        self._update_buttons()

    def _update_buttons(self) -> None:
        has_parts = self.part_count() > 0
        self.remove_button.setEnabled(has_parts)
        self.clear_button.setEnabled(has_parts)

    # ------------------------------------------------------------ salida
    def errors(self) -> list[str]:
        return list(self._errors)

    def remainder_cents(self) -> int:
        """Lo que queda sin repartir, en positivo (negativo si las partes se pasan)."""
        return self._remainder

    def remainder_text(self) -> str:
        return self._remainder_item.text()

    def status_text(self) -> str:
        """«Todo repartido» cuando no queda nada por repartir."""
        return self.remainder_status.text()

    def parts(self) -> list[NewSplit]:
        """Las partes con el signo del movimiento (vacío si se quitó la división)."""
        return list(self._parts)

    def remainder_category_id(self) -> int | None:
        value = self.remainder_combo.currentData()
        return None if value in (None, NO_CATEGORY) else int(value)

    def remainder_category_changed(self) -> bool:
        return self.remainder_category_id() != self._tx.category_id

    def accept(self) -> None:
        if self._errors:
            return
        super().accept()
