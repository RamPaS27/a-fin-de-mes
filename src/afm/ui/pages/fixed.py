"""Página «Gastos fijos»: entradas previstas (sobre todo anuales) y su resumen."""
from __future__ import annotations

import sqlite3
from dataclasses import replace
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

from afm.db import fixed, services
from afm.db.fixed import FixedItem
from afm.db.models import Account, Category
from afm.db.taxonomy import category_label
from afm.i18n import format_money
from afm.ui import messages
from afm.ui.dbaccess import open_db
from afm.ui.fixed_dialog import FixedItemDialog, month_abbreviation
from afm.ui.icons import color_dot_icon
from afm.ui.theme import current_theme, theme_manager
from afm.ui.widgets.buttons import make_button, page_header

ID_ROLE = Qt.UserRole
COLUMNS = 7  # Concepto, Categoría, Importe, Meses, Día, Cuenta, Importe anual
AMOUNT_COLUMNS = (2, 6)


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
        self.table.itemSelectionChanged.connect(self._update_buttons)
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

        layout = QVBoxLayout(self)
        layout.addWidget(page_header(self.title, "calendar-clock"))
        layout.addLayout(buttons)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.expenses_label)
        layout.addWidget(self.income_label)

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
        self.table.setRowCount(0)
        for item in self._items:
            self._add_row(item, theme)
            if item.id == select_id:
                self.table.selectRow(self.table.rowCount() - 1)
        self._update_summary()
        self._update_buttons()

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
