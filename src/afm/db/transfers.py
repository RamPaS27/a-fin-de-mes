"""Vínculos de transferencia entre cuentas.

Un movimiento negativo de una cuenta (`out`) se empareja con uno positivo de otra (`in`): un
traspaso propio o el pago de la tarjeta. Los dos lados de un vínculo no cuentan como ingreso ni
como gasto en los análisis. Los importes pueden ser distintos (comisiones). Un movimiento está
como mucho en un vínculo, y ni los divididos se vinculan ni los vinculados se dividen.

Nada se vincula por su cuenta: `find_transfer_pairs` y `find_transfer_candidates` solo
proponen; quien llama (la interfaz) confirma con `link_transfer`. Todo en céntimos enteros.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from afm.db.connection import transaction
from afm.db.models import Transaction, TransactionFilter

#: Días a cada lado de un movimiento en los que se buscan candidatos a su transferencia.
TRANSFER_MATCH_DAYS = 7

_CHUNK = 500  # límite de variables de SQLite

_NOT_LINKED = "NOT EXISTS (SELECT 1 FROM v_transfer_tx x WHERE x.transaction_id = {}.id)"
_NOT_SPLIT = "NOT EXISTS (SELECT 1 FROM transaction_splits s WHERE s.transaction_id = {}.id)"


@dataclass(slots=True)
class TransferLink:
    id: int
    out_tx_id: int  # el movimiento negativo
    in_tx_id: int  # el movimiento positivo
    created_at: str


@dataclass(slots=True)
class TransferRef:
    """El otro lado de un vínculo, visto desde un movimiento."""

    link_id: int
    other_id: int
    other_account_id: int
    other_op_date: str
    other_amount_cents: int
    other_concept: str


@dataclass(slots=True)
class TransferSuggestion:
    """Pareja propuesta automáticamente. `unique` es False si alguno de los dos movimientos
    aparece también en otra pareja."""

    out_tx: Transaction
    in_tx: Transaction
    unique: bool


@dataclass(slots=True)
class TransferCandidate:
    """Movimiento que podría ser el otro lado de una transferencia."""

    transaction: Transaction
    amount_diff_cents: int  # diferencia entre los importes en valor absoluto (≥ 0)
    days_diff: int  # días entre las dos fechas (≥ 0)
    exact: bool  # importe exactamente opuesto


def _check_id(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field} debe ser int, no {type(value).__name__}")
    return value


def transfer_category_id(conn: sqlite3.Connection) -> int | None:
    """Primera categoría no archivada de naturaleza «transferencia»: antes las principales y,
    dentro de cada grupo, por id. None si no hay ninguna."""
    r = conn.execute(
        "SELECT id FROM categories WHERE nature = 'transferencia' AND archived = 0 "
        "ORDER BY parent_id IS NOT NULL, id LIMIT 1").fetchone()
    return r[0] if r else None


def _link_from_row(r: sqlite3.Row | tuple) -> TransferLink:
    return TransferLink(r[0], r[1], r[2], r[3])


def link_transfer(conn: sqlite3.Connection, tx_a: int, tx_b: int, *,
                  assign_category: bool = True) -> TransferLink:
    """Vincula dos movimientos como transferencia (atómico). El orden de los argumentos da igual:
    el negativo es la salida y el positivo, la entrada.

    `ValueError` si alguno no existe, si son de la misma cuenta, si no tienen signo contrario o
    alguno vale 0, si alguno está dividido o si alguno ya está vinculado. Con `assign_category`,
    a cada lado sin categoría se le pone (origen manual) la categoría de `transfer_category_id`,
    si existe; las que ya tenían no se tocan.
    """
    _check_id(tx_a, "tx_a")
    _check_id(tx_b, "tx_b")
    from afm.db.transactions import update_transaction  # evita el ciclo con transactions.py

    with transaction(conn):
        rows = {}
        for tx_id in (tx_a, tx_b):
            r = conn.execute("SELECT id, account_id, amount_cents, category_id "
                             "FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            if r is None:
                raise ValueError("El movimiento no existe")
            rows[tx_id] = r
        if tx_a == tx_b:
            raise ValueError("Hay que elegir dos movimientos distintos")
        a, b = rows[tx_a], rows[tx_b]
        if a["account_id"] == b["account_id"]:
            raise ValueError("Los dos movimientos son de la misma cuenta")
        if a["amount_cents"] == 0 or b["amount_cents"] == 0:
            raise ValueError("Un movimiento de importe cero no puede ser una transferencia")
        if (a["amount_cents"] > 0) == (b["amount_cents"] > 0):
            raise ValueError("Una transferencia necesita un movimiento negativo y otro positivo")
        for tx_id in (tx_a, tx_b):
            if conn.execute("SELECT 1 FROM transaction_splits WHERE transaction_id = ?",
                            (tx_id,)).fetchone():
                raise ValueError("No se puede vincular un movimiento dividido: "
                                 "quita antes la división")
            if conn.execute("SELECT 1 FROM v_transfer_tx WHERE transaction_id = ?",
                            (tx_id,)).fetchone():
                raise ValueError("El movimiento ya está vinculado como transferencia")
        out, inn = (a, b) if a["amount_cents"] < 0 else (b, a)
        cur = conn.execute("INSERT INTO transfer_links (out_tx_id, in_tx_id) VALUES (?, ?)",
                           (out["id"], inn["id"]))
        if assign_category:
            cat = transfer_category_id(conn)
            if cat is not None:
                for side in (out, inn):
                    if side["category_id"] is None:
                        update_transaction(conn, side["id"], category_id=cat)
        row = conn.execute("SELECT id, out_tx_id, in_tx_id, created_at FROM transfer_links "
                           "WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _link_from_row(row)


def unlink_transfer(conn: sqlite3.Connection, tx_id: int) -> bool:
    """Quita el vínculo del movimiento (por cualquiera de sus dos lados) sin tocar las
    categorías. Devuelve False si no estaba vinculado."""
    cur = conn.execute("DELETE FROM transfer_links WHERE out_tx_id = ?1 OR in_tx_id = ?1",
                       (tx_id,))
    return cur.rowcount > 0


def transfers_many(conn: sqlite3.Connection, tx_ids: Iterable[int]) -> dict[int, TransferRef]:
    """El otro lado del vínculo de cada movimiento: ``{id: TransferRef}``. Solo aparecen los
    vinculados; una consulta por bloque de 500 ids."""
    out: dict[int, TransferRef] = {}
    ids = list(dict.fromkeys(tx_ids))
    for i in range(0, len(ids), _CHUNK):
        chunk = ids[i:i + _CHUNK]
        q = ",".join("?" * len(chunk))
        for r in conn.execute(
                "SELECT v.transaction_id, v.link_id, o.id, o.account_id, o.op_date, "
                "o.amount_cents, o.display_concept FROM v_transfer_tx v "
                f"JOIN v_transactions o ON o.id = v.other_id WHERE v.transaction_id IN ({q})",
                chunk):
            out[r[0]] = TransferRef(r[1], r[2], r[3], r[4], r[5], r[6])
    return out


def get_transfer(conn: sqlite3.Connection, tx_id: int) -> TransferRef | None:
    return transfers_many(conn, [tx_id]).get(tx_id)


def find_transfer_pairs(conn: sqlite3.Connection, *, date_from: str | None = None,
                        date_to: str | None = None,
                        import_id: int | None = None) -> list[TransferSuggestion]:
    """Parejas con la misma fecha, importes exactamente opuestos y cuentas distintas, sin
    vincular, sin dividir y distintas de cero.

    Con `import_id`, solo las que tienen al menos un lado en esa importación. `unique` es True
    si ninguno de los dos movimientos aparece en otra pareja (se mira entre todas las parejas,
    también las que `import_id` deja fuera); si hay varias opciones se devuelven todas con
    `unique=False`. Orden: fecha descendente, luego el importe más alto y por último ids.
    Solo propone: no vincula nada.
    """
    where = ["o.amount_cents < 0", _NOT_LINKED.format("o"), _NOT_LINKED.format("i"),
             _NOT_SPLIT.format("o"), _NOT_SPLIT.format("i")]
    args: list[object] = []
    if date_from:
        where.append("o.op_date >= ?")
        args.append(date_from)
    if date_to:
        where.append("o.op_date <= ?")
        args.append(date_to)
    pairs = [(r[0], r[1], r[2], r[3]) for r in conn.execute(
        "SELECT o.id, i.id, o.import_id, i.import_id FROM transactions o "
        "JOIN transactions i ON i.op_date = o.op_date AND i.amount_cents = -o.amount_cents "
        "AND i.account_id <> o.account_id "
        f"WHERE {' AND '.join(where)} "
        "ORDER BY o.op_date DESC, o.amount_cents, o.id, i.id", args)]
    uses: dict[int, int] = {}
    for o_id, i_id, _oi, _ii in pairs:
        uses[o_id] = uses.get(o_id, 0) + 1
        uses[i_id] = uses.get(i_id, 0) + 1
    kept = [p for p in pairs if import_id is None or import_id in (p[2], p[3])]
    from afm.db.transactions import get_transactions  # evita el ciclo con transactions.py
    txs = {t.id: t for t in get_transactions(conn, [x for p in kept for x in p[:2]])}
    return [TransferSuggestion(txs[o_id], txs[i_id], uses[o_id] == 1 and uses[i_id] == 1)
            for o_id, i_id, _oi, _ii in kept]


def find_transfer_candidates(conn: sqlite3.Connection, tx_id: int, *,
                             days: int | None = TRANSFER_MATCH_DAYS, text: str | None = None,
                             limit: int = 100) -> list[TransferCandidate]:
    """Movimientos que podrían ser el otro lado de la transferencia de `tx_id`: de otras
    cuentas, de signo contrario, sin vincular ni dividir, a ±`days` días (None = sin límite de
    fecha) y, si se da `text`, que contengan todas sus palabras (la misma búsqueda que
    `TransactionFilter.text`). Primero los de importe exactamente opuesto, luego por
    diferencia de importe y por días. Lista vacía si `tx_id` es 0, está dividido o ya está
    vinculado; `ValueError` si no existe. Solo propone: no vincula nada.
    """
    from afm.db.transactions import _where, get_transactions  # evita el ciclo

    base = conn.execute("SELECT id, account_id, op_date, amount_cents FROM transactions "
                        "WHERE id = ?", (tx_id,)).fetchone()
    if base is None:
        raise ValueError("El movimiento no existe")
    if (base["amount_cents"] == 0
            or conn.execute("SELECT 1 FROM transaction_splits WHERE transaction_id = ?",
                            (tx_id,)).fetchone()
            or conn.execute("SELECT 1 FROM v_transfer_tx WHERE transaction_id = ?",
                            (tx_id,)).fetchone()):
        return []
    where = ["t.account_id <> ?",
             "t.amount_cents > 0" if base["amount_cents"] < 0 else "t.amount_cents < 0",
             _NOT_LINKED.format("t"), _NOT_SPLIT.format("t")]
    args: list[object] = [base["account_id"]]
    if days is not None:
        where.append("t.op_date BETWEEN date(?, ?) AND date(?, ?)")
        args += [base["op_date"], f"-{int(days)} days", base["op_date"], f"+{int(days)} days"]
    text_where, text_args = _where(TransactionFilter(text=text))
    if text_where:
        where.append(text_where.removeprefix(" WHERE "))
        args += text_args
    rows = conn.execute(
        f"SELECT t.id FROM v_transactions t WHERE {' AND '.join(where)} "
        "ORDER BY abs(t.amount_cents + ?), abs(julianday(t.op_date) - julianday(?)), "
        "t.op_date, t.id LIMIT ?",
        [*args, base["amount_cents"], base["op_date"], limit]).fetchall()
    txs = {t.id: t for t in get_transactions(conn, [r[0] for r in rows])}
    base_day = date.fromisoformat(base["op_date"][:10])
    out: list[TransferCandidate] = []
    for (cid,) in rows:
        t = txs[cid]
        diff = abs(t.amount_cents + base["amount_cents"])
        out.append(TransferCandidate(
            t, diff, abs((date.fromisoformat(t.op_date[:10]) - base_day).days), diff == 0))
    return out
