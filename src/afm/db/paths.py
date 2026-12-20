"""Ubicación de los datos de la aplicación."""
from __future__ import annotations

import sys
from pathlib import Path

from platformdirs import user_data_dir

APP_NAME = "AFinDeMes"
PORTABLE_MARKER = "portable.txt"
DB_FILENAME = "afm.sqlite"
BACKUPS_DIRNAME = "backups"
LOGS_DIRNAME = "logs"
LOG_FILENAME = "afm.log"


def _project_root() -> Path:
    # src/afm/db/paths.py -> raíz del proyecto
    return Path(__file__).resolve().parents[3]


def _app_dir() -> Path:
    """Carpeta del ejecutable (congelado) o de la raíz del proyecto."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return _project_root()


def resource_dir() -> Path:
    """Raíz de los recursos (`locales/`, `resources/`): la de PyInstaller o la del proyecto."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", None) or Path(sys.executable).resolve().parent)
    return _project_root()


def portable_base() -> Path | None:
    """`<carpeta>/datos` si existe `portable.txt` junto al ejecutable o a la raíz."""
    for base in dict.fromkeys([_app_dir(), _project_root()]):
        if (base / PORTABLE_MARKER).is_file():
            return base / "datos"
    return None


def data_dir() -> Path:
    """Directorio de datos (portable o el de usuario de la plataforma)."""
    portable = portable_base()
    if portable is not None:
        return portable
    return Path(user_data_dir(APP_NAME, appauthor=False))


def db_path() -> Path:
    return data_dir() / DB_FILENAME


def backups_dir() -> Path:
    return data_dir() / BACKUPS_DIRNAME


def logs_dir() -> Path:
    return data_dir() / LOGS_DIRNAME


def log_path() -> Path:
    return logs_dir() / LOG_FILENAME
