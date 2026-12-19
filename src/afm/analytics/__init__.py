"""Cálculos de análisis (sin interfaz, todo en céntimos).

Todas las funciones reciben la conexión SQLite, excluyen los movimientos de categorías con
naturaleza «transferencia» y aceptan `cuentas` (ids de cuenta; ``None`` = todas).
"""
from afm.analytics.anomalies import Anomalies, CategoryAnomaly, TransactionAnomaly, detect_anomalies
from afm.analytics.export import export_month_close
from afm.analytics.recurring import (
    RecurringCharge,
    detect_recurring,
    exclude_recurring,
    include_recurring,
    list_recurring_exclusions,
    normalize_concept,
)
from afm.analytics.report import MonthCloseReport, month_close_report
from afm.analytics.spending import (
    CategoryBaselines,
    CategorySpend,
    ConceptSpend,
    MonthlySeries,
    NatureMonth,
    SeriesResult,
    category_averages,
    monthly_series,
    nature_breakdown,
    spend_by_category,
    top_concepts,
)
from afm.analytics.summary import (
    Baseline,
    Comparison,
    MonthSummary,
    MonthTotals,
    month_summary,
    monthly_totals,
)

__all__ = [
    "Anomalies", "Baseline", "CategoryAnomaly", "CategoryBaselines", "CategorySpend",
    "Comparison", "ConceptSpend", "MonthCloseReport", "MonthSummary", "MonthTotals",
    "MonthlySeries", "NatureMonth", "RecurringCharge", "SeriesResult", "TransactionAnomaly",
    "category_averages", "detect_anomalies", "detect_recurring", "exclude_recurring",
    "export_month_close", "include_recurring", "list_recurring_exclusions",
    "month_close_report", "month_summary", "monthly_series", "monthly_totals",
    "nature_breakdown", "normalize_concept", "spend_by_category", "top_concepts",
]
