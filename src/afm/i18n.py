"""Traducción y formato regional."""
from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

from PySide6.QtCore import (
    QCoreApplication,
    QLibraryInfo,
    QLocale,
    QTranslator,
)

DEFAULT_LANGUAGE = "es_ES"
LOCALES_DIR = Path(__file__).resolve().parents[2] / "locales"

_translators: list[QTranslator] = []


def tr(context: str, text: str, disambiguation: str | None = None, n: int = -1) -> str:
    """Envoltorio de QCoreApplication.translate para código fuera de QObject."""
    return QCoreApplication.translate(context, text, disambiguation, n)


def get_language(conn: sqlite3.Connection | None = None) -> str:
    """Idioma de la tabla de ajustes (clave «language») o es_ES por defecto."""
    if conn is not None:
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = 'language'").fetchone()
        except sqlite3.Error:
            row = None
        if row and row[0]:
            return str(row[0])
    return DEFAULT_LANGUAGE


def setup_translations(app: QCoreApplication, language: str = DEFAULT_LANGUAGE) -> None:
    """Instala QTranslator de qtbase y de la aplicación (si existe el .qm)."""
    for t in _translators:
        app.removeTranslator(t)
    _translators.clear()
    QLocale.setDefault(QLocale(language))

    qt_tr = QTranslator()
    if qt_tr.load(QLocale(language), "qtbase", "_", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(qt_tr)
        _translators.append(qt_tr)

    qm = LOCALES_DIR / f"afm_{language}.qm"
    if qm.exists():
        app_tr = QTranslator()
        if app_tr.load(str(qm)):
            app.installTranslator(app_tr)
            _translators.append(app_tr)


def format_money(cents: int) -> str:
    """Céntimos enteros -> «1.234,56 €» según la configuración regional."""
    loc = QLocale()
    sign = "-" if cents < 0 else ""
    euros, rest = divmod(abs(cents), 100)
    # CLDR en español no agrupa los miles de 4 cifras; se agrupa siempre a mano.
    whole = f"{euros:,}".replace(",", loc.groupSeparator())
    return f"{sign}{whole}{loc.decimalPoint()}{rest:02d}\u00a0€"


def format_date(iso: str) -> str:
    """Fecha ISO YYYY-MM-DD -> formato corto local."""
    return QLocale().toString(date.fromisoformat(iso), QLocale.ShortFormat)
