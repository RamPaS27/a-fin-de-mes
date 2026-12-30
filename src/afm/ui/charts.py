"""Gráficos de la página «Análisis» con QtCharts.

Requiere ``PySide6.QtCharts`` (módulo ``QtCharts`` de PySide6 y la biblioteca ``Qt6Charts``).
**Empaquetado (PyInstaller)**: el hook de PySide6 solo incluye los módulos que se importan, así que
``packaging/afm.spec`` debe conservar ``PySide6.QtCharts`` en ``hiddenimports`` (y no excluirlo); trae
consigo ``Qt6Charts`` y ``Qt6OpenGLWidgets`` y, en Windows, los plugins ``platforms`` y ``styles``
habituales. Si falta, la página «Análisis» no se puede importar: ``main_window`` falla al arrancar.

Todos los importes se manejan en céntimos; los ejes y los tooltips los muestran con
``afm.i18n.format_money`` y los nombres de mes salen de ``QLocale``. Los valores de las series se
pasan a Qt tal cual (los céntimos enteros se convierten a ``qreal`` solo para dibujar).

Diseño (guía de visualización de datos):

* Los colores de categoría son los de cada categoría (identidad = entidad, no posición). Los
  gráficos de una sola serie usan el azul de la paleta; necesario/prescindible, azul y naranja
  (la pareja de las dos primeras posiciones, validada para daltonismo) y gris para lo sin clasificar.
* Barras con 2 px de separación del color de la superficie, líneas de 2 px, marcadores de 10 px
  con anillo, rejilla de un solo píxel y recesiva, un único eje vertical y leyenda para ≥ 2 series.
* Los textos usan los colores de texto (nunca el de la serie); el significado de los avisos
  (subida/bajada, bueno/malo) lleva siempre flecha y texto además del color.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial

from PySide6.QtCharts import (
    QBarCategoryAxis,
    QBarSet,
    QCategoryAxis,
    QChart,
    QChartView,
    QHorizontalBarSeries,
    QLineSeries,
    QPieSeries,
    QScatterSeries,
    QStackedBarSeries,
    QValueAxis,
)
from PySide6.QtCore import QCoreApplication, QLocale, QMargins, QPointF, Qt
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPainter, QPalette, QPen
from PySide6.QtWidgets import QLabel, QStackedLayout, QToolTip, QWidget

from afm.analytics.forecast import ForecastMonth
from afm.i18n import format_money, tr

_CTX = "Gráficos"
OTHER_COLOR = "#757575"
MAX_STACKED_SERIES = 8  # 7 categorías + «Otras»
LINE_WIDTH = 2
MARKER_SIZE = 10
SURFACE_GAP = 2


# ------------------------------------------------------------------- tema
@dataclass(frozen=True, slots=True)
class ChartTheme:
    """Colores del gráfico según el tema claro u oscuro de la aplicación."""

    dark: bool
    surface: str
    text: str
    text_secondary: str
    grid: str
    axis: str
    series_1: str  # azul: serie única, «necesario»
    series_2: str  # naranja: «prescindible»
    neutral: str  # gris: «sin clasificar»
    good: str  # texto de «mejor que la media»
    bad: str  # texto de «peor que la media»

    @classmethod
    def from_palette(cls, palette: QPalette) -> ChartTheme:
        dark = palette.color(QPalette.Window).lightness() < 128
        surface = palette.color(QPalette.Base).name()
        if dark:
            return cls(True, surface, "#efefef", "#9c9c9c", "#303030", "#474747",
                       "#338ced", "#e76624", "#8a8a8a", "#53c556", "#eb6263")
        return cls(False, surface, "#191919", "#666666", "#e7e7e7", "#c2c2c2",
                   "#257de0", "#f47230", "#9e9e9e", "#006c10", "#dc3c3d")


# --------------------------------------------------------- formatos y ticks
def format_axis_money(cents: int) -> str:
    """Importe de un eje: ``format_money`` sin los decimales cuando son «,00»."""
    text = format_money(cents)
    return text.replace(f"{QLocale().decimalPoint()}00", "", 1)


def format_percent(fraction: float, decimals: int = 1) -> str:
    """0,123 → «12,3 %»."""
    return f"{QLocale().toString(fraction * 100, 'f', decimals)}\u00a0%"


def month_name(month: int, *, long: bool = True) -> str:
    """Nombre de mes con la inicial en mayúscula, según el idioma de la aplicación."""
    name = QLocale().monthName(month, QLocale.LongFormat if long else QLocale.ShortFormat)
    return name[:1].upper() + name[1:]


def month_title(key: str) -> str:
    """``2026-12`` → «Diciembre 2026»."""
    return f"{month_name(int(key[5:7]))} {key[:4]}"


def month_short(key: str) -> str:
    """``2026-12`` → «dic 26» (etiqueta de eje)."""
    return f"{month_name(int(key[5:7]), long=False).rstrip('.').lower()} {key[2:4]}"


def nice_axis(low: int, high: int, target: int = 5) -> tuple[int, int, int]:
    """Límites y paso (céntimos) redondeados para un eje de importes que incluye el cero."""
    low, high = min(low, 0), max(high, 0)
    if high == low:
        high = low + 1000
    raw = (high - low) / target
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    step = max(int(step), 100)
    return (math.floor(low / step) * step, math.ceil(high / step) * step, step)


# ------------------------------------------------------------------ tooltips
def show_tooltip(text: str, widget: QWidget | None = None) -> None:
    QToolTip.showText(QCursor.pos(), text, widget)


def hide_tooltip() -> None:
    QToolTip.hideText()


def style_chart(chart: QChart, theme: ChartTheme, title: str = "") -> None:
    """Fondo, márgenes, título y leyenda (oculta) de un gráfico según el tema."""
    chart.setBackgroundBrush(QColor(theme.surface))
    chart.setBackgroundPen(Qt.NoPen)
    chart.setBackgroundRoundness(0)
    chart.setMargins(QMargins(4, 4, 4, 4))
    chart.setTitle(title)
    chart.setTitleBrush(QColor(theme.text))
    legend = chart.legend()
    legend.setVisible(False)
    legend.setAlignment(Qt.AlignBottom)
    legend.setLabelColor(QColor(theme.text_secondary))


# ------------------------------------------------------------------- panel
class ChartPanel(QWidget):
    """Un `QChartView` con un mensaje de «sin datos» que lo sustituye cuando está vacío."""

    def __init__(self, min_height: int = 240) -> None:
        super().__init__()
        self.view = QChartView()
        self.view.setRenderHint(QPainter.Antialiasing)
        self.view.setMinimumHeight(min_height)
        self.chart: QChart = self.view.chart()
        self.chart.setAnimationOptions(QChart.NoAnimation)
        self.message = QLabel()
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setWordWrap(True)
        self.message.setMinimumHeight(min_height)
        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.addWidget(self.view)
        self._stack.addWidget(self.message)
        self.theme: ChartTheme | None = None

    @property
    def is_empty(self) -> bool:
        return self._stack.currentWidget() is self.message

    def reset(self, theme: ChartTheme, title: str = "") -> QChart:
        """Vacía el gráfico y le aplica el tema; devuelve el `QChart` listo para rellenar."""
        self.theme = theme
        chart = self.chart
        hide_tooltip()
        chart.removeAllSeries()
        for axis in chart.axes():
            chart.removeAxis(axis)
            axis.deleteLater()
        style_chart(chart, theme, title)
        self.message.setStyleSheet(f"color: {theme.text_secondary};")
        self._stack.setCurrentWidget(self.view)
        return chart

    def show_message(self, text: str) -> None:
        self.message.setText(text)
        self._stack.setCurrentWidget(self.message)


def _style_axis(axis: QCategoryAxis | QBarCategoryAxis | QValueAxis, theme: ChartTheme, *,
                grid: bool) -> None:
    axis.setLabelsColor(QColor(theme.text_secondary))
    axis.setLinePenColor(QColor(theme.axis))
    axis.setGridLineVisible(grid)
    axis.setGridLineColor(QColor(theme.grid))
    axis.setMinorGridLineVisible(False)
    axis.setTitleVisible(False)
    axis.setShadesVisible(False)


def money_axis(chart: QChart, theme: ChartTheme, low: int, high: int, *,
               alignment: Qt.AlignmentFlag = Qt.AlignLeft) -> QCategoryAxis:
    """Eje de importes (céntimos) con marcas redondas etiquetadas con `format_money`."""
    low, high, step = nice_axis(low, high)
    axis = QCategoryAxis()
    axis.setLabelsPosition(QCategoryAxis.AxisLabelsPositionOnValue)
    axis.setStartValue(low - step)  # la primera etiqueta (en `low`) cierra la «categoría» previa
    value = low
    while value <= high:
        axis.append(format_axis_money(value), value)
        value += step
    axis.setRange(low, high)
    _style_axis(axis, theme, grid=True)
    chart.addAxis(axis, alignment)
    return axis


def month_axis(chart: QChart, theme: ChartTheme, months: Sequence[str]) -> QBarCategoryAxis:
    axis = QBarCategoryAxis()
    axis.append([month_short(m) for m in months])
    _style_axis(axis, theme, grid=False)
    chart.addAxis(axis, Qt.AlignBottom)
    return axis


def _attach(series, *axes) -> None:  # type: ignore[no-untyped-def]
    for axis in axes:
        series.attachAxis(axis)


# --------------------------------------------------------------------- donut
@dataclass(frozen=True, slots=True)
class Slice:
    key: int | None  # id de categoría (None = sin categoría)
    label: str
    color: str
    amount_cents: int
    share: float


def build_donut(panel: ChartPanel, theme: ChartTheme, slices: Sequence[Slice], *,
                on_click: Callable[[Slice], None] | None = None) -> None:
    """Donut de gasto por categoría con el color de cada una (la tabla hace de leyenda)."""
    chart = panel.reset(theme)
    series = QPieSeries()
    series.setHoleSize(0.55)
    series.setPieSize(0.92)
    for s in slices:
        piece = series.append(s.label, float(s.amount_cents))
        piece.setColor(QColor(s.color))
        piece.setBorderColor(QColor(theme.surface))
        piece.setBorderWidth(SURFACE_GAP)
        piece.setLabelVisible(False)
        piece.hovered.connect(partial(_slice_hover, piece, s))
        if on_click:
            piece.clicked.connect(partial(on_click, s))
    chart.addSeries(series)


def _slice_hover(piece, s: Slice, state: bool) -> None:  # type: ignore[no-untyped-def]
    piece.setExploded(state)
    if state:
        show_tooltip(f"{s.label}\n{format_money(s.amount_cents)} · {format_percent(s.share)}")
    else:
        hide_tooltip()


# --------------------------------------------------------- barras apiladas
@dataclass(frozen=True, slots=True)
class BarGroup:
    key: int | str | None
    label: str
    color: str
    values_cents: list[int]
    clickable: bool = True


def fold_series(groups: Sequence[BarGroup], limit: int = MAX_STACKED_SERIES) -> list[BarGroup]:
    """Deja las `limit - 1` series con más gasto y agrupa el resto en «Otras»."""
    ordered = sorted(groups, key=lambda g: -sum(g.values_cents))
    if len(ordered) <= limit:
        return ordered
    keep, rest = ordered[:limit - 1], ordered[limit - 1:]
    other = [sum(g.values_cents[i] for g in rest) for i in range(len(rest[0].values_cents))]
    label = tr(_CTX, "Otras ({} categorías)").format(len(rest))
    return [*keep, BarGroup("other", label, OTHER_COLOR, other, clickable=False)]


def build_stacked_months(panel: ChartPanel, theme: ChartTheme, months: Sequence[str],
                         groups: Sequence[BarGroup], *, title: str = "",
                         on_click: Callable[[BarGroup, str], None] | None = None) -> None:
    """Barras apiladas por mes, una serie por grupo (categoría o tipo), con leyenda."""
    chart = panel.reset(theme, title)
    series = QStackedBarSeries()
    series.setBarWidth(0.62)
    totals = [sum(g.values_cents[i] for g in groups) for i in range(len(months))]
    for g in groups:
        bar_set = QBarSet(g.label)
        bar_set.append([float(v) for v in g.values_cents])
        bar_set.setColor(QColor(g.color))
        bar_set.setPen(QPen(QColor(theme.surface), SURFACE_GAP))
        bar_set.hovered.connect(partial(_stack_hover, g, months, totals))
        if on_click and g.clickable:
            bar_set.clicked.connect(partial(_stack_click, on_click, g, months))
        series.append(bar_set)
    chart.addSeries(series)
    x = month_axis(chart, theme, months)
    y = money_axis(chart, theme, 0, max(totals, default=0))
    _attach(series, x, y)
    if len(groups) >= 2:
        chart.legend().setVisible(True)


def _stack_hover(g: BarGroup, months: Sequence[str], totals: Sequence[int], state: bool,
                 index: int) -> None:
    if not state:
        hide_tooltip()
        return
    show_tooltip("{}\n{}: {}\n{}: {}".format(
        month_title(months[index]), g.label, format_money(g.values_cents[index]),
        tr(_CTX, "Total del mes"), format_money(totals[index])))


def _stack_click(on_click: Callable[[BarGroup, str], None], g: BarGroup, months: Sequence[str],
                 index: int) -> None:
    on_click(g, months[index])


# ----------------------------------------------- una categoría (columnas)
def _trend_line(chart: QChart, theme: ChartTheme, x, y, count: int,  # type: ignore[no-untyped-def]
                trend: tuple[float, float]) -> None:
    """Recta de tendencia punteada (distinta del discontinuo de la media) de x = 0 a x = n − 1."""
    slope, intercept = trend
    line = QLineSeries()
    line.setName(tr(_CTX, "Tendencia"))
    pen = QPen(QColor(theme.text), LINE_WIDTH, Qt.DotLine)
    pen.setCapStyle(Qt.FlatCap)
    line.setPen(pen)
    for i in (0, max(count - 1, 0)):
        line.append(QPointF(i, intercept + slope * i))
    chart.addSeries(line)
    _attach(line, x, y)
    legend = chart.legend()
    legend.setVisible(True)
    for other in chart.series():
        if not other.name() and not isinstance(other, QStackedBarSeries):
            for marker in legend.markers(other):  # las series sin nombre no llevan leyenda
                marker.setVisible(False)


def _trend_range(trend: tuple[float, float] | None, count: int) -> list[int]:
    """Valores de la recta en sus extremos (para que el eje vertical la incluya)."""
    if trend is None or count < 1:
        return []
    return [round(trend[1] + trend[0] * i) for i in (0, count - 1)]


def build_category_columns(panel: ChartPanel, theme: ChartTheme, months: Sequence[str],
                           group: BarGroup, *,
                           on_click: Callable[[BarGroup, str], None] | None = None,
                           trend: tuple[float, float] | None = None) -> None:
    """Gasto mensual de una sola categoría, con su media como línea de referencia discontinua y,
    si se pasa `trend` (pendiente, ordenada), su recta de tendencia."""
    values = group.values_cents
    average = round(sum(values) / len(values)) if values else 0
    chart = panel.reset(theme, tr(_CTX, "{}: media mensual {}").format(
        group.label, format_money(average)))
    series = QStackedBarSeries()
    series.setBarWidth(0.5)
    bar_set = QBarSet(group.label)
    bar_set.append([float(v) for v in values])
    bar_set.setColor(QColor(group.color))
    bar_set.setPen(QPen(QColor(theme.surface), SURFACE_GAP))
    bar_set.hovered.connect(partial(_stack_hover, group, months, values))
    if on_click and group.clickable:
        bar_set.clicked.connect(partial(_stack_click, on_click, group, months))
    series.append(bar_set)
    chart.addSeries(series)
    x = month_axis(chart, theme, months)
    y = money_axis(chart, theme, min([0, *_trend_range(trend, len(months))]),
                   max([*values, *_trend_range(trend, len(months))], default=0))
    _attach(series, x, y)
    ref = QLineSeries()
    ref.setName(tr(_CTX, "Media"))
    pen = QPen(QColor(theme.text_secondary), 1.5)
    pen.setStyle(Qt.CustomDashLine)
    pen.setDashPattern([4, 2.7])
    ref.setPen(pen)
    ref.append(QPointF(-0.5, average))
    ref.append(QPointF(len(months) - 0.5, average))
    chart.addSeries(ref)
    _attach(ref, x, y)
    if trend is not None:
        _trend_line(chart, theme, x, y, len(months), trend)


# ------------------------------------------------------------ línea de ahorro
def build_savings_line(panel: ChartPanel, theme: ChartTheme, months: Sequence[str],
                       savings_cents: Sequence[int], *, title: str = "",
                       trend: tuple[float, float] | None = None) -> None:
    """Ahorro mensual (ingresos − gastos): una línea de 2 px con marcadores de 10 px y, si se
    pasa `trend` (pendiente, ordenada), su recta de tendencia."""
    chart = panel.reset(theme, title)
    line = QLineSeries()
    line.setPen(QPen(QColor(theme.series_1), LINE_WIDTH, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    dots = QScatterSeries()
    dots.setMarkerSize(MARKER_SIZE)
    dots.setColor(QColor(theme.series_1))
    dots.setPen(QPen(QColor(theme.surface), SURFACE_GAP))
    for i, v in enumerate(savings_cents):
        line.append(QPointF(i, v))
        dots.append(QPointF(i, v))
    dots.hovered.connect(partial(_dot_hover, months, savings_cents))
    chart.addSeries(line)
    chart.addSeries(dots)
    x = month_axis(chart, theme, months)
    extra = _trend_range(trend, len(months))
    y = money_axis(chart, theme, min([*savings_cents, *extra], default=0),
                   max([*savings_cents, *extra], default=0))
    _attach(line, x, y)
    _attach(dots, x, y)
    if trend is not None:
        _trend_line(chart, theme, x, y, len(months), trend)


def _dot_hover(months: Sequence[str], values: Sequence[int], point: QPointF, state: bool) -> None:
    if not state:
        hide_tooltip()
        return
    i = min(max(round(point.x()), 0), len(months) - 1)
    show_tooltip(f"{month_title(months[i])}\n{tr(_CTX, 'Ahorro')}: {format_money(values[i])}")


# ------------------------------------------------------------------ previsión
def build_forecast_chart(months: Sequence[ForecastMonth], *,
                         theme: ChartTheme | None = None) -> QChart:
    """Previsión: columnas apiladas de gastos fijos y variables por mes y, sobre ellas, el ahorro
    acumulado como línea con su propio eje a la derecha."""
    theme = theme or ChartTheme.from_palette(QGuiApplication.palette())
    keys = [m.month for m in months]
    fixed = BarGroup("fixed", QCoreApplication.translate("Gráficos", "Gastos fijos"),
                     theme.series_1, [m.fixed_expenses_cents for m in months], clickable=False)
    variable = BarGroup("variable", QCoreApplication.translate("Gráficos", "Gastos variables"),
                        theme.series_2, [m.variable_expenses_cents for m in months],
                        clickable=False)
    totals = [a + b for a, b in zip(fixed.values_cents, variable.values_cents)]
    cumulative = [m.cumulative_cents for m in months]

    chart = QChart()
    chart.setAnimationOptions(QChart.NoAnimation)
    style_chart(chart, theme)
    bars = QStackedBarSeries()
    bars.setBarWidth(0.62)
    for g in (fixed, variable):
        bar_set = QBarSet(g.label)
        bar_set.append([float(v) for v in g.values_cents])
        bar_set.setColor(QColor(g.color))
        bar_set.setPen(QPen(QColor(theme.surface), SURFACE_GAP))
        bar_set.hovered.connect(partial(_stack_hover, g, keys, totals))
        bars.append(bar_set)
    chart.addSeries(bars)
    x = month_axis(chart, theme, keys)
    y = money_axis(chart, theme, 0, max(totals, default=0))
    _attach(bars, x, y)

    line = QLineSeries()
    line.setName(QCoreApplication.translate("Gráficos", "Ahorro acumulado"))
    line.setPen(QPen(QColor(theme.text), LINE_WIDTH, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    dots = QScatterSeries()
    dots.setMarkerSize(MARKER_SIZE)
    dots.setColor(QColor(theme.text))
    dots.setPen(QPen(QColor(theme.surface), SURFACE_GAP))
    for i, v in enumerate(cumulative):
        line.append(QPointF(i, v))
        dots.append(QPointF(i, v))
    dots.hovered.connect(partial(_cumulative_hover, keys, cumulative))
    chart.addSeries(line)
    chart.addSeries(dots)
    y2 = money_axis(chart, theme, min(cumulative, default=0), max(cumulative, default=0),
                    alignment=Qt.AlignRight)
    y2.setGridLineVisible(False)  # la rejilla es la del eje de las columnas
    _attach(line, x, y2)
    _attach(dots, x, y2)
    legend = chart.legend()
    legend.setVisible(True)
    for marker in legend.markers(dots):  # los puntos no llevan leyenda propia
        marker.setVisible(False)
    return chart


def _cumulative_hover(months: Sequence[str], values: Sequence[int], point: QPointF,
                      state: bool) -> None:
    if not state:
        hide_tooltip()
        return
    i = min(max(round(point.x()), 0), len(months) - 1)
    label = QCoreApplication.translate("Gráficos", "Ahorro acumulado")
    show_tooltip(f"{month_title(months[i])}\n{label}: {format_money(values[i])}")


# ------------------------------------------------------------ barras horizontales
def shorten(text: str, limit: int = 30) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def unique_labels(labels: Sequence[str]) -> list[str]:
    """Etiquetas de eje sin repetir (QtCharts descarta las categorías duplicadas): las repetidas
    llevan «(2)», «(3)»…"""
    seen: dict[str, int] = {}
    out = []
    for label in labels:
        n = seen.get(label, 0) + 1
        seen[label] = n
        out.append(label if n == 1 else f"{label} ({n})")
    return out


@dataclass(frozen=True, slots=True)
class Bar:
    label: str  # texto completo (tooltip)
    amount_cents: int
    n_transactions: int


def build_top_bars(panel: ChartPanel, theme: ChartTheme, bars: Sequence[Bar], *,
                   on_click: Callable[[Bar], None] | None = None) -> None:
    """Barras horizontales de mayor a menor gasto (la mayor arriba)."""
    chart = panel.reset(theme)
    ordered = list(reversed(bars))  # QtCharts dibuja la primera categoría abajo
    series = QHorizontalBarSeries()
    series.setBarWidth(0.6)
    bar_set = QBarSet(tr(_CTX, "Gasto"))
    bar_set.append([float(b.amount_cents) for b in ordered])
    bar_set.setColor(QColor(theme.series_1))
    bar_set.setPen(QPen(QColor(theme.surface), SURFACE_GAP))
    bar_set.hovered.connect(partial(_top_hover, ordered))
    if on_click:
        bar_set.clicked.connect(lambda index: on_click(ordered[index]))
    series.append(bar_set)
    chart.addSeries(series)
    y = QBarCategoryAxis()
    y.append(unique_labels([shorten(b.label) for b in ordered]))
    _style_axis(y, theme, grid=False)
    chart.addAxis(y, Qt.AlignLeft)
    x = money_axis(chart, theme, 0, max((b.amount_cents for b in bars), default=0),
                   alignment=Qt.AlignBottom)
    _attach(series, x, y)


def _top_hover(bars: Sequence[Bar], state: bool, index: int) -> None:
    if not state:
        hide_tooltip()
        return
    b = bars[index]
    show_tooltip("{}\n{}\n{}".format(
        b.label, format_money(b.amount_cents),
        tr(_CTX, "%n movimiento(s)", None, b.n_transactions)))


__all__ = [
    "Bar", "BarGroup", "ChartPanel", "ChartTheme", "Slice", "build_category_columns",
    "build_donut", "build_savings_line", "build_stacked_months", "build_top_bars",
    "fold_series", "format_axis_money", "format_percent", "month_name", "month_short",
    "month_title", "nice_axis", "shorten", "unique_labels",
]
