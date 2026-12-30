"""Página «Análisis»: cierre de mes, tendencias, recurrentes, necesario vs prescindible y top gastos.

Los gráficos usan ``PySide6.QtCharts`` (ver `afm.ui.charts` para lo que hay que incluir al empaquetar).
La página no ejecuta SQL: abre una conexión con `open_db` y llama a `afm.analytics`.

Arriba hay un selector común de mes, de rango (cuántos meses, hasta el mes elegido, abarcan las
pestañas de tendencias) y de cuentas. Al hacer clic en una porción del donut o en una barra de
categoría o de concepto, la página emite `view_transactions_requested` con un `TransactionsRequest`
y la ventana principal abre Movimientos filtrado por esa categoría (o concepto) y ese periodo. Las
barras de «necesario / prescindible» no se pueden abrir: Movimientos no filtra por tipo de gasto.
"""
from __future__ import annotations

import html
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from PySide6.QtCharts import QChartView
from PySide6.QtCore import QEvent, QLocale, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedLayout,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from afm.analytics import (
    CategoryBaselines,
    MonthCloseReport,
    NatureMonth,
    RecurringCharge,
    SeriesResult,
    TrendsResult,
    category_averages,
    category_trends,
    detect_recurring,
    exclude_recurring,
    export_month_close,
    forecast,
    include_recurring,
    linear_trend,
    month_close_report,
    monthly_series,
    monthly_totals,
    nature_breakdown,
    top_concepts,
)
from afm.analytics.common import (
    add_months,
    first_month_with_data,
    last_month_with_data,
    month_bounds,
    month_key,
    nature_label,
)
from afm.analytics.fixed import status_label
from afm.analytics.forecast import Forecast
from afm.analytics.report import TOP_CONCEPTS
from afm.analytics.summary import Baseline, Comparison
from afm.db import services
from afm.db.models import Account
from afm.i18n import format_date, format_money
from afm.ui import messages
from afm.ui.charts import (
    Bar,
    BarGroup,
    ChartPanel,
    ChartTheme,
    Slice,
    build_category_columns,
    build_donut,
    build_forecast_chart,
    build_savings_line,
    build_stacked_months,
    build_top_bars,
    fold_series,
    format_percent,
    month_name,
    month_short,
    month_title,
)
from afm.ui.dbaccess import open_db
from afm.ui.icons import color_dot_icon, icon, sparkline_icon
from afm.ui.theme import current_theme, theme_manager
from afm.ui.widgets.buttons import make_button, page_header

ALL_CATEGORIES = "all"  # dato del selector de categoría de «Tendencias»
UNCATEGORIZED = "none"
RANGE_CHOICES = (6, 12, 24, 36)  # meses del selector de rango
DEFAULT_RANGE = 12
SPIKE_ARROWS = {1: "▲", -1: "▼", 0: "＝"}
RECENT_MONTHS = 3  # ventana «reciente» de las tendencias por categoría
SPARK_SIZE = QSize(72, 18)
EXACT_ROLE = Qt.UserRole + 1  # fila «(sin subcategoría)»: solo lo asignado a la principal
SUMMARY_LIMIT = 3  # categorías que se nombran en «Gastas más/menos en»


# ------------------------------------------------------------------ peticiones
@dataclass(frozen=True, slots=True)
class TransactionsRequest:
    """Filtro con el que abrir Movimientos desde un gráfico."""

    date_from: str
    date_to: str
    category_id: int | None = None
    uncategorized: bool = False
    text: str | None = None
    account_id: int | None = None
    kind: str | None = "expense"
    exact_category: bool = False  # True: solo la categoría, sin sus subcategorías

    def as_kwargs(self) -> dict[str, Any]:
        """Argumentos para `TransactionsPage.show_filtered`."""
        return {"category_id": self.category_id, "uncategorized": self.uncategorized,
                "date_from": self.date_from, "date_to": self.date_to, "text": self.text,
                "account_id": self.account_id, "kind": self.kind,
                "exact_category": self.exact_category}


# ------------------------------------------------------------------ formatos
def signed_money(cents: int) -> str:
    return ("+" if cents > 0 else "") + format_money(cents)


def sign_of(value: float) -> int:
    return (value > 0) - (value < 0)


def delta_html(text: str, direction: int, up_is_good: bool, theme: ChartTheme) -> str:
    """«▲ +12,00 €» coloreado (verde = mejor, rojo = peor); la flecha y el signo llevan el sentido
    aunque no se distingan los colores."""
    if direction == 0:
        color = theme.text_secondary
    else:
        color = theme.good if (direction > 0) == up_is_good else theme.bad
    return f'<span style="color:{color}">{SPIKE_ARROWS[direction]} {html.escape(text)}</span>'


def _percent_points(fraction: float) -> str:
    """0,032 → «+3,2 pp» (puntos porcentuales)."""
    pts = QLocale().toString(fraction * 100, "f", 1)
    return ("+" if fraction > 0 else "") + pts + "\u00a0pp"


def _line_of(values: list[int]) -> tuple[float, float]:
    """Recta de tendencia (pendiente, ordenada) de una serie mensual."""
    slope, intercept = linear_trend(values)
    return float(slope), float(intercept)


def _scroll(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    area.setWidget(widget)
    return area


def _item(text: str = "", *, right: bool = False, icon: QIcon | None = None,
          color: str | None = None, data: Any = None, bold: bool = False) -> QTableWidgetItem:
    it = QTableWidgetItem(text)
    it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
    if right:
        it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
    if icon is not None:
        it.setIcon(icon)
    if color:
        it.setForeground(QColor(color))
    if bold:
        font = it.font()
        font.setBold(True)
        it.setFont(font)
    if data is not None:
        it.setData(Qt.UserRole, data)
    return it


def _table(headers: list[str], stretch: int = 0) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setAlternatingRowColors(True)
    table.verticalHeader().hide()
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeToContents)
    header.setSectionResizeMode(stretch, QHeaderView.Stretch)
    return table


# ------------------------------------------------------------ selector de cuentas
class AccountFilter(QToolButton):
    """Botón con un menú de casillas para elegir las cuentas (todas por defecto)."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setPopupMode(QToolButton.InstantPopup)
        self._menu = QMenu(self)
        self.setMenu(self._menu)
        self._accounts: list[Account] = []
        self._checked: set[int] | None = None  # None = todas
        self._all_action: QAction | None = None
        self._actions: dict[int, QAction] = {}
        self._rebuild()

    def selected(self) -> list[int] | None:
        """Ids de las cuentas elegidas, o None si están todas."""
        return None if self._checked is None else sorted(self._checked)

    def set_accounts(self, accounts: list[Account]) -> None:
        """Actualiza la lista de cuentas conservando la elección (sin emitir `changed`)."""
        if [(a.id, a.name) for a in accounts] == [(a.id, a.name) for a in self._accounts]:
            return
        self._accounts = list(accounts)
        if self._checked is not None:
            self._checked &= {a.id for a in accounts}
            if not self._checked or len(self._checked) == len(accounts):
                self._checked = None
        self._rebuild()

    def select(self, ids: list[int] | None) -> None:
        """Elige las cuentas (None = todas) y emite `changed`."""
        wanted = None if ids is None else {i for i in ids if i in {a.id for a in self._accounts}}
        if wanted is not None and (not wanted or len(wanted) == len(self._accounts)):
            wanted = None
        if wanted != self._checked:
            self._checked = wanted
            self._rebuild()
            self.changed.emit()

    def _rebuild(self) -> None:
        self._menu.clear()
        self._actions.clear()
        self._all_action = self._menu.addAction(self.tr("Todas las cuentas"))
        self._all_action.setCheckable(True)
        self._all_action.setChecked(self._checked is None)
        self._all_action.triggered.connect(lambda: self.select(None))
        self._menu.addSeparator()
        for a in self._accounts:
            action = self._menu.addAction(a.name)
            action.setCheckable(True)
            action.setChecked(self._checked is None or a.id in self._checked)
            action.triggered.connect(lambda checked, acc_id=a.id: self._toggle(acc_id, checked))
            self._actions[a.id] = action
        if self._checked is None:
            text = self.tr("Todas las cuentas")
        elif len(self._checked) == 1:
            text = next(a.name for a in self._accounts if a.id in self._checked)
        else:
            text = self.tr("%n cuenta(s)", None, len(self._checked))
        self.setText(text)

    def _toggle(self, account_id: int, checked: bool) -> None:
        current = {a.id for a in self._accounts} if self._checked is None else set(self._checked)
        current.add(account_id) if checked else current.discard(account_id)
        self.select(sorted(current))


# --------------------------------------------------------------- tarjetas
class StatCard(QFrame):
    """Tarjeta con un título, una cifra y la diferencia frente a las medias de 3 y 12 meses."""

    def __init__(self, title: str) -> None:
        super().__init__()
        self.setFrameShape(QFrame.StyledPanel)
        self.title_label = QLabel(title)
        self.value_label = QLabel("—")
        font = self.value_label.font()
        font.setPointSize(font.pointSize() + 8)
        font.setBold(True)
        self.value_label.setFont(font)
        self.delta3_label = QLabel()
        self.delta12_label = QLabel()
        for lbl in (self.delta3_label, self.delta12_label):
            lbl.setTextFormat(Qt.RichText)
        layout = QVBoxLayout(self)
        for w in (self.title_label, self.value_label, self.delta3_label, self.delta12_label):
            layout.addWidget(w)

    def set_values(self, value: str, delta3: str, delta12: str) -> None:
        self.value_label.setText(value)
        self.delta3_label.setText(delta3)
        self.delta12_label.setText(delta12)


# ------------------------------------------------------------------- página
class AnalysisPage(QWidget):
    """Análisis con gráficos. Los gráficos se rehacen al cambiar mes, rango o cuentas."""

    view_transactions_requested = Signal(object)  # TransactionsRequest

    def __init__(self, db_path: Path | str | None = None, *,
                 today: Callable[[], date] = date.today) -> None:
        super().__init__()
        self.title = self.tr("Análisis")
        self._db_path = db_path
        self._today = today
        self._building = True
        self._refreshing = False
        self._month_initialized = False
        self._report: MonthCloseReport | None = None
        self._theme = ChartTheme.from_palette(self.palette())
        self._recurring: list[RecurringCharge] = []
        self._forecast_months = 12  # meses de la previsión

        heading = page_header(self.title, "chart-pie")

        # --- selector común
        t = self._today()
        self.prev_button = QToolButton()
        self.prev_button.setIcon(icon("chevron-left"))
        self.prev_button.setToolTip(self.tr("Mes anterior"))
        self.next_button = QToolButton()
        self.next_button.setIcon(icon("chevron-right"))
        self.next_button.setToolTip(self.tr("Mes siguiente"))
        self.month_combo = QComboBox()
        for m in range(1, 13):
            self.month_combo.addItem(month_name(m), m)
        self.month_combo.setCurrentIndex(t.month - 1)
        self.year_spin = QSpinBox()
        self.year_spin.setRange(1990, 2100)
        self.year_spin.setValue(t.year)
        self.range_combo = QComboBox()
        for n in RANGE_CHOICES:
            self.range_combo.addItem(self.tr("Últimos %n meses", None, n), n)
        self.range_combo.setCurrentIndex(RANGE_CHOICES.index(DEFAULT_RANGE))
        self.accounts_button = AccountFilter()
        self.period_label = QLabel()

        bar = QHBoxLayout()
        bar.addWidget(QLabel(self.tr("Mes:")))
        for w in (self.prev_button, self.month_combo, self.year_spin, self.next_button):
            bar.addWidget(w)
        bar.addSpacing(12)
        bar.addWidget(QLabel(self.tr("Rango:")))
        bar.addWidget(self.range_combo)
        bar.addSpacing(12)
        bar.addWidget(QLabel(self.tr("Cuentas:")))
        bar.addWidget(self.accounts_button)
        bar.addStretch(1)
        bar.addWidget(self.period_label)

        # --- pestañas
        self.tabs = QTabWidget()
        self._build_close_tab()
        self._build_trends_tab()
        self._build_forecast_tab()
        self._build_recurring_tab()
        self._build_nature_tab()
        self._build_top_tab()

        self.empty_label = QLabel(self.tr(
            "Todavía no hay movimientos que analizar.\n"
            "Importa un extracto bancario en «Importar» y aquí verás tus gráficos."))
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setWordWrap(True)
        body = QWidget()
        self._body = QStackedLayout(body)
        self._body.addWidget(self.tabs)
        self._body.addWidget(self.empty_label)

        layout = QVBoxLayout(self)
        layout.addWidget(heading)
        layout.addLayout(bar)
        layout.addWidget(body, 1)

        self.prev_button.clicked.connect(lambda: self.shift_month(-1))
        self.next_button.clicked.connect(lambda: self.shift_month(1))
        self.month_combo.currentIndexChanged.connect(self._selection_changed)
        self.year_spin.valueChanged.connect(self._selection_changed)
        self.range_combo.currentIndexChanged.connect(self._selection_changed)
        self.accounts_button.changed.connect(self._selection_changed)
        theme_manager().theme_changed.connect(self._theme_changed)

        self._building = False
        self.refresh()

    # ----------------------------------------------------------- selección
    def selected_month(self) -> tuple[int, int]:
        return self.year_spin.value(), self.month_combo.currentData()

    def set_month(self, year: int, month: int) -> None:
        self._month_initialized = True
        self._building = True
        self.year_spin.setValue(year)
        self.month_combo.setCurrentIndex(month - 1)
        self._building = False
        self.refresh()

    def shift_month(self, delta: int) -> None:
        y, m = self.selected_month()
        self.set_month(*add_months(y, m, delta))

    def range_months(self) -> int:
        return self.range_combo.currentData()

    def selected_accounts(self) -> list[int] | None:
        return self.accounts_button.selected()

    def _selection_changed(self, *_args: Any) -> None:
        if not self._building:
            self._month_initialized = True
            self.refresh()

    def _range_bounds(self) -> tuple[str, str]:
        y, m = self.selected_month()
        sy, sm = add_months(y, m, -(self.range_months() - 1))
        return f"{month_key(sy, sm)}-01", month_bounds(y, m)[1]

    def _trends_until(self, hasta: str) -> tuple[str, bool]:
        """Fin de la ventana de comparación y si deja fuera el mes en curso: un mes a medias
        haría parecer que todo baja, así que se compara hasta el mes anterior."""
        today = self._today()
        year, month = self.selected_month()
        if (today.year, today.month) == (year, month) and today < date.fromisoformat(hasta):
            return month_bounds(*add_months(year, month, -1))[1], True
        return hasta, False

    def _request(self, *, key: int | str | None = None, month: str | None = None,
                 text: str | None = None, exact: bool = False) -> TransactionsRequest:
        """Petición de Movimientos para una categoría (id, «sin categoría» o None) y un mes
        (``YYYY-MM``; None = el rango completo)."""
        if month:
            first, last = month_bounds(int(month[:4]), int(month[5:]))
        else:
            first, last = self._range_bounds()
        accounts = self.selected_accounts()
        return TransactionsRequest(
            first, last, category_id=key if isinstance(key, int) else None,
            uncategorized=key == UNCATEGORIZED, text=text, exact_category=exact,
            account_id=accounts[0] if accounts and len(accounts) == 1 else None)

    def _emit(self, request: TransactionsRequest) -> None:
        self.view_transactions_requested.emit(request)

    # ------------------------------------------------------- construcción
    def _build_close_tab(self) -> None:
        self.income_card = StatCard(self.tr("Ingresos"))
        self.expenses_card = StatCard(self.tr("Gastos"))
        self.savings_card = StatCard(self.tr("Ahorro"))
        self.rate_card = StatCard(self.tr("Tasa de ahorro"))
        cards = QHBoxLayout()
        for c in (self.income_card, self.expenses_card, self.savings_card, self.rate_card):
            cards.addWidget(c)

        self.export_button = make_button(self.tr("Exportar cierre a Excel"), "file-spreadsheet", role="primary")
        self.export_status = QLabel()
        self.export_button.clicked.connect(self.export_close)
        top = QHBoxLayout()
        top.addWidget(self.export_status, 1)
        top.addWidget(self.export_button)

        self.donut = ChartPanel(min_height=300)
        self.donut.setMinimumWidth(320)
        self.category_table = _table(
            [self.tr("Categoría"), self.tr("Importe"), self.tr("% del gasto"),
             self.tr("Media 3 meses"), self.tr("Diferencia")])
        self.category_table.cellDoubleClicked.connect(self._category_row_opened)
        self.category_table.setToolTip(self.tr("Doble clic para ver los movimientos del mes"))
        split = QSplitter(Qt.Horizontal)
        split.addWidget(self.donut)
        split.addWidget(self.category_table)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        split.setMinimumHeight(320)

        self.anomalies_list = QListWidget()
        self.anomalies_list.setMaximumHeight(150)
        self.anomalies_list.itemDoubleClicked.connect(self._anomaly_opened)

        content = QWidget()
        lay = QVBoxLayout(content)
        lay.addLayout(top)
        lay.addLayout(cards)
        lay.addWidget(split, 1)
        lay.addWidget(self._section(self.tr("Anomalías del mes")))
        lay.addWidget(self.anomalies_list)
        self.tabs.addTab(_scroll(content), self.tr("Cierre de mes"))

    def _build_trends_tab(self) -> None:
        self.trend_category_combo = QComboBox()
        self.trend_category_combo.currentIndexChanged.connect(self._trend_category_changed)
        self.trend_panel = ChartPanel(min_height=300)
        self.savings_panel = ChartPanel(min_height=300)  # con la leyenda de «Tendencia»

        self.trend_note = QLabel()
        self.trend_summary_label = QLabel()
        self.savings_trend_label = QLabel()
        for label in (self.trend_note, self.trend_summary_label, self.savings_trend_label):
            label.setWordWrap(True)
        self.trend_summary_label.setTextFormat(Qt.RichText)
        self.savings_trend_label.setTextFormat(Qt.RichText)

        headers = [
            (self.tr("Categoría"), None),
            (self.tr("Evolución"), self.tr("Gasto mes a mes en el rango elegido; el punto marca el último mes.")),
            (self.tr("Tipo"), None),
            (self.tr("Últimos %n meses", None, RECENT_MONTHS),
             self.tr("Gasto medio mensual en la ventana reciente.")),
            (self.tr("Meses anteriores"),
             self.tr("Gasto medio mensual de los meses anteriores del rango, desde el primer "
                     "movimiento.")),
            (self.tr("Cambio al mes"), self.tr("Diferencia entre la media reciente y la anterior.")),
            (self.tr("Cambio"), self.tr("Diferencia en porcentaje sobre la media anterior.")),
            (self.tr("Tendencia"),
             self.tr("Sube o baja si el cambio supera el 10 % de la media anterior (y 5 €).")),
        ]
        self.trend_table = _table([h for h, _tip in headers])
        for col, (_h, tip) in enumerate(headers):
            if tip:
                self.trend_table.horizontalHeaderItem(col).setToolTip(tip)
        self.trend_table.setIconSize(SPARK_SIZE)
        self.trend_table.verticalHeader().setDefaultSectionSize(SPARK_SIZE.height() + 10)
        self.trend_table.setToolTip(self.tr(
            "Clic en una fila para ver esa categoría en el gráfico de abajo; "
            "doble clic para abrir sus movimientos del rango."))
        self.trend_table.currentCellChanged.connect(self._trend_row_changed)
        self.trend_table.cellDoubleClicked.connect(self._trend_row_opened)

        content = QWidget()
        lay = QVBoxLayout(content)
        lay.addWidget(self._section(self.tr("Cómo cambia cada categoría")))
        lay.addWidget(self.trend_note)
        lay.addWidget(self.trend_summary_label)
        lay.addWidget(self.savings_trend_label)
        lay.addWidget(self.trend_table)
        row = QHBoxLayout()
        row.addWidget(QLabel(self.tr("Ver:")))
        row.addWidget(self.trend_category_combo)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(self.trend_panel)
        lay.addWidget(self.savings_panel)
        self.tabs.addTab(_scroll(content), self.tr("Tendencias"))
        self._trend_data: SeriesResult | None = None
        self._trend_months: list[str] = []
        self._trend_savings: list[int] = []
        self._trends: TrendsResult | None = None
        self._trend_current_excluded = False

    def _build_forecast_tab(self) -> None:
        self.fixed_year_card = StatCard(self.tr("Gastos fijos al año"))
        self.provision_card = StatCard(self.tr("Aparta al mes"))
        self.provision_card.setToolTip(self.tr(
            "Lo que habría que reservar cada mes para cubrir los gastos fijos del año"))
        self.forecast_savings_card = StatCard(self.tr("Ahorro previsto en 12 meses"))
        cards = QHBoxLayout()
        for c in (self.fixed_year_card, self.provision_card, self.forecast_savings_card):
            for lbl in (c.delta3_label, c.delta12_label):
                lbl.hide()  # estas tarjetas no comparan con medias
            cards.addWidget(c)

        self.forecast_history_label = QLabel()
        self.forecast_history_label.setWordWrap(True)
        self.forecast_unlinked_label = QLabel()
        self.forecast_unlinked_label.setWordWrap(True)
        messages.set_message_style(self.forecast_unlinked_label, "warning")
        self.forecast_unlinked_label.hide()

        self.forecast_view = QChartView()
        self.forecast_view.setRenderHint(QPainter.Antialiasing)
        self.forecast_view.setMinimumHeight(320)
        self.forecast_table = _table(
            [self.tr("Mes"), self.tr("Gastos fijos"), self.tr("Ingresos fijos"),
             self.tr("Gastos variables"), self.tr("Ingresos variables"), self.tr("Ahorro"),
             self.tr("Acumulado")])
        self.forecast_table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.forecast_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)

        content = QWidget()
        lay = QVBoxLayout(content)
        lay.addLayout(cards)
        lay.addWidget(self.forecast_history_label)
        lay.addWidget(self.forecast_unlinked_label)
        lay.addWidget(self.forecast_view, 1)
        lay.addWidget(self.forecast_table)
        self.tabs.addTab(_scroll(content), self.tr("Previsión"))
        self._forecast: Forecast | None = None

    def _build_recurring_tab(self) -> None:
        self.recurring_total_label = QLabel()
        self.recurring_total_label.setTextFormat(Qt.RichText)
        self.show_excluded_check = QCheckBox(self.tr("Mostrar los marcados como no recurrentes"))
        self.mark_button = make_button(self.tr("Marcar como no recurrente"), "x")
        self.mark_button.setEnabled(False)
        self.recurring_table = _table(
            [self.tr("Concepto"), self.tr("Periodicidad"), self.tr("Importe"),
             self.tr("Coste mensual"), self.tr("Coste anual"), self.tr("Próximo cargo"),
             self.tr("Aviso")])
        self.recurring_empty = QLabel(self.tr(
            "No se han detectado cargos recurrentes.\n"
            "Hacen falta al menos 3 cargos regulares y de importe parecido; los anuales "
            "necesitan unos 26 meses de historial."))
        self.recurring_empty.setAlignment(Qt.AlignCenter)
        self.recurring_empty.setWordWrap(True)
        self.show_excluded_check.toggled.connect(lambda _c: self.refresh())
        self.mark_button.clicked.connect(self.toggle_recurring_mark)
        self.recurring_table.itemSelectionChanged.connect(self._update_mark_button)

        content = QWidget()
        lay = QVBoxLayout(content)
        top = QHBoxLayout()
        top.addWidget(self.recurring_total_label, 1)
        top.addWidget(self.show_excluded_check)
        top.addWidget(self.mark_button)
        self._recurring_stack = QStackedLayout()
        self._recurring_stack.addWidget(self.recurring_table)
        self._recurring_stack.addWidget(self.recurring_empty)
        lay.addLayout(top)
        lay.addLayout(self._recurring_stack, 1)
        self.tabs.addTab(content, self.tr("Recurrentes"))

    def _build_nature_tab(self) -> None:
        self.prescindible_label = QLabel()
        self.prescindible_label.setTextFormat(Qt.RichText)
        self.nature_panel = ChartPanel(min_height=300)
        self.nature_table = _table(
            [self.tr("Mes"), self.tr("Necesario"), self.tr("Prescindible"),
             self.tr("Sin clasificar"), self.tr("Total"), self.tr("% prescindible")])
        self.nature_table.setMaximumHeight(220)
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.addWidget(self.prescindible_label)
        lay.addWidget(self.nature_panel, 1)
        lay.addWidget(self.nature_table)
        self.tabs.addTab(content, self.tr("Necesario vs prescindible"))

    def _build_top_tab(self) -> None:
        self.top_panel = ChartPanel(min_height=320)
        self.top_table = _table([self.tr("Concepto"), self.tr("Importe"), self.tr("Movimientos")])
        self.top_table.cellDoubleClicked.connect(self._top_row_opened)
        self.top_table.setToolTip(self.tr("Doble clic para ver los movimientos"))
        content = QWidget()
        lay = QHBoxLayout(content)
        lay.addWidget(self.top_panel, 3)
        lay.addWidget(self.top_table, 2)
        self.tabs.addTab(content, self.tr("Top gastos"))
        self._top: list[Any] = []

    def _section(self, text: str) -> QLabel:
        label = QLabel(text)
        font = label.font()
        font.setBold(True)
        label.setFont(font)
        return label

    # --------------------------------------------------------------- carga
    def showEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._building:
            self.refresh()  # otras páginas (Importar, Movimientos) pueden haber cambiado los datos

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.PaletteChange and not self._building and not self._refreshing:
            QTimer.singleShot(0, self, self.refresh)  # tema claro/oscuro: se repintan los gráficos

    def refresh(self) -> None:
        """Vuelve a leer los datos y redibuja todas las pestañas."""
        if self._refreshing:
            return
        self._refreshing = True
        try:
            self._refresh()
        finally:
            self._refreshing = False

    def _refresh(self) -> None:
        self._theme = ChartTheme.from_palette(self.palette())
        with open_db(self._db_path) as conn:
            self.accounts_button.set_accounts(services.list_accounts(conn))
            cuentas = self.accounts_button.selected()
            first = first_month_with_data(conn, cuentas)
            if first is None:
                self._report = None
                self._trends = None
                self._forecast = None
                self.period_label.clear()
                self._body.setCurrentWidget(self.empty_label)
                self.empty_label.setStyleSheet(f"color: {self._theme.text_secondary};")
                return
            if not self._month_initialized:
                last = last_month_with_data(conn, cuentas) or first
                self._building = True
                self.year_spin.setValue(int(last[:4]))
                self.month_combo.setCurrentIndex(int(last[5:]) - 1)
                self._building = False
                self._month_initialized = True
            self._body.setCurrentWidget(self.tabs)
            year, month = self.selected_month()
            desde, hasta = self._range_bounds()
            n = self.range_months()
            trends_hasta, self._trend_current_excluded = self._trends_until(hasta)
            self._trends = category_trends(conn, desde, trends_hasta, cuentas, RECENT_MONTHS)
            self._report = month_close_report(conn, year, month, cuentas)
            self._forecast = forecast(conn, self._forecast_months, cuentas, hoy=self._today())
            baselines = category_averages(conn, year, month, 3, cuentas)
            series = monthly_series(conn, desde, hasta, "categoria", cuentas)
            totals = monthly_totals(conn, desde, hasta, cuentas)
            nature = nature_breakdown(conn, desde, hasta, cuentas)
            top = top_concepts(conn, desde, hasta, TOP_CONCEPTS, cuentas)
            history = max(12, n)
            self._recurring = detect_recurring(
                conn, history, cuentas, hoy=date.fromisoformat(hasta),
                incluir_excluidos=self.show_excluded_check.isChecked())

        self.period_label.setText(self.tr("Periodo: {} – {}").format(
            month_short(desde[:7]), month_short(hasta[:7])))
        self._update_close(self._report, baselines)
        self._update_trends(series, [t.savings_cents for t in totals], [t.month for t in totals])
        self._update_forecast(self._forecast)
        self._update_recurring()
        self._update_nature(nature)
        self._update_top(top)

    # ----------------------------------------------------------- previsión
    def _theme_changed(self, *_args: Any) -> None:
        """Con otro tema se recalcula la previsión (colores de tarjetas, tabla y gráfico)."""
        if self._building or self._refreshing:
            return
        with open_db(self._db_path) as conn:
            cuentas = self.accounts_button.selected()
            if first_month_with_data(conn, cuentas) is None:
                return
            self._forecast = forecast(conn, self._forecast_months, cuentas, hoy=self._today())
        self._theme = ChartTheme.from_palette(self.palette())
        self._update_forecast(self._forecast)

    @staticmethod
    def _month_label(key: str) -> str:
        """``2027-01`` → «ene 2027»."""
        name = QLocale().monthName(int(key[5:7]), QLocale.ShortFormat)
        return f"{name.rstrip('.').lower()} {key[:4]}"

    @staticmethod
    def _occurrences_tip(items: list[Any], sign: int) -> str:
        """Una línea por ocurrencia: «concepto: importe (estado)»."""
        return "\n".join(
            f"{o.item.concept}: {format_money(sign * o.amount_cents)} ({status_label(o.status)})"
            for o in items)

    def _update_forecast(self, fc: Forecast | None) -> None:
        if fc is None:
            return
        theme = current_theme()
        self.fixed_year_card.set_values(format_money(fc.annual_fixed_expenses_cents), "", "")
        self.provision_card.set_values(format_money(fc.monthly_provision_cents), "", "")
        total = fc.months[-1].cumulative_cents if fc.months else 0
        self.forecast_savings_card.set_values(format_money(total), "", "")
        self.forecast_savings_card.value_label.setStyleSheet(
            f"color: {theme.income if total >= 0 else theme.expense};")

        n = len(fc.history_months)
        self.forecast_history_label.setText(
            self.tr("Medias de gasto e ingreso variable calculadas con %n mes(es) completos",
                    None, n) if n else
            self.tr("Aún no hay meses completos con datos: la previsión solo incluye los "
                    "gastos fijos"))
        self.forecast_history_label.setStyleSheet(f"color: {theme.text_secondary};")
        self.forecast_unlinked_label.setVisible(fc.unlinked_past > 0)
        self.forecast_unlinked_label.setText(self.tr(
            "%n pago(s) fijo(s) de los últimos 12 meses sin vincular: la media de gasto "
            "variable puede estar inflada. Vincúlalos en «Gastos fijos».", None, fc.unlinked_past))

        self.forecast_view.setChart(build_forecast_chart(fc.months, theme=self._theme))

        table = self.forecast_table
        table.setRowCount(len(fc.months))
        for row, m in enumerate(fc.months):
            fixed_exp = [o for o in m.items if o.item.amount_cents < 0]
            fixed_inc = [o for o in m.items if o.item.amount_cents > 0]
            cells = [
                _item(self._month_label(m.month)),
                _item(format_money(m.fixed_expenses_cents), right=True),
                _item(format_money(m.fixed_income_cents), right=True),
                _item(format_money(m.variable_expenses_cents), right=True),
                _item(format_money(m.variable_income_cents), right=True),
                _item(format_money(m.savings_cents), right=True,
                      color=theme.income if m.savings_cents >= 0 else theme.expense),
                _item(format_money(m.cumulative_cents), right=True,
                      color=theme.income if m.cumulative_cents >= 0 else theme.expense),
            ]
            cells[1].setToolTip(self._occurrences_tip(fixed_exp, -1))
            cells[2].setToolTip(self._occurrences_tip(fixed_inc, 1))
            for col, cell in enumerate(cells):
                table.setItem(row, col, cell)
        table.resizeRowsToContents()
        height = (table.horizontalHeader().height() + 2 * table.frameWidth() + 4
                  + sum(table.rowHeight(r) for r in range(table.rowCount())))
        table.setFixedHeight(height)  # sin barra propia: el gráfico se queda con lo que sobre

    # --------------------------------------------------------- cierre de mes
    def _delta_line(self, baseline: Baseline | None, months: int, up_is_good: bool,
                    fmt: Callable[[int], str] = signed_money) -> str:
        label = self.tr("frente a la media de %n meses", None, months)
        if baseline is None:
            return f'<span style="color:{self._theme.text_secondary}">{html.escape(label)}: —</span>'
        text = delta_html(fmt(baseline.diff_cents), sign_of(baseline.diff_cents), up_is_good,
                          self._theme)
        return f"{text} {html.escape(label)}"

    def _card(self, card: StatCard, value: int, comp: Comparison, up_is_good: bool) -> None:
        card.set_values(format_money(value), self._delta_line(comp.avg3, 3, up_is_good),
                        self._delta_line(comp.avg12, 12, up_is_good))

    def _update_close(self, report: MonthCloseReport, baselines: CategoryBaselines) -> None:
        s = report.summary
        theme = self._theme
        self._card(self.income_card, s.income_cents, s.income_vs, True)
        self._card(self.expenses_card, s.expenses_cents, s.expenses_vs, False)
        self._card(self.savings_card, s.savings_cents, s.savings_vs, True)

        def avg_rate(n: int) -> float | None:
            inc, sav = getattr(s.income_vs, f"avg{n}"), getattr(s.savings_vs, f"avg{n}")
            return sav.average_cents / inc.average_cents if inc and inc.average_cents > 0 else None

        def rate_line(n: int) -> str:
            label = html.escape(self.tr("frente a la media de %n meses", None, n))
            base = avg_rate(n)
            if s.savings_rate is None or base is None:
                return f'<span style="color:{theme.text_secondary}">{label}: —</span>'
            diff = s.savings_rate - base
            direction = sign_of(round(diff * 1000))
            return f"{delta_html(_percent_points(diff), direction, True, theme)} {label}"

        self.rate_card.set_values(
            format_percent(s.savings_rate) if s.savings_rate is not None else "—",
            rate_line(3), rate_line(12))

        total = sum(c.amount_cents for c in report.categories)
        if report.categories:
            build_donut(self.donut, theme, [
                Slice(c.category_id, c.name, c.color, c.amount_cents, c.share)
                for c in report.categories], on_click=self._slice_clicked)
        else:
            self.donut.reset(theme)
            self.donut.show_message(self.tr("Sin gastos en este mes."))

        table = self.category_table
        table.setRowCount(0)
        avgs = baselines.average_cents

        def add_row(c: Any, avg: int | None, *, child: bool = False,
                    exact: bool = False) -> None:
            row = table.rowCount()
            table.insertRow(row)
            muted = current_theme().text_secondary if child else None
            name = ("    " + c.name) if child else c.name
            name_item = _item(name, icon=color_dot_icon(c.color), data=c.category_id,
                              color=muted)
            name_item.setData(EXACT_ROLE, exact)
            table.setItem(row, 0, name_item)
            table.setItem(row, 1, _item(format_money(c.amount_cents), right=True, color=muted))
            table.setItem(row, 2, _item(format_percent(c.share), right=True, color=muted))
            if baselines.months and avg is not None:
                diff = c.amount_cents - avg
                direction = sign_of(diff)
                color = (theme.text_secondary if direction == 0
                         else theme.bad if direction > 0 else theme.good)
                table.setItem(row, 3, _item(format_money(avg), right=True, color=muted))
                table.setItem(row, 4, _item(
                    f"{SPIKE_ARROWS[direction]} {signed_money(diff)}", right=True, color=color))
            else:
                table.setItem(row, 3, _item("—", right=True, color=muted))
                table.setItem(row, 4, _item("—", right=True, color=muted))

        for c in report.categories:
            add_row(c, avgs.get(c.category_id, 0))
            for ch in c.children:
                # La fila «(sin subcategoría)» lleva el id de la principal: su media es la de la
                # principal menos la de sus subcategorías.
                direct = ch.category_id == c.category_id
                avg = (avgs.get(c.category_id, 0)
                       - sum(avgs.get(o.category_id, 0) for o in c.children
                             if o.category_id != c.category_id)
                       if direct else avgs.get(ch.category_id, 0))
                add_row(ch, avg, child=True, exact=direct)
        table.setToolTip(self.tr("Total del mes: {}").format(format_money(total)))

        lst = self.anomalies_list
        lst.clear()
        a = report.anomalies
        for c in a.categories:
            item = QListWidgetItem(color_dot_icon(c.color), self.tr(
                "▲ {name}: {amount} este mes frente a una media de {mean} ({excess} más)"
            ).format(name=c.name, amount=format_money(c.amount_cents),
                     mean=format_money(c.mean_cents), excess=format_money(c.excess_cents)))
            item.setData(Qt.UserRole, c.category_id if c.category_id is not None else UNCATEGORIZED)
            lst.addItem(item)
        for t in a.transactions:
            item = QListWidgetItem(self.tr(
                "▲ {date} · {concept}: {amount}, {ratio} veces la mediana de «{category}» ({median})"
            ).format(date=format_date(t.date), concept=t.concept,
                     amount=format_money(t.amount_cents), ratio=QLocale().toString(t.ratio, "f", 1),
                     category=t.category_name, median=format_money(t.median_cents)))
            item.setData(Qt.UserRole, t.category_id if t.category_id is not None
                         else UNCATEGORIZED)
            lst.addItem(item)
        if lst.count() == 0:
            item = QListWidgetItem(self.tr("Sin anomalías este mes."))
            item.setFlags(Qt.NoItemFlags)
            lst.addItem(item)

    def _month_key(self) -> str:
        y, m = self.selected_month()
        return month_key(y, m)

    def _slice_clicked(self, s: Slice) -> None:
        self._emit(self._request(key=s.key if s.key is not None else UNCATEGORIZED,
                                 month=self._month_key()))

    def _category_row_opened(self, row: int, _col: int) -> None:
        item = self.category_table.item(row, 0)
        cid = item.data(Qt.UserRole)
        self._emit(self._request(key=cid if cid is not None else UNCATEGORIZED,
                                 month=self._month_key(), exact=bool(item.data(EXACT_ROLE))))

    def _anomaly_opened(self, item: QListWidgetItem) -> None:
        key = item.data(Qt.UserRole)
        if key is not None:
            self._emit(self._request(key=key, month=self._month_key()))

    def export_close(self) -> Path | None:
        """Exporta el cierre del mes elegido a un .xlsx (pregunta dónde guardarlo)."""
        year, month = self.selected_month()
        default = f"cierre-{year}-{month:02d}.xlsx"
        path = messages.ask_save_file(
            self, self.tr("Exportar cierre a Excel"), default, self.tr("Libro de Excel (*.xlsx)"))
        if not path:
            return None
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            with open_db(self._db_path) as conn:
                out = export_month_close(conn, year, month, path, self.selected_accounts(),
                                         report=self._report)
        except OSError as e:
            messages.warn(self, self.tr("No se ha podido exportar el cierre"), str(e))
            return None
        self.export_status.setText(self.tr("Cierre exportado a {}").format(out))
        return out

    # ------------------------------------------------------------ tendencias
    def _update_trends(self, series: SeriesResult, savings: list[int], months: list[str]) -> None:
        self._trend_data = series
        self._trend_months = months
        self._trend_savings = savings
        combo = self.trend_category_combo
        previous = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(self.tr("Todas las categorías (apiladas)"), ALL_CATEGORIES)
        subs = self._trends.subcategories if self._trends else []
        for s in series.series:
            if s.total_cents > 0:
                combo.addItem(color_dot_icon(s.color), s.label,
                              s.key if s.key is not None else UNCATEGORIZED)
                prefix = s.label + " › "
                for sub in subs:
                    if sub.category_id is not None and sub.name.startswith(prefix):
                        combo.addItem(color_dot_icon(sub.color), "    " + sub.name,
                                      sub.category_id)
        combo.setCurrentIndex(max(combo.findData(previous), 0))
        combo.blockSignals(False)
        self._draw_trend()
        self._update_trend_summary()

        if any(savings) or any(s.total_cents for s in series.series):
            build_savings_line(self.savings_panel, self._theme, months, savings,
                               title=self.tr("Ahorro mensual (ingresos − gastos)"),
                               trend=_line_of(savings))
        else:
            self.savings_panel.reset(self._theme)
            self.savings_panel.show_message(self.tr("Sin movimientos en el periodo."))

    def _months_span(self, months: list[str]) -> str:
        first, last = month_short(months[0]), month_short(months[-1])
        return first if first == last else self.tr("{} – {}").format(first, last)

    def _update_trend_summary(self) -> None:
        theme = self._theme
        res = self._trends
        self.trend_note.setStyleSheet(f"color: {theme.text_secondary};")
        table = self.trend_table
        table.blockSignals(True)
        table.setRowCount(0)
        table.blockSignals(False)
        if res is None or not res.months:
            self.trend_note.clear()
            self.trend_summary_label.clear()
            self.savings_trend_label.clear()
            return

        # --- nota con las ventanas comparadas
        n_recent, n_prev = len(res.recent_months), len(res.previous_months)
        if not n_prev:
            note = self.tr("Hace falta más historial para ver tendencias: amplía el rango.")
        elif n_prev == 1:
            note = self.tr("Media de los últimos %n meses ({recent}) frente a la del mes anterior "
                           "({previous}).", None, n_recent).format(
                recent=self._months_span(res.recent_months),
                previous=self._months_span(res.previous_months))
        else:
            note = self.tr("Media de los últimos %n meses ({recent}) frente a la de los {k} "
                           "anteriores ({previous}).", None, n_recent).format(
                recent=self._months_span(res.recent_months), k=n_prev,
                previous=self._months_span(res.previous_months))
        if self._trend_current_excluded:
            note += " " + self.tr("El mes en curso no cuenta porque aún no ha terminado.")
        self.trend_note.setText(note)

        # --- resumen de categorías que suben y bajan
        def names(items: list[Any]) -> str:
            return ", ".join(
                self.tr("{name} ({amount}/mes)").format(
                    name=html.escape(c.name),
                    amount=f'<span style="color:{color}">'
                           f'{html.escape(signed_money(c.trend.diff_cents))}</span>')
                for c, color in items)

        up = [(c, theme.bad) for c in res.categories if c.trend.direction == "sube"]
        down = [(c, theme.good) for c in res.categories if c.trend.direction == "baja"]
        down.sort(key=lambda item: item[0].trend.diff_cents)
        lines = []
        if up:
            lines.append(self.tr("Gastas más en: {}").format(names(up[:SUMMARY_LIMIT])))
        if down:
            lines.append(self.tr("Gastas menos en: {}").format(names(down[:SUMMARY_LIMIT])))
        if n_prev and not lines:
            lines.append(html.escape(self.tr("Sin cambios destacables en tus categorías.")))
        self.trend_summary_label.setText("<br>".join(lines))
        self.trend_summary_label.setVisible(bool(lines))

        # --- ahorro
        sav = res.savings
        text = self.tr("<b>Ahorro</b>: media de {amount} al mes en los últimos %n meses",
                       None, n_recent).format(amount=html.escape(format_money(sav.recent_avg_cents)))
        if sav.diff_cents is not None:
            text += " · " + self.tr("{delta} frente a los meses anteriores ({previous})").format(
                delta=delta_html(signed_money(sav.diff_cents), sign_of(sav.diff_cents), True, theme),
                previous=html.escape(format_money(sav.previous_avg_cents)))
        if res.savings_rate_recent is not None:
            text += " · " + self.tr("Tasa de ahorro: {}").format(
                html.escape(format_percent(res.savings_rate_recent)))
            if res.savings_rate_previous is not None:
                diff = res.savings_rate_recent - res.savings_rate_previous
                text += " " + self.tr("({delta} frente a la anterior, {previous})").format(
                    delta=delta_html(_percent_points(diff), sign_of(round(diff * 1000)), True, theme),
                    previous=html.escape(format_percent(res.savings_rate_previous)))
        self.savings_trend_label.setText(text)

        # --- tabla
        directions = {
            "sube": (self.tr("▲ Sube"), theme.bad), "baja": (self.tr("▼ Baja"), theme.good),
            "estable": (self.tr("＝ Estable"), theme.text_secondary),
            "nueva": (self.tr("Nueva"), theme.bad)}
        table.blockSignals(True)
        for c in res.categories:
            t = c.trend
            row = table.rowCount()
            table.insertRow(row)
            key = c.category_id if c.category_id is not None else UNCATEGORIZED
            table.setItem(row, 0, _item(c.name, icon=color_dot_icon(c.color), data=key))
            table.setItem(row, 1, _item(icon=sparkline_icon(
                c.values_cents, c.color, SPARK_SIZE.width(), SPARK_SIZE.height())))
            table.setItem(row, 2, _item(nature_label(c.nature)))
            table.setItem(row, 3, _item(format_money(t.recent_avg_cents), right=True))
            if t.previous_avg_cents is None:
                for col in (4, 5, 6):
                    table.setItem(row, col, _item("—", right=True))
            else:
                table.setItem(row, 4, _item(format_money(t.previous_avg_cents), right=True))
                table.setItem(row, 5, _item(signed_money(t.diff_cents), right=True))
                table.setItem(row, 6, _item(
                    "—" if t.change is None
                    else ("+" if t.change > 0 else "") + format_percent(t.change), right=True))
            label, color = directions.get(t.direction, ("—", None))
            table.setItem(row, 7, _item(label, color=color))
        shown = min(table.rowCount(), 8)
        table.setFixedHeight(table.horizontalHeader().height() + 4
                             + shown * table.verticalHeader().defaultSectionSize())
        table.blockSignals(False)
        self._sync_trend_row()

    def _sync_trend_row(self) -> None:
        """Marca en la tabla la categoría que se ve en el gráfico (ninguna si están todas)."""
        table = self.trend_table
        chosen = self.trend_category_combo.currentData()
        row = next((r for r in range(table.rowCount())
                    if table.item(r, 0).data(Qt.UserRole) == chosen), -1)
        if row == table.currentRow():
            return
        table.blockSignals(True)
        table.setCurrentCell(row, 0 if row >= 0 else -1)
        table.blockSignals(False)

    def _trend_row_changed(self, row: int, _col: int, _prev_row: int, _prev_col: int) -> None:
        if row < 0:
            return
        index = self.trend_category_combo.findData(self.trend_table.item(row, 0).data(Qt.UserRole))
        if index >= 0:
            self.trend_category_combo.setCurrentIndex(index)

    def _trend_row_opened(self, row: int, _col: int) -> None:
        self._emit(self._request(key=self.trend_table.item(row, 0).data(Qt.UserRole), month=None))

    def _trend_category_changed(self, _index: int) -> None:
        if self._trend_data is not None:
            self._draw_trend()
            self._sync_trend_row()

    def _draw_trend(self) -> None:
        series, months = self._trend_data, self._trend_months
        assert series is not None
        groups = [BarGroup(s.key if s.key is not None else UNCATEGORIZED, s.label, s.color,
                           s.values_cents) for s in series.series if s.total_cents > 0]
        if not groups:
            self.trend_panel.reset(self._theme)
            self.trend_panel.show_message(self.tr("Sin gastos en el periodo."))
            return
        chosen = self.trend_category_combo.currentData()
        if chosen == ALL_CATEGORIES:
            build_stacked_months(
                self.trend_panel, self._theme, months, fold_series(groups),
                title=self.tr("Gasto mensual por categoría"), on_click=self._bar_clicked)
        else:
            group = next((g for g in groups if g.key == chosen), None)
            if group is None:
                sub = next((c for c in (self._trends.subcategories if self._trends else [])
                            if c.category_id == chosen), None)
                if sub is None:
                    group = groups[0]
                else:  # la serie de la subcategoría va por los meses de las tendencias
                    by_month = dict(zip(self._trends.months, sub.values_cents, strict=False))
                    group = BarGroup(sub.category_id, sub.name, sub.color,
                                     [by_month.get(m, 0) for m in months])
            build_category_columns(self.trend_panel, self._theme, months, group,
                                   on_click=self._bar_clicked,
                                   trend=_line_of(group.values_cents))

    def _bar_clicked(self, group: BarGroup, month: str) -> None:
        key = group.key
        self._emit(self._request(key=key, month=month))

    # ------------------------------------------------------------ recurrentes
    def _update_recurring(self) -> None:
        table = self.recurring_table
        theme = self._theme
        table.setRowCount(0)
        active = [c for c in self._recurring if not c.excluded]
        per_month = sum(c.monthly_cost_cents for c in active)
        per_year = sum(c.annual_cost_cents for c in active)
        self.recurring_total_label.setText(self.tr(
            "<b>Suscripciones y cargos recurrentes:</b> {month} al mes · {year} al año "
            "({count} detectados)").format(
                month=html.escape(format_money(per_month)), year=html.escape(format_money(per_year)),
                count=len(active)))
        periods = {"semanal": self.tr("Semanal"), "mensual": self.tr("Mensual"),
                   "trimestral": self.tr("Trimestral"), "anual": self.tr("Anual")}
        for c in self._recurring:
            row = table.rowCount()
            table.insertRow(row)
            muted = theme.text_secondary if c.excluded else None
            table.setItem(row, 0, _item(c.concept, icon=color_dot_icon(c.color), color=muted,
                                        data=(c.concept_key, c.category_id, c.excluded)))
            table.setItem(row, 1, _item(periods.get(c.periodicity, c.periodicity), color=muted))
            table.setItem(row, 2, _item(format_money(c.average_cents), right=True, color=muted))
            table.setItem(row, 3, _item(format_money(c.monthly_cost_cents), right=True,
                                        color=muted))
            table.setItem(row, 4, _item(format_money(c.annual_cost_cents), right=True,
                                        color=muted))
            table.setItem(row, 5, _item(format_date(c.next_expected_date), color=muted))
            if c.excluded:
                notice = _item(self.tr("Marcado como no recurrente"), color=muted)
            elif c.price_increased:
                notice = _item(
                    self.tr("▲ Sube un {pct} ({old} → {new})").format(
                        pct=format_percent(c.increase_pct), old=format_money(c.previous_amount_cents),
                        new=format_money(c.last_amount_cents)), color=theme.bad)
            else:
                notice = _item("")
            table.setItem(row, 6, notice)
        self._recurring_stack.setCurrentWidget(
            self.recurring_table if self._recurring else self.recurring_empty)
        self.recurring_empty.setStyleSheet(f"color: {theme.text_secondary};")
        self._update_mark_button()

    def _selected_recurring(self) -> tuple[str, int | None, bool] | None:
        rows = self.recurring_table.selectionModel().selectedRows()
        if not rows:
            return None
        return self.recurring_table.item(rows[0].row(), 0).data(Qt.UserRole)

    def _update_mark_button(self) -> None:
        sel = self._selected_recurring()
        self.mark_button.setEnabled(sel is not None)
        self.mark_button.setText(
            self.tr("Volver a marcar como recurrente") if sel and sel[2]
            else self.tr("Marcar como no recurrente"))

    def toggle_recurring_mark(self) -> None:
        """Marca el cargo seleccionado como «no recurrente» (o le quita la marca)."""
        sel = self._selected_recurring()
        if sel is None:
            return
        key, category_id, excluded = sel
        with open_db(self._db_path) as conn:
            (include_recurring if excluded else exclude_recurring)(conn, key, category_id)
        self.refresh()

    # --------------------------------------------------- necesario vs prescindible
    def _update_nature(self, rows: list[NatureMonth]) -> None:
        theme = self._theme
        months = [r.month for r in rows]
        total = sum(r.total_cents for r in rows)
        presc = sum(r.prescindible_cents for r in rows)
        if total > 0:
            self.prescindible_label.setText(self.tr(
                "<b>Gasto prescindible:</b> {pct} del gasto del periodo ({amount} de {total})"
            ).format(pct=format_percent(presc / total), amount=html.escape(format_money(presc)),
                     total=html.escape(format_money(total))))
            groups = [
                BarGroup("necesario", nature_label("necesario"), theme.series_1,
                         [r.necesario_cents for r in rows], clickable=False),
                BarGroup("prescindible", nature_label("prescindible"), theme.series_2,
                         [r.prescindible_cents for r in rows], clickable=False),
                BarGroup("sin_clasificar", nature_label("sin_clasificar"), theme.neutral,
                         [r.sin_clasificar_cents for r in rows], clickable=False),
            ]
            build_stacked_months(self.nature_panel, theme, months, groups,
                                 title=self.tr("Gasto mensual por tipo"))
        else:
            self.prescindible_label.setText(self.tr("<b>Gasto prescindible:</b> —"))
            self.nature_panel.reset(theme)
            self.nature_panel.show_message(self.tr("Sin gastos en el periodo."))

        table = self.nature_table
        table.setRowCount(0)
        for r in rows:
            row = table.rowCount()
            table.insertRow(row)
            table.setItem(row, 0, _item(month_title(r.month)))
            for col, value in enumerate((r.necesario_cents, r.prescindible_cents,
                                         r.sin_clasificar_cents, r.total_cents), 1):
                table.setItem(row, col, _item(format_money(value), right=True))
            table.setItem(row, 5, _item(
                format_percent(r.prescindible_cents / r.total_cents) if r.total_cents else "—",
                right=True))

    # -------------------------------------------------------------- top gastos
    def _update_top(self, top: list[Any]) -> None:
        self._top = top
        theme = self._theme
        table = self.top_table
        table.setRowCount(0)
        for c in top:
            row = table.rowCount()
            table.insertRow(row)
            table.setItem(row, 0, _item(c.concept))
            table.setItem(row, 1, _item(format_money(c.amount_cents), right=True))
            table.setItem(row, 2, _item(str(c.n_transactions), right=True))
        if top:
            build_top_bars(self.top_panel, theme,
                           [Bar(c.concept, c.amount_cents, c.n_transactions) for c in top],
                           on_click=self._top_bar_clicked)
        else:
            self.top_panel.reset(theme)
            self.top_panel.show_message(self.tr("Sin gastos en el periodo."))

    def _top_bar_clicked(self, bar: Bar) -> None:
        self._emit(self._request(text=bar.label))

    def _top_row_opened(self, row: int, _col: int) -> None:
        self._emit(self._request(text=self._top[row].concept))


__all__ = ["AccountFilter", "AnalysisPage", "StatCard", "TransactionsRequest"]
