"""Gastos fijos: datos (`afm.db.fixed`), categorías y cálculos (`afm.analytics.fixed`)."""
import sqlite3
from dataclasses import replace
from datetime import date

import pytest

from afm.analytics import fixed as afixed
from afm.analytics.fixed import (
    MATCH_DAYS,
    MATCH_MIN_CENTS,
    PAGADO,
    PENDIENTE,
    VENCIDO,
    find_candidates,
    occurrences,
    suggest_links,
)
from afm.db import fixed, services, taxonomy
from afm.db.connection import connect
from afm.db.migrations import APPLICATION_ID, LATEST_VERSION, MIGRATIONS
from afm.db.models import NewTransaction
from afm.db.splits import NewSplit, set_splits
from afm.db.transactions import (
    delete_transaction,
    get_transaction,
    insert_transaction,
    update_transaction,
)

ALL = list(range(1, 13))


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "afm.sqlite")
    yield c
    c.close()


@pytest.fixture
def acc(conn):
    return services.create_account(conn, "Cuenta")


@pytest.fixture
def imp(conn, acc):
    return services.create_import(conn, account_id=acc.id, filename="a.csv", file_sha256="x")


@pytest.fixture
def add(conn, acc, imp):
    """Crea un movimiento y devuelve su id."""
    counter = iter(range(1, 10_000))

    def _add(date_: str, cents: int, concept: str = "RECIBO", *, account_id: int | None = None,
             category_id: int | None = None) -> int:
        tx_id = insert_transaction(conn, NewTransaction(
            account_id or acc.id, imp.id, date_, cents, concept, "{}", f"k{next(counter)}"))
        assert tx_id is not None
        if category_id is not None:
            update_transaction(conn, tx_id, category_id=category_id)
        return tx_id

    return _add


def _cat(conn, name, parent_id=None):
    return services.create_category(conn, name, parent_id=parent_id)


def _seguro(conn, **kw):
    kw = {"category_id": None, "day": 10, "months": [3], **kw}
    return fixed.create_fixed_item(conn, kw.pop("concept", "Seguro coche"),
                                   kw.pop("amount_cents", -45000), kw.pop("months"), **kw)


# ------------------------------------------------------------ CRUD y validación
def test_create_get_list_update_delete(conn, acc):
    cat = _cat(conn, "Seguros")
    item = fixed.create_fixed_item(
        conn, "  Seguro coche ", -45000, [3], category_id=cat.id, account_id=acc.id, day=10,
        match_text=" mapfre ", start_month="2026-03", end_month="2030-03", notes=" póliza 1 ")
    assert (item.concept, item.amount_cents, item.category_id, item.account_id, item.months,
            item.day, item.match_text, item.start_month, item.end_month, item.active,
            item.notes) == ("Seguro coche", -45000, cat.id, acc.id, 0b100, 10, "mapfre",
                            "2026-03", "2030-03", True, "póliza 1")
    assert item.created_at and item.month_list == [3]
    assert fixed.get_fixed_item(conn, item.id) == item
    assert fixed.get_fixed_item(conn, 999) is None

    changed = fixed.update_fixed_item(conn, replace(
        item, concept="Seguro", amount_cents=46000, match_text="", active=False))
    assert (changed.concept, changed.amount_cents, changed.match_text, changed.active) == (
        "Seguro", 46000, None, False)
    assert fixed.list_fixed_items(conn) == []
    assert [i.id for i in fixed.list_fixed_items(conn, include_inactive=True)] == [item.id]

    fixed.delete_fixed_item(conn, item.id)
    assert fixed.get_fixed_item(conn, item.id) is None


def test_list_is_sorted_and_income_allowed(conn):
    _seguro(conn, concept="b seguro")
    nomina = _seguro(conn, concept="A paga extra", amount_cents=120000, months=[6, 12])
    assert nomina.amount_cents > 0
    assert [i.concept for i in fixed.list_fixed_items(conn)] == ["A paga extra", "b seguro"]


def test_create_accepts_mask_or_list(conn):
    assert _seguro(conn, months=0b101).month_list == [1, 3]
    assert _seguro(conn, months=(12, 1)).months == 0b1000_0000_0001


@pytest.mark.parametrize(("kw", "msg"), [
    ({"concept": "   "}, "concepto"),
    ({"amount_cents": 0}, "importe"),
    ({"amount_cents": 12.5}, "entero"),
    ({"amount_cents": True}, "entero"),
    ({"amount_cents": "100"}, "entero"),
    ({"months": 0}, "al menos un mes"),
    ({"months": []}, "al menos un mes"),
    ({"months": 4096}, "meses"),
    ({"months": [13]}, "Mes inválido"),
    ({"months": [0]}, "Mes inválido"),
    ({"day": 0}, "día"),
    ({"day": 32}, "día"),
    ({"start_month": "2026-3"}, "AAAA-MM"),
    ({"end_month": "2026-13"}, "AAAA-MM"),
    ({"start_month": "2026-05", "end_month": "2026-04"}, "anterior"),
    ({"category_id": 999}, "categoría"),
    ({"account_id": 999}, "cuenta"),
])
def test_validation(conn, kw, msg):
    with pytest.raises(ValueError, match=msg):
        _seguro(conn, **kw)
    assert fixed.list_fixed_items(conn, include_inactive=True) == []


def test_update_validates_and_unknown_id(conn):
    item = _seguro(conn)
    bad = replace(item, amount_cents=0)
    with pytest.raises(ValueError, match="importe"):
        fixed.update_fixed_item(conn, bad)
    with pytest.raises(ValueError, match="no existe"):
        fixed.update_fixed_item(conn, replace(item, id=999))
    assert fixed.get_fixed_item(conn, item.id) == item


def test_same_start_and_end_is_valid_one_off(conn):
    item = _seguro(conn, start_month="2026-03", end_month="2026-03")
    assert item.start_month == item.end_month == "2026-03"


def test_db_check_constraints(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO fixed_items (concept, amount_cents, months) VALUES ('x', 0, 1)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO fixed_items (concept, amount_cents, months) VALUES ('x', 1, 0)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO fixed_items (concept, amount_cents, months) VALUES ('x', 1, 4096)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO fixed_items (concept, amount_cents, months, day) "
                     "VALUES ('x', 1, 1, 32)")


# ------------------------------------------------------------------ máscaras
def test_masks():
    assert fixed.months_to_mask([]) == 0
    assert fixed.months_to_mask([1]) == 1
    assert fixed.months_to_mask([12]) == 2048
    assert fixed.months_to_mask(ALL) == 4095 == fixed.ALL_MONTHS_MASK
    assert fixed.months_to_mask([4, 1, 7, 10, 1]) == 0b10_0100_1001  # sin duplicar el 1
    assert fixed.mask_to_months(fixed.months_to_mask([4, 1, 7, 10])) == [1, 4, 7, 10]
    assert fixed.mask_to_months(0) == []
    assert fixed.mask_to_months(4095) == ALL
    for m in ALL:
        assert fixed.mask_to_months(fixed.months_to_mask([m])) == [m]
    with pytest.raises(ValueError, match="Mes inválido"):
        fixed.months_to_mask([True])


def test_annual_cents(conn):
    assert fixed.annual_cents(_seguro(conn, months=[3])) == -45000
    assert fixed.annual_cents(_seguro(conn, months=[1, 4, 7, 10], amount_cents=-1000)) == -4000
    assert fixed.annual_cents(_seguro(conn, months=ALL, amount_cents=250)) == 3000


# ------------------------------------------------------ fechas esperadas
def _occ(conn, desde, hasta, hoy="2026-01-01"):
    return occurrences(conn, desde, hasta, hoy=hoy)


def test_expected_day_31_in_february_and_leap_year(conn):
    _seguro(conn, day=31, months=[2, 4, 12])
    got = {o.period: (o.expected_date, o.approximate) for o in _occ(conn, "2026-01", "2028-03")
           if o.period[5:] == "02" or o.period == "2026-04"}
    assert got == {"2026-02": ("2026-02-28", False), "2026-04": ("2026-04-30", False),
                   "2027-02": ("2027-02-28", False), "2028-02": ("2028-02-29", False)}


def test_expected_without_day_is_15_and_approximate(conn):
    _seguro(conn, day=None, months=[5])
    (o,) = _occ(conn, "2026-01", "2026-12")
    assert (o.period, o.expected_date, o.approximate) == ("2026-05", "2026-05-15", True)
    assert o.amount_cents == -45000 and o.transaction is None


def test_occurrences_respect_months_range_active_and_ordering(conn):
    _seguro(conn, concept="Trimestral", months=[1, 4, 7, 10], day=5, amount_cents=-1000)
    _seguro(conn, concept="Anual", months=[4], day=1)
    off = _seguro(conn, concept="Apagado", months=ALL)
    fixed.update_fixed_item(conn, replace(off, active=False))
    got = [(o.period, o.item.concept) for o in _occ(conn, "2026-03", "2026-10")]
    assert got == [("2026-04", "Anual"), ("2026-04", "Trimestral"), ("2026-07", "Trimestral"),
                   ("2026-10", "Trimestral")]
    assert _occ(conn, "2026-10", "2026-03") == []  # rango invertido
    assert [o.period for o in occurrences(conn, date(2026, 3, 20), date(2026, 4, 2),
                                          hoy=date(2026, 1, 1))] == ["2026-04", "2026-04"]
    with pytest.raises(ValueError, match="AAAA-MM"):
        _occ(conn, "2026/03", "2026-04")


def test_one_off_start_and_end(conn):
    _seguro(conn, concept="Único", months=ALL, start_month="2026-06", end_month="2026-06")
    _seguro(conn, concept="Desde", months=ALL, start_month="2026-11")
    _seguro(conn, concept="Hasta", months=ALL, end_month="2026-02")
    by = {}
    for o in _occ(conn, "2026-01", "2027-02"):
        by.setdefault(o.item.concept, []).append(o.period)
    assert by["Único"] == ["2026-06"]
    assert by["Desde"] == ["2026-11", "2026-12", "2027-01", "2027-02"]
    assert by["Hasta"] == ["2026-01", "2026-02"]


# ------------------------------------------------------------------ estados
def test_statuses(conn, add):
    item = _seguro(conn, day=10, months=ALL, amount_cents=-1000)
    tx = add("2026-02-11", -1100, "RECIBO")
    fixed.link_occurrence(conn, item.id, "2026-02", tx)
    fixed.skip_occurrence(conn, item.id, "2026-03")
    # ventana de abril: del 31 de marzo al 20 de abril; la de mayo, del 30 de abril al 20 de mayo
    got = {o.period: o for o in _occ(conn, "2026-01", "2026-06", hoy="2026-04-20")}
    assert [got[p].status for p in ("2026-01", "2026-02", "2026-03", "2026-04", "2026-05")] == [
        VENCIDO, PAGADO, "omitido", PENDIENTE, PENDIENTE]
    assert afixed.occurrences(conn, "2026-04", "2026-04", hoy="2026-04-21")[0].status == VENCIDO
    paid = got["2026-02"]
    assert paid.transaction.id == tx and paid.amount_cents == -1100  # el real
    assert got["2026-03"].amount_cents == -1000 and got["2026-03"].transaction is None
    assert got["2026-05"].amount_cents == -1000  # el estimado


def test_status_window_without_fixed_day_is_month_plus_margin(conn):
    _seguro(conn, day=None, months=[3])
    # fin de ventana: 31 de marzo + 10 días = 10 de abril
    assert _occ(conn, "2026-03", "2026-03", hoy="2026-04-10")[0].status == PENDIENTE
    assert _occ(conn, "2026-03", "2026-03", hoy="2026-04-11")[0].status == VENCIDO
    assert _occ(conn, "2026-03", "2026-03", hoy=date(2026, 4, 11))[0].status == VENCIDO


def test_status_labels_are_translated_text():
    assert [afixed.status_label(s) for s in afixed.STATUSES] == [
        "Pagado", "Omitido", "Pendiente", "Vencido"]


# ----------------------------------------------------------------- candidatos
def test_candidates_by_text_with_folding_and_all_words(conn, add):
    item = _seguro(conn, concept="Seguro coche", match_text="mapfre auto", category_id=None)
    ok = add("2026-03-09", -45000, "RECIBO MAPFRE AUTÓ 123")
    add("2026-03-09", -45000, "RECIBO MAPFRE HOGAR")  # falta «auto»
    add("2026-03-09", -45000, "OTRA COSA")
    got = find_candidates(conn, item, "2026-03")
    assert [c.transaction.id for c in got] == [ok]
    c = got[0]
    assert (c.text_match, c.amount_diff_cents, c.days_diff) == (True, 0, 1)
    assert 0 <= c.score <= 100


def test_candidates_text_defaults_to_concept_and_matches_original_or_display(conn, add):
    item = _seguro(conn, concept="Seguro coche")
    tx = add("2026-03-10", -45000, "SEGURO COCHE ANUAL")
    renamed = add("2026-03-10", -45000, "XYZ")
    update_transaction(conn, renamed, concept="Mi seguro del coche")
    other = add("2026-03-10", -45000, "SEGURO CASA")
    ids = {c.transaction.id for c in find_candidates(conn, item, "2026-03")}
    assert ids == {tx, renamed} and other not in ids


def test_candidates_by_category_family(conn, add):
    padre = _cat(conn, "Seguros")
    hija = _cat(conn, "Seguro coche", padre.id)
    otra = _cat(conn, "Otra categoría")
    item = _seguro(conn, concept="Póliza", category_id=padre.id)
    a = add("2026-03-10", -45000, "XXXX", category_id=padre.id)
    b = add("2026-03-10", -45000, "YYYY", category_id=hija.id)
    add("2026-03-10", -45000, "ZZZZ", category_id=otra.id)
    add("2026-03-10", -45000, "WWWW")
    assert {c.transaction.id for c in find_candidates(conn, item, "2026-03")} == {a, b}
    assert all(not c.text_match for c in find_candidates(conn, item, "2026-03"))
    # un gasto fijo con subcategoría no acepta movimientos de la categoría padre
    sub = _seguro(conn, concept="Póliza", category_id=hija.id)
    assert {c.transaction.id for c in find_candidates(conn, sub, "2026-03")} == {b}


def test_candidates_account_filter(conn, acc, add):
    other = services.create_account(conn, "Otra")
    on_item = _seguro(conn, concept="Seguro", account_id=acc.id)
    anywhere = _seguro(conn, concept="Seguro", account_id=None)
    mine = add("2026-03-10", -45000, "SEGURO")
    theirs = add("2026-03-10", -45000, "SEGURO", account_id=other.id)
    assert [c.transaction.id for c in find_candidates(conn, on_item, "2026-03")] == [mine]
    assert {c.transaction.id for c in find_candidates(conn, anywhere, "2026-03")} == {mine, theirs}


def test_candidates_amount_margin(conn, add):
    item = _seguro(conn, concept="Seguro", amount_cents=-100000)  # 15 % = 150 €
    inside = add("2026-03-10", -114999, "SEGURO")
    edge = add("2026-03-10", -115000, "SEGURO")
    add("2026-03-10", -115001, "SEGURO")
    add("2026-03-10", -80000, "SEGURO")
    got = {c.transaction.id: c.amount_diff_cents for c in find_candidates(conn, item, "2026-03")}
    assert got == {inside: 14999, edge: 15000}
    # importes pequeños: manda el mínimo absoluto de 5 €
    small = _seguro(conn, concept="Cuota", amount_cents=-1000)  # 15 % = 1,50 € < 5 €
    ok = add("2026-03-10", -1500, "CUOTA")
    add("2026-03-10", -1501, "CUOTA")
    assert MATCH_MIN_CENTS == 500
    assert [c.transaction.id for c in find_candidates(conn, small, "2026-03")] == [ok]


def test_candidates_sign_and_dates(conn, add):
    item = _seguro(conn, concept="Seguro", day=15)  # esperada 2026-03-15, ventana 5-25 de marzo
    inside_lo = add("2026-03-05", -45000, "SEGURO")
    inside_hi = add("2026-03-25", -45000, "SEGURO")
    add("2026-03-04", -45000, "SEGURO")
    add("2026-03-26", -45000, "SEGURO")
    add("2026-03-15", 45000, "SEGURO")  # ingreso: otro signo
    assert MATCH_DAYS == 10
    got = {c.transaction.id: c.days_diff for c in find_candidates(conn, item, "2026-03")}
    assert got == {inside_lo: 10, inside_hi: 10}
    income = _seguro(conn, concept="Paga", amount_cents=45000, day=15)
    assert [c.transaction.op_date for c in find_candidates(conn, income, "2026-03")] == []
    (inc,) = [add("2026-03-15", 45000, "PAGA")]
    assert [c.transaction.id for c in find_candidates(conn, income, "2026-03")] == [inc]


def test_candidates_without_day_use_whole_month_plus_margin(conn, add):
    item = _seguro(conn, concept="Seguro", day=None)
    early = add("2026-02-21", -45000, "SEGURO")  # 1 marzo - 8 días
    add("2026-02-19", -45000, "SEGURO")  # 10 días antes: justo dentro (21 → 8; 19 → 10)
    add("2026-02-18", -45000, "SEGURO")  # 11 días: fuera
    mid = add("2026-03-20", -45000, "SEGURO")
    late = add("2026-04-10", -45000, "SEGURO")  # 31 marzo + 10
    add("2026-04-11", -45000, "SEGURO")
    got = {c.transaction.id: c.days_diff for c in find_candidates(conn, item, "2026-03", limit=10)}
    assert got[mid] == 0 and got[early] == 8 and got[late] == 10 and len(got) == 4


def test_candidates_exclude_linked_and_split_transactions(conn, add):
    item = _seguro(conn, concept="Seguro", months=ALL)
    free = add("2026-03-10", -45000, "SEGURO")
    linked = add("2026-03-10", -45000, "SEGURO")
    split = add("2026-03-10", -45000, "SEGURO")
    set_splits(conn, split, [NewSplit(-5000, None)])
    fixed.link_occurrence(conn, item.id, "2026-03", linked)
    other = _seguro(conn, concept="Seguro", months=[4], day=1)
    # un movimiento vinculado a cualquier gasto fijo no aparece, tampoco para otro
    assert [c.transaction.id for c in find_candidates(conn, item, "2026-03")] == [free]
    assert [c.transaction.id for c in find_candidates(conn, other, "2026-03")] == [free]


def test_candidates_ordering_and_limit(conn, add):
    padre = _cat(conn, "Seguros")
    item = _seguro(conn, concept="Seguro", category_id=padre.id, day=10)
    cat_only = add("2026-03-10", -45000, "XXXX", category_id=padre.id)  # exacto, sin texto
    far = add("2026-03-20", -45000, "SEGURO")  # texto, importe exacto, 10 días
    near = add("2026-03-11", -45000, "SEGURO")  # texto, importe exacto, 1 día
    pricey = add("2026-03-10", -46000, "SEGURO")  # texto, importe distinto
    got = find_candidates(conn, item, "2026-03")
    assert [c.transaction.id for c in got] == [near, far, pricey, cat_only]
    assert [c.text_match for c in got] == [True, True, True, False]
    assert got[0].score > got[3].score and got[2].score > got[3].score  # el texto pesa más
    assert [c.transaction.id for c in find_candidates(conn, item, "2026-03", limit=2)] == [near, far]


def test_candidates_do_not_link_anything(conn, add):
    item = _seguro(conn, concept="Seguro")
    add("2026-03-10", -45000, "SEGURO")
    find_candidates(conn, item, "2026-03")
    suggest_links(conn, "2026-01", "2026-12", hoy="2026-12-20")
    assert fixed.list_links(conn) == []


def test_suggest_links(conn, add):
    seguro = _seguro(conn, concept="Seguro coche", months=[3, 9], day=10)
    _seguro(conn, concept="Gimnasio", months=[3], day=10, amount_cents=-3000)
    pagado = _seguro(conn, concept="Paga", months=[3], day=20, amount_cents=-100)
    tx = add("2026-03-12", -45000, "SEGURO COCHE")
    paid_tx = add("2026-03-20", -100, "PAGA")
    fixed.link_occurrence(conn, pagado.id, "2026-03", paid_tx)
    got = suggest_links(conn, "2026-01", "2026-12", hoy="2026-12-20")
    assert [(o.item.id, o.period, o.status, [c.transaction.id for c in cands])
            for o, cands in got] == [(seguro.id, "2026-03", VENCIDO, [tx])]
    # septiembre no tiene candidatos; el pagado y el gimnasio sin movimientos no salen
    assert suggest_links(conn, "2026-04", "2026-12") == []
    assert suggest_links(conn, "2027-01", "2027-02") == []


# ---------------------------------------------------------------- vínculos
def test_link_assigns_category_only_if_missing(conn, add):
    cat = _cat(conn, "Seguros")
    mine = _cat(conn, "Coche")
    item = _seguro(conn, category_id=cat.id, months=ALL)
    bare = add("2026-03-10", -45000)
    classified = add("2026-04-10", -45000, category_id=mine.id)
    unwanted = add("2026-05-10", -45000)
    fixed.link_occurrence(conn, item.id, "2026-03", bare)
    fixed.link_occurrence(conn, item.id, "2026-04", classified)
    fixed.link_occurrence(conn, item.id, "2026-05", unwanted, assign_category=False)
    t = get_transaction(conn, bare)
    assert (t.category_id, t.category_source) == (cat.id, "manual")
    assert get_transaction(conn, classified).category_id == mine.id
    assert get_transaction(conn, unwanted).category_id is None


def test_link_without_item_category_leaves_transaction(conn, add):
    item = _seguro(conn, category_id=None)
    tx = add("2026-03-10", -45000)
    link = fixed.link_occurrence(conn, item.id, "2026-03", tx)
    assert (link.item_id, link.period, link.transaction_id, link.skipped) == (
        item.id, "2026-03", tx, False)
    assert get_transaction(conn, tx).category_id is None
    assert fixed.list_links(conn, item.id) == [link]
    assert fixed.get_link(conn, item.id, "2026-03") == link


def test_link_rejects_split_unknown_and_duplicates_without_side_effects(conn, add):
    cat = _cat(conn, "Seguros")
    a = _seguro(conn, concept="A", category_id=cat.id, months=ALL)
    b = _seguro(conn, concept="B", category_id=cat.id, months=ALL)
    split = add("2026-03-10", -45000)
    set_splits(conn, split, [NewSplit(-5000, None)])
    with pytest.raises(ValueError, match="enteros"):
        fixed.link_occurrence(conn, a.id, "2026-03", split)
    assert get_transaction(conn, split).category_id is None
    with pytest.raises(ValueError, match="movimiento no existe"):
        fixed.link_occurrence(conn, a.id, "2026-03", 999)
    with pytest.raises(ValueError, match="gasto fijo no existe"):
        fixed.link_occurrence(conn, 999, "2026-03", split)
    with pytest.raises(ValueError, match="AAAA-MM"):
        fixed.link_occurrence(conn, a.id, "marzo", split)

    tx = add("2026-03-10", -45000)
    other = add("2026-03-11", -45000)
    fixed.link_occurrence(conn, a.id, "2026-03", tx)
    assert fixed.link_occurrence(conn, a.id, "2026-03", tx).transaction_id == tx  # idempotente
    with pytest.raises(ValueError, match="otro gasto fijo"):  # el mismo movimiento en otro
        fixed.link_occurrence(conn, b.id, "2026-03", tx)
    with pytest.raises(ValueError, match="otro movimiento"):  # el mes ya tiene otro
        fixed.link_occurrence(conn, a.id, "2026-03", other)
    assert get_transaction(conn, other).category_id is None  # y no se ha tocado la categoría
    assert [(lk.item_id, lk.transaction_id) for lk in fixed.list_links(conn)] == [(a.id, tx)]


def test_link_is_atomic_when_category_update_fails(conn, add, monkeypatch):
    cat = _cat(conn, "Seguros")
    item = _seguro(conn, category_id=cat.id)
    tx = add("2026-03-10", -45000)

    def boom(*a, **k):
        raise RuntimeError("fallo")

    monkeypatch.setattr(fixed, "update_transaction", boom)
    with pytest.raises(RuntimeError):
        fixed.link_occurrence(conn, item.id, "2026-03", tx)
    assert fixed.list_links(conn) == [] and not conn.in_transaction


def test_deleting_transaction_removes_link(conn, add):
    item = _seguro(conn, months=ALL)
    tx = add("2026-03-10", -45000)
    fixed.link_occurrence(conn, item.id, "2026-03", tx)
    assert occurrences(conn, "2026-03", "2026-03", hoy="2026-03-12")[0].status == PAGADO
    delete_transaction(conn, tx)
    assert fixed.list_links(conn) == []
    assert occurrences(conn, "2026-03", "2026-03", hoy="2026-03-12")[0].status == PENDIENTE


def test_deleting_import_or_item_removes_links(conn, imp, add):
    item = _seguro(conn, months=ALL)
    tx = add("2026-03-10", -45000)
    fixed.link_occurrence(conn, item.id, "2026-03", tx)
    services.delete_import(conn, imp.id)
    assert fixed.list_links(conn) == []
    other = _seguro(conn, months=ALL)
    fixed.skip_occurrence(conn, other.id, "2026-03")
    fixed.delete_fixed_item(conn, other.id)
    assert fixed.list_links(conn) == []


def test_skip_and_unlink(conn, add):
    item = _seguro(conn, months=ALL)
    tx = add("2026-03-10", -45000)
    skipped = fixed.skip_occurrence(conn, item.id, "2026-03")
    assert skipped.skipped and skipped.transaction_id is None
    assert fixed.skip_occurrence(conn, item.id, "2026-03") == skipped  # idempotente
    assert occurrences(conn, "2026-03", "2026-03", hoy="2026-12-01")[0].status == "omitido"
    # una omisión se sustituye al vincular
    link = fixed.link_occurrence(conn, item.id, "2026-03", tx)
    assert link.id == skipped.id and link.transaction_id == tx
    with pytest.raises(ValueError, match="vinculado"):
        fixed.skip_occurrence(conn, item.id, "2026-03")
    assert fixed.unlink_occurrence(conn, item.id, "2026-03") is True
    assert fixed.unlink_occurrence(conn, item.id, "2026-03") is False
    assert occurrences(conn, "2026-03", "2026-03", hoy="2026-12-01")[0].status == VENCIDO
    fixed.skip_occurrence(conn, item.id, "2026-04")
    assert fixed.unlink_occurrence(conn, item.id, "2026-04") is True
    with pytest.raises(ValueError, match="no existe"):
        fixed.skip_occurrence(conn, 999, "2026-03")


def test_unlinked_transaction_is_candidate_again(conn, add):
    item = _seguro(conn, concept="Seguro")
    tx = add("2026-03-10", -45000, "SEGURO")
    fixed.link_occurrence(conn, item.id, "2026-03", tx)
    assert find_candidates(conn, item, "2026-03") == []
    fixed.unlink_occurrence(conn, item.id, "2026-03")
    assert [c.transaction.id for c in find_candidates(conn, item, "2026-03")] == [tx]


def test_list_links_filters_by_item(conn, add):
    a, b = _seguro(conn, concept="A", months=ALL), _seguro(conn, concept="B", months=ALL)
    fixed.skip_occurrence(conn, b.id, "2026-02")
    fixed.skip_occurrence(conn, a.id, "2026-03")
    fixed.skip_occurrence(conn, a.id, "2026-01")
    assert [(lk.item_id, lk.period) for lk in fixed.list_links(conn, a.id)] == [
        (a.id, "2026-01"), (a.id, "2026-03")]
    assert len(fixed.list_links(conn)) == 3


# --------------------------------------------------------------- categorías
def test_category_usage_counts_fixed_items(conn):
    cat, free = _cat(conn, "Seguros"), _cat(conn, "Libre")
    _seguro(conn, category_id=cat.id)
    inactive = _seguro(conn, category_id=cat.id)
    fixed.update_fixed_item(conn, replace(inactive, active=False))
    usage = taxonomy.category_usage(conn)
    assert usage[cat.id] == taxonomy.Usage(0, 0, 2) and usage[cat.id].in_use
    assert usage[cat.id].fixed_items == 2
    assert not usage[free.id].in_use
    assert taxonomy.Usage(1, 2) == taxonomy.Usage(1, 2, 0)  # compatible hacia atrás


def test_merge_categories_moves_fixed_items(conn):
    src, dst = _cat(conn, "Origen"), _cat(conn, "Destino")
    item = _seguro(conn, category_id=src.id)
    kept = _seguro(conn, category_id=dst.id, concept="Otro")
    nocat = _seguro(conn, category_id=None, concept="Sin")
    taxonomy.merge_categories(conn, src.id, dst.id)
    assert fixed.get_fixed_item(conn, item.id).category_id == dst.id
    assert fixed.get_fixed_item(conn, kept.id).category_id == dst.id
    assert fixed.get_fixed_item(conn, nocat.id).category_id is None
    assert taxonomy.category_usage(conn)[dst.id].fixed_items == 2


def test_delete_category_requires_reassign_when_only_fixed_items_use_it(conn):
    src, dst = _cat(conn, "Origen"), _cat(conn, "Destino")
    item = _seguro(conn, category_id=src.id)
    with pytest.raises(ValueError, match="en uso"):
        taxonomy.delete_category(conn, src.id)
    assert fixed.get_fixed_item(conn, item.id).category_id == src.id
    taxonomy.delete_category(conn, src.id, reassign_to=dst.id)
    assert fixed.get_fixed_item(conn, item.id).category_id == dst.id
    assert services.get_category(conn, src.id) is None


def test_deleting_category_or_account_directly_clears_reference(conn, acc):
    cat = _cat(conn, "Seguros")
    item = _seguro(conn, category_id=cat.id, account_id=acc.id)
    services.delete_category(conn, cat.id)
    assert fixed.get_fixed_item(conn, item.id).category_id is None


# ---------------------------------------------------------------- migración
def _v6_database(path):
    c = sqlite3.connect(path, isolation_level=None)
    c.execute("PRAGMA foreign_keys = ON")
    c.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    for i in range(6):
        c.executescript(f"BEGIN;{MIGRATIONS[i]}PRAGMA user_version = {i + 1};COMMIT;")
    c.executescript("""
        INSERT INTO accounts (id, name) VALUES (1, 'Cuenta');
        INSERT INTO imports (id, account_id, filename, file_sha256) VALUES (1, 1, 'a.csv', 'x');
        INSERT INTO transactions (id, account_id, import_id, op_date, amount_cents,
            original_concept, raw_json, dedupe_key, category_id, category_source)
            VALUES (1, 1, 1, '2026-01-05', -1250, 'MERCADONA', '{}', 'k1', 2, 'rule');
        INSERT INTO transaction_splits (transaction_id, position, amount_cents)
            VALUES (1, 1, -250);
        INSERT INTO transactions (id, account_id, import_id, op_date, amount_cents,
            original_concept, raw_json, dedupe_key)
            VALUES (2, 1, 1, '2026-02-05', -45000, 'SEGURO', '{}', 'k2');
    """)
    c.close()


def test_migration_v6_to_v7_adds_fixed_tables(tmp_path):
    db = tmp_path / "afm.sqlite"
    _v6_database(db)
    c = connect(db)
    try:
        assert c.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION == 8
        assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master")}
        assert {"fixed_items", "fixed_item_links"} <= names
        assert [r[1] for r in c.execute("PRAGMA table_info(fixed_items)")] == [
            "id", "concept", "amount_cents", "category_id", "account_id", "months", "day",
            "match_text", "start_month", "end_month", "active", "notes", "created_at"]
        assert [r[1] for r in c.execute("PRAGMA table_info(fixed_item_links)")] == [
            "id", "item_id", "period", "transaction_id"]
        # los datos anteriores siguen ahí y lo nuevo funciona
        tx = get_transaction(c, 1)
        assert tx.category_id == 2 and len(tx.splits) == 1
        assert fixed.list_fixed_items(c) == []
        item = fixed.create_fixed_item(c, "Seguro", -45000, [1], day=5)
        fixed.skip_occurrence(c, item.id, "2026-01")
        with pytest.raises(sqlite3.IntegrityError):  # UNIQUE (item_id, period)
            c.execute("INSERT INTO fixed_item_links (item_id, period) VALUES (?, '2026-01')",
                      (item.id,))
        with pytest.raises(ValueError, match="enteros"):  # el 1 está dividido
            fixed.link_occurrence(c, item.id, "2026-02", 1)
        fixed.link_occurrence(c, item.id, "2026-02", 2)
        with pytest.raises(sqlite3.IntegrityError):  # UNIQUE (transaction_id)
            c.execute("INSERT INTO fixed_item_links (item_id, period, transaction_id) "
                      "VALUES (?, '2026-03', 2)", (item.id,))
        # varias omisiones conviven (transaction_id NULL no choca)
        fixed.skip_occurrence(c, item.id, "2026-04")
        assert len(fixed.list_links(c)) == 3
        delete_transaction(c, 2)
        assert [lk.period for lk in fixed.list_links(c)] == ["2026-01", "2026-04"]
    finally:
        c.close()
