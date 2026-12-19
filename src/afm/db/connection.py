"""Conexión SQLite de la aplicación."""
from __future__ import annotations

import sqlite3
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from afm.db import paths
from afm.db.migrations import migrate


def fold(text: object) -> str:
    """Minúsculas y sin tildes, para buscar texto."""
    if text is None:
        return ""
    s = unicodedata.normalize("NFD", str(text).casefold())
    return "".join(c for c in s if not unicodedata.combining(c))


def connect(db_file: Path | str | None = None, *, run_migrations: bool = True) -> sqlite3.Connection:
    """Abre (y crea si hace falta) la BD, con pragmas y migraciones aplicadas.

    La conexión está en modo autocommit; para varias sentencias atómicas usa `transaction`.
    """
    path = Path(db_file) if db_file is not None else paths.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.create_function("fold", 1, fold, deterministic=True)
    if run_migrations:
        migrate(conn)
    return conn


@contextmanager
def use_connection(conn: sqlite3.Connection | None) -> Iterator[sqlite3.Connection]:
    """Usa `conn` si se da; si no, abre la BD de la aplicación y la cierra al salir."""
    if conn is not None:
        yield conn
        return
    c = connect()
    try:
        yield c
    finally:
        c.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN/COMMIT (ROLLBACK si hay excepción). Admite anidamiento con SAVEPOINT."""
    if conn.in_transaction:
        conn.execute("SAVEPOINT afm_sp")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK TO afm_sp")
            conn.execute("RELEASE afm_sp")
            raise
        conn.execute("RELEASE afm_sp")
        return
    conn.execute("BEGIN")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
