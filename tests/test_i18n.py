import pytest
from PySide6.QtCore import QLocale

from afm.i18n import format_date, format_money, parse_money


def setup_function():
    QLocale.setDefault(QLocale("es_ES"))


def test_format_money():
    assert format_money(123456) == "1.234,56\u00a0€"
    assert format_money(5) == "0,05\u00a0€"
    assert format_money(-100000) == "-1.000,00\u00a0€"
    assert format_money(0) == "0,00\u00a0€"


def test_format_date():
    assert "2026" in format_date("2026-03-05") or "26" in format_date("2026-03-05")


def test_parse_money():
    assert parse_money("12,50") == 1250
    assert parse_money("1.234,5") == 123450
    assert parse_money("12.50") == 1250
    assert parse_money("12.5") == 1250 and parse_money("7") == 700
    assert parse_money("12 €") == 1200 and parse_money("12,50\u00a0€") == 1250
    assert parse_money(" 0,05 ") == 5 and parse_money("-3,20") == -320
    assert isinstance(parse_money("12,50"), int)
    for bad in ("abc", "1,234", "", "  ", "12,505", "NaN", "inf", "1,2,3", "€"):
        with pytest.raises(ValueError):
            parse_money(bad)
