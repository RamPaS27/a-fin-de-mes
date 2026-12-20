"""Informe de cierre de mes: reúne todos los cálculos para la vista de cierre."""
from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from afm.analytics.anomalies import Anomalies, detect_anomalies
from afm.analytics.common import add_months, month_bounds, month_key
from afm.analytics.recurring import RecurringCharge, detect_recurring
from afm.analytics.spending import (
    CategorySpend,
    ConceptSpend,
    NatureMonth,
    nature_breakdown,
    spend_by_category,
    top_concepts,
)
from afm.analytics.summary import MonthSummary, MonthTotals, month_summary, monthly_totals

TREND_MONTHS = 12
TOP_CONCEPTS = 10


@dataclass(frozen=True, slots=True)
class MonthCloseReport:
    year: int
    month: int
    summary: MonthSummary
    categories: list[CategorySpend]  # gasto del mes por categoría principal (con `children`)
    previous_categories: list[CategorySpend]  # ídem del mes anterior, para comparar
    nature: NatureMonth  # necesario / prescindible / sin clasificar del mes
    top_concepts: list[ConceptSpend]
    recurring: list[RecurringCharge]  # detectados con el historial hasta el fin del mes
    recurring_monthly_cost_cents: int
    anomalies: Anomalies
    trend: list[MonthTotals]  # ingresos y gastos de los últimos 12 meses (hasta este)


def month_close_report(conn: sqlite3.Connection, year: int, month: int,
                       cuentas: Sequence[int] | None = None) -> MonthCloseReport:
    first_day, last_day = month_bounds(year, month)
    py, pm = add_months(year, month, -1)
    prev_first, prev_last = month_bounds(py, pm)
    ty, tm = add_months(year, month, -(TREND_MONTHS - 1))
    recurring = detect_recurring(conn, 12, cuentas, hoy=date.fromisoformat(last_day))
    return MonthCloseReport(
        year=year, month=month,
        summary=month_summary(conn, year, month, cuentas),
        categories=spend_by_category(conn, first_day, last_day, cuentas),
        previous_categories=spend_by_category(conn, prev_first, prev_last, cuentas),
        nature=nature_breakdown(conn, first_day, last_day, cuentas)[0],
        top_concepts=top_concepts(conn, first_day, last_day, TOP_CONCEPTS, cuentas),
        recurring=recurring,
        recurring_monthly_cost_cents=sum(c.monthly_cost_cents for c in recurring),
        anomalies=detect_anomalies(conn, year, month, cuentas),
        trend=monthly_totals(conn, f"{month_key(ty, tm)}-01", last_day, cuentas),
    )
