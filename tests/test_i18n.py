from PySide6.QtCore import QLocale

from afm.i18n import format_date, format_money


def setup_function():
    QLocale.setDefault(QLocale("es_ES"))


def test_format_money():
    assert format_money(123456) == "1.234,56\u00a0€"
    assert format_money(5) == "0,05\u00a0€"
    assert format_money(-100000) == "-1.000,00\u00a0€"
    assert format_money(0) == "0,00\u00a0€"


def test_format_date():
    assert "2026" in format_date("2026-03-05") or "26" in format_date("2026-03-05")
