"""Página «Movimientos»: filtros, carga diferida, edición en línea, restaurar y crear regla."""
import json
from datetime import date

import pytest
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QAbstractItemView, QDialog, QLineEdit

from afm.db import services
from afm.db.connection import connect
from afm.db.models import NewTransaction, TransactionFilter
from afm.db.splits import NewSplit, get_splits, set_splits
from afm.db.transactions import (
    get_transaction,
    insert_transaction,
    set_transaction_tags,
    transaction_totals,
)
from afm.db.transfers import find_transfer_pairs, get_transfer, link_transfer
from afm.i18n import format_date, format_money
from afm.rules import engine
from afm.ui import messages
from afm.ui.pages.transactions import (
    COL_ACCOUNT,
    COL_AMOUNT,
    COL_BALANCE,
    COL_CATEGORY,
    COL_CONCEPT,
    COL_DATE,
    COL_NOTES,
    COL_TAGS,
    TX_ROLE,
    TransactionsModel,
    TransactionsPage,
    month_range,
    period_range,
)
from afm.ui.rule_dialog import RuleDialog
from afm.ui.split_dialog import SplitDialog
from afm.ui.theme import current_theme
from afm.ui.transaction_dialogs import CategoryDialog, RawRowDialog, TagsDialog
from afm.ui.transfer_dialogs import TransferLinkDialog, TransferSuggestionsDialog

TODAY = date(2024, 11, 15)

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
    """Dos cuentas y movimientos de octubre y noviembre de 2024."""
    a1 = services.create_account(conn, "Corriente")
    a2 = services.create_account(conn, "Ahorro")
    i1 = services.create_import(conn, account_id=a1.id, filename="a.csv", file_sha256="1")
    i2 = services.create_import(conn, account_id=a2.id, filename="b.csv", file_sha256="2")
    n = 0

    def add(acc, imp, d, cents, concept, balance=None, raw=None):
        nonlocal n
        n += 1
        return insert_transaction(conn, NewTransaction(
            acc.id, imp.id, d, cents, concept, json.dumps(raw or {"Concepto": concept}),
            f"k{n}", balance_cents=balance))

    ids = {
        "nomina": add(a1, i1, "2024-10-01", 185000, "Nómina octubre", 285000),
        "luz": add(a1, i1, "2024-10-02", -6430, "Recibo luz Iberdrola", 278570),
        "merca1": add(a1, i1, "2024-10-20", -4215, MERCADONA, 274355,
                      {"Fecha": "20/10/2024", "Concepto": MERCADONA, "Importe": "-42,15"}),
        "merca2": add(a1, i1, "2024-11-03", -3890, MERCADONA.replace("1234", "5678")),
        "cine": add(a2, i2, "2024-11-05", -1200, "Cine Yelmo"),
        "nomina2": add(a1, i1, "2024-11-01", 190000, "Nómina noviembre"),
    }
    cats = {c.name: c.id for c in services.list_categories(conn)}
    return ids, cats, (a1.id, a2.id)


@pytest.fixture
def page(qtbot, db_path, data):
    p = TransactionsPage(db_path, today=lambda: TODAY)
    qtbot.addWidget(p)
    p.show()
    return p


def concepts(page):
    m = page.model
    return [m.index(r, COL_CONCEPT).data() for r in range(m.rowCount())]


def idx(page, tx_id, col):
    return page.model.index(page.model.row_of(tx_id), col)


def choose(combo, text):
    combo.setCurrentIndex(combo.findText(text))
    assert combo.currentText() == text


# ----------------------------------------------------------------- periodos
def test_period_helpers():
    assert month_range(2024, 2) == ("2024-02-01", "2024-02-29")
    assert month_range(2024, 12) == ("2024-12-01", "2024-12-31")
    assert period_range("this_month", TODAY) == ("2024-11-01", "2024-11-30")
    assert period_range("last_month", TODAY) == ("2024-10-01", "2024-10-31")
    assert period_range("last_month", date(2025, 1, 10)) == ("2024-12-01", "2024-12-31")
    assert period_range("month", TODAY, year=2023, month=6) == ("2023-06-01", "2023-06-30")
    assert period_range("range", TODAY, date_from=date(2024, 1, 2)) == ("2024-01-02", None)
    assert period_range("all", TODAY) == (None, None)


# ------------------------------------------------------------------ columnas
def test_columns_and_formatting(page, data):
    ids, _cats, (_a1, _a2) = data
    m = page.model
    assert [m.headerData(c, Qt.Horizontal) for c in range(m.columnCount())] == [
        "Fecha", "Cuenta", "Concepto", "Categoría", "Etiquetas", "Importe", "Saldo", "Notas"]
    # más reciente primero
    assert m.transaction_at(0).id == ids["cine"]
    assert m.index(0, COL_DATE).data() == format_date("2024-11-05")
    row = m.row_of(ids["nomina"])
    assert m.index(row, COL_ACCOUNT).data() == "Corriente"
    assert m.index(row, COL_AMOUNT).data() == "1.850,00\u00a0€"
    assert m.index(row, COL_BALANCE).data() == "2.850,00\u00a0€"
    assert m.index(m.row_of(ids["cine"]), COL_BALANCE).data() == ""
    assert m.index(row, COL_AMOUNT).data(Qt.ForegroundRole).name().upper() == current_theme().income.upper()
    luz = m.row_of(ids["luz"])
    assert m.index(luz, COL_AMOUNT).data(Qt.ForegroundRole).name().upper() == current_theme().expense.upper()
    assert m.index(luz, COL_CATEGORY).data() == "Sin categoría"


def test_category_dot_and_tag_chips(page, conn, data):
    ids, cats, _ = data
    tag = services.create_tag(conn, "viaje", color="#112233")
    services.create_tag(conn, "casa")
    set_transaction_tags(conn, ids["cine"], [tag.id])
    conn.execute("UPDATE transactions SET category_id = ?, category_source = 'manual' WHERE id = ?",
                 (cats["Ocio"], ids["cine"]))
    page.model.reload_reference()
    page.reload()
    cat_idx = idx(page, ids["cine"], COL_CATEGORY)
    assert cat_idx.data() == "Ocio"
    assert not cat_idx.data(Qt.DecorationRole).isNull()
    assert idx(page, ids["cine"], COL_TAGS).data() == "viaje"
    tx = idx(page, ids["cine"], COL_TAGS).data(TX_ROLE)
    assert [(t.name, t.color) for t in tx.tags] == [("viaje", "#112233")]
    # el delegado de etiquetas se puede pintar sin fallar
    pix = page.table.grab()
    assert not pix.isNull()


# ------------------------------------------------------------------ filtros
def test_filter_period(page):
    assert page.model.total == 6 and page.count_label.text() == "6 movimiento(s)"
    choose(page.period_combo, "Este mes")
    assert sorted(concepts(page)) == sorted(
        [MERCADONA.replace("1234", "5678"), "Cine Yelmo", "Nómina noviembre"])
    choose(page.period_combo, "Mes anterior")
    assert page.model.total == 3
    choose(page.period_combo, "Un mes…")
    assert page.month_combo.isVisible() and page.year_spin.isVisible()
    page.month_combo.setCurrentIndex(9)  # octubre
    page.year_spin.setValue(2024)
    assert page.model.total == 3
    page.year_spin.setValue(2023)
    assert page.model.total == 0
    page.year_spin.setValue(2024)
    page.month_combo.setCurrentIndex(10)
    assert page.model.total == 3
    choose(page.period_combo, "Rango…")
    assert page.from_edit.isVisible() and not page.month_combo.isVisible()
    page.from_edit.setDate(QDate(2024, 10, 2))
    page.to_edit.setDate(QDate(2024, 11, 1))
    assert sorted(concepts(page)) == sorted(
        ["Recibo luz Iberdrola", MERCADONA, "Nómina noviembre"])
    choose(page.period_combo, "Todo")
    assert page.model.total == 6


def test_filter_account_category_tag_kind(page, conn, data):
    ids, cats, (_a1, _a2) = data
    tag = services.create_tag(conn, "fijo")
    set_transaction_tags(conn, ids["luz"], [tag.id])
    conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?",
                 (cats["Suministros"], ids["luz"]))
    page.model.reload_reference()
    page._fill_filter_combos()
    page.reload()

    choose(page.account_combo, "Ahorro")
    assert concepts(page) == ["Cine Yelmo"]
    choose(page.account_combo, "Todas las cuentas")
    choose(page.category_combo, "Suministros")
    assert concepts(page) == ["Recibo luz Iberdrola"]
    choose(page.category_combo, "Todas las categorías")
    choose(page.tag_combo, "fijo")
    assert concepts(page) == ["Recibo luz Iberdrola"]
    choose(page.tag_combo, "Todas las etiquetas")
    choose(page.kind_combo, "Solo ingresos")
    assert sorted(concepts(page)) == ["Nómina noviembre", "Nómina octubre"]
    choose(page.kind_combo, "Solo gastos")
    assert page.model.total == 4
    assert page.model.totals.income_cents == 0


def test_filter_uncategorized_and_text(page, conn, data):
    ids, cats, _ = data
    conn.execute("UPDATE transactions SET category_id = ? WHERE id <> ?",
                 (cats["Otros"], ids["luz"]))
    page.uncategorized_check.setChecked(True)
    assert concepts(page) == ["Recibo luz Iberdrola"]
    assert not page.category_combo.isEnabled()
    page.uncategorized_check.setChecked(False)
    assert page.category_combo.isEnabled() and page.model.total == 6

    # la búsqueda mira el concepto mostrado y el original (sin tildes ni mayúsculas)
    page.model.set_concept(ids["cine"], "Ocio con amigos")
    page.search_edit.setText("NOMINA")
    page._search_timer.timeout.emit()
    assert sorted(concepts(page)) == ["Nómina noviembre", "Nómina octubre"]
    page.search_edit.setText("yelmo")  # original; el mostrado es otro
    page._search_timer.timeout.emit()
    assert concepts(page) == ["Ocio con amigos"]
    page.search_edit.setText("amigos")  # mostrado
    page._search_timer.timeout.emit()
    assert concepts(page) == ["Ocio con amigos"]


def test_search_is_debounced(page, qtbot):
    page.search_edit.setText("luz")
    qtbot.waitUntil(lambda: page.model.total == 1, timeout=3000)
    assert concepts(page) == ["Recibo luz Iberdrola"]


def test_bottom_bar_totals(page, data):
    assert page.income_label.text() == "Ingresos: 3.750,00\u00a0€"
    assert page.expense_label.text() == "Gastos: -157,35\u00a0€"
    assert page.balance_label.text() == "Balance: 3.592,65\u00a0€"
    choose(page.period_combo, "Mes anterior")
    assert page.income_label.text() == "Ingresos: 1.850,00\u00a0€"
    assert page.expense_label.text() == "Gastos: -106,45\u00a0€"
    assert current_theme().income in page.income_label.styleSheet()
    assert current_theme().expense in page.expense_label.styleSheet()


# ------------------------------------------------------------- carga diferida
def test_lazy_loading(db_path, data, qtbot):
    model = TransactionsModel(db_path, page_size=4)
    model.reload_reference()
    model.reload()
    assert model.rowCount() == 4 and model.total == 6 and model.canFetchMore()
    model.fetchMore()
    assert model.rowCount() == 6 and not model.canFetchMore()
    dates = [model.transaction_at(r).op_date for r in range(6)]
    assert dates == sorted(dates, reverse=True)


def test_scrolling_loads_more(db_path, data, qtbot):
    p = TransactionsPage(db_path, today=lambda: TODAY, page_size=2)
    qtbot.addWidget(p)
    p.resize(900, 120)
    p.show()
    assert p.model.rowCount() == 2
    bar = p.table.verticalScrollBar()
    for _ in range(4):
        bar.setValue(bar.maximum())
    qtbot.waitUntil(lambda: p.model.rowCount() == 6, timeout=3000)


# ------------------------------------------------------- concepto original
def test_show_original_toggle_icon_and_tooltip(page, conn, data):
    ids, _cats, _ = data
    rule = engine.create_rule(
        "Supermercado Mercadona", conditions=[{"field": "original_concept", "op": "contains",
                                               "value": "MERCADONA"}],
        actions=[{"type": "set_concept", "value": "Mercadona"}], conn=conn)
    engine.apply_retroactive(rule, [ids["merca1"]], conn=conn)
    page.model.set_concept(ids["luz"], "Luz de casa")
    page.model.reload_reference()
    page.reload()

    merca, luz, cine = (idx(page, ids[k], COL_CONCEPT) for k in ("merca1", "luz", "cine"))
    assert merca.data() == "Mercadona" and luz.data() == "Luz de casa"
    # icono: solo si el mostrado no es el original; distinto para regla y manual
    assert not merca.data(Qt.DecorationRole).isNull()
    assert not luz.data(Qt.DecorationRole).isNull()
    assert merca.data(Qt.DecorationRole).cacheKey() != luz.data(Qt.DecorationRole).cacheKey()
    assert cine.data(Qt.DecorationRole) is None
    # tooltip con el original en toda la fila e indicación del origen
    assert MERCADONA in merca.data(Qt.ToolTipRole)
    assert "Cambiado por la regla «Supermercado Mercadona»" in merca.data(Qt.ToolTipRole)
    assert "Cambiado manualmente" in luz.data(Qt.ToolTipRole)
    assert "Recibo luz Iberdrola" in idx(page, ids["luz"], COL_AMOUNT).data(Qt.ToolTipRole)
    assert "Cambiado" not in cine.data(Qt.ToolTipRole)

    page.original_check.setChecked(True)
    assert merca.data() == MERCADONA and luz.data() == "Recibo luz Iberdrola"
    assert merca.data(Qt.DecorationRole) is None
    assert not (page.model.flags(merca) & Qt.ItemIsEditable)  # no se edita lo que no se ve
    page.original_check.setChecked(False)
    assert merca.data() == "Mercadona" and page.model.flags(merca) & Qt.ItemIsEditable


# ------------------------------------------------------------ edición en línea
def test_inline_edit_concept_is_manual(page, conn, data):
    ids, *_ = data
    index = idx(page, ids["luz"], COL_CONCEPT)
    page.table.setCurrentIndex(index)
    page.table.edit(index)
    editor = page.table.viewport().findChild(QLineEdit)
    assert editor is not None and editor.text() == "Recibo luz Iberdrola"
    editor.setText("  Luz octubre ")
    page.table.commitData(editor)
    page.table.closeEditor(editor, page.table.itemDelegate().EndEditHint.NoHint)

    tx = get_transaction(conn, ids["luz"])
    assert (tx.concept, tx.concept_source) == ("Luz octubre", "manual")
    assert tx.original_concept == "Recibo luz Iberdrola"  # el original no se toca
    assert index.data() == "Luz octubre"


def test_inline_edit_concept_unchanged_or_empty(page, conn, data):
    ids, *_ = data
    index = idx(page, ids["luz"], COL_CONCEPT)
    assert page.model.setData(index, "Recibo luz Iberdrola") is False  # sin cambios
    assert get_transaction(conn, ids["luz"]).concept_source == "original"
    page.model.setData(index, "Otra cosa")
    assert page.model.setData(index, "   ") is True  # vacío = volver al original
    tx = get_transaction(conn, ids["luz"])
    assert (tx.concept, tx.concept_source) == (None, "original")


def test_inline_edit_category_combo(page, conn, data):
    ids, cats, _ = data
    index = idx(page, ids["luz"], COL_CATEGORY)
    delegate = page.table.itemDelegateForColumn(COL_CATEGORY)
    editor = delegate.createEditor(page.table.viewport(), None, index)
    delegate.setEditorData(editor, index)
    assert editor.currentText() == "Sin categoría"
    assert not editor.itemIcon(editor.findText("Suministros")).isNull()  # con color
    editor.setCurrentIndex(editor.findText("Suministros"))
    delegate.setModelData(editor, page.model, index)

    tx = get_transaction(conn, ids["luz"])
    assert (tx.category_id, tx.category_source) == (cats["Suministros"], "manual")
    assert index.data() == "Suministros"

    editor.setCurrentIndex(0)  # «Sin categoría»
    delegate.setModelData(editor, page.model, index)
    assert get_transaction(conn, ids["luz"]).category_id is None


def test_inline_edit_notes(page, conn, data):
    ids, *_ = data
    index = idx(page, ids["luz"], COL_NOTES)
    assert page.model.setData(index, "revisar contrato")
    tx = get_transaction(conn, ids["luz"])
    assert (tx.notes, tx.notes_source) == ("revisar contrato", "manual")
    assert index.data() == "revisar contrato"
    page.model.setData(index, "")
    assert get_transaction(conn, ids["luz"]).notes is None


def test_edit_tags_dialog_single(page, conn, data, qtbot, monkeypatch):
    ids, *_ = data
    services.create_tag(conn, "a")
    services.create_tag(conn, "b")
    page.model.reload_reference()
    seen = {}

    def fake_exec(self):
        seen["selected"] = self.selected_ids()
        self.list.item(1).setCheckState(Qt.Checked)  # marca «b»
        self.accept()
        return QDialog.Accepted

    monkeypatch.setattr(TagsDialog, "exec", fake_exec)
    # el doble clic sobre las etiquetas abre el diálogo en lugar de un editor en línea
    index = idx(page, ids["cine"], COL_TAGS)
    page.table.scrollTo(index)
    pos = page.table.visualRect(index).center()
    qtbot.mouseClick(page.table.viewport(), Qt.LeftButton, pos=pos)  # selecciona la celda
    qtbot.mouseDClick(page.table.viewport(), Qt.LeftButton, pos=pos)
    assert seen["selected"] == []
    assert page.table.viewport().findChild(QLineEdit) is None
    tx = get_transaction(conn, ids["cine"])
    assert [(t.name, t.source) for t in tx.tags] == [("b", "manual")]
    assert idx(page, ids["cine"], COL_TAGS).data() == "b"


# ------------------------------------------------------------ menú contextual
def action(menu, text):
    for a in menu.actions():
        if a.text() == text:
            return a
        if a.menu():
            for sub in a.menu().actions():
                if sub.text() == text:
                    return sub
    raise AssertionError(text)


def test_context_menu_restore_original(page, conn, data, monkeypatch):
    ids, cats, _ = data
    row = page.model.row_of(ids["luz"])
    page.model.set_concept(ids["luz"], "Luz de casa")
    page.model.set_category([ids["luz"]], cats["Suministros"])
    page.model.set_notes(ids["luz"], "nota")
    assert page.build_context_menu([]) is None

    menu = page.build_context_menu([row])
    action(menu, "Concepto").trigger()
    tx = get_transaction(conn, ids["luz"])
    assert (tx.concept, tx.concept_source) == (None, "original")
    assert tx.category_id == cats["Suministros"] and tx.notes == "nota"
    assert idx(page, ids["luz"], COL_CONCEPT).data() == "Recibo luz Iberdrola"

    action(menu, "Categoría").trigger()
    tx = get_transaction(conn, ids["luz"])
    assert (tx.category_id, tx.category_source) == (None, "none") and tx.notes == "nota"

    page.model.set_concept(ids["luz"], "Otra vez")
    page.model.set_category([ids["luz"]], cats["Ocio"])
    asked = []
    monkeypatch.setattr(messages, "confirm", lambda p, t, text: asked.append(text) or False)
    action(menu, "Todo").trigger()  # con notas pide confirmación; si se rechaza no hace nada
    assert asked and get_transaction(conn, ids["luz"]).concept == "Otra vez"
    monkeypatch.setattr(messages, "confirm", lambda p, t, text: True)
    action(menu, "Todo").trigger()
    tx = get_transaction(conn, ids["luz"])
    assert (tx.concept, tx.category_id, tx.notes) == (None, None, None)
    assert (tx.concept_source, tx.category_source, tx.notes_source) == ("original", "none", "none")


def test_restore_also_undoes_rule_changes(page, conn, data):
    ids, *_ = data
    rule = engine.create_rule(
        "Cine", conditions=[{"field": "original_concept", "op": "contains", "value": "yelmo"}],
        actions=[{"type": "set_concept", "value": "Cine"}], conn=conn)
    engine.apply_retroactive(rule, [ids["cine"]], conn=conn)
    page.model.reload_reference()
    page.reload()
    assert idx(page, ids["cine"], COL_CONCEPT).data() == "Cine"
    row = page.model.row_of(ids["cine"])
    action(page.build_context_menu([row]), "Concepto").trigger()
    assert idx(page, ids["cine"], COL_CONCEPT).data() == "Cine Yelmo"


def test_multi_edit_category_and_tags(page, conn, data, monkeypatch):
    ids, cats, _ = data
    t1, t2 = services.create_tag(conn, "uno"), services.create_tag(conn, "dos")
    set_transaction_tags(conn, ids["luz"], [t1.id])
    page.model.reload_reference()
    page.reload()
    rows = [page.model.row_of(ids[k]) for k in ("luz", "merca1", "merca2")]
    menu = page.build_context_menu(rows)
    assert not action(menu, "Crear regla a partir de este movimiento…").isEnabled()
    assert not action(menu, "Ver fila original del banco").isEnabled()

    def fake_category(self):
        self.combo.setCurrentIndex(self.combo.findText("Supermercado"))
        self.accept()
        return QDialog.Accepted

    monkeypatch.setattr(CategoryDialog, "exec", fake_category)
    action(menu, "Asignar categoría a la selección…").trigger()
    for k in ("luz", "merca1", "merca2"):
        tx = get_transaction(conn, ids[k])
        assert (tx.category_id, tx.category_source) == (cats["Supermercado"], "manual")
    assert get_transaction(conn, ids["cine"]).category_id is None

    mode = {"replace": False}

    def fake_tags(self):
        self.list.item(0).setCheckState(Qt.Checked)  # por orden alfabético: «dos», «uno»
        self.list.item(1).setCheckState(Qt.Unchecked)
        if mode["replace"]:
            self.list.item(0).setCheckState(Qt.Unchecked)
            self.list.item(1).setCheckState(Qt.Checked)
            self.replace_radio.setChecked(True)
        self.accept()
        return QDialog.Accepted

    def tag_names():
        return {k: [t.name for t in get_transaction(conn, ids[k]).tags]
                for k in ("luz", "merca1", "merca2")}

    monkeypatch.setattr(TagsDialog, "exec", fake_tags)
    action(menu, "Asignar etiquetas a la selección…").trigger()  # añadir «dos»
    assert tag_names() == {"luz": ["dos", "uno"], "merca1": ["dos"], "merca2": ["dos"]}
    mode["replace"] = True
    action(menu, "Asignar etiquetas a la selección…").trigger()  # sustituir por «uno»
    assert tag_names() == {"luz": ["uno"], "merca1": ["uno"], "merca2": ["uno"]}
    assert t1.id != t2.id and page.model.total == 6  # las filas siguen ahí tras editar


def test_view_raw_row(page, data, monkeypatch):
    ids, *_ = data
    shown = []
    monkeypatch.setattr(RawRowDialog, "exec", lambda self: shown.append(self) or 0)
    row = page.model.row_of(ids["merca1"])
    action(page.build_context_menu([row]), "Ver fila original del banco").trigger()
    dlg = shown[0]
    cells = [(dlg.table.item(r, 0).text(), dlg.table.item(r, 1).text())
             for r in range(dlg.table.rowCount())]
    assert cells == [("Fecha", "20/10/2024"), ("Concepto", MERCADONA), ("Importe", "-42,15")]


# ---------------------------------------------------------------- crear regla
def test_create_rule_from_transaction(page, conn, data, monkeypatch):
    ids, cats, _ = data
    # el usuario corrige el concepto y la categoría de un Mercadona
    page.model.set_concept(ids["merca1"], "Mercadona")
    page.model.set_category([ids["merca1"]], cats["Supermercado"])
    row = page.model.row_of(ids["merca1"])
    dialogs = []

    def fake_exec(self):
        dialogs.append(self)
        self.accept()
        return QDialog.Accepted

    monkeypatch.setattr(RuleDialog, "exec", fake_exec)
    action(page.build_context_menu([row]), "Crear regla a partir de este movimiento…").trigger()

    dlg = dialogs[0]
    # precargado con la sugerencia del motor
    assert dlg.pattern_edit.text() == "MERCADONA VALENCIA"
    assert dlg.concept_check.isChecked() and dlg.concept_edit.text() == "Mercadona"
    assert dlg.category_check.isChecked()
    assert dlg.category_combo.currentText() == "Supermercado"
    # vista previa: el otro Mercadona (el de noviembre) cambiaría
    assert dlg.preview.rowCount() == 1
    assert dlg.checked_ids() == [ids["merca2"]]
    assert dlg.preview.item(0, 1).text() == MERCADONA.replace("1234", "5678")
    assert dlg.preview.item(0, 2).text() == "Mercadona"
    assert dlg.preview.item(0, 4).text() == "Supermercado"

    rules = services.list_rules(conn)
    assert len(rules) == 1 and rules[0].conditions[0]["value"] == "MERCADONA VALENCIA"
    assert dlg.created_rule.id == rules[0].id and dlg.applied_count == 1
    other = get_transaction(conn, ids["merca2"])
    assert (other.concept, other.concept_source, other.concept_rule_id) == (
        "Mercadona", "rule", rules[0].id)
    assert (other.category_id, other.category_source) == (cats["Supermercado"], "rule")
    # la página ya muestra el cambio y sabe de qué regla viene
    shown = idx(page, ids["merca2"], COL_CONCEPT)
    assert shown.data() == "Mercadona"
    assert f"«{rules[0].name}»" in shown.data(Qt.ToolTipRole)
    # el movimiento editado a mano sigue siendo manual
    assert get_transaction(conn, ids["merca1"]).concept_source == "manual"


def test_create_rule_dialog_unchecked_rows_and_no_apply(qtbot, db_path, conn, data):
    ids, _cats, _ = data
    tx = get_transaction(conn, ids["merca1"])
    dlg = RuleDialog(tx, db_path)
    qtbot.addWidget(dlg)
    dlg.concept_check.setChecked(True)
    dlg.concept_edit.setText("Súper")
    dlg.update_preview()
    assert sorted(dlg.checked_ids()) == sorted([ids["merca1"], ids["merca2"]])
    dlg.preview.item(0, 0).setCheckState(Qt.Unchecked)
    kept = dlg.checked_ids()
    assert len(kept) == 1
    dlg.accept()
    assert dlg.result() == QDialog.Accepted
    changed = [k for k in ("merca1", "merca2")
               if get_transaction(conn, ids[k]).concept == "Súper"]
    assert changed == [k for k in ("merca1", "merca2") if ids[k] in kept]


def test_create_rule_dialog_validation_and_no_retroactive(qtbot, db_path, conn, data):
    ids, *_ = data
    dlg = RuleDialog(get_transaction(conn, ids["cine"]), db_path)
    qtbot.addWidget(dlg)
    dlg.pattern_edit.setText("   ")
    dlg.concept_check.setChecked(True)
    dlg.concept_edit.setText("Cine")
    dlg.update_preview()
    assert dlg.preview.rowCount() == 0 and dlg.error_label.text()
    dlg.accept()  # inválida: no se cierra ni se crea nada
    assert dlg.result() != QDialog.Accepted and services.list_rules(conn) == []

    dlg.pattern_edit.setText("yelmo")
    dlg.update_preview()
    assert dlg.checked_ids() == [ids["cine"]]
    dlg.apply_check.setChecked(False)
    dlg.accept()
    assert len(services.list_rules(conn)) == 1
    assert get_transaction(conn, ids["cine"]).concept is None  # solo la regla; sin aplicar


def test_refresh_on_show_picks_up_new_data(page, conn, data):
    _ids, _cats, (a1, _a2) = data
    imp = services.list_imports(conn)[0]
    insert_transaction(conn, NewTransaction(a1, imp.id, "2024-11-10", -500, "Café", "{}", "zz"))
    page.hide()
    page.show()
    assert page.model.total == 7
    assert page.count_label.text() == "7 movimiento(s)"


def test_main_window_uses_transactions_page(qtbot, tmp_path):
    from afm.ui.main_window import MainWindow

    win = MainWindow(tmp_path / "x.sqlite")
    qtbot.addWidget(win)
    assert isinstance(win.stack.widget(0), TransactionsPage)


def test_show_filtered_range_text_account_and_kind(page, data):
    _ids, _cats, (_a1, a2) = data
    page.show_filtered(date_from="2024-11-01", date_to="2024-11-30", kind="expense")
    assert set(concepts(page)) == {MERCADONA.replace("1234", "5678"), "Cine Yelmo"}
    page.show_filtered(date_from="2024-10-01", date_to="2024-10-31", text="luz")
    assert concepts(page) == ["Recibo luz Iberdrola"]
    page.show_filtered(account_id=a2)
    assert concepts(page) == ["Cine Yelmo"]
    page.show_filtered(date_from="2024-11-02")  # sin fecha final: hasta hoy
    assert "Nómina noviembre" not in concepts(page) and len(concepts(page)) == 2
    page.show_filtered(uncategorized=True, date_to="2024-10-31")
    assert page.uncategorized_check.isChecked()
    page.show_filtered()  # sin argumentos: vuelve a mostrarlo todo
    assert len(concepts(page)) == 6 and not page.uncategorized_check.isChecked()


def test_main_window_shows_transactions_with_filters(qtbot, db_path, data):
    from afm.ui.main_window import MainWindow

    win = MainWindow(db_path)
    qtbot.addWidget(win)
    win.sidebar.setCurrentRow(4)
    win.show_transactions(date_from="2024-10-01", date_to="2024-10-31", text="luz")
    assert win.stack.currentIndex() == 0
    assert concepts(win.transactions_page) == ["Recibo luz Iberdrola"]


def test_colors_follow_theme_changes(qtbot, page):
    from PySide6.QtWidgets import QApplication

    from afm.ui.theme import apply_theme
    app = QApplication.instance()
    try:
        for key in ("dark", "sepia", "light"):
            apply_theme(app, key)
            theme = current_theme()
            assert theme.income in page.income_label.styleSheet() or page.income_label.text() == ""
            row = page.model.row_of(1)
            color = page.model.index(row, COL_AMOUNT).data(Qt.ForegroundRole)
            assert color.name().upper() == theme.income.upper()
    finally:
        apply_theme(app, "light")


# ------------------------------------------------------- categorías propuestas por la IA
class FakeProvider:
    name = "fake"

    def complete(self, system, user):  # nunca debería llamarse: suggest_categories va sustituido
        raise AssertionError("sin red")


@pytest.fixture
def ai_rows(page, conn, data):
    """«Cine» y «luz» con categoría propuesta por la IA; el resto, sin tocar."""
    from afm.db.transactions import set_ai_categories

    ids, cats, _ = data
    assert set_ai_categories(conn, {ids["cine"]: cats["Ocio"], ids["luz"]: cats["Suministros"]}) == 2
    page.model.reload_reference()
    page.reload()
    return ids, cats


def enable_ai(monkeypatch, conn):
    from afm.ai import config as ai_config

    monkeypatch.setattr(ai_config, "make_provider", lambda _c: FakeProvider())
    ai_config.set_enabled(conn, True)


def test_ai_row_has_icon_and_tooltip(page, ai_rows):
    ids, _cats = ai_rows
    ai = idx(page, ids["cine"], COL_CATEGORY)
    manual = idx(page, ids["nomina"], COL_CATEGORY)
    assert ai.data() == "Ocio"
    assert not ai.data(Qt.DecorationRole).isNull()
    assert "Categoría sugerida por la IA; pendiente de validar" in ai.data(Qt.ToolTipRole)
    assert "pendiente de validar" not in manual.data(Qt.ToolTipRole)
    # no es el simple punto de color de la categoría
    from afm.ui.icons import color_dot_icon
    dot = color_dot_icon(page.model.category_by_id[ai.data(TX_ROLE).category_id].color)
    assert ai.data(Qt.DecorationRole).pixmap(16, 16).toImage() != dot.pixmap(16, 16).toImage()


def test_ai_icon_follows_theme(page, ai_rows):
    from PySide6.QtWidgets import QApplication

    from afm.ui.theme import apply_theme

    ids, _cats = ai_rows
    ai = idx(page, ids["cine"], COL_CATEGORY)
    app = QApplication.instance()
    try:
        before = ai.data(Qt.DecorationRole).pixmap(16, 16).toImage()
        apply_theme(app, "dark")
        assert ai.data(Qt.DecorationRole).pixmap(16, 16).toImage() != before
    finally:
        apply_theme(app, "light")


def test_pending_review_filter_and_counter(page, conn, ai_rows):
    _ids, _cats = ai_rows
    assert page.pending_review_check.text() == "Pendientes de revisar (2)"
    page.pending_review_check.setChecked(True)
    assert sorted(concepts(page)) == ["Cine Yelmo", "Recibo luz Iberdrola"]
    assert page.current_filter().pending_review
    page.pending_review_check.setChecked(False)
    assert page.model.total == 6
    page.show_filtered(pending_review=True)
    assert page.pending_review_check.isChecked() and page.model.total == 2
    page.show_filtered()
    assert not page.pending_review_check.isChecked() and page.model.total == 6


def test_validate_removes_ai_mark(page, conn, ai_rows):
    ids, cats = ai_rows
    row = page.model.row_of(ids["cine"])
    menu = page.build_context_menu([row])
    assert action(menu, "Validar categoría").isEnabled()
    action(menu, "Validar categoría").trigger()
    tx = get_transaction(conn, ids["cine"])
    assert (tx.category_id, tx.category_source) == (cats["Ocio"], "manual")
    assert idx(page, ids["cine"], COL_CATEGORY).data() == "Ocio"
    assert "pendiente" not in idx(page, ids["cine"], COL_CATEGORY).data(Qt.ToolTipRole)
    assert page.pending_review_check.text() == "Pendientes de revisar (1)"
    # sin filas de la IA seleccionadas, la acción queda desactivada
    assert not action(page.build_context_menu([row]), "Validar categoría").isEnabled()
    assert not action(page.build_context_menu([page.model.row_of(ids["nomina"])]),
                      "Validar categoría").isEnabled()
    # varias filas: se valida solo las de la IA
    rows = [page.model.row_of(ids[k]) for k in ("luz", "nomina")]
    menu = page.build_context_menu(rows)
    action(menu, "Validar categorías de la selección").trigger()
    assert get_transaction(conn, ids["luz"]).category_source == "manual"
    assert get_transaction(conn, ids["nomina"]).category_source == "none"
    assert page.pending_review_check.text() == "Pendientes de revisar (0)"


def test_editing_category_removes_ai_mark(page, conn, ai_rows, monkeypatch):
    ids, cats = ai_rows
    # editor en línea
    assert page.model.setData(idx(page, ids["cine"], COL_CATEGORY), cats["Otros"])
    tx = get_transaction(conn, ids["cine"])
    assert (tx.category_id, tx.category_source) == (cats["Otros"], "manual")
    # «Asignar categoría…»
    monkeypatch.setattr(CategoryDialog, "exec", lambda self: QDialog.Accepted)
    monkeypatch.setattr(CategoryDialog, "category_id", lambda self: cats["Ocio"])
    page.assign_category([page.model.row_of(ids["luz"])])
    assert get_transaction(conn, ids["luz"]).category_source == "manual"
    assert page.pending_review_check.text() == "Pendientes de revisar (0)"


def test_restore_original_category_removes_ai_mark(page, conn, ai_rows):
    ids, _cats = ai_rows
    action(page.build_context_menu([page.model.row_of(ids["cine"])]), "Categoría").trigger()
    tx = get_transaction(conn, ids["cine"])
    assert (tx.category_id, tx.category_source) == (None, "none")
    assert idx(page, ids["cine"], COL_CATEGORY).data() == "Sin categoría"
    assert idx(page, ids["cine"], COL_CATEGORY).data(Qt.DecorationRole) is None


def test_ai_suggest_hidden_and_disabled_without_ai(page, conn, data):
    ids, _cats, _ = data
    assert not page.ai_suggest_button.isVisibleTo(page)
    menu = page.build_context_menu([page.model.row_of(ids["luz"])])
    assert not action(menu, "Sugerir categoría con IA").isEnabled()
    page.suggest_with_ai()  # sin proveedor: error, sin red
    assert "no está configurada" in page.ai_status_label.text()


def test_ai_manual_suggestion_reloads_table(page, qtbot, conn, data, monkeypatch):
    from afm.ai import categorize
    from afm.db.transactions import set_ai_categories

    ids, cats, _ = data
    enable_ai(monkeypatch, conn)
    page.reload()
    assert page.ai_suggest_button.isVisibleTo(page)
    calls = []

    def fake_suggest(c, *, tx_ids=None, import_id=None, provider, batch_size=40):
        calls.append((sorted(tx_ids), provider))
        assigned = set_ai_categories(c, dict.fromkeys(tx_ids, cats["Otros"]))
        return categorize.SuggestResult(len(tx_ids), assigned, 0)

    monkeypatch.setattr(categorize, "suggest_categories", fake_suggest)
    page.uncategorized_check.setChecked(True)  # el filtro actual: los 6 sin categoría
    page.ai_suggest_button.click()
    assert not page.ai_suggest_button.isEnabled()
    assert page.ai_status_label.text() == "Consultando a la IA…"
    qtbot.waitUntil(lambda: page.ai_suggest_button.isEnabled(), timeout=5000)
    assert calls and calls[0][0] == sorted(ids.values())
    assert isinstance(calls[0][1], FakeProvider)
    assert page.ai_status_label.text() == "La IA ha propuesto la categoría de 6 movimiento(s)"
    assert page.pending_review_check.text() == "Pendientes de revisar (6)"
    assert page.model.total == 0  # ya no están «sin categoría»: la tabla se ha recargado
    page.uncategorized_check.setChecked(False)
    assert all(get_transaction(conn, i).category_source == "ai" for i in ids.values())
    assert idx(page, ids["cine"], COL_CATEGORY).data() == "Otros"
    assert not idx(page, ids["cine"], COL_CATEGORY).data(Qt.DecorationRole).isNull()


def test_ai_suggest_from_context_menu_only_selected_uncategorized(page, qtbot, conn, ai_rows,
                                                                  monkeypatch):
    from afm.ai import categorize

    ids, _cats = ai_rows
    enable_ai(monkeypatch, conn)
    seen = []

    def fake_suggest(c, *, tx_ids=None, import_id=None, provider, batch_size=40):
        seen.append(sorted(tx_ids))
        return categorize.SuggestResult(len(tx_ids), 0, len(tx_ids))

    monkeypatch.setattr(categorize, "suggest_categories", fake_suggest)
    rows = [page.model.row_of(ids[k]) for k in ("cine", "nomina", "merca1")]  # cine ya es 'ai'
    menu = page.build_context_menu(rows)
    sug = action(menu, "Sugerir categoría con IA")
    assert sug.isEnabled()
    sug.trigger()
    assert not action(page.build_context_menu(rows), "Sugerir categoría con IA").isEnabled()
    qtbot.waitUntil(lambda: page.ai_suggest_button.isEnabled(), timeout=5000)
    assert seen == [sorted([ids["nomina"], ids["merca1"]])]
    # solo filas con categoría: la acción no está disponible
    assert not action(page.build_context_menu([page.model.row_of(ids["cine"])]),
                      "Sugerir categoría con IA").isEnabled()


def test_ai_suggest_error_is_shown(page, qtbot, conn, data, monkeypatch):
    from afm.ai import categorize
    from afm.ai.providers import AIError

    enable_ai(monkeypatch, conn)

    def failing(c, **kwargs):
        raise AIError("Token rechazado")

    monkeypatch.setattr(categorize, "suggest_categories", failing)
    page.suggest_with_ai()
    qtbot.waitUntil(lambda: page.ai_suggest_button.isEnabled(), timeout=5000)
    assert page.ai_status_label.text() == "Token rechazado"
    assert current_theme().error.lower() in page.ai_status_label.styleSheet().lower()


# ---------------------------------------------------------- subcategorías
def test_filter_by_main_category_includes_subcategories(page, conn, data):
    ids, _cats, _ = data
    main = services.create_category(conn, "Comida")
    sub = services.create_category(conn, "Súper", parent_id=main.id)
    conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?", (sub.id, ids["merca1"]))
    conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?", (main.id, ids["merca2"]))
    page.show_filtered(category_id=main.id)
    assert page.model.rowCount() == 2
    assert page.model.index(page.model.row_of(ids["merca1"]), COL_CATEGORY).data() == "Comida › Súper"
    assert page.model.index(page.model.row_of(ids["merca2"]), COL_CATEGORY).data() == "Comida"
    dot = page.model.index(page.model.row_of(ids["merca1"]), COL_CATEGORY).data(Qt.DecorationRole)
    assert dot is not None
    texts = [page.category_combo.itemText(i) for i in range(page.category_combo.count())]
    assert texts[texts.index("Comida") + 1] == "Comida › Súper"
    assert page.category_combo.toolTip()
    page.show_filtered(category_id=main.id, exact_category=True)
    assert page.model.rowCount() == 1
    page.show_filtered(category_id=sub.id)
    assert page.model.rowCount() == 1
    # elegir a mano otra categoría desactiva el modo exacto
    page.show_filtered(category_id=main.id, exact_category=True)
    page.category_combo.setCurrentIndex(page.category_combo.findData(sub.id))
    page.category_combo.setCurrentIndex(page.category_combo.findData(main.id))
    assert page.model.rowCount() == 2


# ------------------------------------------------------ división en partes
def make_dialog(qtbot, conn, tx_id):
    dlg = SplitDialog(get_transaction(conn, tx_id),
                      services.list_categories(conn, include_archived=True))
    qtbot.addWidget(dlg)
    dlg.show()
    return dlg


def fill_part(dlg, row, amount, category=None, notes=""):
    dlg.amount_edit(row).setText(amount)
    if category:
        dlg.category_combo(row).setCurrentIndex(dlg.category_combo(row).findText(category))
    dlg.notes_edit(row).setText(notes)


def split_merca1(conn, data, *, amounts=(3000, 700)):
    """merca1 (-42,15 €) dividido en Supermercado y Ocio (resto sin repartir: lo que falte)."""
    ids, cats, _ = data
    set_splits(conn, ids["merca1"], [NewSplit(-amounts[0], cats["Supermercado"]),
                                     NewSplit(-amounts[1], cats["Ocio"], "cine")])
    return ids["merca1"]


def test_split_dialog_header_and_remainder_while_typing(qtbot, conn, data):
    ids, _cats, _ = data
    dlg = make_dialog(qtbot, conn, ids["merca1"])
    assert dlg.date_label.text() == format_date("2024-10-20")
    assert dlg.concept_label.text() == MERCADONA
    assert dlg.total_label.text() == "-42,15\u00a0€"
    assert dlg.part_count() == 0
    assert dlg.remainder_text() == "42,15\u00a0€" and dlg.status_text() == ""
    assert dlg.ok_button.isEnabled() and not dlg.remove_button.isEnabled()

    dlg.add_button.click()
    assert dlg.part_count() == 1
    dlg.amount_edit(0).setText("30")
    assert dlg.remainder_cents() == 1215 and dlg.remainder_text() == "12,15\u00a0€"
    dlg.add_button.click()
    dlg.amount_edit(1).setText("12,15")
    assert dlg.remainder_cents() == 0 and dlg.status_text() == "Todo repartido"
    assert dlg.errors() == [] and dlg.ok_button.isEnabled()
    dlg.amount_edit(1).setText("1.000,00")  # se pasa
    assert dlg.remainder_cents() == 4215 - 3000 - 100000
    assert dlg.status_text() == "" and not dlg.ok_button.isEnabled()
    assert dlg.error_label.text() and not dlg.error_label.isHidden()
    dlg.amount_edit(1).setText("5")
    assert dlg.remainder_cents() == 715 and dlg.error_label.isHidden() and dlg.ok_button.isEnabled()
    # el resto es la última fila, fija, y se queda al final al añadir y quitar partes
    assert dlg.table.verticalHeaderItem(dlg.part_count()).text() == "Resto"
    dlg.remove_part(0)
    assert dlg.part_count() == 1 and dlg.remainder_cents() == 3715
    assert dlg.table.verticalHeaderItem(1).text() == "Resto"


def test_split_dialog_validation_disables_accept(qtbot, conn, data):
    ids, *_ = data
    dlg = make_dialog(qtbot, conn, ids["merca1"])
    dlg.add_part("0")
    assert not dlg.ok_button.isEnabled() and "0" in dlg.error_label.text()
    assert dlg.parts() == []
    dlg.amount_edit(0).setText("abc")
    assert not dlg.ok_button.isEnabled()
    dlg.amount_edit(0).setText("-5")  # se escribe en positivo
    assert not dlg.ok_button.isEnabled()
    dlg.amount_edit(0).setText("")
    assert not dlg.ok_button.isEnabled()
    dlg.amount_edit(0).setText("43")  # más que el movimiento
    assert not dlg.ok_button.isEnabled() and dlg.remainder_cents() == -85
    assert current_theme().error.lower() in dlg.error_label.styleSheet().lower()
    dlg.accept()  # con errores no se cierra
    assert dlg.result() != QDialog.Accepted
    dlg.amount_edit(0).setText("42,15")
    assert dlg.ok_button.isEnabled() and dlg.remainder_cents() == 0
    dlg.accept()
    assert dlg.result() == QDialog.Accepted


def test_split_dialog_parts_take_the_sign_of_the_transaction(qtbot, conn, data):
    ids, cats, _ = data
    dlg = make_dialog(qtbot, conn, ids["merca1"])  # gasto
    dlg.add_part()
    dlg.add_part()
    fill_part(dlg, 0, "30", "Supermercado")
    fill_part(dlg, 1, "7,5", None, " cine ")
    assert [(p.amount_cents, p.category_id, p.notes) for p in dlg.parts()] == [
        (-3000, cats["Supermercado"], None), (-750, None, "cine")]
    income = make_dialog(qtbot, conn, ids["nomina"])  # ingreso
    income.add_part("1.000,50", cats["Supermercado"])
    assert [p.amount_cents for p in income.parts()] == [100050]
    assert income.remainder_cents() == 185000 - 100050


def test_split_dialog_saves_parts_and_remainder_category(page, qtbot, conn, data, monkeypatch):
    ids, cats, _ = data
    tx_id = ids["merca1"]

    def fake_exec(self):
        self.add_part("30", cats["Supermercado"], "compra")
        self.add_part("5")
        i = self.remainder_combo.findText("Ocio")
        self.remainder_combo.setCurrentIndex(i)
        assert self.remainder_cents() == 715
        self.accept()
        return QDialog.Accepted

    monkeypatch.setattr(SplitDialog, "exec", fake_exec)
    page.edit_split(page.model.row_of(tx_id))
    saved = get_splits(conn, tx_id)
    assert [(s.amount_cents, s.category_id, s.notes) for s in saved] == [
        (-3000, cats["Supermercado"], "compra"), (-500, None, None)]
    tx = get_transaction(conn, tx_id)
    assert (tx.category_id, tx.category_source) == (cats["Ocio"], "manual")
    assert tx.amount_cents == -4215  # el movimiento no cambia


def test_split_dialog_keeps_category_source_if_remainder_not_changed(page, conn, data,
                                                                       monkeypatch):
    ids, cats, _ = data
    conn.execute("UPDATE transactions SET category_id = ?, category_source = 'ai' WHERE id = ?",
                 (cats["Supermercado"], ids["merca1"]))

    def fake_exec(self):
        self.add_part("10")
        self.accept()
        return QDialog.Accepted

    monkeypatch.setattr(SplitDialog, "exec", fake_exec)
    page.edit_split(page.model.row_of(ids["merca1"]))
    assert get_transaction(conn, ids["merca1"]).category_source == "ai"
    assert len(get_splits(conn, ids["merca1"])) == 1


def test_split_dialog_cancel_saves_nothing(page, conn, data, monkeypatch):
    ids, *_ = data

    def fake_exec(self):
        self.add_part("10")
        return QDialog.Rejected

    monkeypatch.setattr(SplitDialog, "exec", fake_exec)
    page.edit_split(page.model.row_of(ids["merca1"]))
    assert get_splits(conn, ids["merca1"]) == []


def test_split_dialog_loads_existing_parts_and_clears(qtbot, conn, data):
    _ids, cats, _ = data
    tx_id = split_merca1(conn, data)
    dlg = make_dialog(qtbot, conn, tx_id)
    assert dlg.part_count() == 2
    assert dlg.amount_edit(0).text() == "30,00" and dlg.amount_edit(1).text() == "7,00"
    assert dlg.category_combo(1).currentData() == cats["Ocio"]
    assert dlg.notes_edit(1).text() == "cine"
    assert dlg.remainder_cents() == 515
    assert not dlg.remainder_category_changed()
    dlg.clear_button.click()
    assert dlg.part_count() == 0 and dlg.parts() == [] and not dlg.clear_button.isEnabled()
    assert dlg.remainder_cents() == 4215 and dlg.ok_button.isEnabled()


def test_split_dialog_offers_archived_category_only_if_used(qtbot, conn, data):
    ids, cats, _ = data
    conn.execute("UPDATE categories SET archived = 1 WHERE id = ?", (cats["Ocio"],))
    dlg = make_dialog(qtbot, conn, ids["merca1"])
    dlg.add_part()
    assert dlg.category_combo(0).findText("Ocio") < 0
    tx_id = split_merca1(conn, data)  # una parte usa «Ocio» archivada
    dlg2 = make_dialog(qtbot, conn, tx_id)
    assert dlg2.category_combo(1).currentText() == "Ocio"


def test_split_row_shows_text_icon_and_tooltip(page, conn, data):
    ids, cats, _ = data
    tx_id = split_merca1(conn, data)
    page.model.refresh_rows([tx_id])
    index = idx(page, tx_id, COL_CATEGORY)
    assert index.data() == "Dividido (3)"  # dos partes y el resto
    assert not index.data(Qt.DecorationRole).isNull()
    assert index.data(Qt.ToolTipRole).splitlines() == [
        "Supermercado: 30,00\u00a0€", "Ocio: 7,00\u00a0€", "Resto (Sin categoría): 5,15\u00a0€"]
    assert idx(page, tx_id, COL_AMOUNT).data() == "-42,15\u00a0€"
    assert get_transaction(conn, tx_id).amount_cents == -4215
    # sin resto, el recuento no lo cuenta
    set_splits(conn, tx_id, [NewSplit(-3000, cats["Supermercado"]), NewSplit(-1215, None)])
    page.model.refresh_rows([tx_id])
    assert index.data() == "Dividido (2)"
    assert index.data(Qt.ToolTipRole).splitlines() == [
        "Supermercado: 30,00\u00a0€", "Sin categoría: 12,15\u00a0€"]
    # el resto lleva la categoría del movimiento
    page.model.set_category([tx_id], cats["Ocio"])
    set_splits(conn, tx_id, [NewSplit(-3000, cats["Supermercado"])])
    page.model.refresh_rows([tx_id])
    assert index.data(Qt.ToolTipRole).splitlines()[-1] == "Resto (Ocio): 12,15\u00a0€"
    # una fila sin dividir no cambia
    assert idx(page, ids["luz"], COL_CATEGORY).data() == "Sin categoría"
    assert "Concepto original" in idx(page, ids["luz"], COL_CATEGORY).data(Qt.ToolTipRole)


def test_split_row_text_is_not_muted(page, conn, data):
    tx_id = split_merca1(conn, data)
    page.model.refresh_rows([tx_id])
    assert idx(page, tx_id, COL_CATEGORY).data(Qt.ForegroundRole) is None


def test_editing_category_of_split_row_opens_dialog(page, conn, data, monkeypatch):
    ids, _cats, _ = data
    tx_id = split_merca1(conn, data)
    page.model.refresh_rows([tx_id])
    opened = []

    def fake_exec(self):
        opened.append(self._tx.id)
        self.clear_parts()
        self.accept()
        return QDialog.Accepted

    monkeypatch.setattr(SplitDialog, "exec", fake_exec)
    index = idx(page, tx_id, COL_CATEGORY)
    delegate = page.table.itemDelegateForColumn(COL_CATEGORY)
    assert delegate.createEditor(page.table.viewport(), None, index) is None  # sin combo
    assert opened == [tx_id]
    assert get_splits(conn, tx_id) == []  # la división se quitó al aceptar
    assert index.data() == "Sin categoría"
    # doble clic = `edit`: en una fila sin dividir sigue siendo el combo
    opened.clear()
    page.table.edit(idx(page, ids["luz"], COL_CATEGORY))
    assert opened == []
    page.table.closePersistentEditor(idx(page, ids["luz"], COL_CATEGORY))


def test_double_click_edit_trigger_on_split_row(page, conn, data, monkeypatch):
    tx_id = split_merca1(conn, data)
    page.model.refresh_rows([tx_id])
    opened = []
    monkeypatch.setattr(SplitDialog, "exec", lambda self: opened.append(1) or QDialog.Rejected)
    page.table.edit(idx(page, tx_id, COL_CATEGORY), QAbstractItemView.DoubleClicked, None)
    assert opened == [1]


def test_context_menu_split_entries(page, conn, data, monkeypatch):
    ids, _cats, _ = data
    row = page.model.row_of(ids["merca1"])
    menu = page.build_context_menu([row])
    assert action(menu, "Dividir…").isEnabled()
    assert "Quitar división" not in [a.text() for a in menu.actions()]
    assert "Editar división…" not in [a.text() for a in menu.actions()]
    multi = page.build_context_menu([row, page.model.row_of(ids["luz"])])
    assert not {"Dividir…", "Editar división…", "Quitar división"} & {
        a.text() for a in multi.actions()}

    opened = []
    monkeypatch.setattr(SplitDialog, "exec", lambda self: opened.append(self._tx.id) or
                        QDialog.Rejected)
    action(menu, "Dividir…").trigger()
    assert opened == [ids["merca1"]]

    split_merca1(conn, data)
    page.model.refresh_rows([ids["merca1"]])
    menu = page.build_context_menu([row])
    assert "Dividir…" not in [a.text() for a in menu.actions()]
    action(menu, "Editar división…").trigger()
    assert opened[-1] == ids["merca1"]
    action(menu, "Quitar división").trigger()
    assert get_splits(conn, ids["merca1"]) == []
    assert idx(page, ids["merca1"], COL_CATEGORY).data() == "Sin categoría"


def test_remove_split_refreshes_totals_bar(page, conn, data):
    _ids, cats, _ = data
    tx_id = split_merca1(conn, data)
    page.show_filtered(category_id=cats["Supermercado"])
    assert page.expense_label.text() == "Gastos: -30,00\u00a0€"
    page.remove_split(page.model.row_of(tx_id))
    assert page.model.rowCount() == 1  # la fila sigue hasta recargar
    assert page.expense_label.text() == "Gastos: 0,00\u00a0€"


def test_assign_category_on_split_changes_only_remainder_and_says_so(page, conn, data,
                                                                      monkeypatch):
    ids, cats, _ = data
    tx_id = split_merca1(conn, data)
    page.model.refresh_rows([tx_id])
    rows = [page.model.row_of(tx_id)]

    def fake_category(self):
        self.combo.setCurrentIndex(self.combo.findText("Suministros"))
        self.accept()
        return QDialog.Accepted

    monkeypatch.setattr(CategoryDialog, "exec", fake_category)
    asked = []

    def fake_confirm(parent, title, text):
        asked.append(text)
        return len(asked) > 1

    monkeypatch.setattr(messages, "confirm", fake_confirm)
    page.assign_category(rows)
    assert "resto" in asked[0] and "1 movimiento" in asked[0]
    assert get_transaction(conn, tx_id).category_id is None  # no confirmó
    page.assign_category(rows)
    tx = get_transaction(conn, tx_id)
    assert (tx.category_id, tx.category_source) == (cats["Suministros"], "manual")
    assert [s.category_id for s in tx.splits] == [cats["Supermercado"], cats["Ocio"]]
    # sin movimientos divididos no se pregunta
    asked.clear()
    page.assign_category([page.model.row_of(ids["luz"])])
    assert asked == []
    assert get_transaction(conn, ids["luz"]).category_id == cats["Suministros"]


def test_filter_by_part_category_shows_row_and_sums_only_that_part(page, conn, data):
    _ids, cats, _ = data
    tx_id = split_merca1(conn, data)
    page.show_filtered(category_id=cats["Supermercado"])
    assert [t.id for t in page.model.rows] == [tx_id]
    assert page.model.index(0, COL_CATEGORY).data() == "Dividido (3)"
    assert page.model.index(0, COL_AMOUNT).data() == "-42,15\u00a0€"  # la fila, entera
    assert page.model.totals.count == 1
    assert page.model.totals.expense_cents == -3000 and page.model.totals.income_cents == 0
    assert page.expense_label.text() == "Gastos: -30,00\u00a0€"
    assert page.balance_label.text() == "Balance: -30,00\u00a0€"
    assert page.count_label.text() == "1 movimiento(s)"
    page.show_filtered(category_id=cats["Ocio"])
    assert page.model.totals.expense_cents == -700
    page.show_filtered(uncategorized=True)  # el resto no tiene categoría
    assert tx_id in [t.id for t in page.model.rows]
    assert transaction_totals(conn, TransactionFilter(category_id=cats["Suministros"])).count == 0


def test_split_edit_refreshes_row_and_totals_bar(page, conn, data, monkeypatch):
    ids, cats, _ = data
    tx_id = ids["merca1"]
    page.show_filtered(category_id=cats["Supermercado"])
    assert page.model.rowCount() == 0
    page.show_filtered(date_from="2024-10-01", date_to="2024-10-31")
    before = page.expense_label.text()

    def fake_exec(self):
        self.add_part("20", cats["Supermercado"])
        self.accept()
        return QDialog.Accepted

    monkeypatch.setattr(SplitDialog, "exec", fake_exec)
    page.edit_split(page.model.row_of(tx_id))
    assert idx(page, tx_id, COL_CATEGORY).data() == "Dividido (2)"
    assert page.expense_label.text() == before  # sin filtro de categoría: el movimiento entero
    page.category_combo.setCurrentIndex(page.category_combo.findData(cats["Supermercado"]))
    assert page.expense_label.text() == "Gastos: -20,00\u00a0€"


# ------------------------------------------------------------- transferencias
@pytest.fixture
def tr_rows(conn, data, page):
    """Un traspaso exacto (Corriente → Ahorro), un pago con comisión y un movimiento suelto."""
    _ids, _cats, (a1, a2) = data
    imp = {a: conn.execute("SELECT id FROM imports WHERE account_id = ?", (a,)).fetchone()[0]
           for a in (a1, a2)}
    n = 100

    def add(acc, d, cents, concept):
        nonlocal n
        n += 1
        return insert_transaction(conn, NewTransaction(
            acc, imp[acc], d, cents, concept, "{}", f"t{n}"))

    rows = {
        "out": add(a1, "2024-11-10", -50000, "Traspaso a ahorro"),
        "in": add(a2, "2024-11-10", 50000, "Traspaso desde corriente"),
        "pay": add(a1, "2024-11-12", -20000, "Pago tarjeta"),
        "fee": add(a2, "2024-11-13", 19950, "Abono con comisión"),
        "zero": add(a1, "2024-11-14", 0, "Aviso sin importe"),
    }
    page.reload()
    return rows


def actions_of(page, tx_id):
    menu = page.build_context_menu([page.model.row_of(tx_id)])
    return {a.text(): a for a in menu.actions() if a.text()}


def test_linked_row_shows_icon_and_notice_in_account_column(page, conn, tr_rows):
    link_transfer(conn, tr_rows["out"], tr_rows["in"])
    page.reload()
    out = idx(page, tr_rows["out"], COL_ACCOUNT)
    assert not out.data(Qt.DecorationRole).isNull()
    assert out.data(Qt.ToolTipRole).splitlines() == [
        f"Transferencia con «Ahorro» · {format_date('2024-11-10')} · {format_money(50000)}",
        "Traspaso desde corriente"]
    back = idx(page, tr_rows["in"], COL_ACCOUNT)
    assert back.data(Qt.ToolTipRole).splitlines() == [
        f"Transferencia con «Corriente» · {format_date('2024-11-10')} · {format_money(-50000)}",
        "Traspaso a ahorro"]
    # sin vínculo: ni icono ni aviso
    free = idx(page, tr_rows["pay"], COL_ACCOUNT)
    assert free.data(Qt.DecorationRole) is None
    assert "Transferencia" not in free.data(Qt.ToolTipRole)
    assert idx(page, tr_rows["out"], COL_CONCEPT).data(Qt.DecorationRole) is None


def test_context_menu_changes_with_transfer_state(page, conn, tr_rows, data):
    acts = actions_of(page, tr_rows["out"])
    assert acts["Vincular con otro movimiento…"].isEnabled()
    assert "Ir al movimiento vinculado" not in acts and "Desvincular transferencia" not in acts
    assert acts["Dividir…"].isEnabled()

    link_transfer(conn, tr_rows["out"], tr_rows["in"])
    page.reload()
    acts = actions_of(page, tr_rows["out"])
    assert "Vincular con otro movimiento…" not in acts
    assert acts["Ir al movimiento vinculado"].isEnabled()
    assert acts["Desvincular transferencia"].isEnabled()
    assert not acts["Dividir…"].isEnabled()
    assert acts["Dividir…"].toolTip() == "Desvincula la transferencia para poder dividirlo"

    zero = actions_of(page, tr_rows["zero"])["Vincular con otro movimiento…"]
    assert not zero.isEnabled() and "importe cero" in zero.toolTip()

    ids = data[0]
    split_merca1(conn, data)
    page.reload()
    split_link = actions_of(page, ids["merca1"])["Vincular con otro movimiento…"]
    assert not split_link.isEnabled() and "dividido" in split_link.toolTip()
    # varias filas: no hay entradas de transferencia
    menu = page.build_context_menu([0, 1])
    assert not any("transferencia" in a.text().lower() or "vincul" in a.text().lower()
                   for a in menu.actions())


def test_link_dialog_lists_candidates_and_marks_exact(qtbot, page, tr_rows, data):
    _ids, _cats, accounts = data
    tx = get_transaction_for(page, tr_rows["out"])
    dlg = TransferLinkDialog(tx, page._db_path, page, accounts={accounts[0]: "Corriente",
                                                                accounts[1]: "Ahorro"})
    qtbot.addWidget(dlg)
    assert dlg.days_spin.value() == 7 and not dlg.no_limit_check.isChecked()
    assert dlg.concept_label.text() == "Traspaso a ahorro"
    assert dlg.account_label.text() == "Corriente"
    assert dlg.amount_label.text() == format_money(-50000)
    # exacto primero (negrita), luego el del pago con comisión (+3 días)
    assert dlg.table.rowCount() == 2
    assert dlg.table.item(0, dlg.COL_CONCEPT).text() == "Traspaso desde corriente"
    assert dlg.table.item(0, dlg.COL_CONCEPT).font().bold()
    assert not dlg.table.item(0, dlg.COL_DIFF).icon().isNull()
    assert dlg.table.item(1, dlg.COL_CONCEPT).text() == "Abono con comisión"
    assert not dlg.table.item(1, dlg.COL_CONCEPT).font().bold()
    assert dlg.table.item(1, dlg.COL_DIFF).text() == format_money(30050)
    assert not dlg.ok_button.isEnabled()
    dlg.table.selectRow(0)
    assert dlg.ok_button.isEnabled()


def get_transaction_for(page, tx_id):
    return page.model.transaction_at(page.model.row_of(tx_id))


def test_link_dialog_filters_days_unlimited_and_text(qtbot, page, tr_rows, data):
    tx = get_transaction_for(page, tr_rows["pay"])  # -200,00 € el 12/11
    dlg = TransferLinkDialog(tx, page._db_path, page)
    qtbot.addWidget(dlg)
    dlg.show()

    def names():
        return [dlg.table.item(r, dlg.COL_CONCEPT).text() for r in range(dlg.table.rowCount())]

    assert names()[0] == "Abono con comisión"
    dlg.days_spin.setValue(0)
    assert "Abono con comisión" not in names()
    dlg.no_limit_check.setChecked(True)
    assert not dlg.days_spin.isEnabled() and dlg.days() is None
    assert names() == ["Abono con comisión", "Traspaso desde corriente"]
    dlg.search_edit.setText("comisión")  # con espera
    assert len(names()) == 2  # todavía no se ha recalculado
    qtbot.waitUntil(lambda: names() == ["Abono con comisión"], timeout=2000)
    dlg.search_edit.setText("zzz")
    qtbot.waitUntil(lambda: dlg.table.rowCount() == 0, timeout=2000)
    assert dlg.empty_label.isVisible() and not dlg.ok_button.isEnabled()


def test_link_from_dialog_with_exact_amount(page, conn, tr_rows, monkeypatch):
    def fake_exec(self):
        assert self.table.rowCount() == 2
        self.table.selectRow(0)
        self.accept()
        return self.result()

    asked = []
    monkeypatch.setattr(messages, "confirm", lambda p, t, text: asked.append(text) or True)
    monkeypatch.setattr(TransferLinkDialog, "exec", fake_exec)
    page.link_transfer(page.model.row_of(tr_rows["out"]))
    assert not asked  # importe exacto: sin confirmación
    ref = get_transfer(conn, tr_rows["out"])
    assert ref is not None and ref.other_id == tr_rows["in"]
    # las dos filas y la barra de totales se refrescan
    assert page.model.transaction_at(page.model.row_of(tr_rows["in"])).transfer is not None
    assert idx(page, tr_rows["out"], COL_ACCOUNT).data(Qt.DecorationRole) is not None
    assert page.transfer_status_label.text() == "Se ha(n) vinculado 1 transferencia(s)"


def test_link_from_dialog_with_different_amount_asks_and_can_refuse(page, conn, tr_rows,
                                                                    monkeypatch):
    def fake_exec(self):
        self.table.selectRow(0)
        assert self.selected_candidate().amount_diff_cents == 50
        self.accept()
        return self.result()

    answers = iter([False, True])
    asked = []
    monkeypatch.setattr(messages, "confirm",
                        lambda p, t, text: asked.append(text) or next(answers))
    monkeypatch.setattr(TransferLinkDialog, "exec", fake_exec)
    row = page.model.row_of(tr_rows["pay"])
    page.link_transfer(row)  # rechaza la confirmación: el diálogo no se acepta
    assert asked == [
        f"Los importes no coinciden (diferencia {format_money(50)}). ¿Vincular de todas formas?"]
    assert get_transfer(conn, tr_rows["pay"]) is None

    def fake_exec_twice(self):
        self.table.selectRow(0)
        self.accept()  # rechazada
        self.accept()  # aceptada
        return self.result()

    monkeypatch.setattr(TransferLinkDialog, "exec", fake_exec_twice)
    answers = iter([False, True])
    page.link_transfer(row)
    assert len(asked) == 3
    assert get_transfer(conn, tr_rows["pay"]).other_id == tr_rows["fee"]


def test_link_from_dialog_cancel_links_nothing(page, conn, tr_rows, monkeypatch):
    monkeypatch.setattr(TransferLinkDialog, "exec", lambda self: QDialog.Rejected)
    page.link_transfer(page.model.row_of(tr_rows["out"]))
    assert get_transfer(conn, tr_rows["out"]) is None


def test_link_failure_is_reported_by_the_model(page, conn, tr_rows, monkeypatch):
    shown = []
    monkeypatch.setattr(messages, "warn", lambda p, t, text: shown.append(text))
    assert not page.model.link_transfer(tr_rows["out"], tr_rows["pay"])  # los dos negativos
    assert shown and get_transfer(conn, tr_rows["out"]) is None


def test_unlink_refreshes_both_rows_and_keeps_categories(page, conn, tr_rows):
    link_transfer(conn, tr_rows["out"], tr_rows["in"])
    page.reload()
    assert idx(page, tr_rows["in"], COL_ACCOUNT).data(Qt.DecorationRole) is not None
    changed = []
    page.model.dataChanged.connect(lambda tl, br: changed.append((tl.row(), br.row())))
    totals = []
    page.model.totals_changed.connect(lambda: totals.append(1))
    acts = actions_of(page, tr_rows["out"])
    acts["Desvincular transferencia"].trigger()
    assert get_transfer(conn, tr_rows["out"]) is None
    for key in ("out", "in"):
        assert idx(page, tr_rows[key], COL_ACCOUNT).data(Qt.DecorationRole) is None
        assert page.model.row_of(tr_rows[key]) in {r for r, _ in changed}
    assert totals
    assert "desvinculada" in page.transfer_status_label.text()
    assert "Vincular con otro movimiento…" in actions_of(page, tr_rows["out"])


def test_goto_linked_selects_row_already_loaded(page, conn, tr_rows):
    link_transfer(conn, tr_rows["out"], tr_rows["in"])
    page.reload()
    page.table.selectRow(page.model.row_of(tr_rows["out"]))
    actions_of(page, tr_rows["out"])["Ir al movimiento vinculado"].trigger()
    assert page.selected_rows() == [page.model.row_of(tr_rows["in"])]
    assert page.period_combo.currentData() == "all"  # no se ha tocado el filtro


def test_goto_linked_changes_filter_when_not_loaded(page, conn, tr_rows, data):
    _ids, _cats, (_a1, a2) = data
    link_transfer(conn, tr_rows["out"], tr_rows["in"])
    choose(page.account_combo, "Corriente")  # el otro lado es de Ahorro: no está cargado
    page.hide_transfers_check.setChecked(False)
    assert page.model.row_of(tr_rows["in"]) is None
    page.table.selectRow(page.model.row_of(tr_rows["out"]))
    actions_of(page, tr_rows["out"])["Ir al movimiento vinculado"].trigger()
    assert page.account_combo.currentData() == a2
    assert page.period_combo.currentData() == "range"
    assert page.from_edit.date().toString("yyyy-MM-dd") == "2024-11-10"
    assert page.to_edit.date().toString("yyyy-MM-dd") == "2024-11-10"
    row = page.model.row_of(tr_rows["in"])
    assert row is not None and page.selected_rows() == [row]


def make_suggestions_dialog(qtbot, conn, data, **kw):
    _ids, _cats, accounts = data
    dlg = TransferSuggestionsDialog(
        find_transfer_pairs(conn), accounts={accounts[0]: "Corriente", accounts[1]: "Ahorro"})
    qtbot.addWidget(dlg)
    return dlg


def add_ambiguous(conn, data):
    """Dos entradas posibles para una misma salida del mismo día."""
    _ids, _cats, (a1, a2) = data
    imp = {a: conn.execute("SELECT id FROM imports WHERE account_id = ?", (a,)).fetchone()[0]
           for a in (a1, a2)}
    out = insert_transaction(conn, NewTransaction(a1, imp[a1], "2024-11-08", -7000, "Bizum",
                                                  "{}", "amb1"))
    in1 = insert_transaction(conn, NewTransaction(a2, imp[a2], "2024-11-08", 7000, "Ingreso A",
                                                  "{}", "amb2"))
    in2 = insert_transaction(conn, NewTransaction(a2, imp[a2], "2024-11-08", 7000, "Ingreso B",
                                                  "{}", "amb3"))
    return out, in1, in2


def test_suggestions_dialog_checks_only_unique(qtbot, conn, tr_rows, data):
    add_ambiguous(conn, data)
    dlg = make_suggestions_dialog(qtbot, conn, data)
    assert dlg.table.rowCount() == 3
    state = {(dlg.table.item(r, dlg.COL_OUT_CONCEPT).text(),
              dlg.table.item(r, dlg.COL_IN_CONCEPT).text()):
             dlg.table.item(r, dlg.COL_CHECK).checkState() == Qt.Checked
             for r in range(3)}
    assert state == {("Traspaso a ahorro", "Traspaso desde corriente"): True,
                     ("Bizum", "Ingreso A"): False, ("Bizum", "Ingreso B"): False}
    amb = next(r for r in range(3) if dlg.table.item(r, dlg.COL_IN_CONCEPT).text() == "Ingreso A")
    assert dlg.table.item(amb, dlg.COL_DATE).toolTip() == \
        "Hay varias parejas posibles para este movimiento"
    assert not dlg.table.item(amb, dlg.COL_DATE).icon().isNull()
    first = next(r for r in range(3)
                 if dlg.table.item(r, dlg.COL_IN_CONCEPT).text() == "Traspaso desde corriente")
    assert dlg.table.item(first, dlg.COL_AMOUNT).text() == format_money(50000)
    assert dlg.table.item(first, dlg.COL_DATE).text() == format_date("2024-11-10")
    assert dlg.table.item(first, dlg.COL_OUT_ACCOUNT).text() == "Corriente"
    assert dlg.table.item(first, dlg.COL_IN_ACCOUNT).text() == "Ahorro"
    assert dlg.selected_pairs() == [(tr_rows["out"], tr_rows["in"])]
    assert dlg.ok_button.isEnabled() and not dlg.error_label.isVisible()


def test_suggestions_dialog_blocks_two_checked_sharing_a_movement(qtbot, conn, tr_rows, data):
    add_ambiguous(conn, data)
    dlg = make_suggestions_dialog(qtbot, conn, data)
    dlg.show()
    dlg.check_all_button.click()
    assert len(dlg.selected_pairs()) == 3 and dlg.has_conflict()
    assert not dlg.ok_button.isEnabled()
    assert dlg.error_label.isVisible() and "comparten un movimiento" in dlg.error_label.text()
    assert dlg.error_label.styleSheet()  # color de error del tema
    # una de las dos ambiguas desmarcada: ya se puede vincular
    bizum_b = next(r for r in range(3)
                   if dlg.table.item(r, dlg.COL_IN_CONCEPT).text() == "Ingreso B")
    dlg.table.item(bizum_b, dlg.COL_CHECK).setCheckState(Qt.Unchecked)
    assert not dlg.has_conflict() and dlg.ok_button.isEnabled()
    assert not dlg.error_label.isVisible()
    dlg.uncheck_all_button.click()
    assert dlg.selected_pairs() == [] and not dlg.ok_button.isEnabled()


def test_suggestions_dialog_without_pairs(qtbot, conn, data):
    dlg = make_suggestions_dialog(qtbot, conn, data)
    dlg.show()
    assert dlg.empty_label.isVisible() and not dlg.table.isVisible()
    assert dlg.empty_label.text() == \
        "No se han encontrado transferencias entre cuentas del mismo día"
    assert not dlg.ok_button.isEnabled()


def test_find_transfers_button_links_the_checked(page, conn, tr_rows, data, monkeypatch):
    add_ambiguous(conn, data)
    seen = []

    def fake_exec(self):
        seen.append(self.table.rowCount())
        return QDialog.Accepted

    monkeypatch.setattr(TransferSuggestionsDialog, "exec", fake_exec)
    page.find_transfers_button.click()
    assert seen == [3]
    assert get_transfer(conn, tr_rows["out"]).other_id == tr_rows["in"]
    assert page.transfer_status_label.text() == "Se ha(n) vinculado 1 transferencia(s)"
    assert page.transfer_status_label.isVisible()
    assert idx(page, tr_rows["in"], COL_ACCOUNT).data(Qt.DecorationRole) is not None
    # las ambiguas no se marcaron: siguen sin vincular
    assert conn.execute("SELECT COUNT(*) FROM transfer_links").fetchone()[0] == 1


def test_find_transfers_uses_the_period_of_the_filter(page, conn, tr_rows, monkeypatch):
    seen = []
    monkeypatch.setattr(TransferSuggestionsDialog, "exec",
                        lambda self: seen.append(self.table.rowCount()) or QDialog.Rejected)
    choose(page.period_combo, "Mes anterior")  # octubre: no hay parejas
    page.find_transfers_button.click()
    choose(page.period_combo, "Este mes")
    page.find_transfers_button.click()
    assert seen == [0, 1]
    assert conn.execute("SELECT COUNT(*) FROM transfer_links").fetchone()[0] == 0


def test_hide_transfers_filter_changes_table_and_totals(page, conn, tr_rows):
    link_transfer(conn, tr_rows["out"], tr_rows["in"])
    page.reload()
    assert not page.current_filter().hide_transfers
    before = page.model.rowCount()
    count_before = page.count_label.text()
    assert page.model.row_of(tr_rows["out"]) is not None
    page.hide_transfers_check.setChecked(True)
    assert page.current_filter().hide_transfers
    assert page.model.rowCount() == before - 2
    assert page.model.row_of(tr_rows["out"]) is None and page.model.row_of(tr_rows["in"]) is None
    assert page.count_label.text() != count_before
    assert page.model.totals == transaction_totals(
        conn, TransactionFilter(hide_transfers=True))
    page.hide_transfers_check.setChecked(False)
    assert page.model.rowCount() == before


def test_show_filtered_clears_hide_transfers(page):
    page.hide_transfers_check.setChecked(True)
    page.show_filtered(uncategorized=True)
    assert not page.hide_transfers_check.isChecked()
    assert not page.current_filter().hide_transfers


def test_toolbar_texts(page):
    assert page.find_transfers_button.text() == "Buscar transferencias…"
    assert not page.find_transfers_button.icon().isNull()
    assert page.hide_transfers_check.text() == "Ocultar transferencias entre cuentas"
