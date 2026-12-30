"""Dataclasses de las entidades. Dinero en céntimos (int), fechas ISO (str)."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from afm.db.splits import Split
    from afm.db.transfers import TransferRef

NATURES = ("necesario", "prescindible", "ingreso", "transferencia", "sin_clasificar")


@dataclass(slots=True)
class Account:
    id: int
    name: str
    bank_profile_id: int | None
    iban: str | None
    currency: str
    created_at: str

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> Account:
        return cls(r["id"], r["name"], r["bank_profile_id"], r["iban"], r["currency"],
                   r["created_at"])


@dataclass(slots=True)
class BankProfile:
    id: int
    name: str
    file_kind: str
    sheet_name: str | None
    header_row: int
    mapping: dict[str, Any]
    date_format: str
    decimal_sep: str
    thousands_sep: str
    amount_mode: str
    invert_sign: bool
    header_signature: str | None
    created_at: str

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> BankProfile:
        return cls(r["id"], r["name"], r["file_kind"], r["sheet_name"], r["header_row"],
                   json.loads(r["mapping_json"]), r["date_format"], r["decimal_sep"],
                   r["thousands_sep"], r["amount_mode"], bool(r["invert_sign"]),
                   r["header_signature"], r["created_at"])


@dataclass(slots=True)
class ImportRecord:
    id: int
    account_id: int
    profile_id: int | None
    filename: str
    file_sha256: str
    imported_at: str
    rows_total: int
    rows_new: int
    rows_duplicate: int

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> ImportRecord:
        return cls(r["id"], r["account_id"], r["profile_id"], r["filename"], r["file_sha256"],
                   r["imported_at"], r["rows_total"], r["rows_new"], r["rows_duplicate"])


@dataclass(slots=True)
class Category:
    id: int
    name: str
    color: str
    parent_id: int | None
    nature: str
    archived: bool

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> Category:
        return cls(r["id"], r["name"], r["color"], r["parent_id"], r["nature"],
                   bool(r["archived"]))


@dataclass(slots=True)
class Tag:
    id: int
    name: str
    color: str

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> Tag:
        return cls(r["id"], r["name"], r["color"])


@dataclass(slots=True)
class Rule:
    id: int
    name: str
    enabled: bool
    priority: int
    match_mode: str
    conditions: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    stop_processing: bool
    created_at: str

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> Rule:
        return cls(r["id"], r["name"], bool(r["enabled"]), r["priority"], r["match_mode"],
                   json.loads(r["conditions_json"]), json.loads(r["actions_json"]),
                   bool(r["stop_processing"]), r["created_at"])


@dataclass(slots=True)
class TagRef:
    id: int
    name: str
    color: str
    source: str


@dataclass(slots=True)
class Transaction:
    id: int
    account_id: int
    import_id: int
    op_date: str
    value_date: str | None
    amount_cents: int
    balance_cents: int | None
    original_concept: str
    raw_json: str
    concept: str | None
    display_concept: str
    category_id: int | None
    notes: str | None
    concept_source: str
    category_source: str
    concept_rule_id: int | None
    category_rule_id: int | None
    dedupe_key: str
    created_at: str
    updated_at: str
    notes_source: str = "none"
    notes_rule_id: int | None = None
    tags: list[TagRef] = field(default_factory=list)
    # Partes de la división virtual (vacía si no está dividido); ver `afm.db.splits`.
    splits: list[Split] = field(default_factory=list)
    # El otro lado de su vínculo de transferencia (None si no está vinculado); ver `afm.db.transfers`.
    transfer: TransferRef | None = None

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> Transaction:
        return cls(
            r["id"], r["account_id"], r["import_id"], r["op_date"], r["value_date"],
            r["amount_cents"], r["balance_cents"], r["original_concept"], r["raw_json"],
            r["concept"], r["display_concept"], r["category_id"], r["notes"],
            r["concept_source"], r["category_source"], r["concept_rule_id"],
            r["category_rule_id"], r["dedupe_key"], r["created_at"], r["updated_at"],
            r["notes_source"], r["notes_rule_id"],
        )


@dataclass(slots=True)
class NewTransaction:
    account_id: int
    import_id: int
    op_date: str
    amount_cents: int
    original_concept: str
    raw_json: str
    dedupe_key: str
    value_date: str | None = None
    balance_cents: int | None = None


@dataclass(slots=True)
class TransactionFilter:
    date_from: str | None = None
    date_to: str | None = None
    account_id: int | None = None
    category_id: int | None = None
    exact_category: bool = False  # True: solo esa categoría, sin sus subcategorías
    uncategorized: bool = False
    tag_id: int | None = None
    text: str | None = None
    kind: str | None = None  # 'income' (importe > 0), 'expense' (importe < 0) o None (todos)
    pending_review: bool = False  # solo los de categoría propuesta por la IA sin revisar
    hide_transfers: bool = False  # oculta los vinculados como transferencia entre cuentas


@dataclass(frozen=True, slots=True)
class TransactionTotals:
    """Suma de los movimientos de un filtro. `expense` es negativo (suma de los importes < 0)."""

    count: int
    income_cents: int
    expense_cents: int

    @property
    def balance_cents(self) -> int:
        return self.income_cents + self.expense_cents
