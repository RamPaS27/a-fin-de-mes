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


# ---------------------------------------------------------------- duplicados forzados
def keys(conn):
    return [r[0] for r in conn.execute("SELECT dedupe_key FROM transactions ORDER BY id")]


def test_force_duplicate_flow(conn, account, tmp_path):
    from afm.rules import engine
    engine.create_rule(
        "luz", conditions=[{"field": "original_concept", "op": "contains", "value": "luz"}],
        actions=[{"type": "set_concept", "value": "Electricidad"}], conn=conn)
    p = write(tmp_path, "a.csv", ROWS)
    _, first_id = do_import(conn, account, p)

    prev = preview_import(p, account, MAPPING, conn=conn)
    assert prev.rows_duplicate == 4 and prev.rows_new == 0
    assert len(prev.duplicate_rows) == 4 and prev.rows_forced == 0
    assert set(prev.existing) == {r.dedupe_key for r in prev.rows}
    m = prev.existing[prev.rows[1].dedupe_key]
    assert m.filename == "a.csv" and m.import_id == first_id and m.amount_cents == -6430

    prev.rows[1].force = True
    assert (prev.rows_forced, prev.rows_to_import) == (1, 1)
    second_id = commit_import(prev, "a.csv", None, conn=conn)
    assert count(conn) == 5
    forced = conn.execute(
        "SELECT dedupe_key, concept, import_id FROM transactions WHERE import_id = ?",
        (second_id,)).fetchall()
    assert len(forced) == 1
    assert forced[0][0] == prev.rows[1].dedupe_key.split("#")[0] + "#1"
    assert forced[0][1] == "Electricidad"
    rec = {i.id: i for i in list_imports(account, conn=conn)}[second_id]
    assert (rec.rows_total, rec.rows_new, rec.rows_duplicate) == (4, 1, 3)

    # tercera importación: todo vuelve a salir como duplicado
    again = preview_import(p, account, MAPPING, conn=conn)
    assert again.rows_duplicate == 4 and again.rows_new == 0


def test_force_two_identical_rows_in_file(conn, account, tmp_path):
    line = "05/10/2024;Café;-1,50;100,00"
    p = write(tmp_path, "b.csv", [line, line])
    do_import(conn, account, p)
    prev = preview_import(p, account, MAPPING, conn=conn)
    assert prev.rows_duplicate == 2
    for r in prev.rows:
        r.force = True
    commit_import(prev, "b.csv", None, conn=conn)
    ks = keys(conn)
    assert len(ks) == 4 and len(set(ks)) == 4
    assert sorted(k.split("#")[1] for k in ks) == ["0", "1", "2", "3"]
