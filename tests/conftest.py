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
