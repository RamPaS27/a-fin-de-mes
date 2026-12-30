"""Diálogos para vincular las ocurrencias de los gastos fijos con sus movimientos reales.

`FixedLinkDialog` elige el movimiento de una ocurrencia; `FixedSuggestionsDialog` deja revisar
varias propuestas y marcar las que se vinculan. Ninguno vincula nada por sí mismo: devuelven la
elección y la página llama a los servicios.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.analytics.fixed import Candidate, Occurrence
from afm.db.models import Transaction
from afm.i18n import format_date, format_money
from afm.ui.fixed_dialog import month_name
from afm.ui.icons import icon
from afm.ui.messages import set_message_style
from afm.ui.theme import current_theme, theme_manager

ID_ROLE = Qt.UserRole


def period_text(period: str) -> str:
    """«Marzo 2026» a partir de ``YYYY-MM``."""
    return f"{month_name(int(period[5:7]))} {period[:4]}"


def expected_text(occ: Occurrence) -> str:
    """Fecha esperada, con «≈ » si el gasto fijo no tiene día fijo."""
    return ("≈ " if occ.approximate else "") + format_date(occ.expected_date)


def transaction_text(tx: Transaction) -> str:
    """«fecha · concepto · importe» de un movimiento."""
    return " · ".join((format_date(tx.op_date[:10]), tx.display_concept,
                       format_money(tx.amount_cents)))


def amount_brush(cents: int) -> QBrush:
    theme = current_theme()
    return QBrush(QColor(theme.income if cents > 0 else theme.expense))


def _ok_cancel(dialog: QDialog, ok_text: str) -> QDialogButtonBox:
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.button(QDialogButtonBox.Ok).setText(ok_text)
    buttons.button(QDialogButtonBox.Cancel).setText(dialog.tr("Cancelar"))
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    return buttons


def _setup_table(table: QTableWidget) -> None:
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.verticalHeader().hide()


class FixedLinkDialog(QDialog):
    """Elige el movimiento que cumple una ocurrencia entre los candidatos."""

    COL_DATE, COL_ACCOUNT, COL_CONCEPT, COL_AMOUNT, COL_DIFF, COL_DAYS = range(6)

    def __init__(self, occurrence: Occurrence, candidates: Sequence[Candidate],
                 parent: QWidget | None = None, *,
                 accounts: Mapping[int, str] | None = None) -> None:
        super().__init__(parent)
        self._candidates = list(candidates)
        self._accounts = dict(accounts or {})
        self.setWindowTitle(self.tr("Vincular con un movimiento"))
        self.resize(820, 440)

        self.concept_label = QLabel(occurrence.item.concept)
        font = self.concept_label.font()
        font.setBold(True)
        self.concept_label.setFont(font)
        self.month_label = QLabel(period_text(occurrence.period))
        self.date_label = QLabel(expected_text(occurrence))
        self.amount_label = QLabel(format_money(occurrence.amount_cents))
        info = QFormLayout()
        info.addRow(self.tr("Concepto:"), self.concept_label)
        info.addRow(self.tr("Mes:"), self.month_label)
        info.addRow(self.tr("Fecha esperada:"), self.date_label)
        info.addRow(self.tr("Importe estimado:"), self.amount_label)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([
            self.tr("Fecha"), self.tr("Cuenta"), self.tr("Concepto"), self.tr("Importe"),
            self.tr("Diferencia"), self.tr("Días")])
        _setup_table(self.table)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(self.COL_CONCEPT, QHeaderView.Stretch)
        self._fill()
        self.table.itemSelectionChanged.connect(self._update_ok)
        self.table.itemDoubleClicked.connect(lambda _i: self._accept_if_selected())

        self.empty_label = QLabel(self.tr("No hay movimientos que encajen con este gasto fijo"))
        self.empty_label.setWordWrap(True)
        set_message_style(self.empty_label, "muted")
        self.empty_label.setVisible(not self._candidates)
        self.table.setVisible(bool(self._candidates))

        self.buttons = _ok_cancel(self, self.tr("Vincular"))
        self.ok_button = self.buttons.button(QDialogButtonBox.Ok)
        self.ok_button.setIcon(icon("link"))
        self._update_ok()

        layout = QVBoxLayout(self)
        layout.addLayout(info)
        layout.addWidget(self.empty_label, 1, Qt.AlignTop)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.buttons)
        theme_manager().theme_changed.connect(self._on_theme_changed)

    def _fill(self) -> None:
        self.table.setRowCount(len(self._candidates))
        for row, cand in enumerate(self._candidates):
            tx = cand.transaction
            cells = [
                format_date(tx.op_date[:10]),
                self._accounts.get(tx.account_id, ""),
                tx.display_concept,
                format_money(tx.amount_cents),
                format_money(cand.amount_diff_cents),
                str(cand.days_diff),
            ]
            for col, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                cell.setData(ID_ROLE, tx.id)
                if col in (self.COL_AMOUNT, self.COL_DIFF):
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if col == self.COL_DAYS:
                    cell.setTextAlignment(Qt.AlignCenter)
                if col == self.COL_AMOUNT:
                    cell.setForeground(amount_brush(tx.amount_cents))
                if col == self.COL_CONCEPT and cand.text_match:
                    cell.setIcon(icon("circle-check"))
                    cell.setToolTip(self.tr("El concepto coincide con el del gasto fijo"))
                    bold = cell.font()
                    bold.setBold(True)
                    cell.setFont(bold)
                self.table.setItem(row, col, cell)
        if self._candidates:
            self.table.selectRow(0)

    def _on_theme_changed(self, *_args: object) -> None:
        for row, cand in enumerate(self._candidates):
            item = self.table.item(row, self.COL_AMOUNT)
            if item is not None:
                item.setForeground(amount_brush(cand.transaction.amount_cents))

    def _update_ok(self) -> None:
        self.ok_button.setEnabled(self.selected_transaction_id() is not None)

    def _accept_if_selected(self) -> None:
        if self.selected_transaction_id() is not None:
            self.accept()

    def selected_transaction_id(self) -> int | None:
        """Id del movimiento elegido, o None si no hay fila seleccionada."""
        row = self.table.currentRow()
        if row < 0 or not self.table.selectionModel().isRowSelected(row):
            return None
        item = self.table.item(row, 0)
        return item.data(ID_ROLE) if item is not None else None


class FixedSuggestionsDialog(QDialog):
    """Revisa las ocurrencias con candidatos: casilla (desmarcada) y movimiento a elegir."""

    COL_CHECK, COL_CONCEPT, COL_MONTH, COL_AMOUNT, COL_TX = range(5)

    def __init__(self, suggestions: Sequence[tuple[Occurrence, Sequence[Candidate]]],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._suggestions = [(occ, list(cands)) for occ, cands in suggestions]
        self.setWindowTitle(self.tr("Revisar sugerencias"))
        self.resize(900, 420)

        intro = QLabel(self.tr(
            "Marca los gastos fijos que quieras vincular y elige el movimiento de cada uno. "
            "No se vincula nada que no marques."))
        intro.setWordWrap(True)

        self.table = QTableWidget(len(self._suggestions), 5)
        self.table.setHorizontalHeaderLabels([
            self.tr("Vincular"), self.tr("Concepto"), self.tr("Mes"),
            self.tr("Importe estimado"), self.tr("Movimiento")])
        _setup_table(self.table)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)  # se elige con las casillas
        self.table.setFocusPolicy(Qt.NoFocus)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(self.COL_TX, QHeaderView.Stretch)
        self._fill()
        self.table.itemChanged.connect(lambda _i: self._update_ok())

        self.buttons = _ok_cancel(self, self.tr("Vincular"))
        self.ok_button = self.buttons.button(QDialogButtonBox.Ok)
        self.ok_button.setIcon(icon("link"))
        self._update_ok()

        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.buttons)
        theme_manager().theme_changed.connect(self._on_theme_changed)

    def _fill(self) -> None:
        for row, (occ, cands) in enumerate(self._suggestions):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check.setCheckState(Qt.Unchecked)
            self.table.setItem(row, self.COL_CHECK, check)
            self.table.setItem(row, self.COL_CONCEPT, QTableWidgetItem(occ.item.concept))
            self.table.setItem(row, self.COL_MONTH, QTableWidgetItem(period_text(occ.period)))
            amount = QTableWidgetItem(format_money(occ.amount_cents))
            amount.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            amount.setForeground(amount_brush(occ.amount_cents))
            self.table.setItem(row, self.COL_AMOUNT, amount)
            combo = QComboBox()
            for cand in cands:
                combo.addItem(transaction_text(cand.transaction), cand.transaction.id)
            combo.setCurrentIndex(0)
            self.table.setCellWidget(row, self.COL_TX, combo)

    def _on_theme_changed(self, *_args: object) -> None:
        for row, (occ, _cands) in enumerate(self._suggestions):
            self.table.item(row, self.COL_AMOUNT).setForeground(amount_brush(occ.amount_cents))

    def _update_ok(self) -> None:
        self.ok_button.setEnabled(bool(self.selected_links()))

    def set_checked(self, row: int, checked: bool = True) -> None:
        self.table.item(row, self.COL_CHECK).setCheckState(
            Qt.Checked if checked else Qt.Unchecked)

    def selected_links(self) -> list[tuple[Occurrence, int]]:
        """Las ocurrencias marcadas con el id del movimiento elegido en su desplegable."""
        out = []
        for row, (occ, _cands) in enumerate(self._suggestions):
            if self.table.item(row, self.COL_CHECK).checkState() != Qt.Checked:
                continue
            combo = self.table.cellWidget(row, self.COL_TX)
            tx_id = combo.currentData()
            if tx_id is not None:
                out.append((occ, tx_id))
        return out
