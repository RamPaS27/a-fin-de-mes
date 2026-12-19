"""Acceso a la BD desde la interfaz.

La interfaz no ejecuta SQL: solo abre una conexión y se la pasa a los servicios. Cada operación
abre la suya (también las que van a un hilo, porque `sqlite3` no comparte conexiones entre hilos).
`db_path=None` usa la BD de la aplicación.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from afm.db.connection import connect


@contextmanager
def open_db(db_path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
    finally:
        conn.close()
