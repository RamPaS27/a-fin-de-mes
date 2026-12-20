"""Página «Bancos», sus diálogos y las piezas compartidas del mapeo."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from afm.db import services
from afm.db.connection import connect
from afm.i18n import format_money
from afm.ui import messages
from afm.ui.bank_dialogs import AccountDialog, ProfileDialog
from afm.ui.mapping_widgets import (
    ColumnMultiCombo,
    column_label,
    column_letter,
    confidence_level,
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


def pick(dlg, role, column):
    """Elige la columna (número desde 0, o None) de un rol de una sola columna."""
    combo = dlg.role_combos[role]
    combo.setCurrentIndex(combo.findData(column))


def basic_profile(dlg, name="Banco Uno"):
    dlg.name_edit.setText(name)
    pick(dlg, "op_date", 0)
    dlg.role_combos["concept"].set_checked_columns([1, 2])
    pick(dlg, "amount", 3)
    pick(dlg, "balance", 4)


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
        seen.update(name=d.name_edit.text(), concept=d.role_combos["concept"].checked_columns(),
                    header=d.options.header_row.value(), mode=d.options.amount_mode.currentData(),
                    date=d.options.date_format.currentData(), dec=d.options.decimal_sep.currentData())
        d.name_edit.setText("Banco Dos")
        d.options.amount_mode.setCurrentIndex(1)
        pick(d, "amount", None)
        pick(d, "debit", 3)
        pick(d, "credit", 4)
        d.options.date_format.setCurrentIndex(d.options.date_format.findData("%Y-%m-%d"))

    fake_profile_dialog(monkeypatch, edit)
    select(page.profiles, "Banco Uno")
    page.profiles.edit_button.click()
    assert seen == {"name": "Banco Uno", "concept": [1, 2], "header": 1, "mode": "single",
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
    assert column_label(1, "Concepto") == "Concepto (B)" and column_label(27) == "AB"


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


# ----------------------------------------------- columnas por nombre y vista previa
EXAMPLE = "Fecha;Concepto;Importe;Saldo\n31/12/2024;Café;-2,50;100,00"


@pytest.fixture
def dlg(qtbot):
    d = ProfileDialog()
    qtbot.addWidget(d)
    d.show()
    return d


def texts(combo):
    return [combo.itemText(i) for i in range(combo.count())]


def test_dialog_without_example_offers_letters(dlg):
    combo = dlg.role_combos["amount"]
    assert texts(combo)[:3] == ["(ninguna)", "A", "B"] and combo.count() == 27
    assert combo.currentData() is None and not dlg.detect_button.isEnabled()
    assert dlg.preview.rowCount() == 0 and dlg.status.text()
    assert "ignore" not in dlg.role_combos


def test_pasted_example_names_columns_and_previews(qtbot, dlg):
    dlg.example_edit.setPlainText(EXAMPLE)
    assert dlg.detect_button.isEnabled()
    assert texts(dlg.role_combos["amount"]) == [
        "(ninguna)", "Fecha (A)", "Concepto (B)", "Importe (C)", "Saldo (D)"]
    assert dlg.role_combos["concept"].itemText(1) == "Concepto (B)"
    pick(dlg, "op_date", 0)
    dlg.role_combos["concept"].set_checked_columns([1])
    pick(dlg, "amount", 2)
    qtbot.waitUntil(lambda: dlg.preview.rowCount() == 1)  # el temporizador recalcula
    assert dlg.preview.item(0, 2).text() == "Café"
    assert dlg.preview.item(0, 3).text() == format_money(-250)
    assert "1 movimientos leídos, 0 con errores" in dlg.status.text()


def test_preview_flags_errors_and_missing_columns(dlg):
    dlg.example_edit.setPlainText("Fecha;Concepto;Importe\n31/12/2024;Café;abc")
    dlg.refresh_preview()
    assert "fecha" in dlg.status.text().lower() and dlg.preview.rowCount() == 0
    pick(dlg, "op_date", 0)
    dlg.role_combos["concept"].set_checked_columns([1])
    pick(dlg, "amount", 2)
    dlg.refresh_preview()
    assert dlg.preview.rowCount() == 1 and "1 con errores" in dlg.status.text()
    assert "abc" in dlg.preview.item(0, 5).text()


def test_selection_survives_column_list_changes(dlg):
    pick(dlg, "amount", 30)  # fuera de A–Z: no existe aún
    assert dlg.role_combos["amount"].currentData() is None
    dlg.role_combos["concept"].set_checked_columns([40])
    dlg.example_edit.setPlainText(EXAMPLE)  # solo 4 columnas
    assert dlg.role_combos["concept"].checked_columns() == [40]
    assert dlg.role_combos["concept"].findText("AO") >= 0
    pick(dlg, "balance", 3)
    dlg.example_edit.setPlainText("")  # vuelve a las letras
    assert dlg.role_combos["balance"].currentData() == 3
    assert dlg.role_combos["balance"].currentText() == "D"


def test_header_control_decides_names_and_preview(dlg):
    dlg.example_edit.setPlainText(EXAMPLE)
    dlg.options.header_row.setValue(0)  # sin cabecera: letras, y la primera línea es dato
    assert texts(dlg.role_combos["amount"])[1:3] == ["A", "B"]
    pick(dlg, "op_date", 0)
    dlg.role_combos["concept"].set_checked_columns([1])
    pick(dlg, "amount", 2)
    dlg.refresh_preview()
    assert dlg.preview.rowCount() == 1  # la línea de títulos, antes de la primera fecha, se omite
    dlg.options.header_row.setValue(5)  # fila del archivo real: en lo pegado sigue siendo la 1.ª
    assert texts(dlg.role_combos["amount"])[2] == "Concepto (B)"
    dlg.refresh_preview()
    assert dlg.preview.rowCount() == 1


def test_detect_columns(dlg):
    dlg.options.header_row.setValue(0)
    dlg.example_edit.setPlainText(EXAMPLE)
    dlg.detect_button.click()
    assert dlg.options.header_row.value() == 1  # encontró la cabecera
    assert dlg.role_combos["op_date"].currentData() == 0
    assert dlg.role_combos["concept"].checked_columns() == [1]
    assert dlg.role_combos["amount"].currentData() == 2
    assert dlg.role_combos["balance"].currentData() == 3
    assert dlg.preview.rowCount() == 1
    assert dlg.options.values()["decimal_sep"] == ","

    dlg.example_edit.setPlainText("31/12/2024;Café;-2,50;100,00\n30/12/2024;Pan;-1,00;102,50")
    dlg.detect_button.click()
    assert dlg.options.header_row.value() == 0  # no hay cabecera
    assert dlg.role_combos["amount"].currentData() == 2


def test_detect_debit_credit_keeps_empty_column(dlg):
    dlg.example_edit.setPlainText("Fecha;Concepto;Cargo;Abono;Saldo\n31/12/2024;Café;2,50;;97,50")
    dlg.detect_button.click()
    assert dlg.options.amount_mode.currentData() == "debit_credit"
    assert dlg.role_combos["debit"].currentData() == 2
    assert dlg.role_combos["credit"].currentData() == 3  # vacía en lo pegado, pero no se mueve
    assert dlg.role_combos["balance"].currentData() == 4


def test_save_with_example_stores_headers_and_reopen(page, conn, monkeypatch):
    def fill(d):
        d.name_edit.setText("Con ejemplo")
        d.example_edit.setPlainText(EXAMPLE)
        d.detect_button.click()

    fake_profile_dialog(monkeypatch, fill)
    page.profiles.add_button.click()
    p = services.get_profile_by_name(conn, "Con ejemplo")
    assert p.mapping["headers"] == ["Fecha", "Concepto", "Importe", "Saldo"]
    assert p.header_signature == "fecha|concepto|importe|saldo"
    assert p.header_row == 0

    seen = {}

    def reopen(d):  # sin ejemplo: se ven los nombres guardados y se conserva todo
        seen["amount"] = d.role_combos["amount"].currentText()
        seen["concept"] = d.role_combos["concept"].display_text()
        d.name_edit.setText("Renombrado")

    fake_profile_dialog(monkeypatch, reopen)
    select(page.profiles, "Con ejemplo")
    page.profiles.edit_button.click()
    assert seen == {"amount": "Importe (C)", "concept": "Concepto"}
    q = services.get_profile(conn, p.id)
    assert q.mapping == p.mapping and q.header_signature == p.header_signature

    def no_header(d):
        d.options.header_row.setValue(0)

    fake_profile_dialog(monkeypatch, no_header)
    page.profiles.edit_button.click()
    q = services.get_profile(conn, p.id)
    assert q.header_row == -1 and q.header_signature is None and "headers" not in q.mapping


def test_column_multi_combo(qtbot):
    combo = ColumnMultiCombo()
    qtbot.addWidget(combo)
    combo.set_columns(["Fecha", "Concepto", "", "Detalle"])
    assert combo.count() == 4 and combo.itemText(2) == "C" and combo.itemText(1) == "Concepto (B)"
    assert combo.checked_columns() == [] and combo.display_text() == "(ninguna)"
    with qtbot.waitSignal(combo.changed):
        combo.set_checked_columns([1, 3])
    assert combo.checked_columns() == [1, 3]
    assert combo.display_text() == "Concepto, Detalle"
    combo.model().item(0).setCheckState(Qt.Checked)  # lo que hace un clic en la casilla
    assert combo.checked_columns() == [0, 1, 3]
    combo.set_columns(["Fecha", "Concepto"])  # se conserva la marca fuera de la lista
    assert combo.checked_columns() == [0, 1, 3] and combo.itemText(2) == "D"
