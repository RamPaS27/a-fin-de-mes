"""Copias de seguridad, exportación e importación de la BD completa (API backup de sqlite3)."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from afm.db import paths
from afm.db.migrations import APPLICATION_ID, LATEST_VERSION, migrate
from afm.i18n import tr

KEEP_BACKUPS = 10


class BackupError(Exception):
    """Error con mensaje ya traducido, apto para mostrar al usuario."""


def _copy(src: sqlite3.Connection, dest_path: Path, *, single_file: bool = False) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest = sqlite3.connect(dest_path)
    try:
        src.backup(dest)
        if single_file:
            dest.execute("PRAGMA journal_mode = DELETE")
    finally:
        dest.close()


def _open_src(db_file: Path) -> sqlite3.Connection:
    return sqlite3.connect(db_file)


def create_backup(db_file: Path | None = None, backups_dir: Path | None = None,
                  keep: int = KEEP_BACKUPS) -> Path | None:
    """Copia la BD a `backups/afm-YYYYmmdd-HHMMSS.sqlite` y conserva las `keep` últimas.

    Devuelve None si aún no existe la BD."""
    db_file = Path(db_file) if db_file else paths.db_path()
    backups_dir = Path(backups_dir) if backups_dir else db_file.parent / paths.BACKUPS_DIRNAME
    if not db_file.exists():
        return None
    dest = backups_dir / f"afm-{datetime.now():%Y%m%d-%H%M%S}.sqlite"
    src = _open_src(db_file)
    try:
        _copy(src, dest, single_file=True)
    finally:
        src.close()
    for old in sorted(backups_dir.glob("afm-*.sqlite"))[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
    return dest


def export_database(dest_path: Path | str, db_file: Path | None = None) -> Path:
    """Exporta la BD entera a un único archivo SQLite."""
    db_file = Path(db_file) if db_file else paths.db_path()
    dest = Path(dest_path)
    if dest.resolve() == db_file.resolve():
        raise BackupError(tr("Backup", "El destino no puede ser la propia base de datos."))
    if not db_file.exists():
        raise BackupError(tr("Backup", "No existe todavía ninguna base de datos que exportar."))
    src = _open_src(db_file)
    try:
        _copy(src, dest, single_file=True)
    except (OSError, sqlite3.Error) as e:
        raise BackupError(tr("Backup", "No se pudo exportar la base de datos: {}").format(e)) from e
    finally:
        src.close()
    return dest


def validate_database_file(src_path: Path | str) -> int:
    """Comprueba que es una BD de A fin de mes importable. Devuelve su user_version."""
    p = Path(src_path)
    if not p.is_file():
        raise BackupError(tr("Backup", "El archivo no existe: {}").format(p))
    try:
        conn = sqlite3.connect(f"{p.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as e:
        raise BackupError(tr("Backup", "No se pudo abrir el archivo: {}").format(e)) from e
    try:
        try:
            app_id = conn.execute("PRAGMA application_id").fetchone()[0]
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        except sqlite3.DatabaseError as e:
            raise BackupError(tr("Backup", "El archivo no es una base de datos SQLite válida.")) from e
        if app_id != APPLICATION_ID:
            raise BackupError(tr("Backup", "El archivo no es una base de datos de A fin de mes."))
        if version > LATEST_VERSION:
            raise BackupError(tr(
                "Backup",
                "La base de datos es de una versión más reciente de la aplicación "
                "(esquema {} > {}). Actualiza la aplicación.").format(version, LATEST_VERSION))
        if version < 1:
            raise BackupError(tr("Backup", "La base de datos está vacía o incompleta."))
        try:
            check = conn.execute("PRAGMA quick_check").fetchone()[0]
        except sqlite3.DatabaseError as e:
            raise BackupError(tr("Backup", "El archivo no es una base de datos SQLite válida.")) from e
        if check != "ok":
            raise BackupError(tr("Backup", "La base de datos está dañada: {}").format(check))
        return int(version)
    finally:
        conn.close()


def import_database(src_path: Path | str, db_file: Path | None = None,
                    backups_dir: Path | None = None) -> Path | None:
    """Sustituye la BD actual por la del archivo. Debe cerrarse antes cualquier conexión abierta
    a la BD y reabrirse después. Devuelve la ruta de la copia de seguridad previa (si la había)."""
    validate_database_file(src_path)
    db_file = Path(db_file) if db_file else paths.db_path()
    backup = create_backup(db_file, backups_dir)
    src = sqlite3.connect(f"{Path(src_path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        db_file.parent.mkdir(parents=True, exist_ok=True)
        dest = sqlite3.connect(db_file)
        try:
            src.backup(dest)  # sustituye por completo el contenido de destino
            dest.execute("PRAGMA journal_mode = WAL")
            migrate(dest)
        finally:
            dest.close()
    except (OSError, sqlite3.Error) as e:
        raise BackupError(tr("Backup", "No se pudo importar la base de datos: {}").format(e)) from e
    finally:
        src.close()
    return backup
