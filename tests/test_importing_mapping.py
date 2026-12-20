import json
from datetime import date, datetime, timedelta

import pytest

from afm.db.connection import connect
from afm.importing.mapping import (
    MappingProposal,
    apply_mapping,
    header_signature,
    match_profile,
    propose_mapping,
)
from afm.importing.profiles import (
    auto_select_profile,
    list_profiles,
    load_profile,
    save_profile,
)
from afm.importing.readers import Grid

# (concepto, más datos, importe en céntimos): movimientos en orden cronológico.
MOVES = [
    ("Nómina octubre", "Empresa SL", 185000),
    ("Recibo luz", "Iberdrola", -6430),
    ("Compra supermercado", "Mercadona", -4215),
    ("Transferencia Ana", "Alquiler", -55000),
    ("Bizum cena", "Pedro", 1250),
    ("Cajero automático", "Retirada", -6000),
    ("Devolución Amazon", "Pedido 123", 2999),
    ("Seguro coche", "Mapfre", -31875),
]
START = date(2024, 10, 1)


def money(cents: int) -> str:
    """Formato español: 1.234,56 (con signo)."""
    s = f"{abs(cents) / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("-" if cents < 0 else "") + s


def timeline(opening=100000):
    """[(fecha, valor, concepto, más datos, importe, saldo)] ascendente."""
    out, bal = [], opening
    for i, (c, extra, amt) in enumerate(MOVES):
        bal += amt
        d = START + timedelta(days=i * 3)
        out.append((d, d + timedelta(days=1), c, extra, amt, bal))
    return out


def fmt_d(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def single_layout(descending=False, sign=1):
    rows = [["Fecha", "Fecha valor", "Concepto", "Más datos", "Importe", "Saldo", "Divisa"]]
    data = timeline()
    if descending:
        data = data[::-1]
    for d, v, c, extra, amt, bal in data:
        rows.append([fmt_d(d), fmt_d(v), c, extra, money(sign * amt), money(bal), "EUR"])
    return Grid(rows)


def debit_credit_layout():
    rows = [["F. Operación", "Concepto", "Cargo", "Abono", "Saldo"]]
    rows[0][0] = "Fecha operación"
    for d, _v, c, _e, amt, bal in timeline():
        rows.append([fmt_d(d), c, money(-amt) if amt < 0 else None,
                     money(amt) if amt > 0 else None, money(bal)])
    return Grid(rows)


def headerless_layout():
    return Grid([[fmt_d(d), c, money(amt), money(bal)] for d, _v, c, _e, amt, bal in timeline()])


def titled_layout():
    rows = [
        ["Extracto de movimientos"],
        ["Titular: Juan Pérez García"],
        ["IBAN: ES12 3456 7890 1234 5678 9012"],
        ["Periodo: 01/10/2024 - 31/10/2024"],
        ["Moneda: EUR"],
        ["Generado el 01/11/2024"],
        ["Las operaciones se ordenan por fecha"],
        ["Fecha", "Descripción", "Importe", "Saldo"],
    ]
    for d, _v, c, _e, amt, bal in timeline():
        rows.append([fmt_d(d), c, money(amt), money(bal)])
    rows.append(["Total movimientos", None, money(sum(m[2] for m in MOVES)), None])
    rows.append(["Banco de ejemplo - Atención al cliente 900 000 000"])
    return Grid(rows)


# ----------------------------------------------------- disposición 1: importe con signo
def test_single_signed_amount_with_extra_concept_column():
    p = propose_mapping(single_layout())
    assert p.header_row == 0
    assert p.columns["op_date"] == 0
    assert p.columns["value_date"] == 1
    assert p.columns["concept"] == [2, 3]
    assert p.columns["amount"] == 4
    assert p.columns["balance"] == 5
    assert p.columns["currency"] == 6
    assert p.amount_mode == "single"
    assert (p.date_format, p.decimal_sep, p.thousands_sep) == ("%d/%m/%Y", ",", ".")
    assert p.invert_sign is False
    assert p.date_order == "asc"
    assert p.overall_confidence() >= 0.9 and not p.warnings
    assert all(0 <= v <= 1 for v in p.confidence.values())


def test_balance_confirms_descending_order():
    p = propose_mapping(single_layout(descending=True))
    assert p.date_order == "desc"
    assert p.invert_sign is False
    assert p.confidence["balance"] > 0.9


def test_balance_detects_inverted_sign():
    p = propose_mapping(single_layout(sign=-1))
    assert p.invert_sign is True
    assert p.warnings  # avisa de que ha invertido el signo
    rows = apply_mapping(single_layout(sign=-1), p)
    assert [r.amount_cents for r in rows] == [m[2] for m in MOVES]


def test_apply_single_amount():
    grid = single_layout()
    rows = apply_mapping(grid, propose_mapping(grid))
    assert len(rows) == len(MOVES)
    assert all(r.ok for r in rows)
    first = rows[0]
    assert first.op_date == "2024-10-01"
    assert first.value_date == "2024-10-02"
    assert first.amount_cents == 185000
    assert first.balance_cents == 285000
    assert first.original_concept == "Nómina octubre Empresa SL"
    assert first.raw["Concepto"] == "Nómina octubre"
    assert first.raw["Saldo"] == "2.850,00"
    assert list(first.raw) == ["Fecha", "Fecha valor", "Concepto", "Más datos", "Importe",
                               "Saldo", "Divisa"]
    json.dumps(first.raw)
    assert [r.amount_cents for r in rows] == [m[2] for m in MOVES]
    assert all(isinstance(r.amount_cents, int) for r in rows)


# ------------------------------------------------- disposición 2: Cargo y Abono separados
def test_debit_credit_columns():
    grid = debit_credit_layout()
    p = propose_mapping(grid)
    assert p.header_row == 0
    assert p.amount_mode == "debit_credit"
    assert p.columns["op_date"] == 0
    assert p.columns["concept"] == [1]
    assert p.columns["debit"] == 2
    assert p.columns["credit"] == 3
    assert p.columns["balance"] == 4
    assert "amount" not in p.columns
    assert p.overall_confidence() >= 0.9
    rows = apply_mapping(grid, p)
    assert [r.amount_cents for r in rows] == [m[2] for m in MOVES]
    assert rows[1].balance_cents == timeline()[1][5]


def test_debit_credit_with_negative_debits():
    grid = debit_credit_layout()
    for r in grid.rows[1:]:
        if r[2]:
            r[2] = "-" + r[2]
    rows = apply_mapping(grid, propose_mapping(grid))
    assert [r.amount_cents for r in rows] == [m[2] for m in MOVES]


# ------------------------------------------------------------ disposición 3: sin cabecera
def test_headerless_uses_content_and_balance():
    grid = headerless_layout()
    p = propose_mapping(grid)
    assert p.header_row is None
    assert p.columns["op_date"] == 0
    assert p.columns["concept"] == [1]
    assert p.columns["amount"] == 2
    assert p.columns["balance"] == 3
    assert p.date_order == "asc"
    assert p.confidence["amount"] >= 0.9  # confirmado con el saldo
    assert not p.is_low_confidence
    rows = apply_mapping(grid, p)
    assert len(rows) == len(MOVES)
    assert rows[0].raw["A"] == "01/10/2024"  # sin cabecera: letras de columna
    assert [r.amount_cents for r in rows] == [m[2] for m in MOVES]


def test_headerless_debit_credit_found_via_balance():
    grid = Grid([[r[0], r[1], r[2], r[3], r[4]] for r in debit_credit_layout().rows[1:]])
    p = propose_mapping(grid)
    assert p.header_row is None
    assert p.amount_mode == "debit_credit"
    assert (p.columns["debit"], p.columns["credit"], p.columns["balance"]) == (2, 3, 4)


def test_unrecognised_header_names_still_found_above_data():
    grid = headerless_layout()
    grid.rows.insert(0, ["Dia", "Texto", "Cuantía", "Resto"])
    p = propose_mapping(grid)
    assert p.header_row == 0
    assert p.columns["amount"] == 2 and p.columns["balance"] == 3
    assert apply_mapping(grid, p)[0].raw["Texto"] == "Nómina octubre"


# ------------------------------------------- disposición 4: cabecera en la fila 8, título y pie
def test_header_in_row_8_with_title_and_footer():
    grid = titled_layout()
    p = propose_mapping(grid)
    assert p.header_row == 7
    assert p.columns["op_date"] == 0
    assert p.columns["concept"] == [1]
    assert p.columns["amount"] == 2
    assert p.columns["balance"] == 3
    assert any("2 filas finales" in w for w in p.warnings)
    rows = apply_mapping(grid, p)
    assert len(rows) == len(MOVES)
    assert all(r.ok for r in rows)
    assert rows[-1].original_concept == "Seguro coche"


def test_footer_rows_do_not_become_errors_but_middle_bad_rows_do():
    grid = titled_layout()
    p = propose_mapping(grid)
    grid.rows[10][0] = "32/13/2024"
    rows = apply_mapping(grid, p)
    assert len(rows) == len(MOVES)
    bad = [r for r in rows if not r.ok]
    assert len(bad) == 1 and bad[0].row_index == 10
    assert bad[0].op_date is None


# ------------------------------------------------------------- confianza baja y avisos
def test_low_confidence_adds_warning():
    # Sin cabecera, dos columnas numéricas sin relación de saldo: no se puede confirmar.
    rows = [[fmt_d(START + timedelta(days=i)), f"Operación {i}", money(1000 + 37 * i),
             money(5000 + 11 * (i % 3))] for i in range(8)]
    p = propose_mapping(Grid(rows))
    assert p.is_low_confidence
    assert p.overall_confidence() < 0.6
    assert p.warnings
    assert p.columns["op_date"] == 0


def test_no_amount_column_is_reported():
    rows = [[fmt_d(START + timedelta(days=i)), f"Operación número {i}"] for i in range(5)]
    p = propose_mapping(Grid(rows))
    assert p.overall_confidence() == 0
    assert p.warnings
    with pytest.raises(ValueError):
        apply_mapping(Grid(rows), p)


def test_empty_grid():
    p = propose_mapping(Grid([]))
    assert p.warnings and p.overall_confidence() == 0


def test_all_positive_amounts_warn_about_sign():
    rows = [["Fecha", "Concepto", "Importe"]]
    rows += [[fmt_d(START + timedelta(days=i)), f"Pago {i}", money(1000 + i)] for i in range(8)]
    p = propose_mapping(Grid(rows))
    assert p.columns["amount"] == 2
    assert any("positivos" in w for w in p.warnings)


def test_header_over_wrong_content_lowers_confidence():
    rows = [["Fecha", "Concepto", "Importe"]]
    rows += [[fmt_d(START + timedelta(days=i)), f"Pago {i}", "n/d"] for i in range(6)]
    p = propose_mapping(Grid(rows))
    assert p.confidence.get("amount", 0) < 0.6 and p.warnings


# ------------------------------------------------------------ celdas nativas y formatos
def test_native_cells_from_xlsx():
    rows = [["Fecha", "Concepto", "Importe", "Saldo"]]
    for d, _v, c, _e, amt, bal in timeline():
        rows.append([datetime(d.year, d.month, d.day), c, amt / 100, bal / 100])
    grid = Grid(rows)
    p = propose_mapping(grid)
    assert p.columns["balance"] == 3 and p.confidence["amount"] > 0.9
    parsed = apply_mapping(grid, p)
    assert [r.amount_cents for r in parsed] == [m[2] for m in MOVES]
    assert parsed[0].op_date == "2024-10-01"
    assert json.dumps(parsed[0].raw)  # datetime convertido a texto


def test_english_number_and_iso_dates():
    rows = [["Fecha", "Importe", "Concepto"]]
    for i in range(6):
        rows.append([(START + timedelta(days=i)).isoformat(), f"-{1234 + i}.50", f"Pago {i}"])
    grid = Grid(rows)
    p = propose_mapping(grid)
    assert (p.date_format, p.decimal_sep) == ("%Y-%m-%d", ".")
    parsed = apply_mapping(grid, p)
    assert parsed[0].amount_cents == -123450 and parsed[0].op_date == "2024-10-01"


def test_manual_mapping_can_be_corrected_and_applied():
    grid = headerless_layout()
    m = MappingProposal(header_row=None, columns={"op_date": 0, "concept": [1], "amount": 3},
                        invert_sign=True)
    rows = apply_mapping(grid, m)
    assert rows[0].amount_cents == -timeline()[0][5]
    assert rows[0].balance_cents is None
    with pytest.raises(ValueError):
        apply_mapping(grid, MappingProposal(columns={"concept": [1], "amount": 2}))


def test_wrong_date_column_gives_errors_not_silence():
    grid = headerless_layout()
    m = propose_mapping(grid)
    m.columns["op_date"] = 1  # el concepto
    rows = apply_mapping(grid, m)
    assert len(rows) == len(MOVES) and all(not r.ok for r in rows)


# ------------------------------------------------------------ firma y perfiles
def test_header_signature_normalises_names():
    a = Grid([["  FECHA ", "Descripción", "Importe (€)"]])
    b = Grid([["Fecha", "DESCRIPCION", "importe €"]])
    assert header_signature(a, 0) == header_signature(b, 0) == "fecha|descripcion|importe"
    assert header_signature(a, None).startswith("sin_cabecera")


class _P:
    def __init__(self, sig):
        self.header_signature = sig


def test_match_profile_regardless_of_header_row():
    p1, p2 = _P("fecha|concepto|cargo|abono|saldo"), _P(header_signature(titled_layout(), 7))
    assert match_profile(titled_layout(), [p1, p2]) is p2
    shifted = titled_layout()
    shifted.rows.insert(0, ["Otro título"])
    assert match_profile(shifted, [p1, p2]) is p2
    assert match_profile(debit_credit_layout(), [p2]) is None
    assert match_profile(titled_layout(), [_P(None)]) is None


def test_headerless_profile_matches_only_headerless_files_with_same_width():
    p = _P("sin_cabecera:4")
    assert match_profile(headerless_layout(), [p]) is p
    assert match_profile(single_layout(), [p]) is None


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "afm.sqlite")
    yield c
    c.close()


def test_profile_service_roundtrip_and_autoselect(conn):
    grid = titled_layout()
    proposal = propose_mapping(grid)
    proposal.columns["concept"] = [1]
    saved = save_profile(conn, "Banco Ejemplo", proposal, grid, file_kind="xlsx")
    assert saved.header_row == 7
    assert saved.mapping["columns"]["amount"] == 2
    assert saved.header_signature == "fecha|descripcion|importe|saldo"

    # Archivo del mes siguiente, con un título distinto: se selecciona solo.
    other = titled_layout()
    other.rows[0] = ["Extracto de noviembre"]
    other.rows.insert(1, ["Línea nueva"])
    found = auto_select_profile(conn, other)
    assert found is not None
    profile, mapping = found
    assert profile.name == "Banco Ejemplo"
    assert mapping.header_row == 8  # localizada donde está hoy
    assert [r.amount_cents for r in apply_mapping(other, mapping)] == [m[2] for m in MOVES]
    assert auto_select_profile(conn, debit_credit_layout()) is None

    loaded = load_profile(conn, saved.id)
    assert loaded is not None and loaded[1].columns == proposal.columns


def test_save_profile_updates_same_name_and_stores_no_header(conn):
    grid = headerless_layout()
    m = propose_mapping(grid)
    first = save_profile(conn, "Mi banco", m, grid)
    assert first.header_row == -1
    m.invert_sign = True
    again = save_profile(conn, "  Mi banco ", m, grid)
    assert again.id == first.id and again.invert_sign is True
    assert len(list_profiles(conn)) == 1
    _, back = load_profile(conn, first.id)
    assert back.header_row is None and back.invert_sign is True
    with pytest.raises(ValueError):
        save_profile(conn, "  ", m, grid)


def test_save_profile_stores_headers_and_old_profile_loads(conn):
    from afm.importing.profiles import (
        header_names,
        mapping_from_profile,
        mapping_to_json,
        profile_headers,
    )

    grid = titled_layout()
    proposal = propose_mapping(grid)
    saved = save_profile(conn, "Con nombres", proposal, grid)
    assert saved.mapping["version"] == 1
    assert profile_headers(saved) == header_names(grid, proposal.header_row)
    assert profile_headers(saved)[:3] == ["Fecha", "Descripción", "Importe"]
    assert header_names(grid, None) is None

    saved.mapping = mapping_to_json(proposal)  # perfil antiguo, sin "headers"
    assert "headers" not in saved.mapping and profile_headers(saved) == []
    saved.mapping["otra"] = 1
    assert mapping_from_profile(saved).columns == proposal.columns
