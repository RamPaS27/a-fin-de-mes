"""Página «Gastos fijos»: entradas previstas (sobre todo anuales) y su resumen."""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import date
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.analytics import fixed as afixed
from afm.analytics.fixed import (
    OMITIDO,
    PAGADO,
    PENDIENTE,
    VENCIDO,
    Occurrence,
    status_label,
)
from afm.db import fixed, services
from afm.db.fixed import FixedItem
from afm.db.models import Account, Category
from afm.db.taxonomy import category_label
from afm.i18n import format_money
from afm.ui import messages
from afm.ui.dbaccess import open_db
from afm.ui.fixed_dialog import FixedItemDialog, month_abbreviation, month_name
from afm.ui.fixed_link_dialog import (
    FixedLinkDialog,
    FixedSuggestionsDialog,
    expected_text,
    transaction_text,
)
from afm.ui.icons import color_dot_icon
from afm.ui.messages import set_message_style
from afm.ui.theme import current_theme, theme_manager
from afm.ui.widgets.buttons import make_button, page_header

ID_ROLE = Qt.UserRole
COLUMNS = 7  # Concepto, Categoría, Importe, Meses, Día, Cuenta, Importe anual
AMOUNT_COLUMNS = (2, 6)
OCC_COLUMNS = 6  # Mes, Concepto, Fecha esperada, Importe, Estado, Movimiento
OCC_AMOUNT = 3
OCC_STATUS = 4
SUGGESTION_MONTHS = 12  # las sugerencias miran los últimos 12 meses, el actual incluido
OPEN_STATUSES = (PENDIENTE, VENCIDO)
CLOSED_STATUSES = (PAGADO, OMITIDO)


def month_index(month: str) -> int:
    return int(month[:4]) * 12 + int(month[5:7]) - 1


def month_from_index(index: int) -> str:
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def months_text(item: FixedItem, all_months: str) -> str:
    """«Todos los meses», «Mar» o «Ene, Abr, Jul, Oct»."""
    months = item.month_list
    if len(months) == 12:
        return all_months
    return ", ".join(month_abbreviation(m) for m in months)


class FixedPage(QWidget):
    def __init__(self, db_path: Path | str | None = None) -> None:
        super().__init__()
        self.title = self.tr("Gastos fijos")
        self._db_path = db_path
        self._items: list[FixedItem] = []
        self._categories: dict[int, Category] = {}
        self._accounts: dict[int, Account] = {}
        self._occurrences: list[Occurrence] = []
        self._year = date.today().year
        self._rebuilding = False

        self.table = QTableWidget(0, COLUMNS)
        self.table.setHorizontalHeaderLabels([
            self.tr("Concepto"), self.tr("Categoría"), self.tr("Importe"), self.tr("Meses"),
            self.tr("Día"), self.tr("Cuenta"), self.tr("Importe anual")])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.itemDoubleClicked.connect(lambda _i: self.edit_item())

        self.new_button = make_button(self.tr("Nuevo"), "plus", role="primary")
        self.edit_button = make_button(self.tr("Editar"), "pencil")
        self.toggle_button = make_button(self.tr("Activar/Desactivar"), "eye")
        self.delete_button = make_button(self.tr("Borrar"), "trash-2", role="danger")
        self.new_button.clicked.connect(self.new_item)
        self.edit_button.clicked.connect(self.edit_item)
        self.toggle_button.clicked.connect(self.toggle_active)
        self.delete_button.clicked.connect(self.delete_item)
        buttons = QHBoxLayout()
        for b in (self.new_button, self.edit_button, self.toggle_button, self.delete_button):
            buttons.addWidget(b)
        buttons.addStretch(1)

        self.expenses_label = QLabel()
        self.income_label = QLabel()

        # Sugerencias de vínculos
        self.suggest_label = QLabel()
        set_message_style(self.suggest_label, "warning")
        self.suggest_label.setWordWrap(True)
        self.review_button = make_button(self.tr("Revisar…"), "search")
        self.review_button.clicked.connect(self.review_suggestions)
        self.suggest_row = QWidget()
        suggest_layout = QHBoxLayout(self.suggest_row)
        suggest_layout.setContentsMargins(0, 0, 0, 0)
        suggest_layout.addWidget(self.suggest_label, 1)
        suggest_layout.addWidget(self.review_button)

        # Ocurrencias
        self.occurrences_title = QLabel(self.tr("Ocurrencias"))
        title_font = self.occurrences_title.font()
        title_font.setBold(True)
        title_font.setPointSize(title_font.pointSize() + 2)
        self.occurrences_title.setFont(title_font)
        self.filter_label = QLabel()
        set_message_style(self.filter_label, "muted")
        self.prev_year_button = make_button("", "chevron-left",
                                            tooltip=self.tr("Año anterior"))
        self.next_year_button = make_button("", "chevron-right",
                                            tooltip=self.tr("Año siguiente"))
        self.year_label = QLabel()
        year_font = self.year_label.font()
        year_font.setBold(True)
        self.year_label.setFont(year_font)
        self.year_label.setAlignment(Qt.AlignCenter)
        self.year_label.setMinimumWidth(60)
        self.prev_year_button.clicked.connect(lambda: self.set_year(self._year - 1))
        self.next_year_button.clicked.connect(lambda: self.set_year(self._year + 1))
        occ_header = QHBoxLayout()
        occ_header.addWidget(self.occurrences_title)
        occ_header.addWidget(self.filter_label, 1)
        occ_header.addWidget(self.prev_year_button)
        occ_header.addWidget(self.year_label)
        occ_header.addWidget(self.next_year_button)

        self.occurrences_table = QTableWidget(0, OCC_COLUMNS)
        self.occurrences_table.setHorizontalHeaderLabels([
            self.tr("Mes"), self.tr("Concepto"), self.tr("Fecha esperada"), self.tr("Importe"),
            self.tr("Estado"), self.tr("Movimiento")])
        self.occurrences_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.occurrences_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.occurrences_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.occurrences_table.verticalHeader().hide()
        occ_head = self.occurrences_table.horizontalHeader()
        occ_head.setSectionResizeMode(QHeaderView.ResizeToContents)
        occ_head.setSectionResizeMode(1, QHeaderView.Stretch)
        occ_head.setSectionResizeMode(5, QHeaderView.Stretch)
        self.occurrences_table.itemSelectionChanged.connect(self._update_occurrence_buttons)
        self.occurrences_table.setMinimumHeight(140)

        self.link_button = make_button(self.tr("Vincular…"), "link")
        self.skip_button = make_button(self.tr("Omitir este mes"), "x")
        self.unlink_button = make_button(self.tr("Desvincular"), "unlink")
        self.link_button.clicked.connect(self.link_selected)
        self.skip_button.clicked.connect(self.skip_selected)
        self.unlink_button.clicked.connect(self.unlink_selected)
        occ_buttons = QHBoxLayout()
        for b in (self.link_button, self.skip_button, self.unlink_button):
            occ_buttons.addWidget(b)
        occ_buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addWidget(page_header(self.title, "calendar-clock"))
        layout.addLayout(buttons)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.expenses_label)
        layout.addWidget(self.income_label)
        layout.addWidget(self.suggest_row)
        layout.addLayout(occ_header)
        layout.addWidget(self.occurrences_table, 2)
        layout.addLayout(occ_buttons)

        theme_manager().theme_changed.connect(self._on_theme_changed)
        self.refresh()

    def showEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.refresh()

    def _on_theme_changed(self, *_args: object) -> None:
        self.refresh()

    # ------------------------------------------------------------ datos
    def selected_id(self) -> int | None:
        row = self.table.currentRow()
        if row < 0 or self.table.item(row, 0) is None:
            return None
        return self.table.item(row, 0).data(ID_ROLE)

    def refresh(self, select_id: int | None = None) -> None:
        select_id = select_id or self.selected_id()
        with open_db(self._db_path) as conn:
            self._items = fixed.list_fixed_items(conn, include_inactive=True)
            self._categories = {c.id: c for c in services.list_categories(
                conn, include_archived=True)}
            self._accounts = {a.id: a for a in services.list_accounts(conn)}
        theme = current_theme()
        self._rebuilding = True
        try:
            self.table.setRowCount(0)
            for item in self._items:
                self._add_row(item, theme)
                if item.id == select_id:
                    self.table.selectRow(self.table.rowCount() - 1)
        finally:
            self._rebuilding = False
        self._update_summary()
        self._update_buttons()
        self.refresh_occurrences()
        self.refresh_suggestions()

    def _on_selection_changed(self) -> None:
        if self._rebuilding:
            return
        self._update_buttons()
        self.refresh_occurrences()

    def _add_row(self, item: FixedItem, theme) -> None:  # type: ignore[no-untyped-def]
        row = self.table.rowCount()
        self.table.insertRow(row)
        category = self._categories.get(item.category_id) if item.category_id else None
        account = self._accounts.get(item.account_id) if item.account_id else None
        cells = [
            item.concept,
            category_label(category, self._categories) if category else "",
            format_money(item.amount_cents),
            months_text(item, self.tr("Todos los meses")),
            str(item.day) if item.day else "—",
            account.name if account else self.tr("Cualquiera"),
            format_money(fixed.annual_cents(item)),
        ]
        grey = QBrush(QColor(theme.text_secondary))
        for col, text in enumerate(cells):
            cell = QTableWidgetItem(text)
            cell.setData(ID_ROLE, item.id)
            if col in AMOUNT_COLUMNS:
                cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                color = theme.income if item.amount_cents > 0 else theme.expense
                cell.setForeground(QBrush(QColor(color)))
            if col == 1 and category:
                cell.setIcon(color_dot_icon(category.color))
            if not item.active:
                cell.setForeground(grey)
            if col == 4:
                cell.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, col, cell)

    def _update_summary(self) -> None:
        active = [i for i in self._items if i.active]
        expenses = -sum(fixed.annual_cents(i) for i in active if i.amount_cents < 0)
        income = sum(fixed.annual_cents(i) for i in active if i.amount_cents > 0)
        monthly = (expenses + 6) // 12  # redondeo al céntimo más cercano
        self.expenses_label.setText(self.tr("Gastos fijos al año: {} · {} al mes").format(
            format_money(expenses), format_money(monthly)))
        self.income_label.setText(self.tr("Ingresos fijos al año: {}").format(
            format_money(income)))

    def _update_buttons(self) -> None:
        has = self.selected_id() is not None
        for b in (self.edit_button, self.toggle_button, self.delete_button):
            b.setEnabled(has)

    def _selected_item(self) -> FixedItem | None:
        item_id = self.selected_id()
        return next((i for i in self._items if i.id == item_id), None)

    def _report(self, error: Exception) -> None:
        messages.warn(self, self.tr("No se ha podido completar la operación"), str(error))

    # ---------------------------------------------------------- acciones
    def _dialog(self, item: FixedItem | None) -> FixedItemDialog:
        return FixedItemDialog(list(self._categories.values()), list(self._accounts.values()),
                               item, self)

    def new_item(self) -> FixedItem | None:
        dlg = self._dialog(None)
        if dlg.exec() != FixedItemDialog.Accepted:
            return None
        v = dlg.item()
        try:
            with open_db(self._db_path) as conn:
                created = fixed.create_fixed_item(
                    conn, v.concept, v.amount_cents, v.months, category_id=v.category_id,
                    account_id=v.account_id, day=v.day, match_text=v.match_text,
                    start_month=v.start_month, end_month=v.end_month, active=v.active,
                    notes=v.notes)
        except (ValueError, sqlite3.Error) as e:
            self._report(e)
            return None
        self.refresh(created.id)
        return created

    def edit_item(self) -> FixedItem | None:
        current = self._selected_item()
        if current is None:
            return None
        dlg = self._dialog(current)
        if dlg.exec() != FixedItemDialog.Accepted:
            return None
        return self._save(dlg.item())

    def _save(self, item: FixedItem) -> FixedItem | None:
        try:
            with open_db(self._db_path) as conn:
                saved = fixed.update_fixed_item(conn, item)
        except (ValueError, sqlite3.Error) as e:
            self._report(e)
            return None
        self.refresh(saved.id)
        return saved

    def toggle_active(self) -> FixedItem | None:
        current = self._selected_item()
        if current is None:
            return None
        return self._save(replace(current, active=not current.active))

    def delete_item(self) -> bool:
        current = self._selected_item()
        if current is None:
            return False
        if not messages.confirm(
                self, self.tr("Borrar gasto fijo"),
                self.tr("¿Borrar «{}»? Se perderán sus vínculos con movimientos; los "
                        "movimientos no se tocan.").format(current.concept)):
            return False
        try:
            with open_db(self._db_path) as conn:
                fixed.delete_fixed_item(conn, current.id)
        except sqlite3.Error as e:
            self._report(e)
            return False
        self.refresh()
        return True

    # ------------------------------------------------------- ocurrencias
    def set_year(self, year: int) -> None:
        self._year = year
        self.refresh_occurrences()

    def refresh_occurrences(self) -> None:
        """Rellena la tabla con las ocurrencias del año: las del gasto fijo seleccionado o,
        sin selección, las de todos."""
        item_id = self.selected_id()
        selected = self._selected_occurrence()
        keep = (selected.item.id, selected.period) if selected else None
        with open_db(self._db_path) as conn:
            occs = afixed.occurrences(conn, f"{self._year}-01", f"{self._year}-12")
        if item_id is not None:
            occs = [o for o in occs if o.item.id == item_id]
        self._occurrences = occs
        theme = current_theme()
        table = self.occurrences_table
        table.blockSignals(True)
        table.setRowCount(0)
        for occ in occs:
            self._add_occurrence_row(occ, theme)
        table.blockSignals(False)
        for row, occ in enumerate(occs):
            if (occ.item.id, occ.period) == keep:
                table.selectRow(row)
                break
        self.year_label.setText(str(self._year))
        current = self._selected_item()
        self.filter_label.setText(
            f"«{current.concept}»" if current
            else self.tr("Todos los gastos fijos"))
        self._update_occurrence_buttons()

    def _add_occurrence_row(self, occ: Occurrence, theme) -> None:  # type: ignore[no-untyped-def]
        table = self.occurrences_table
        row = table.rowCount()
        table.insertRow(row)
        cells = [
            month_name(int(occ.period[5:7])),
            occ.item.concept,
            expected_text(occ),
            format_money(occ.amount_cents),
            status_label(occ.status),
            transaction_text(occ.transaction) if occ.transaction is not None else "",
        ]
        status_color = {PAGADO: theme.success, VENCIDO: theme.error}.get(
            occ.status, theme.text_secondary)
        for col, text in enumerate(cells):
            cell = QTableWidgetItem(text)
            if col == OCC_AMOUNT:
                cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                cell.setForeground(QBrush(QColor(
                    theme.income if occ.amount_cents > 0 else theme.expense)))
            elif col == OCC_STATUS:
                cell.setForeground(QBrush(QColor(status_color)))
            table.setItem(row, col, cell)

    def _selected_occurrence(self) -> Occurrence | None:
        row = self.occurrences_table.currentRow()
        if row < 0 or row >= len(self._occurrences):
            return None
        if not self.occurrences_table.selectionModel().isRowSelected(row):
            return None
        return self._occurrences[row]

    def _update_occurrence_buttons(self) -> None:
        occ = self._selected_occurrence()
        is_open = occ is not None and occ.status in OPEN_STATUSES
        is_closed = occ is not None and occ.status in CLOSED_STATUSES
        self.link_button.setEnabled(is_open)
        self.skip_button.setEnabled(is_open)
        self.unlink_button.setEnabled(is_closed)

    def _change(self, action) -> bool:  # type: ignore[no-untyped-def]
        """Ejecuta `action(conn)`; los ValueError se muestran y no cambian nada."""
        try:
            with open_db(self._db_path) as conn:
                action(conn)
        except (ValueError, sqlite3.Error) as e:
            self._report(e)
            return False
        self.refresh()
        return True

    def link_selected(self) -> bool:
        occ = self._selected_occurrence()
        if occ is None or occ.status not in OPEN_STATUSES:
            return False
        with open_db(self._db_path) as conn:
            candidates = afixed.find_candidates(conn, occ.item, occ.period, limit=20)
            accounts = {a.id: a.name for a in services.list_accounts(conn)}
        dlg = FixedLinkDialog(occ, candidates, self, accounts=accounts)
        if dlg.exec() != FixedLinkDialog.Accepted:
            return False
        tx_id = dlg.selected_transaction_id()
        if tx_id is None:
            return False
        return self._change(
            lambda conn: fixed.link_occurrence(conn, occ.item.id, occ.period, tx_id))

    def skip_selected(self) -> bool:
        occ = self._selected_occurrence()
        if occ is None or occ.status not in OPEN_STATUSES:
            return False
        return self._change(lambda conn: fixed.skip_occurrence(conn, occ.item.id, occ.period))

    def unlink_selected(self) -> bool:
        occ = self._selected_occurrence()
        if occ is None or occ.status not in CLOSED_STATUSES:
            return False
        return self._change(lambda conn: fixed.unlink_occurrence(conn, occ.item.id, occ.period))

    # ------------------------------------------------------- sugerencias
    def _suggestion_range(self) -> tuple[str, str]:
        today = date.today()
        last = today.year * 12 + today.month - 1
        return month_from_index(last - (SUGGESTION_MONTHS - 1)), month_from_index(last)

    def refresh_suggestions(self) -> None:
        """Muestra u oculta el aviso de movimientos que podrían corresponder a gastos fijos."""
        since, until = self._suggestion_range()
        with open_db(self._db_path) as conn:
            suggestions = afixed.suggest_links(conn, since, until)
        count = len({occ.item.id for occ, _cands in suggestions})
        self.suggest_label.setText(self.tr(
            "Hay %n gasto(s) fijo(s) con movimientos que podrían corresponderles", "", count))
        self.suggest_row.setVisible(count > 0)

    def review_suggestions(self) -> int:
        """Abre la revisión de sugerencias y vincula solo lo que el usuario marque. Devuelve
        cuántas ocurrencias se han vinculado."""
        since, until = self._suggestion_range()
        with open_db(self._db_path) as conn:
            suggestions = afixed.suggest_links(conn, since, until)
        if not suggestions:
            self.refresh_suggestions()
            return 0
        dlg = FixedSuggestionsDialog(suggestions, self)
        if dlg.exec() != FixedSuggestionsDialog.Accepted:
            return 0
        done = 0
        errors: list[str] = []
        with open_db(self._db_path) as conn:
            for occ, tx_id in dlg.selected_links():
                try:
                    fixed.link_occurrence(conn, occ.item.id, occ.period, tx_id)
                    done += 1
                except (ValueError, sqlite3.Error) as e:
                    errors.append(f"{occ.item.concept} ({occ.period}): {e}")
        if errors:
            messages.warn(self, self.tr("No se ha podido completar la operación"),
                          "\n".join(errors))
        self.refresh()
        return done
