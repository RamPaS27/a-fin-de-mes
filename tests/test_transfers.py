"""Vínculos de transferencia entre cuentas (`afm.db.transfers`) y su efecto en consultas y análisis."""
import sqlite3

import pytest
from openpyxl import load_workbook

from afm.analytics import export_month_close, month_summary, monthly_totals, spend_by_category
from afm.analytics.export import export_transactions
from afm.db import backup, services
from afm.db.connection import connect
from afm.db.migrations import APPLICATION_ID, LATEST_VERSION, MIGRATIONS
from afm.db.models import NewTransaction, TransactionFilter
from afm.db.splits import NewSplit, set_splits
from afm.db.transactions import (
    count_transactions,
    get_transaction,
    insert_transaction,
    list_ai_candidates,
    list_transactions,
    sum_amount_cents,
    transaction_totals,
    update_transaction,
)
from afm.db.transfers import (
    TRANSFER_MATCH_DAYS,
    find_transfer_candidates,
    find_transfer_pairs,
    get_transfer,
    link_transfer,
    transfer_category_id,
    transfers_many,
    unlink_transfer,
)
from afm.rules import engine


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "afm.sqlite")
    yield c
    c.close()


@pytest.fixture
def book(conn):
    """Tres cuentas, cada una con su importación, y un creador de movimientos."""
    class Book:
        def __init__(self):
            self.acc = {n: services.create_account(conn, n).id
                        for n in ("Corriente", "Ahorro", "Tarjeta")}
            self.imp = {n: services.create_import(conn, account_id=i, filename=f"{n}.csv",
                                                  file_sha256=n).id
                        for n, i in self.acc.items()}
            self.n = 0

        def add(self, account, day, cents, concept="X", *, category=None):
            self.n += 1
            tid = insert_transaction(conn, NewTransaction(
                self.acc[account], self.imp[account], day, cents, concept, "{}", f"k{self.n}"))
            if category is not None:
                update_transaction(conn, tid, category_id=cat(conn, category))
            return tid

    return Book()


def cat(conn, name):
    return services.get_category_by_name(conn, name).id


def _links(conn):
    return [tuple(r) for r in conn.execute(
        "SELECT out_tx_id, in_tx_id FROM transfer_links ORDER BY id")]


# ------------------------------------------------------------------ link_transfer
def test_link_orders_sides_by_sign_and_lists_both_in_view(conn, book):
    out = book.add("Corriente", "2026-03-01", -50000, "TRASPASO")
    inn = book.add("Ahorro", "2026-03-01", 50000, "TRASPASO")
    link = link_transfer(conn, inn, out)  # el orden de los argumentos da igual
    assert (link.out_tx_id, link.in_tx_id) == (out, inn) and link.created_at
    assert sorted(tuple(r) for r in conn.execute(
        "SELECT transaction_id, other_id, link_id FROM v_transfer_tx")) == sorted(
        [(out, inn, link.id), (inn, out, link.id)])
    ref = get_transfer(conn, out)
    assert (ref.link_id, ref.other_id, ref.other_account_id, ref.other_op_date,
            ref.other_amount_cents, ref.other_concept) == (
        link.id, inn, book.acc["Ahorro"], "2026-03-01", 50000, "TRASPASO")
    assert get_transfer(conn, inn).other_id == out
    assert get_transfer(conn, 9999) is None


def test_link_validation(conn, book):
    out = book.add("Corriente", "2026-03-01", -1000)
    same_acc_in = book.add("Corriente", "2026-03-01", 1000)
    other_out = book.add("Ahorro", "2026-03-01", -1000)
    inn = book.add("Ahorro", "2026-03-01", 1000)
    zero = book.add("Ahorro", "2026-03-01", 0)
    with pytest.raises(ValueError, match="misma cuenta"):
        link_transfer(conn, out, same_acc_in)
    with pytest.raises(ValueError, match="negativo y otro positivo"):
        link_transfer(conn, out, other_out)
    with pytest.raises(ValueError, match="cero"):
        link_transfer(conn, out, zero)
    with pytest.raises(ValueError, match="no existe"):
        link_transfer(conn, out, 9999)
    with pytest.raises(ValueError, match="distintos"):
        link_transfer(conn, out, out)
    assert _links(conn) == []

    link_transfer(conn, out, inn)
    other_in = book.add("Tarjeta", "2026-03-01", 1000)
    with pytest.raises(ValueError, match="ya está vinculado"):
        link_transfer(conn, out, other_in)
    with pytest.raises(ValueError, match="ya está vinculado"):
        link_transfer(conn, book.add("Tarjeta", "2026-03-01", -1000), inn)
    assert _links(conn) == [(out, inn)]


def test_link_rejects_split_transactions_and_is_atomic(conn, book):
    out = book.add("Corriente", "2026-03-01", -1000)
    inn = book.add("Ahorro", "2026-03-01", 1000)
    set_splits(conn, out, [NewSplit(-300, cat(conn, "Ocio"))])
    with pytest.raises(ValueError, match="dividido"):
        link_transfer(conn, out, inn)
    with pytest.raises(ValueError, match="dividido"):
        link_transfer(conn, inn, out)
    assert _links(conn) == []
    assert get_transaction(conn, inn).category_id is None  # no quedó nada a medias


def test_link_allows_different_amounts(conn, book):
    out = book.add("Corriente", "2026-03-01", -10000)
    inn = book.add("Tarjeta", "2026-03-03", 9850)  # comisión de 1,50 €
    link = link_transfer(conn, out, inn)
    assert get_transfer(conn, out).other_amount_cents == 9850
    assert (link.out_tx_id, link.in_tx_id) == (out, inn)


def test_table_constraints(conn, book):
    out = book.add("Corriente", "2026-03-01", -1000)
    inn = book.add("Ahorro", "2026-03-01", 1000)
    with pytest.raises(sqlite3.IntegrityError):  # CHECK (out_tx_id <> in_tx_id)
        conn.execute("INSERT INTO transfer_links (out_tx_id, in_tx_id) VALUES (?, ?)", (out, out))
    link_transfer(conn, out, inn)
    other = book.add("Tarjeta", "2026-03-01", 1000)
    with pytest.raises(sqlite3.IntegrityError):  # UNIQUE (out_tx_id)
        conn.execute("INSERT INTO transfer_links (out_tx_id, in_tx_id) VALUES (?, ?)", (out, other))
    with pytest.raises(sqlite3.IntegrityError):  # UNIQUE (in_tx_id)
        conn.execute("INSERT INTO transfer_links (out_tx_id, in_tx_id) VALUES (?, ?)", (other, inn))


# ------------------------------------------------------------------ categoría
def test_assign_category_only_when_missing(conn, book):
    transf = cat(conn, "Transferencias")
    assert transfer_category_id(conn) == transf
    out = book.add("Corriente", "2026-03-01", -1000, category="Ocio")
    inn = book.add("Ahorro", "2026-03-01", 1000)
    link_transfer(conn, out, inn)
    a, b = get_transaction(conn, out), get_transaction(conn, inn)
    assert (a.category_id, a.category_source) == (cat(conn, "Ocio"), "manual")  # no se pisa
    assert (b.category_id, b.category_source) == (transf, "manual")

    out2 = book.add("Corriente", "2026-03-02", -2000)
    in2 = book.add("Ahorro", "2026-03-02", 2000)
    link_transfer(conn, out2, in2, assign_category=False)
    assert get_transaction(conn, out2).category_id is None
    assert get_transaction(conn, in2).category_id is None


def test_transfer_category_id_prefers_main_then_lowest_and_skips_archived(conn):
    assert transfer_category_id(conn) == cat(conn, "Transferencias")
    parent = services.create_category(conn, "Movimientos propios", nature="ingreso")
    sub = services.create_category(conn, "Traspasos", parent_id=parent.id, nature="transferencia")
    assert transfer_category_id(conn) == cat(conn, "Transferencias")
    main2 = services.create_category(conn, "Otras", nature="transferencia")
    assert transfer_category_id(conn) == cat(conn, "Transferencias") < main2.id
    for c in services.list_categories(conn):
        if c.nature == "transferencia" and c.parent_id is None:
            c.archived = True
            services.update_category(conn, c)
    assert transfer_category_id(conn) == sub.id  # solo queda la subcategoría
    sub.archived = True
    services.update_category(conn, sub)
    assert transfer_category_id(conn) is None


def test_no_transfer_category_means_no_assignment(conn, book):
    conn.execute("DELETE FROM categories WHERE nature = 'transferencia'")
    assert transfer_category_id(conn) is None
    out = book.add("Corriente", "2026-03-01", -1000)
    inn = book.add("Ahorro", "2026-03-01", 1000)
    link_transfer(conn, out, inn)
    assert get_transaction(conn, out).category_id is None
    assert get_transaction(conn, inn).category_id is None
    assert _links(conn) == [(out, inn)]


# ------------------------------------------------------------------ desvincular
def test_unlink_from_either_side_keeps_categories(conn, book):
    out = book.add("Corriente", "2026-03-01", -1000)
    inn = book.add("Ahorro", "2026-03-01", 1000)
    link_transfer(conn, out, inn)
    assert unlink_transfer(conn, inn) is True
    assert _links(conn) == [] and get_transfer(conn, out) is None
    assert unlink_transfer(conn, inn) is False and unlink_transfer(conn, 9999) is False
    assert get_transaction(conn, out).category_id == cat(conn, "Transferencias")  # se conserva
    link_transfer(conn, out, inn)  # se puede volver a vincular
    assert unlink_transfer(conn, out) is True


def test_transaction_carries_transfer_ref_and_many_chunks(conn, book):
    out = book.add("Corriente", "2026-03-01", -1000)
    inn = book.add("Ahorro", "2026-03-01", 1000)
    free = book.add("Corriente", "2026-03-02", -5)
    link_transfer(conn, out, inn)
    assert get_transaction(conn, out).transfer.other_id == inn
    assert get_transaction(conn, free).transfer is None
    by_id = {t.id: t for t in list_transactions(conn)}
    assert by_id[inn].transfer.other_id == out and by_id[free].transfer is None
    assert set(transfers_many(conn, [out, inn, free])) == {out, inn}
    assert transfers_many(conn, []) == {}
    # más de 500 ids: una consulta por bloque
    many = list(range(1, 1300))
    assert set(transfers_many(conn, many)) == {out, inn}


# ------------------------------------------------------------------ parejas automáticas
def test_find_pairs_same_date_exact_amount_other_account(conn, book):
    out = book.add("Corriente", "2026-03-01", -50000, "TRASPASO")
    inn = book.add("Ahorro", "2026-03-01", 50000, "TRASPASO")
    book.add("Corriente", "2026-03-02", -7000)  # sin pareja
    book.add("Ahorro", "2026-03-03", 7000)  # otra fecha
    book.add("Ahorro", "2026-03-01", 49990)  # otro importe
    book.add("Corriente", "2026-03-01", 50000)  # misma cuenta
    pairs = find_transfer_pairs(conn)
    assert [(p.out_tx.id, p.in_tx.id, p.unique) for p in pairs] == [(out, inn, True)]
    assert pairs[0].out_tx.amount_cents == -50000 and pairs[0].in_tx.amount_cents == 50000


def test_find_pairs_ambiguity_and_order(conn, book):
    out = book.add("Corriente", "2026-03-01", -10000)
    in_a = book.add("Ahorro", "2026-03-01", 10000)
    in_b = book.add("Tarjeta", "2026-03-01", 10000)
    early = book.add("Corriente", "2026-02-10", -300)
    early_in = book.add("Ahorro", "2026-02-10", 300)
    big = book.add("Corriente", "2026-03-01", -90000)
    big_in = book.add("Ahorro", "2026-03-01", 90000)
    got = [(p.out_tx.id, p.in_tx.id, p.unique) for p in find_transfer_pairs(conn)]
    # fecha descendente y luego el importe mayor primero
    assert got == [(big, big_in, True), (out, in_a, False), (out, in_b, False),
                   (early, early_in, True)]
    # la ambigüedad también cuenta cuando el mismo movimiento entra en dos parejas por la entrada
    out2 = book.add("Tarjeta", "2026-04-01", -400)
    out3 = book.add("Corriente", "2026-04-01", -400)
    in2 = book.add("Ahorro", "2026-04-01", 400)
    april = [(p.out_tx.id, p.in_tx.id, p.unique) for p in find_transfer_pairs(
        conn, date_from="2026-04-01")]
    assert april == [(out2, in2, False), (out3, in2, False)]


def test_find_pairs_date_range(conn, book):
    book.add("Corriente", "2026-01-05", -100)
    book.add("Ahorro", "2026-01-05", 100)
    mar_out = book.add("Corriente", "2026-03-05", -200)
    mar_in = book.add("Ahorro", "2026-03-05", 200)
    book.add("Corriente", "2026-05-05", -300)
    book.add("Ahorro", "2026-05-05", 300)
    got = find_transfer_pairs(conn, date_from="2026-02-01", date_to="2026-04-30")
    assert [(p.out_tx.id, p.in_tx.id) for p in got] == [(mar_out, mar_in)]


def test_find_pairs_by_import_keeps_ambiguity_of_other_imports(conn, book):
    out = book.add("Corriente", "2026-03-01", -10000)
    in_a = book.add("Ahorro", "2026-03-01", 10000)
    in_b = book.add("Tarjeta", "2026-03-01", 10000)
    lone_out = book.add("Corriente", "2026-03-09", -123)
    lone_in = book.add("Ahorro", "2026-03-09", 123)
    got = [(p.out_tx.id, p.in_tx.id, p.unique)
           for p in find_transfer_pairs(conn, import_id=book.imp["Tarjeta"])]
    # solo la pareja con un lado en esa importación, y sigue sin ser única (hay otra con `out`)
    assert got == [(out, in_b, False)]
    got = [(p.out_tx.id, p.in_tx.id)
           for p in find_transfer_pairs(conn, import_id=book.imp["Ahorro"])]
    assert got == [(lone_out, lone_in), (out, in_a)]
    assert find_transfer_pairs(conn, import_id=99999) == []


def test_find_pairs_excludes_linked_split_and_zero(conn, book):
    linked_out = book.add("Corriente", "2026-03-01", -100)
    linked_in = book.add("Ahorro", "2026-03-01", 100)
    link_transfer(conn, linked_out, linked_in)
    split_out = book.add("Corriente", "2026-03-02", -200)
    book.add("Ahorro", "2026-03-02", 200)
    set_splits(conn, split_out, [NewSplit(-50, None)])
    split_in = book.add("Corriente", "2026-03-03", -300)
    inn = book.add("Ahorro", "2026-03-03", 300)
    set_splits(conn, inn, [NewSplit(100, None)])
    book.add("Corriente", "2026-03-04", 0)
    book.add("Ahorro", "2026-03-04", 0)
    # un movimiento libre con el mismo importe que uno ya vinculado no se empareja con él
    free = book.add("Tarjeta", "2026-03-01", 100)
    assert split_in and free
    assert find_transfer_pairs(conn) == []
    unlink_transfer(conn, linked_out)
    got = [(p.out_tx.id, p.in_tx.id, p.unique) for p in find_transfer_pairs(conn)]
    assert got == [(linked_out, linked_in, False), (linked_out, free, False)]


def test_find_pairs_never_links_anything(conn, book):
    book.add("Corriente", "2026-03-01", -100)
    book.add("Ahorro", "2026-03-01", 100)
    assert len(find_transfer_pairs(conn)) == 1
    assert _links(conn) == []


# ------------------------------------------------------------------ candidatos
def test_candidates_order_and_filters(conn, book):
    base = book.add("Corriente", "2026-03-10", -10000, "TRASPASO A AHORRO")
    exact_far = book.add("Ahorro", "2026-03-15", 10000, "ENTRADA")
    near_diff = book.add("Ahorro", "2026-03-10", 9990, "ENTRADA")
    far_diff = book.add("Tarjeta", "2026-03-08", 9900, "PAGO")
    same_diff_later = book.add("Tarjeta", "2026-03-13", 9900, "PAGO")
    book.add("Ahorro", "2026-03-10", -10000)  # mismo signo
    book.add("Corriente", "2026-03-10", 10000)  # misma cuenta
    book.add("Ahorro", "2026-03-20", 10000)  # fuera de ±7 días
    got = find_transfer_candidates(conn, base)
    assert [c.transaction.id for c in got] == [exact_far, near_diff, far_diff, same_diff_later]
    assert [(c.amount_diff_cents, c.days_diff, c.exact) for c in got] == [
        (0, 5, True), (10, 0, False), (100, 2, False), (100, 3, False)]
    assert TRANSFER_MATCH_DAYS == 7
    # la entrada también encuentra su salida
    assert find_transfer_candidates(conn, near_diff)[0].transaction.id == base


def test_candidates_days_and_limit(conn, book):
    base = book.add("Corriente", "2026-03-10", -1000)
    a = book.add("Ahorro", "2026-03-11", 1000)
    b = book.add("Ahorro", "2026-03-20", 1000)
    c = book.add("Ahorro", "2025-01-01", 1000)
    assert [x.transaction.id for x in find_transfer_candidates(conn, base, days=1)] == [a]
    assert [x.transaction.id for x in find_transfer_candidates(conn, base, days=10)] == [a, b]
    assert [x.transaction.id for x in find_transfer_candidates(conn, base, days=0)] == []
    assert [x.transaction.id for x in find_transfer_candidates(conn, base, days=None)] == [a, b, c]
    assert len(find_transfer_candidates(conn, base, days=None, limit=2)) == 2


def test_candidates_text_filter(conn, book):
    base = book.add("Corriente", "2026-03-10", -1000)
    hit = book.add("Ahorro", "2026-03-10", 1000, "Traspaso Ñandú")
    note = book.add("Ahorro", "2026-03-10", 1000, "OTRA COSA")
    update_transaction(conn, note, notes="mes de marzo")
    book.add("Ahorro", "2026-03-10", 1000, "PAGO")
    ids = lambda text: [c.transaction.id for c in find_transfer_candidates(
        conn, base, text=text)]
    assert ids("TRASPASO nandu") == [hit]  # sin tildes ni mayúsculas
    assert ids("marzo") == [note]  # también busca en las notas
    assert ids("traspaso marzo") == []  # todas las palabras
    assert ids("") == ids(None) and len(ids(None)) == 3
    # la misma lógica que TransactionFilter.text
    assert set(ids("traspaso")) == {t.id for t in list_transactions(
        conn, TransactionFilter(text="traspaso")) if t.id != base}


def test_candidates_skip_linked_split_and_unfit_base(conn, book):
    base = book.add("Corriente", "2026-03-10", -1000)
    linked = book.add("Ahorro", "2026-03-10", 1000)
    other_out = book.add("Tarjeta", "2026-03-10", -1000)
    link_transfer(conn, other_out, linked)
    split = book.add("Ahorro", "2026-03-10", 1000)
    set_splits(conn, split, [NewSplit(400, None)])
    ok = book.add("Ahorro", "2026-03-10", 1000)
    assert [c.transaction.id for c in find_transfer_candidates(conn, base)] == [ok]
    assert find_transfer_candidates(conn, split) == []  # él mismo está dividido
    assert find_transfer_candidates(conn, linked) == []  # ya vinculado
    zero = book.add("Ahorro", "2026-03-10", 0)
    assert find_transfer_candidates(conn, zero) == []
    with pytest.raises(ValueError, match="no existe"):
        find_transfer_candidates(conn, 9999)
    assert _links(conn) == [(other_out, linked)]  # no vincula nada por su cuenta


# ------------------------------------------------------------------ filtro y totales
def test_hide_transfers_filter_and_totals(conn, book):
    out = book.add("Corriente", "2026-03-01", -50000, category="Ocio")
    inn = book.add("Ahorro", "2026-03-01", 50000)
    pay = book.add("Corriente", "2026-03-02", 200000, "NÓMINA")
    shop = book.add("Corriente", "2026-03-03", -1250, "SUPER", category="Supermercado")
    link_transfer(conn, out, inn)
    f_all, f_hide = TransactionFilter(), TransactionFilter(hide_transfers=True)
    # la barra de totales no cambia salvo con el filtro
    assert transaction_totals(conn, f_all).count == 4
    assert transaction_totals(conn, f_all).income_cents == 250000
    assert transaction_totals(conn, f_all).expense_cents == -51250
    t = transaction_totals(conn, f_hide)
    assert (t.count, t.income_cents, t.expense_cents) == (2, 200000, -1250)
    assert count_transactions(conn, f_all) == 4 and count_transactions(conn, f_hide) == 2
    assert sum_amount_cents(conn, f_all) == 198750 and sum_amount_cents(conn, f_hide) == 198750
    assert {x.id for x in list_transactions(conn, f_hide)} == {pay, shop}
    # combinado con un filtro de categoría (que usa v_ledger)
    ocio = TransactionFilter(category_id=cat(conn, "Ocio"), hide_transfers=True)
    assert count_transactions(conn, ocio) == 0
    assert sum_amount_cents(conn, ocio) == 0
    assert transaction_totals(conn, ocio).count == 0
    assert count_transactions(conn, TransactionFilter(category_id=cat(conn, "Ocio"))) == 1


def test_sum_amount_hides_transfers(conn, book):
    out = book.add("Corriente", "2026-03-01", -500)
    inn = book.add("Ahorro", "2026-03-01", 500)
    book.add("Corriente", "2026-03-02", -100)
    link_transfer(conn, out, inn)
    assert sum_amount_cents(conn, TransactionFilter(hide_transfers=True)) == -100
    assert sum_amount_cents(conn, TransactionFilter()) == -100  # los dos lados se anulan
    assert sum_amount_cents(conn, TransactionFilter(hide_transfers=True, kind="income")) == 0
    assert sum_amount_cents(conn, TransactionFilter(kind="income")) == 500


# ------------------------------------------------------------------ división e IA
def test_set_splits_rejects_linked_transaction(conn, book):
    out = book.add("Corriente", "2026-03-01", -1000)
    inn = book.add("Ahorro", "2026-03-01", 1000)
    link_transfer(conn, out, inn)
    with pytest.raises(ValueError, match="vinculado como transferencia"):
        set_splits(conn, out, [NewSplit(-200, None)])
    assert get_transaction(conn, out).splits == []
    assert set_splits(conn, out, []) == []  # quitar la división (nada) sigue permitido
    unlink_transfer(conn, out)
    assert len(set_splits(conn, out, [NewSplit(-200, None)])) == 1


def test_ai_candidates_exclude_linked(conn, book):
    out = book.add("Corriente", "2026-03-01", -1000)
    inn = book.add("Ahorro", "2026-03-01", 1000)
    free = book.add("Corriente", "2026-03-02", -300)
    link_transfer(conn, out, inn, assign_category=False)
    assert [t.id for t in list_ai_candidates(conn)] == [free]
    assert [t.id for t in list_ai_candidates(conn, tx_ids=[out, inn, free])] == [free]
    assert [t.id for t in list_ai_candidates(conn, import_id=book.imp["Corriente"])] == [free]
    unlink_transfer(conn, out)
    assert [t.id for t in list_ai_candidates(conn)] == [out, inn, free]


# ------------------------------------------------------------------ análisis
def test_analytics_ignore_linked_even_with_normal_category_and_single_account(conn, book):
    ocio, nomina = cat(conn, "Ocio"), cat(conn, "Nómina")
    out = book.add("Corriente", "2026-03-01", -50000, "A AHORRO", category="Ocio")
    inn = book.add("Ahorro", "2026-03-01", 50000, "DE CORRIENTE", category="Nómina")
    book.add("Corriente", "2026-03-02", 200000, "NÓMINA", category="Nómina")
    book.add("Corriente", "2026-03-03", -1250, "BAR", category="Ocio")
    solo, todas = [book.acc["Corriente"]], None

    def totals(cuentas):
        (m,) = monthly_totals(conn, "2026-03-01", "2026-03-31", cuentas)
        return m.income_cents, m.expenses_cents, m.n_transactions

    # sin vincular cuentan (la categoría es normal)
    assert totals(solo) == (200000, 51250, 3) and totals(todas) == (250000, 51250, 4)
    link_transfer(conn, out, inn)
    assert totals(solo) == (200000, 1250, 2) and totals(todas) == (200000, 1250, 2)
    assert totals([book.acc["Ahorro"]]) == (0, 0, 0)
    s = month_summary(conn, 2026, 3, solo)
    assert (s.income_cents, s.expenses_cents, s.savings_cents) == (200000, 1250, 198750)
    for cuentas in (solo, todas):
        rows = spend_by_category(conn, "2026-03-01", "2026-03-31", cuentas)
        assert [(r.name, r.amount_cents) for r in rows] == [("Ocio", 1250)]
    unlink_transfer(conn, out)
    assert totals(solo) == (200000, 51250, 3)
    assert [(r.name, r.amount_cents) for r in spend_by_category(
        conn, "2026-03-01", "2026-03-31", solo)] == [("Ocio", 51250)]
    assert ocio and nomina


def test_analytics_ignore_linked_split_lines_never_happen(conn, book):
    """Un vinculado no se divide, así que sus líneas siempre son enteras."""
    out = book.add("Corriente", "2026-03-01", -1000, category="Ocio")
    inn = book.add("Ahorro", "2026-03-01", 1000)
    link_transfer(conn, out, inn)
    assert conn.execute("SELECT COUNT(*) FROM v_ledger WHERE id IN (?, ?) "
                        "AND part_kind <> 'whole'", (out, inn)).fetchone()[0] == 0


# ------------------------------------------------------------------ exportación
def test_exports_have_transfer_column(conn, book, tmp_path):
    out = book.add("Corriente", "2026-03-01", -50000, "A AHORRO")
    inn = book.add("Ahorro", "2026-03-01", 50000, "DE CORRIENTE")
    book.add("Corriente", "2026-03-02", -1250, "BAR")
    link_transfer(conn, out, inn)
    ws = load_workbook(export_month_close(conn, 2026, 3, tmp_path / "c.xlsx"))["Movimientos"]
    header = [c.value for c in ws[1]]
    assert header[-1] == "Transferencia con"
    rows = {r[2].value: r[8].value for r in ws.iter_rows(min_row=2)}
    assert rows["A AHORRO"] == "Ahorro" and rows["DE CORRIENTE"] == "Corriente"
    assert rows["BAR"] in (None, "")

    xlsx = load_workbook(export_transactions(conn, tmp_path / "t.xlsx")).active
    assert [c.value for c in xlsx[1]][-1] == "Transferencia con"
    by_concept = {r[3].value: r[8].value for r in xlsx.iter_rows(min_row=2)}
    assert by_concept["A AHORRO"] == "Ahorro" and by_concept["BAR"] in (None, "")

    lines = export_transactions(conn, tmp_path / "t.csv").read_text("utf-8-sig").splitlines()
    assert lines[0].split(";")[-1] == "Transferencia con"
    assert any(ln.endswith(";Ahorro") for ln in lines[1:]) and lines[3].endswith(";")


# ------------------------------------------------------------------ cascada, migración, reglas
def test_deleting_import_or_transaction_deletes_link(conn, book):
    out = book.add("Corriente", "2026-03-01", -1000)
    inn = book.add("Ahorro", "2026-03-01", 1000)
    link_transfer(conn, out, inn)
    services.delete_import(conn, book.imp["Corriente"])
    assert _links(conn) == []
    assert get_transfer(conn, inn) is None
    assert get_transaction(conn, inn) is not None  # el otro lado sigue ahí
    out2 = book.add("Tarjeta", "2026-03-05", -1000)
    link_transfer(conn, out2, inn)
    conn.execute("DELETE FROM transactions WHERE id = ?", (out2,))
    assert _links(conn) == []


def test_fixed_item_and_transfer_can_share_a_transaction(conn, book):
    from afm.db import fixed
    out = book.add("Corriente", "2026-03-01", -10000, "AHORRO MENSUAL")
    inn = book.add("Ahorro", "2026-03-01", 10000)
    item = fixed.create_fixed_item(conn, "Ahorro mensual", -10000, list(range(1, 13)), day=1)
    link_transfer(conn, out, inn)
    fixed.link_occurrence(conn, item.id, "2026-03", out)
    assert get_transfer(conn, out) is not None
    assert [lk.transaction_id for lk in fixed.list_links(conn)] == [out]


def _v7_database(path):
    c = sqlite3.connect(path, isolation_level=None)
    c.execute("PRAGMA foreign_keys = ON")
    c.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    for i in range(7):
        c.executescript(f"BEGIN;{MIGRATIONS[i]}PRAGMA user_version = {i + 1};COMMIT;")
    c.executescript("""
        INSERT INTO accounts (id, name) VALUES (1, 'Corriente'), (2, 'Ahorro');
        INSERT INTO imports (id, account_id, filename, file_sha256) VALUES
            (1, 1, 'a.csv', 'x'), (2, 2, 'b.csv', 'y');
        INSERT INTO transactions (id, account_id, import_id, op_date, amount_cents,
            original_concept, raw_json, dedupe_key, category_id, category_source)
            VALUES (1, 1, 1, '2026-01-05', -5000, 'TRASPASO', '{}', 'k1', 11, 'manual'),
                   (2, 2, 2, '2026-01-05', 5000, 'TRASPASO', '{}', 'k2', NULL, 'none');
        INSERT INTO transaction_splits (transaction_id, position, amount_cents)
            VALUES (2, 0, 1000);
    """)
    c.close()


def test_migration_v7_to_v8_adds_transfer_links(tmp_path):
    db = tmp_path / "afm.sqlite"
    _v7_database(db)
    c = connect(db)
    try:
        assert c.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION == 8
        assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master")}
        assert {"transfer_links", "v_transfer_tx"} <= names
        assert [r[1] for r in c.execute("PRAGMA table_info(transfer_links)")] == [
            "id", "out_tx_id", "in_tx_id", "created_at"]
        assert [r[1] for r in c.execute("PRAGMA table_info(v_transfer_tx)")] == [
            "transaction_id", "other_id", "link_id"]
        assert get_transaction(c, 1).transfer is None
        with pytest.raises(ValueError, match="dividido"):  # el 2 ya estaba dividido
            link_transfer(c, 1, 2)
        set_splits(c, 2, [])
        link = link_transfer(c, 1, 2)
        assert get_transaction(c, 2).transfer.other_id == 1
        assert get_transaction(c, 2).category_id == 11  # categoría de transferencia asignada
        services.delete_import(c, 2)
        assert c.execute("SELECT COUNT(*) FROM transfer_links WHERE id = ?",
                         (link.id,)).fetchone()[0] == 0
    finally:
        c.close()


def test_restore_old_backup_gets_transfers(tmp_path):
    old = tmp_path / "old.sqlite"
    _v7_database(old)
    target = tmp_path / "t" / "afm.sqlite"
    backup.import_database(old, target)
    c = connect(target)
    try:
        assert c.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION
        set_splits(c, 2, [])
        link_transfer(c, 1, 2)
        assert get_transfer(c, 1).other_id == 2
    finally:
        c.close()


def test_rules_engine_keeps_working_with_linked_transactions(conn, book):
    out = book.add("Corriente", "2026-03-01", -1000, "TRASPASO A AHORRO")
    inn = book.add("Ahorro", "2026-03-01", 1000, "TRASPASO DE CORRIENTE")
    link_transfer(conn, out, inn)
    engine.create_rule("Renombrar", conditions=[{"field": "original_concept", "op": "contains",
                                                  "value": "traspaso"}],
                       actions=[{"type": "set_concept", "value": "Ahorro"}], conn=conn)
    assert engine.recompute_all(conn=conn) == 2
    a, b = get_transaction(conn, out), get_transaction(conn, inn)
    assert a.display_concept == b.display_concept == "Ahorro"
    assert a.transfer.other_id == inn and b.transfer.other_id == out  # los vínculos siguen
    assert get_transfer(conn, out).other_concept == "Ahorro"
