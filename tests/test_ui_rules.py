"""Página «Reglas» y editor de reglas: crear, probar, vista previa, reordenar, borrar, recalcular."""
import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from afm.db import services
from afm.db.connection import connect
from afm.db.models import NewTransaction
from afm.db.transactions import get_transaction, insert_transaction
from afm.rules import engine
from afm.ui import messages
from afm.ui.dialogs.rule_editor import RuleEditorDialog, cents_to_text, parse_cents
from afm.ui.pages.rules import RulesPage
from afm.ui.rule_text import Names, summarize_rule

MERCADONA = "COMPRA TARJ. 5402XXXXXXXX1234 MERCADONA VALENCIA"


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "afm.sqlite"


@pytest.fixture
def conn(db_path):
    c = connect(db_path)
    yield c
    c.close()


@pytest.fixture
def data(conn):
    acc = services.create_account(conn, "Corriente")
    imp = services.create_import(conn, account_id=acc.id, filename="a.csv", file_sha256="1")
    ids = {}
    for i, (key, d, cents, concept) in enumerate([
            ("nomina", "2024-10-01", 185000, "INGRESO MENSUAL EMPRESA"),
            ("merca1", "2024-10-20", -4215, MERCADONA),
            ("merca2", "2024-11-03", -3890, MERCADONA.replace("1234", "5678")),
            ("cine", "2024-11-05", -1200, "Cine Yelmo")]):
        ids[key] = insert_transaction(conn, NewTransaction(
            acc.id, imp.id, d, cents, concept, json.dumps({"Concepto": concept}), f"k{i}"))
    cats = {c.name: c.id for c in services.list_categories(conn)}
    return ids, cats


@pytest.fixture
def page(qtbot, db_path, data):
    p = RulesPage(db_path)
    qtbot.addWidget(p)
    p.show()
    return p


def fill_contains(dlg, text, *, concept=None, category=None, name=""):
    dlg.name_edit.setText(name)
    row = dlg.condition_rows[0]
    row.value_edit.setText(text)
    if concept:
        dlg.concept_check.setChecked(True)
        dlg.concept_edit.setText(concept)
    if category:
        dlg.category_check.setChecked(True)
        dlg.category_combo.setCurrentIndex(dlg.category_combo.findText(category))


def script_editor(monkeypatch, fill):
    """Sustituye `exec` del editor: rellena el diálogo y lo acepta."""
    def fake_exec(self):
        fill(self)
        self.accept()
        return self.result()
    monkeypatch.setattr(RuleEditorDialog, "exec", fake_exec)


def make_rule(conn, name, pattern, concept, priority=100):
    return engine.create_rule(
        name, conditions=[{"field": "original_concept", "op": "contains", "value": pattern,
                           "case_sensitive": False}],
        actions=[{"type": "set_concept", "value": concept}], priority=priority, conn=conn)


# ------------------------------------------------------------- utilidades
def test_money_text_roundtrip():
    assert cents_to_text(1250) == "12,50" and cents_to_text(-5) == "-0,05"
    assert parse_cents("12,50") == 1250 and parse_cents("1.234,5") == 123450
    assert parse_cents("12.5") == 1250 and parse_cents("7") == 700
    for bad in ("abc", "1,234", ""):
        with pytest.raises(ValueError):
            parse_cents(bad)


def test_summary_text(conn, data):
    _ids, cats = data
    rule = engine.create_rule(
        "Nómina", conditions=[{"field": "original_concept", "op": "contains",
                               "value": "INGRESO MENSUAL", "case_sensitive": False}],
        actions=[{"type": "set_concept", "value": "Nómina"},
                 {"type": "set_category", "value": cats["Nómina"]}], conn=conn)
    names = Names(categories={cats["Nómina"]: "Nómina"})
    assert summarize_rule(rule, names) == (
        'Si el concepto contiene "INGRESO MENSUAL" → concepto "Nómina", categoría Nómina')


# ----------------------------------------------------------------- editor
def test_editor_live_regex_validation_and_test_panel(qtbot, db_path):
    dlg = RuleEditorDialog(None, db_path)
    qtbot.addWidget(dlg)
    row = dlg.condition_rows[0]
    row.op_combo.setCurrentIndex(row.op_combo.findData("regex"))
    row.value_edit.setText("(abc")
    dlg.concept_check.setChecked(True)
    dlg.concept_edit.setText("X")
    dlg.refresh()
    assert not dlg.error_label.isHidden() and "expresión regular" in dlg.error_label.text()
    assert not dlg.buttons.button(dlg.buttons.StandardButton.Ok).isEnabled()

    row.value_edit.setText(r"mercad\w+")
    dlg.test_edit.setText("Compra MERCADONA centro")
    dlg.refresh()
    assert dlg.error_label.isHidden()
    assert dlg.test_result.text() == "Coincide → concepto «X»"
    dlg.test_edit.setText("Cine")
    dlg.refresh()
    assert dlg.test_result.text().startswith("No coincide")


def test_editor_conditions_add_remove_and_mode(qtbot, db_path):
    dlg = RuleEditorDialog(None, db_path)
    qtbot.addWidget(dlg)
    second = dlg.add_condition()
    second.field_combo.setCurrentIndex(second.field_combo.findData("amount"))
    second.op_combo.setCurrentIndex(second.op_combo.findData("between"))
    second.value_edit.setText("10")
    second.value2_edit.setText("50,5")
    dlg.condition_rows[0].value_edit.setText("cine")
    dlg.mode_combo.setCurrentIndex(dlg.mode_combo.findData("any"))
    dlg.notes_check.setChecked(True)
    dlg.notes_edit.setText("ocio")
    dlg.stop_check.setChecked(True)
    rule, errors = dlg.build()
    assert errors == [] and rule.match_mode == "any" and rule.stop_processing
    assert rule.conditions[1] == {"field": "amount", "op": "between", "value": [1000, 5050]}
    assert rule.actions == [{"type": "set_notes", "value": "ocio"}]
    second.value_edit.setText("abc")
    assert dlg.build()[1]
    dlg.remove_condition(second)
    assert len(dlg.condition_rows) == 1 and dlg.build()[1] == []


def test_editor_preview_lists_before_and_after(qtbot, db_path, data):
    dlg = RuleEditorDialog(None, db_path)
    qtbot.addWidget(dlg)
    fill_contains(dlg, "mercadona", concept="Mercadona", category="Supermercado")
    dlg.update_preview()
    assert dlg.preview.rowCount() == 2
    assert dlg.preview.item(0, 1).text() == MERCADONA
    assert dlg.preview.item(0, 2).text() == "Mercadona"
    assert dlg.preview.item(0, 3).text() == "" and dlg.preview.item(0, 4).text() == "Supermercado"
    assert "2" in dlg.preview_label.text()


def test_editor_loads_existing_rule(qtbot, db_path, conn, data):
    _ids, cats = data
    rule = engine.create_rule(
        "Sup", conditions=[{"field": "amount", "op": "is_expense", "value": None},
                           {"field": "display_concept", "op": "starts_with", "value": "Ca",
                            "case_sensitive": True}],
        actions=[{"type": "set_category", "value": cats["Supermercado"]}],
        match_mode="any", stop_processing=True, conn=conn)
    dlg = RuleEditorDialog(rule, db_path)
    qtbot.addWidget(dlg)
    assert len(dlg.condition_rows) == 2
    assert dlg.condition_rows[1].case_check.isChecked()
    assert dlg.mode_combo.currentData() == "any" and dlg.stop_check.isChecked()
    assert dlg.build()[0].actions == rule.actions and dlg.build()[1] == []


# ----------------------------------------------------------------- página
def test_create_rule_and_apply_retroactively(qtbot, page, conn, data, monkeypatch):
    ids, cats = data
    script_editor(monkeypatch, lambda d: fill_contains(
        d, "mercadona", concept="Mercadona", category="Supermercado", name="Súper"))
    asked = []
    monkeypatch.setattr(messages, "confirm", lambda *a: asked.append(a) or True)
    saved = page.create_rule()
    assert saved is not None and len(asked) == 1 and "2 movimiento" in asked[0][2]
    for key in ("merca1", "merca2"):
        tx = get_transaction(conn, ids[key])
        assert (tx.concept, tx.concept_source, tx.category_id) == (
            "Mercadona", "rule", cats["Supermercado"])
    assert get_transaction(conn, ids["cine"]).concept is None
    assert page.list.count() == 1
    text = page.list.item(0).text()
    assert text.startswith("Súper\nSi el concepto contiene \"mercadona\" → concepto")
    assert "2 movimiento(s) afectado(s)" in text
    assert page.list.item(0).checkState() == Qt.Checked


def test_create_rule_without_retroactive(page, conn, data, monkeypatch):
    ids, _ = data
    script_editor(monkeypatch, lambda d: fill_contains(d, "cine", concept="Cine"))
    monkeypatch.setattr(messages, "confirm", lambda *a: False)
    page.create_rule()
    assert len(services.list_rules(conn)) == 1
    assert get_transaction(conn, ids["cine"]).concept is None  # sin aplicar
    assert "0 movimiento(s) afectado(s)" in page.list.item(0).text()


def test_cancelled_editor_creates_nothing(page, conn, monkeypatch):
    monkeypatch.setattr(RuleEditorDialog, "exec", lambda self: QDialog.Rejected)
    assert page.create_rule() is None and services.list_rules(conn) == []


def test_edit_rule_recalculates(page, conn, data, monkeypatch):
    ids, _ = data
    rule = make_rule(conn, "Merca", "mercadona", "Mercadona")
    engine.recompute_all(conn=conn)
    page.reload()
    page.list.setCurrentRow(0)
    script_editor(monkeypatch, lambda d: d.concept_edit.setText("Súper"))
    monkeypatch.setattr(messages, "confirm", lambda *a: True)
    page.edit_rule()
    assert get_transaction(conn, ids["merca1"]).concept == "Súper"
    assert services.get_rule(conn, rule.id).actions[0]["value"] == "Súper"


def test_toggle_enabled(page, conn, data):
    ids, _ = data
    make_rule(conn, "Merca", "mercadona", "Mercadona")
    engine.recompute_all(conn=conn)
    page.reload()
    page.list.item(0).setCheckState(Qt.Unchecked)
    assert services.list_rules(conn)[0].enabled is False
    assert get_transaction(conn, ids["merca1"]).concept is None  # efectos deshechos
    assert page.list.item(0).checkState() == Qt.Unchecked
    page.list.item(0).setCheckState(Qt.Checked)
    assert services.list_rules(conn)[0].enabled is True


def test_reorder_updates_priority_and_winner(page, conn, data):
    ids, _ = data
    a = make_rule(conn, "A", "mercadona", "Primera", priority=10)
    b = make_rule(conn, "B", "mercadona", "Segunda", priority=20)
    engine.recompute_all(conn=conn)
    assert get_transaction(conn, ids["merca1"]).concept == "Primera"
    page.reload()
    assert page.rule_ids() == [a.id, b.id]
    # arrastrar = mover la fila en el modelo (emite rowsMoved)
    page.list.model().moveRow(page.list.rootIndex(), 1, page.list.rootIndex(), 0)
    assert [r.id for r in services.list_rules(conn)] == [b.id, a.id]
    assert [r.priority for r in services.list_rules(conn)] == [10, 20]
    assert page.rule_ids() == [b.id, a.id]
    assert get_transaction(conn, ids["merca1"]).concept == "Segunda"
    # con los botones
    page.list.setCurrentRow(1)
    page.move_selected(-1)
    assert [r.id for r in services.list_rules(conn)] == [a.id, b.id]
    assert get_transaction(conn, ids["merca1"]).concept == "Primera"
    assert page.selected_rule_id() == a.id


def test_delete_rule_warns_and_recalculates(page, conn, data, monkeypatch):
    ids, _ = data
    a = make_rule(conn, "A", "mercadona", "Primera", priority=10)
    make_rule(conn, "B", "mercadona", "Segunda", priority=20)
    engine.recompute_all(conn=conn)
    page.reload()
    asked = []
    monkeypatch.setattr(messages, "confirm", lambda *a: asked.append(a) or False)
    assert page.delete_rule(a.id) is False and len(services.list_rules(conn)) == 2
    assert "deshacerán" in asked[0][2] and "2 movimiento" in asked[0][2]
    monkeypatch.setattr(messages, "confirm", lambda *a: True)
    assert page.delete_rule(a.id) is True
    assert [r.name for r in services.list_rules(conn)] == ["B"]
    assert get_transaction(conn, ids["merca1"]).concept == "Segunda"  # recalculado con B
    assert page.list.count() == 1


def test_delete_only_rule_reverts_effects(page, conn, data, monkeypatch):
    ids, _ = data
    a = make_rule(conn, "A", "mercadona", "Primera")
    engine.recompute_all(conn=conn)
    page.reload()
    monkeypatch.setattr(messages, "confirm", lambda *a: True)
    page.list.setCurrentRow(0)
    page.delete_button.click()
    assert services.list_rules(conn) == [] and page.list.count() == 0
    tx = get_transaction(conn, ids["merca1"])
    assert tx.concept is None and tx.concept_source == "original"
    assert a.id not in engine.rule_effect_counts(conn=conn)


def test_recompute_all_needs_confirmation(page, conn, data, monkeypatch):
    ids, _ = data
    make_rule(conn, "A", "mercadona", "Primera")
    page.reload()
    monkeypatch.setattr(messages, "confirm", lambda *a: False)
    page.recompute_button.click()
    assert get_transaction(conn, ids["merca1"]).concept is None
    monkeypatch.setattr(messages, "confirm", lambda *a: True)
    page.recompute_button.click()
    assert get_transaction(conn, ids["merca1"]).concept == "Primera"
    assert "2" in page.status_label.text()
    assert "2 movimiento(s) afectado(s)" in page.list.item(0).text()


def test_main_window_uses_rules_page(qtbot, tmp_path):
    from afm.ui.main_window import MainWindow

    win = MainWindow(tmp_path / "x.sqlite")
    qtbot.addWidget(win)
    assert isinstance(win.stack.widget(2), RulesPage)
