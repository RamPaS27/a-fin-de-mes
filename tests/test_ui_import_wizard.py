"""El asistente de importación, de principio a fin, con xlsx sintéticos."""
import threading

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QWizard

from afm.db import services
from afm.db.connection import connect
from afm.importing import pipeline
from afm.rules import engine
from afm.ui import import_wizard, messages, workers
from afm.ui.bank_dialogs import AccountDialog
from afm.ui.import_wizard import (
    PAGE_CONFIRM,
    PAGE_FILE,
    PAGE_MAPPING,
    PAGE_PREVIEW,
    ImportWizard,
)
from afm.ui.theme import confidence_background, current_theme
from tests.ui_helpers import (
    MOVEMENTS,
    click,
    load_file,
    make_xlsx,
    next_page,
    to_confirm,
    to_mapping,
)


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "afm.sqlite"


@pytest.fixture
def conn(db_path):
    c = connect(db_path)
    yield c
    c.close()


@pytest.fixture
def account(conn):
    return services.create_account(conn, "Cuenta corriente").id


@pytest.fixture
def make_wizard(qtbot, db_path):
    def make():
        wiz = ImportWizard(db_path)
        qtbot.addWidget(wiz)
        wiz.show()
        return wiz
    return make


def transactions(conn):
    return conn.execute("SELECT * FROM transactions ORDER BY op_date").fetchall()


# ---------------------------------------------------------------- recorrido completo
def test_full_flow(qtbot, make_wizard, conn, account, tmp_path):
    category = services.list_categories(conn)[0]
    rule = engine.create_rule(
        "Mercadona", conditions=[{"field": "original_concept", "op": "contains",
                                  "value": "mercadona"}],
        actions=[{"type": "set_concept", "value": "Supermercado"},
                 {"type": "set_category", "value": category.id}],
        conn=conn)
    xlsx = make_xlsx(tmp_path / "extracto.xlsx")
    wiz = make_wizard()

    # 1. archivo y cuenta: no se puede avanzar sin archivo
    assert wiz.currentId() == PAGE_FILE
    assert not wiz.button(QWizard.NextButton).isEnabled()
    assert wiz.file_page.account_combo.currentText() == "Cuenta corriente"
    load_file(qtbot, wiz, xlsx)

    # 3. mapeo (una sola hoja: se salta la página de hoja)
    next_page(qtbot, wiz, PAGE_MAPPING)
    page = wiz.mapping_page
    qtbot.waitUntil(page.isComplete, timeout=5000)
    m = page.current_mapping()
    assert m.header_row == 1
    assert m.columns == {"op_date": 0, "concept": [1], "amount": 2, "balance": 3}
    levels = [c.property("confidenceLevel") for c in page.role_combos]
    assert levels == ["high"] * 4
    # la fila 0 de la tabla son los desplegables; los datos empiezan en la 1
    assert page.table.rowCount() == 1 + 6  # título, cabecera y 4 movimientos (sin filas vacías)
    assert page.table.item(2, 0).font().bold()  # fila de cabecera resaltada
    assert page.table.item(2, 0).background().color().name().lower() == current_theme().selection_soft.lower()
    assert not page.table.item(3, 0).font().bold()

    # 4. vista previa
    next_page(qtbot, wiz, PAGE_PREVIEW)
    qtbot.waitUntil(wiz.preview_page.isComplete, timeout=5000)
    model = wiz.preview_page.model
    assert model.rowCount() == 4
    assert [model.index(i, 0).data() for i in range(4)] == ["Nuevo"] * 4
    assert model.index(2, 3).data() == "Compra Mercadona"  # concepto original
    assert model.index(2, 4).data() == "Supermercado"  # resultado de la regla
    assert model.index(2, 5).data() == category.name  # categoría de la regla
    assert model.index(0, 4).data() == ""
    summary = wiz.preview_page.summary_label.text()
    assert "Total: 4" in summary and "Nuevos: 4" in summary and "Duplicados: 0" in summary
    assert "1.850,00" in summary and "-166,45" in summary  # entradas y salidas nuevas

    # 5. confirmar
    next_page(qtbot, wiz, PAGE_CONFIRM)
    assert "4 movimiento" in wiz.confirm_page.summary.text()
    imported = []
    wiz.imported.connect(imported.append)
    click(qtbot, wiz, QWizard.FinishButton)
    qtbot.waitUntil(lambda: wiz.result() == QDialog.Accepted, timeout=5000)

    rows = transactions(conn)
    assert len(rows) == 4
    assert [r["amount_cents"] for r in rows] == [185000, -6430, -4215, -6000]
    assert rows[2]["original_concept"] == "Compra Mercadona"
    assert rows[2]["concept"] == "Supermercado" and rows[2]["concept_rule_id"] == rule.id
    record = pipeline.list_imports(conn=conn)[0]
    assert imported == [record.id] == [wiz.import_id]
    assert (record.filename, record.rows_total, record.rows_new, record.rows_duplicate) == (
        "extracto.xlsx", 4, 4, 0)
    assert record.profile_id is None  # no se usó ningún perfil


def test_cancel_writes_nothing(qtbot, make_wizard, conn, account, tmp_path):
    wiz = make_wizard()
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "e.xlsx"))
    next_page(qtbot, wiz, PAGE_PREVIEW)
    wiz.reject()
    assert wiz.result() == QDialog.Rejected
    assert transactions(conn) == [] and pipeline.list_imports(conn=conn) == []


# --------------------------------------------------------------------- archivo
def test_bad_files_block_next(qtbot, make_wizard, account, tmp_path):
    wiz = make_wizard()
    page = wiz.file_page
    page.set_file(str(tmp_path / "no-existe.xlsx"))
    assert not page.isComplete() and "No se ha podido leer" in page.status.text()
    (tmp_path / "vacio.csv").write_text("", encoding="utf-8")
    page.set_file(str(tmp_path / "vacio.csv"))
    qtbot.waitUntil(lambda: "no contiene datos" in page.status.text(), timeout=5000)
    assert not page.isComplete()
    (tmp_path / "roto.xlsx").write_bytes(b"PK\x03\x04no es un libro")
    page.set_file(str(tmp_path / "roto.xlsx"))
    qtbot.waitUntil(lambda: "No se ha podido leer" in page.status.text(), timeout=5000)
    assert not page.isComplete()
    page.set_file(str(make_xlsx(tmp_path / "ok.xlsx")))  # se recupera con un archivo bueno
    qtbot.waitUntil(page.isComplete, timeout=5000)


def test_other_formats(qtbot, make_wizard, account, tmp_path):
    csv = tmp_path / "e.csv"
    csv.write_text("Fecha;Concepto;Importe\n01/10/2024;Nómina;1.850,00\n"
                   "02/10/2024;Luz;-64,30\n", encoding="utf-8")
    wiz = make_wizard()
    to_mapping(qtbot, wiz, csv)
    assert wiz.mapping_page.current_mapping().columns == {
        "op_date": 0, "concept": [1], "amount": 2}
    html = tmp_path / "e.html"
    html.write_text("<html><body><table><tr><th>Fecha</th><th>Concepto</th><th>Importe</th></tr>"
                    "<tr><td>01/10/2024</td><td>Nómina</td><td>1.850,00</td></tr>"
                    "<tr><td>02/10/2024</td><td>Luz</td><td>-64,30</td></tr></table>"
                    "</body></html>", encoding="utf-8")
    wiz2 = make_wizard()
    to_mapping(qtbot, wiz2, html)
    to_confirm(qtbot, wiz2)
    click(qtbot, wiz2, QWizard.FinishButton)
    qtbot.waitUntil(lambda: wiz2.import_id is not None, timeout=5000)


def test_create_account_on_the_fly(qtbot, make_wizard, conn, tmp_path, monkeypatch):
    wiz = make_wizard()
    page = wiz.file_page
    xlsx = make_xlsx(tmp_path / "e.xlsx")
    page.set_file(str(xlsx))
    qtbot.waitUntil(lambda: not page._loading, timeout=5000)
    assert page.account_combo.count() == 0 and not page.isComplete()  # sin cuenta no avanza

    def fake_exec(self):
        self.name_edit.setText("Cuenta nueva")
        self.iban_edit.setText("es12 3456")
        return QDialog.Accepted

    monkeypatch.setattr(AccountDialog, "exec", fake_exec)
    qtbot.mouseClick(page.new_account_button, Qt.LeftButton)
    assert page.account_combo.currentText() == "Cuenta nueva" and page.isComplete()
    acc = services.list_accounts(conn)[0]
    assert (acc.name, acc.iban) == ("Cuenta nueva", "ES123456")
    assert wiz.session.account_id == acc.id
    next_page(qtbot, wiz, PAGE_MAPPING)


def test_new_account_cancelled(qtbot, make_wizard, conn, account, monkeypatch):
    wiz = make_wizard()
    monkeypatch.setattr(AccountDialog, "exec", lambda self: QDialog.Rejected)
    qtbot.mouseClick(wiz.file_page.new_account_button, Qt.LeftButton)
    assert len(services.list_accounts(conn)) == 1


# ------------------------------------------------------------------------ hojas
def test_sheet_step(qtbot, make_wizard, conn, account, tmp_path):
    xlsx = make_xlsx(tmp_path / "libro.xlsx", extra_sheet="Resumen")
    wiz = make_wizard()
    load_file(qtbot, wiz, xlsx)
    assert wiz.file_page.nextId() == import_wizard.PAGE_SHEET
    next_page(qtbot, wiz, import_wizard.PAGE_SHEET)
    sheets = wiz.sheet_page
    assert [sheets.sheet_combo.itemText(i) for i in range(sheets.sheet_combo.count())] == [
        "Resumen", "Movimientos"]
    assert sheets.sheet_combo.currentText() == "Resumen"  # primera con datos
    sheets.sheet_combo.setCurrentText("Movimientos")
    qtbot.waitUntil(sheets.isComplete, timeout=5000)
    assert wiz.session.sheet == "Movimientos"
    next_page(qtbot, wiz, PAGE_MAPPING)
    qtbot.waitUntil(wiz.mapping_page.isComplete, timeout=5000)
    assert wiz.mapping_page.current_mapping().columns["amount"] == 2
    to_confirm(qtbot, wiz)
    click(qtbot, wiz, QWizard.FinishButton)
    qtbot.waitUntil(lambda: wiz.import_id is not None, timeout=5000)
    assert len(transactions(conn)) == 4


def test_empty_sheet_blocks(qtbot, make_wizard, account, tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    wb.active.title = "Datos"
    wb.active.append(["Fecha", "Concepto", "Importe"])
    wb.active.append(["01/10/2024", "Nómina", 10])
    wb.create_sheet("Vacía")
    wb.save(tmp_path / "l.xlsx")
    wiz = make_wizard()
    load_file(qtbot, wiz, tmp_path / "l.xlsx")
    next_page(qtbot, wiz, import_wizard.PAGE_SHEET)
    wiz.sheet_page.sheet_combo.setCurrentText("Vacía")
    qtbot.waitUntil(lambda: "vacía" in wiz.sheet_page.status.text(), timeout=5000)
    assert not wiz.sheet_page.isComplete()
    wiz.sheet_page.sheet_combo.setCurrentText("Datos")
    qtbot.waitUntil(wiz.sheet_page.isComplete, timeout=5000)


# ----------------------------------------------------------------------- mapeo
def test_manual_mapping_edit(qtbot, make_wizard, account, tmp_path):
    wiz = make_wizard()
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "e.xlsx"))
    page = wiz.mapping_page
    combos = page.role_combos
    # quitar el importe deja el mapeo incompleto: aviso y no se puede avanzar
    combos[2].setCurrentIndex(0)
    assert not page.isComplete() and not wiz.button(QWizard.NextButton).isEnabled()
    assert any("importe" in line for line in page.warning_lines())
    assert combos[2].property("confidenceLevel") == "none"
    # el importe pasa a la columna del saldo: un rol único solo puede estar en una columna
    combos[2].setCurrentIndex(combos[2].findData("amount"))
    combos[3].setCurrentIndex(combos[3].findData("amount"))
    assert page.current_mapping().columns["amount"] == 3
    assert combos[2].currentData() is None
    assert "balance" not in page.current_mapping().columns
    assert combos[3].property("confidenceLevel") == "high"  # lo ha elegido el usuario
    assert page.isComplete()
    # el concepto admite varias columnas
    combos[0].setCurrentIndex(combos[0].findData("op_date"))
    combos[2].setCurrentIndex(combos[2].findData("concept"))
    assert page.current_mapping().columns["concept"] == [1, 2]


def test_confidence_colors(qtbot, make_wizard, account, tmp_path):
    wiz = make_wizard()
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "e.xlsx"))
    page = wiz.mapping_page
    page._conf = [0.95, 0.7, 0.4, None]
    page._refresh_colors()
    assert [c.property("confidenceLevel") for c in page.role_combos] == [
        "high", "medium", "low", "none"]
    assert confidence_background("high") in page.role_combos[0].styleSheet()
    assert confidence_background("medium") in page.role_combos[1].styleSheet()
    assert confidence_background("low") in page.role_combos[2].styleSheet()
    assert page.role_combos[3].styleSheet() == ""


def test_table_shows_first_30_rows(qtbot, make_wizard, account, tmp_path):
    from datetime import date, timedelta

    rows = [(date(2024, 1, 1) + timedelta(days=i), f"Mov {i}", -i - 1.0, None) for i in range(50)]
    wiz = make_wizard()
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "e.xlsx", rows))
    assert wiz.mapping_page.table.rowCount() == 1 + 30
    assert wiz.mapping_page.table.columnCount() == 4


def test_header_row_option_moves_highlight(qtbot, make_wizard, account, tmp_path):
    wiz = make_wizard()
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "e.xlsx"))
    page = wiz.mapping_page
    page.options.header_row.setValue(1)  # fila 1 = el título del extracto
    assert page.current_mapping().header_row == 0
    assert page.table.item(1, 0).font().bold() and not page.table.item(2, 0).font().bold()
    page.options.header_row.setValue(0)  # sin cabecera
    assert page.current_mapping().header_row is None
    assert not any(page.table.item(i, 0).font().bold() for i in range(1, page.table.rowCount()))


def test_save_profile_then_auto_selected(qtbot, make_wizard, conn, account, tmp_path, monkeypatch):
    xlsx = make_xlsx(tmp_path / "e.xlsx")
    wiz = make_wizard()
    to_mapping(qtbot, wiz, xlsx)
    page = wiz.mapping_page
    assert page.profile_combo.currentData() is None
    assert not page.save_button.isEnabled()  # sin nombre
    page.save_name_edit.setText("Mi banco")
    assert page.save_button.isEnabled()
    qtbot.mouseClick(page.save_button, Qt.LeftButton)
    profile = services.get_profile_by_name(conn, "Mi banco")
    assert profile is not None and profile.mapping["columns"]["amount"] == 2
    assert profile.header_row == 1 and profile.sheet_name == "Movimientos"
    assert page.profile_combo.currentData() == profile.id
    # guardar con un nombre existente pide confirmación
    asked = []
    monkeypatch.setattr(messages, "confirm", lambda *a: asked.append(a) or False)
    qtbot.mouseClick(page.save_button, Qt.LeftButton)
    assert len(asked) == 1
    to_confirm(qtbot, wiz)
    click(qtbot, wiz, QWizard.FinishButton)
    qtbot.waitUntil(lambda: wiz.import_id is not None, timeout=5000)
    assert pipeline.list_imports(conn=conn)[0].profile_id == profile.id

    # otro archivo con las mismas cabeceras: el perfil se preselecciona
    other = make_xlsx(tmp_path / "otro.xlsx", MOVEMENTS[:2])
    wiz2 = make_wizard()
    to_mapping(qtbot, wiz2, other)
    p2 = wiz2.mapping_page
    assert p2.profile_combo.currentData() == profile.id
    assert "Mi banco" in p2.status.text()
    # editar a mano deja de atribuir la importación al perfil
    p2.options.invert_sign.setChecked(True)
    to_confirm(qtbot, wiz2)
    assert wiz2.session.profile_id is None
    # elegir «propuesta automática» recalcula el mapeo
    wiz3 = make_wizard()
    to_mapping(qtbot, wiz3, other)
    p3 = wiz3.mapping_page
    p3.profile_combo.setCurrentIndex(0)
    p3.profile_combo.activated.emit(0)
    qtbot.waitUntil(p3.isComplete, timeout=5000)
    assert p3.profile_combo.currentData() is None and p3.current_mapping().columns["amount"] == 2


def test_save_profile_without_name_or_with_problems(qtbot, make_wizard, account, tmp_path):
    wiz = make_wizard()
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "e.xlsx"))
    page = wiz.mapping_page
    page.save_name_edit.setText("Banco")
    page.role_combos[2].setCurrentIndex(0)
    assert not page.save_button.isEnabled()  # el mapeo está incompleto


def test_invert_sign_changes_preview(qtbot, make_wizard, account, tmp_path):
    wiz = make_wizard()
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "e.xlsx"))
    wiz.mapping_page.options.invert_sign.setChecked(True)
    next_page(qtbot, wiz, PAGE_PREVIEW)
    qtbot.waitUntil(wiz.preview_page.isComplete, timeout=5000)
    assert wiz.preview_page.model.index(0, 2).data().startswith("-1.850,00")


# ------------------------------------------------------------------ vista previa
def test_duplicates_and_errors(qtbot, make_wizard, conn, account, tmp_path):
    first = make_xlsx(tmp_path / "a.xlsx")
    wiz = make_wizard()
    to_mapping(qtbot, wiz, first)
    to_confirm(qtbot, wiz)
    click(qtbot, wiz, QWizard.FinishButton)
    qtbot.waitUntil(lambda: wiz.import_id is not None, timeout=5000)

    # segundo archivo: solapa con dos movimientos, añade uno y trae una fila con importe roto
    from datetime import date

    extra = [*MOVEMENTS[2:], (date(2024, 10, 5), "Gasolinera", -50.0, 2633.55),
             (date(2024, 10, 6), "Fila rota", "no es un importe", None)]
    second = make_xlsx(tmp_path / "b.xlsx", extra)
    wiz2 = make_wizard()
    to_mapping(qtbot, wiz2, second)
    next_page(qtbot, wiz2, PAGE_PREVIEW)
    qtbot.waitUntil(wiz2.preview_page.isComplete, timeout=5000)
    m = wiz2.preview_page.model
    states = [m.index(i, 0).data() for i in range(m.rowCount())]
    assert states == ["Duplicado", "Duplicado", "Nuevo", "Con error"]
    assert "Importe no válido" in m.index(3, 8).data()
    assert m.index(3, 0).data(Qt.BackgroundRole) is not None
    s = wiz2.preview_page.summary_label.text()
    assert "Total: 4" in s and "Nuevos: 1" in s and "Duplicados: 2" in s and "Con error: 1" in s
    assert not wiz2.preview_page.already_label.isVisible()  # no es el mismo archivo
    next_page(qtbot, wiz2, PAGE_CONFIRM)
    assert "1 movimiento" in wiz2.confirm_page.summary.text()
    click(qtbot, wiz2, QWizard.FinishButton)
    qtbot.waitUntil(lambda: wiz2.import_id is not None, timeout=5000)
    assert len(transactions(conn)) == 5
    rec = pipeline.list_imports(conn=conn)[0]
    assert (rec.rows_total, rec.rows_new, rec.rows_duplicate) == (4, 1, 2)


def test_same_file_again_cannot_be_imported(qtbot, make_wizard, conn, account, tmp_path):
    xlsx = make_xlsx(tmp_path / "a.xlsx")
    wiz = make_wizard()
    to_mapping(qtbot, wiz, xlsx)
    to_confirm(qtbot, wiz)
    click(qtbot, wiz, QWizard.FinishButton)
    qtbot.waitUntil(lambda: wiz.import_id is not None, timeout=5000)

    wiz2 = make_wizard()
    to_mapping(qtbot, wiz2, xlsx)
    next_page(qtbot, wiz2, PAGE_PREVIEW)
    qtbot.waitUntil(wiz2.preview_page.isComplete, timeout=5000)
    assert wiz2.preview_page.already_label.isVisible()
    assert "ya se importó" in wiz2.preview_page.already_label.text()
    next_page(qtbot, wiz2, PAGE_CONFIRM)
    assert not wiz2.button(QWizard.FinishButton).isEnabled()  # nada nuevo que importar
    assert "No hay movimientos nuevos" in wiz2.confirm_page.message.text()
    assert len(transactions(conn)) == 4


def test_same_file_other_account_needs_confirmation(qtbot, make_wizard, conn, account, tmp_path):
    xlsx = make_xlsx(tmp_path / "a.xlsx")
    wiz = make_wizard()
    to_mapping(qtbot, wiz, xlsx)
    to_confirm(qtbot, wiz)
    click(qtbot, wiz, QWizard.FinishButton)
    qtbot.waitUntil(lambda: wiz.import_id is not None, timeout=5000)

    # mismo archivo en la misma cuenta pero con un movimiento borrado: hay algo nuevo, pero el
    # archivo ya se importó, así que hay que marcar «Importar de todas formas»
    conn.execute("DELETE FROM transactions WHERE original_concept = 'Cajero'")
    wiz2 = make_wizard()
    to_mapping(qtbot, wiz2, xlsx)
    to_confirm(qtbot, wiz2)
    page = wiz2.confirm_page
    assert page.force_check.isVisible() and not wiz2.button(QWizard.FinishButton).isEnabled()
    page.force_check.setChecked(True)
    assert wiz2.button(QWizard.FinishButton).isEnabled()
    click(qtbot, wiz2, QWizard.FinishButton)
    qtbot.waitUntil(lambda: wiz2.import_id is not None, timeout=5000)
    assert len(transactions(conn)) == 4


def test_back_keeps_mapping_edits(qtbot, make_wizard, account, tmp_path):
    wiz = make_wizard()
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "e.xlsx"))
    wiz.mapping_page.options.invert_sign.setChecked(True)
    next_page(qtbot, wiz, PAGE_PREVIEW)
    click(qtbot, wiz, QWizard.BackButton)
    assert wiz.currentId() == PAGE_MAPPING
    assert wiz.mapping_page.options.invert_sign.isChecked()
    next_page(qtbot, wiz, PAGE_PREVIEW)
    qtbot.waitUntil(wiz.preview_page.isComplete, timeout=5000)


def test_commit_error_is_reported(qtbot, make_wizard, conn, account, tmp_path, monkeypatch):
    wiz = make_wizard()
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "e.xlsx"))
    to_confirm(qtbot, wiz)

    def boom(*a, **k):
        raise RuntimeError("disco lleno")

    monkeypatch.setattr(import_wizard, "commit_import", boom)
    click(qtbot, wiz, QWizard.FinishButton)
    assert "disco lleno" in wiz.confirm_page.message.text()
    assert wiz.result() != QDialog.Accepted and not wiz.committing
    assert wiz.button(QWizard.CancelButton).isEnabled()


# ------------------------------------------------------------- hilos (> 2000 filas)
def big_rows(n):
    from datetime import date, timedelta

    return [(date(2023, 1, 1) + timedelta(days=i % 365), f"Movimiento {i}", -(i + 1) / 100, None)
            for i in range(n)]


@pytest.fixture
def thread_log(monkeypatch):
    calls = []

    def spy(name, fn):
        def wrapper(*a, **k):
            calls.append((name, threading.current_thread() is threading.main_thread()))
            return fn(*a, **k)
        return wrapper

    monkeypatch.setattr(import_wizard, "preview_import", spy("preview", pipeline.preview_import))
    monkeypatch.setattr(import_wizard, "commit_import", spy("commit", pipeline.commit_import))
    monkeypatch.setattr(import_wizard, "propose_mapping",
                        spy("propose", import_wizard.propose_mapping))
    monkeypatch.setattr(import_wizard, "read_grid", spy("read", import_wizard.read_grid))
    return calls


def test_small_file_runs_in_ui_thread(qtbot, make_wizard, account, tmp_path, thread_log):
    wiz = make_wizard()
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "e.xlsx"))
    to_confirm(qtbot, wiz)
    click(qtbot, wiz, QWizard.FinishButton)
    qtbot.waitUntil(lambda: wiz.import_id is not None, timeout=5000)
    assert {n for n, _ in thread_log} == {"read", "propose", "preview", "commit"}
    # la primera lectura va siempre en segundo plano; el resto, con pocas filas, en línea
    assert all(main for n, main in thread_log if n != "read")


def test_large_file_runs_off_ui_thread(qtbot, make_wizard, conn, account, tmp_path, thread_log):
    assert workers.LARGE_ROWS == 2000
    xlsx = make_xlsx(tmp_path / "grande.xlsx", big_rows(2100))
    wiz = make_wizard()
    wiz.file_page.set_file(str(xlsx))
    # mientras lee, la página sigue sin estar completa y la interfaz responde
    assert not wiz.file_page.isComplete()
    qtbot.waitUntil(wiz.file_page.isComplete, timeout=20000)
    next_page(qtbot, wiz, PAGE_MAPPING)
    qtbot.waitUntil(wiz.mapping_page.isComplete, timeout=20000)
    next_page(qtbot, wiz, PAGE_PREVIEW)
    qtbot.waitUntil(wiz.preview_page.isComplete, timeout=30000)
    assert wiz.preview_page.model.rowCount() == 2100
    next_page(qtbot, wiz, PAGE_CONFIRM)
    click(qtbot, wiz, QWizard.FinishButton)
    qtbot.waitUntil(lambda: wiz.import_id is not None, timeout=30000)
    assert {n for n, _ in thread_log} == {"read", "propose", "preview", "commit"}
    assert not any(main for _, main in thread_log), thread_log  # ninguno en el hilo de la interfaz
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 2100


def test_threshold_is_over_2000_rows():
    assert not workers.is_large(2000) and workers.is_large(2001)


def test_boundary_file_runs_in_ui_thread(qtbot, make_wizard, account, tmp_path, thread_log):
    # 1998 movimientos + título + cabecera = 2000 filas (la fila vacía no cuenta): no pasa de 2000
    wiz = make_wizard()
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "limite.xlsx", big_rows(1998)))
    assert wiz.session.rows == 2000
    next_page(qtbot, wiz, PAGE_PREVIEW)
    qtbot.waitUntil(wiz.preview_page.isComplete, timeout=20000)
    assert all(main for n, main in thread_log if n != "read")


def test_message_and_confidence_follow_theme(qtbot, make_wizard, account, tmp_path):
    from PySide6.QtWidgets import QApplication, QLabel

    from afm.ui.messages import set_message_style
    from afm.ui.theme import apply_theme
    app = QApplication.instance()
    label = QLabel("x")
    qtbot.addWidget(label)
    set_message_style(label, "error")
    wiz = make_wizard()
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "e.xlsx"))
    try:
        for key in ("dark", "high_contrast", "light"):
            apply_theme(app, key)
            assert current_theme().error in label.styleSheet()
            assert confidence_background("high") in wiz.mapping_page.role_combos[0].styleSheet()
    finally:
        apply_theme(app, "light")
