"""Análisis con 14 meses sintéticos (2025-11 … 2026-12).

Cuenta «Corriente»: nómina mensual, alquiler, Netflix (sube de 12,99 € a 15,49 € en el último
cargo), gimnasio trimestral, supermercado y cajero con importes variables, compras pequeñas y un
televisor anómalo en diciembre de 2026, y traspasos a la cuenta de ahorro (transferencias).
Cuenta «Ahorro»: el traspaso recibido y un seguro mensual.
"""
from datetime import date

import pytest

from afm.analytics import (
    category_averages,
    category_trends,
    detect_anomalies,
    detect_recurring,
    exclude_recurring,
    export_month_close,
    include_recurring,
    linear_trend,
    list_recurring_exclusions,
    month_close_report,
    month_summary,
    monthly_series,
    monthly_totals,
    nature_breakdown,
    normalize_concept,
    spend_by_category,
    top_concepts,
)
from afm.analytics.export import export_transactions
from afm.db import services
from afm.db.connection import connect
from afm.db.models import NewTransaction
from afm.db.splits import NewSplit, get_splits, set_splits
from afm.db.transactions import insert_transaction

HOY = date(2026, 12, 31)
MONTHS = [(2025 + (10 + i) // 12, (10 + i) % 12 + 1) for i in range(14)]  # 2025-11 … 2026-12
SUPER = [3550, 8720, 12040, 4630]
COMPRAS = [1850, 3290, 4120, 2260, 3770, 1490, 2980]
CAJERO = [2000, 4000, 6000, 3000, 5000]


class Book:
    """Inserta movimientos con categoría por nombre."""

    def __init__(self, conn):
        self.conn = conn
        self.acc = services.create_account(conn, "Corriente")
        self.acc2 = services.create_account(conn, "Ahorro")
        self.imp = services.create_import(conn, account_id=self.acc.id, filename="a", file_sha256="a")
        self.imp2 = services.create_import(conn, account_id=self.acc2.id, filename="b", file_sha256="b")
        services.create_category(conn, "Deporte", color="#00897B", nature="prescindible")
        self.n = 0

    def add(self, day, cents, concept, category=None, account=1):
        acc, imp = (self.acc, self.imp) if account == 1 else (self.acc2, self.imp2)
        self.n += 1
        tid = insert_transaction(self.conn, NewTransaction(
            acc.id, imp.id, day.isoformat() if isinstance(day, date) else day, cents, concept,
            "{}", f"k{self.n}"))
        if category:
            cat = services.get_category_by_name(self.conn, category)
            self.conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?", (cat.id, tid))
        return tid


def build(book: Book):
    for i, (y, m) in enumerate(MONTHS):
        book.add(date(y, m, 28), 200000, f"NOMINA EMPRESA SL {m:02d}/{y}", "Nómina")
        book.add(date(y, m, 1), -60000, f"ALQUILER PISO {m:02d}/{y} REF {8800 + i}", "Vivienda")
        book.add(date(y, m, 2), -30000, "TRASPASO A AHORRO", "Transferencias")
        book.add(date(y, m, 2), 30000, "TRASPASO RECIBIDO", "Transferencias", account=2)
        book.add(date(y, m, 15), -2500, "SEGURO DECESOS", "Vivienda", account=2)
        price = 1549 if i == 13 else 1299
        book.add(date(y, m, 12), -price, f"NETFLIX.COM {12:02d}/{m:02d}/{y} AMSTERDAM", "Suscripciones")
        if i % 3 == 1:
            book.add(date(y, m, 5), -4500, "GIMNASIO FITZONE CUOTA TRIMESTRAL", "Deporte")
        for k, day in enumerate((3, 9, 17, 25)):
            book.add(date(y, m, day), -SUPER[(k + i) % 4], "COMPRA MERCADONA", "Supermercado")
        book.add(date(y, m, 20), -CAJERO[i % 5], "CAJERO AUTOMATICO")  # sin categoría
        book.add(date(y, m, 8 + (i * 5) % 15), -COMPRAS[i % 7], f"COMPRA AMAZON {i}", "Compras")
    book.add(date(2026, 12, 18), -69900, "TELEVISOR MEDIAMARKT", "Compras")


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "afm.sqlite")
    yield c
    c.close()


@pytest.fixture
def book(conn):
    b = Book(conn)
    build(b)
    return b


# ------------------------------------------------------------------ resumen
def test_month_summary_excludes_transfers(conn, book):
    s = month_summary(conn, 2026, 12)
    assert s.income_cents == 200000  # el traspaso recibido (+300 €) no es ingreso
    assert s.expenses_cents == 173369  # ni el traspaso enviado (−300 €) es gasto
    assert s.savings_cents == 26631
    assert s.savings_rate == pytest.approx(26631 / 200000)
    assert s.n_transactions == 12  # 11 de la cuenta corriente + el seguro, sin traspasos
    assert all(isinstance(v, int) for v in (s.income_cents, s.expenses_cents, s.savings_cents))


def test_month_summary_account_filter(conn, book):
    s1 = month_summary(conn, 2026, 12, [book.acc.id])
    assert (s1.income_cents, s1.expenses_cents, s1.n_transactions) == (200000, 170869, 11)
    s2 = month_summary(conn, 2026, 12, [book.acc2.id])
    assert (s2.income_cents, s2.expenses_cents, s2.savings_rate) == (0, 2500, None)
    nada = month_summary(conn, 2026, 12, [])
    assert (nada.income_cents, nada.expenses_cents, nada.n_transactions) == (0, 0, 0)


def test_month_summary_baselines(conn, book):
    totals = {t.month: t for t in monthly_totals(conn, "2025-11-01", "2026-12-31")}
    assert len(totals) == 14
    assert totals["2026-12"].expenses_cents == 173369

    s = month_summary(conn, 2026, 12)
    prev3 = [totals[f"2026-{m:02d}"].expenses_cents for m in (9, 10, 11)]
    assert s.expenses_vs.avg3.months == 3
    assert s.expenses_vs.avg3.average_cents == round(sum(prev3) / 3)
    assert s.expenses_vs.avg3.diff_cents == 173369 - s.expenses_vs.avg3.average_cents
    assert s.expenses_vs.avg12.months == 12
    assert s.income_vs.avg12.diff_cents == 0  # nómina constante
    assert s.expenses_vs.avg3.diff_cents > 0  # diciembre incluye el televisor

    # al principio del historial solo cuentan los meses con datos
    assert month_summary(conn, 2025, 11).expenses_vs.avg3 is None
    first = month_summary(conn, 2025, 12)
    assert first.expenses_vs.avg3.months == first.expenses_vs.avg12.months == 1
    assert month_summary(conn, 2026, 2).expenses_vs.avg12.months == 3


def test_month_summary_empty_db(conn):
    s = month_summary(conn, 2026, 12)
    assert (s.income_cents, s.expenses_cents, s.savings_rate, s.expenses_vs.avg3) == (0, 0, None, None)


# ------------------------------------------------- categorías, series, tipos
def test_spend_by_category(conn, book):
    rows = spend_by_category(conn, "2026-12-01", "2026-12-31")
    assert [(r.name, r.amount_cents) for r in rows] == [
        ("Compras", 72880), ("Vivienda", 62500), ("Supermercado", 28940), ("Deporte", 4500),
        ("Sin categoría", 3000), ("Suscripciones", 1549)]
    compras = rows[0]
    assert (compras.color, compras.nature, compras.n_transactions) == ("#D81B60", "prescindible", 2)
    assert rows[3].color == "#00897B" and rows[3].nature == "prescindible"
    assert rows[4].category_id is None and rows[4].nature == "sin_clasificar"
    assert sum(r.share for r in rows) == pytest.approx(1.0)
    assert "Transferencias" not in {r.name for r in rows}
    only2 = spend_by_category(conn, "2026-12-01", "2026-12-31", [book.acc2.id])
    assert [(r.name, r.amount_cents) for r in only2] == [("Vivienda", 2500)]


def test_monthly_series(conn, book):
    total = monthly_series(conn, "2025-11-01", "2026-12-31", "total")
    assert len(total.months) == 14 and total.months[0] == "2025-11" and total.months[-1] == "2026-12"
    assert len(total.series) == 1 and total.series[0].values_cents[-1] == 173369

    cats = monthly_series(conn, "2025-11-01", "2026-12-31", "categoria")
    assert "Transferencias" not in {s.label for s in cats.series}
    assert cats.series[0].label == "Vivienda"  # mayor gasto acumulado
    by_name = {s.label: s for s in cats.series}
    assert by_name["Deporte"].values_cents[:5] == [0, 4500, 0, 0, 4500]
    assert by_name["Suscripciones"].color == "#5E35B1"
    assert all(len(s.values_cents) == 14 for s in cats.series)
    assert [sum(s.values_cents[i] for s in cats.series) for i in range(14)] == total.series[0].values_cents

    tipos = monthly_series(conn, "2026-12-01", "2026-12-31", "tipo")
    assert {s.key: s.values_cents for s in tipos.series} == {
        "necesario": [91440], "prescindible": [78929], "sin_clasificar": [3000]}

    with pytest.raises(ValueError):
        monthly_series(conn, "2026-12-01", "2026-12-31", "otro")


def test_nature_breakdown(conn, book):
    rows = nature_breakdown(conn, "2026-11-01", "2026-12-31")
    assert [r.month for r in rows] == ["2026-11", "2026-12"]
    dec = rows[1]
    assert (dec.necesario_cents, dec.prescindible_cents, dec.sin_clasificar_cents) == (91440, 78929, 3000)
    assert dec.total_cents == 173369
    # mes sin gasto en el rango: ceros
    assert nature_breakdown(conn, "2027-01-01", "2027-01-31")[0].total_cents == 0


def test_top_concepts_uses_display_concept(conn, book):
    top = top_concepts(conn, "2026-12-01", "2026-12-31", 3)
    assert [(t.concept, t.amount_cents, t.n_transactions) for t in top][:3] == [
        ("TELEVISOR MEDIAMARKT", 69900, 1), ("ALQUILER PISO 12/2026 REF 8813", 60000, 1),
        ("COMPRA MERCADONA", 28940, 4)]
    assert len(top_concepts(conn, "2026-12-01", "2026-12-31", 2)) == 2
    # el concepto editado agrupa movimientos con distinto concepto original
    conn.execute("UPDATE transactions SET concept = 'Compra online' "
                 "WHERE original_concept LIKE 'TELEVISOR%' OR original_concept = 'CAJERO AUTOMATICO'")
    top = top_concepts(conn, "2026-12-01", "2026-12-31", 1)
    assert (top[0].concept, top[0].amount_cents, top[0].n_transactions) == ("Compra online", 72900, 2)


# ------------------------------------------------------------- recurrentes
def test_normalize_concept():
    assert normalize_concept("NETFLIX.COM 12/03/2026 AMSTERDAM") == normalize_concept(
        "Netflix.com 12-04-26 Ámsterdam") == "netflix com amsterdam"
    assert normalize_concept("ALQUILER PISO 12/2026 REF 8813") == "alquiler piso ref"
    assert normalize_concept("1234 5678") == ""


def test_detect_recurring(conn, book):
    found = {c.concept_key: c for c in detect_recurring(conn, 12, hoy=HOY)}
    # el supermercado (importes variables), el cajero y las compras no son recurrentes
    assert set(found) == {"alquiler piso ref", "netflix com amsterdam",
                          "gimnasio fitzone cuota trimestral", "seguro decesos"}

    rent = found["alquiler piso ref"]
    assert (rent.periodicity, rent.occurrences, rent.average_cents) == ("mensual", 12, 60000)
    assert (rent.monthly_cost_cents, rent.annual_cost_cents) == (60000, 720000)
    assert (rent.last_date, rent.next_expected_date) == ("2026-12-01", "2027-01-01")
    assert not rent.price_increased and rent.category_name == "Vivienda"

    nf = found["netflix com amsterdam"]
    assert nf.periodicity == "mensual" and nf.occurrences == 12
    assert nf.price_increased and nf.previous_amount_cents == 1299 and nf.last_amount_cents == 1549
    assert nf.increase_pct == pytest.approx(1549 / 1299 - 1)
    assert nf.annual_cost_cents == 11 * 1299 + 1549 and nf.average_cents == round((11 * 1299 + 1549) / 12)
    assert nf.next_expected_date == "2027-01-12" and nf.last_date == "2026-12-12"
    assert nf.concept == "NETFLIX.COM 12/12/2026 AMSTERDAM"

    gym = found["gimnasio fitzone cuota trimestral"]
    assert (gym.periodicity, gym.occurrences, gym.average_cents) == ("trimestral", 4, 4500)
    assert (gym.monthly_cost_cents, gym.annual_cost_cents) == (1500, 18000)
    assert (gym.last_date, gym.next_expected_date) == ("2026-12-05", "2027-03-05")

    # ordenados por coste anual
    costs = [c.annual_cost_cents for c in detect_recurring(conn, 12, hoy=HOY)]
    assert costs == sorted(costs, reverse=True)


def test_detect_recurring_account_filter_and_transfers(conn, book):
    only2 = detect_recurring(conn, 12, [book.acc2.id], hoy=HOY)
    assert [c.concept_key for c in only2] == ["seguro decesos"]  # el traspaso (transferencia) no
    assert not any("traspaso" in c.concept_key for c in detect_recurring(conn, 12, hoy=HOY))
    assert detect_recurring(conn, 12, [], hoy=HOY) == []


def test_detect_recurring_exclusions(conn, book):
    nf = next(c for c in detect_recurring(conn, 12, hoy=HOY) if c.concept_key.startswith("netflix"))
    exclude_recurring(conn, nf.concept_key, nf.category_id)
    exclude_recurring(conn, nf.concept_key, nf.category_id)  # idempotente
    assert list_recurring_exclusions(conn) == {(nf.concept_key, nf.category_id)}
    assert "netflix com amsterdam" not in {c.concept_key for c in detect_recurring(conn, 12, hoy=HOY)}
    with_ex = {c.concept_key: c for c in detect_recurring(conn, 12, hoy=HOY, incluir_excluidos=True)}
    assert with_ex["netflix com amsterdam"].excluded
    assert not with_ex["alquiler piso ref"].excluded
    include_recurring(conn, nf.concept_key, nf.category_id)
    assert list_recurring_exclusions(conn) == set()
    assert "netflix com amsterdam" in {c.concept_key for c in detect_recurring(conn, 12, hoy=HOY)}


def test_recurring_exclusion_without_category(conn, book):
    exclude_recurring(conn, "cajero", None)
    exclude_recurring(conn, "cajero", None)
    assert conn.execute("SELECT COUNT(*) FROM recurring_exclusions").fetchone()[0] == 1
    include_recurring(conn, "cajero", None)
    assert list_recurring_exclusions(conn) == set()


def test_recurring_exclusion_cascades_with_category(conn, book):
    cat = services.get_category_by_name(conn, "Suscripciones")
    exclude_recurring(conn, "netflix com amsterdam", cat.id)
    services.delete_category(conn, cat.id)
    assert list_recurring_exclusions(conn) == set()


def test_detect_recurring_weekly_and_annual(conn):
    b = Book(conn)
    for k in range(10):  # cada 7 días
        b.add(date.fromordinal(date(2026, 10, 1).toordinal() + 7 * k), -350, f"CAFE DEL BARRIO {k}")
    for year in (2024, 2025, 2026):
        b.add(date(year, 3, 10), -48000 - (year - 2024) * 1000, "SEGURO COCHE ANUAL")
    b.add(date(2026, 6, 1), -999, "UN SOLO CARGO")
    b.add(date(2026, 7, 1), -999, "UN SOLO CARGO")  # solo 2 apariciones: no basta

    weekly = {c.concept_key: c for c in detect_recurring(conn, 12, hoy=HOY)}
    assert set(weekly) == {"cafe del barrio"}
    cafe = weekly["cafe del barrio"]
    assert cafe.periodicity == "semanal"
    assert cafe.annual_cost_cents == 350 * 52 and cafe.monthly_cost_cents == round(350 * 52 / 12)
    assert cafe.next_expected_date == "2026-12-10"  # último cargo 2026-12-03 + 7 días

    # con 12 meses no hay apariciones anuales suficientes; con 36 sí
    found = {c.concept_key: c for c in detect_recurring(conn, 36, hoy=HOY)}
    seguro = found["seguro coche anual"]
    assert seguro.periodicity == "anual" and seguro.occurrences == 3
    assert seguro.annual_cost_cents == seguro.average_cents == 49000
    assert seguro.monthly_cost_cents == round(49000 / 12)
    assert seguro.next_expected_date == "2027-03-10" and seguro.price_increased is False  # +2,1 %


def test_detect_recurring_rejects_irregular_amounts_and_intervals(conn):
    b = Book(conn)
    for d, c in [(date(2026, 8, 1), -1000), (date(2026, 9, 1), -2000), (date(2026, 10, 1), -3000),
                 (date(2026, 11, 1), -1500)]:
        b.add(d, c, "PRESTAMO VARIABLE")  # CV ≈ 0,4
    for d in [date(2026, 8, 1), date(2026, 8, 20), date(2026, 11, 2), date(2026, 11, 3)]:
        b.add(d, -1000, "CARGO IRREGULAR")  # importe fijo, intervalos 19, 74, 1
    assert detect_recurring(conn, 12, hoy=HOY) == []


# --------------------------------------------------------------- anomalías
def test_detect_anomalies(conn, book):
    a = detect_anomalies(conn, 2026, 12)
    assert a.categories[0].name == "Compras"  # el televisor dispara la categoría
    c = a.categories[0]
    assert c.amount_cents == 72880 and c.mean_cents < 4000 and c.threshold_cents < 6000
    assert c.excess_cents == c.amount_cents - c.mean_cents
    names = {x.name for x in a.categories}
    assert names.isdisjoint({"Vivienda", "Supermercado", "Deporte", "Sin categoría"})

    assert [t.concept for t in a.transactions] == ["TELEVISOR MEDIAMARKT"]
    tv = a.transactions[0]
    assert (tv.amount_cents, tv.date, tv.category_name) == (69900, "2026-12-18", "Compras")
    assert tv.ratio > 3 and tv.median_cents < 3500


def test_detect_anomalies_quiet_month_and_short_history(conn, book):
    q = detect_anomalies(conn, 2026, 11)
    assert [x.name for x in q.categories] == []
    assert q.transactions == []
    # sin 3 meses de historial no se juzga
    short = detect_anomalies(conn, 2025, 12)
    assert short.categories == [] and short.transactions == []


def test_detect_anomalies_account_filter(conn, book):
    assert detect_anomalies(conn, 2026, 12, [book.acc2.id]).transactions == []
    assert detect_anomalies(conn, 2026, 12, [book.acc.id]).transactions[0].amount_cents == 69900


# ------------------------------------------------------------------ cierre
def test_month_close_report(conn, book):
    r = month_close_report(conn, 2026, 12)
    assert (r.year, r.month) == (2026, 12)
    assert r.summary == month_summary(conn, 2026, 12)
    assert r.categories == spend_by_category(conn, "2026-12-01", "2026-12-31")
    assert sum(c.amount_cents for c in r.previous_categories) == r.trend[-2].expenses_cents
    assert r.nature.total_cents == r.summary.expenses_cents
    assert r.top_concepts[0].concept == "TELEVISOR MEDIAMARKT" and len(r.top_concepts) <= 10
    assert {c.concept_key for c in r.recurring} == {
        "alquiler piso ref", "netflix com amsterdam", "gimnasio fitzone cuota trimestral",
        "seguro decesos"}
    assert r.recurring_monthly_cost_cents == sum(c.monthly_cost_cents for c in r.recurring)
    assert r.anomalies.transactions[0].amount_cents == 69900
    assert [t.month for t in r.trend] == [f"{y}-{m:02d}" for y, m in MONTHS[2:]]  # 12 meses
    assert r.trend[-1].expenses_cents == 173369

    only2 = month_close_report(conn, 2026, 12, [book.acc2.id])
    assert only2.summary.expenses_cents == 2500
    assert [c.concept_key for c in only2.recurring] == ["seguro decesos"]


# ------------------------------------------------- medias por categoría y Excel
def test_category_averages(conn, book):
    cats = {c.name: c.id for c in services.list_categories(conn)}
    avg = category_averages(conn, 2026, 12)
    assert avg.months == 3
    assert avg.average_cents[cats["Vivienda"]] == 62500  # alquiler + seguro
    assert cats["Deporte"] in avg.average_cents  # el gimnasio cae en octubre
    assert all(isinstance(v, int) for v in avg.average_cents.values())
    assert category_averages(conn, 2025, 11).months == 0  # el primer mes no tiene histórico
    assert category_averages(conn, 2025, 12).months == 1
    assert category_averages(conn, 2026, 12, cuentas=[]).average_cents == {}


def test_export_month_close_workbook(conn, book, tmp_path):
    from openpyxl import load_workbook

    out = export_month_close(conn, 2026, 12, tmp_path / "cierre.xlsx")
    wb = load_workbook(out)
    assert wb.sheetnames == ["Resumen", "Movimientos"]
    assert wb["Movimientos"].max_row == 15  # cabecera + 14 movimientos del mes
    cells = [c.value for row in wb["Resumen"].iter_rows() for c in row]
    assert "Televisor MediaMarkt".upper() in {str(c).upper() for c in cells if c}
    solo_ahorro = export_month_close(conn, 2026, 12, tmp_path / "b.xlsx", [book.acc2.id])
    assert load_workbook(solo_ahorro)["Movimientos"].max_row == 1 + 2  # traspaso recibido y seguro


# ---------------------------------------------------------------- tendencias
def _own_book(conn, plan, extra_months=0):
    """plan: {categoría: {YYYY-MM: céntimos}}; devuelve el Book (cuenta 1)."""
    b = Book(conn)
    for name in plan:
        if not services.get_category_by_name(conn, name):
            services.create_category(conn, name, color="#123456", nature="necesario")
    for name, by_month in plan.items():
        for m, cents in by_month.items():
            b.add(f"{m}-10", -cents, f"GASTO {name} {m}", name)
    return b


def _months(first, n):
    y, m = map(int, first.split("-"))
    return [f"{y + (m - 1 + i) // 12:04d}-{(m - 1 + i) % 12 + 1:02d}" for i in range(n)]


def test_linear_trend():
    from fractions import Fraction
    assert linear_trend([100, 200, 300]) == (Fraction(100), Fraction(100))
    assert linear_trend([]) == (0, 0)
    assert linear_trend([7]) == (0, 7)


def test_category_trends_synthetic(conn, book):
    res = category_trends(conn, "2026-01-01", "2026-12-31")
    assert len(res.months) == 12 and res.recent_months == ["2026-10", "2026-11", "2026-12"]
    assert res.previous_months == res.months[:9]
    dep = next(c for c in res.categories if c.name == "Deporte")
    assert (dep.trend.recent_avg_cents, dep.trend.previous_avg_cents) == (1500, 1500)
    assert dep.trend.direction == "estable" and dep.nature == "prescindible"
    assert "Transferencias" not in {c.name for c in res.categories}
    assert any(c.category_id is None for c in res.categories)  # «Sin categoría»


def test_category_trends_directions_and_order(conn):
    ms = _months("2026-01", 12)
    plan = {
        "Restaurantes": {m: 5000 for m in ms[:9]} | {ms[9]: 12000, ms[10]: 13000, ms[11]: 14000},
        "Ocio": {m: 20000 for m in ms[:9]} | {m: 10000 for m in ms[9:]},
        "Gafas": {ms[10]: 30000, ms[11]: 30000},
    }
    _own_book(conn, plan)
    res = category_trends(conn, "2026-01-01", "2026-12-31")
    by = {c.name: c.trend for c in res.categories}
    assert by["Restaurantes"].direction == "sube" and by["Restaurantes"].diff_cents == 8000
    assert by["Ocio"].direction == "baja" and by["Ocio"].change == -0.5
    assert by["Gafas"].direction == "nueva" and by["Gafas"].change is None
    assert by["Restaurantes"].slope_cents > 0 > by["Ocio"].slope_cents
    assert [c.name for c in res.categories] == ["Gafas", "Restaurantes", "Ocio"]


def test_category_trends_previous_starts_at_first_movement(conn):
    ms = _months("2025-11", 14)
    _own_book(conn, {"Comida": {m: 1000 for m in ms}})
    res = category_trends(conn, "2025-01-01", "2026-12-31")
    assert len(res.months) == 24
    assert res.previous_months == _months("2025-11", 11)  # hasta 2026-09
    assert res.previous_months[0] == "2025-11"
    assert res.categories[0].trend.previous_avg_cents == 1000


def test_category_trends_accounts_and_totals(conn, book):
    res = category_trends(conn, "2026-01-01", "2026-12-31", [book.acc2.id])
    assert {c.name for c in res.categories} == {"Vivienda"}
    assert res.categories[0].values_cents == [2500] * 12
    assert category_trends(conn, "2026-01-01", "2026-12-31", []).categories == []

    res = category_trends(conn, "2026-01-01", "2026-12-31")
    sav = [t.savings_cents for t in monthly_totals(conn, "2026-01-01", "2026-12-31")]
    assert res.savings.recent_avg_cents == round(sum(sav[-3:]) / 3)
    assert res.savings.previous_avg_cents == round(sum(sav[:9]) / 9)
    tot = monthly_totals(conn, "2026-01-01", "2026-12-31")
    assert res.savings_rate_recent == pytest.approx(
        sum(t.savings_cents for t in tot[-3:]) / sum(t.income_cents for t in tot[-3:]))
    assert res.income.recent_avg_cents == 200000


def test_category_trends_no_history(conn, book):
    res = category_trends(conn, "2026-10-01", "2026-12-31")
    assert res.previous_months == [] and res.savings_rate_previous is None
    assert res.savings.direction is None and res.savings.diff_cents is None
    assert all(c.trend.direction is None for c in res.categories)
    res = category_trends(conn, "2026-12-01", "2026-12-31", recientes=5)
    assert res.recent_months == ["2026-12"] and res.savings.direction is None


# ------------------------------------------------------------ subcategorías
@pytest.fixture
def sub_book(conn):
    """«Entretenimiento» (principal) con las hijas «Cine» y «Música» y gasto directo.

    Julio solo tiene gasto directo; de agosto a noviembre, 1000 + 1000 + 500 al mes; en diciembre
    el gasto se dispara (3000 + 2000 + 1500). «Comida» no tiene hijas.
    """
    b = Book(conn)
    ocio = services.create_category(conn, "Entretenimiento", color="#8E24AA", nature="prescindible")
    services.create_category(conn, "Cine", color="#EC407A", parent_id=ocio.id, nature="prescindible")
    services.create_category(conn, "Música", color="#26A69A", parent_id=ocio.id, nature="necesario")
    services.create_category(conn, "Comida", color="#FB8C00", nature="necesario")
    b.ocio_id = ocio.id
    b.add("2026-07-05", -500, "OCIO VARIOS", "Entretenimiento")
    b.add("2026-07-06", -4000, "COMIDA", "Comida")
    for m in ("2026-08", "2026-09", "2026-10", "2026-11"):
        b.add(f"{m}-03", -1000, "CINE", "Cine")
        b.add(f"{m}-04", -1000, "SPOTIFY", "Música")
        b.add(f"{m}-05", -500, "OCIO VARIOS", "Entretenimiento")
    b.add("2026-12-03", -2000, "CINE GRANDE", "Cine")
    b.add("2026-12-04", -1000, "CINE", "Cine")
    b.add("2026-12-05", -2000, "CONCIERTO", "Música")
    b.add("2026-12-06", -1500, "OCIO VARIOS", "Entretenimiento")
    b.add("2026-12-07", -4000, "COMIDA", "Comida")
    b.add("2026-12-08", -700, "CAJERO")  # sin categoría
    b.add("2026-12-09", -9999, "TRASPASO", "Transferencias")
    return b


def test_spend_by_category_groups_subcategories(conn, sub_book):
    rows = spend_by_category(conn, "2026-12-01", "2026-12-31")
    assert [(r.name, r.amount_cents) for r in rows] == [
        ("Entretenimiento", 6500), ("Comida", 4000), ("Sin categoría", 700)]
    ocio = rows[0]
    assert (ocio.category_id, ocio.color, ocio.nature, ocio.n_transactions) == (
        sub_book.ocio_id, "#8E24AA", "prescindible", 4)
    assert [(c.name, c.amount_cents, c.n_transactions) for c in ocio.children] == [
        ("Cine", 3000, 2), ("Música", 2000, 1), ("Entretenimiento (sin subcategoría)", 1500, 1)]
    cine, musica, directo = ocio.children
    assert (cine.color, cine.nature) == ("#EC407A", "prescindible")
    assert (musica.color, musica.nature) == ("#26A69A", "necesario")
    assert (directo.category_id, directo.color, directo.nature) == (
        sub_book.ocio_id, "#8E24AA", "prescindible")
    assert cine.category_id != sub_book.ocio_id and all(c.children == () for c in ocio.children)
    assert sum(c.amount_cents for c in ocio.children) == ocio.amount_cents
    assert cine.share == pytest.approx(3000 / 11200)  # sobre el total del rango
    assert ocio.share == pytest.approx(6500 / 11200)
    assert sum(r.share for r in rows) == pytest.approx(1.0)
    assert sum(c.share for c in ocio.children) == pytest.approx(ocio.share)
    assert rows[1].children == () and rows[2].children == () and rows[2].category_id is None
    # sin gasto en las hijas no hay desglose
    julio = spend_by_category(conn, "2026-07-01", "2026-07-31")
    assert [(r.name, r.amount_cents, r.children) for r in julio] == [
        ("Comida", 4000, ()), ("Entretenimiento", 500, ())]


def test_category_averages_include_subcategories(conn, sub_book):
    cats = {c.name: c.id for c in services.list_categories(conn)}
    avg = category_averages(conn, 2026, 12)
    assert avg.months == 3
    assert avg.average_cents[cats["Entretenimiento"]] == 2500  # hijas + directo
    assert avg.average_cents[cats["Cine"]] == 1000
    assert avg.average_cents[cats["Música"]] == 1000
    assert cats["Comida"] not in avg.average_cents  # sin gasto en los 3 meses anteriores


def test_monthly_series_main_and_sub(conn, sub_book):
    cats = {c.name: c.id for c in services.list_categories(conn)}
    main = monthly_series(conn, "2026-10-01", "2026-12-31", "categoria")
    assert [s.label for s in main.series] == ["Entretenimiento", "Comida", "Sin categoría"]
    assert main.series[0].key == cats["Entretenimiento"] and main.series[0].color == "#8E24AA"
    assert main.series[0].values_cents == [2500, 2500, 6500]
    assert "Cine" not in {s.label for s in main.series}

    sub = monthly_series(conn, "2026-10-01", "2026-12-31", "subcategoria")
    by = {s.label: s for s in sub.series}
    assert set(by) == {"Entretenimiento › Cine", "Entretenimiento › Música", "Entretenimiento", "Comida", "Sin categoría"}
    assert by["Entretenimiento › Cine"].values_cents == [1000, 1000, 3000]
    assert by["Entretenimiento › Cine"].key == cats["Cine"] and by["Entretenimiento › Cine"].color == "#EC407A"
    assert by["Entretenimiento"].values_cents == [500, 500, 1500]  # solo lo directo
    assert next(s.label for s in sub.series) == "Entretenimiento › Cine"  # mayor gasto primero
    total = monthly_series(conn, "2026-10-01", "2026-12-31", "total").series[0].values_cents
    for res in (main, sub):
        assert [sum(s.values_cents[i] for s in res.series) for i in range(3)] == total


def test_category_trends_subcategories(conn, sub_book):
    res = category_trends(conn, "2026-07-01", "2026-12-31")
    assert {c.name for c in res.categories} == {"Entretenimiento", "Comida", "Sin categoría"}
    assert {c.name for c in res.subcategories} == {"Entretenimiento › Cine", "Entretenimiento › Música"}
    cine = next(c for c in res.subcategories if c.name == "Entretenimiento › Cine")
    assert cine.values_cents == [0, 1000, 1000, 1000, 1000, 3000]
    assert cine.nature == "prescindible" and cine.color == "#EC407A"
    assert cine.trend.recent_avg_cents == round((1000 + 1000 + 3000) / 3)
    assert res.subcategories == [c for c in res.subcategories]  # lista
    assert category_trends(conn, "2026-07-01", "2026-12-31", []).subcategories == []


def test_detect_anomalies_by_main_category(conn, sub_book):
    a = detect_anomalies(conn, 2026, 12)
    assert [(x.name, x.amount_cents) for x in a.categories] == [("Entretenimiento", 6500)]
    assert a.categories[0].category_id == sub_book.ocio_id
    assert a.categories[0].color == "#8E24AA"
    # la mediana de los gastos individuales sigue siendo por categoría exacta
    assert [t.concept for t in a.transactions] == []


def test_export_month_close_indents_subcategories(conn, sub_book, tmp_path):
    from openpyxl import load_workbook

    out = export_month_close(conn, 2026, 12, tmp_path / "cierre.xlsx")
    ws = load_workbook(out)["Resumen"]
    col = [c.value for c in ws["A"]]
    i = col.index("Entretenimiento")
    assert col[i + 1:i + 4] == ["   Cine", "   Música", "   Entretenimiento (sin subcategoría)"]
    assert col[i + 4] == "Comida"
    assert ws.cell(row=i + 2, column=2).value == 30  # 3000 céntimos
    assert ws.cell(row=i + 2, column=5).value == 10  # mes anterior de «Cine»


# ---------------------------------------------------------------- divisiones
@pytest.fixture
def split_book(sub_book):
    """`sub_book` con dos movimientos divididos en diciembre de 2026.

    * «HIPERMERCADO» −10000 (Comida): 3000 a Cine, 1000 a Música, 2000 a Transferencias y el
      resto (4000) en Comida.
    * «REGALOS» −1000 sin categoría: 1000 a Cine (resto 0).
    """
    conn = sub_book.conn
    cats = {c.name: c.id for c in services.list_categories(conn)}
    sub_book.cats = cats
    sub_book.hiper = sub_book.add("2026-12-10", -10000, "HIPERMERCADO", "Comida")
    set_splits(conn, sub_book.hiper, [NewSplit(-3000, cats["Cine"], "palomitas"),
                                      NewSplit(-1000, cats["Música"]),
                                      NewSplit(-2000, cats["Transferencias"])])
    sub_book.regalos = sub_book.add("2026-12-11", -1000, "REGALOS")
    set_splits(conn, sub_book.regalos, [NewSplit(-1000, cats["Cine"])])
    return sub_book


def test_spend_by_category_counts_splits(conn, split_book):
    rows = {r.name: r for r in spend_by_category(conn, "2026-12-01", "2026-12-31")}
    # Entretenimiento: 6500 de antes + 3000 + 1000 (hiper) + 1000 (regalos)
    ocio = rows["Entretenimiento"]
    assert (ocio.amount_cents, ocio.n_transactions) == (11500, 6)  # el hiper cuenta una vez
    assert [(c.name, c.amount_cents, c.n_transactions) for c in ocio.children] == [
        ("Cine", 7000, 4), ("Música", 3000, 2), ("Entretenimiento (sin subcategoría)", 1500, 1)]
    assert (rows["Comida"].amount_cents, rows["Comida"].n_transactions) == (8000, 2)  # + el resto
    assert rows["Sin categoría"].amount_cents == 700  # «REGALOS» no deja resto
    assert sum(r.amount_cents for r in rows.values()) == 11200 + 10000 - 2000 + 1000


def test_monthly_series_and_totals_count_splits(conn, split_book):
    cats = split_book.cats
    main = {s.key: s.values_cents for s in monthly_series(conn, "2026-11-01", "2026-12-31").series}
    assert main[cats["Entretenimiento"]] == [2500, 11500]
    assert main[cats["Comida"]] == [0, 8000]
    sub = {s.key: s.values_cents
           for s in monthly_series(conn, "2026-11-01", "2026-12-31", "subcategoria").series}
    assert sub[cats["Cine"]] == [1000, 7000] and sub[cats["Música"]] == [1000, 3000]
    tipo = {s.key: s.values_cents
            for s in monthly_series(conn, "2026-12-01", "2026-12-31", "tipo").series}
    assert tipo["necesario"] == [3000 + 4000 + 4000]  # Música + Comida (con el resto del hiper)
    dic = monthly_totals(conn, "2026-12-01", "2026-12-31")[0]
    # el hiper gasta 8000 (sin la parte de transferencia) y cuenta como un movimiento
    assert (dic.expenses_cents, dic.n_transactions) == (11200 + 8000 + 1000, 8)
    assert month_summary(conn, 2026, 12).n_transactions == 8


def test_top_concepts_and_anomalies_with_splits(conn, split_book):
    top = {c.concept: c for c in top_concepts(conn, "2026-12-01", "2026-12-31")}
    assert (top["HIPERMERCADO"].amount_cents, top["HIPERMERCADO"].n_transactions) == (8000, 1)
    lines = conn.execute("SELECT COUNT(*) FROM v_ledger WHERE id = ?",
                         (split_book.hiper,)).fetchone()[0]
    assert lines == 4  # tres partes y el resto
    # una parte desproporcionada se juzga contra la mediana de su categoría (Cine: 1000)
    viaje = split_book.add("2026-12-12", -20000, "VIAJE")
    set_splits(conn, viaje, [NewSplit(-9000, split_book.cats["Cine"])])
    a = detect_anomalies(conn, 2026, 12)
    assert [(t.transaction_id, t.split_id, t.amount_cents, t.category_name)
            for t in a.transactions] == [
        (viaje, get_splits(conn, viaje)[0].id, 9000, "Cine")]


def test_export_sheets_show_split_lines(conn, split_book, tmp_path):
    from openpyxl import load_workbook

    out = export_month_close(conn, 2026, 12, tmp_path / "cierre.xlsx")
    ws = load_workbook(out)["Movimientos"]
    rows = [[c.value for c in row] for row in ws.iter_rows(min_row=2)]
    i = next(k for k, r in enumerate(rows) if r[2] == "HIPERMERCADO")
    assert rows[i][3] == "Dividido" and rows[i][6] == -100
    assert [(r[0], r[2], r[3], r[6], r[7]) for r in rows[i + 1:i + 5]] == [
        (None, "↳ Parte 1", "Cine", -30, "palomitas"),
        (None, "↳ Parte 2", "Música", -10, None),
        (None, "↳ Parte 3", "Transferencias", -20, None),
        (None, "↳ Resto", "Comida", -40, None)]
    j = next(k for k, r in enumerate(rows) if r[2] == "REGALOS")
    assert rows[j][3] == "Dividido"
    assert [r[2] for r in rows[j + 1:]] == ["↳ Parte 1"]  # resto 0: sin línea de resto

    csv_path = export_transactions(conn, tmp_path / "todo.csv")
    text = csv_path.read_text(encoding="utf-8-sig").splitlines()
    k = next(n for n, line in enumerate(text) if ";HIPERMERCADO;" in line)
    assert ";Dividido;" in text[k] and text[k].endswith(";-100,00;;")
    assert text[k + 1].split(";") == ["", "", "", "↳ Parte 1", "Cine", "", "-30,00", "palomitas", ""]
    assert text[k + 4].split(";")[3:7] == ["↳ Resto", "Comida", "", "-40,00"]
    xlsx = load_workbook(export_transactions(conn, tmp_path / "todo.xlsx")).active
    vals = [[c.value for c in row] for row in xlsx.iter_rows(min_row=2)]
    k = next(n for n, r in enumerate(vals) if r[3] == "HIPERMERCADO")
    assert vals[k][4] == "Dividido" and vals[k + 4][3:7] == ["↳ Resto", "Comida", None, -40]
