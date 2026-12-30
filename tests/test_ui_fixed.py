"""Página «Gastos fijos» y su editor."""
from datetime import date

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QDialog

from afm.analytics.fixed import find_candidates, occurrences
from afm.db import fixed, services
from afm.db.connection import connect
from afm.db.models import NewTransaction
from afm.db.transactions import get_transaction, insert_transaction
from afm.ui import messages
from afm.ui.fixed_dialog import FixedItemDialog
from afm.ui.fixed_link_dialog import FixedLinkDialog, FixedSuggestionsDialog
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


# ------------------------------------------------------------ ocurrencias
@pytest.fixture
def acc(conn):
    return services.create_account(conn, "Nómina")


@pytest.fixture
def add(conn, acc):
    imp = services.create_import(conn, account_id=acc.id, filename="a.csv", file_sha256="x")
    counter = iter(range(1, 1000))

    def _add(op_date, cents, concept="RECIBO", category_id=None):
        tx_id = insert_transaction(conn, NewTransaction(
            acc.id, imp.id, op_date, cents, concept, "{}", f"k{next(counter)}"))
        if category_id is not None:
            from afm.db.transactions import update_transaction
            update_transaction(conn, tx_id, category_id=category_id)
        return tx_id

    return _add


def occ_texts(page, row):
    table = page.occurrences_table
    return [table.item(row, c).text() for c in range(table.columnCount())]


def select_occurrence(page, concept, month):
    for row in range(page.occurrences_table.rowCount()):
        if occ_texts(page, row)[:2] == [month, concept]:
            page.occurrences_table.selectRow(row)
            return
    raise AssertionError((concept, month))


def current_occurrence(conn, item, period):
    return next(o for o in occurrences(conn, period, period) if o.item.id == item.id)


def test_occurrences_table_states_and_filter(page, conn, add):
    seguro = fixed.create_fixed_item(conn, "Seguro coche", -45000, [3], day=12)
    gym = fixed.create_fixed_item(conn, "Gimnasio", -3000, [3, 4])
    tx = add("2020-03-13", -45000, "MAPFRE SEGURO")
    fixed.link_occurrence(conn, seguro.id, "2020-03", tx)
    fixed.skip_occurrence(conn, gym.id, "2020-04")
    page.set_year(2020)
    table = page.occurrences_table
    assert page.year_label.text() == "2020"
    assert [table.horizontalHeaderItem(c).text() for c in range(6)] == [
        "Mes", "Concepto", "Fecha esperada", "Importe", "Estado", "Movimiento"]
    assert table.rowCount() == 3
    assert occ_texts(page, 0) == ["Marzo", "Seguro coche", "12/3/20", "-450,00\u00a0€", "Pagado",
                                  "13/3/20 · MAPFRE SEGURO · -450,00\u00a0€"]
    assert occ_texts(page, 1) == ["Marzo", "Gimnasio", "≈ 15/3/20", "-30,00\u00a0€", "Vencido", ""]
    assert occ_texts(page, 2)[4] == "Omitido"
    theme = current_theme()
    assert table.item(0, 3).foreground().color() == QColor(theme.expense)
    assert table.item(0, 4).foreground().color() == QColor(theme.success)
    assert table.item(1, 4).foreground().color() == QColor(theme.error)
    assert table.item(2, 4).foreground().color() == QColor(theme.text_secondary)
    # Un año futuro: pendientes
    page.set_year(2099)
    assert occ_texts(page, 0)[4] == "Pendiente"
    assert page.occurrences_table.item(0, 4).foreground().color() == QColor(theme.text_secondary)
    # Filtro por el gasto fijo seleccionado
    page.set_year(2020)
    page.refresh(gym.id)
    assert [occ_texts(page, r)[1] for r in range(table.rowCount())] == ["Gimnasio", "Gimnasio"]
    page.table.clearSelection()
    page.table.setCurrentCell(-1, -1)
    page.refresh_occurrences()
    assert table.rowCount() == 3
    # El año por defecto es el actual y los botones lo cambian
    assert FixedPage(None).year_label.text() == str(date.today().year)
    page.prev_year_button.click()
    page.next_year_button.click()
    page.next_year_button.click()
    assert page.year_label.text() == "2021"


def test_buttons_follow_status(page, conn, add):
    item = fixed.create_fixed_item(conn, "Seguro", -45000, [3, 4, 5], day=12)
    fixed.link_occurrence(conn, item.id, "2020-04", add("2020-04-12", -45000))
    fixed.skip_occurrence(conn, item.id, "2020-05")
    page.set_year(2020)
    buttons = (page.link_button, page.skip_button, page.unlink_button)
    assert [b.isEnabled() for b in buttons] == [False, False, False]
    select_occurrence(page, "Seguro", "Marzo")
    assert [b.isEnabled() for b in buttons] == [True, True, False]
    select_occurrence(page, "Seguro", "Abril")
    assert [b.isEnabled() for b in buttons] == [False, False, True]
    select_occurrence(page, "Seguro", "Mayo")
    assert [b.isEnabled() for b in buttons] == [False, False, True]


def test_link_from_dialog_pays_and_assigns_category(page, conn, add, monkeypatch):
    seguros = services.create_category(conn, "Seguros")
    item = fixed.create_fixed_item(conn, "Seguro coche", -45000, [3], day=12,
                                   category_id=seguros.id)
    add("2020-03-12", -9000, "OTRA COSA")  # fuera de la tolerancia de importe
    tx = add("2020-03-14", -45500, "MAPFRE SEGURO COCHE")
    page.set_year(2020)
    select_occurrence(page, "Seguro coche", "Marzo")
    seen = {}

    def choose(self):
        seen["table_rows"] = self.table.rowCount()
        seen["text"] = [self.concept_label.text(), self.month_label.text(),
                        self.date_label.text(), self.amount_label.text()]
        seen["row"] = [self.table.item(0, c).text() for c in range(6)]
        seen["bold"] = self.table.item(0, 2).font().bold()
        seen["id"] = self.selected_transaction_id()
        return QDialog.Accepted

    monkeypatch.setattr(FixedLinkDialog, "exec", choose)
    assert page.link_selected() is True
    assert seen["table_rows"] == 1 and seen["id"] == tx and seen["bold"]
    assert seen["text"] == ["Seguro coche", "Marzo 2020", "12/3/20", "-450,00\u00a0€"]
    assert seen["row"] == ["14/3/20", "Nómina", "MAPFRE SEGURO COCHE", "-455,00\u00a0€",
                           "5,00\u00a0€", "2"]
    assert occ_texts(page, 0)[4] == "Pagado"
    assert occ_texts(page, 0)[3] == "-455,00\u00a0€"
    assert get_transaction(conn, tx).category_id == seguros.id
    assert current_occurrence(conn, item, "2020-03").status == "pagado"


def test_link_dialog_without_candidates_and_cancel(page, conn, qtbot, monkeypatch):
    item = fixed.create_fixed_item(conn, "Seguro", -45000, [3], day=12)
    occ = current_occurrence(conn, item, "2020-03")
    dlg = FixedLinkDialog(occ, find_candidates(conn, item, "2020-03", limit=20))
    qtbot.addWidget(dlg)
    dlg.show()
    assert dlg.empty_label.isVisible()
    assert dlg.empty_label.text() == "No hay movimientos que encajen con este gasto fijo"
    assert not dlg.ok_button.isEnabled() and dlg.selected_transaction_id() is None
    page.set_year(2020)
    select_occurrence(page, "Seguro", "Marzo")
    monkeypatch.setattr(FixedLinkDialog, "exec", lambda self: QDialog.Rejected)
    assert page.link_selected() is False
    assert occ_texts(page, 0)[4] == "Vencido"


def test_link_dialog_marks_text_matches(conn, add, qtbot):
    cat = services.create_category(conn, "Seguros")
    item = fixed.create_fixed_item(conn, "Mapfre", -45000, [3], day=12, category_id=cat.id)
    other = add("2020-03-12", -45000, "RECIBO GENERICO", category_id=cat.id)
    text = add("2020-03-12", -45000, "MAPFRE")
    cands = find_candidates(conn, item, "2020-03", limit=20)
    dlg = FixedLinkDialog(occurrences(conn, "2020-03", "2020-03")[0], cands)
    qtbot.addWidget(dlg)
    assert [dlg.table.item(r, 0).data(Qt.UserRole) for r in range(2)] == [text, other]
    assert not dlg.table.item(0, 2).icon().isNull() and dlg.table.item(0, 2).font().bold()
    assert dlg.table.item(1, 2).icon().isNull() and not dlg.table.item(1, 2).font().bold()
    assert dlg.ok_button.isEnabled() and dlg.selected_transaction_id() == text
    dlg.table.clearSelection()
    dlg.table.setCurrentCell(-1, -1)
    assert not dlg.ok_button.isEnabled() and dlg.selected_transaction_id() is None


def test_link_error_is_shown(page, conn, add, monkeypatch):
    item = fixed.create_fixed_item(conn, "Seguro", -45000, [3], day=12)
    tx = add("2020-03-12", -45000)
    page.set_year(2020)
    select_occurrence(page, "Seguro", "Marzo")
    fixed.link_occurrence(conn, item.id, "2020-03", tx)  # la tabla aún no lo sabe
    shown = []
    monkeypatch.setattr(messages, "warn", lambda parent, title, text: shown.append(text))
    monkeypatch.setattr(FixedLinkDialog, "exec", lambda self: QDialog.Accepted)
    monkeypatch.setattr(FixedLinkDialog, "selected_transaction_id", lambda self: tx + 99)
    assert page.link_selected() is False
    assert shown == ["El movimiento no existe"]


def test_skip_and_unlink(page, conn, add):
    item = fixed.create_fixed_item(conn, "Seguro", -45000, [3, 4], day=12)
    tx = add("2020-04-12", -45000)
    fixed.link_occurrence(conn, item.id, "2020-04", tx)
    page.set_year(2020)
    select_occurrence(page, "Seguro", "Marzo")
    assert page.skip_selected() is True
    assert occ_texts(page, 0)[4] == "Omitido"
    assert fixed.get_link(conn, item.id, "2020-03").transaction_id is None
    select_occurrence(page, "Seguro", "Marzo")
    assert page.unlink_selected() is True
    assert occ_texts(page, 0)[4] == "Vencido"
    assert fixed.get_link(conn, item.id, "2020-03") is None
    select_occurrence(page, "Seguro", "Abril")
    assert page.unlink_selected() is True
    assert occ_texts(page, 1)[4:] == ["Vencido", ""]
    assert fixed.linked_transaction_ids(conn) == set()
    assert get_transaction(conn, tx) is not None  # el movimiento no se toca


def suggestion_setup(conn, add):
    today = date.today()
    day = min(today.day, 28)
    item = fixed.create_fixed_item(conn, "Gimnasio", -3000, [today.month], day=day)
    iso = today.replace(day=day).isoformat()
    return item, add(iso, -3000, "GIMNASIO ALTAFIT"), add(iso, -3100, "GIMNASIO ALTAFIT 2")


def test_suggestions_label_and_review(page, conn, add, monkeypatch):
    page.refresh()
    assert not page.suggest_row.isVisible()
    _item, tx1, _tx2 = suggestion_setup(conn, add)
    fixed.create_fixed_item(conn, "Sin candidatos", -77700, [date.today().month])
    page.refresh()
    assert page.suggest_row.isVisible()
    assert page.suggest_label.text() == (
        "Hay 1 gasto(s) fijo(s) con movimientos que podrían corresponderles")
    assert "color" in page.suggest_label.styleSheet()
    assert page.review_button.text() == "Revisar…"
    seen = {}

    def review(self):
        seen["rows"] = self.table.rowCount()
        seen["checked"] = self.selected_links()
        seen["row"] = [self.table.item(0, c).text() for c in range(4)]
        combo = self.table.cellWidget(0, 4)
        seen["combo"] = [combo.itemText(i) for i in range(combo.count())]
        seen["current"] = combo.currentData()
        seen["ok"] = self.ok_button.isEnabled()
        return QDialog.Rejected

    monkeypatch.setattr(FixedSuggestionsDialog, "exec", review)
    assert page.review_suggestions() == 0
    assert seen["rows"] == 1 and seen["checked"] == [] and not seen["ok"]
    assert seen["row"][1] == "Gimnasio" and seen["row"][3] == "-30,00\u00a0€"
    assert seen["current"] == tx1 and len(seen["combo"]) == 2
    assert seen["combo"][0].endswith(" · GIMNASIO ALTAFIT · -30,00\u00a0€")
    assert fixed.linked_transaction_ids(conn) == set()  # nada se vincula sin confirmar


def test_suggestions_dialog_links_only_checked(page, conn, add, monkeypatch):
    item, _tx1, tx2 = suggestion_setup(conn, add)
    other = fixed.create_fixed_item(conn, "Altafit", -3000, [date.today().month],
                                    day=min(date.today().day, 28))

    def accept(self):
        assert self.table.rowCount() == 2
        assert self.selected_links() == []
        row = next(r for r in range(2) if self.table.item(r, 1).text() == "Gimnasio")
        self.set_checked(row)
        assert self.ok_button.isEnabled()
        self.table.cellWidget(row, 4).setCurrentIndex(1)  # el segundo candidato
        return QDialog.Accepted

    monkeypatch.setattr(FixedSuggestionsDialog, "exec", accept)
    page.refresh()
    assert page.review_suggestions() == 1
    period = date.today().strftime("%Y-%m")
    assert fixed.get_link(conn, item.id, period).transaction_id == tx2
    assert fixed.get_link(conn, other.id, period) is None
    assert fixed.linked_transaction_ids(conn) == {tx2}
    assert page.suggest_label.text().startswith("Hay 1 gasto")  # queda el otro por revisar


def test_suggestions_dialog_widgets(qtbot, conn, add):
    item, tx1, _tx2 = suggestion_setup(conn, add)
    from afm.analytics.fixed import suggest_links
    today = date.today().strftime("%Y-%m")
    dlg = FixedSuggestionsDialog(suggest_links(conn, today, today))
    qtbot.addWidget(dlg)
    assert dlg.table.item(0, 0).checkState() == Qt.Unchecked
    dlg.table.item(0, 0).setCheckState(Qt.Checked)
    assert [(o.item.id, t) for o, t in dlg.selected_links()] == [(item.id, tx1)]
