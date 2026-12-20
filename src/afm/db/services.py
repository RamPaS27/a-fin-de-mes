"""CRUD de cuentas, perfiles, importaciones, categorías, etiquetas, reglas y ajustes."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from afm.db.models import (
    NATURES,
    Account,
    BankProfile,
    Category,
    ImportRecord,
    Rule,
    Tag,
)


def _check_color(color: str) -> str:
    c = color.strip()
    if len(c) != 7 or c[0] != "#" or any(ch not in "0123456789abcdefABCDEF" for ch in c[1:]):
        raise ValueError(f"Color inválido: {color!r}")
    return c.upper()


def _check_nature(nature: str) -> str:
    if nature not in NATURES:
        raise ValueError(f"Naturaleza inválida: {nature!r}")
    return nature


def _ins(conn: sqlite3.Connection, sql: str, params: tuple | dict) -> int:
    cur = conn.execute(sql, params)
    assert cur.lastrowid is not None
    return cur.lastrowid


# ---------------------------------------------------------------- cuentas
def create_account(conn: sqlite3.Connection, name: str, *, bank_profile_id: int | None = None,
                   iban: str | None = None, currency: str = "EUR") -> Account:
    new_id = _ins(conn, "INSERT INTO accounts (name, bank_profile_id, iban, currency) "
                  "VALUES (?, ?, ?, ?)", (name, bank_profile_id, iban, currency))
    return get_account(conn, new_id)  # type: ignore[return-value]


def get_account(conn: sqlite3.Connection, account_id: int) -> Account | None:
    r = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    return Account.from_row(r) if r else None


def list_accounts(conn: sqlite3.Connection) -> list[Account]:
    return [Account.from_row(r) for r in conn.execute("SELECT * FROM accounts ORDER BY name, id")]


def update_account(conn: sqlite3.Connection, account_id: int, *, name: str, bank_profile_id: int | None,
                   iban: str | None, currency: str) -> None:
    conn.execute("UPDATE accounts SET name=?, bank_profile_id=?, iban=?, currency=? WHERE id=?",
                 (name, bank_profile_id, iban, currency, account_id))


def delete_account(conn: sqlite3.Connection, account_id: int) -> None:
    """Falla (IntegrityError) si la cuenta tiene importaciones o movimientos."""
    conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))


# --------------------------------------------------------------- perfiles
def create_profile(conn: sqlite3.Connection, name: str, *, file_kind: str = "csv",
                   sheet_name: str | None = None, header_row: int = 0,
                   mapping: dict[str, Any] | None = None, date_format: str = "%d/%m/%Y",
                   decimal_sep: str = ",", thousands_sep: str = ".",
                   amount_mode: str = "single", invert_sign: bool = False,
                   header_signature: str | None = None) -> BankProfile:
    new_id = _ins(
        conn,
        "INSERT INTO bank_profiles (name, file_kind, sheet_name, header_row, mapping_json, "
        "date_format, decimal_sep, thousands_sep, amount_mode, invert_sign, header_signature) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (name, file_kind, sheet_name, header_row, json.dumps(mapping or {}, ensure_ascii=False),
         date_format, decimal_sep, thousands_sep, amount_mode, int(invert_sign), header_signature))
    return get_profile(conn, new_id)  # type: ignore[return-value]


def get_profile(conn: sqlite3.Connection, profile_id: int) -> BankProfile | None:
    r = conn.execute("SELECT * FROM bank_profiles WHERE id = ?", (profile_id,)).fetchone()
    return BankProfile.from_row(r) if r else None


def get_profile_by_name(conn: sqlite3.Connection, name: str) -> BankProfile | None:
    r = conn.execute("SELECT * FROM bank_profiles WHERE name = ?", (name,)).fetchone()
    return BankProfile.from_row(r) if r else None


def get_profile_by_signature(conn: sqlite3.Connection, signature: str) -> BankProfile | None:
    r = conn.execute("SELECT * FROM bank_profiles WHERE header_signature = ? ORDER BY id LIMIT 1",
                     (signature,)).fetchone()
    return BankProfile.from_row(r) if r else None


def list_profiles(conn: sqlite3.Connection) -> list[BankProfile]:
    return [BankProfile.from_row(r)
            for r in conn.execute("SELECT * FROM bank_profiles ORDER BY name")]


def update_profile(conn: sqlite3.Connection, p: BankProfile) -> None:
    conn.execute(
        "UPDATE bank_profiles SET name=?, file_kind=?, sheet_name=?, header_row=?, mapping_json=?, "
        "date_format=?, decimal_sep=?, thousands_sep=?, amount_mode=?, invert_sign=?, "
        "header_signature=? WHERE id=?",
        (p.name, p.file_kind, p.sheet_name, p.header_row, json.dumps(p.mapping, ensure_ascii=False),
         p.date_format, p.decimal_sep, p.thousands_sep, p.amount_mode, int(p.invert_sign),
         p.header_signature, p.id))


def delete_profile(conn: sqlite3.Connection, profile_id: int) -> None:
    conn.execute("DELETE FROM bank_profiles WHERE id = ?", (profile_id,))


# ----------------------------------------------------------- importaciones
def create_import(conn: sqlite3.Connection, *, account_id: int, filename: str, file_sha256: str,
                  profile_id: int | None = None, rows_total: int = 0, rows_new: int = 0,
                  rows_duplicate: int = 0) -> ImportRecord:
    new_id = _ins(
        conn,
        "INSERT INTO imports (account_id, profile_id, filename, file_sha256, rows_total, "
        "rows_new, rows_duplicate) VALUES (?,?,?,?,?,?,?)",
        (account_id, profile_id, filename, file_sha256, rows_total, rows_new, rows_duplicate))
    return get_import(conn, new_id)  # type: ignore[return-value]


def get_import(conn: sqlite3.Connection, import_id: int) -> ImportRecord | None:
    r = conn.execute("SELECT * FROM imports WHERE id = ?", (import_id,)).fetchone()
    return ImportRecord.from_row(r) if r else None


def list_imports(conn: sqlite3.Connection, account_id: int | None = None) -> list[ImportRecord]:
    sql, args = "SELECT * FROM imports", ()
    if account_id is not None:
        sql, args = sql + " WHERE account_id = ?", (account_id,)
    return [ImportRecord.from_row(r) for r in conn.execute(sql + " ORDER BY id DESC", args)]


def update_import_counts(conn: sqlite3.Connection, import_id: int, *, rows_total: int,
                         rows_new: int, rows_duplicate: int) -> None:
    conn.execute("UPDATE imports SET rows_total=?, rows_new=?, rows_duplicate=? WHERE id=?",
                 (rows_total, rows_new, rows_duplicate, import_id))


def delete_import(conn: sqlite3.Connection, import_id: int) -> None:
    """Borra la importación y, en cascada, sus movimientos."""
    conn.execute("DELETE FROM imports WHERE id = ?", (import_id,))


def find_imports_by_sha256(conn: sqlite3.Connection, sha256: str) -> list[ImportRecord]:
    return [ImportRecord.from_row(r)
            for r in conn.execute("SELECT * FROM imports WHERE file_sha256 = ?", (sha256,))]


# ------------------------------------------------------------- categorías
def check_max_depth(conn: sqlite3.Connection, category_id: int | None, parent_id: int | None) -> None:
    """Lanza ValueError si colgar `category_id` (None si es nueva) de `parent_id` daría más de
    dos niveles (categoría → subcategoría)."""
    if parent_id is None:
        return
    parent = get_category(conn, parent_id)
    if parent is not None and parent.parent_id is not None:
        raise ValueError("Una subcategoría no puede tener subcategorías: solo hay dos niveles")
    if category_id is not None and conn.execute(
            "SELECT 1 FROM categories WHERE parent_id = ? LIMIT 1", (category_id,)).fetchone():
        raise ValueError("Una categoría con subcategorías no puede ser subcategoría de otra")


def create_category(conn: sqlite3.Connection, name: str, *, color: str = "#9E9E9E",
                    parent_id: int | None = None, nature: str = "sin_clasificar") -> Category:
    check_max_depth(conn, None, parent_id)
    new_id = _ins(conn, "INSERT INTO categories (name, color, parent_id, nature) VALUES (?,?,?,?)",
                  (name, _check_color(color), parent_id, _check_nature(nature)))
    return get_category(conn, new_id)  # type: ignore[return-value]


def get_category(conn: sqlite3.Connection, category_id: int) -> Category | None:
    r = conn.execute("SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone()
    return Category.from_row(r) if r else None


def get_category_by_name(conn: sqlite3.Connection, name: str) -> Category | None:
    r = conn.execute("SELECT * FROM categories WHERE name = ?", (name,)).fetchone()
    return Category.from_row(r) if r else None


def list_categories(conn: sqlite3.Connection, *, include_archived: bool = False) -> list[Category]:
    sql = "SELECT * FROM categories"
    if not include_archived:
        sql += " WHERE archived = 0"
    return [Category.from_row(r) for r in conn.execute(sql + " ORDER BY id")]


def update_category(conn: sqlite3.Connection, c: Category) -> None:
    if c.parent_id == c.id:
        raise ValueError("Una categoría no puede ser su propio padre")
    check_max_depth(conn, c.id, c.parent_id)
    conn.execute("UPDATE categories SET name=?, color=?, parent_id=?, nature=?, archived=? "
                 "WHERE id=?", (c.name, _check_color(c.color), c.parent_id,
                                _check_nature(c.nature), int(c.archived), c.id))


def delete_category(conn: sqlite3.Connection, category_id: int) -> None:
    """Los movimientos que la usaban quedan sin categoría."""
    conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))


# --------------------------------------------------------------- etiquetas
def create_tag(conn: sqlite3.Connection, name: str, *, color: str = "#9E9E9E") -> Tag:
    new_id = _ins(conn, "INSERT INTO tags (name, color) VALUES (?, ?)", (name, _check_color(color)))
    return get_tag(conn, new_id)  # type: ignore[return-value]


def get_tag(conn: sqlite3.Connection, tag_id: int) -> Tag | None:
    r = conn.execute("SELECT * FROM tags WHERE id = ?", (tag_id,)).fetchone()
    return Tag.from_row(r) if r else None


def get_tag_by_name(conn: sqlite3.Connection, name: str) -> Tag | None:
    r = conn.execute("SELECT * FROM tags WHERE name = ?", (name,)).fetchone()
    return Tag.from_row(r) if r else None


def list_tags(conn: sqlite3.Connection) -> list[Tag]:
    return [Tag.from_row(r) for r in conn.execute("SELECT * FROM tags ORDER BY name")]


def update_tag(conn: sqlite3.Connection, t: Tag) -> None:
    conn.execute("UPDATE tags SET name=?, color=? WHERE id=?", (t.name, _check_color(t.color), t.id))


def delete_tag(conn: sqlite3.Connection, tag_id: int) -> None:
    conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))


# ------------------------------------------------------------------ reglas
def create_rule(conn: sqlite3.Connection, name: str, *, conditions: list[dict[str, Any]],
                actions: list[dict[str, Any]], match_mode: str = "all", priority: int = 100,
                enabled: bool = True, stop_processing: bool = False) -> Rule:
    new_id = _ins(
        conn,
        "INSERT INTO rules (name, enabled, priority, match_mode, conditions_json, actions_json, "
        "stop_processing) VALUES (?,?,?,?,?,?,?)",
        (name, int(enabled), priority, match_mode, json.dumps(conditions, ensure_ascii=False),
         json.dumps(actions, ensure_ascii=False), int(stop_processing)))
    return get_rule(conn, new_id)  # type: ignore[return-value]


def get_rule(conn: sqlite3.Connection, rule_id: int) -> Rule | None:
    r = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
    return Rule.from_row(r) if r else None


def list_rules(conn: sqlite3.Connection, *, only_enabled: bool = False) -> list[Rule]:
    sql = "SELECT * FROM rules" + (" WHERE enabled = 1" if only_enabled else "")
    return [Rule.from_row(r) for r in conn.execute(sql + " ORDER BY priority, id")]


def update_rule(conn: sqlite3.Connection, r: Rule) -> None:
    conn.execute(
        "UPDATE rules SET name=?, enabled=?, priority=?, match_mode=?, conditions_json=?, "
        "actions_json=?, stop_processing=? WHERE id=?",
        (r.name, int(r.enabled), r.priority, r.match_mode,
         json.dumps(r.conditions, ensure_ascii=False), json.dumps(r.actions, ensure_ascii=False),
         int(r.stop_processing), r.id))


def delete_rule(conn: sqlite3.Connection, rule_id: int) -> None:
    conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))


# ----------------------------------------------------------------- ajustes
def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    r = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return r["value"] if r else default


def set_setting(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
