"""Resumen mensual: ingresos, gastos, ahorro y comparación con meses anteriores."""
from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from afm.analytics.common import (
    DateLike,
    add_months,
    first_month_with_data,
    month_bounds,
    month_key,
    months_between,
    query,
)


@dataclass(frozen=True, slots=True)
class MonthTotals:
    month: str  # YYYY-MM
    income_cents: int
    expenses_cents: int  # positivo
    n_transactions: int

    @property
    def savings_cents(self) -> int:
        return self.income_cents - self.expenses_cents


@dataclass(frozen=True, slots=True)
class Baseline:
    """Media de los N meses anteriores y diferencia del mes frente a ella (céntimos)."""
    months: int  # meses realmente usados (menos de N si el historial es corto)
    average_cents: int
    diff_cents: int  # valor del mes − media


@dataclass(frozen=True, slots=True)
class Comparison:
    avg3: Baseline | None  # None si no hay ningún mes anterior con historial
    avg12: Baseline | None


@dataclass(frozen=True, slots=True)
class MonthSummary:
    year: int
    month: int
    income_cents: int
    expenses_cents: int
    savings_cents: int
    savings_rate: float | None  # ahorro / ingresos; None si no hay ingresos
    n_transactions: int
    income_vs: Comparison
    expenses_vs: Comparison
    savings_vs: Comparison


def monthly_totals(conn: sqlite3.Connection, desde: DateLike, hasta: DateLike,
                   cuentas: Sequence[int] | None = None) -> list[MonthTotals]:
    """Ingresos y gastos de cada mes del rango (los meses sin movimientos salen a cero).

    Ingreso = importe positivo; gasto = importe negativo (en positivo). Las devoluciones
    cuentan, pues, como ingreso. Las transferencias no cuentan (ni las de categoría «transferencia»
    ni los movimientos vinculados como transferencia entre cuentas). Los movimientos divididos
    suman sus partes y su resto (salvo las de transferencia) y cuentan una vez en `n_transactions`.
    """
    rows = query(
        conn,
        "substr(t.op_date, 1, 7) AS m, "
        "COALESCE(SUM(CASE WHEN t.amount_cents > 0 THEN t.amount_cents END), 0) AS inc, "
        "COALESCE(SUM(CASE WHEN t.amount_cents < 0 THEN -t.amount_cents END), 0) AS exp, "
        "COUNT(DISTINCT t.id) AS n",
        desde, hasta, cuentas, tail="GROUP BY m")
    by_month = {r["m"]: MonthTotals(r["m"], r["inc"], r["exp"], r["n"]) for r in rows}
    return [by_month.get(m, MonthTotals(m, 0, 0, 0)) for m in months_between(desde, hasta)]


def _baseline(values: list[int], current: int) -> Baseline | None:
    if not values:
        return None
    avg = round(Fraction(sum(values), len(values)))
    return Baseline(len(values), avg, current - avg)


def month_summary(conn: sqlite3.Connection, year: int, month: int,
                  cuentas: Sequence[int] | None = None) -> MonthSummary:
    """Resumen de un mes. La media de los 3 y 12 meses anteriores solo cuenta los meses desde
    el primer movimiento registrado (un mes vacío posterior sí cuenta como cero)."""
    py, pm = add_months(year, month, -12)
    first_day = f"{month_key(py, pm)}-01"
    last_day = month_bounds(year, month)[1]
    totals = {t.month: t for t in monthly_totals(conn, first_day, last_day, cuentas)}
    current = totals[month_key(year, month)]
    first = first_month_with_data(conn, cuentas)

    def history(n: int) -> list[MonthTotals]:
        keys = [month_key(*add_months(year, month, -k)) for k in range(1, n + 1)]
        return [totals[k] for k in keys if first is not None and k >= first]

    def compare(getter) -> Comparison:  # type: ignore[no-untyped-def]
        value = getter(current)
        return Comparison(*(_baseline([getter(t) for t in history(n)], value) for n in (3, 12)))

    income, expenses = current.income_cents, current.expenses_cents
    return MonthSummary(
        year=year, month=month, income_cents=income, expenses_cents=expenses,
        savings_cents=income - expenses,
        savings_rate=(income - expenses) / income if income > 0 else None,
        n_transactions=current.n_transactions,
        income_vs=compare(lambda t: t.income_cents),
        expenses_vs=compare(lambda t: t.expenses_cents),
        savings_vs=compare(lambda t: t.savings_cents),
    )


__all__ = ["Baseline", "Comparison", "MonthSummary", "MonthTotals", "month_summary",
           "monthly_totals"]
