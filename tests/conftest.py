import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def _isolated_app_db(tmp_path, monkeypatch):
    """Ningún test toca la BD real del usuario: `connect()` sin ruta usa una carpeta temporal."""
    from afm.db import connection

    monkeypatch.setattr(
        connection, "paths", SimpleNamespace(db_path=lambda: tmp_path / "app-data" / "afm.sqlite"))


@pytest.fixture(autouse=True)
def _spanish_locale():
    """La aplicación arranca con es_ES; los tests que formatean importes o fechas lo necesitan."""
    from PySide6.QtCore import QLocale

    previous = QLocale()
    QLocale.setDefault(QLocale("es_ES"))
    yield
    QLocale.setDefault(previous)


@pytest.fixture(autouse=True)
def _isolated_ai(tmp_path, monkeypatch):
    """La IA no toca el token real ni usa la red: `token_path` va a `tmp_path`, `GITHUB_TOKEN`
    se borra y `urlopen` falla si algún test intenta salir a internet."""
    import urllib.request

    from afm.ai import config

    monkeypatch.setattr(config, "token_path", lambda: tmp_path / "ai-data" / "ai_token")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    def _no_network(*args, **kwargs):
        raise AssertionError("Los tests no pueden usar la red (urlopen)")

    monkeypatch.setattr(urllib.request, "urlopen", _no_network)
