"""Detección de gastos recurrentes (suscripciones, recibos, seguros…)."""
from __future__ import annotations

import re
import sqlite3
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from itertools import pairwise

from afm.analytics.common import (
    UNCATEGORIZED_COLOR,
    add_months_to_date,
    query,
    uncategorized_label,
)
from afm.db.connection import fold

MIN_OCCURRENCES = 3
MAX_AMOUNT_CV = 0.2  # coeficiente de variación (desv. típica / media) máximo del importe
PRICE_INCREASE_THRESHOLD = 0.05

# periodicidad → (mínimo, máximo) de días de la mediana de intervalos, ambos incluidos
PERIODS: dict[str, tuple[int, int]] = {
    "semanal": (6, 8),
    "mensual": (26, 35),
    "trimestral": (85, 95),
    "anual": (350, 380),
}
_PER_YEAR = {"semanal": 52, "mensual": 12, "trimestral": 4, "anual": 1}
_MONTHS_STEP = {"mensual": 1, "trimestral": 3, "anual": 12}


def normalize_concept(text: str) -> str:
    """Clave de agrupación: minúsculas, sin tildes, sin números, fechas ni signos."""
    s = re.sub(r"[^a-z]+", " ", fold(text))  # quita dígitos (y por tanto fechas) y puntuación
    return " ".join(w for w in s.split() if len(w) > 1)


@dataclass(frozen=True, slots=True)
class RecurringCharge:
    concept: str  # concepto mostrado del último cargo
    concept_key: str  # concepto normalizado (con `category_id`, identifica el grupo)
    category_id: int | None
    category_name: str
    color: str
    nature: str
    periodicity: str  # semanal | mensual | trimestral | anual
    occurrences: int
    average_cents: int
    monthly_cost_cents: int
    annual_cost_cents: int
    last_date: str
    last_amount_cents: int
    next_expected_date: str
    price_increased: bool  # el último cargo es más de un 5 % mayor que el anterior
    previous_amount_cents: int
    increase_pct: float  # variación del último cargo respecto al anterior (0,12 = +12 %)
    excluded: bool = False  # marcado «no recurrente» (solo sale con incluir_excluidos=True)


# ----------------------------------------------------------- exclusiones
def exclude_recurring(conn: sqlite3.Connection, concept_key: str, category_id: int | None) -> None:
    """Marca un grupo (concepto normalizado + categoría) como «no recurrente»."""
    conn.execute("INSERT OR IGNORE INTO recurring_exclusions (concept_key, category_id) VALUES (?, ?)",
                 (concept_key, category_id))


def include_recurring(conn: sqlite3.Connection, concept_key: str, category_id: int | None) -> None:
    """Quita la marca «no recurrente» de un grupo."""
    conn.execute("DELETE FROM recurring_exclusions WHERE concept_key = ? "
                 "AND COALESCE(category_id, 0) = COALESCE(?, 0)", (concept_key, category_id))


def list_recurring_exclusions(conn: sqlite3.Connection) -> set[tuple[str, int | None]]:
    return {(r["concept_key"], r["category_id"])
            for r in conn.execute("SELECT concept_key, category_id FROM recurring_exclusions")}


# -------------------------------------------------------------- detección
def _classify(median_days: float) -> str | None:
    for name, (lo, hi) in PERIODS.items():
        if lo <= median_days <= hi:
            return name
    return None


def _next_date(last: date, periodicity: str) -> date:
    if periodicity == "semanal":
        return last + timedelta(days=7)
    return add_months_to_date(last, _MONTHS_STEP[periodicity])


def detect_recurring(conn: sqlite3.Connection, historial_meses: int = 12,
                     cuentas: Sequence[int] | None = None, *, hoy: date | None = None,
                     incluir_excluidos: bool = False) -> list[RecurringCharge]:
    """Gastos que se repiten con una periodicidad regular e importe estable.

    Agrupa los gastos de los últimos `historial_meses` meses (hasta `hoy`, por defecto la fecha
    actual) por concepto normalizado y categoría. Un grupo es recurrente si tiene al menos 3
    apariciones (los cargos del mismo día se suman en una), la mediana de sus intervalos cae en
    una periodicidad (semanal 6-8 días, mensual 26-35, trimestral 85-95, anual 350-380) y el
    coeficiente de variación del importe es menor de 0,2. Para detectar cargos anuales hacen
    falta al menos unos 26 meses de historial. Las partes y el resto de un movimiento dividido
    cuentan cada una en el grupo de su categoría. Devuelve los grupos de mayor a menor coste
    anual.
    """
    today = hoy or date.today()
    start = add_months_to_date(today, -historial_meses)
    rows = query(
        conn, "t.op_date AS d, -t.amount_cents AS amount, t.display_concept AS concept, "
        "c.id AS cid, c.name AS cname, c.color AS color, c.nature AS nature",
        start, today, cuentas, where="t.amount_cents < 0", tail="ORDER BY t.op_date, t.id")
    excluded = list_recurring_exclusions(conn)

    groups: dict[tuple[str, int | None], list] = defaultdict(list)
    for r in rows:
        key = normalize_concept(r["concept"])
        if key:
            groups[(key, r["cid"])].append(r)

    found: list[RecurringCharge] = []
    for (key, cid), items in groups.items():
        is_excluded = (key, cid) in excluded
        if is_excluded and not incluir_excluidos:
            continue
        by_day: dict[str, int] = defaultdict(int)  # varios cargos el mismo día = uno
        for r in items:
            by_day[r["d"]] += r["amount"]
        if len(by_day) < MIN_OCCURRENCES:
            continue
        days = [date.fromisoformat(d) for d in by_day]  # ya ordenados por fecha
        amounts = list(by_day.values())
        median_days = statistics.median((b - a).days for a, b in pairwise(days))
        periodicity = _classify(median_days)
        if periodicity is None:
            continue
        mean = Fraction(sum(amounts), len(amounts))  # exacto: el dinero no pasa por float
        if statistics.pstdev(amounts) / float(mean) >= MAX_AMOUNT_CV:
            continue
        avg = round(mean)
        per_year = _PER_YEAR[periodicity]
        last_amount, prev_amount = amounts[-1], amounts[-2]
        increase = last_amount / prev_amount - 1
        last_row = items[-1]
        found.append(RecurringCharge(
            concept=last_row["concept"], concept_key=key, category_id=cid,
            category_name=last_row["cname"] or uncategorized_label(),
            color=last_row["color"] or UNCATEGORIZED_COLOR,
            nature=last_row["nature"] or "sin_clasificar", periodicity=periodicity,
            occurrences=len(amounts), average_cents=avg,
            monthly_cost_cents=round(mean * per_year / 12),
            annual_cost_cents=round(mean * per_year),
            last_date=days[-1].isoformat(), last_amount_cents=last_amount,
            next_expected_date=_next_date(days[-1], periodicity).isoformat(),
            price_increased=increase > PRICE_INCREASE_THRESHOLD,
            previous_amount_cents=prev_amount, increase_pct=increase, excluded=is_excluded))
    found.sort(key=lambda c: (-c.annual_cost_cents, c.concept_key))
    return found
