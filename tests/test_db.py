import sqlite3

import pytest

from afm.db import backup, paths, services
from afm.db.connection import connect
from afm.db.migrations import APPLICATION_ID, LATEST_VERSION, MIGRATIONS
from afm.db.models import NewTransaction, TransactionFilter
from afm.db.transactions import (
    count_transactions,
    get_transaction,
    insert_transaction,
    insert_transactions,
    list_transactions,
    set_category_many,
    set_tags_many,
    set_transaction_tags,
    sum_amount_cents,
    transaction_totals,
    update_transaction,
)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "afm.sqlite")
    yield c
    c.close()


def _setup(conn):
    acc = services.create_account(conn, "Cuenta")
    imp = services.create_import(conn, account_id=acc.id, filename="a.csv", file_sha256="x")
    return acc, imp


def _tx(acc, imp, key, concept="COMPRA MERCADONA", date="2026-01-10", cents=-1250):
    return NewTransaction(acc.id, imp.id, date, cents, concept, "{}", key)


def test_migrations_and_pragmas(conn, tmp_path):
    assert conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION == len(MIGRATIONS)
    assert conn.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()
    c2 = connect(tmp_path / "afm.sqlite")  # idempotente
    assert c2.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION
    c2.close()


def test_seed_categories(conn):
    names = [c.name for c in services.list_categories(conn)]
    assert names[0] == "Nómina" and "Otros" in names and len(names) == 12
    assert all(c.color.startswith("#") and len(c.color) == 7 for c in services.list_categories(conn))


def test_view_display_concept_and_original_untouched(conn):
    acc, imp = _setup(conn)
    tid = insert_transaction(conn, _tx(acc, imp, "k1"))
    assert get_transaction(conn, tid).display_concept == "COMPRA MERCADONA"
    update_transaction(conn, tid, concept="Mercadona")
    tx = get_transaction(conn, tid)
    assert tx.display_concept == "Mercadona" and tx.original_concept == "COMPRA MERCADONA"
    assert tx.concept_source == "manual"
    update_transaction(conn, tid, concept=None)
    tx = get_transaction(conn, tid)
    assert tx.concept is None and tx.display_concept == "COMPRA MERCADONA"
    assert tx.concept_source == "original"


def test_dedupe_and_money_must_be_int(conn):
    acc, imp = _setup(conn)
    assert insert_transactions(conn, [_tx(acc, imp, "a"), _tx(acc, imp, "a"), _tx(acc, imp, "b")]) == (2, 1)
    with pytest.raises(TypeError):
        insert_transaction(conn, _tx(acc, imp, "c", cents=12.5))


def test_crud_categories_tags_rules_profiles(conn):
    cat = services.create_category(conn, "Mascotas", color="#aabbcc", nature="necesario")
    assert cat.color == "#AABBCC"
    cat.name = "Animales"
    services.update_category(conn, cat)
    assert services.get_category(conn, cat.id).name == "Animales"
    with pytest.raises(ValueError):
        services.create_category(conn, "X", color="rojo")
    with pytest.raises(sqlite3.IntegrityError):
        services.create_category(conn, "Animales")
    services.delete_category(conn, cat.id)
    assert services.get_category(conn, cat.id) is None

    tag = services.create_tag(conn, "viaje", color="#112233")
    tag.name = "vacaciones"
    services.update_tag(conn, tag)
    assert services.list_tags(conn)[0].name == "vacaciones"

    p = services.create_profile(conn, "Banco", mapping={"fecha": 0}, invert_sign=True)
    assert p.mapping == {"fecha": 0} and p.invert_sign is True
    p.decimal_sep = "."
    services.update_profile(conn, p)
    assert services.get_profile(conn, p.id).decimal_sep == "."
    acc = services.create_account(conn, "Nómina", bank_profile_id=p.id, iban="ES00")
    services.delete_profile(conn, p.id)
    assert services.get_account(conn, acc.id).bank_profile_id is None

    r = services.create_rule(conn, "Mercadona", conditions=[{"contains": "MERCADONA"}],
                             actions=[{"category": "Supermercado"}], priority=5)
    assert services.get_rule(conn, r.id).conditions == [{"contains": "MERCADONA"}]
    r.enabled = False
    services.update_rule(conn, r)
    assert services.list_rules(conn, only_enabled=True) == []

    services.set_setting(conn, "language", "en")
    services.set_setting(conn, "language", "es_ES")
    assert services.get_setting(conn, "language") == "es_ES"


def test_filters(conn):
    acc, imp = _setup(conn)
    acc2 = services.create_account(conn, "Otra")
    imp2 = services.create_import(conn, account_id=acc2.id, filename="b.csv", file_sha256="y")
    super_ = services.get_category_by_name(conn, "Supermercado")
    ocio = services.get_category_by_name(conn, "Ocio")
    t1 = insert_transaction(conn, _tx(acc, imp, "1", "COMPRA MERCADONA", "2026-01-05", -1000))
    t2 = insert_transaction(conn, _tx(acc, imp, "2", "Cine Yelmo", "2026-02-05", -800))
    t3 = insert_transaction(conn, _tx(acc2, imp2, "3", "Café ÁNGEL 100%", "2026-03-05", -300))
    update_transaction(conn, t1, category_id=super_.id, notes="semanal")
    update_transaction(conn, t2, category_id=ocio.id)
    tag = services.create_tag(conn, "viaje")
    set_transaction_tags(conn, t2, [tag.id, tag.id])

    def ids(**kw):
        return {t.id for t in list_transactions(conn, TransactionFilter(**kw))}

    assert ids() == {t1, t2, t3}
    assert ids(date_from="2026-02-01", date_to="2026-02-28") == {t2}
    assert ids(account_id=acc2.id) == {t3}
    assert ids(category_id=super_.id) == {t1}
    assert ids(uncategorized=True) == {t3}
    assert ids(tag_id=tag.id) == {t2}
    assert ids(text="mercadona") == {t1}
    assert ids(text="semanal") == {t1}
    assert ids(text="cafe angel") == {t3}
    assert ids(text="100%") == {t3}
    assert ids(text="%") == {t3}
    assert ids(category_id=ocio.id, account_id=acc.id, text="cine") == {t2}
    assert count_transactions(conn, TransactionFilter(account_id=acc.id)) == 2
    assert sum_amount_cents(conn, TransactionFilter(account_id=acc.id)) == -1800
    got = list_transactions(conn, limit=2)
    assert [t.id for t in got] == [t3, t2] and got[1].tags[0].name == "viaje"


def test_kind_filter_and_totals(conn):
    acc, imp = _setup(conn)
    insert_transaction(conn, _tx(acc, imp, "1", "Nómina", "2026-01-01", 150000))
    insert_transaction(conn, _tx(acc, imp, "2", "Luz", "2026-01-02", -6430))
    insert_transaction(conn, _tx(acc, imp, "3", "Súper", "2026-01-03", -4215))
    insert_transaction(conn, _tx(acc, imp, "4", "Cero", "2026-01-04", 0))

    def concepts(**kw):
        return {t.original_concept for t in list_transactions(conn, TransactionFilter(**kw))}

    assert concepts(kind="income") == {"Nómina"}
    assert concepts(kind="expense") == {"Luz", "Súper"}
    with pytest.raises(ValueError):
        concepts(kind="otro")
    t = transaction_totals(conn)
    assert (t.count, t.income_cents, t.expense_cents, t.balance_cents) == (4, 150000, -10645, 139355)
    t = transaction_totals(conn, TransactionFilter(date_from="2026-01-02", kind="expense"))
    assert (t.count, t.income_cents, t.expense_cents) == (2, 0, -10645)
    assert transaction_totals(conn, TransactionFilter(text="nada")).count == 0


def test_bulk_category_and_tags(conn):
    acc, imp = _setup(conn)
    ids = [insert_transaction(conn, _tx(acc, imp, str(i))) for i in range(3)]
    ocio = services.get_category_by_name(conn, "Ocio")
    a, b = services.create_tag(conn, "a"), services.create_tag(conn, "b")
    set_category_many(conn, ids[:2], ocio.id)
    got = {t.id: t for t in list_transactions(conn)}
    assert [(got[i].category_id, got[i].category_source) for i in ids] == [
        (ocio.id, "manual"), (ocio.id, "manual"), (None, "none")]
    set_tags_many(conn, ids[:2], [a.id])
    set_tags_many(conn, ids[:1], [b.id])  # añade
    assert [[g.name for g in get_transaction(conn, i).tags] for i in ids] == [["a", "b"], ["a"], []]
    set_tags_many(conn, ids, [b.id], replace=True)
    assert [[g.name for g in get_transaction(conn, i).tags] for i in ids] == [["b"]] * 3


def test_cascade_delete_import_and_category_set_null(conn):
    acc, imp = _setup(conn)
    cat = services.get_category_by_name(conn, "Ocio")
    t = insert_transaction(conn, _tx(acc, imp, "1"))
    update_transaction(conn, t, category_id=cat.id)
    services.delete_category(conn, cat.id)
    tx = get_transaction(conn, t)
    assert tx.category_id is None
    services.delete_import(conn, imp.id)
    assert get_transaction(conn, t) is None


def test_backup_retention(conn, tmp_path, monkeypatch):
    from datetime import datetime as real

    class FakeDT:
        n = 0

        @classmethod
        def now(cls):
            cls.n += 1
            return real(2026, 1, 1, 0, 0, cls.n)

    monkeypatch.setattr(backup, "datetime", FakeDT)
    bdir = tmp_path / "bk"
    for _ in range(13):
        backup.create_backup(tmp_path / "afm.sqlite", bdir)
    files = sorted(bdir.glob("afm-*.sqlite"))
    assert len(files) == 10 and files[-1].name == "afm-20260101-000013.sqlite"
    assert backup.create_backup(tmp_path / "nada.sqlite", bdir) is None


def test_export_import_roundtrip(conn, tmp_path):
    acc, imp = _setup(conn)
    insert_transaction(conn, _tx(acc, imp, "1"))
    dbfile = tmp_path / "afm.sqlite"
    out = tmp_path / "export" / "copia.sqlite"
    backup.export_database(out, dbfile)
    assert not out.with_name(out.name + "-wal").exists()

    conn.execute("DELETE FROM imports")  # estado distinto en la BD actual
    assert count_transactions(conn) == 0
    conn.close()
    bdir = tmp_path / "bk"
    pre = backup.import_database(out, dbfile, bdir)
    assert pre is not None and pre.exists()
    c = connect(dbfile)
    try:
        assert count_transactions(c) == 1
        assert list_transactions(c)[0].original_concept == "COMPRA MERCADONA"
        assert c.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID
    finally:
        c.close()


def test_import_rejects_invalid(conn, tmp_path):
    dbfile = tmp_path / "afm.sqlite"
    bdir = tmp_path / "bk"
    ajeno = tmp_path / "ajeno.sqlite"
    s = sqlite3.connect(ajeno)
    s.execute("CREATE TABLE x (a)")
    s.commit()
    s.close()
    basura = tmp_path / "basura.sqlite"
    basura.write_bytes(b"esto no es sqlite" * 100)
    futuro = tmp_path / "futuro.sqlite"
    f = sqlite3.connect(futuro)
    f.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    f.execute(f"PRAGMA user_version = {LATEST_VERSION + 1}")
    f.execute("CREATE TABLE x (a)")
    f.commit()
    f.close()
    for bad in (ajeno, basura, futuro, tmp_path / "noexiste.sqlite"):
        with pytest.raises(backup.BackupError) as e:
            backup.import_database(bad, dbfile, bdir)
        assert str(e.value)
    assert not bdir.exists()  # no se tocó nada
    assert count_transactions(conn) == 0


def test_import_older_version_gets_migrated(tmp_path):
    old = tmp_path / "old.sqlite"
    c = sqlite3.connect(old)
    c.executescript(f"PRAGMA application_id = {APPLICATION_ID};")
    c.executescript(f"BEGIN;{MIGRATIONS[0]}PRAGMA user_version = 1;COMMIT;")
    c.close()
    target = tmp_path / "t" / "afm.sqlite"
    backup.import_database(old, target)
    c2 = connect(target)
    assert c2.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION
    c2.close()


def test_paths_portable(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "_project_root", lambda: tmp_path)
    monkeypatch.setattr(paths, "_app_dir", lambda: tmp_path)
    assert paths.data_dir() != tmp_path / "datos"
    (tmp_path / paths.PORTABLE_MARKER).write_text("")
    assert paths.data_dir() == tmp_path / "datos"
    assert paths.db_path() == tmp_path / "datos" / "afm.sqlite"
    assert paths.backups_dir() == tmp_path / "datos" / "backups"
