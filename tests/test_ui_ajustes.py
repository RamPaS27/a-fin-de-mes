"""Página «Ajustes»: exportación/importación ida y vuelta con diálogos simulados."""
import csv

import pytest
from openpyxl import load_workbook

from afm.db import services
from afm.db.connection import connect
from afm.db.models import NewTransaction
from afm.db.transactions import insert_transaction
from afm.ui import messages
from afm.ui.pages.ajustes import AjustesPage


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "data" / "afm.sqlite"


def _add(db_path, concept):
    conn = connect(db_path)
    acc = services.list_accounts(conn)
    acc = acc[0] if acc else services.create_account(conn, "Corriente")
    imp = services.create_import(conn, account_id=acc.id, filename="a.csv", file_sha256=concept)
    kw = {"account_id": acc.id, "import_id": imp.id, "op_date": "2024-10-01",
          "value_date": None, "amount_cents": -1234, "balance_cents": None,
          "original_concept": concept, "raw_json": "{}", "dedupe_key": concept}
    insert_transaction(conn, NewTransaction(**kw))
    conn.close()


def _concepts(db_path):
    conn = connect(db_path)
    try:
        return [r[0] for r in conn.execute("SELECT original_concept FROM transactions")]
    finally:
        conn.close()


def test_roundtrip_export_import(qtbot, tmp_path, monkeypatch, db_path):
    _add(db_path, "ORIGINAL")
    page = AjustesPage(db_path)
    qtbot.addWidget(page)
    target = tmp_path / "out.sqlite"
    monkeypatch.setattr(messages, "ask_save_file", lambda *a: str(target))
    assert page.export_db() == target
    _add(db_path, "POSTERIOR")
    assert len(_concepts(db_path)) == 2

    monkeypatch.setattr(messages, "ask_open_file", lambda *a: str(target))
    asked = []
    monkeypatch.setattr(messages, "confirm", lambda *a: asked.append(a[2]) or True)
    with qtbot.waitSignal(page.database_replaced):
        assert page.import_db()
    assert "copia de seguridad" in asked[0]
    assert _concepts(db_path) == ["ORIGINAL"]
    assert page.backups_list.count() == 1  # copia previa a la importación


def test_import_rejects_invalid_and_cancel(qtbot, tmp_path, monkeypatch, db_path):
    _add(db_path, "X")
    page = AjustesPage(db_path)
    qtbot.addWidget(page)
    bad = tmp_path / "bad.sqlite"
    bad.write_text("no es sqlite")
    warnings = []
    monkeypatch.setattr(messages, "warn", lambda *a: warnings.append(a[2]))
    monkeypatch.setattr(messages, "ask_open_file", lambda *a: str(bad))
    assert not page.import_db()
    assert warnings
    good = tmp_path / "g.sqlite"
    monkeypatch.setattr(messages, "ask_save_file", lambda *a: str(good))
    page.export_db()
    monkeypatch.setattr(messages, "ask_open_file", lambda *a: str(good))
    monkeypatch.setattr(messages, "confirm", lambda *a: False)
    assert not page.import_db()
    assert _concepts(db_path) == ["X"]


def test_restore_backup_and_keep(qtbot, tmp_path, monkeypatch, db_path):
    _add(db_path, "A")
    from afm.db.backup import create_backup
    create_backup(db_path)
    _add(db_path, "B")
    page = AjustesPage(db_path)
    qtbot.addWidget(page)
    assert page.keep_spin.value() == 10
    page.keep_spin.setValue(3)
    page.keep_spin.editingFinished.emit()
    assert connect(db_path).execute("SELECT value FROM settings WHERE key='backup_keep'"
                                    ).fetchone()[0] == "3"
    page.backups_list.setCurrentRow(0)
    monkeypatch.setattr(messages, "confirm", lambda *a: True)
    assert page.restore_selected()
    assert _concepts(db_path) == ["A"]


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_export_movements(qtbot, tmp_path, monkeypatch, db_path, ext):
    _add(db_path, "COMPRA RAW")
    page = AjustesPage(db_path)
    qtbot.addWidget(page)
    target = tmp_path / f"m.{ext}"
    monkeypatch.setattr(messages, "ask_save_file", lambda *a: str(target))
    assert page.export_movements() == target
    if ext == "csv":
        rows = list(csv.reader(target.read_text(encoding="utf-8-sig").splitlines(), delimiter=";"))
        assert rows[1][2] == "COMPRA RAW" and rows[1][6] == "-12,34"
    else:
        ws = load_workbook(target).active
        assert ws["C2"].value == "COMPRA RAW"


def test_language_combo(qtbot, db_path):
    page = AjustesPage(db_path)
    qtbot.addWidget(page)
    assert page.language_combo.itemText(0) == "Español"


# ---------------------------------------------------------------- IA
def _ai_setting(db_path, key):
    conn = connect(db_path)
    try:
        return services.get_setting(conn, key)
    finally:
        conn.close()


def test_ai_enable_persists(qtbot, db_path):
    page = AjustesPage(db_path)
    qtbot.addWidget(page)
    assert not page.ai_enabled_check.isChecked()
    assert not page.ai_controls.isEnabled()
    page.ai_enabled_check.setChecked(True)
    assert _ai_setting(db_path, "ai_enabled") == "1"
    assert page.ai_controls.isEnabled()
    page.ai_enabled_check.setChecked(False)
    assert _ai_setting(db_path, "ai_enabled") == "0"
    assert AjustesPage(db_path).ai_enabled_check.isChecked() is False


def test_ai_model_persists(qtbot, db_path):
    page = AjustesPage(db_path)
    qtbot.addWidget(page)
    page.ai_model_edit.setText("otro-modelo")
    page.ai_model_edit.editingFinished.emit()
    assert _ai_setting(db_path, "ai_model") == "otro-modelo"


def test_ai_token_save_and_delete(qtbot, db_path):
    from afm.ai import config

    page = AjustesPage(db_path)
    qtbot.addWidget(page)
    page.ai_enabled_check.setChecked(True)
    page.ai_token_edit.setText("  secreto  ")
    page.ai_save_token_button.click()
    assert config.token_path().read_text() == "secreto"
    assert page.ai_token_edit.text() == ""
    assert page.ai_token_edit.placeholderText() == "Token guardado"
    page.ai_delete_token_button.click()
    assert not config.token_path().exists()
    assert page.ai_token_edit.placeholderText() == ""


def test_ai_test_connection(qtbot, db_path, monkeypatch):
    from afm.ai import categorize, config
    from afm.ai.providers import AIError

    config.save_token("tok")
    page = AjustesPage(db_path)
    qtbot.addWidget(page)
    page.ai_enabled_check.setChecked(True)

    monkeypatch.setattr(categorize, "test_connection", lambda provider: None)
    page.ai_test_button.click()
    assert not page.ai_test_button.isEnabled()
    qtbot.waitUntil(lambda: page.ai_test_button.isEnabled())
    assert page.ai_status.text() == "Conexión correcta"

    def boom(provider):
        raise AIError("Token rechazado")

    monkeypatch.setattr(categorize, "test_connection", boom)
    page.ai_test_button.click()
    qtbot.waitUntil(lambda: page.ai_test_button.isEnabled())
    assert page.ai_status.text() == "Token rechazado"
