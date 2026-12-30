"""Cálculos de análisis (sin interfaz, todo en céntimos).

Todas las funciones reciben la conexión SQLite, excluyen los movimientos de categorías con
naturaleza «transferencia» y los vinculados como transferencia entre cuentas (aunque tengan
otra categoría y se filtre una sola cuenta) y aceptan `cuentas` (ids de cuenta; ``None`` = todas).
"""
from afm.analytics.anomalies import Anomalies, CategoryAnomaly, TransactionAnomaly, detect_anomalies
from afm.analytics.export import export_month_close
from afm.analytics.fixed import Candidate, Occurrence, find_candidates, occurrences, suggest_links
from afm.analytics.forecast import Forecast, ForecastMonth, forecast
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
from afm.analytics.trends import (
    STABLE_MIN_CENTS,
    STABLE_SHARE,
    CategoryTrend,
    MetricTrend,
    TrendsResult,
    category_trends,
    linear_trend,
)

__all__ = [
    "STABLE_MIN_CENTS",
    "STABLE_SHARE",
    "Anomalies",
    "Baseline",
    "Candidate",
    "CategoryAnomaly",
    "CategoryBaselines",
    "CategorySpend",
    "CategoryTrend",
    "Comparison",
    "ConceptSpend",
    "Forecast",
    "ForecastMonth",
    "MetricTrend",
    "MonthCloseReport",
    "MonthSummary",
    "MonthTotals",
    "MonthlySeries",
    "NatureMonth",
    "Occurrence",
    "RecurringCharge",
    "SeriesResult",
    "TransactionAnomaly",
    "TrendsResult",
    "category_averages",
    "category_trends",
    "detect_anomalies",
    "detect_recurring",
    "exclude_recurring",
    "export_month_close",
    "find_candidates",
    "forecast",
    "include_recurring",
    "linear_trend",
    "list_recurring_exclusions",
    "month_close_report",
    "month_summary",
    "monthly_series",
    "monthly_totals",
    "nature_breakdown",
    "normalize_concept",
    "occurrences",
    "spend_by_category",
    "suggest_links",
    "top_concepts",
]
