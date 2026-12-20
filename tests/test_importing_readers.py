from datetime import date, datetime
from pathlib import Path

import pytest
from openpyxl import Workbook

from afm.importing.parsing import (
    detect_date_format,
    detect_number_format,
    parse_amount,
    parse_date,
)
from afm.importing.readers import detect_kind, grid_from_text, read_grid

FIXTURES = Path(__file__).parent / "fixtures" / "bancos"


@pytest.mark.parametrize(
    "value,expected",
    [
        ("1.234,56", 123456),
        ("-12,30 €", -1230),
        ("12.30", 1230),
        ("(12,30)", -1230),
        ("+1 234,56", 123456),
        ("12,30-", -1230),
        ("1.234.567,89", 123456789),
        ("1,234.56", 123456),
        ("1.234", 123400),
        ("0.5", 50),
        ("1234", 123400),
        (12.3, 1230),
        (-0.07, -7),
        (1.005, 101),
        (5, 500),
    ],
)
def test_parse_amount(value, expected):
    assert parse_amount(value) == expected


def test_parse_amount_explicit_separators():
    assert parse_amount("1.234", decimal_sep=".") == 123
    assert parse_amount("1,234", decimal_sep=",") == 123


@pytest.mark.parametrize("bad", ["", "abc", None, "1,2,3x", True])
def test_parse_amount_invalid(bad):
    with pytest.raises(ValueError):
        parse_amount(bad)


def test_detect_number_format():
    assert detect_number_format(["1.234,56", "-3,10"]) == (",", ".")
    assert detect_number_format(["1,234.56", "3.10", "12.5"]) == (".", ",")
    assert detect_number_format([]) == (",", ".")


@pytest.mark.parametrize(
    "value,expected",
    [
        ("31/12/2024", date(2024, 12, 31)),
        ("31-12-2024", date(2024, 12, 31)),
        ("31/12/24", date(2024, 12, 31)),
        ("2024-12-31", date(2024, 12, 31)),
        ("31.12.2024", date(2024, 12, 31)),
        ("31/12/2024 10:30:15", date(2024, 12, 31)),
        ("2024-12-31T10:30:00", date(2024, 12, 31)),
        ("03/04/2024", date(2024, 4, 3)),
        (datetime(2024, 5, 6, 7, 8), date(2024, 5, 6)),
        (45657, date(2024, 12, 31)),
        (45657.5, date(2024, 12, 31)),
    ],
)
def test_parse_date(value, expected):
    assert parse_date(value) == expected


def test_parse_date_fmt_and_invalid():
    assert parse_date("03/04/2024", "%m/%d/%Y") == date(2024, 3, 4)
    with pytest.raises(ValueError):
        parse_date("nada")


def test_detect_date_format():
    assert detect_date_format(["01/02/2024", "03/04/2024"]) == "%d/%m/%Y"
    assert detect_date_format(["01/02/2024", "02/13/2024"]) == "%m/%d/%Y"
    assert detect_date_format(["2024-01-31"]) == "%Y-%m-%d"
    assert detect_date_format(["31/12/24 10:00"]) == "%d/%m/%y"
    assert detect_date_format(["xx"]) is None


def test_xlsx_with_title_rows_and_totals(tmp_path):
    p = tmp_path / "extracto.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Movimientos"
    ws.append(["Extracto de cuenta"])
    ws.append([])
    ws.append([None, "Fecha", "Concepto", "Importe"])
    ws.append([None, datetime(2024, 1, 5), "Mercadona", -45.67])
    ws.append([None, datetime(2024, 1, 6), "Nómina", 1500])
    ws.append([None, None, "Total", 1454.33])
    wb.create_sheet("Otra").append(["x"])
    wb.save(p)

    g = read_grid(p)
    assert g.sheet == "Movimientos"
    assert g.sheet_names == ["Movimientos", "Otra"]
    assert g.rows[0] == ["Extracto de cuenta", None, None, None]
    assert g.rows[1] == [None, "Fecha", "Concepto", "Importe"]
    assert g.rows[2][1] == datetime(2024, 1, 5)
    assert g.rows[-1] == [None, None, "Total", 1454.33]
    assert read_grid(p, sheet="Otra").rows == [["x"]]


def test_xlsx_detected_by_content(tmp_path):
    src = tmp_path / "raro.xlsx"
    wb = Workbook()
    wb.active.append(["a", 1])
    wb.save(src)
    p = tmp_path / "raro.dat"
    src.rename(p)
    assert detect_kind(p) == "xlsx"
    assert read_grid(p).rows == [["a", 1]]


def test_csv_cp1252_semicolon(tmp_path):
    p = tmp_path / "mov.csv"
    p.write_bytes(
        "Fecha;Concepto;Importe\n01/02/2024;Compra camión, ñ;-1.234,50\n"
        "02/02/2024;Nómina;1.500,00\n".encode("cp1252")
    )
    g = read_grid(p)
    assert g.rows[0] == ["Fecha", "Concepto", "Importe"]
    assert g.rows[1] == ["01/02/2024", "Compra camión, ñ", "-1.234,50"]
    assert len(g.rows) == 3


def test_csv_comma_and_tab(tmp_path):
    a = tmp_path / "a.txt"
    a.write_text("a,b,c\n1,2,3\n", encoding="utf-8-sig")
    assert read_grid(a).rows == [["a", "b", "c"], ["1", "2", "3"]]
    b = tmp_path / "b.txt"
    b.write_text("a\tb\n1,5\t2\n", encoding="utf-8")
    assert read_grid(b).rows == [["a", "b"], ["1,5", "2"]]


def test_xls_that_is_html(tmp_path):
    p = tmp_path / "mov.xls"
    p.write_text(
        "<html><body><table><tr><td>pequeña</td></tr></table>"
        "<table><tr><th>Fecha</th><th>Importe</th></tr>"
        "<tr><td>01/02/2024</td><td>-12,30&nbsp;&euro;</td></tr>"
        "<tr><td>02/02/2024</td><td>5,00</td></tr></table></body></html>",
        encoding="cp1252",
        errors="replace",
    )
    assert detect_kind(p) == "html"
    g = read_grid(p)
    assert g.rows == [
        ["Fecha", "Importe"],
        ["01/02/2024", "-12,30 €"],
        ["02/02/2024", "5,00"],
    ]
    assert parse_amount(g.rows[1][1]) == -1230


def _fixtures():
    return sorted(p for p in FIXTURES.glob("*") if p.is_file()) if FIXTURES.is_dir() else []


@pytest.mark.parametrize("path", _fixtures(), ids=lambda p: p.name)
def test_real_bank_files_are_readable(path):
    g = read_grid(path)
    assert g.rows


@pytest.mark.parametrize("sep", [";", ",", "\t"])
def test_grid_from_text_keeps_empty_middle_column(sep):
    dec = "." if sep == "," else ","
    lines = [
        ["01/02/2024", f"10{dec}5", "", "100"],
        ["", "", "", ""],
        ["02/02/2024", "3", "", "97"],
    ]
    text = "\ufeff" + "\n".join(sep.join(r) for r in lines) + "\n\n"
    g = grid_from_text(text)
    assert len(g.rows) == 2
    assert g.rows[0] == ["01/02/2024", f"10{dec}5", None, "100"]
    assert all(len(r) == 4 for r in g.rows)
    assert len(grid_from_text(text, keep_empty_columns=False).rows[0]) == 3
