"""Gastos fijos: ocurrencias previstas por mes y búsqueda de los movimientos que las cumplen.

Una *ocurrencia* es un gasto fijo (`afm.db.fixed.FixedItem`) en un mes concreto. Su estado
sale de los vínculos guardados y de la fecha de hoy:

- ``pagado``: vinculada a un movimiento (el importe es el real);
- ``omitido``: el usuario la ha marcado como «no toca este mes»;
- ``pendiente``: sin vincular y con la ventana de búsqueda aún abierta o por llegar;
- ``vencido``: sin vincular y con la ventana de búsqueda ya pasada.

Nada se vincula por su cuenta: `find_candidates` y `suggest_links` solo proponen; el usuario
confirma con `afm.db.fixed.link_occurrence`. Todo en céntimos enteros; fechas ISO.
"""
from __future__ import annotations

import calendar
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction

from afm.analytics.common import month_bounds, months_between
from afm.db import fixed as fixed_db
from afm.db import services
from afm.db.connection import fold
from afm.db.fixed import FixedItem
from afm.db.models import Category, Transaction, TransactionFilter
from afm.db.taxonomy import family_ids
from afm.db.transactions import get_transactions, list_transactions
from afm.i18n import tr

PAGADO = "pagado"
OMITIDO = "omitido"
PENDIENTE = "pendiente"
VENCIDO = "vencido"
STATUSES = (PAGADO, OMITIDO, PENDIENTE, VENCIDO)

DEFAULT_DAY = 15  # día esperado de los gastos fijos sin día fijo
MATCH_DAYS = 10  # margen de días alrededor de la fecha esperada para buscar el movimiento
MATCH_SHARE = Fraction(15, 100)  # margen de importe relativo (15 %) …
MATCH_MIN_CENTS = 500  # … o absoluto (5 €): el que sea mayor
CANDIDATE_LIMIT = 5


def status_label(status: str) -> str:
    """Nombre traducido de un estado."""
    labels = {
        PAGADO: tr("Gastos fijos", "Pagado"),
        OMITIDO: tr("Gastos fijos", "Omitido"),
        PENDIENTE: tr("Gastos fijos", "Pendiente"),
        VENCIDO: tr("Gastos fijos", "Vencido"),
    }
    return labels.get(status, status)


@dataclass(frozen=True, slots=True)
class Occurrence:
    item: FixedItem
    period: str  # YYYY-MM
    expected_date: str  # ISO; sin día fijo, el día 15 del mes
    approximate: bool  # True si el gasto fijo no tiene día fijo
    status: str  # PAGADO | OMITIDO | PENDIENTE | VENCIDO
    transaction: Transaction | None  # el movimiento vinculado (solo si está pagado)
    amount_cents: int  # el real si está pagado; si no, el estimado


@dataclass(frozen=True, slots=True)
class Candidate:
    transaction: Transaction
    score: int  # 0-100, orientativo; el orden lo dan texto, importe y días (ver `find_candidates`)
    text_match: bool  # el concepto del movimiento contiene las palabras del gasto fijo
    amount_diff_cents: int  # |importe del movimiento − importe estimado|
    days_diff: int  # días de distancia a la fecha esperada (sin día fijo: al mes, 0 dentro)


# ------------------------------------------------------------------ fechas
def _month_key(value: str | date) -> str:
    if isinstance(value, date):
        return f"{value.year:04d}-{value.month:02d}"
    return fixed_db.check_month(value)


def _first_of(period: str) -> date:
    return date(int(period[:4]), int(period[5:7]), 1)


def _expected(item: FixedItem, period: str) -> tuple[date, bool]:
    """Fecha esperada y si es aproximada (sin día fijo). Un día 31 en febrero cae el último."""
    year, month = int(period[:4]), int(period[5:7])
    if item.day is None:
        return date(year, month, DEFAULT_DAY), True
    return date(year, month, min(item.day, calendar.monthrange(year, month)[1])), False


def _window(item: FixedItem, period: str) -> tuple[date, date]:
    """Rango de fechas en que se busca el movimiento: la fecha esperada ±MATCH_DAYS o, sin día
    fijo, el mes entero ±MATCH_DAYS."""
    margin = timedelta(days=MATCH_DAYS)
    if item.day is None:
        first, last = month_bounds(int(period[:4]), int(period[5:7]))
        return date.fromisoformat(first) - margin, date.fromisoformat(last) + margin
    e, _ = _expected(item, period)
    return e - margin, e + margin


def _applies(item: FixedItem, period: str) -> bool:
    if not item.months & (1 << (int(period[5:7]) - 1)):
        return False
    if item.start_month and period < item.start_month:
        return False
    return not (item.end_month and period > item.end_month)


def _today(hoy: str | date | None) -> date:
    if hoy is None:
        return date.today()
    return date.fromisoformat(hoy[:10]) if isinstance(hoy, str) else hoy


# ------------------------------------------------------------- ocurrencias
def occurrences(conn: sqlite3.Connection, desde_month: str | date, hasta_month: str | date, *,
                hoy: str | date | None = None) -> list[Occurrence]:
    """Ocurrencias de los gastos fijos activos entre dos meses (``YYYY-MM``, ambos incluidos),
    ordenadas por fecha esperada. Respetan los meses marcados y `start_month`/`end_month`.
    `hoy` (por defecto, la fecha actual) decide si una ocurrencia sin vincular es pendiente o
    vencida."""
    desde, hasta = _month_key(desde_month), _month_key(hasta_month)
    today = _today(hoy)
    items = fixed_db.list_fixed_items(conn)
    links = {(lk.item_id, lk.period): lk for lk in fixed_db.list_links(conn)
             if desde <= lk.period <= hasta}
    txs = {t.id: t for t in get_transactions(
        conn, [lk.transaction_id for lk in links.values() if lk.transaction_id is not None])}
    out: list[Occurrence] = []
    for period in months_between(_first_of(desde), _first_of(hasta)):
        for item in items:
            if not _applies(item, period):
                continue
            expected, approx = _expected(item, period)
            link = links.get((item.id, period))
            tx = txs.get(link.transaction_id) if link and link.transaction_id is not None else None
            if tx is not None:
                status, amount = PAGADO, tx.amount_cents
            elif link is not None and link.transaction_id is None:
                status, amount = OMITIDO, item.amount_cents
            else:
                status = VENCIDO if today > _window(item, period)[1] else PENDIENTE
                amount = item.amount_cents
            out.append(Occurrence(item, period, expected.isoformat(), approx, status, tx, amount))
    out.sort(key=lambda o: (o.expected_date, o.item.concept.casefold(), o.item.id))
    return out


# ------------------------------------------------------------- candidatos
@dataclass(slots=True)
class _Pool:
    """Movimientos de un rango y datos auxiliares, cargados una vez para varias búsquedas."""

    txs: list[Transaction]
    linked: set[int]
    categories: list[Category]


def _load_pool(conn: sqlite3.Connection, lo: date, hi: date, *, account_id: int | None = None,
               kind: str | None = None) -> _Pool:
    txs = list_transactions(conn, TransactionFilter(
        date_from=lo.isoformat(), date_to=hi.isoformat(), account_id=account_id, kind=kind))
    return _Pool(txs, fixed_db.linked_transaction_ids(conn),
                 services.list_categories(conn, include_archived=True))


def _score(text_match: bool, amount_diff: int, tolerance: Fraction, days: int) -> int:
    """0-100: texto 60, importe hasta 25 (más cuanto más cerca) y fecha hasta 15."""
    amount_part = int(25 * (1 - Fraction(amount_diff) / tolerance)) if tolerance else 0
    days_part = 15 * (MATCH_DAYS - days) // MATCH_DAYS
    return (60 if text_match else 0) + max(amount_part, 0) + max(days_part, 0)


def _candidates(item: FixedItem, period: str, pool: _Pool, limit: int) -> list[Candidate]:
    lo, hi = _window(item, period)
    expected, approx = _expected(item, period)
    first, last = month_bounds(expected.year, expected.month)
    first_d, last_d = date.fromisoformat(first), date.fromisoformat(last)
    tolerance = max(abs(item.amount_cents) * MATCH_SHARE, Fraction(MATCH_MIN_CENTS))
    words = fold(item.match_text or item.concept).split()
    family = (family_ids(pool.categories, item.category_id)
              if item.category_id is not None else set())
    negative = item.amount_cents < 0
    found: list[Candidate] = []
    for tx in pool.txs:
        if (tx.splits or tx.id in pool.linked or (tx.amount_cents < 0) != negative
                or tx.amount_cents == 0
                or (item.account_id is not None and tx.account_id != item.account_id)):
            continue
        day = date.fromisoformat(tx.op_date[:10])
        if not lo <= day <= hi:
            continue
        diff = abs(tx.amount_cents - item.amount_cents)
        if diff > tolerance:
            continue
        text_match = bool(words) and any(
            all(w in text for w in words)
            for text in (fold(tx.display_concept), fold(tx.original_concept)))
        if not text_match and tx.category_id not in family:
            continue
        if approx:
            days = 0 if first_d <= day <= last_d else min(abs((day - first_d).days),
                                                         abs((day - last_d).days))
        else:
            days = abs((day - expected).days)
        found.append(Candidate(tx, _score(text_match, diff, tolerance, days), text_match, diff,
                               days))
    found.sort(key=lambda c: (not c.text_match, c.amount_diff_cents, c.days_diff,
                              c.transaction.op_date, c.transaction.id))
    return found[:limit]


def find_candidates(conn: sqlite3.Connection, item: FixedItem, period: str | date, *,
                    limit: int = CANDIDATE_LIMIT) -> list[Candidate]:
    """Movimientos que podrían ser la ocurrencia `period` de `item`.

    Cumplen todos: son movimientos enteros (sin dividir) no vinculados a ningún gasto fijo; del
    mismo signo; de la misma cuenta si el gasto fijo tiene una; con fecha a ±`MATCH_DAYS` de la
    esperada (sin día fijo, del mes entero ±`MATCH_DAYS`); con un importe a ±`MATCH_SHARE` o
    ±`MATCH_MIN_CENTS` del estimado (lo que sea mayor); y o bien contienen todas las palabras de
    `match_text` (o del concepto) en su concepto, o bien tienen la categoría del gasto fijo (o
    una subcategoría suya). Orden: coincidencia de texto, diferencia de importe y días.
    """
    key = _month_key(period)
    lo, hi = _window(item, key)
    pool = _load_pool(conn, lo, hi, account_id=item.account_id,
                      kind="expense" if item.amount_cents < 0 else "income")
    return _candidates(item, key, pool, limit)


def suggest_links(conn: sqlite3.Connection, desde_month: str | date, hasta_month: str | date, *,
                  hoy: str | date | None = None) -> list[tuple[Occurrence, list[Candidate]]]:
    """Las ocurrencias pendientes o vencidas del rango que tienen candidatos, con ellos. Solo
    propone: no vincula nada."""
    open_occs = [o for o in occurrences(conn, desde_month, hasta_month, hoy=hoy)
                 if o.status in (PENDIENTE, VENCIDO)]
    if not open_occs:
        return []
    windows = [_window(o.item, o.period) for o in open_occs]
    pool = _load_pool(conn, min(w[0] for w in windows), max(w[1] for w in windows))
    out = []
    for occ in open_occs:
        cands = _candidates(occ.item, occ.period, pool, CANDIDATE_LIMIT)
        if cands:
            out.append((occ, cands))
    return out
