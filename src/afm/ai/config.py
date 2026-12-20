"""Ajustes de la IA. El token NO va en la BD (acabaría en copias y exportaciones): se guarda en
un archivo `ai_token` dentro de la carpeta de datos."""
from __future__ import annotations

import contextlib
import os
import sqlite3
from pathlib import Path

from afm.ai.providers import PROVIDERS, AIError, Provider
from afm.db import paths, services

KEY_ENABLED = "ai_enabled"
KEY_PROVIDER = "ai_provider"
KEY_MODEL = "ai_model"
DEFAULT_PROVIDER = "github"
TOKEN_FILENAME = "ai_token"
TOKEN_ENV_VAR = "GITHUB_TOKEN"


def is_enabled(conn: sqlite3.Connection) -> bool:
    return services.get_setting(conn, KEY_ENABLED, "0") == "1"


def set_enabled(conn: sqlite3.Connection, enabled: bool) -> None:
    services.set_setting(conn, KEY_ENABLED, "1" if enabled else "0")


def get_provider_name(conn: sqlite3.Connection) -> str:
    return services.get_setting(conn, KEY_PROVIDER) or DEFAULT_PROVIDER


def set_provider_name(conn: sqlite3.Connection, name: str) -> None:
    services.set_setting(conn, KEY_PROVIDER, name)


def get_model(conn: sqlite3.Connection) -> str:
    """Modelo elegido o, si no hay, el que el proveedor trae por defecto."""
    saved = (services.get_setting(conn, KEY_MODEL) or "").strip()
    if saved:
        return saved
    cls = PROVIDERS.get(get_provider_name(conn)) or PROVIDERS[DEFAULT_PROVIDER]
    return cls.default_model


def set_model(conn: sqlite3.Connection, model: str | None) -> None:
    services.set_setting(conn, KEY_MODEL, (model or "").strip() or None)


def token_path() -> Path:
    return paths.data_dir() / TOKEN_FILENAME


def load_token() -> str | None:
    """Token del archivo; si no hay archivo (o está vacío), el de `GITHUB_TOKEN`."""
    try:
        token = token_path().read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        token = ""
    if not token:
        token = os.environ.get(TOKEN_ENV_VAR, "").strip()
    return token or None


def save_token(token: str | None) -> None:
    """Guarda el token (0600 donde se pueda); con None o vacío, borra el archivo."""
    path = token_path()
    token = (token or "").strip()
    if not token:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token)
        with contextlib.suppress(OSError):  # en Windows/Wine puede no aplicar
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def make_provider(conn: sqlite3.Connection) -> Provider | None:
    """El proveedor configurado, o None si la IA está desactivada o falta el token."""
    if not is_enabled(conn):
        return None
    cls = PROVIDERS.get(get_provider_name(conn))
    token = load_token()
    if cls is None or token is None:
        return None
    try:
        return cls(token, get_model(conn))
    except AIError:  # token con caracteres imposibles
        return None
