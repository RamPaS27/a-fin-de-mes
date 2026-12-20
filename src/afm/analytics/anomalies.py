"""Anomalías de gasto: categorías que se disparan y movimientos individuales fuera de lo normal."""
from __future__ import annotations

import sqlite3
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from afm.analytics.common import (
    UNCATEGORIZED_COLOR,
    add_months,
    first_month_with_data,
    month_bounds,
    month_key,
    query,
    uncategorized_label,
)

HISTORY_MONTHS = 6  # meses anteriores para la media y σ de una categoría
MIN_HISTORY_MONTHS = 3  # menos meses de historial que esto y no se juzga
SIGMAS = 2.0
TRANSACTION_WINDOW_MONTHS = 12  # historial para la mediana de una categoría
MIN_CATEGORY_TRANSACTIONS = 3
MEDIAN_FACTOR = 3.0


@dataclass(frozen=True, slots=True)
class CategoryAnomaly:
    category_id: int | None  # categoría principal
    name: str
    color: str
    nature: str
    amount_cents: int  # gasto del mes
    mean_cents: int  # media de los meses anteriores
    threshold_cents: int  # media + 2σ
    excess_cents: int  # gasto − media


@dataclass(frozen=True, slots=True)
class TransactionAnomaly:
    transaction_id: int
    date: str
    concept: str
    category_id: int | None
    category_name: str
    amount_cents: int  # gasto, en positivo
    median_cents: int  # mediana de los gastos de su categoría
    ratio: float  # importe / mediana
    # Parte del movimiento dividido que es anómala (None si no está dividido o es el resto).
    # Un movimiento dividido se juzga por líneas: puede salir más de una vez.
    split_id: int | None = None


@dataclass(frozen=True, slots=True)
class Anomalies:
    categories: list[CategoryAnomaly] = field(default_factory=list)
    transactions: list[TransactionAnomaly] = field(default_factory=list)


def _category_anomalies(conn: sqlite3.Connection, year: int, month: int,
                        cuentas: Sequence[int] | None) -> list[CategoryAnomaly]:
    first = first_month_with_data(conn, cuentas)
    prior = [month_key(*add_months(year, month, -k)) for k in range(1, HISTORY_MONTHS + 1)]
    prior = [m for m in prior if first is not None and m >= first]
    if len(prior) < MIN_HISTORY_MONTHS:
        return []
    rows = query(
        conn, "substr(t.op_date, 1, 7) AS m, COALESCE(p.id, c.id) AS cid, "
        "COALESCE(p.name, c.name) AS name, COALESCE(p.color, c.color) AS color, "
        "COALESCE(p.nature, c.nature) AS nature, SUM(-t.amount_cents) AS total",
        f"{prior[-1]}-01", month_bounds(year, month)[1], cuentas, where="t.amount_cents < 0",
        tail="GROUP BY m, COALESCE(p.id, c.id)")
    current_key = month_key(year, month)
    info: dict[int | None, sqlite3.Row] = {}
    totals: dict[int | None, dict[str, int]] = defaultdict(dict)
    for r in rows:
        info[r["cid"]] = r
        totals[r["cid"]][r["m"]] = r["total"]

    out: list[CategoryAnomaly] = []
    for cid, by_month in totals.items():
        amount = by_month.get(current_key, 0)
        history = [by_month.get(m, 0) for m in prior]  # los meses sin gasto cuentan como 0
        mean = statistics.fmean(history)
        if amount <= 0 or mean <= 0:
            continue  # sin gasto este mes, o categoría sin historial con la que comparar
        threshold = mean + SIGMAS * statistics.stdev(history)
        if amount > threshold:
            r = info[cid]
            out.append(CategoryAnomaly(
                cid, r["name"] or uncategorized_label(), r["color"] or UNCATEGORIZED_COLOR,
                r["nature"] or "sin_clasificar", amount, round(mean), round(threshold),
                amount - round(mean)))
    out.sort(key=lambda a: -a.excess_cents)
    return out


def _transaction_anomalies(conn: sqlite3.Connection, year: int, month: int,
                           cuentas: Sequence[int] | None) -> list[TransactionAnomaly]:
    start_y, start_m = add_months(year, month, -TRANSACTION_WINDOW_MONTHS)
    first_day, last_day = month_bounds(year, month)
    rows = query(
        conn, "t.id AS id, t.split_id AS sid, t.op_date AS d, t.display_concept AS concept, "
        "-t.amount_cents AS amount, c.id AS cid, c.name AS cname",
        f"{month_key(start_y, start_m)}-01", last_day, cuentas, where="t.amount_cents < 0",
        tail="ORDER BY t.op_date, t.id, t.split_id")
    amounts: dict[int | None, list[int]] = defaultdict(list)
    for r in rows:
        amounts[r["cid"]].append(r["amount"])
    medians = {cid: statistics.median(v) for cid, v in amounts.items()
               if len(v) >= MIN_CATEGORY_TRANSACTIONS}

    out: list[TransactionAnomaly] = []
    for r in rows:
        median = medians.get(r["cid"])
        if r["d"] < first_day or median is None or median <= 0:
            continue
        if r["amount"] > MEDIAN_FACTOR * median:
            out.append(TransactionAnomaly(
                r["id"], r["d"], r["concept"], r["cid"], r["cname"] or uncategorized_label(),
                r["amount"], round(median), r["amount"] / median, r["sid"]))
    out.sort(key=lambda a: -a.ratio)
    return out


def detect_anomalies(conn: sqlite3.Connection, year: int, month: int,
                     cuentas: Sequence[int] | None = None) -> Anomalies:
    """Anomalías del mes.

    * Categorías principales (con sus subcategorías sumadas) cuyo gasto del mes supera la media más 2σ (desviación típica muestral) de los
      6 meses anteriores (los meses sin gasto cuentan como 0). Hace falta al menos 3 meses de
      historial y que la categoría haya gastado algo antes.
    * Gastos individuales que superan 3 veces la mediana de los gastos de su categoría en los
      12 meses anteriores y el propio mes (mínimo 3 gastos en la categoría exacta, sin
      agrupar las subcategorías en su principal). Las partes y el resto de un movimiento
      dividido cuentan como gastos sueltos, cada uno en su categoría.
    """
    return Anomalies(_category_anomalies(conn, year, month, cuentas),
                     _transaction_anomalies(conn, year, month, cuentas))
