"""Tendencias por categoría y de ahorro: media reciente frente a la anterior y pendiente."""
from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from fractions import Fraction

from afm.analytics.common import (
    DateLike,
    expense_nature,
    first_month_with_data,
    months_between,
)
from afm.analytics.spending import monthly_series
from afm.analytics.summary import monthly_totals

#: Una variación menor que este porcentaje de la media anterior se considera «estable»…
STABLE_SHARE = 0.10
#: …o menor que esta cantidad (céntimos), lo que sea mayor.
STABLE_MIN_CENTS = 500


def linear_trend(values: Sequence[int]) -> tuple[Fraction, Fraction]:
    """Recta de mínimos cuadrados sobre x = 0…n−1: (pendiente, ordenada en el origen)."""
    n = len(values)
    if n < 2:
        return Fraction(0), Fraction(values[0] if n else 0)
    sx = n * (n - 1) // 2
    sxx = (n - 1) * n * (2 * n - 1) // 6
    sy = sum(values)
    sxy = sum(i * v for i, v in enumerate(values))
    slope = Fraction(n * sxy - sx * sy, n * sxx - sx * sx)
    return slope, (Fraction(sy) - slope * sx) / n


@dataclass(frozen=True, slots=True)
class MetricTrend:
    recent_avg_cents: int
    previous_avg_cents: int | None  # None = sin meses anteriores con historial
    diff_cents: int | None  # reciente − anterior
    change: float | None  # diff / anterior; None si anterior es 0 o no hay historial
    slope_cents: int  # céntimos por mes en todo el rango
    direction: str | None  # "sube", "baja", "estable", "nueva" o None


def _average(values: Sequence[int]) -> int:
    return round(Fraction(sum(values), len(values)))


def metric_trend(values: Sequence[int], recent_idx: Sequence[int],
                 previous_idx: Sequence[int]) -> MetricTrend:
    """Tendencia de una serie mensual dadas las posiciones de las ventanas reciente y anterior."""
    recent = _average([values[i] for i in recent_idx]) if recent_idx else 0
    slope = round(linear_trend(values)[0])
    if not previous_idx:
        return MetricTrend(recent, None, None, None, slope, None)
    previous = _average([values[i] for i in previous_idx])
    diff = recent - previous
    change = diff / previous if previous else None
    if previous == 0:
        direction = "nueva" if recent > 0 else "estable"
    elif recent == 0:
        direction = "baja"
    elif abs(diff) < max(STABLE_SHARE * abs(previous), STABLE_MIN_CENTS):
        direction = "estable"
    else:
        direction = "sube" if diff > 0 else "baja"
    return MetricTrend(recent, previous, diff, change, slope, direction)


@dataclass(frozen=True, slots=True)
class CategoryTrend:
    category_id: int | None  # None = sin categoría
    name: str
    color: str
    nature: str
    values_cents: list[int]  # alineados con `TrendsResult.months`
    trend: MetricTrend


@dataclass(frozen=True, slots=True)
class TrendsResult:
    months: list[str]
    recent_months: list[str]
    previous_months: list[str]
    categories: list[CategoryTrend] = field(default_factory=list)
    income: MetricTrend = None  # type: ignore[assignment]
    expenses: MetricTrend = None  # type: ignore[assignment]
    savings: MetricTrend = None  # type: ignore[assignment]
    savings_rate_recent: float | None = None
    savings_rate_previous: float | None = None
    #: Series de las subcategorías con gasto (con la etiqueta «Padre › Hija»).
    subcategories: list[CategoryTrend] = field(default_factory=list)


def _rate(income: int, savings: int) -> float | None:
    return savings / income if income > 0 else None


def category_trends(conn: sqlite3.Connection, desde: DateLike, hasta: DateLike,
                    cuentas: Sequence[int] | None = None, recientes: int = 3) -> TrendsResult:
    """Tendencia del gasto por categoría principal (en `categories`), por subcategoría (en
    `subcategories`) y de ingresos, gastos y ahorro en el rango.

    Los meses recientes son los últimos `recientes`; los anteriores, el resto del rango desde
    el primer movimiento (los meses previos a él no cuentan como cero).
    """
    months = months_between(desde, hasta)
    n_recent = min(max(recientes, 0), len(months))
    recent_idx = list(range(len(months) - n_recent, len(months)))
    first = first_month_with_data(conn, cuentas)
    previous_idx = [i for i in range(len(months) - n_recent)
                    if first is not None and months[i] >= first]

    natures = {r["id"]: r["nature"] for r in conn.execute("SELECT id, nature FROM categories")}
    parents = {r["id"]: r["parent_id"] for r in conn.execute("SELECT id, parent_id FROM categories")}

    def build(por: str, only_children: bool) -> list[CategoryTrend]:
        out = []
        for s in monthly_series(conn, desde, hasta, por, cuentas).series:  # type: ignore[arg-type]
            if s.total_cents <= 0:
                continue
            cid = s.key if isinstance(s.key, int) else None
            if only_children and parents.get(cid) is None:
                continue
            out.append(CategoryTrend(
                cid, s.label, s.color, expense_nature(natures.get(cid)), s.values_cents,
                metric_trend(s.values_cents, recent_idx, previous_idx)))
        out.sort(key=lambda c: (c.trend.diff_cents is None, -(c.trend.diff_cents or 0), c.name))
        return out

    cats = build("categoria", False)
    subs = build("subcategoria", True)

    totals = monthly_totals(conn, desde, hasta, cuentas)
    inc = [t.income_cents for t in totals]
    exp = [t.expenses_cents for t in totals]
    sav = [t.savings_cents for t in totals]

    def rate(idx: list[int]) -> float | None:
        return _rate(sum(inc[i] for i in idx), sum(sav[i] for i in idx)) if idx else None

    return TrendsResult(
        months, [months[i] for i in recent_idx], [months[i] for i in previous_idx], cats,
        metric_trend(inc, recent_idx, previous_idx), metric_trend(exp, recent_idx, previous_idx),
        metric_trend(sav, recent_idx, previous_idx), rate(recent_idx), rate(previous_idx), subs)


__all__ = [
    "STABLE_MIN_CENTS",
    "STABLE_SHARE",
    "CategoryTrend",
    "MetricTrend",
    "TrendsResult",
    "category_trends",
    "linear_trend",
]
