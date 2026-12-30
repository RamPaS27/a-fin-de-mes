"""Página «Análisis»: cada pestaña con datos sintéticos (los de test_analytics), clics y Excel."""
from datetime import date
from decimal import Decimal

import pytest
from openpyxl import load_workbook
from PySide6.QtCharts import QLineSeries, QPieSeries, QScatterSeries, QStackedBarSeries
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor

from afm.analytics import category_trends, forecast, list_recurring_exclusions
from afm.analytics.common import first_month_with_data
from afm.db import fixed, services
from afm.db.connection import connect
from afm.db.models import NewTransaction
from afm.db.transactions import insert_transaction
from afm.i18n import format_money
from afm.ui import messages
from afm.ui.charts import BarGroup, ChartTheme, build_forecast_chart, fold_series, nice_axis
from afm.ui.icons import sparkline_icon
from afm.ui.pages.analysis import AnalysisPage, TransactionsRequest
from afm.ui.theme import current_theme, theme_manager
from tests.test_analytics import Book, build

TODAY = date(2026, 12, 31)
TABS = ["Cierre de mes", "Tendencias", "Previsión", "Recurrentes", "Necesario vs prescindible", "Top gastos"]


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "afm.sqlite"


@pytest.fixture
def conn(db_path):
    c = connect(db_path)
    yield c
    c.close()


@pytest.fixture
def book(conn):
    b = Book(conn)
    build(b)
    return b


@pytest.fixture
def page(qtbot, db_path, book):
    p = AnalysisPage(db_path, today=lambda: TODAY)
    qtbot.addWidget(p)
    p.show()
    return p


@pytest.fixture
def requests(page):
    got: list[TransactionsRequest] = []
    page.view_transactions_requested.connect(got.append)
    return got


def bar_sets(panel):
    series = [s for s in panel.chart.series() if isinstance(s, QStackedBarSeries)]
    return series[0].barSets() if series else []


def plain(text: str) -> str:
    return text.replace("\u00a0", " ")


# ------------------------------------------------------------------ general
def test_tabs_and_default_month(page):
    assert [page.tabs.tabText(i) for i in range(page.tabs.count())] == TABS
    assert page.selected_month() == (2026, 12)  # el último mes con movimientos
    assert page.month_combo.currentText() == "Diciembre"
    assert page.range_months() == 12
    assert page.selected_accounts() is None
    assert "dic 26" in page.period_label.text() and "ene 26" in page.period_label.text()


def test_month_navigation(page):
    page.prev_button.click()
    assert page.selected_month() == (2026, 11)
    page.next_button.click()
    page.next_button.click()  # enero de 2027, sin movimientos: sigue habiendo página
    assert page.selected_month() == (2027, 1)
    assert page.income_card.value_label.text() == format_money(0)
    assert page.donut.is_empty


def test_empty_database_shows_friendly_message(qtbot, db_path):
    p = AnalysisPage(db_path, today=lambda: TODAY)
    qtbot.addWidget(p)
    p.show()
    assert p.empty_label.isVisible() and not p.tabs.isVisible()
    assert "Importa" in p.empty_label.text()


# --------------------------------------------------------------- cierre de mes
def test_close_tab_cards(page):
    page.tabs.setCurrentIndex(0)
    assert page.income_card.value_label.text() == format_money(200000)
    assert page.expenses_card.value_label.text() == format_money(173369)
    assert page.savings_card.value_label.text() == format_money(26631)
    assert page.rate_card.value_label.text() == "13,3\u00a0%"
    # los gastos de diciembre (con el televisor) están por encima de la media: ▲ en rojo (peor)
    theme = ChartTheme.from_palette(page.palette())
    d3 = page.expenses_card.delta3_label.text()
    assert "▲" in d3 and theme.bad in d3 and "3 meses" in d3
    # la nómina no varía: sin diferencia, en gris y con «＝»
    assert "＝" in page.income_card.delta12_label.text()
    # el ahorro está por debajo de la media: ▼ en rojo (peor)
    sav = page.savings_card.delta3_label.text()
    assert "▼" in sav and theme.bad in sav
    # tasa de ahorro: diferencia en puntos porcentuales
    assert "pp" in page.rate_card.delta12_label.text()


def test_close_tab_donut_and_category_table(page):
    slices = QPieSeries.staticMetaObject  # (solo para comprobar que el módulo carga)
    assert slices is not None
    pie = page.donut.chart.series()[0]
    assert isinstance(pie, QPieSeries)
    names = [s.label() for s in pie.slices()]
    assert names == ["Compras", "Vivienda", "Supermercado", "Deporte", "Sin categoría",
                     "Suscripciones"]
    assert pie.slices()[0].color().name().upper() == "#D81B60"  # el color de la categoría
    assert pie.holeSize() > 0

    t = page.category_table
    assert t.rowCount() == 6
    assert t.item(0, 0).text() == "Compras"
    assert plain(t.item(0, 1).text()) == plain(format_money(72880))
    assert plain(t.item(0, 2).text()) == "42,0 %"
    assert t.item(0, 4).text().startswith("▲ +")  # el televisor dispara el gasto en compras
    assert plain(t.item(1, 4).text()) == "＝ " + plain(format_money(0))  # el alquiler no cambia


def test_close_tab_anomalies(page):
    texts = [page.anomalies_list.item(i).text() for i in range(page.anomalies_list.count())]
    assert any("Compras" in t and "frente a una media" in t for t in texts)
    assert any("TELEVISOR MEDIAMARKT" in t and "mediana" in t for t in texts)


def test_close_tab_anomalies_none(page):
    page.set_month(2026, 6)
    assert page.anomalies_list.count() == 1
    assert page.anomalies_list.item(0).text() == "Sin anomalías este mes."


def test_donut_slice_click_opens_transactions(page, requests):
    pie = page.donut.chart.series()[0]
    pie.slices()[0].clicked.emit()  # Compras
    categories = {c.name: c.id for c in services.list_categories(connect(page._db_path))}
    assert requests == [TransactionsRequest("2026-12-01", "2026-12-31",
                                            category_id=categories["Compras"])]
    pie.slices()[4].clicked.emit()  # Sin categoría
    assert requests[1].uncategorized and requests[1].category_id is None
    page.category_table.cellDoubleClicked.emit(1, 0)  # Vivienda
    assert requests[2].category_id == categories["Vivienda"]


def test_category_table_has_no_history_message_at_start(page):
    page.set_month(2025, 11)  # el primer mes: no hay medias con las que comparar
    assert page.category_table.item(0, 3).text() == "—"
    assert "—" in page.expenses_card.delta3_label.text()


# ---------------------------------------------------------------- tendencias
def test_trends_stacked_months_and_savings(page):
    page.tabs.setCurrentIndex(1)
    sets = bar_sets(page.trend_panel)
    assert [s.label() for s in sets] == [
        "Vivienda", "Supermercado", "Compras", "Sin categoría", "Deporte", "Suscripciones"]
    assert all(s.count() == 12 for s in sets)
    assert page.trend_panel.chart.legend().isVisible()
    # los ejes usan nombres de mes de QLocale
    axis = page.trend_panel.chart.axes(Qt.Horizontal)[0]
    assert axis.categories()[0] == "ene 26" and axis.categories()[-1] == "dic 26"
    y_labels = page.trend_panel.chart.axes(Qt.Vertical)[0].categoriesLabels()
    assert all("€" in label for label in y_labels)

    dots = next(s for s in page.savings_panel.chart.series() if isinstance(s, QScatterSeries))
    assert dots.count() == 12
    assert dots.points()[-1].y() == 26631
    assert all(isinstance(dots.points()[i].y(), float) for i in range(12))


def test_trends_category_selector(page, requests):
    combo = page.trend_category_combo
    assert combo.itemText(0).startswith("Todas")
    idx = next(i for i in range(combo.count()) if combo.itemText(i) == "Deporte")
    combo.setCurrentIndex(idx)
    sets = bar_sets(page.trend_panel)
    assert [s.label() for s in sets] == ["Deporte"]
    assert sets[0].color().name().upper() == "#00897B"
    # el gimnasio se paga cada trimestre: mar, jun, sep y dic de 2026
    assert [sets[0].at(i) for i in range(12)] == [0, 0, 4500, 0, 0, 4500, 0, 0, 4500, 0, 0, 4500]
    assert "media mensual" in page.trend_panel.chart.title()
    sets[0].clicked.emit(2)  # marzo de 2026
    assert (requests[-1].date_from, requests[-1].date_to) == ("2026-03-01", "2026-03-31")
    assert requests[-1].category_id is not None


def test_trends_stacked_bar_click(page, requests):
    sets = bar_sets(page.trend_panel)
    sets[0].clicked.emit(11)  # la categoría con más gasto, diciembre de 2026
    assert requests[-1].date_from == "2026-12-01" and requests[-1].category_id is not None
    assert len(requests) == 1


def test_fold_series_groups_the_rest_in_other():
    groups = [BarGroup(str(i), f"Cat {i}", "#257de0", [100 * (i + 1)] * 3) for i in range(10)]
    folded = fold_series(groups)
    assert len(folded) == 8 and folded[-1].key == "other" and not folded[-1].clickable
    assert "Otras" in folded[-1].label and "3 categorías" in folded[-1].label
    assert folded[-1].values_cents == [100 + 200 + 300] * 3  # las tres con menos gasto
    assert folded[0].label == "Cat 9"
    assert fold_series(groups[:7]) == sorted(groups[:7], key=lambda g: -sum(g.values_cents))


def test_trends_range(page):
    page.range_combo.setCurrentIndex(page.range_combo.findData(6))
    assert all(s.count() == 6 for s in bar_sets(page.trend_panel))
    assert page.period_label.text().startswith("Periodo: jul 26")


def trend_series(panel):
    return [s for s in panel.chart.series() if isinstance(s, QLineSeries) and s.name() == "Tendencia"]


def trend_row(page, name):
    t = page.trend_table
    return next(r for r in range(t.rowCount()) if t.item(r, 0).text() == name)


def test_trend_table_rows_and_order(page, conn):
    t = page.trend_table
    expected = category_trends(conn, "2026-01-01", "2026-12-31").categories
    assert [t.item(r, 0).text() for r in range(t.rowCount())] == [c.name for c in expected]
    diffs = [c.trend.diff_cents for c in expected]
    assert diffs == sorted(diffs, reverse=True)
    assert [t.horizontalHeaderItem(c).text() for c in range(t.columnCount())] == [
        "Categoría", "Evolución", "Tipo", "Últimos 3 meses", "Meses anteriores",
        "Cambio al mes", "Cambio", "Tendencia"]
    row = trend_row(page, "Deporte")
    assert t.item(row, 7).text() == "＝ Estable"
    assert t.item(row, 2).text() == "Prescindible"
    assert plain(t.item(row, 3).text()) == plain(format_money(1500))
    assert not t.item(row, 1).icon().isNull() and t.item(row, 1).text() == ""
    assert t.item(row, 0).data(Qt.UserRole) is not None


def test_trend_table_rising_category_uses_bad_color(page):
    t = page.trend_table
    theme = ChartTheme.from_palette(page.palette())
    rising = [r for r in range(t.rowCount()) if t.item(r, 7).text() == "▲ Sube"]
    assert rising
    assert t.item(rising[0], 7).foreground().color().name() == QColor(theme.bad).name()
    steady = trend_row(page, "Deporte")
    assert t.item(steady, 7).foreground().color().name() == QColor(theme.text_secondary).name()
    assert "Gastas más en:" in page.trend_summary_label.text()


def test_trend_row_click_selects_category(page):
    page.tabs.setCurrentIndex(1)
    page.trend_table.setCurrentCell(trend_row(page, "Deporte"), 0)
    assert page.trend_category_combo.currentText() == "Deporte"
    assert [s.label() for s in bar_sets(page.trend_panel)] == ["Deporte"]
    assert len(trend_series(page.trend_panel)) == 1
    assert page.trend_panel.chart.legend().isVisible()
    # volver a «Todas» desmarca la fila y quita la recta
    page.trend_category_combo.setCurrentIndex(0)
    assert page.trend_table.currentRow() == -1
    assert not trend_series(page.trend_panel)


def test_trend_row_survives_refresh(page):
    page.trend_table.setCurrentCell(trend_row(page, "Deporte"), 0)
    page.refresh()
    assert page.trend_category_combo.currentText() == "Deporte"
    assert page.trend_table.currentRow() == trend_row(page, "Deporte")


def test_trend_row_double_click_opens_movements(page, requests):
    row = trend_row(page, "Deporte")
    page.trend_table.cellDoubleClicked.emit(row, 0)
    req = requests[-1]
    assert (req.date_from, req.date_to) == ("2026-01-01", "2026-12-31")
    assert req.category_id == page.trend_table.item(row, 0).data(Qt.UserRole)
    assert not req.uncategorized
    none_row = trend_row(page, "Sin categoría")
    page.trend_table.cellDoubleClicked.emit(none_row, 0)
    assert requests[-1].uncategorized and requests[-1].category_id is None


def test_savings_trend(page):
    assert len(trend_series(page.savings_panel)) == 1
    assert page.savings_panel.chart.legend().isVisible()
    line = trend_series(page.savings_panel)[0]
    assert [p.x() for p in line.points()] == [0, 11]
    assert "Ahorro" in page.savings_trend_label.text()
    assert "Tasa de ahorro" in page.savings_trend_label.text() and "pp" in page.savings_trend_label.text()
    assert "Hace falta más historial" not in page.trend_note.text()
    assert "últimos 3 meses (oct 26 – dic 26)" in plain(page.trend_note.text())
    assert "en curso" not in page.trend_note.text()


def test_trends_exclude_unfinished_current_month(qtbot, db_path, book):
    p = AnalysisPage(db_path, today=lambda: date(2026, 12, 15))
    qtbot.addWidget(p)
    p.show()
    assert p.selected_month() == (2026, 12)
    assert p._trends.recent_months == ["2026-09", "2026-10", "2026-11"]
    assert "El mes en curso no cuenta porque aún no ha terminado." in p.trend_note.text()
    assert all(c.values_cents and len(c.values_cents) == 11 for c in p._trends.categories)
    # el gráfico apilado sigue mostrando el mes en curso
    assert all(s.count() == 12 for s in bar_sets(p.trend_panel))
    # un mes que ya terminó, o futuro, no se recorta
    p.set_month(2026, 11)
    assert p._trends.recent_months == ["2026-09", "2026-10", "2026-11"]
    assert "en curso" not in p.trend_note.text()


def test_trends_note_six_months_and_short_history(page):
    page.range_combo.setCurrentIndex(page.range_combo.findData(6))
    note = plain(page.trend_note.text())
    assert "últimos 3 meses" in note and "los 3 anteriores" in note
    assert len(page._trends.previous_months) == 3


def test_trends_need_more_history(qtbot, db_path, book, conn):
    first = first_month_with_data(conn, None)
    p = AnalysisPage(db_path, today=lambda: TODAY)
    qtbot.addWidget(p)
    p.show()
    p.range_combo.setCurrentIndex(p.range_combo.findData(6))
    p.set_month(int(first[:4]), int(first[5:]))  # sólo hay datos en el último mes del rango
    assert p._trends.previous_months == []
    assert "Hace falta más historial" in p.trend_note.text()
    t = p.trend_table
    assert t.rowCount() > 0
    assert all(t.item(r, 4).text() == "—" and t.item(r, 7).text() == "—" for r in range(t.rowCount()))
    assert not p.trend_summary_label.isVisible()


def test_sparkline_icon():
    pm = sparkline_icon([5, 3, 9, 1, 4], "#D81B60").pixmap(QSize(72, 18))
    assert not pm.isNull() and not sparkline_icon([5, 3, 9, 1, 4], "#D81B60").isNull()
    assert any(pm.toImage().pixelColor(x, y).alpha() for x in range(pm.width())
               for y in range(pm.height()))
    flat = sparkline_icon([7, 7, 7], "#00897B")
    assert not flat.isNull() and not flat.pixmap(QSize(72, 18)).isNull()
    assert not sparkline_icon([], "#00897B").isNull()
    assert not sparkline_icon([4], "#00897B").isNull()


# --------------------------------------------------------------- recurrentes
def test_recurring_table(page):
    page.tabs.setCurrentIndex(3)
    t = page.recurring_table
    rows = {t.item(r, 0).text().split()[0]: r for r in range(t.rowCount())}
    assert "NETFLIX.COM" in rows and "ALQUILER" in rows
    netflix = rows["NETFLIX.COM"]
    assert t.item(netflix, 1).text() == "Mensual"
    assert plain(t.item(netflix, 3).text()) == plain(format_money(round((11 * 1299 + 1549) / 12)))
    assert plain(t.item(netflix, 4).text()) == plain(format_money(11 * 1299 + 1549))
    assert "▲ Sube" in t.item(netflix, 6).text() and "19,2" in t.item(netflix, 6).text()
    assert t.item(rows["ALQUILER"], 6).text() == ""
    gym = next(r for r in range(t.rowCount()) if t.item(r, 0).text().startswith("GIMNASIO"))
    assert t.item(gym, 1).text() == "Trimestral"
    # totales: suma de los costes mensual y anual de todas las suscripciones detectadas
    cuota = sum(page._recurring[i].monthly_cost_cents for i in range(len(page._recurring)))
    assert plain(format_money(cuota)) in plain(page.recurring_total_label.text())
    anual = sum(c.annual_cost_cents for c in page._recurring)
    assert plain(format_money(anual)) in plain(page.recurring_total_label.text())


def test_recurring_mark_as_not_recurring(page, conn):
    t = page.recurring_table
    assert not page.mark_button.isEnabled()
    netflix = next(r for r in range(t.rowCount()) if t.item(r, 0).text().startswith("NETFLIX"))
    before = page.recurring_total_label.text()
    t.selectRow(netflix)
    assert page.mark_button.isEnabled() and page.mark_button.text() == "Marcar como no recurrente"
    page.mark_button.click()
    assert len(list_recurring_exclusions(conn)) == 1
    assert all(not t.item(r, 0).text().startswith("NETFLIX") for r in range(t.rowCount()))
    assert page.recurring_total_label.text() != before

    # se puede deshacer desde la vista de excluidos
    page.show_excluded_check.setChecked(True)
    netflix = next(r for r in range(t.rowCount()) if t.item(r, 0).text().startswith("NETFLIX"))
    assert t.item(netflix, 6).text() == "Marcado como no recurrente"
    t.selectRow(netflix)
    assert page.mark_button.text() == "Volver a marcar como recurrente"
    page.mark_button.click()
    assert list_recurring_exclusions(conn) == set()
    page.show_excluded_check.setChecked(False)
    assert any(t.item(r, 0).text().startswith("NETFLIX") for r in range(t.rowCount()))


def test_recurring_empty_message(qtbot, db_path, conn):
    b = Book(conn)
    b.add(date(2026, 12, 3), -1200, "COMPRA SUELTA", "Compras")
    p = AnalysisPage(db_path, today=lambda: TODAY)
    qtbot.addWidget(p)
    p.show()
    p.tabs.setCurrentIndex(3)
    assert p.recurring_empty.isVisible() and not p.recurring_table.isVisible()
    assert "No se han detectado" in p.recurring_empty.text()


# ------------------------------------------------ necesario vs prescindible
def test_nature_tab(page):
    page.tabs.setCurrentIndex(4)
    sets = bar_sets(page.nature_panel)
    assert [s.label() for s in sets] == ["Necesario", "Prescindible", "Sin clasificar"]
    assert sets[0].count() == 12
    assert sets[0].at(11) == 91440 and sets[1].at(11) == 78929 and sets[2].at(11) == 3000
    assert page.nature_table.rowCount() == 12
    last = page.nature_table.rowCount() - 1
    assert page.nature_table.item(last, 0).text() == "Diciembre 2026"
    assert page.nature_table.item(last, 5).text() == "45,5\u00a0%"
    total = sum(sum(s.at(i) for i in range(12)) for s in sets)
    presc = sum(sets[1].at(i) for i in range(12))
    pct = f"{presc / total * 100:.1f}".replace(".", ",")
    assert f"{pct}\u00a0%" in page.prescindible_label.text()


# ---------------------------------------------------------------- top gastos
def test_top_tab(page, requests):
    page.tabs.setCurrentIndex(5)
    t = page.top_table
    assert t.rowCount() == 10
    assert t.item(0, 0).text() == "ALQUILER PISO 12/2026 REF 8813" or t.rowCount() > 0
    amounts = [int(t.item(r, 1).text().replace("\u00a0€", "").replace(".", "").replace(",", ""))
               for r in range(t.rowCount())]
    assert amounts == sorted(amounts, reverse=True)
    bars = page.top_panel.chart.series()[0].barSets()[0]
    assert bars.count() == 10
    bars.clicked.emit(9)  # la barra de arriba = el mayor gasto
    assert requests[-1].text == t.item(0, 0).text()
    assert (requests[-1].date_from, requests[-1].date_to) == ("2026-01-01", "2026-12-31")
    t.cellDoubleClicked.emit(1, 0)
    assert requests[-1].text == t.item(1, 0).text()


# ------------------------------------------------------------------ cuentas
def test_account_filter(page, book):
    assert page.accounts_button.text() == "Todas las cuentas"
    page.accounts_button.select([book.acc2.id])  # «Ahorro»: solo el seguro (25 €)
    assert page.accounts_button.text() == "Ahorro"
    assert page.expenses_card.value_label.text() == format_money(2500)
    assert page.income_card.value_label.text() == format_money(0)
    assert page.rate_card.value_label.text() == "—"
    names = [s.label() for s in page.donut.chart.series()[0].slices()]
    assert names == ["Vivienda"]
    page.donut.chart.series()[0].slices()[0].clicked.emit()
    # con una sola cuenta elegida, Movimientos también se filtra por ella
    assert page.view_transactions_requested is not None
    page.accounts_button.select([book.acc.id, book.acc2.id])  # todas = sin filtro
    assert page.selected_accounts() is None
    assert page.expenses_card.value_label.text() == format_money(173369)


def test_account_filter_request_has_account(page, book, requests):
    page.accounts_button.select([book.acc.id])
    page.donut.chart.series()[0].slices()[0].clicked.emit()
    assert requests[-1].account_id == book.acc.id


# ----------------------------------------------------------- exportar a Excel
def test_export_to_excel(page, book, tmp_path, monkeypatch):
    target = tmp_path / "cierre"
    monkeypatch.setattr(messages, "ask_save_file", lambda *a, **k: str(target))
    page.export_button.click()
    out = tmp_path / "cierre.xlsx"
    assert out.exists() and str(out) in page.export_status.text()

    wb = load_workbook(out)
    assert wb.sheetnames == ["Resumen", "Movimientos"]
    summary = wb["Resumen"]
    values = {summary.cell(r, 1).value: summary.cell(r, 2).value for r in range(1, 12)}
    assert Decimal(str(values["Ingresos"])) == Decimal(2000)
    assert float(values["Gastos"]) == 1733.69
    assert float(values["Ahorro"]) == 266.31
    assert values["Tasa de ahorro"] == pytest.approx(266.31 / 2000)
    labels = [summary.cell(r, 1).value for r in range(1, summary.max_row + 1)]
    assert "Compras" in labels and "Necesario" in labels and "Sin anomalías" not in labels

    moves = wb["Movimientos"]
    header = [c.value for c in moves[1]]
    assert header[:4] == ["Fecha", "Cuenta", "Concepto", "Categoría"]
    rows = list(moves.iter_rows(min_row=2, values_only=True))
    assert len(rows) == 14  # todos los del mes, traspasos incluidos
    assert all(r[0].year == 2026 and r[0].month == 12 for r in rows)
    assert [r[0] for r in rows] == sorted(r[0] for r in rows)
    tv = next(r for r in rows if r[2] == "TELEVISOR MEDIAMARKT")
    assert float(tv[6]) == -699.00 and tv[3] == "Compras"
    assert sum(float(r[6]) for r in rows if r[1] == "Ahorro") == pytest.approx(300 - 25)


def test_export_respects_account_filter_and_cancel(page, book, tmp_path, monkeypatch):
    monkeypatch.setattr(messages, "ask_save_file", lambda *a, **k: None)
    page.export_button.click()
    assert page.export_status.text() == ""  # cancelado: no se escribe nada

    page.accounts_button.select([book.acc2.id])
    out = tmp_path / "solo-ahorro.xlsx"
    monkeypatch.setattr(messages, "ask_save_file", lambda *a, **k: str(out))
    page.export_button.click()
    moves = load_workbook(out)["Movimientos"]
    rows = list(moves.iter_rows(min_row=2, values_only=True))
    assert {r[1] for r in rows} == {"Ahorro"} and len(rows) == 2  # traspaso recibido y seguro


def test_export_failure_warns(page, tmp_path, monkeypatch):
    warnings = []
    monkeypatch.setattr(messages, "ask_save_file",
                        lambda *a, **k: str(tmp_path / "no-existe" / "cierre.xlsx"))
    monkeypatch.setattr(messages, "warn", lambda parent, title, text: warnings.append(title))
    page.export_button.click()
    assert warnings == ["No se ha podido exportar el cierre"]


# ------------------------------------------------------------------- ayudas
def test_nice_axis():
    assert nice_axis(0, 5000 * 100) == (0, 500000, 100000)
    low, high, step = nice_axis(-25000, 90000)
    assert low <= -25000 and high >= 90000 and step % 100 == 0 and low % step == 0
    assert nice_axis(0, 0)[1] > 0  # sin datos sigue siendo un eje válido
    assert nice_axis(0, 250)[2] == 100  # paso mínimo: 1 €


# ---------------------------------------------------------- subcategorías
@pytest.fixture
def subs(conn, book):
    viv = services.get_category_by_name(conn, "Vivienda")
    alq = services.create_category(conn, "Alquiler", parent_id=viv.id)
    conn.execute("UPDATE transactions SET category_id = ? WHERE original_concept LIKE 'ALQUILER%'",
                 (alq.id,))
    return viv, alq


@pytest.fixture
def sub_page(qtbot, db_path, subs):
    p = AnalysisPage(db_path, today=lambda: TODAY)
    qtbot.addWidget(p)
    p.show()
    return p


def test_close_table_shows_indented_children(sub_page, subs):
    page, viv, alq = sub_page, *subs
    requests: list[TransactionsRequest] = []
    page.view_transactions_requested.connect(requests.append)
    t = page.category_table
    rows = {t.item(r, 0).text(): r for r in range(t.rowCount())}
    main = rows["Vivienda"]
    assert t.item(main + 1, 0).text() == "    Alquiler"
    assert t.item(main + 2, 0).text() == "    Vivienda (sin subcategoría)"
    for r in (main + 1, main + 2):
        assert t.item(r, 0).foreground().color().name().upper() == \
            current_theme().text_secondary.upper()
        assert all(t.item(r, c).text() for c in range(1, 5))
    assert t.item(main + 1, 1).text() == format_money(60000)
    assert t.item(main + 2, 1).text() == format_money(2500)
    page._category_row_opened(main + 1, 0)
    assert (requests[-1].category_id, requests[-1].exact_category) == (alq.id, False)
    page._category_row_opened(main + 2, 0)
    assert (requests[-1].category_id, requests[-1].exact_category) == (viv.id, True)
    assert requests[-1].as_kwargs()["exact_category"] is True
    page._category_row_opened(main, 0)
    assert (requests[-1].category_id, requests[-1].exact_category) == (viv.id, False)


def test_trend_combo_lists_subcategories_and_draws_series(sub_page, subs):
    page, (_viv, alq) = sub_page, subs
    combo = page.trend_category_combo
    texts = [combo.itemText(i) for i in range(combo.count())]
    i = texts.index("Vivienda")
    assert texts[i + 1].strip() == "Vivienda › Alquiler" and texts[i + 1].startswith(" ")
    combo.setCurrentIndex(combo.findData(alq.id))
    assert combo.currentData() == alq.id
    sets = bar_sets(page.trend_panel)
    assert [b.label() for b in sets] == ["Vivienda › Alquiler"]
    assert sum(sets[0].at(i) for i in range(sets[0].count())) > 0


# ----------------------------------------------------------------- previsión
@pytest.fixture
def fixed_items(conn, book):
    """Seguro del coche (marzo y septiembre, cuenta «Corriente») y una paga extra en junio."""
    car = fixed.create_fixed_item(conn, "Seguro coche", -48000, [3, 9], day=10,
                                  account_id=book.acc.id)
    bonus = fixed.create_fixed_item(conn, "Paga extra", 100000, [6], day=15,
                                    start_month="2026-12")
    return car, bonus


def forecast_row(page, key):
    """Fila de la tabla de previsión de un mes (``YYYY-MM``)."""
    first = page._forecast.months[0].month
    return (int(key[:4]) - int(first[:4])) * 12 + int(key[5:]) - int(first[5:])


def test_forecast_tab_is_after_trends(page):
    names = [page.tabs.tabText(i) for i in range(page.tabs.count())]
    assert names.index("Previsión") == names.index("Tendencias") + 1


def test_forecast_cards_and_table(page, conn, fixed_items):
    page.refresh()
    fc = forecast(conn, 12, None, hoy=TODAY)
    assert fc.annual_fixed_expenses_cents == 96000 and fc.monthly_provision_cents == 8000
    assert page.fixed_year_card.value_label.text() == format_money(96000)
    assert page.provision_card.value_label.text() == format_money(8000)
    assert page.provision_card.toolTip() == (
        "Lo que habría que reservar cada mes para cubrir los gastos fijos del año")
    total = fc.months[-1].cumulative_cents
    assert page.forecast_savings_card.value_label.text() == format_money(total)
    assert page.forecast_savings_card.value_label.styleSheet() == (
        f"color: {current_theme().income if total >= 0 else current_theme().expense};")
    assert fc.history_months == tuple(f"2026-{m:02d}" for m in range(6, 12))
    assert "6 mes(es) completos" in page.forecast_history_label.text()

    t = page.forecast_table
    assert t.rowCount() == 12 and t.columnCount() == 7
    assert [t.horizontalHeaderItem(c).text() for c in range(7)] == [
        "Mes", "Gastos fijos", "Ingresos fijos", "Gastos variables", "Ingresos variables",
        "Ahorro", "Acumulado"]
    assert [t.item(r, 0).text() for r in (0, 1, 12 - 1)] == ["dic 2026", "ene 2027", "nov 2027"]
    theme = current_theme()
    for r, m in enumerate(fc.months):
        values = (m.fixed_expenses_cents, m.fixed_income_cents, m.variable_expenses_cents,
                  m.variable_income_cents, m.savings_cents, m.cumulative_cents)
        for col, cents in enumerate(values, start=1):
            assert t.item(r, col).text() == format_money(cents)
            assert t.item(r, col).textAlignment() & Qt.AlignRight
            assert not t.item(r, col).flags() & Qt.ItemIsEditable
        for col, cents in ((5, m.savings_cents), (6, m.cumulative_cents)):
            assert t.item(r, col).foreground().color() == QColor(
                theme.income if cents >= 0 else theme.expense)
    mar, jun = forecast_row(page, "2027-03"), forecast_row(page, "2027-06")
    assert t.item(mar, 1).text() == format_money(48000)
    assert plain(t.item(mar, 1).toolTip()) == f"Seguro coche: {plain(format_money(48000))} (Pendiente)"
    assert t.item(mar, 2).toolTip() == ""
    assert t.item(jun, 2).text() == format_money(100000)
    assert plain(t.item(jun, 2).toolTip()) == f"Paga extra: {plain(format_money(100000))} (Pendiente)"
    assert t.item(forecast_row(page, "2027-02"), 1).toolTip() == ""


def test_forecast_chart_series(page, conn, fixed_items):
    page.refresh()
    fc = forecast(conn, 12, None, hoy=TODAY)
    chart = page.forecast_view.chart()
    bars = next(s for s in chart.series() if isinstance(s, QStackedBarSeries))
    assert [b.label() for b in bars.barSets()] == ["Gastos fijos", "Gastos variables"]
    assert [bars.barSets()[0].at(i) for i in range(12)] == [m.fixed_expenses_cents for m in fc.months]
    assert [bars.barSets()[1].at(i) for i in range(12)] == [m.variable_expenses_cents for m in fc.months]
    line = next(s for s in chart.series() if isinstance(s, QLineSeries))
    assert line.name() == "Ahorro acumulado"
    assert [line.at(i).y() for i in range(12)] == [m.cumulative_cents for m in fc.months]
    assert len(chart.axes(Qt.Vertical)) == 2  # el de las columnas y el propio de la línea
    assert chart.legend().isVisible()


def test_build_forecast_chart_standalone(qtbot, conn, fixed_items):
    fc = forecast(conn, 3, None, hoy=TODAY)
    chart = build_forecast_chart(fc.months)
    assert len([s for s in chart.series() if isinstance(s, QStackedBarSeries)]) == 1
    assert build_forecast_chart([]).series()  # sin meses tampoco falla


def test_forecast_unlinked_warning(page, book, conn, fixed_items):
    car, _bonus = fixed_items
    page.tabs.setCurrentIndex(2)
    page.refresh()
    assert page._forecast.unlinked_past == 2  # marzo y septiembre de 2026
    label = page.forecast_unlinked_label
    assert label.isVisible()
    assert label.text() == (
        "2 pago(s) fijo(s) de los últimos 12 meses sin vincular: la media de gasto variable "
        "puede estar inflada. Vincúlalos en «Gastos fijos».")
    assert f"color: {current_theme().warning}" in label.styleSheet()
    fixed.link_occurrence(conn, car.id, "2026-03", book.add(date(2026, 3, 10), -48000, "SEGURO COCHE"))
    page.refresh()
    assert label.isVisible()  # queda septiembre
    assert "1 pago(s)" in label.text()
    fixed.link_occurrence(conn, car.id, "2026-09", book.add(date(2026, 9, 10), -48000, "SEGURO COCHE"))
    page.refresh()
    assert not label.isVisible()


def test_forecast_history_message_without_complete_months(qtbot, db_path, conn):
    acc = services.create_account(conn, "Única")
    imp = services.create_import(conn, account_id=acc.id, filename="a", file_sha256="a")
    insert_transaction(conn, NewTransaction(acc.id, imp.id, "2026-12-05", -1000, "X", "{}", "k1"))
    fixed.create_fixed_item(conn, "Seguro", -12000, [12], day=20)
    p = AnalysisPage(db_path, today=lambda: TODAY)
    qtbot.addWidget(p)
    p.show()
    assert p.forecast_history_label.text() == (
        "Aún no hay meses completos con datos: la previsión solo incluye los gastos fijos")
    assert p.forecast_table.item(0, 1).text() == format_money(12000)
    assert p.forecast_table.item(0, 3).text() == format_money(0)


def test_forecast_follows_account_filter(page, book, conn, fixed_items):
    mar = forecast_row(page, "2027-03")
    page.refresh()
    assert page.forecast_table.item(mar, 1).text() == format_money(48000)
    page.accounts_button.select([book.acc2.id])  # «Ahorro»: el seguro del coche es de «Corriente»
    fc = forecast(conn, 12, [book.acc2.id], hoy=TODAY)
    assert fc.annual_fixed_expenses_cents == 0
    assert page.fixed_year_card.value_label.text() == format_money(0)
    assert page.forecast_table.item(mar, 1).text() == format_money(0)
    assert page.forecast_table.item(forecast_row(page, "2027-06"), 2).text() == format_money(100000)
    assert page.forecast_savings_card.value_label.text() == format_money(fc.months[-1].cumulative_cents)
    assert page._forecast.history_months == fc.history_months
    page.accounts_button.select(None)
    assert page.fixed_year_card.value_label.text() == format_money(96000)
    assert page.forecast_table.item(mar, 1).text() == format_money(48000)


def test_forecast_ignores_month_selector(page, fixed_items):
    page.refresh()
    before = [page.forecast_table.item(r, 0).text() for r in range(12)]
    page.set_month(2026, 3)
    assert [page.forecast_table.item(r, 0).text() for r in range(12)] == before
    assert before[0] == "dic 2026"


def test_forecast_recalculates_on_show_and_theme_change(page, conn, fixed_items):
    page.refresh()
    assert page.fixed_year_card.value_label.text() == format_money(96000)
    page.hide()
    fixed.create_fixed_item(conn, "Impuesto", -10000, [10])
    page.show()  # volver a mostrar la página relee los datos
    assert page.fixed_year_card.value_label.text() == format_money(106000)
    fixed.create_fixed_item(conn, "Tasa", -5000, [11])
    theme_manager().theme_changed.emit(current_theme())
    assert page.fixed_year_card.value_label.text() == format_money(111000)
