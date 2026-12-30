"""Exportación del cierre de mes a Excel (hoja de resumen y hoja de movimientos)."""
from __future__ import annotations

import csv
import sqlite3
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from afm.analytics.common import month_bounds, nature_label, uncategorized_label
from afm.analytics.report import MonthCloseReport, month_close_report
from afm.analytics.spending import CategorySpend
from afm.analytics.summary import Baseline
from afm.db import services, transactions
from afm.db.models import Transaction, TransactionFilter
from afm.db.splits import REMAINDER, SplitLine, split_lines
from afm.i18n import tr

_CTX = "Exportación"
MONEY_FORMAT = '#,##0.00\\ "€";[Red]\\-#,##0.00\\ "€"'
PERCENT_FORMAT = "0.0%"
DATE_FORMAT = "dd/mm/yyyy"
_HEADER_FILL = PatternFill("solid", fgColor="DDE7F5")
_BOLD = Font(bold=True)


def _money(cents: int) -> Decimal:
    """Céntimos → Decimal en euros (openpyxl lo escribe como número sin pasar por float)."""
    return Decimal(cents).scaleb(-2)


def _put(ws: Worksheet, row: int, col: int, value: Any, *, fmt: str | None = None,
         bold: bool = False) -> None:
    cell = ws.cell(row=row, column=col, value=value)
    if fmt:
        cell.number_format = fmt
    if bold:
        cell.font = _BOLD


def _header(ws: Worksheet, row: int, labels: Sequence[str]) -> None:
    for col, label in enumerate(labels, 1):
        cell = ws.cell(row=row, column=col, value=label)
        cell.font = _BOLD
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(horizontal="left" if col == 1 else "center", wrap_text=True)


def _diff(b: Baseline | None) -> Decimal | None:
    return _money(b.diff_cents) if b else None


def split_label() -> str:
    """Lo que pone en la columna de categoría un movimiento dividido."""
    return tr(_CTX, "Dividido")


def _lines(t: Transaction) -> list[tuple[str, SplitLine]]:
    """Líneas de un movimiento dividido con su etiqueta («↳ Parte 1», «↳ Resto»)."""
    out: list[tuple[str, SplitLine]] = []
    n = 0
    for line in split_lines(t.amount_cents, t.category_id, t.splits):
        if line.kind == REMAINDER:
            label = tr(_CTX, "Resto")
        else:
            n += 1
            label = tr(_CTX, "Parte {}").format(n)
        out.append(("↳ " + label, line))
    return out


def _transfer_with(t: Transaction, accounts: dict[int, str]) -> str:
    """Nombre de la otra cuenta si el movimiento está vinculado como transferencia; si no, vacío."""
    return accounts.get(t.transfer.other_account_id, "") if t.transfer else ""


def _widths(ws: Worksheet, widths: Sequence[int]) -> None:
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w


def _category_row(ws: Worksheet, row: int, c: CategorySpend, label: str,
                  previous: dict[int | None, int]) -> int:
    _put(ws, row, 1, label)
    _put(ws, row, 2, _money(c.amount_cents), fmt=MONEY_FORMAT)
    _put(ws, row, 3, c.share, fmt=PERCENT_FORMAT)
    _put(ws, row, 4, nature_label(c.nature))
    prev = previous.get(c.category_id, 0)
    _put(ws, row, 5, _money(prev), fmt=MONEY_FORMAT)
    _put(ws, row, 6, _money(c.amount_cents - prev), fmt=MONEY_FORMAT)
    return row


def _summary_sheet(ws: Worksheet, report: MonthCloseReport, account_names: str) -> None:
    s = report.summary
    month_name = f"{report.month:02d}/{report.year}"
    _put(ws, 1, 1, tr(_CTX, "Cierre de mes {}").format(month_name), bold=True)
    _put(ws, 2, 1, tr(_CTX, "Cuentas: {}").format(account_names))

    row = 4
    _header(ws, row, [tr(_CTX, "Resumen"), tr(_CTX, "Importe"),
                      tr(_CTX, "Dif. con la media de 3 meses"),
                      tr(_CTX, "Dif. con la media de 12 meses")])
    for label, value, comp in ((tr(_CTX, "Ingresos"), s.income_cents, s.income_vs),
                               (tr(_CTX, "Gastos"), s.expenses_cents, s.expenses_vs),
                               (tr(_CTX, "Ahorro"), s.savings_cents, s.savings_vs)):
        row += 1
        _put(ws, row, 1, label)
        _put(ws, row, 2, _money(value), fmt=MONEY_FORMAT)
        _put(ws, row, 3, _diff(comp.avg3), fmt=MONEY_FORMAT)
        _put(ws, row, 4, _diff(comp.avg12), fmt=MONEY_FORMAT)
    row += 1
    _put(ws, row, 1, tr(_CTX, "Tasa de ahorro"))
    _put(ws, row, 2, s.savings_rate, fmt=PERCENT_FORMAT)
    row += 1
    _put(ws, row, 1, tr(_CTX, "Movimientos"))
    _put(ws, row, 2, s.n_transactions)

    row += 2
    _header(ws, row, [tr(_CTX, "Gasto por categoría"), tr(_CTX, "Importe"),
                      tr(_CTX, "% del gasto"), tr(_CTX, "Tipo"), tr(_CTX, "Mes anterior"),
                      tr(_CTX, "Diferencia")])
    previous = {c.category_id: c.amount_cents for c in report.previous_categories}
    previous_subs = {s.category_id: s.amount_cents
                     for c in report.previous_categories for s in c.children}
    for c in report.categories:
        row = _category_row(ws, row + 1, c, c.name, previous)
        for sub in c.children:  # subcategorías sangradas bajo su principal
            row = _category_row(ws, row + 1, sub, "   " + sub.name, previous_subs)

    row += 2
    _header(ws, row, [tr(_CTX, "Necesario / prescindible"), tr(_CTX, "Importe"),
                      tr(_CTX, "% del gasto")])
    n = report.nature
    for key, value in (("necesario", n.necesario_cents), ("prescindible", n.prescindible_cents),
                       ("sin_clasificar", n.sin_clasificar_cents)):
        row += 1
        _put(ws, row, 1, nature_label(key))
        _put(ws, row, 2, _money(value), fmt=MONEY_FORMAT)
        _put(ws, row, 3, value / n.total_cents if n.total_cents else None, fmt=PERCENT_FORMAT)

    row += 2
    _header(ws, row, [tr(_CTX, "Conceptos con más gasto"), tr(_CTX, "Importe"),
                      tr(_CTX, "Movimientos")])
    for c in report.top_concepts:
        row += 1
        _put(ws, row, 1, c.concept)
        _put(ws, row, 2, _money(c.amount_cents), fmt=MONEY_FORMAT)
        _put(ws, row, 3, c.n_transactions)

    row += 2
    _header(ws, row, [tr(_CTX, "Anomalías"), tr(_CTX, "Importe"), tr(_CTX, "Referencia"),
                      tr(_CTX, "Detalle")])
    for a in report.anomalies.categories:
        row += 1
        _put(ws, row, 1, tr(_CTX, "Categoría: {}").format(a.name))
        _put(ws, row, 2, _money(a.amount_cents), fmt=MONEY_FORMAT)
        _put(ws, row, 3, _money(a.mean_cents), fmt=MONEY_FORMAT)
        _put(ws, row, 4, tr(_CTX, "Gasto medio de los meses anteriores"))
    for t in report.anomalies.transactions:
        row += 1
        _put(ws, row, 1, tr(_CTX, "Movimiento: {}").format(t.concept))
        _put(ws, row, 2, _money(t.amount_cents), fmt=MONEY_FORMAT)
        _put(ws, row, 3, _money(t.median_cents), fmt=MONEY_FORMAT)
        _put(ws, row, 4, tr(_CTX, "Mediana de «{}»").format(t.category_name))
    if not report.anomalies.categories and not report.anomalies.transactions:
        row += 1
        _put(ws, row, 1, tr(_CTX, "Sin anomalías"))
    _widths(ws, [42, 16, 22, 22, 16, 16])


def _movements_sheet(ws: Worksheet, conn: sqlite3.Connection, year: int, month: int,
                     cuentas: Sequence[int] | None) -> None:
    first, last = month_bounds(year, month)
    accounts = {a.id: a.name for a in services.list_accounts(conn)}
    categories = {c.id: c for c in services.list_categories(conn, include_archived=True)}
    wanted = None if cuentas is None else set(cuentas)
    _header(ws, 1, [tr(_CTX, "Fecha"), tr(_CTX, "Cuenta"), tr(_CTX, "Concepto"),
                    tr(_CTX, "Categoría"), tr(_CTX, "Tipo"), tr(_CTX, "Etiquetas"),
                    tr(_CTX, "Importe"), tr(_CTX, "Notas"), tr(_CTX, "Transferencia con")])
    txs = transactions.list_transactions(conn, TransactionFilter(date_from=first, date_to=last),
                                         newest_first=False)
    row = 1
    for t in txs:
        if wanted is not None and t.account_id not in wanted:
            continue
        cat = categories.get(t.category_id) if t.category_id is not None else None
        row += 1
        _put(ws, row, 1, date.fromisoformat(t.op_date), fmt=DATE_FORMAT)
        _put(ws, row, 2, accounts.get(t.account_id, ""))
        _put(ws, row, 3, t.display_concept)
        if t.splits:
            _put(ws, row, 4, split_label())
        else:
            _put(ws, row, 4, cat.name if cat else uncategorized_label())
            _put(ws, row, 5, nature_label(cat.nature) if cat else "")
        _put(ws, row, 6, ", ".join(g.name for g in t.tags))
        _put(ws, row, 7, _money(t.amount_cents), fmt=MONEY_FORMAT)
        _put(ws, row, 8, t.notes or "")
        _put(ws, row, 9, _transfer_with(t, accounts))
        for label, line in _lines(t):  # partes y resto, debajo del movimiento
            lcat = categories.get(line.category_id) if line.category_id is not None else None
            row += 1
            _put(ws, row, 3, label)
            _put(ws, row, 4, lcat.name if lcat else uncategorized_label())
            _put(ws, row, 5, nature_label(lcat.nature) if lcat else "")
            _put(ws, row, 7, _money(line.amount_cents), fmt=MONEY_FORMAT)
            _put(ws, row, 8, line.notes or "")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:I{max(row, 2)}"
    _widths(ws, [12, 18, 48, 22, 16, 24, 14, 30, 18])


def export_month_close(conn: sqlite3.Connection, year: int, month: int, path: Path | str,
                       cuentas: Sequence[int] | None = None, *,
                       report: MonthCloseReport | None = None) -> Path:
    """Escribe el cierre de un mes en un .xlsx: hoja «Resumen» y hoja «Movimientos».

    Los importes se guardan como números (euros con dos decimales exactos) con formato de moneda.
    La hoja de movimientos incluye todos los del mes (también las transferencias, que no cuentan
    en el resumen) de las cuentas indicadas (``None`` = todas). Un movimiento dividido pone
    «Dividido» en la categoría y lleva debajo sus partes y su resto («↳»), con su importe y su
    categoría. La columna «Transferencia con» lleva el nombre de la otra cuenta si el movimiento
    está vinculado como transferencia (vacía si no).
    """
    report = report or month_close_report(conn, year, month, cuentas)
    names = {a.id: a.name for a in services.list_accounts(conn)}
    if cuentas is None:
        account_names = tr(_CTX, "todas")
    else:
        account_names = ", ".join(names[i] for i in cuentas if i in names) or "—"
    wb = Workbook()
    summary = wb.active
    summary.title = tr(_CTX, "Resumen")
    _summary_sheet(summary, report, account_names)
    _movements_sheet(wb.create_sheet(tr(_CTX, "Movimientos")), conn, year, month, cuentas)
    out = Path(path)
    wb.save(out)
    return out


def export_transactions(conn: sqlite3.Connection, path: Path | str) -> Path:
    """Exporta todos los movimientos a .csv (UTF-8 con BOM, «;») o .xlsx según la extensión.

    Columnas: fecha, cuenta, concepto original, concepto mostrado, categoría, etiquetas,
    importe (euros con dos decimales), notas y «Transferencia con» (la otra cuenta si el
    movimiento está vinculado como transferencia). Un movimiento dividido pone «Dividido» en la
    categoría y lleva debajo una fila por parte y por resto («↳ Parte 1», «↳ Resto»), con su
    importe, su categoría y su nota."""
    out = Path(path)
    accounts = {a.id: a.name for a in services.list_accounts(conn)}
    categories = {c.id: c.name for c in services.list_categories(conn, include_archived=True)}
    headers = [tr(_CTX, "Fecha"), tr(_CTX, "Cuenta"), tr(_CTX, "Concepto original"),
               tr(_CTX, "Concepto mostrado"), tr(_CTX, "Categoría"), tr(_CTX, "Etiquetas"),
               tr(_CTX, "Importe"), tr(_CTX, "Notas"), tr(_CTX, "Transferencia con")]
    txs = transactions.list_transactions(conn, newest_first=False)
    xlsx = out.suffix.lower() == ".xlsx"
    def money(cents: int) -> Decimal | str:
        d = _money(cents)
        return d if xlsx else f"{d:.2f}".replace(".", ",")

    def category(cid: int | None) -> str:
        return categories.get(cid, "") if cid is not None else ""

    rows: list[list[Any]] = []
    for t in txs:
        rows.append([date.fromisoformat(t.op_date) if xlsx else t.op_date,
                     accounts.get(t.account_id, ""), t.original_concept, t.display_concept,
                     split_label() if t.splits else category(t.category_id),
                     ", ".join(g.name for g in t.tags), money(t.amount_cents), t.notes or "",
                     _transfer_with(t, accounts)])
        for label, line in _lines(t):
            rows.append([None if xlsx else "", "", "", label, category(line.category_id), "",
                         money(line.amount_cents), line.notes or "", ""])
    if xlsx:
        wb = Workbook()
        ws = wb.active
        ws.title = tr(_CTX, "Movimientos")
        _header(ws, 1, headers)
        for r, row in enumerate(rows, 2):
            for c, v in enumerate(row, 1):
                if v is None:
                    continue
                _put(ws, r, c, v, fmt=DATE_FORMAT if c == 1 else MONEY_FORMAT if c == 7 else None)
        ws.freeze_panes = "A2"
        _widths(ws, [12, 18, 48, 40, 22, 24, 14, 30, 18])
        wb.save(out)
    else:
        with open(out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(headers)
            w.writerows(rows)
    return out
