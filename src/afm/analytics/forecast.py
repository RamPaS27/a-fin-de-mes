"""Previsión de los próximos meses a partir de los gastos fijos (sin interfaz, en céntimos).

Cada mes previsto suma los gastos fijos (ocurrencias de `afm.analytics.fixed`, con el importe
real si están pagadas y el estimado si no; las omitidas no cuentan) y la media de lo variable
(ingresos y gastos de los últimos meses completos, sin los movimientos vinculados a un gasto
fijo y sin transferencias, ni de categoría ni vinculadas entre cuentas). Los gastos y los ingresos se devuelven en positivo.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction

from afm.analytics.common import (
    add_months,
    first_month_with_data,
    month_bounds,
    month_key,
    months_between,
    query,
)
from afm.analytics.fixed import OMITIDO, VENCIDO, Occurrence, occurrences
from afm.db import fixed as fixed_db
from afm.db.fixed import FixedItem

_UNLINKED = ("t.id NOT IN (SELECT transaction_id FROM fixed_item_links "
             "WHERE transaction_id IS NOT NULL)")


@dataclass(frozen=True, slots=True)
class ForecastMonth:
    month: str  # YYYY-MM
    fixed_expenses_cents: int  # positivo
    fixed_income_cents: int
    variable_expenses_cents: int  # media, positivo
    variable_income_cents: int  # media
    savings_cents: int  # ingresos − gastos del mes
    cumulative_cents: int  # ahorro acumulado desde el primer mes de la previsión
    items: tuple[Occurrence, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class Forecast:
    months: tuple[ForecastMonth, ...]
    annual_fixed_expenses_cents: int  # gastos fijos de un año completo, positivo
    monthly_provision_cents: int  # anuales / 12
    history_months: tuple[str, ...]  # los meses usados para las medias
    unlinked_past: int  # ocurrencias vencidas (últimos 12 meses) sin vincular ni omitir


def _counts(item: FixedItem, cuentas: Sequence[int] | None) -> bool:
    """Con filtro de cuentas, los gastos fijos de otra cuenta no cuentan; sin cuenta, siempre."""
    return cuentas is None or item.account_id is None or item.account_id in set(cuentas)


def _avg(total: int, n: int) -> int:
    return round(Fraction(total, n)) if n else 0


def forecast(conn: sqlite3.Connection, meses: int = 12, cuentas: Sequence[int] | None = None, *,
             hoy: str | date | None = None, historial: int = 6) -> Forecast:
    """Previsión de `meses` meses desde el mes en curso (el de `hoy`)."""
    today = date.today() if hoy is None else (
        date.fromisoformat(hoy[:10]) if isinstance(hoy, str) else hoy)
    cy, cm = today.year, today.month
    current = month_key(cy, cm)
    meses = max(int(meses), 0)

    # Medias variables: últimos `historial` meses completos, desde el primer mes con datos.
    first = first_month_with_data(conn, cuentas)
    hist: list[str] = []
    if first is not None and historial > 0:
        sy, sm = add_months(cy, cm, -historial)
        ey, em = add_months(cy, cm, -1)
        hist = [m for m in months_between(f"{sy:04d}-{sm:02d}-01", f"{ey:04d}-{em:02d}-01")
                if m >= first]
    var_inc = var_exp = 0
    if hist:
        lo, _ = month_bounds(int(hist[0][:4]), int(hist[0][5:7]))
        _, hi = month_bounds(int(hist[-1][:4]), int(hist[-1][5:7]))
        row = query(
            conn,
            "COALESCE(SUM(CASE WHEN t.amount_cents > 0 THEN t.amount_cents END), 0) AS inc, "
            "COALESCE(SUM(CASE WHEN t.amount_cents < 0 THEN -t.amount_cents END), 0) AS exp",
            lo, hi, cuentas, where=_UNLINKED)[0]
        var_inc, var_exp = _avg(row["inc"], len(hist)), _avg(row["exp"], len(hist))

    # Gastos fijos por mes.
    by_month: dict[str, list[Occurrence]] = {}
    if meses:
        ey, em = add_months(cy, cm, meses - 1)
        for occ in occurrences(conn, current, month_key(ey, em), hoy=today):
            if occ.status != OMITIDO and _counts(occ.item, cuentas):
                by_month.setdefault(occ.period, []).append(occ)

    out: list[ForecastMonth] = []
    cumulative = 0
    for i in range(meses):
        y, m = add_months(cy, cm, i)
        key = month_key(y, m)
        items = by_month.get(key, [])
        fexp = sum(-o.amount_cents for o in items if o.item.amount_cents < 0)
        finc = sum(o.amount_cents for o in items if o.item.amount_cents > 0)
        savings = finc + var_inc - fexp - var_exp
        cumulative += savings
        out.append(ForecastMonth(key, fexp, finc, var_exp, var_inc, savings, cumulative,
                                 tuple(items)))

    annual = sum(-fixed_db.annual_cents(it) for it in fixed_db.list_fixed_items(conn)
                 if it.amount_cents < 0 and _counts(it, cuentas))

    py, pm = add_months(cy, cm, -12)
    unlinked = sum(1 for o in occurrences(conn, month_key(py, pm), current, hoy=today)
                   if o.status == VENCIDO and _counts(o.item, cuentas))

    return Forecast(tuple(out), annual, round(Fraction(annual, 12)), tuple(hist), unlinked)
