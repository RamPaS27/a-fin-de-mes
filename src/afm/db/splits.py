"""División virtual de movimientos en partes.

El movimiento del banco no cambia: se le añaden partes (importe, categoría o subcategoría y
nota opcional). Lo que no se reparte es el «resto»: no se guarda, se calcula (importe − suma de
las partes) y su categoría es la del propio movimiento, de modo que las reglas y la IA siguen
actuando sobre él. Todo en céntimos enteros.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from afm.db.connection import transaction

PART = "part"
REMAINDER = "remainder"


@dataclass(slots=True)
class Split:
    id: int
    transaction_id: int
    position: int
    amount_cents: int
    category_id: int | None
    notes: str | None

    @classmethod
    def from_row(cls, r: sqlite3.Row | tuple) -> Split:
        return cls(r[0], r[1], r[2], r[3], r[4], r[5])


@dataclass(slots=True)
class NewSplit:
    amount_cents: int
    category_id: int | None
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class SplitLine:
    """Una línea de un movimiento dividido: una parte o el resto."""

    kind: str  # PART | REMAINDER
    split_id: int | None  # None en el resto
    amount_cents: int
    category_id: int | None
    notes: str | None  # las de la parte (None en el resto)


class _HasAmount(Protocol):
    amount_cents: int


_COLUMNS = "id, transaction_id, position, amount_cents, category_id, notes"
_CHUNK = 500  # límite de variables de SQLite


def _check_int(value: object, field: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field} debe ser int (céntimos), no {type(value).__name__}")


def remainder_cents(amount_cents: int, parts: Iterable[_HasAmount]) -> int:
    """Lo que queda sin repartir: importe del movimiento − suma de las partes."""
    _check_int(amount_cents, "amount_cents")
    total = 0
    for p in parts:
        _check_int(p.amount_cents, "amount_cents")
        total += p.amount_cents
    return amount_cents - total


def validate_splits(amount_cents: int, parts: Sequence[_HasAmount]) -> None:
    """Comprueba que las partes caben en el movimiento.

    `TypeError` si algún importe no es `int`; `ValueError` si una parte vale 0, si su signo no es
    el del movimiento o si la suma (en valor absoluto) supera el importe del movimiento.
    """
    _check_int(amount_cents, "amount_cents")
    for p in parts:
        _check_int(p.amount_cents, "amount_cents")
    if not parts:
        return
    if amount_cents == 0:
        raise ValueError("No se puede dividir un movimiento de importe cero")
    sign = 1 if amount_cents > 0 else -1
    for p in parts:
        if p.amount_cents == 0:
            raise ValueError("Ninguna parte puede valer 0")
        if (p.amount_cents > 0) != (sign > 0):
            raise ValueError("Todas las partes deben tener el mismo signo que el movimiento")
    if abs(sum(p.amount_cents for p in parts)) > abs(amount_cents):
        raise ValueError("La suma de las partes supera el importe del movimiento")


def get_splits(conn: sqlite3.Connection, tx_id: int) -> list[Split]:
    """Partes del movimiento, en orden (lista vacía si no está dividido)."""
    return [Split.from_row(r) for r in conn.execute(
        f"SELECT {_COLUMNS} FROM transaction_splits WHERE transaction_id = ? "
        "ORDER BY position, id", (tx_id,))]


def get_splits_many(conn: sqlite3.Connection, tx_ids: Iterable[int]) -> dict[int, list[Split]]:
    """Partes de varios movimientos: ``{id de movimiento: partes en orden}``.

    Solo aparecen los movimientos divididos; una consulta por bloque de 500 ids.
    """
    out: dict[int, list[Split]] = {}
    ids = list(dict.fromkeys(tx_ids))
    for i in range(0, len(ids), _CHUNK):
        chunk = ids[i:i + _CHUNK]
        q = ",".join("?" * len(chunk))
        for r in conn.execute(
                f"SELECT {_COLUMNS} FROM transaction_splits WHERE transaction_id IN ({q}) "
                "ORDER BY transaction_id, position, id", chunk):
            out.setdefault(r[1], []).append(Split.from_row(r))
    return out


def set_splits(conn: sqlite3.Connection, tx_id: int, parts: Sequence[NewSplit]) -> list[Split]:
    """Sustituye las partes del movimiento (atómico). Con una lista vacía quita la división.

    Valida con `validate_splits`; `ValueError` si el movimiento no existe o si está vinculado
    como transferencia y se intenta dividirlo. Las notas vacías se
    guardan como NULL. Devuelve las partes guardadas.
    """
    parts = list(parts)
    row = conn.execute("SELECT amount_cents FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if row is None:
        raise ValueError("El movimiento no existe")
    if parts and conn.execute("SELECT 1 FROM v_transfer_tx WHERE transaction_id = ?",
                              (tx_id,)).fetchone():
        raise ValueError("No se puede dividir un movimiento vinculado como transferencia: "
                         "desvincúlalo antes")
    validate_splits(row[0], parts)
    for p in parts:
        if p.category_id is not None and (isinstance(p.category_id, bool)
                                          or not isinstance(p.category_id, int)):
            raise TypeError(f"category_id debe ser int o None, no {type(p.category_id).__name__}")
    with transaction(conn):
        conn.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (tx_id,))
        conn.executemany(
            "INSERT INTO transaction_splits (transaction_id, position, amount_cents, category_id, "
            "notes) VALUES (?,?,?,?,?)",
            [(tx_id, pos, p.amount_cents, p.category_id, (p.notes or "").strip() or None)
             for pos, p in enumerate(parts)])
        conn.execute("UPDATE transactions SET "
                     "updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime') "
                     "WHERE id = ?", (tx_id,))
    return get_splits(conn, tx_id)


def split_lines(amount_cents: int, category_id: int | None,
                splits: Sequence[Split]) -> list[SplitLine]:
    """Líneas de un movimiento dividido: sus partes en orden y, si no es cero, el resto (con la
    categoría del movimiento). Lista vacía si no está dividido."""
    if not splits:
        return []
    lines = [SplitLine(PART, s.id, s.amount_cents, s.category_id, s.notes) for s in splits]
    rest = remainder_cents(amount_cents, splits)
    if rest:
        lines.append(SplitLine(REMAINDER, None, rest, category_id, None))
    return lines
