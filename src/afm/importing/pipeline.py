"""Proceso de importación sin interfaz: previsualizar, confirmar, deshacer y listar.

Todas las funciones aceptan `conn` opcional (por defecto abren la BD de la aplicación y la cierran).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from afm.db import services
from afm.db.connection import fold, transaction
from afm.db.connection import use_connection as _use
from afm.db.models import ImportRecord, NewTransaction
from afm.db.transactions import (
    find_by_dedupe_keys,
    insert_transaction,
    used_dedupe_suffixes,
)
from afm.importing.mapping import MappingProposal, ParsedRow, apply_mapping
from afm.importing.readers import read_grid
from afm.rules import engine
from afm.rules.engine import Changes

_CHUNK = 500


@dataclass
class PreviewRow:
    parsed: ParsedRow
    dedupe_key: str | None = None
    status: str = "new"  # 'new' | 'duplicate' | 'invalid'
    rule_result: Changes | None = None  # resultado previsto (filas nuevas y duplicados forzados)
    force: bool = False  # solo cuenta si status == "duplicate": importar de todas formas

    @property
    def errors(self) -> list[str]:
        return self.parsed.errors


@dataclass(frozen=True)
class ExistingMatch:
    """Movimiento ya guardado que coincide con una fila duplicada."""

    transaction_id: int
    op_date: str
    amount_cents: int
    display_concept: str
    category_id: int | None
    import_id: int
    filename: str
    imported_at: str


@dataclass
class ImportPreview:
    path: str
    account_id: int
    file_sha256: str
    rows: list[PreviewRow] = field(default_factory=list)
    already_imported: list[ImportRecord] = field(default_factory=list)  # mismo sha256
    existing: dict[str, ExistingMatch] = field(default_factory=dict)  # por dedupe_key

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
    def duplicate_rows(self) -> list[PreviewRow]:
        return [r for r in self.rows if r.status == "duplicate"]

    @property
    def rows_forced(self) -> int:
        return sum(r.status == "duplicate" and r.force for r in self.rows)

    @property
    def rows_to_import(self) -> int:
        return self.rows_new + self.rows_forced

    @property
    def rows_invalid(self) -> int:
        return sum(r.status == "invalid" for r in self.rows)

    @property
    def file_already_imported(self) -> bool:
        return bool(self.already_imported)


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
        matches = find_by_dedupe_keys(
            c, account_id, [r.dedupe_key for r in rows if r.dedupe_key])
        existing = set(matches)
        previous = services.find_imports_by_sha256(c, sha)
        for r in rows:
            if r.dedupe_key in existing:
                r.status = "duplicate"
        engine.apply_on_import(rows, account_id, conn=c)
    return ImportPreview(str(path), account_id, sha, rows,
                         [i for i in previous if i.account_id == account_id],
                         {k: ExistingMatch(*v) for k, v in matches.items()})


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
        # Las reglas pueden haber cambiado desde la vista previa: se reevalúan aquí.
        engine.apply_on_import(preview.rows, preview.account_id, conn=c)
        new = dup = 0
        assigned: dict[str, set[int]] = {}  # sufijos ya asignados en este commit, por base
        for r in preview.rows:
            if r.status == "invalid":
                continue
            forced = r.status == "duplicate" and r.force
            key = r.dedupe_key
            if forced:
                base = r.dedupe_key.split("#", 1)[0]  # type: ignore[union-attr]
                if base not in assigned:
                    assigned[base] = used_dedupe_suffixes(c, preview.account_id, base)
                k = 0
                while k in assigned[base]:
                    k += 1
                assigned[base].add(k)
                key = f"{base}#{k}"
            p = r.parsed
            tx = NewTransaction(
                account_id=preview.account_id, import_id=imp.id, op_date=p.op_date,  # type: ignore[arg-type]
                amount_cents=p.amount_cents, original_concept=p.original_concept,  # type: ignore[arg-type]
                raw_json=json.dumps(p.raw, ensure_ascii=False), dedupe_key=key,  # type: ignore[arg-type]
                value_date=p.value_date, balance_cents=p.balance_cents)
            tx_id = insert_transaction(c, tx) if r.status == "new" or forced else None
            if tx_id is not None:
                new += 1
                if r.rule_result:
                    engine.apply_changes(c, tx_id, r.rule_result)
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
