"""Servicio de perfiles de banco: guarda y carga `bank_profiles` (columnas en `mapping_json`)."""

from __future__ import annotations

import sqlite3
from typing import Any

from afm.db import services
from afm.db.models import BankProfile
from afm.importing.mapping import (
    ROLES,
    MappingProposal,
    header_signature,
    locate_header_row,
    match_profile,
)
from afm.importing.readers import Grid

NO_HEADER = -1  # `header_row` es NOT NULL en la tabla


def mapping_to_json(m: MappingProposal, headers: list[str] | None = None) -> dict[str, Any]:
    """Columnas por rol (y, si se dan, nombres de cabecera por número de columna);
    el resto del mapeo va en columnas propias de la tabla."""
    out: dict[str, Any] = {
        "version": 1, "columns": {r: v for r, v in m.columns.items() if r in ROLES}}
    if headers:
        out["headers"] = list(headers)
    return out


def header_names(grid: Grid, header_row: int | None) -> list[str] | None:
    """Textos de la fila de cabecera ("" si la celda está vacía); None sin cabecera."""
    if header_row is None or not 0 <= header_row < len(grid.rows):
        return None
    return [("" if c is None else str(c).strip()) for c in grid.rows[header_row]]


def profile_headers(profile: BankProfile) -> list[str]:
    """Nombres de cabecera guardados en el perfil ([] si no los hay)."""
    h = profile.mapping.get("headers")
    if isinstance(h, list) and all(isinstance(x, str) for x in h):
        return list(h)
    return []


def mapping_from_profile(profile: BankProfile, grid: Grid | None = None) -> MappingProposal:
    """Reconstruye el mapeo de un perfil. Con `grid`, localiza la cabecera donde esté hoy."""
    header_row: int | None = None if profile.header_row == NO_HEADER else profile.header_row
    if grid is not None and header_row is not None and profile.header_signature:
        header_row = locate_header_row(grid, profile.header_signature)
        if header_row is None:
            header_row = profile.header_row
    columns = {r: v for r, v in profile.mapping.get("columns", {}).items() if r in ROLES}
    return MappingProposal(
        header_row=header_row,
        columns=columns,
        date_format=profile.date_format,
        decimal_sep=profile.decimal_sep,
        thousands_sep=profile.thousands_sep,
        amount_mode=profile.amount_mode,
        invert_sign=profile.invert_sign,
        confidence={r: 1.0 for r in columns},
    )


def save_profile(conn: sqlite3.Connection, name: str, mapping: MappingProposal, grid: Grid, *,
                 file_kind: str = "csv", sheet_name: str | None = None) -> BankProfile:
    """Crea el perfil `name` o, si ya existe, lo actualiza con el mapeo corregido."""
    name = name.strip()
    if not name:
        raise ValueError("El nombre del banco no puede estar vacío")
    sig = header_signature(grid, mapping.header_row)
    names = header_names(grid, mapping.header_row)
    row = NO_HEADER if mapping.header_row is None else mapping.header_row
    existing = services.get_profile_by_name(conn, name)
    if existing is None:
        return services.create_profile(
            conn, name, file_kind=file_kind, sheet_name=sheet_name, header_row=row,
            mapping=mapping_to_json(mapping, names), date_format=mapping.date_format,
            decimal_sep=mapping.decimal_sep, thousands_sep=mapping.thousands_sep,
            amount_mode=mapping.amount_mode, invert_sign=mapping.invert_sign,
            header_signature=sig)
    existing.file_kind, existing.sheet_name, existing.header_row = file_kind, sheet_name, row
    existing.mapping = mapping_to_json(mapping, names)
    existing.date_format, existing.decimal_sep = mapping.date_format, mapping.decimal_sep
    existing.thousands_sep, existing.amount_mode = mapping.thousands_sep, mapping.amount_mode
    existing.invert_sign, existing.header_signature = mapping.invert_sign, sig
    services.update_profile(conn, existing)
    return existing


def list_profiles(conn: sqlite3.Connection) -> list[BankProfile]:
    return services.list_profiles(conn)


def load_profile(conn: sqlite3.Connection, profile_id: int, grid: Grid | None = None
                 ) -> tuple[BankProfile, MappingProposal] | None:
    p = services.get_profile(conn, profile_id)
    return (p, mapping_from_profile(p, grid)) if p else None


def auto_select_profile(conn: sqlite3.Connection, grid: Grid
                        ) -> tuple[BankProfile, MappingProposal] | None:
    """Perfil guardado cuya firma de cabecera coincide con el archivo, con su mapeo."""
    p = match_profile(grid, services.list_profiles(conn))
    return (p, mapping_from_profile(p, grid)) if p else None
