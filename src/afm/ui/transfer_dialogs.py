"""Diálogos para vincular transferencias entre cuentas.

`TransferLinkDialog` elige el otro lado de la transferencia de un movimiento entre los
candidatos; `TransferSuggestionsDialog` deja revisar las parejas propuestas automáticamente y
marcar las que se vinculan. Ninguno vincula nada por sí mismo: devuelven la elección y la página
llama a los servicios a través del modelo.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.db.models import Transaction
from afm.db.transfers import (
    TRANSFER_MATCH_DAYS,
    TransferCandidate,
    TransferSuggestion,
    find_transfer_candidates,
)
from afm.i18n import format_date, format_money
from afm.ui import messages
from afm.ui.dbaccess import open_db
from afm.ui.icons import icon
from afm.ui.messages import set_message_style
from afm.ui.theme import current_theme, theme_manager
from afm.ui.widgets.buttons import make_button

ID_ROLE = Qt.UserRole
MAX_DAYS = 3650
TEXT_DELAY_MS = 250


def _amount_brush(cents: int) -> QBrush:
    theme = current_theme()
    return QBrush(QColor(theme.income if cents > 0 else theme.expense))


def _setup_table(table: QTableWidget) -> None:
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.verticalHeader().hide()


def _right(cell: QTableWidgetItem) -> QTableWidgetItem:
    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
    return cell


class CheckIconDelegate(QStyledItemDelegate):
    """Dibuja la casilla de una celda con los iconos «square» y «square-check», que se leen igual
    de bien en todos los temas (el indicador nativo se pierde sobre el fondo de la tabla en los
    oscuros). El clic y la barra espaciadora siguen siendo los de una celda con casilla."""

    ICON_SIZE = 18

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex | QPersistentModelIndex) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style() if opt.widget else QApplication.style()
        box = style.subElementRect(QStyle.SE_ItemViewItemCheckIndicator, opt, opt.widget)
        checked = opt.checkState == Qt.Checked
        opt.features &= ~QStyleOptionViewItem.HasCheckIndicator
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        mode = (QIcon.Disabled if not opt.state & QStyle.State_Enabled
                else QIcon.Selected if opt.state & QStyle.State_Selected else QIcon.Normal)
        side = self.ICON_SIZE
        target = QRect(0, 0, side, side)
        target.moveCenter(box.center())
        icon("square-check" if checked else "square").paint(
            painter, target, Qt.AlignCenter, mode)

    def sizeHint(self, option: QStyleOptionViewItem,
                 index: QModelIndex | QPersistentModelIndex) -> QSize:
        return QSize(self.ICON_SIZE + 12, super().sizeHint(option, index).height())


class TransferLinkDialog(QDialog):
    """Elige el movimiento que es el otro lado de la transferencia de `tx`.

    La tabla se recalcula con `find_transfer_candidates` al cambiar el margen de días, el límite
    de fecha o el texto (este último con una pequeña espera). Al aceptar con un importe que no es
    exactamente el opuesto se pide confirmación.
    """

    COL_DATE, COL_ACCOUNT, COL_CONCEPT, COL_AMOUNT, COL_DIFF = range(5)

    def __init__(self, tx: Transaction, db_path: Path | str | None = None,
                 parent: QWidget | None = None, *,
                 accounts: Mapping[int, str] | None = None) -> None:
        super().__init__(parent)
        self._tx = tx
        self._db_path = db_path
        self._accounts = dict(accounts or {})
        self._candidates: list[TransferCandidate] = []
        self.setWindowTitle(self.tr("Vincular con otro movimiento"))
        self.resize(860, 520)

        # --- movimiento de origen
        self.date_label = QLabel(format_date(tx.op_date[:10]))
        self.account_label = QLabel(self._accounts.get(tx.account_id, ""))
        self.concept_label = QLabel(tx.display_concept)
        self.concept_label.setWordWrap(True)
        self.concept_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.amount_label = QLabel(format_money(tx.amount_cents))
        font = self.amount_label.font()
        font.setBold(True)
        self.amount_label.setFont(font)
        info = QFormLayout()
        info.addRow(self.tr("Fecha:"), self.date_label)
        info.addRow(self.tr("Cuenta:"), self.account_label)
        info.addRow(self.tr("Concepto:"), self.concept_label)
        info.addRow(self.tr("Importe:"), self.amount_label)

        hint = QLabel(self.tr(
            "Elige el movimiento de otra cuenta que es el otro lado de esta transferencia. "
            "Los de importe exactamente opuesto salen primero y en negrita."))
        hint.setWordWrap(True)
        set_message_style(hint, "muted")

        # --- filtros
        self.days_spin = QSpinBox()
        self.days_spin.setRange(0, MAX_DAYS)
        self.days_spin.setValue(TRANSFER_MATCH_DAYS)
        self.days_spin.setSuffix(self.tr(" días"))
        self.no_limit_check = QCheckBox(self.tr("Sin límite de fecha"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(self.tr("Buscar en el concepto o las notas…"))
        self.search_edit.setClearButtonEnabled(True)
        filters = QHBoxLayout()
        filters.addWidget(QLabel(self.tr("Margen de días:")))
        filters.addWidget(self.days_spin)
        filters.addWidget(self.no_limit_check)
        filters.addSpacing(12)
        filters.addWidget(self.search_edit, 1)

        # --- tabla
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([
            self.tr("Fecha"), self.tr("Cuenta"), self.tr("Concepto"), self.tr("Importe"),
            self.tr("Diferencia")])
        _setup_table(self.table)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(self.COL_CONCEPT, QHeaderView.Stretch)
        self.empty_label = QLabel(self.tr("No hay movimientos que encajen con estos filtros"))
        self.empty_label.setWordWrap(True)
        set_message_style(self.empty_label, "muted")

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok_button: QPushButton = self.buttons.button(QDialogButtonBox.Ok)
        self.ok_button.setText(self.tr("Vincular"))
        self.ok_button.setIcon(icon("link"))
        self.buttons.button(QDialogButtonBox.Cancel).setText(self.tr("Cancelar"))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(info)
        layout.addWidget(hint)
        layout.addLayout(filters)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.buttons)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(TEXT_DELAY_MS)
        self._timer.timeout.connect(self.refresh)
        self.days_spin.valueChanged.connect(lambda _v: self.refresh())
        self.no_limit_check.toggled.connect(self._limit_toggled)
        self.search_edit.textChanged.connect(lambda _t: self._timer.start())
        self.table.itemSelectionChanged.connect(self._update_ok)
        self.table.itemDoubleClicked.connect(lambda _i: self.accept())
        theme_manager().theme_changed.connect(self._on_theme_changed)
        self.refresh()

    # ----------------------------------------------------------- candidatos
    def _limit_toggled(self, checked: bool) -> None:
        self.days_spin.setEnabled(not checked)
        self.refresh()

    def days(self) -> int | None:
        """Margen de días en uso (None = sin límite de fecha)."""
        return None if self.no_limit_check.isChecked() else self.days_spin.value()

    def refresh(self) -> None:
        """Vuelve a buscar candidatos con los filtros actuales, conservando la fila elegida."""
        self._timer.stop()
        keep = self.selected_transaction_id()
        with open_db(self._db_path) as conn:
            self._candidates = find_transfer_candidates(
                conn, self._tx.id, days=self.days(),
                text=self.search_edit.text().strip() or None)
        self._fill(keep)

    def _fill(self, keep: int | None) -> None:
        theme = current_theme()
        self.table.setUpdatesEnabled(False)
        self.table.clearSelection()
        self.table.setRowCount(len(self._candidates))
        select_row = -1
        for row, cand in enumerate(self._candidates):
            tx = cand.transaction
            cells = [
                format_date(tx.op_date[:10]),
                self._accounts.get(tx.account_id, ""),
                tx.display_concept,
                format_money(tx.amount_cents),
                format_money(cand.amount_diff_cents),
            ]
            for col, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                cell.setData(ID_ROLE, tx.id)
                if col in (self.COL_AMOUNT, self.COL_DIFF):
                    _right(cell)
                if col == self.COL_AMOUNT:
                    cell.setForeground(_amount_brush(tx.amount_cents))
                if cand.exact:
                    bold = cell.font()
                    bold.setBold(True)
                    cell.setFont(bold)
                    if col == self.COL_DIFF:
                        cell.setIcon(icon("circle-check", theme.success))
                        cell.setToolTip(self.tr("Importe exactamente opuesto"))
                elif col == self.COL_DIFF:
                    cell.setToolTip(self.tr("Diferencia de importe: {}; días de diferencia: {}")
                                    .format(text, cand.days_diff))
                self.table.setItem(row, col, cell)
            if tx.id == keep:
                select_row = row
        if select_row >= 0:
            self.table.selectRow(select_row)
        self.table.setUpdatesEnabled(True)
        self.empty_label.setVisible(not self._candidates)
        self.table.setVisible(bool(self._candidates))
        self._update_ok()

    def _on_theme_changed(self, *_args: object) -> None:
        theme = current_theme()
        for row, cand in enumerate(self._candidates):
            amount = self.table.item(row, self.COL_AMOUNT)
            if amount is not None:
                amount.setForeground(_amount_brush(cand.transaction.amount_cents))
            diff = self.table.item(row, self.COL_DIFF)
            if diff is not None and cand.exact:
                diff.setIcon(icon("circle-check", theme.success))

    # ------------------------------------------------------------ elección
    def _update_ok(self) -> None:
        self.ok_button.setEnabled(self.selected_transaction_id() is not None)

    def selected_candidate(self) -> TransferCandidate | None:
        row = self.table.currentRow()
        if row < 0 or not self.table.selectionModel().isRowSelected(row):
            return None
        return self._candidates[row] if row < len(self._candidates) else None

    def selected_transaction_id(self) -> int | None:
        """Id del movimiento elegido, o None si no hay fila seleccionada."""
        cand = self.selected_candidate()
        return cand.transaction.id if cand is not None else None

    def accept(self) -> None:
        cand = self.selected_candidate()
        if cand is None:
            return
        if not cand.exact and not messages.confirm(
                self, self.tr("Vincular con otro movimiento"),
                self.tr("Los importes no coinciden (diferencia {}). "
                        "¿Vincular de todas formas?").format(format_money(cand.amount_diff_cents))):
            return
        super().accept()


class TransferSuggestionsDialog(QDialog):
    """Revisa las parejas propuestas: una fila por pareja con su casilla (marcada solo si la
    pareja es única). No deja vincular si dos marcadas comparten un movimiento."""

    COL_CHECK, COL_DATE, COL_OUT_ACCOUNT, COL_OUT_CONCEPT, COL_IN_ACCOUNT, COL_IN_CONCEPT, \
        COL_AMOUNT = range(7)

    def __init__(self, suggestions: Sequence[TransferSuggestion],
                 parent: QWidget | None = None, *,
                 accounts: Mapping[int, str] | None = None) -> None:
        super().__init__(parent)
        self._suggestions = list(suggestions)
        self._accounts = dict(accounts or {})
        self.setWindowTitle(self.tr("Buscar transferencias"))
        self.resize(1000, 460)

        self.intro_label = QLabel(self.tr(
            "Estas parejas tienen la misma fecha e importes opuestos en cuentas distintas. "
            "Marca las que quieras vincular; las que tienen un aviso no vienen marcadas."))
        self.intro_label.setWordWrap(True)
        self.empty_label = QLabel(self.tr(
            "No se han encontrado transferencias entre cuentas del mismo día"))
        self.empty_label.setWordWrap(True)
        set_message_style(self.empty_label, "muted")

        self.table = QTableWidget(len(self._suggestions), 7)
        self.table.setHorizontalHeaderLabels([
            "", self.tr("Fecha"), self.tr("Cuenta de salida"), self.tr("Concepto de salida"),
            self.tr("Cuenta de entrada"), self.tr("Concepto de entrada"), self.tr("Importe")])
        _setup_table(self.table)
        self.table.setItemDelegateForColumn(self.COL_CHECK, CheckIconDelegate(self.table))
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(self.COL_OUT_CONCEPT, QHeaderView.Stretch)
        header.setSectionResizeMode(self.COL_IN_CONCEPT, QHeaderView.Stretch)
        self._fill()

        self.check_all_button = make_button(self.tr("Marcar todas"), "square-check")
        self.uncheck_all_button = make_button(self.tr("Desmarcar todas"), "square")
        tools = QHBoxLayout()
        tools.addWidget(self.check_all_button)
        tools.addWidget(self.uncheck_all_button)
        tools.addStretch(1)

        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        set_message_style(self.error_label, "error")

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok_button: QPushButton = self.buttons.button(QDialogButtonBox.Ok)
        self.ok_button.setText(self.tr("Vincular las marcadas"))
        self.ok_button.setIcon(icon("link"))
        self.cancel_button: QPushButton = self.buttons.button(QDialogButtonBox.Cancel)
        self.cancel_button.setText(self.tr("Cancelar") if self._suggestions
                                   else self.tr("Cerrar"))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.intro_label)
        layout.addWidget(self.empty_label, 1, Qt.AlignTop)
        layout.addLayout(tools)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.error_label)
        layout.addWidget(self.buttons)

        has_rows = bool(self._suggestions)
        self.intro_label.setVisible(has_rows)
        self.empty_label.setVisible(not has_rows)
        self.table.setVisible(has_rows)
        self.check_all_button.setVisible(has_rows)
        self.uncheck_all_button.setVisible(has_rows)
        self.error_label.setVisible(False)
        if not has_rows:
            self.resize(560, 180)

        self.check_all_button.clicked.connect(lambda: self._set_all(Qt.Checked))
        self.uncheck_all_button.clicked.connect(lambda: self._set_all(Qt.Unchecked))
        self.table.itemChanged.connect(lambda _i: self._update_state())
        theme_manager().theme_changed.connect(self._on_theme_changed)
        self._update_state()

    # --------------------------------------------------------------- filas
    def _fill(self) -> None:
        self.table.blockSignals(True)
        for row, sug in enumerate(self._suggestions):
            out, inn = sug.out_tx, sug.in_tx
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            check.setCheckState(Qt.Checked if sug.unique else Qt.Unchecked)
            self.table.setItem(row, self.COL_CHECK, check)
            cells = {
                self.COL_DATE: format_date(out.op_date[:10]),
                self.COL_OUT_ACCOUNT: self._accounts.get(out.account_id, ""),
                self.COL_OUT_CONCEPT: out.display_concept,
                self.COL_IN_ACCOUNT: self._accounts.get(inn.account_id, ""),
                self.COL_IN_CONCEPT: inn.display_concept,
                self.COL_AMOUNT: format_money(inn.amount_cents),
            }
            for col, text in cells.items():
                cell = QTableWidgetItem(text)
                if col == self.COL_AMOUNT:
                    _right(cell)
                if not sug.unique:
                    cell.setToolTip(self.tr("Hay varias parejas posibles para este movimiento"))
                self.table.setItem(row, col, cell)
            if not sug.unique:
                check.setToolTip(self.tr("Hay varias parejas posibles para este movimiento"))
        self.table.blockSignals(False)
        self._paint_warnings()

    def _paint_warnings(self) -> None:
        """Icono de aviso (color «warning» del tema) en la fecha de las parejas ambiguas."""
        warning = icon("circle-alert", current_theme().warning)
        for row, sug in enumerate(self._suggestions):
            item = self.table.item(row, self.COL_DATE)
            if item is not None and not sug.unique:
                item.setIcon(warning)

    def _on_theme_changed(self, *_args: object) -> None:
        self._paint_warnings()

    def _set_all(self, state: Qt.CheckState) -> None:
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            self.table.item(row, self.COL_CHECK).setCheckState(state)
        self.table.blockSignals(False)
        self._update_state()

    # ------------------------------------------------------------ elección
    def checked_rows(self) -> list[int]:
        return [r for r in range(self.table.rowCount())
                if self.table.item(r, self.COL_CHECK).checkState() == Qt.Checked]

    def selected_pairs(self) -> list[tuple[int, int]]:
        """Parejas marcadas como ``(id de la salida, id de la entrada)``."""
        return [(self._suggestions[r].out_tx.id, self._suggestions[r].in_tx.id)
                for r in self.checked_rows()]

    def has_conflict(self) -> bool:
        """True si dos parejas marcadas comparten un movimiento."""
        seen: set[int] = set()
        for out_id, in_id in self.selected_pairs():
            if out_id in seen or in_id in seen:
                return True
            seen.update((out_id, in_id))
        return False

    def _update_state(self) -> None:
        conflict = self.has_conflict()
        self.error_label.setText(self.tr(
            "Hay dos parejas marcadas que comparten un movimiento: desmarca una de ellas "
            "para poder vincular.") if conflict else "")
        self.error_label.setVisible(conflict)
        self.ok_button.setEnabled(bool(self.checked_rows()) and not conflict)

    def accept(self) -> None:
        if self.ok_button.isEnabled():
            super().accept()
