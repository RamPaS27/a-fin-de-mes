"""Movimientos: alta, consulta con filtros, edición y etiquetas.

El concepto original nunca se modifica; la edición escribe en `concept`.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from typing import Any

from afm.db.connection import fold, transaction
from afm.db.models import (
    NewTransaction,
    TagRef,
    Transaction,
    TransactionFilter,
    TransactionTotals,
)
from afm.db.splits import get_splits_many


class _Unset:
    def __repr__(self) -> str:
        return "UNSET"


UNSET: Any = _Unset()


def _check_cents(value: int | None, field: str) -> None:
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        raise TypeError(f"{field} debe ser int (céntimos), no {type(value).__name__}")


def _insert_sql() -> str:
    return ("INSERT OR IGNORE INTO transactions (account_id, import_id, op_date, value_date, "
            "amount_cents, balance_cents, original_concept, raw_json, dedupe_key) "
            "VALUES (?,?,?,?,?,?,?,?,?)")


def _params(n: NewTransaction) -> tuple:
    _check_cents(n.amount_cents, "amount_cents")
    _check_cents(n.balance_cents, "balance_cents")
    return (n.account_id, n.import_id, n.op_date, n.value_date, n.amount_cents, n.balance_cents,
            n.original_concept, n.raw_json, n.dedupe_key)


def insert_transaction(conn: sqlite3.Connection, n: NewTransaction) -> int | None:
    """Inserta un movimiento; devuelve su id o None si es duplicado (dedupe_key)."""
    cur = conn.execute(_insert_sql(), _params(n))
    return cur.lastrowid if cur.rowcount else None


def insert_transactions(conn: sqlite3.Connection, items: Iterable[NewTransaction]) -> tuple[int, int]:
    """Inserta en bloque (atómico). Devuelve (nuevos, duplicados)."""
    new = dup = 0
    with transaction(conn):
        for n in items:
            if conn.execute(_insert_sql(), _params(n)).rowcount:
                new += 1
            else:
                dup += 1
    return new, dup


def _line_condition(f: TransactionFilter) -> tuple[str, list[Any]] | None:
    """Condición de categoría sobre las líneas de `v_ledger` (alias ``l``), o None si el filtro
    no mira la categoría. Un movimiento coincide si alguna de sus líneas cumple la condición."""
    if f.uncategorized:
        return "l.category_id IS NULL", []
    if f.category_id is None:
        return None
    if f.exact_category:
        return "l.category_id = ?", [f.category_id]
    return ("l.category_id IN (SELECT id FROM categories WHERE id = ? OR parent_id = ?)",
            [f.category_id, f.category_id])


def _where(f: TransactionFilter, *, skip_category: bool = False) -> tuple[str, list[Any]]:
    """WHERE sobre `v_transactions t`. Con `skip_category` omite el filtro de categoría (para
    quien ya lo aplica uniendo con las líneas de `v_ledger`)."""
    cl: list[str] = []
    args: list[Any] = []
    if f.date_from:
        cl.append("t.op_date >= ?")
        args.append(f.date_from)
    if f.date_to:
        cl.append("t.op_date <= ?")
        args.append(f.date_to)
    if f.account_id is not None:
        cl.append("t.account_id = ?")
        args.append(f.account_id)
    line = None if skip_category else _line_condition(f)
    if line is not None:
        cl.append(f"EXISTS (SELECT 1 FROM v_ledger l WHERE l.id = t.id AND {line[0]})")
        args += line[1]
    if f.pending_review:
        cl.append("t.category_source = 'ai'")
    if f.kind == "income":
        cl.append("t.amount_cents > 0")
    elif f.kind == "expense":
        cl.append("t.amount_cents < 0")
    elif f.kind is not None:
        raise ValueError(f"kind inválido: {f.kind!r}")
    if f.hide_transfers:
        cl.append("NOT EXISTS (SELECT 1 FROM v_transfer_tx x WHERE x.transaction_id = t.id)")
    if f.tag_id is not None:
        cl.append("EXISTS (SELECT 1 FROM transaction_tags tt "
                  "WHERE tt.transaction_id = t.id AND tt.tag_id = ?)")
        args.append(f.tag_id)
    if f.text and f.text.strip():
        for word in fold(f.text).split():
            esc = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            cl.append("(fold(t.display_concept) LIKE ? ESCAPE '\\' "
                      "OR fold(t.original_concept) LIKE ? ESCAPE '\\' "
                      "OR fold(t.notes) LIKE ? ESCAPE '\\')")
            args.extend([f"%{esc}%"] * 3)
    return (" WHERE " + " AND ".join(cl)) if cl else "", args


def _attach_tags(conn: sqlite3.Connection, txs: list[Transaction]) -> None:
    if not txs:
        return
    by_id = {t.id: t for t in txs}
    ids = list(by_id)
    for i in range(0, len(ids), 500):  # límite de variables de SQLite
        chunk = ids[i:i + 500]
        q = ",".join("?" * len(chunk))
        for r in conn.execute(
                "SELECT tt.transaction_id, g.id, g.name, g.color, tt.source FROM transaction_tags tt "
                f"JOIN tags g ON g.id = tt.tag_id WHERE tt.transaction_id IN ({q}) ORDER BY g.name",
                chunk):
            by_id[r[0]].tags.append(TagRef(r[1], r[2], r[3], r[4]))


def _attach(conn: sqlite3.Connection, txs: list[Transaction]) -> None:
    """Rellena las etiquetas, las partes y la transferencia de los movimientos (una consulta
    por bloque)."""
    from afm.db.transfers import transfers_many  # transfers.py importa este módulo

    _attach_tags(conn, txs)
    if txs:
        ids = [t.id for t in txs]
        splits = get_splits_many(conn, ids)
        transfers = transfers_many(conn, ids)
        for t in txs:
            t.splits = splits.get(t.id, [])
            t.transfer = transfers.get(t.id)


def list_transactions(conn: sqlite3.Connection, f: TransactionFilter | None = None, *,
                      limit: int | None = None, offset: int = 0,
                      newest_first: bool = True) -> list[Transaction]:
    where, args = _where(f or TransactionFilter())
    order = "DESC" if newest_first else "ASC"
    sql = (f"SELECT t.* FROM v_transactions t{where} "
           f"ORDER BY t.op_date {order}, t.id {order}")
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        args += [limit, offset]
    txs = [Transaction.from_row(r) for r in conn.execute(sql, args)]
    _attach(conn, txs)
    return txs


def count_transactions(conn: sqlite3.Connection, f: TransactionFilter | None = None) -> int:
    where, args = _where(f or TransactionFilter())
    return conn.execute(f"SELECT COUNT(*) FROM v_transactions t{where}", args).fetchone()[0]


def _amounts_source(f: TransactionFilter) -> tuple[str, str, str, list[Any]]:
    """(FROM, columna de importe, columna de recuento, argumentos) para sumar un filtro.

    Sin filtro de categoría se suman los movimientos enteros. Con él (o con `uncategorized`) se
    suman solo las líneas de `v_ledger` que coinciden, y cada movimiento cuenta una vez.
    """
    line = _line_condition(f)
    if line is None:
        where, args = _where(f)
        return f"v_transactions t{where}", "t.amount_cents", "COUNT(*)", args
    where, args = _where(f, skip_category=True)
    return (f"v_transactions t JOIN v_ledger l ON l.id = t.id AND {line[0]}{where}",
            "l.amount_cents", "COUNT(DISTINCT t.id)", [*line[1], *args])


def sum_amount_cents(conn: sqlite3.Connection, f: TransactionFilter | None = None) -> int:
    """Suma de los importes de un filtro (de las líneas que coinciden si filtra por categoría)."""
    src, amount, _count, args = _amounts_source(f or TransactionFilter())
    return conn.execute(f"SELECT COALESCE(SUM({amount}), 0) FROM {src}", args).fetchone()[0]


def transaction_totals(conn: sqlite3.Connection,
                       f: TransactionFilter | None = None) -> TransactionTotals:
    """Número de movimientos y suma de ingresos y de gastos de un filtro.

    Si el filtro mira la categoría, los importes son solo los de las partes (o restos) que
    coinciden; el número de movimientos cuenta cada movimiento una vez.
    """
    src, amount, count, args = _amounts_source(f or TransactionFilter())
    r = conn.execute(
        f"SELECT {count}, "
        f"COALESCE(SUM(CASE WHEN {amount} > 0 THEN {amount} END), 0), "
        f"COALESCE(SUM(CASE WHEN {amount} < 0 THEN {amount} END), 0) "
        f"FROM {src}", args).fetchone()
    return TransactionTotals(r[0], r[1], r[2])


def get_transactions(conn: sqlite3.Connection, ids: Sequence[int] | None = None) -> list[Transaction]:
    """Movimientos con sus etiquetas, ordenados por id: los de `ids` o, si es None, todos."""
    if ids is None:
        txs = [Transaction.from_row(r)
               for r in conn.execute("SELECT * FROM v_transactions ORDER BY id")]
    else:
        txs = []
        uniq = list(dict.fromkeys(ids))
        for i in range(0, len(uniq), 500):  # límite de variables de SQLite
            chunk = uniq[i:i + 500]
            q = ",".join("?" * len(chunk))
            txs += [Transaction.from_row(r) for r in conn.execute(
                f"SELECT * FROM v_transactions WHERE id IN ({q}) ORDER BY id", chunk)]
        txs.sort(key=lambda t: t.id)
    _attach(conn, txs)
    return txs


def list_ai_candidates(conn: sqlite3.Connection, *, tx_ids: Iterable[int] | None = None,
                       import_id: int | None = None) -> list[Transaction]:
    """Movimientos sin categoría y sin origen (``category_source = 'none'``), por id.

    Excluye los divididos sin resto (las partes lo reparten todo y la categoría del movimiento
    no se usaría) y los vinculados como transferencia. Si se dan `tx_ids` o `import_id`, solo los de ese conjunto; sin ninguno,
    todos. No carga etiquetas ni partes.
    """
    base = ("SELECT * FROM v_transactions v WHERE category_id IS NULL AND category_source = 'none' "
            "AND COALESCE((SELECT SUM(s.amount_cents) FROM transaction_splits s "
            "WHERE s.transaction_id = v.id) <> v.amount_cents, 1) "
            "AND NOT EXISTS (SELECT 1 FROM v_transfer_tx x WHERE x.transaction_id = v.id)")
    extra, args = "", []
    if import_id is not None:
        extra, args = " AND import_id = ?", [import_id]
    if tx_ids is None:
        return [Transaction.from_row(r)
                for r in conn.execute(f"{base}{extra} ORDER BY id", args)]
    uniq = list(dict.fromkeys(tx_ids))
    txs: list[Transaction] = []
    for i in range(0, len(uniq), 500):  # límite de variables de SQLite
        chunk = uniq[i:i + 500]
        q = ",".join("?" * len(chunk))
        txs += [Transaction.from_row(r) for r in conn.execute(
            f"{base}{extra} AND id IN ({q})", [*args, *chunk])]
    txs.sort(key=lambda t: t.id)
    return txs


def get_transaction(conn: sqlite3.Connection, tx_id: int) -> Transaction | None:
    r = conn.execute("SELECT * FROM v_transactions WHERE id = ?", (tx_id,)).fetchone()
    if r is None:
        return None
    tx = Transaction.from_row(r)
    _attach(conn, [tx])
    return tx


def update_transaction(conn: sqlite3.Connection, tx_id: int, *, concept: str | None = UNSET,
                       category_id: int | None = UNSET, notes: str | None = UNSET) -> None:
    """Edición manual. `concept=None` vuelve al concepto original; `category_id=None` quita
    la categoría. Solo se modifican los argumentos indicados."""
    sets: list[str] = []
    args: list[Any] = []
    if concept is not UNSET:
        value = concept.strip() if concept is not None else None
        if value:
            sets += ["concept = ?", "concept_source = 'manual'", "concept_rule_id = NULL"]
            args.append(value)
        else:
            sets += ["concept = NULL", "concept_source = 'original'", "concept_rule_id = NULL"]
    if category_id is not UNSET:
        sets += ["category_id = ?", "category_source = ?", "category_rule_id = NULL"]
        args += [category_id, "none" if category_id is None else "manual"]
    if notes is not UNSET:
        sets += ["notes = ?", "notes_source = ?", "notes_rule_id = NULL"]
        args += [notes or None, "manual" if notes else "none"]
    if not sets:
        return
    sets.append("updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')")
    conn.execute(f"UPDATE transactions SET {', '.join(sets)} WHERE id = ?", [*args, tx_id])


def set_ai_categories(conn: sqlite3.Connection, assignments: dict[int, int]) -> int:
    """Aplica las categorías propuestas por la IA (``{id de movimiento: id de categoría}``).

    Solo toca los movimientos que siguen sin categoría (``category_source = 'none'``): no pisa
    lo que el usuario o una regla hayan puesto mientras se esperaba la respuesta. Atómico.
    Devuelve cuántos movimientos cambiaron.
    """
    n = 0
    with transaction(conn):
        for tx_id, category_id in assignments.items():
            n += conn.execute(
                "UPDATE transactions SET category_id = ?, category_source = 'ai', "
                "category_rule_id = NULL, "
                "updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime') "
                "WHERE id = ? AND category_id IS NULL AND category_source = 'none'",
                (category_id, tx_id)).rowcount
    return n


def accept_ai_categories(conn: sqlite3.Connection, tx_ids: Iterable[int]) -> int:
    """Da por buenas las categorías propuestas por la IA (pasan a origen manual).

    Ignora los movimientos cuyo origen ya no es ``'ai'``. Devuelve cuántos cambiaron.
    """
    n = 0
    with transaction(conn):
        for tx_id in dict.fromkeys(tx_ids):
            n += conn.execute(
                "UPDATE transactions SET category_source = 'manual', "
                "updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime') "
                "WHERE id = ? AND category_source = 'ai'", (tx_id,)).rowcount
    return n


def count_pending_review(conn: sqlite3.Connection) -> int:
    """Movimientos con categoría propuesta por la IA que el usuario aún no ha revisado."""
    return conn.execute(
        "SELECT COUNT(*) FROM transactions WHERE category_source = 'ai'").fetchone()[0]


def set_transaction_tags(conn: sqlite3.Connection, tx_id: int, tag_ids: Sequence[int],
                         source: str = "manual") -> None:
    """Sustituye las etiquetas del movimiento."""
    with transaction(conn):
        conn.execute("DELETE FROM transaction_tags WHERE transaction_id = ?", (tx_id,))
        conn.executemany(
            "INSERT INTO transaction_tags (transaction_id, tag_id, source) VALUES (?,?,?)",
            [(tx_id, t, source) for t in dict.fromkeys(tag_ids)])


def set_category_many(conn: sqlite3.Connection, tx_ids: Iterable[int],
                      category_id: int | None) -> None:
    """Asigna (origen manual) la misma categoría a varios movimientos, de forma atómica."""
    with transaction(conn):
        for tx_id in dict.fromkeys(tx_ids):
            update_transaction(conn, tx_id, category_id=category_id)


def set_tags_many(conn: sqlite3.Connection, tx_ids: Iterable[int], tag_ids: Sequence[int], *,
                  replace: bool = False) -> None:
    """Etiqueta varios movimientos (origen manual): añade `tag_ids` a las que ya tienen o,
    con `replace`, las sustituye. Atómico."""
    with transaction(conn):
        for tx_id in dict.fromkeys(tx_ids):
            if replace:
                set_transaction_tags(conn, tx_id, tag_ids)
            else:
                for tag_id in dict.fromkeys(tag_ids):
                    add_transaction_tag(conn, tx_id, tag_id)


def add_transaction_tag(conn: sqlite3.Connection, tx_id: int, tag_id: int,
                        source: str = "manual") -> None:
    conn.execute("INSERT INTO transaction_tags (transaction_id, tag_id, source) VALUES (?,?,?) "
                 "ON CONFLICT(transaction_id, tag_id) DO UPDATE SET "
                 "source = CASE WHEN excluded.source = 'manual' THEN 'manual' ELSE source END",
                 (tx_id, tag_id, source))


def remove_transaction_tag(conn: sqlite3.Connection, tx_id: int, tag_id: int) -> None:
    conn.execute("DELETE FROM transaction_tags WHERE transaction_id = ? AND tag_id = ?",
                 (tx_id, tag_id))


def delete_transaction(conn: sqlite3.Connection, tx_id: int) -> None:
    conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))


_CHUNK = 500


def find_by_dedupe_keys(conn: sqlite3.Connection, account_id: int, keys: Sequence[str]
                        ) -> dict[str, sqlite3.Row | tuple]:
    """Movimientos de la cuenta con esas claves, con el archivo y la fecha de su importación.

    Devuelve ``{dedupe_key: (id, op_date, amount_cents, display_concept, category_id,
    import_id, filename, imported_at)}``.
    """
    out: dict[str, tuple] = {}
    keys = list(keys)
    for i in range(0, len(keys), _CHUNK):
        chunk = keys[i:i + _CHUNK]
        q = ",".join("?" * len(chunk))
        for r in conn.execute(
                "SELECT t.dedupe_key, t.id, t.op_date, t.amount_cents, "
                "COALESCE(t.concept, t.original_concept), t.category_id, t.import_id, "
                "i.filename, i.imported_at "
                "FROM transactions t JOIN imports i ON i.id = t.import_id "
                f"WHERE t.account_id = ? AND t.dedupe_key IN ({q})", [account_id, *chunk]):
            out[r[0]] = tuple(r[1:])
    return out


def used_dedupe_suffixes(conn: sqlite3.Connection, account_id: int, base: str) -> set[int]:
    """Sufijos numéricos ya usados en la cuenta por las claves ``base#k``."""
    used: set[int] = set()
    for (key,) in conn.execute(
            "SELECT dedupe_key FROM transactions WHERE account_id = ? AND dedupe_key LIKE ? "
            "ESCAPE '\\'", (account_id, base.replace("\\", "\\\\").replace("%", "\\%")
                             .replace("_", "\\_") + "#%")):
        suffix = key.rsplit("#", 1)[1]
        if suffix.isdigit():
            used.add(int(suffix))
    return used
