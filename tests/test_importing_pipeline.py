import pytest

from afm.db import services
from afm.db.connection import connect
from afm.importing.mapping import MappingProposal
from afm.importing.pipeline import (
    commit_import,
    list_imports,
    preview_import,
    undo_import,
)

HEADER = "Fecha;Concepto;Importe;Saldo\n"


def write(tmp_path, name, lines):
    p = tmp_path / name
    p.write_text(HEADER + "\n".join(lines) + "\n", encoding="utf-8")
    return p


MAPPING = MappingProposal(
    header_row=0,
    columns={"op_date": 0, "concept": [1], "amount": 2, "balance": 3},
    date_format="%d/%m/%Y",
)

ROWS = [
    "01/10/2024;Nómina;1.850,00;2.850,00",
    "02/10/2024;Recibo luz;-64,30;2.785,70",
    "03/10/2024;Supermercado;-42,15;2.743,55",
    "04/10/2024;Cajero;-60,00;2.683,55",
]


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "afm.sqlite")
    yield c
    c.close()


@pytest.fixture
def account(conn):
    return services.create_account(conn, "Cuenta").id


def count(conn):
    return conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]


def do_import(conn, account, path):
    prev = preview_import(path, account, MAPPING, conn=conn)
    return prev, commit_import(prev, path.name, None, conn=conn)


def test_new_import(conn, account, tmp_path):
    p = write(tmp_path, "a.csv", ROWS)
    prev = preview_import(p, account, MAPPING, conn=conn)
    assert (prev.rows_total, prev.rows_new, prev.rows_duplicate, prev.rows_invalid) == (4, 4, 0, 0)
    assert not prev.file_already_imported
    iid = commit_import(prev, "a.csv", None, conn=conn)
    assert count(conn) == 4
    rec = list_imports(conn=conn)[0]
    assert rec.id == iid and rec.rows_new == 4 and rec.file_sha256 == prev.file_sha256
    row = conn.execute("SELECT * FROM transactions ORDER BY op_date LIMIT 1").fetchone()
    assert row["amount_cents"] == 185000 and row["balance_cents"] == 285000
    assert row["original_concept"] == "Nómina" and "Nómina" in row["raw_json"]


def test_reimport_same_file_adds_nothing(conn, account, tmp_path):
    p = write(tmp_path, "a.csv", ROWS)
    do_import(conn, account, p)
    prev = preview_import(p, account, MAPPING, conn=conn)
    assert prev.rows_new == 0 and prev.rows_duplicate == 4
    assert prev.file_already_imported
    commit_import(prev, "a.csv", None, conn=conn)
    assert count(conn) == 4
    assert list_imports(conn=conn)[0].rows_new == 0


def test_overlapping_file_only_new_rows(conn, account, tmp_path):
    do_import(conn, account, write(tmp_path, "a.csv", ROWS[:3]))
    prev, _ = do_import(conn, account, write(tmp_path, "b.csv", ROWS[1:]))
    assert prev.rows_duplicate == 2 and prev.rows_new == 1
    assert not prev.file_already_imported
    assert count(conn) == 4


def test_identical_rows_inside_file_are_kept(conn, account, tmp_path):
    cafe = "05/10/2024;Café;-1,50;100,00"
    p = write(tmp_path, "a.csv", [cafe, cafe])
    prev, _ = do_import(conn, account, p)
    assert prev.rows_new == 2
    assert prev.rows[0].dedupe_key.endswith("#0") and prev.rows[1].dedupe_key.endswith("#1")
    assert count(conn) == 2
    # reimportar sigue sin duplicar y un archivo solapado con un solo café no añade nada
    again = preview_import(write(tmp_path, "b.csv", [cafe]), account, MAPPING, conn=conn)
    assert again.rows_new == 0


def test_invalid_rows_are_flagged_and_skipped(conn, account, tmp_path):
    p = write(tmp_path, "a.csv", [ROWS[0], "02/10/2024;Raro;abc;1,00", ROWS[2]])
    prev, _ = do_import(conn, account, p)
    assert prev.rows_invalid == 1 and prev.rows_new == 2
    assert count(conn) == 2


def test_undo_deletes_batch_and_transactions(conn, account, tmp_path):
    do_import(conn, account, write(tmp_path, "a.csv", ROWS[:2]))
    _, iid = do_import(conn, account, write(tmp_path, "b.csv", ROWS[1:]))
    assert count(conn) == 4
    undo_import(iid, conn=conn)
    assert count(conn) == 2
    assert [i.filename for i in list_imports(conn=conn)] == ["a.csv"]
    # tras deshacer, las filas vuelven a ser nuevas
    assert preview_import(write(tmp_path, "c.csv", ROWS), account, MAPPING, conn=conn).rows_new == 2
