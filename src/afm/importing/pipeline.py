"""Proceso de importación sin interfaz: previsualizar, confirmar, deshacer y listar.

Todas las funciones aceptan `conn` opcional (por defecto abren la BD de la aplicación y la cierran).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from afm.db import services
from afm.db.connection import connect, fold, transaction
from afm.db.models import ImportRecord, NewTransaction
from afm.db.transactions import insert_transaction
from afm.importing.mapping import MappingProposal, ParsedRow, apply_mapping
from afm.importing.readers import read_grid

_CHUNK = 500


@dataclass
class PreviewRow:
    parsed: ParsedRow
    dedupe_key: str | None = None
    status: str = "new"  # 'new' | 'duplicate' | 'invalid'
    rule_result: Any = None  # resultado previsto de las reglas (si existe el motor)

    @property
    def errors(self) -> list[str]:
        return self.parsed.errors


@dataclass
class ImportPreview:
    path: str
    account_id: int
    file_sha256: str
    rows: list[PreviewRow] = field(default_factory=list)
    already_imported: list[ImportRecord] = field(default_factory=list)  # mismo sha256

    @property
    def new_rows(self) -> list[PreviewRow]:
        return [r for r in self.rows if r.status == "new"]

    @property
    def rows_total(self) -> int:
        return len(self.rows)

    @property
    def rows_new(self) -> int:
        return sum(r.status == "new" for r in self.rows)

    @property
    def rows_duplicate(self) -> int:
        return sum(r.status == "duplicate" for r in self.rows)

    @property
    def rows_invalid(self) -> int:
        return sum(r.status == "invalid" for r in self.rows)

    @property
    def file_already_imported(self) -> bool:
        return bool(self.already_imported)


@contextmanager
def _use(conn: sqlite3.Connection | None) -> Iterator[sqlite3.Connection]:
    if conn is not None:
        yield conn
        return
    c = connect()
    try:
        yield c
    finally:
        c.close()


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def normalize_concept(text: str) -> str:
    """Sin tildes, en minúsculas y con espacios colapsados."""
    return " ".join(fold(text).split())


def base_key(r: ParsedRow) -> str:
    bal = "" if r.balance_cents is None else str(r.balance_cents)
    raw = f"{r.op_date}|{r.amount_cents}|{normalize_concept(r.original_concept)}|{bal}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _apply_rules(rows: list[PreviewRow]) -> None:
    """Punto de enganche: usa `afm.rules.engine` si existe; si no, no hace nada."""
    try:
        from afm.rules import engine  # type: ignore[attr-defined]
    except ImportError:
        return
    fn = getattr(engine, "preview_rules", None)
    if fn is not None:
        fn(rows)


def _existing_keys(conn: sqlite3.Connection, account_id: int, keys: list[str]) -> set[str]:
    found: set[str] = set()
    for i in range(0, len(keys), _CHUNK):
        chunk = keys[i:i + _CHUNK]
        q = ",".join("?" * len(chunk))
        found.update(r[0] for r in conn.execute(
            f"SELECT dedupe_key FROM transactions WHERE account_id = ? AND dedupe_key IN ({q})",
            [account_id, *chunk]))
    return found


def preview_import(path: str | Path, account_id: int, mapping: MappingProposal, *,
                   conn: sqlite3.Connection | None = None, sheet: str | int | None = None
                   ) -> ImportPreview:
    grid = read_grid(path, sheet)
    parsed = apply_mapping(grid, mapping)
    seen: Counter[str] = Counter()
    rows: list[PreviewRow] = []
    for p in parsed:
        if p.errors or p.op_date is None or p.amount_cents is None:
            rows.append(PreviewRow(p, None, "invalid"))
            continue
        b = base_key(p)
        key = f"{b}#{seen[b]}"
        seen[b] += 1
        rows.append(PreviewRow(p, key))
    sha = file_sha256(path)
    with _use(conn) as c:
        existing = _existing_keys(c, account_id, [r.dedupe_key for r in rows if r.dedupe_key])
        previous = services.find_imports_by_sha256(c, sha)
    for r in rows:
        if r.dedupe_key in existing:
            r.status = "duplicate"
    _apply_rules(rows)
    return ImportPreview(str(path), account_id, sha, rows,
                         [i for i in previous if i.account_id == account_id])


def commit_import(preview: ImportPreview, filename: str, profile_id: int | None = None, *,
                  conn: sqlite3.Connection | None = None) -> int:
    """Guarda el lote y sus movimientos nuevos en una sola transacción; devuelve el id del lote.

    Si el archivo ya se importó antes (mismo sha256) la información está en
    `preview.already_imported`; la decisión de continuar es de quien llama.
    """
    with _use(conn) as c, transaction(c):
        imp = services.create_import(
            c, account_id=preview.account_id, filename=filename,
            file_sha256=preview.file_sha256, profile_id=profile_id)
        new = dup = 0
        for r in preview.rows:
            if r.status == "invalid":
                continue
            p = r.parsed
            tx = NewTransaction(
                account_id=preview.account_id, import_id=imp.id, op_date=p.op_date,  # type: ignore[arg-type]
                amount_cents=p.amount_cents, original_concept=p.original_concept,  # type: ignore[arg-type]
                raw_json=json.dumps(p.raw, ensure_ascii=False), dedupe_key=r.dedupe_key,  # type: ignore[arg-type]
                value_date=p.value_date, balance_cents=p.balance_cents)
            if r.status == "new" and insert_transaction(c, tx) is not None:
                new += 1
            else:  # duplicada en la vista previa o aparecida desde entonces
                dup += 1
        services.update_import_counts(c, imp.id, rows_total=preview.rows_total,
                                      rows_new=new, rows_duplicate=dup)
        return imp.id


def undo_import(import_id: int, *, conn: sqlite3.Connection | None = None) -> None:
    """Borra el lote y, en cascada, sus movimientos."""
    with _use(conn) as c, transaction(c):
        services.delete_import(c, import_id)


def list_imports(account_id: int | None = None, *, conn: sqlite3.Connection | None = None
                 ) -> list[ImportRecord]:
    with _use(conn) as c:
        return services.list_imports(c, account_id)
