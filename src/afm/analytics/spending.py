"""Gasto por categoría, series mensuales, reparto por naturaleza y conceptos principales."""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Literal

from afm.analytics.common import (
    EXPENSE_NATURES,
    NATURE_COLORS,
    UNCATEGORIZED_COLOR,
    DateLike,
    add_months,
    expense_nature,
    first_month_with_data,
    month_bounds,
    month_key,
    months_between,
    nature_label,
    query,
    uncategorized_label,
)

_EXPENSE = "t.amount_cents < 0"


@dataclass(frozen=True, slots=True)
class CategorySpend:
    category_id: int | None  # None = sin categoría
    name: str
    color: str
    nature: str  # naturaleza de la categoría ('sin_clasificar' si no tiene categoría)
    amount_cents: int  # gasto, en positivo
    n_transactions: int
    share: float  # fracción del gasto total del rango


def spend_by_category(conn: sqlite3.Connection, desde: DateLike, hasta: DateLike,
                      cuentas: Sequence[int] | None = None) -> list[CategorySpend]:
    """Gasto de cada categoría (por categoría directa, sin sumar subcategorías), de mayor a menor."""
    rows = query(
        conn, "c.id AS cid, c.name AS name, c.color AS color, c.nature AS nature, "
        "SUM(-t.amount_cents) AS total, COUNT(*) AS n",
        desde, hasta, cuentas, where=_EXPENSE, tail="GROUP BY c.id ORDER BY total DESC, c.id")
    grand = sum(r["total"] for r in rows)
    return [
        CategorySpend(
            r["cid"], r["name"] or uncategorized_label(), r["color"] or UNCATEGORIZED_COLOR,
            r["nature"] or "sin_clasificar", r["total"], r["n"],
            r["total"] / grand if grand else 0.0)
        for r in rows
    ]


@dataclass(frozen=True, slots=True)
class CategoryBaselines:
    """Gasto medio mensual de cada categoría en los meses anteriores a uno dado."""
    months: int  # meses realmente usados (menos de N si el historial es corto; 0 = sin historial)
    average_cents: dict[int | None, int]  # categoría (None = sin categoría) → media; ausente = 0


def category_averages(conn: sqlite3.Connection, year: int, month: int, n: int = 3,
                      cuentas: Sequence[int] | None = None) -> CategoryBaselines:
    """Media mensual del gasto por categoría en los `n` meses anteriores al indicado.

    Igual que en `month_summary`, solo cuentan los meses desde el primer movimiento registrado
    (un mes posterior sin gasto en la categoría sí cuenta como cero).
    """
    first = first_month_with_data(conn, cuentas)
    prior = [month_key(*add_months(year, month, -k)) for k in range(1, n + 1)]
    used = [m for m in prior if first is not None and m >= first]
    if not used:
        return CategoryBaselines(0, {})
    rows = query(
        conn, "c.id AS cid, SUM(-t.amount_cents) AS total",
        month_bounds(int(min(used)[:4]), int(min(used)[5:]))[0],
        month_bounds(int(max(used)[:4]), int(max(used)[5:]))[1], cuentas,
        where=_EXPENSE, tail="GROUP BY c.id")
    totals: dict[int | None, int] = defaultdict(int)
    for r in rows:
        totals[r["cid"]] += r["total"]
    return CategoryBaselines(
        len(used), {cid: round(Fraction(total, len(used))) for cid, total in totals.items()})


@dataclass(frozen=True, slots=True)
class MonthlySeries:
    key: int | str | None  # id de categoría, naturaleza o 'total'
    label: str
    color: str
    values_cents: list[int]  # alineados con `SeriesResult.months`

    @property
    def total_cents(self) -> int:
        return sum(self.values_cents)


@dataclass(frozen=True, slots=True)
class SeriesResult:
    months: list[str]  # YYYY-MM, todos los del rango
    series: list[MonthlySeries] = field(default_factory=list)


def monthly_series(conn: sqlite3.Connection, desde: DateLike, hasta: DateLike,
                   por: Literal["categoria", "tipo", "total"] = "categoria",
                   cuentas: Sequence[int] | None = None) -> SeriesResult:
    """Gasto mensual del rango, agrupado por categoría, por naturaleza o en total.

    Las series de categoría salen ordenadas por gasto total (mayor primero); las de tipo, en
    el orden necesario / prescindible / sin clasificar.
    """
    if por not in ("categoria", "tipo", "total"):
        raise ValueError(f"'por' inválido: {por!r}")
    months = months_between(desde, hasta)
    index = {m: i for i, m in enumerate(months)}
    rows = query(
        conn, "substr(t.op_date, 1, 7) AS m, c.id AS cid, c.name AS name, c.color AS color, "
        "c.nature AS nature, SUM(-t.amount_cents) AS total",
        desde, hasta, cuentas, where=_EXPENSE, tail="GROUP BY m, c.id")

    # clave → [etiqueta, color, valores]
    acc: dict[int | str | None, tuple[str, str, list[int]]] = {}
    if por == "tipo":
        for n in EXPENSE_NATURES:
            acc[n] = (nature_label(n), NATURE_COLORS[n], [0] * len(months))
    elif por == "total":
        acc["total"] = ("", "#455A64", [0] * len(months))
    for r in rows:
        if por == "categoria":
            key: int | str | None = r["cid"]
            label, color = r["name"] or uncategorized_label(), r["color"] or UNCATEGORIZED_COLOR
        elif por == "tipo":
            key = expense_nature(r["nature"])
            label, color = acc[key][0], acc[key][1]
        else:
            key, label, color = "total", "", ""
        values = acc.setdefault(key, (label, color, [0] * len(months)))[2]
        values[index[r["m"]]] += r["total"]
    series = [MonthlySeries(k, label, color, v) for k, (label, color, v) in acc.items()]
    if por == "categoria":
        series.sort(key=lambda s: -s.total_cents)
    return SeriesResult(months, series)


@dataclass(frozen=True, slots=True)
class NatureMonth:
    month: str
    necesario_cents: int
    prescindible_cents: int
    sin_clasificar_cents: int

    @property
    def total_cents(self) -> int:
        return self.necesario_cents + self.prescindible_cents + self.sin_clasificar_cents


def nature_breakdown(conn: sqlite3.Connection, desde: DateLike, hasta: DateLike,
                     cuentas: Sequence[int] | None = None) -> list[NatureMonth]:
    """Gasto necesario, prescindible y sin clasificar de cada mes del rango.

    Los gastos sin categoría o con una categoría que no es necesaria ni prescindible cuentan
    como «sin clasificar».
    """
    result = monthly_series(conn, desde, hasta, "tipo", cuentas)
    by_key = {s.key: s.values_cents for s in result.series}
    return [
        NatureMonth(m, by_key["necesario"][i], by_key["prescindible"][i],
                    by_key["sin_clasificar"][i])
        for i, m in enumerate(result.months)
    ]


@dataclass(frozen=True, slots=True)
class ConceptSpend:
    concept: str  # concepto mostrado (editado si lo hay, si no el original)
    amount_cents: int  # gasto total, en positivo
    n_transactions: int


def top_concepts(conn: sqlite3.Connection, desde: DateLike, hasta: DateLike, n: int = 10,
                 cuentas: Sequence[int] | None = None) -> list[ConceptSpend]:
    """Los `n` conceptos con más gasto, agrupados por concepto mostrado (sin distinguir
    mayúsculas ni tildes)."""
    rows = query(
        conn, "MIN(TRIM(t.display_concept)) AS concept, SUM(-t.amount_cents) AS total, COUNT(*) AS n",
        desde, hasta, cuentas, where=_EXPENSE,
        tail="GROUP BY fold(TRIM(t.display_concept)) "
             f"ORDER BY total DESC, concept LIMIT {max(int(n), 0)}")
    return [ConceptSpend(r["concept"], r["total"], r["n"]) for r in rows]
