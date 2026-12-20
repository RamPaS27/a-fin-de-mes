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
from afm.i18n import tr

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
    # Solo en las categorías principales con gasto en alguna subcategoría: una fila por
    # subcategoría (de mayor a menor gasto) y, al final, otra con lo asignado directamente a
    # la principal («{principal} (sin subcategoría)», con el id de la principal).
    children: tuple[CategorySpend, ...] = ()


def spend_by_category(conn: sqlite3.Connection, desde: DateLike, hasta: DateLike,
                      cuentas: Sequence[int] | None = None) -> list[CategorySpend]:
    """Gasto de cada categoría principal (con el de sus subcategorías sumado), de mayor a menor.

    Los movimientos sin categoría forman la fila «Sin categoría». El desglose por subcategoría
    de cada principal va en `children`; `share` de todas las filas es sobre el gasto total del
    rango. Un movimiento dividido reparte su gasto entre las categorías de sus partes y su resto;
    `n_transactions` cuenta los movimientos distintos con gasto en la fila.
    """
    rows = query(
        conn, "c.id AS cid, c.name AS name, c.color AS color, c.nature AS nature, "
        "p.id AS pid, p.name AS pname, p.color AS pcolor, p.nature AS pnature, "
        "SUM(-t.amount_cents) AS total, COUNT(DISTINCT t.id) AS n",
        desde, hasta, cuentas, where=_EXPENSE, tail="GROUP BY c.id")
    grand = sum(r["total"] for r in rows)
    # Movimientos distintos por principal (uno dividido entre dos subcategorías cuenta una vez).
    main_counts: dict[int | None, int] = {
        r["mid"]: r["n"] for r in query(
            conn, "COALESCE(p.id, c.id) AS mid, COUNT(DISTINCT t.id) AS n",
            desde, hasta, cuentas, where=_EXPENSE, tail="GROUP BY COALESCE(p.id, c.id)")}

    def share(total: int) -> float:
        return total / grand if grand else 0.0

    groups: dict[int | None, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        groups[r["pid"] if r["pid"] is not None else r["cid"]].append(r)

    out: list[CategorySpend] = []
    for main_id, members in groups.items():
        subs = [r for r in members if r["pid"] is not None]
        direct = [r for r in members if r["pid"] is None]  # a lo sumo una (la propia principal)
        if subs:
            first = subs[0]
            name, color, nature = first["pname"], first["pcolor"], first["pnature"]
        else:
            name, color, nature = direct[0]["name"], direct[0]["color"], direct[0]["nature"]
        total = sum(r["total"] for r in members)
        n = main_counts.get(main_id, 0)
        children: list[CategorySpend] = []
        if subs:
            children = [
                CategorySpend(r["cid"], r["name"], r["color"], r["nature"], r["total"], r["n"],
                              share(r["total"]))
                for r in sorted(subs, key=lambda r: (-r["total"], r["cid"]))]
            if direct:
                d = direct[0]
                children.append(CategorySpend(
                    main_id, tr("Análisis", "{} (sin subcategoría)").format(name), color,
                    nature or "sin_clasificar", d["total"], d["n"], share(d["total"])))
        out.append(CategorySpend(
            main_id, name or uncategorized_label(), color or UNCATEGORIZED_COLOR,
            nature or "sin_clasificar", total, n, share(total), tuple(children)))
    out.sort(key=lambda c: (-c.amount_cents, -1 if c.category_id is None else c.category_id))
    return out


@dataclass(frozen=True, slots=True)
class CategoryBaselines:
    """Gasto medio mensual de cada categoría en los meses anteriores a uno dado."""
    months: int  # meses realmente usados (menos de N si el historial es corto; 0 = sin historial)
    # categoría (None = sin categoría) → media; ausente = 0. Las principales llevan el gasto de
    # sus subcategorías sumado y cada subcategoría, el suyo directo (los ids son únicos).
    average_cents: dict[int | None, int]


def category_averages(conn: sqlite3.Connection, year: int, month: int, n: int = 3,
                      cuentas: Sequence[int] | None = None) -> CategoryBaselines:
    """Media mensual del gasto por categoría en los `n` meses anteriores al indicado.

    Devuelve la media de cada categoría principal (con sus subcategorías sumadas) y también la
    de cada subcategoría (solo su gasto directo).

    Igual que en `month_summary`, solo cuentan los meses desde el primer movimiento registrado
    (un mes posterior sin gasto en la categoría sí cuenta como cero).
    """
    first = first_month_with_data(conn, cuentas)
    prior = [month_key(*add_months(year, month, -k)) for k in range(1, n + 1)]
    used = [m for m in prior if first is not None and m >= first]
    if not used:
        return CategoryBaselines(0, {})
    rows = query(
        conn, "c.id AS cid, p.id AS pid, SUM(-t.amount_cents) AS total",
        month_bounds(int(min(used)[:4]), int(min(used)[5:]))[0],
        month_bounds(int(max(used)[:4]), int(max(used)[5:]))[1], cuentas,
        where=_EXPENSE, tail="GROUP BY c.id")
    totals: dict[int | None, int] = defaultdict(int)
    for r in rows:
        totals[r["cid"]] += r["total"]
        if r["pid"] is not None:
            totals[r["pid"]] += r["total"]
    return CategoryBaselines(
        len(used), {cid: round(Fraction(total, len(used))) for cid, total in totals.items()})


@dataclass(frozen=True, slots=True)
class MonthlySeries:
    key: int | str | None  # id de categoría (principal o subcategoría), naturaleza o 'total'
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
                   por: Literal["categoria", "subcategoria", "tipo", "total"] = "categoria",
                   cuentas: Sequence[int] | None = None) -> SeriesResult:
    """Gasto mensual del rango, agrupado por categoría principal, por subcategoría, por
    naturaleza o en total.

    ``por="categoria"`` suma cada subcategoría en su principal; ``por="subcategoria"`` agrupa
    por la categoría exacta y etiqueta las subcategorías «Padre › Hija». Las series de categoría
    salen ordenadas por gasto total (mayor primero); las de tipo, en el orden necesario /
    prescindible / sin clasificar.
    """
    if por not in ("categoria", "subcategoria", "tipo", "total"):
        raise ValueError(f"'por' inválido: {por!r}")
    months = months_between(desde, hasta)
    index = {m: i for i, m in enumerate(months)}
    rows = query(
        conn, "substr(t.op_date, 1, 7) AS m, c.id AS cid, c.name AS name, c.color AS color, "
        "c.nature AS nature, p.id AS pid, p.name AS pname, p.color AS pcolor, "
        "p.nature AS pnature, SUM(-t.amount_cents) AS total",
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
            sub = r["pid"] is not None
            key: int | str | None = r["pid"] if sub else r["cid"]
            name, color = (r["pname"], r["pcolor"]) if sub else (r["name"], r["color"])
            label, color = name or uncategorized_label(), color or UNCATEGORIZED_COLOR
        elif por == "subcategoria":
            key = r["cid"]
            label = r["name"] or uncategorized_label()
            if r["pid"] is not None:
                label = f"{r['pname']} › {label}"
            color = r["color"] or UNCATEGORIZED_COLOR
        elif por == "tipo":
            key = expense_nature(r["nature"])
            label, color = acc[key][0], acc[key][1]
        else:
            key, label, color = "total", "", ""
        values = acc.setdefault(key, (label, color, [0] * len(months)))[2]
        values[index[r["m"]]] += r["total"]
    series = [MonthlySeries(k, label, color, v) for k, (label, color, v) in acc.items()]
    if por in ("categoria", "subcategoria"):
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
        conn, "MIN(TRIM(t.display_concept)) AS concept, SUM(-t.amount_cents) AS total, "
        "COUNT(DISTINCT t.id) AS n",
        desde, hasta, cuentas, where=_EXPENSE,
        tail="GROUP BY fold(TRIM(t.display_concept)) "
             f"ORDER BY total DESC, concept LIMIT {max(int(n), 0)}")
    return [ConceptSpend(r["concept"], r["total"], r["n"]) for r in rows]
