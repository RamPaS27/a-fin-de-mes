"""Página «Gastos fijos» y su editor."""
import pytest
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QDialog

from afm.db import fixed, services
from afm.db.connection import connect
from afm.ui import messages
from afm.ui.fixed_dialog import FixedItemDialog
from afm.ui.pages.fixed import FixedPage
from afm.ui.theme import current_theme


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "afm.sqlite"


@pytest.fixture
def conn(db_path):
    c = connect(db_path)
    yield c
    c.close()


@pytest.fixture
def page(qtbot, db_path, conn):
    p = FixedPage(db_path)
    qtbot.addWidget(p)
    p.show()
    return p


def texts(page, row):
    return [page.table.item(row, c).text() for c in range(page.table.columnCount())]


def test_table_columns_and_texts(page, conn, db_path):
    seguros = services.create_category(conn, "Seguros")
    coche = services.create_category(conn, "Coche", parent_id=seguros.id)
    acc = services.create_account(conn, "Nómina")
    fixed.create_fixed_item(conn, "Seguro coche", -45000, [3], category_id=coche.id,
                            account_id=acc.id, day=12)
    fixed.create_fixed_item(conn, "Trimestral", -1000, [1, 4, 7, 10])
    fixed.create_fixed_item(conn, "Sueldo", 200000, range(1, 13))
    page.refresh()
    headers = [page.table.horizontalHeaderItem(c).text() for c in range(7)]
    assert headers == ["Concepto", "Categoría", "Importe", "Meses", "Día", "Cuenta",
                       "Importe anual"]
    assert texts(page, 0) == ["Seguro coche", "Seguros › Coche", "-450,00\u00a0€", "Mar", "12",
                              "Nómina", "-450,00\u00a0€"]
    assert texts(page, 1)[3] == "Todos los meses"  # Sueldo
    assert texts(page, 2)[3:6] == ["Ene, Abr, Jul, Oct", "—", "Cualquiera"]  # Trimestral
    assert texts(page, 2)[6] == "-40,00\u00a0€"
    theme = current_theme()
    assert page.table.item(0, 2).foreground().color() == QColor(theme.expense)
    assert page.table.item(1, 2).foreground().color() == QColor(theme.income)


def test_inactive_is_grey_and_summary_ignores_it(page, conn):
    fixed.create_fixed_item(conn, "Seguro", -12000, [3])
    fixed.create_fixed_item(conn, "Gimnasio", -3000, range(1, 13))
    fixed.create_fixed_item(conn, "Sueldo", 100000, [6, 12])
    off = fixed.create_fixed_item(conn, "Viejo", -50000, [1], active=False)
    page.refresh(off.id)
    row = next(r for r in range(page.table.rowCount()) if texts(page, r)[0] == "Viejo")
    assert page.table.item(row, 2).foreground().color() == QColor(current_theme().text_secondary)
    assert page.expenses_label.text() == (
        "Gastos fijos al año: 480,00\u00a0€ · 40,00\u00a0€ al mes")
    assert page.income_label.text() == "Ingresos fijos al año: 2.000,00\u00a0€"


def test_toggle_and_delete(page, conn, monkeypatch):
    item = fixed.create_fixed_item(conn, "Seguro", -12000, [3])
    page.refresh(item.id)
    assert page.selected_id() == item.id
    page.toggle_active()
    assert fixed.get_fixed_item(conn, item.id).active is False
    page.toggle_active()
    assert fixed.get_fixed_item(conn, item.id).active is True
    asked = []
    monkeypatch.setattr(messages, "confirm", lambda p, t, text: asked.append(text) or False)
    assert page.delete_item() is False
    assert asked and fixed.get_fixed_item(conn, item.id)
    monkeypatch.setattr(messages, "confirm", lambda p, t, text: True)
    assert page.delete_item() is True
    assert fixed.get_fixed_item(conn, item.id) is None
    assert page.table.rowCount() == 0
    assert not page.edit_button.isEnabled()


def test_new_and_edit_through_dialog(page, conn, monkeypatch):
    def fill(self):
        self.concept.setText("Seguro coche")
        self.amount.setText("450,50")
        self.set_months([3])
        self.has_day.setChecked(True)
        self.day.setValue(10)
        return QDialog.Accepted

    monkeypatch.setattr(FixedItemDialog, "exec", fill)
    created = page.new_item()
    assert (created.concept, created.amount_cents, created.month_list, created.day) == (
        "Seguro coche", -45050, [3], 10)

    def change(self):
        self.kind.setCurrentIndex(1)
        self.has_day.setChecked(False)
        return QDialog.Accepted

    monkeypatch.setattr(FixedItemDialog, "exec", change)
    edited = page.edit_item()
    assert edited.id == created.id and edited.amount_cents == 45050 and edited.day is None


def test_dialog_roundtrip_and_validation(qtbot, conn):
    cat = services.create_category(conn, "Seguros")
    acc = services.create_account(conn, "Nómina")
    item = fixed.create_fixed_item(
        conn, "Seguro", -45000, [1, 4], category_id=cat.id, account_id=acc.id, day=5,
        match_text="mapfre", start_month="2026-01", end_month="2027-12", notes="nota")
    dlg = FixedItemDialog(services.list_categories(conn), services.list_accounts(conn), item)
    qtbot.addWidget(dlg)
    assert dlg.item() == item
    dlg.set_months([])
    dlg.accept()
    assert dlg.error.isVisibleTo(dlg) and dlg.result() != QDialog.Accepted
    dlg.set_months([2])
    dlg.amount.setText("abc")
    dlg.accept()
    assert dlg.result() != QDialog.Accepted
    dlg.amount.setText("0")
    dlg.accept()
    assert dlg.result() != QDialog.Accepted
    dlg.amount.setText("10")
    dlg.end.set_value("2025-01")
    dlg.accept()
    assert dlg.result() != QDialog.Accepted
    dlg.end.set_value(None)
    dlg.accept()
    assert dlg.result() == QDialog.Accepted
    assert dlg.item().amount_cents == -1000 and dlg.item().end_month is None


def test_new_dialog_defaults(qtbot):
    dlg = FixedItemDialog([], [])
    qtbot.addWidget(dlg)
    assert dlg.selected_months() == list(range(1, 13))
