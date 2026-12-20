"""Gastos fijos: entradas previstas (sobre todo anuales, como el seguro del coche) y sus
vínculos con los movimientos reales.

Un gasto fijo (`FixedItem`) tiene un concepto, un importe (negativo = gasto, positivo =
ingreso), los meses en que ocurre (máscara de bits, bit 0 = enero) y, opcionalmente, categoría,
cuenta, día del mes, texto para reconocerlo en los movimientos, un rango de meses de vigencia
y notas. Cada aparición en un mes concreto («ocurrencia», ver `afm.analytics.fixed`) puede
vincularse con un movimiento entero ya importado, o marcarse como omitida. Todo en céntimos
enteros; los meses son `YYYY-MM`.
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from afm.db.connection import transaction
from afm.db.transactions import get_transaction, update_transaction

ALL_MONTHS_MASK = 0b1111_1111_1111  # 4095

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_COLUMNS = ("id, concept, amount_cents, category_id, account_id, months, day, match_text, "
            "start_month, end_month, active, notes, created_at")


@dataclass(frozen=True, slots=True)
class FixedItem:
    id: int
    concept: str
    amount_cents: int  # negativo = gasto, positivo = ingreso
    category_id: int | None
    account_id: int | None  # None = cualquier cuenta
    months: int  # máscara de bits: bit 0 = enero … bit 11 = diciembre
    day: int | None  # None = sin día fijo
    match_text: str | None  # None = se reconoce por `concept`
    start_month: str | None  # YYYY-MM
    end_month: str | None  # YYYY-MM (con el mismo valor que `start_month` es un cargo único)
    active: bool
    notes: str | None
    created_at: str

    @classmethod
    def from_row(cls, r: sqlite3.Row | tuple) -> FixedItem:
        return cls(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9], bool(r[10]),
                   r[11], r[12])

    @property
    def month_list(self) -> list[int]:
        """Los meses marcados (1 = enero … 12 = diciembre)."""
        return mask_to_months(self.months)


@dataclass(frozen=True, slots=True)
class FixedLink:
    """Resultado de una ocurrencia: vinculada a un movimiento o, con `transaction_id` None,
    omitida ese mes."""

    id: int
    item_id: int
    period: str  # YYYY-MM
    transaction_id: int | None

    @property
    def skipped(self) -> bool:
        return self.transaction_id is None


# ----------------------------------------------------------------- meses
def months_to_mask(months: Iterable[int]) -> int:
    """Lista de meses (1 = enero … 12 = diciembre) → máscara de bits."""
    mask = 0
    for m in months:
        if isinstance(m, bool) or not isinstance(m, int) or not 1 <= m <= 12:
            raise ValueError(f"Mes inválido: {m!r} (debe ser un número del 1 al 12)")
        mask |= 1 << (m - 1)
    return mask


def mask_to_months(mask: int) -> list[int]:
    """Máscara de bits → meses marcados, ordenados (1 = enero … 12 = diciembre)."""
    return [m for m in range(1, 13) if mask & (1 << (m - 1))]


def check_month(value: str, field: str = "El mes") -> str:
    """Valida un mes `YYYY-MM` y lo devuelve; ValueError si no lo es."""
    if not isinstance(value, str) or not _MONTH_RE.match(value):
        raise ValueError(f"{field} debe tener el formato AAAA-MM (recibido: {value!r})")
    return value


def annual_cents(item: FixedItem) -> int:
    """Importe de un año completo: el importe por los meses marcados."""
    return item.amount_cents * len(mask_to_months(item.months))


# ------------------------------------------------------------ validación
def _clean(item: FixedItem) -> FixedItem:
    """Valida y normaliza (espacios, textos vacíos → None); ValueError en español."""
    concept = item.concept.strip() if isinstance(item.concept, str) else ""
    if not concept:
        raise ValueError("El concepto no puede estar vacío")
    amount = item.amount_cents
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise ValueError("El importe debe ser un número entero de céntimos")  # noqa: TRY004 (el contrato pide ValueError)
    if amount == 0:
        raise ValueError("El importe no puede ser 0")
    months = item.months
    if isinstance(months, bool) or not isinstance(months, int) or not 0 <= months <= ALL_MONTHS_MASK:
        raise ValueError("Los meses no son válidos")
    if months == 0:
        raise ValueError("Marca al menos un mes")
    day = item.day
    if day is not None and (isinstance(day, bool) or not isinstance(day, int)
                            or not 1 <= day <= 31):
        raise ValueError("El día debe estar entre 1 y 31")
    start = check_month(item.start_month, "El mes de inicio") if item.start_month else None
    end = check_month(item.end_month, "El mes de fin") if item.end_month else None
    if start and end and end < start:
        raise ValueError("El mes de fin no puede ser anterior al de inicio")
    match_text = (item.match_text or "").strip() or None
    notes = (item.notes or "").strip() or None
    return FixedItem(item.id, concept, amount, item.category_id, item.account_id, months, day,
                     match_text, start, end, bool(item.active), notes, item.created_at)


def _check_refs(conn: sqlite3.Connection, item: FixedItem) -> None:
    if item.category_id is not None and conn.execute(
            "SELECT 1 FROM categories WHERE id = ?", (item.category_id,)).fetchone() is None:
        raise ValueError("La categoría no existe")
    if item.account_id is not None and conn.execute(
            "SELECT 1 FROM accounts WHERE id = ?", (item.account_id,)).fetchone() is None:
        raise ValueError("La cuenta no existe")


def _months_arg(months: int | Iterable[int]) -> int:
    return months if isinstance(months, int) else months_to_mask(months)


# ------------------------------------------------------------------ CRUD
def create_fixed_item(conn: sqlite3.Connection, concept: str, amount_cents: int,
                      months: int | Iterable[int], *, category_id: int | None = None,
                      account_id: int | None = None, day: int | None = None,
                      match_text: str | None = None, start_month: str | None = None,
                      end_month: str | None = None, active: bool = True,
                      notes: str | None = None) -> FixedItem:
    """Crea un gasto fijo. `months` es la máscara o la lista de meses (1-12)."""
    item = _clean(FixedItem(0, concept, amount_cents, category_id, account_id,
                            _months_arg(months), day, match_text, start_month, end_month,
                            active, notes, ""))
    _check_refs(conn, item)
    cur = conn.execute(
        "INSERT INTO fixed_items (concept, amount_cents, category_id, account_id, months, day, "
        "match_text, start_month, end_month, active, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (item.concept, item.amount_cents, item.category_id, item.account_id, item.months,
         item.day, item.match_text, item.start_month, item.end_month, int(item.active),
         item.notes))
    assert cur.lastrowid is not None
    return get_fixed_item(conn, cur.lastrowid)  # type: ignore[return-value]


def update_fixed_item(conn: sqlite3.Connection, item: FixedItem) -> FixedItem:
    """Guarda los cambios de `item` (se identifica por `id`) y devuelve el valor guardado."""
    clean = _clean(item)
    _check_refs(conn, clean)
    with transaction(conn):
        n = conn.execute(
            "UPDATE fixed_items SET concept=?, amount_cents=?, category_id=?, account_id=?, "
            "months=?, day=?, match_text=?, start_month=?, end_month=?, active=?, notes=? "
            "WHERE id=?",
            (clean.concept, clean.amount_cents, clean.category_id, clean.account_id,
             clean.months, clean.day, clean.match_text, clean.start_month, clean.end_month,
             int(clean.active), clean.notes, clean.id)).rowcount
        if not n:
            raise ValueError("El gasto fijo no existe")
    return get_fixed_item(conn, clean.id)  # type: ignore[return-value]


def delete_fixed_item(conn: sqlite3.Connection, item_id: int) -> None:
    """Borra el gasto fijo y sus vínculos (los movimientos no se tocan)."""
    conn.execute("DELETE FROM fixed_items WHERE id = ?", (item_id,))


def get_fixed_item(conn: sqlite3.Connection, item_id: int) -> FixedItem | None:
    r = conn.execute(f"SELECT {_COLUMNS} FROM fixed_items WHERE id = ?", (item_id,)).fetchone()
    return FixedItem.from_row(r) if r else None


def list_fixed_items(conn: sqlite3.Connection, *, include_inactive: bool = False
                     ) -> list[FixedItem]:
    where = "" if include_inactive else " WHERE active = 1"
    return [FixedItem.from_row(r) for r in conn.execute(
        f"SELECT {_COLUMNS} FROM fixed_items{where} ORDER BY concept COLLATE NOCASE, id")]


# -------------------------------------------------------------- vínculos
def _link_from_row(r: sqlite3.Row | tuple) -> FixedLink:
    return FixedLink(r[0], r[1], r[2], r[3])


def list_links(conn: sqlite3.Connection, item_id: int | None = None) -> list[FixedLink]:
    """Vínculos y omisiones (de un gasto fijo o de todos), por mes."""
    sql = "SELECT id, item_id, period, transaction_id FROM fixed_item_links"
    args: tuple = ()
    if item_id is not None:
        sql += " WHERE item_id = ?"
        args = (item_id,)
    return [_link_from_row(r) for r in conn.execute(sql + " ORDER BY period, item_id", args)]


def get_link(conn: sqlite3.Connection, item_id: int, period: str) -> FixedLink | None:
    r = conn.execute("SELECT id, item_id, period, transaction_id FROM fixed_item_links "
                     "WHERE item_id = ? AND period = ?", (item_id, period)).fetchone()
    return _link_from_row(r) if r else None


def linked_transaction_ids(conn: sqlite3.Connection) -> set[int]:
    """Ids de los movimientos ya vinculados a algún gasto fijo."""
    return {r[0] for r in conn.execute(
        "SELECT transaction_id FROM fixed_item_links WHERE transaction_id IS NOT NULL")}


def _require_item(conn: sqlite3.Connection, item_id: int) -> FixedItem:
    item = get_fixed_item(conn, item_id)
    if item is None:
        raise ValueError("El gasto fijo no existe")
    return item


def link_occurrence(conn: sqlite3.Connection, item_id: int, period: str, tx_id: int, *,
                    assign_category: bool = True) -> FixedLink:
    """Vincula la ocurrencia `period` del gasto fijo con un movimiento entero (atómico).

    Con `assign_category`, si el movimiento no tiene categoría ni está dividido, recibe la del
    gasto fijo con origen manual. Una omisión previa de ese mes se sustituye por el vínculo;
    vincular de nuevo el mismo movimiento no hace nada. ValueError si el gasto fijo o el
    movimiento no existen, si el movimiento está dividido o ya vinculado a otra ocurrencia, o si
    el mes ya tiene otro movimiento vinculado.
    """
    check_month(period, "El periodo")
    with transaction(conn):
        item = _require_item(conn, item_id)
        tx = get_transaction(conn, tx_id)
        if tx is None:
            raise ValueError("El movimiento no existe")
        if tx.splits:
            raise ValueError("Solo se pueden vincular movimientos enteros (sin dividir)")
        current = get_link(conn, item_id, period)
        if current is not None and current.transaction_id == tx_id:
            return current
        if current is not None and current.transaction_id is not None:
            raise ValueError("Ese mes ya tiene otro movimiento vinculado: desvincúlalo antes")
        if conn.execute("SELECT 1 FROM fixed_item_links WHERE transaction_id = ?",
                        (tx_id,)).fetchone():
            raise ValueError("El movimiento ya está vinculado a otro gasto fijo")
        if current is not None:  # estaba omitida
            conn.execute("UPDATE fixed_item_links SET transaction_id = ? WHERE id = ?",
                         (tx_id, current.id))
        else:
            conn.execute("INSERT INTO fixed_item_links (item_id, period, transaction_id) "
                         "VALUES (?,?,?)", (item_id, period, tx_id))
        if assign_category and tx.category_id is None and item.category_id is not None:
            update_transaction(conn, tx_id, category_id=item.category_id)
        return get_link(conn, item_id, period)  # type: ignore[return-value]


def skip_occurrence(conn: sqlite3.Connection, item_id: int, period: str) -> FixedLink:
    """Marca la ocurrencia de ese mes como omitida (no se espera). Si ya lo estaba no hace
    nada; ValueError si tiene un movimiento vinculado (desvincúlalo antes)."""
    check_month(period, "El periodo")
    with transaction(conn):
        _require_item(conn, item_id)
        current = get_link(conn, item_id, period)
        if current is not None:
            if current.transaction_id is not None:
                raise ValueError("Ese mes tiene un movimiento vinculado: desvincúlalo antes")
            return current
        conn.execute("INSERT INTO fixed_item_links (item_id, period, transaction_id) "
                     "VALUES (?, ?, NULL)", (item_id, period))
        return get_link(conn, item_id, period)  # type: ignore[return-value]


def unlink_occurrence(conn: sqlite3.Connection, item_id: int, period: str) -> bool:
    """Quita el vínculo o la omisión de esa ocurrencia (vuelve a estar pendiente). No cambia la
    categoría que se hubiera asignado al movimiento. Devuelve si había algo que quitar."""
    return bool(conn.execute("DELETE FROM fixed_item_links WHERE item_id = ? AND period = ?",
                             (item_id, period)).rowcount)
