"""Página «Importar»: historial, deshacer y apertura del asistente."""
import pytest
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtWidgets import QWizard

from afm.db import services
from afm.db.connection import connect
from afm.ui import messages
from afm.ui.import_wizard import PAGE_CONFIRM, ImportWizard
from afm.ui.main_window import MainWindow
from afm.ui.pages.importer import ImporterPage
from tests.ui_helpers import click, make_xlsx, next_page, to_confirm, to_mapping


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
def page(qtbot, db_path, conn):
    p = ImporterPage(db_path)
    qtbot.addWidget(p)
    p.show()
    return p


def select_row(page, row):
    page.history.selectionModel().select(
        page.history.model().index(row, 0),
        QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)


def count(conn):
    return conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]


def import_file(qtbot, page, path):
    wiz = page.open_wizard()
    to_mapping(qtbot, wiz, path)
    to_confirm(qtbot, wiz)
    click(qtbot, wiz, QWizard.FinishButton)
    qtbot.waitUntil(lambda: page.history.rowCount() > 0 and "completada" in page.status.text(),
                    timeout=5000)


def test_page_starts_empty(page):
    assert page.title == "Importar"
    assert page.history.rowCount() == 0 and not page.undo_button.isEnabled()
    assert page.undo_button.text() == "Deshacer importación"


def test_wizard_from_page_updates_history(qtbot, page, conn, account, tmp_path):
    assert page.wizard is None
    qtbot.mouseClick(page.import_button, Qt.LeftButton)
    assert isinstance(page.wizard, ImportWizard) and page.wizard.isVisible()
    wiz = page.wizard
    to_mapping(qtbot, wiz, make_xlsx(tmp_path / "extracto.xlsx"))
    next_page(qtbot, wiz, 3)
    qtbot.waitUntil(wiz.preview_page.isComplete, timeout=5000)
    next_page(qtbot, wiz, PAGE_CONFIRM)
    click(qtbot, wiz, QWizard.FinishButton)
    qtbot.waitUntil(lambda: page.history.rowCount() == 1, timeout=5000)
    assert "4 nuevos" in page.status.text()
    cells = [page.history.item(0, j).text() for j in range(6)]
    assert cells[1:] == ["extracto.xlsx", "Cuenta corriente", "4", "4", "0"]
    assert cells[0].count(":") == 1  # fecha y hora
    qtbot.waitUntil(lambda: page.wizard is None, timeout=5000)  # el asistente se libera


def test_undo_import_asks_confirmation(qtbot, page, conn, account, tmp_path, monkeypatch):
    import_file(qtbot, page, make_xlsx(tmp_path / "a.xlsx"))
    assert count(conn) == 4 and not page.undo_button.isEnabled()
    select_row(page, 0)
    assert page.undo_button.isEnabled()

    asked = []
    monkeypatch.setattr(messages, "confirm", lambda parent, title, text: asked.append(text) or False)
    qtbot.mouseClick(page.undo_button, Qt.LeftButton)
    assert len(asked) == 1 and "a.xlsx" in asked[0] and "4 movimientos" in asked[0]
    assert count(conn) == 4 and page.history.rowCount() == 1  # rechazado: no cambia nada

    monkeypatch.setattr(messages, "confirm", lambda parent, title, text: asked.append(text) or True)
    qtbot.mouseClick(page.undo_button, Qt.LeftButton)
    assert count(conn) == 0 and page.history.rowCount() == 0
    assert "deshecha" in page.status.text() and not page.undo_button.isEnabled()
    # el mismo archivo se puede volver a importar y ya no es duplicado
    import_file(qtbot, page, tmp_path / "a.xlsx")
    assert count(conn) == 4


def test_undo_only_selected_import(qtbot, page, conn, account, tmp_path, monkeypatch):
    from datetime import date

    import_file(qtbot, page, make_xlsx(tmp_path / "a.xlsx"))
    page.status.setText("")
    import_file(qtbot, page, make_xlsx(tmp_path / "b.xlsx", [
        (date(2024, 11, 1), "Otro mes", -10.0, None)]))
    assert page.history.rowCount() == 2 and count(conn) == 5
    assert page.history.item(0, 1).text() == "b.xlsx"  # la más reciente, primero
    select_row(page, 0)
    monkeypatch.setattr(messages, "confirm", lambda *a: True)
    qtbot.mouseClick(page.undo_button, Qt.LeftButton)
    assert count(conn) == 4 and page.history.item(0, 1).text() == "a.xlsx"


def test_history_refreshes_when_shown(qtbot, page, conn, account):
    services.create_import(conn, account_id=account, filename="externa.csv", file_sha256="x" * 64)
    page.hide()
    page.show()
    assert page.history.rowCount() == 1 and page.history.item(0, 1).text() == "externa.csv"


def test_main_window_uses_real_pages(qtbot, db_path, conn, account, tmp_path):
    win = MainWindow(db_path)
    qtbot.addWidget(win)
    win.show()
    win.sidebar.setCurrentRow(1)
    assert isinstance(win.stack.currentWidget(), ImporterPage)
    win.sidebar.setCurrentRow(6)
    banks = win.stack.currentWidget()
    assert banks.title == "Bancos" and banks.accounts.list.count() == 1
    win.sidebar.setCurrentRow(1)
    import_file(qtbot, win.stack.currentWidget(), make_xlsx(tmp_path / "a.xlsx"))
    assert count(conn) == 4


# ------------------------------------------------------------------ IA tras importar
class _FakeProvider:
    pass


def _import_with_ai(qtbot, page, tmp_path, account, monkeypatch, *, provider, suggest):
    from afm.ui.pages import importer as mod
    monkeypatch.setattr(mod, "make_provider", lambda conn: provider)
    monkeypatch.setattr(mod, "suggest_categories", suggest)
    path = make_xlsx(tmp_path / "ext.xlsx")
    wiz = page.open_wizard()
    to_mapping(qtbot, wiz, path)
    to_confirm(qtbot, wiz)
    click(qtbot, wiz, QWizard.FinishButton)
    qtbot.waitUntil(lambda: "completada" in page.status.text(), timeout=5000)


def test_ai_runs_after_import(qtbot, page, tmp_path, account, monkeypatch):
    from afm.ai.categorize import SuggestResult
    calls = []
    provider = _FakeProvider()

    def fake(conn, *, import_id, provider):
        calls.append((import_id, provider))
        return SuggestResult(3, 2, 1)

    _import_with_ai(qtbot, page, tmp_path, account, monkeypatch, provider=provider, suggest=fake)
    qtbot.waitUntil(lambda: page.review_button.isVisible(), timeout=5000)
    assert calls and calls[0][1] is provider
    assert calls[0][0] == page.history.item(0, 0).data(Qt.UserRole)
    assert "2 movimiento" in page.status.text()
    with qtbot.waitSignal(page.review_requested):
        page.review_button.click()


def test_ai_not_called_when_disabled(qtbot, page, tmp_path, account, monkeypatch):
    calls = []
    _import_with_ai(qtbot, page, tmp_path, account, monkeypatch, provider=None,
                    suggest=lambda *a, **k: calls.append(1))
    assert not calls
    assert not page.review_button.isVisible()


def test_ai_error_is_shown(qtbot, page, tmp_path, account, monkeypatch):
    from afm.ai.categorize import SuggestResult
    _import_with_ai(qtbot, page, tmp_path, account, monkeypatch, provider=_FakeProvider(),
                    suggest=lambda conn, **k: SuggestResult(1, 0, 0, error="Fallo de red"))
    qtbot.waitUntil(lambda: "Fallo de red" in page.status.text(), timeout=5000)
    assert not page.review_button.isVisible()
    assert page.status.styleSheet()
    assert page.history.rowCount() == 1


def test_ai_result_ignored_after_new_generation(qtbot, page):
    from afm.ai.categorize import SuggestResult
    page._ai_generation = 5
    page._ai_done(4, SuggestResult(1, 1, 0))
    assert not page.review_button.isVisible()


# ------------------------------------------------------------ transferencias tras importar
def _other_account_with_transfer(conn, tmp_path):
    """Una cuenta con el ingreso que casa con el «Cajero» (-60,00 € el 4/10/2024) del extracto."""
    from afm.db.models import NewTransaction
    from afm.db.transactions import insert_transaction
    other = services.create_account(conn, "Tarjeta")  # después de «Cuenta corriente»
    imp = services.create_import(conn, account_id=other.id, filename="x.csv", file_sha256="x" * 64)
    insert_transaction(conn, NewTransaction(other.id, imp.id, "2024-10-04", 6000, "Ingreso cajero",
                                            "{}", "k1"))


def test_import_mentions_possible_transfers(qtbot, page, conn, account, tmp_path):
    _other_account_with_transfer(conn, tmp_path)
    import_file(qtbot, page, make_xlsx(tmp_path / "a.xlsx"))
    text = page.status.text()
    assert text.startswith("Importación completada: 4 nuevos y 0 duplicados.")
    assert ("Hay 1 posible(s) transferencia(s) entre cuentas: revísala(s) en "
            "Movimientos › Buscar transferencias…") in text


def test_import_without_transfers_has_no_notice(qtbot, page, conn, account, tmp_path):
    import_file(qtbot, page, make_xlsx(tmp_path / "a.xlsx"))
    assert "transferencia" not in page.status.text()


def test_transfer_notice_is_kept_next_to_the_ai_message(qtbot, page, conn, account, tmp_path,
                                                         monkeypatch):
    from afm.ai.categorize import SuggestResult
    _other_account_with_transfer(conn, tmp_path)
    _import_with_ai(qtbot, page, tmp_path, account, monkeypatch, provider=_FakeProvider(),
                    suggest=lambda conn, **k: SuggestResult(3, 2, 1))
    qtbot.waitUntil(lambda: page.review_button.isVisible(), timeout=5000)
    text = page.status.text()
    assert "posible(s) transferencia(s)" in text and "2 movimiento" in text
    assert text.index("transferencia") < text.index("La IA ha propuesto")
