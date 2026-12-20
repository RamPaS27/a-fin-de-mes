"""Página «Categorías y etiquetas»: crear, fusionar y borrar con reasignación; buscar parecidos."""
import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from afm.db import services, taxonomy
from afm.db.connection import connect
from afm.db.models import NewTransaction
from afm.db.transactions import get_transaction, insert_transaction, set_transaction_tags
from afm.rules import engine
from afm.ui import messages
from afm.ui.main_window import MainWindow
from afm.ui.pages.categories import CategoriasPage
from afm.ui.taxonomy_dialogs import (
    CategoryEditDialog,
    SimilarSearchDialog,
    TagEditDialog,
    TargetDialog,
)
from afm.ui.widgets import color as color_widgets
from afm.ui.widgets.color import PALETTE, ColorLabel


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
    """Una cuenta con cinco movimientos; «Restauración» y «Ocio» ya existen (semilla)."""
    acc = services.create_account(conn, "Corriente")
    imp = services.create_import(conn, account_id=acc.id, filename="a.csv", file_sha256="1")
    ids = {}
    for i, (concept, cents) in enumerate([
            ("COMPRA BAR PEPE", -1250), ("COMPRA BAR MANOLO", -800),
            ("CINE YELMO", -950), ("COMPRA MERCADONA", -4200), ("NOMINA", 150000)]):
        ids[concept] = insert_transaction(conn, NewTransaction(
            acc.id, imp.id, f"2024-10-{i + 1:02d}", cents, concept, json.dumps([concept]),
            f"k{i}"))
    return ids


@pytest.fixture
def page(qtbot, db_path, data):
    p = CategoriasPage(db_path)
    qtbot.addWidget(p)
    return p


def accept_with(monkeypatch, dialog_cls, fill=None):
    """Sustituye `exec` del diálogo: lo rellena con `fill(dialog)` y lo acepta."""
    def fake_exec(self):
        if fill:
            fill(self)
        self.accept()
        return QDialog.Accepted if self.result() == QDialog.Accepted else QDialog.Rejected

    monkeypatch.setattr(dialog_cls, "exec", fake_exec)


def cat_id(conn, name):
    return services.get_category_by_name(conn, name).id


# ------------------------------------------------------------------ widgets
def test_palette_is_16_distinct_valid_colors():
    assert len(PALETTE) == len(set(PALETTE)) == 16
    assert all(len(c) == 7 and c[0] == "#" for c in PALETTE)


def test_color_label_normalizes_and_contrasts(qtbot):
    label = ColorLabel("Ocio", "#ffeb3b")
    qtbot.addWidget(label)
    assert label.color() == "#FFEB3B"
    assert "color: #000000" in label.styleSheet()  # fondo claro: texto negro
    label.set_color("#1a237e")
    assert "color: #ffffff" in label.styleSheet()


# --------------------------------------------------------------- categorías
def test_tree_shows_nature_color_and_count(page, conn, data):
    cid = cat_id(conn, "Restauración")
    conn.execute("UPDATE transactions SET category_id = ? WHERE original_concept LIKE '%BAR%'",
                 (cid,))
    page.reload()
    page.select_category(cid)
    item = page.category_tree.selectedItems()[0]
    assert item.text(0) == "Restauración"
    assert item.text(1) == "Prescindible"  # etiqueta traducida del valor interno
    assert item.data(1, Qt.UserRole) == "prescindible"
    assert item.text(3) == "2"
    assert isinstance(page.category_tree.itemWidget(item, 2), ColorLabel)


def test_create_category_with_parent_and_color(page, conn, monkeypatch):
    parent = cat_id(conn, "Restauración")

    def fill(dlg):
        dlg.name_edit.setText("Cafeterías")
        dlg.parent_combo.setCurrentIndex(dlg.parent_combo.findData(parent))
        dlg.nature_combo.setCurrentIndex(dlg.nature_combo.findData("prescindible"))
        dlg.color_button.set_color(PALETTE[5])

    accept_with(monkeypatch, CategoryEditDialog, fill)
    created = page.create_category()
    assert created is not None
    saved = services.get_category(conn, created.id)
    assert (saved.name, saved.parent_id, saved.nature, saved.color) == (
        "Cafeterías", parent, "prescindible", PALETTE[5])
    # aparece como hija en el árbol y queda seleccionada
    item = page.category_tree.selectedItems()[0]
    assert item.parent().text(0) == "Restauración"


def test_create_category_rejects_duplicate_name(qtbot, conn):
    dlg = CategoryEditDialog(services.list_categories(conn))
    qtbot.addWidget(dlg)
    dlg.name_edit.setText("restauracion")  # sin tildes ni mayúsculas
    dlg.accept()
    assert dlg.result() != QDialog.Accepted
    assert not dlg.error_label.isHidden()


def test_edit_category_cannot_use_descendant_as_parent(page, conn, monkeypatch):
    parent = services.create_category(conn, "Padre")
    child = services.create_category(conn, "Hija", parent_id=parent.id)
    page.reload()
    seen = {}

    def fill(dlg):
        seen["ids"] = [dlg.parent_combo.itemData(i) for i in range(dlg.parent_combo.count())]

    accept_with(monkeypatch, CategoryEditDialog, fill)
    assert page.edit_category(parent.id)
    assert child.id not in seen["ids"] and parent.id not in seen["ids"]


def test_archive_and_restore_category(page, conn):
    cid = cat_id(conn, "Ocio")
    assert page.toggle_archive_category(cid)
    assert services.get_category(conn, cid).archived
    assert cid not in [c.id for c in services.list_categories(conn)]
    assert page.toggle_archive_category(cid)
    assert not services.get_category(conn, cid).archived


def test_merge_categories_reassigns_transactions_and_rules(page, conn, data, monkeypatch):
    src, dst = cat_id(conn, "Ocio"), cat_id(conn, "Restauración")
    conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?",
                 (src, data["CINE YELMO"]))
    conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?",
                 (dst, data["COMPRA BAR PEPE"]))
    rule = engine.create_rule(
        "Cine", conditions=[engine.text_condition("cine")],
        actions=[{"type": "set_category", "value": src}], conn=conn)
    page.reload()

    def fill(dlg):
        dlg.combo.setCurrentIndex(dlg.combo.findData(dst))

    accept_with(monkeypatch, TargetDialog, fill)
    assert page.merge_category(src)
    assert services.get_category(conn, src) is None
    assert get_transaction(conn, data["CINE YELMO"]).category_id == dst
    assert get_transaction(conn, data["COMPRA BAR PEPE"]).category_id == dst
    assert services.get_rule(conn, rule.id).actions == [{"type": "set_category", "value": dst}]
    assert taxonomy.category_usage(conn)[dst] == taxonomy.Usage(2, 1)


def test_merge_moves_children_to_top_level(conn):
    mid = services.create_category(conn, "Mid")
    leaf = services.create_category(conn, "Leaf", parent_id=mid.id)
    taxonomy.merge_categories(conn, mid.id, leaf.id)  # destino colgaba de la origen
    assert services.get_category(conn, leaf.id).parent_id is None


def test_merge_into_itself_fails(conn):
    cid = cat_id(conn, "Ocio")
    with pytest.raises(ValueError):
        taxonomy.merge_categories(conn, cid, cid)


def test_delete_unused_category_asks_confirmation(page, conn, monkeypatch):
    cid = cat_id(conn, "Salud")
    asked = []
    monkeypatch.setattr(messages, "confirm", lambda *a: asked.append(a) or False)
    assert not page.delete_category(cid)
    assert services.get_category(conn, cid) is not None
    monkeypatch.setattr(messages, "confirm", lambda *a: asked.append(a) or True)
    assert page.delete_category(cid)
    assert services.get_category(conn, cid) is None
    assert len(asked) == 2


def test_delete_used_category_requires_target_and_reassigns(page, conn, data, monkeypatch):
    src, dst = cat_id(conn, "Ocio"), cat_id(conn, "Otros")
    conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?", (src, data["CINE YELMO"]))
    rule = engine.create_rule("Cine", conditions=[engine.text_condition("cine")],
                              actions=[{"type": "set_category", "value": src}], conn=conn)
    page.reload()
    with pytest.raises(ValueError):  # a nivel de servicio también se exige destino
        taxonomy.delete_category(conn, src)

    # cancelar el diálogo de destino no borra nada
    monkeypatch.setattr(TargetDialog, "exec", lambda self: QDialog.Rejected)
    assert not page.delete_category(src)
    assert services.get_category(conn, src) is not None

    seen = {}

    def fill(dlg):
        seen["targets"] = [dlg.combo.itemData(i) for i in range(dlg.combo.count())]
        dlg.combo.setCurrentIndex(dlg.combo.findData(dst))

    accept_with(monkeypatch, TargetDialog, fill)
    assert page.delete_category(src)
    assert src not in seen["targets"]
    assert services.get_category(conn, src) is None
    tx = get_transaction(conn, data["CINE YELMO"])
    assert tx.category_id == dst
    assert services.get_rule(conn, rule.id).actions[0]["value"] == dst


def test_failed_write_shows_message_and_keeps_data(page, conn, monkeypatch):
    warned = []
    monkeypatch.setattr(messages, "warn", lambda *a: warned.append(a))

    def boom(*args, **kwargs):
        raise RuntimeError("disco lleno")

    monkeypatch.setattr(services, "update_category", boom)
    cid = cat_id(conn, "Ocio")
    accept_with(monkeypatch, CategoryEditDialog, lambda d: d.name_edit.setText("Otro nombre"))
    assert not page.edit_category(cid)
    assert len(warned) == 1 and "disco lleno" in warned[0][2]
    assert services.get_category(conn, cid).name == "Ocio"


# ---------------------------------------------------------------- etiquetas
def test_create_rename_recolor_tag(page, conn, monkeypatch):
    accept_with(monkeypatch, TagEditDialog,
                lambda d: (d.name_edit.setText("Restauración"), d.color_button.set_color(PALETTE[1])))
    tag = page.create_tag()
    assert tag is not None
    assert (services.get_tag(conn, tag.id).name, services.get_tag(conn, tag.id).color) == (
        "Restauración", PALETTE[1])
    assert page.tag_tree.topLevelItem(0).text(0) == "Restauración"

    accept_with(monkeypatch, TagEditDialog, lambda d: d.name_edit.setText("Comer fuera"))
    assert page.rename_tag(tag.id)
    assert services.get_tag(conn, tag.id).name == "Comer fuera"

    monkeypatch.setattr(color_widgets, "choose_color", lambda parent, initial: PALETTE[9])
    assert page.change_tag_color(tag.id)
    assert services.get_tag(conn, tag.id).color == PALETTE[9]


def test_merge_tags_keeps_one_tag_per_transaction(page, conn, data, monkeypatch):
    a, b = services.create_tag(conn, "A"), services.create_tag(conn, "B")
    set_transaction_tags(conn, data["CINE YELMO"], [a.id, b.id])
    set_transaction_tags(conn, data["NOMINA"], [a.id])
    rule = engine.create_rule("R", conditions=[engine.text_condition("cine")],
                              actions=[{"type": "add_tags", "value": [a.id, b.id]}], conn=conn)
    page.reload()
    accept_with(monkeypatch, TargetDialog, lambda d: d.combo.setCurrentIndex(d.combo.findData(b.id)))
    assert page.merge_tag(a.id)
    assert services.get_tag(conn, a.id) is None
    assert [t.id for t in get_transaction(conn, data["CINE YELMO"]).tags] == [b.id]
    assert [t.id for t in get_transaction(conn, data["NOMINA"]).tags] == [b.id]
    assert services.get_rule(conn, rule.id).actions == [{"type": "add_tags", "value": [b.id]}]
    assert taxonomy.tag_usage(conn)[b.id].transactions == 2


def test_delete_tag_cleans_transactions_and_rules(page, conn, data, monkeypatch):
    t = services.create_tag(conn, "Ocio")
    set_transaction_tags(conn, data["CINE YELMO"], [t.id])
    rule = engine.create_rule("R", conditions=[engine.text_condition("cine")],
                              actions=[{"type": "add_tags", "value": [t.id]},
                                       {"type": "set_category", "value": cat_id(conn, "Ocio")}],
                              conn=conn)
    page.reload()
    assert page.tag_tree.topLevelItem(0).text(2) == "1"
    monkeypatch.setattr(messages, "confirm", lambda *a: True)
    assert page.delete_tag(t.id)
    assert services.get_tag(conn, t.id) is None
    assert get_transaction(conn, data["CINE YELMO"]).tags == []
    assert [a["type"] for a in services.get_rule(conn, rule.id).actions] == ["set_category"]


# ------------------------------------------------------------ ver movimientos
def test_view_buttons_emit_signals(qtbot, page, conn):
    cid = cat_id(conn, "Ocio")
    page.select_category(cid)
    with qtbot.waitSignal(page.view_category_requested) as sig:
        qtbot.mouseClick(page.view_category_button, Qt.LeftButton)
    assert sig.args == [cid]
    t = services.create_tag(conn, "X")
    page.reload()
    page.select_tag(t.id)
    with qtbot.waitSignal(page.view_tag_requested) as sig:
        qtbot.mouseClick(page.view_tag_button, Qt.LeftButton)
    assert sig.args == [t.id]


def test_main_window_opens_transactions_filtered(qtbot, db_path, data, conn):
    win = MainWindow(db_path)
    qtbot.addWidget(win)
    win.show()
    cid = cat_id(conn, "Ocio")
    conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?", (cid, data["CINE YELMO"]))
    win.sidebar.setCurrentRow(3)
    cat_page = win.stack.currentWidget()
    cat_page.select_category(cid)
    cat_page.view_category_transactions()
    assert win.stack.currentIndex() == 0
    tx_page = win.stack.currentWidget()
    assert tx_page.current_filter().category_id == cid
    assert tx_page.model.rowCount() == 1


# --------------------------------------------------------- buscar parecidos
def open_search(qtbot, db_path, kind, target):
    dlg = SimilarSearchDialog(kind, target, db_path)
    qtbot.addWidget(dlg)
    return dlg


def test_search_text_and_assign_category_with_rule(qtbot, db_path, conn, data):
    cid = cat_id(conn, "Restauración")
    dlg = open_search(qtbot, db_path, "category", cid)
    assert not dlg.ok_button.isEnabled()  # hasta que se busca
    dlg.pattern_edit.setText("compra bar")
    dlg.search()
    assert dlg.table.rowCount() == 2
    assert dlg.ok_button.isEnabled()
    # desmarca una fila
    dlg.table.item(0, 0).setCheckState(Qt.Unchecked)
    kept = dlg.checked_ids()
    assert len(kept) == 1
    dlg.rule_check.setChecked(True)
    dlg.accept()
    assert dlg.result() == QDialog.Accepted
    assert dlg.assigned_count == 1
    tx = get_transaction(conn, kept[0])
    assert (tx.category_id, tx.category_source) == (cid, "manual")
    others = [i for n, i in data.items() if "BAR" in n and i != kept[0]]
    assert get_transaction(conn, others[0]).category_id is None  # la desmarcada no cambia
    rule = dlg.created_rule
    assert rule and rule.conditions[0]["op"] == "contains"
    assert rule.actions == [{"type": "set_category", "value": cid}]
    # la regla actúa en lo futuro: un movimiento nuevo con ese texto se categoriza
    acc = services.list_accounts(conn)[0]
    imp = services.list_imports(conn)[0]
    new_id = insert_transaction(conn, NewTransaction(
        acc.id, imp.id, "2024-11-01", -500, "COMPRA BAR NUEVO", "[]", "knew"))
    engine.apply_retroactive(rule, [new_id], conn=conn)
    assert get_transaction(conn, new_id).category_id == cid


def test_search_regex_and_assign_tag(qtbot, db_path, conn, data):
    tag = services.create_tag(conn, "Bares")
    dlg = open_search(qtbot, db_path, "tag", tag.id)
    dlg.regex_check.setChecked(True)
    dlg.pattern_edit.setText(r"BAR (PEPE|MANOLO)$")
    dlg.search()
    assert dlg.table.rowCount() == 2
    dlg.rule_check.setChecked(True)
    dlg.accept()
    assert dlg.assigned_count == 2
    for name in ("COMPRA BAR PEPE", "COMPRA BAR MANOLO"):
        assert [t.id for t in get_transaction(conn, data[name]).tags] == [tag.id]
    assert dlg.created_rule.conditions[0]["op"] == "regex"
    assert dlg.created_rule.actions == [{"type": "add_tags", "value": [tag.id]}]
    assert taxonomy.tag_usage(conn)[tag.id] == taxonomy.Usage(2, 1)


def test_search_invalid_regex_and_stale_results(qtbot, db_path, conn, data):
    dlg = open_search(qtbot, db_path, "category", cat_id(conn, "Ocio"))
    dlg.regex_check.setChecked(True)
    dlg.pattern_edit.setText("(")
    dlg.search()
    assert not dlg.error_label.isHidden()
    assert not dlg.ok_button.isEnabled()
    dlg.regex_check.setChecked(False)
    dlg.pattern_edit.setText("cine")
    dlg.search()
    assert dlg.ok_button.isEnabled() and dlg.error_label.isHidden()
    dlg.pattern_edit.setText("cine yelmo")  # cambia el texto: hay que volver a buscar
    assert not dlg.ok_button.isEnabled()


def test_search_without_rule_changes_no_rules(qtbot, db_path, conn, data):
    dlg = open_search(qtbot, db_path, "category", cat_id(conn, "Ocio"))
    dlg.pattern_edit.setText("cine")
    dlg.search()
    dlg.accept()
    assert dlg.created_rule is None
    assert services.list_rules(conn) == []


def test_page_find_similar_opens_dialog(page, conn, monkeypatch):
    opened = []
    monkeypatch.setattr(SimilarSearchDialog, "exec", lambda self: opened.append(self) or 0)
    assert page.find_similar("category") is None  # sin selección
    page.select_category(cat_id(conn, "Ocio"))
    assert page.find_similar("category") is opened[0]


# ------------------------------------------------------------ subcategorías
def test_parent_combo_offers_only_other_top_level_categories(conn):
    rest = cat_id(conn, "Restauración")
    ocio = cat_id(conn, "Ocio")
    sub = services.create_category(conn, "Cafeterías", parent_id=rest)
    cats = services.list_categories(conn)
    dlg = CategoryEditDialog(cats, services.get_category(conn, ocio))
    offered = [dlg.parent_combo.itemData(i) for i in range(dlg.parent_combo.count())]
    assert sub.id not in offered and ocio not in offered and rest in offered
    assert dlg.parent_combo.isEnabled()


def test_parent_combo_disabled_when_category_has_children(conn):
    rest = cat_id(conn, "Restauración")
    services.create_category(conn, "Cafeterías", parent_id=rest)
    dlg = CategoryEditDialog(services.list_categories(conn), services.get_category(conn, rest))
    assert not dlg.parent_combo.isEnabled()
    assert dlg.parent_combo.toolTip() == (
        "Tiene subcategorías, así que no puede ser subcategoría de otra")
    assert dlg.values()["parent_id"] is None


def test_new_subcategory_with_a_subcategory_selected_uses_its_parent(page, conn, monkeypatch):
    rest = cat_id(conn, "Restauración")
    sub = services.create_category(conn, "Cafeterías", parent_id=rest)
    page.reload()
    page.select_category(sub.id)
    seen = {}

    def fill(dlg):
        seen["parent"] = dlg.values()["parent_id"]
        dlg.name_edit.setText("Terrazas")

    accept_with(monkeypatch, CategoryEditDialog, fill)
    page._create_subcategory()
    assert seen["parent"] == rest
    assert services.get_category_by_name(conn, "Terrazas").parent_id == rest


def test_category_combo_orders_and_labels_subcategories(qtbot, conn):
    from PySide6.QtWidgets import QComboBox

    from afm.ui.transaction_dialogs import fill_category_combo
    rest = cat_id(conn, "Restauración")
    services.create_category(conn, "Cafeterías", parent_id=rest)
    combo = QComboBox()
    qtbot.addWidget(combo)
    fill_category_combo(combo, services.list_categories(conn), empty_text="Todas")
    texts = [combo.itemText(i) for i in range(combo.count())]
    assert texts[0] == "Todas"
    assert texts[texts.index("Restauración") + 1] == "Restauración › Cafeterías"
    assert not combo.itemIcon(texts.index("Restauración › Cafeterías")).isNull()
