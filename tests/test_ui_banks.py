"""Página «Bancos», sus diálogos y las piezas compartidas del mapeo."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from afm.db import services
from afm.db.connection import connect
from afm.ui import messages
from afm.ui.bank_dialogs import AccountDialog, ProfileDialog
from afm.ui.mapping_widgets import (
    column_letter,
    confidence_level,
    format_columns,
    parse_columns,
)
from afm.ui.pages.banks import BanksPage
from afm.ui.workers import TaskRunner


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
    p = BanksPage(db_path)
    qtbot.addWidget(p)
    p.show()
    return p


def select(panel, text):
    for i in range(panel.list.count()):
        if panel.list.item(i).text().startswith(text):
            panel.list.setCurrentRow(i)
            return
    raise AssertionError(text)


def names(panel):
    return [panel.list.item(i).text() for i in range(panel.list.count())]


def answer(monkeypatch, value=True):
    asked = []
    monkeypatch.setattr(messages, "confirm", lambda parent, title, text: asked.append(text) or value)
    return asked


def fake_profile_dialog(monkeypatch, fill):
    def fake_exec(self):
        fill(self)
        self.accept()
        return self.result()

    monkeypatch.setattr(ProfileDialog, "exec", fake_exec)


def basic_profile(dlg, name="Banco Uno"):
    dlg.name_edit.setText(name)
    dlg.role_edits["op_date"].setText("A")
    dlg.role_edits["concept"].setText("B, C")
    dlg.role_edits["amount"].setText("D")
    dlg.role_edits["balance"].setText("E")


# ------------------------------------------------------------------- perfiles
def test_add_profile(page, conn, monkeypatch):
    assert not page.profiles.edit_button.isEnabled() and not page.profiles.delete_button.isEnabled()
    fake_profile_dialog(monkeypatch, lambda d: (
        basic_profile(d), d.sheet_edit.setText("Hoja1"), d.options.header_row.setValue(3),
        d.options.decimal_sep.setCurrentIndex(1),
        d.options.invert_sign.setChecked(True)))
    page.profiles.add_button.click()
    assert names(page.profiles) == ["Banco Uno"]
    p = services.get_profile_by_name(conn, "Banco Uno")
    assert p.mapping["columns"] == {"op_date": 0, "concept": [1, 2], "amount": 3, "balance": 4}
    assert (p.sheet_name, p.header_row, p.decimal_sep, p.thousands_sep) == ("Hoja1", 2, ".", ",")
    assert p.invert_sign and p.amount_mode == "single" and p.date_format == "%d/%m/%Y"
    assert page.profiles.edit_button.isEnabled()  # queda seleccionado


def test_edit_profile_roundtrip(page, conn, monkeypatch):
    fake_profile_dialog(monkeypatch, basic_profile)
    page.profiles.add_button.click()
    original = services.get_profile_by_name(conn, "Banco Uno")

    seen = {}

    def edit(d):
        # el diálogo muestra todo lo guardado
        seen.update(name=d.name_edit.text(), concept=d.role_edits["concept"].text(),
                    header=d.options.header_row.value(), mode=d.options.amount_mode.currentData(),
                    date=d.options.date_format.currentData(), dec=d.options.decimal_sep.currentData())
        d.name_edit.setText("Banco Dos")
        d.options.amount_mode.setCurrentIndex(1)
        d.role_edits["amount"].setText("")
        d.role_edits["debit"].setText("D")
        d.role_edits["credit"].setText("E")
        d.options.date_format.setCurrentIndex(d.options.date_format.findData("%Y-%m-%d"))

    fake_profile_dialog(monkeypatch, edit)
    select(page.profiles, "Banco Uno")
    page.profiles.edit_button.click()
    assert seen == {"name": "Banco Uno", "concept": "B, C", "header": 1, "mode": "single",
                    "date": "%d/%m/%Y", "dec": ","}
    assert names(page.profiles) == ["Banco Dos"]
    p = services.get_profile(conn, original.id)  # el mismo perfil, actualizado
    assert p.name == "Banco Dos" and p.amount_mode == "debit_credit"
    assert p.mapping["columns"]["debit"] == 3 and "amount" not in p.mapping["columns"]
    assert p.date_format == "%Y-%m-%d"
    assert p.header_signature == original.header_signature


def test_profile_dialog_validation(qtbot):
    dlg = ProfileDialog()
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.accept()  # sin nombre
    assert dlg.result() != QDialog.Accepted and "nombre" in dlg.error.text()
    dlg.name_edit.setText("X")
    dlg.accept()  # faltan columnas obligatorias
    assert dlg.result() != QDialog.Accepted and "fecha" in dlg.error.text()
    dlg.role_edits["op_date"].setText("A1")
    dlg.accept()
    assert dlg.result() != QDialog.Accepted and "no válida" in dlg.error.text()
    dlg.role_edits["op_date"].setText("A, B")  # un rol único con dos columnas
    dlg.accept()
    assert dlg.result() != QDialog.Accepted and "una sola columna" in dlg.error.text()
    basic_profile(dlg, "X")
    dlg.accept()
    assert dlg.result() == QDialog.Accepted


def test_duplicate_profile_name_is_reported(page, conn, monkeypatch):
    fake_profile_dialog(monkeypatch, basic_profile)
    page.profiles.add_button.click()
    reported = []
    monkeypatch.setattr(messages, "warn", lambda parent, title, text: reported.append(text))
    page.profiles.add_button.click()
    assert len(reported) == 1 and "Banco Uno" in reported[0]
    assert len(services.list_profiles(conn)) == 1


def test_delete_profile_asks_and_unlinks_accounts(page, conn, monkeypatch):
    fake_profile_dialog(monkeypatch, basic_profile)
    page.profiles.add_button.click()
    pid = services.get_profile_by_name(conn, "Banco Uno").id
    acc = services.create_account(conn, "Cuenta", bank_profile_id=pid)
    page.refresh()
    assert names(page.accounts) == ["Cuenta (Banco Uno)"]
    select(page.profiles, "Banco Uno")
    asked = answer(monkeypatch, False)
    page.profiles.delete_button.click()
    assert len(asked) == 1 and services.get_profile(conn, pid) is not None
    answer(monkeypatch, True)
    page.profiles.delete_button.click()
    assert services.get_profile(conn, pid) is None and names(page.profiles) == []
    assert services.get_account(conn, acc.id).bank_profile_id is None
    assert names(page.accounts) == ["Cuenta"]


# --------------------------------------------------------------------- cuentas
def test_account_crud(page, conn, monkeypatch):
    pid = services.create_profile(conn, "Banco", mapping={"columns": {}}).id
    state = {}

    def fake_exec(self):
        state["profiles"] = [self.profile_combo.itemText(i) for i in range(self.profile_combo.count())]
        state["fill"](self)
        return QDialog.Accepted

    monkeypatch.setattr(AccountDialog, "exec", fake_exec)
    state["fill"] = lambda d: (d.name_edit.setText("Nómina"), d.iban_edit.setText("es00 1111"),
                               d.profile_combo.setCurrentIndex(d.profile_combo.findData(pid)))
    page.accounts.add_button.click()
    assert state["profiles"] == ["(sin perfil)", "Banco"]
    acc = services.list_accounts(conn)[0]
    assert (acc.name, acc.iban, acc.bank_profile_id, acc.currency) == ("Nómina", "ES001111", pid, "EUR")
    assert names(page.accounts) == ["Nómina (Banco)"]

    seen = {}

    def edit(d):
        seen.update(name=d.name_edit.text(), iban=d.iban_edit.text(), pid=d.profile_combo.currentData())
        d.name_edit.setText("Ahorro")
        d.profile_combo.setCurrentIndex(0)
        d.currency_combo.setCurrentText("USD")

    state["fill"] = edit
    page.accounts.edit_button.click()
    assert seen == {"name": "Nómina", "iban": "ES001111", "pid": pid}
    acc = services.get_account(conn, acc.id)
    assert (acc.name, acc.bank_profile_id, acc.currency) == ("Ahorro", None, "USD")

    answer(monkeypatch, False)
    page.accounts.delete_button.click()
    assert names(page.accounts) == ["Ahorro"]
    answer(monkeypatch, True)
    page.accounts.delete_button.click()
    assert names(page.accounts) == [] and services.list_accounts(conn) == []


def test_account_dialog_requires_name(qtbot):
    dlg = AccountDialog([])
    qtbot.addWidget(dlg)
    dlg.accept()
    assert dlg.result() != QDialog.Accepted and dlg.error.text()
    dlg.name_edit.setText("A")
    dlg.accept()
    assert dlg.result() == QDialog.Accepted and dlg.values().iban is None


def test_cannot_delete_account_with_imports(page, conn, monkeypatch):
    acc = services.create_account(conn, "Con datos")
    services.create_import(conn, account_id=acc.id, filename="a.csv", file_sha256="x" * 64)
    page.refresh()
    select(page.accounts, "Con datos")
    reported = []
    monkeypatch.setattr(messages, "warn", lambda parent, title, text: reported.append(text))
    asked = answer(monkeypatch, True)
    page.accounts.delete_button.click()
    assert reported and "importaciones" in reported[0] and not asked
    assert services.get_account(conn, acc.id) is not None


def test_page_title_and_refresh_on_show(qtbot, page, conn):
    assert page.title == "Bancos"
    services.create_account(conn, "Externa")  # creada por otra página
    page.hide()
    page.show()
    assert names(page.accounts) == ["Externa"]
    assert page.accounts.list.item(0).data(Qt.UserRole) is not None


# ------------------------------------------------------------- piezas compartidas
def test_column_helpers():
    assert [column_letter(i) for i in (0, 25, 26, 27, 701)] == ["A", "Z", "AA", "AB", "ZZ"]
    assert parse_columns("a, C;d  b") == [0, 2, 3, 1]
    assert parse_columns("") == [] and parse_columns("A,A") == [0]
    assert format_columns([0, 27]) == "A, AB"
    for bad in ("1", "A1", "ABCD", "é"):
        with pytest.raises(ValueError):
            parse_columns(bad)


def test_confidence_levels():
    assert confidence_level(None) == "none"
    assert [confidence_level(v) for v in (0.98, 0.85, 0.75, 0.6, 0.5, 0.0)] == [
        "high", "high", "medium", "medium", "low", "low"]


def test_task_runner_background_and_errors(qtbot):
    import threading

    runner = TaskRunner()
    got, errors = [], []
    runner.run(lambda: threading.current_thread() is threading.main_thread(), got.append,
               errors.append, background=True)
    qtbot.waitUntil(lambda: bool(got or errors), timeout=5000)
    assert got == [False] and not runner.busy

    def boom():
        raise ValueError("mal")

    runner.run(boom, got.append, errors.append, background=True)
    qtbot.waitUntil(lambda: bool(errors), timeout=5000)
    assert isinstance(errors[0], ValueError)
    runner.run(lambda: 7, got.append, errors.append, background=False)  # en línea
    assert got[-1] == 7
    runner.run(boom, got.append, errors.append, background=False)
    assert len(errors) == 2
