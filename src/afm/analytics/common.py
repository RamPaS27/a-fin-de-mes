"""Utilidades compartidas por los cálculos de análisis.

Reglas comunes: todo en céntimos enteros; se trabaja sobre las líneas de `v_ledger` (los
movimientos divididos cuentan por sus partes y su resto, cada una con su categoría); las líneas
de categorías con naturaleza «transferencia» y las de movimientos vinculados como transferencia
entre cuentas (`afm.db.transfers`) no cuentan como ingresos ni gastos, ni siquiera filtrando
una sola cuenta ni con una categoría normal; el filtro de cuentas `cuentas` es una secuencia de ids (``None`` = todas; secuencia vacía = ninguna).
"""
from __future__ import annotations

import calendar
import sqlite3
from collections.abc import Sequence
from datetime import date
from typing import Any

from afm.i18n import tr

DateLike = str | date

NATURE_NECESARIO = "necesario"
NATURE_PRESCINDIBLE = "prescindible"
NATURE_SIN_CLASIFICAR = "sin_clasificar"
#: Naturalezas en que se reparte el gasto, en orden de presentación.
EXPENSE_NATURES = (NATURE_NECESARIO, NATURE_PRESCINDIBLE, NATURE_SIN_CLASIFICAR)

UNCATEGORIZED_COLOR = "#9E9E9E"
NATURE_COLORS = {
    NATURE_NECESARIO: "#1E88E5",
    NATURE_PRESCINDIBLE: "#F9A825",
    NATURE_SIN_CLASIFICAR: "#9E9E9E",
}


def nature_label(nature: str) -> str:
    """Nombre traducido de una naturaleza."""
    labels = {
        "necesario": tr("Análisis", "Necesario"),
        "prescindible": tr("Análisis", "Prescindible"),
        "sin_clasificar": tr("Análisis", "Sin clasificar"),
        "ingreso": tr("Análisis", "Ingreso"),
        "transferencia": tr("Análisis", "Transferencia"),
    }
    return labels.get(nature, nature)


def uncategorized_label() -> str:
    return tr("Análisis", "Sin categoría")


def expense_nature(nature: str | None) -> str:
    """Naturaleza con la que cuenta un gasto: lo que no es necesario/prescindible, sin clasificar."""
    return nature if nature in (NATURE_NECESARIO, NATURE_PRESCINDIBLE) else NATURE_SIN_CLASIFICAR  # type: ignore[return-value]


# ------------------------------------------------------------------ fechas
def to_iso(d: DateLike) -> str:
    return d if isinstance(d, str) else d.isoformat()


def to_date(d: DateLike) -> date:
    return d if isinstance(d, date) else date.fromisoformat(d)


def add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    idx = year * 12 + (month - 1) + delta
    return idx // 12, idx % 12 + 1


def add_months_to_date(d: date, delta: int) -> date:
    """Suma meses de calendario recortando el día (31 ene + 1 mes = 28/29 feb)."""
    y, m = add_months(d.year, d.month, delta)
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def month_key(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def month_bounds(year: int, month: int) -> tuple[str, str]:
    """Primer y último día del mes, en ISO."""
    last = calendar.monthrange(year, month)[1]
    return f"{year:04d}-{month:02d}-01", f"{year:04d}-{month:02d}-{last:02d}"


def months_between(desde: DateLike, hasta: DateLike) -> list[str]:
    """Claves ``YYYY-MM`` de todos los meses que toca el rango (ambos incluidos)."""
    d, h = to_date(desde), to_date(hasta)
    out: list[str] = []
    y, m = d.year, d.month
    while (y, m) <= (h.year, h.month):
        out.append(month_key(y, m))
        y, m = add_months(y, m, 1)
    return out


# --------------------------------------------------------------------- SQL
def query(conn: sqlite3.Connection, select: str, desde: DateLike, hasta: DateLike,
          cuentas: Sequence[int] | None, *, where: str = "", params: Sequence[Any] = (),
          tail: str = "") -> list[sqlite3.Row]:
    """SELECT sobre las líneas de los movimientos del rango, sin transferencias y con filtro de
    cuentas. Excluye siempre las líneas de movimientos vinculados como transferencia (cualquiera
    que sea su categoría y aunque se filtre una sola cuenta) y las de categoría «transferencia».

    Alias disponibles: ``t`` (v_ledger: una línea por movimiento sin dividir, por parte y por
    resto distinto de cero; ``t.id`` es el id del movimiento y se repite en las líneas de un
    movimiento dividido, así que para contar movimientos usa ``COUNT(DISTINCT t.id)``;
    ``t.amount_cents`` y ``t.category_id`` son los de la línea), ``c`` (categories, LEFT JOIN:
    ``c.id`` es NULL si la línea no tiene categoría) y ``p`` (categories, LEFT JOIN: la categoría principal
    de ``c``; es NULL si ``c`` ya es principal o no hay categoría). La categoría principal de un
    línea es ``COALESCE(p.id, c.id)``. La exclusión por categoría mira ``c.nature``; la de vinculados, ``v_transfer_tx``.
    """
    sql = (f"SELECT {select} FROM v_ledger t "
           "LEFT JOIN categories c ON c.id = t.category_id "
           "LEFT JOIN categories p ON p.id = c.parent_id "
           "WHERE t.op_date >= ? AND t.op_date <= ? AND COALESCE(c.nature, '') <> 'transferencia' "
           "AND NOT EXISTS (SELECT 1 FROM v_transfer_tx x WHERE x.transaction_id = t.id)")
    args: list[Any] = [to_iso(desde), to_iso(hasta)]
    if cuentas is not None:
        ids = [int(i) for i in cuentas]
        if ids:
            sql += f" AND t.account_id IN ({','.join('?' * len(ids))})"
            args += ids
        else:
            sql += " AND 0"
    if where:
        sql += f" AND ({where})"
        args += list(params)
    return conn.execute(f"{sql} {tail}", args).fetchall()


def first_month_with_data(conn: sqlite3.Connection, cuentas: Sequence[int] | None) -> str | None:
    """Mes (``YYYY-MM``) del primer movimiento computable, o None si no hay ninguno."""
    row = query(conn, "MIN(t.op_date) AS d", "0000-01-01", "9999-12-31", cuentas)[0]
    return row["d"][:7] if row["d"] else None


def last_month_with_data(conn: sqlite3.Connection, cuentas: Sequence[int] | None) -> str | None:
    """Mes (``YYYY-MM``) del último movimiento computable, o None si no hay ninguno."""
    row = query(conn, "MAX(t.op_date) AS d", "0000-01-01", "9999-12-31", cuentas)[0]
    return row["d"][:7] if row["d"] else None
