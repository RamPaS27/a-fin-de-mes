import sqlite3

import pytest

from afm.db import backup, paths, services, taxonomy
from afm.db.connection import connect
from afm.db.migrations import APPLICATION_ID, LATEST_VERSION, MIGRATIONS
from afm.db.models import Category, NewTransaction, TransactionFilter
from afm.db.transactions import (
    accept_ai_categories,
    count_pending_review,
    count_transactions,
    get_transaction,
    insert_transaction,
    insert_transactions,
    list_transactions,
    set_ai_categories,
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
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("INSERT INTO accounts (id, name) VALUES (1, 'Cuenta')")
    c.execute("INSERT INTO imports (id, account_id, filename, file_sha256) VALUES (1, 1, 'a', 'x')")
    c.execute("INSERT INTO transactions (id, account_id, import_id, op_date, amount_cents, "
              "original_concept, raw_json, dedupe_key) VALUES (1, 1, 1, '2026-01-01', -100, "
              "'X', '{}', 'k')")
    c.execute("INSERT INTO tags (id, name) VALUES (1, 'viaje')")
    c.execute("INSERT INTO transaction_tags (transaction_id, tag_id) VALUES (1, 1)")
    c.commit()
    c.close()
    target = tmp_path / "t" / "afm.sqlite"
    backup.import_database(old, target)  # migra con una conexión sin foreign_keys
    c2 = connect(target)
    assert c2.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION == 5
    assert [t.name for t in get_transaction(c2, 1).tags] == ["viaje"]
    assert c2.execute("PRAGMA foreign_key_check").fetchall() == []
    c2.close()


def _v3_database(path):
    """BD en versión 3 con un movimiento categorizado por regla, notas y etiquetas."""
    c = sqlite3.connect(path, isolation_level=None)
    c.execute("PRAGMA foreign_keys = ON")
    c.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    for i in range(3):
        c.executescript(f"BEGIN;{MIGRATIONS[i]}PRAGMA user_version = {i + 1};COMMIT;")
    c.executescript("""
        INSERT INTO accounts (id, name) VALUES (1, 'Cuenta');
        INSERT INTO imports (id, account_id, filename, file_sha256) VALUES (1, 1, 'a.csv', 'x');
        INSERT INTO imports (id, account_id, filename, file_sha256) VALUES (2, 1, 'b.csv', 'y');
        INSERT INTO rules (id, name, conditions_json, actions_json) VALUES (1, 'Súper', '[]', '[]');
        INSERT INTO tags (id, name) VALUES (1, 'viaje'), (2, 'fijo');
        INSERT INTO transactions (id, account_id, import_id, op_date, amount_cents,
            original_concept, raw_json, dedupe_key, category_id, category_source,
            category_rule_id, notes, notes_source, notes_rule_id)
            VALUES (1, 1, 1, '2026-01-05', -1250, 'MERCADONA', '{}', 'k1', 2, 'rule', 1,
                    'de regla', 'rule', 1);
        INSERT INTO transactions (id, account_id, import_id, op_date, amount_cents,
            original_concept, raw_json, dedupe_key, notes, notes_source)
            VALUES (2, 1, 1, '2026-01-06', -500, 'CINE', '{}', 'k2', 'mía', 'manual');
        INSERT INTO transactions (id, account_id, import_id, op_date, amount_cents,
            original_concept, raw_json, dedupe_key)
            VALUES (3, 1, 2, '2026-01-07', 150000, 'NÓMINA', '{}', 'k3');
        INSERT INTO transaction_tags (transaction_id, tag_id, source) VALUES
            (1, 1, 'manual'), (1, 2, 'rule'), (2, 1, 'manual'), (3, 2, 'manual');
    """)
    c.close()


def test_migration_v3_to_v4_keeps_rows_tags_and_cascades(tmp_path):
    db = tmp_path / "afm.sqlite"
    _v3_database(db)
    c = connect(db)
    try:
        assert c.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION
        assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 3
        assert c.execute("SELECT COUNT(*) FROM transaction_tags").fetchone()[0] == 4
        t1, t2 = get_transaction(c, 1), get_transaction(c, 2)
        assert (t1.category_id, t1.category_source, t1.category_rule_id) == (2, "rule", 1)
        assert (t1.notes, t1.notes_source, t1.notes_rule_id) == ("de regla", "rule", 1)
        assert [(g.name, g.source) for g in t1.tags] == [("fijo", "rule"), ("viaje", "manual")]
        assert (t2.notes, t2.notes_source, t2.display_concept) == ("mía", "manual", "CINE")
        names = {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE tbl_name = 'transactions' AND type = 'index'")}
        assert {"idx_transactions_op_date", "idx_transactions_category_id",
                "idx_transactions_import_id"} <= names
        assert c.execute("SELECT name FROM sqlite_master WHERE name = 'transactions_new'"
                         ).fetchone() is None
        # el CHECK admite 'ai' y sigue rechazando valores desconocidos
        c.execute("UPDATE transactions SET category_source = 'ai' WHERE id = 3")
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE transactions SET category_source = 'otro' WHERE id = 3")
        with pytest.raises(sqlite3.IntegrityError):  # UNIQUE (account_id, dedupe_key)
            c.execute("INSERT INTO transactions (account_id, import_id, op_date, amount_cents, "
                      "original_concept, raw_json, dedupe_key) "
                      "VALUES (1, 1, '2026-01-01', 1, 'x', '{}', 'k1')")
        # las claves foráneas siguen vivas: borrar un lote borra sus movimientos y etiquetas
        services.delete_import(c, 1)
        assert [r[0] for r in c.execute("SELECT id FROM transactions")] == [3]
        assert [tuple(r) for r in c.execute(
            "SELECT transaction_id, tag_id FROM transaction_tags")] == [(3, 2)]
        services.delete_rule(c, 1)  # ON DELETE SET NULL sobre la tabla rehecha
        services.delete_import(c, 2)
        assert c.execute("SELECT COUNT(*) FROM transaction_tags").fetchone()[0] == 0
    finally:
        c.close()


def test_migrate_restores_foreign_keys_off(tmp_path):
    db = tmp_path / "afm.sqlite"
    _v3_database(db)
    c = connect(db, run_migrations=False)
    c.execute("PRAGMA foreign_keys = OFF")
    from afm.db.migrations import migrate
    assert migrate(c) == LATEST_VERSION
    assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 0
    c.close()


def test_migrate_rolls_back_on_broken_foreign_keys(tmp_path):
    db = tmp_path / "afm.sqlite"
    _v3_database(db)
    c = sqlite3.connect(db, isolation_level=None)
    c.execute("PRAGMA foreign_keys = OFF")
    c.execute("INSERT INTO transaction_tags (transaction_id, tag_id) VALUES (99, 1)")  # huérfana
    c.execute("PRAGMA foreign_keys = ON")
    from afm.db.migrations import migrate
    with pytest.raises(RuntimeError):
        migrate(c)
    assert not c.in_transaction
    assert c.execute("PRAGMA user_version").fetchone()[0] == 3
    assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 3
    c.close()


def test_ai_categories(conn):
    acc, imp = _setup(conn)
    ids = [insert_transaction(conn, _tx(acc, imp, str(i))) for i in range(4)]
    ocio = services.get_category_by_name(conn, "Ocio").id
    super_ = services.get_category_by_name(conn, "Supermercado").id
    update_transaction(conn, ids[1], category_id=super_)  # el usuario se adelantó
    conn.execute("UPDATE transactions SET category_id = ?, category_source = 'rule' "
                 "WHERE id = ?", (super_, ids[2]))  # una regla se adelantó
    assert set_ai_categories(conn, {i: ocio for i in ids[:3]}) == 1
    got = {t.id: t for t in list_transactions(conn)}
    assert [(got[i].category_id, got[i].category_source) for i in ids] == [
        (ocio, "ai"), (super_, "manual"), (super_, "rule"), (None, "none")]
    assert got[ids[0]].category_rule_id is None
    assert set_ai_categories(conn, {ids[0]: super_}) == 0  # tampoco pisa lo de la IA
    assert set_ai_categories(conn, {}) == 0

    assert count_pending_review(conn) == 1
    assert {t.id for t in list_transactions(conn, TransactionFilter(pending_review=True))} == {
        ids[0]}
    assert count_transactions(conn, TransactionFilter(pending_review=True,
                                                      category_id=ocio)) == 1
    assert count_transactions(conn, TransactionFilter(pending_review=True,
                                                      uncategorized=True)) == 0

    set_ai_categories(conn, {ids[3]: ocio})
    assert accept_ai_categories(conn, [ids[0], ids[0], ids[1]]) == 1  # ids[1] no era de la IA
    assert (get_transaction(conn, ids[0]).category_id,
            get_transaction(conn, ids[0]).category_source) == (ocio, "manual")
    assert count_pending_review(conn) == 1
    # cambiar a mano la categoría propuesta también la deja como manual
    update_transaction(conn, ids[3], category_id=super_)
    tx = get_transaction(conn, ids[3])
    assert (tx.category_id, tx.category_source) == (super_, "manual")
    assert count_pending_review(conn) == 0


def test_paths_portable(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "_project_root", lambda: tmp_path)
    monkeypatch.setattr(paths, "_app_dir", lambda: tmp_path)
    assert paths.data_dir() != tmp_path / "datos"
    (tmp_path / paths.PORTABLE_MARKER).write_text("")
    assert paths.data_dir() == tmp_path / "datos"
    assert paths.db_path() == tmp_path / "datos" / "afm.sqlite"
    assert paths.backups_dir() == tmp_path / "datos" / "backups"


# ------------------------------------------------------------ subcategorías
def _tree(conn):
    """A (principal) con hijas A1 y A2; B principal; C principal."""
    a = services.create_category(conn, "A_")
    a1 = services.create_category(conn, "A1_", parent_id=a.id)
    a2 = services.create_category(conn, "A2_", parent_id=a.id)
    b = services.create_category(conn, "B_")
    c = services.create_category(conn, "C_")
    return a, a1, a2, b, c


def test_max_two_levels_on_create_and_update(conn):
    a, a1, _a2, b, _c = _tree(conn)
    with pytest.raises(ValueError, match="dos niveles"):
        services.create_category(conn, "X_", parent_id=a1.id)
    a1b = services.get_category(conn, a1.id)
    assert a1b is not None
    a1b.parent_id = a1.id
    with pytest.raises(ValueError):
        services.update_category(conn, a1b)
    with pytest.raises(ValueError, match="dos niveles"):
        services.create_category(conn, "Y_", parent_id=a1.id)
    # B colgando de A1 (que ya tiene padre): tercer nivel
    bb = services.get_category(conn, b.id)
    bb.parent_id = a1.id
    with pytest.raises(ValueError, match="dos niveles"):
        services.update_category(conn, bb)
    # A tiene hijas: no puede colgar de B
    aa = services.get_category(conn, a.id)
    aa.parent_id = b.id
    with pytest.raises(ValueError, match="subcategorías"):
        services.update_category(conn, aa)
    with pytest.raises(ValueError):
        taxonomy.check_parent(conn, a.id, b.id)
    taxonomy.check_parent(conn, b.id, a.id)  # válido


def test_migration_flattens_three_levels(tmp_path):
    path = tmp_path / "v4.sqlite"
    c = sqlite3.connect(path, isolation_level=None)
    c.execute("PRAGMA foreign_keys = ON")
    c.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    for i in range(4):
        c.executescript(f"BEGIN;{MIGRATIONS[i]}PRAGMA user_version = {i + 1};COMMIT;")
    c.executescript("""
        INSERT INTO accounts (id, name) VALUES (1, 'Cuenta');
        INSERT INTO imports (id, account_id, filename, file_sha256) VALUES (1, 1, 'a', 'x');
        INSERT INTO categories (id, name, parent_id) VALUES
            (101, 'N1', NULL), (102, 'N2', 101), (103, 'N3', 102), (104, 'N4', 103),
            (105, 'N2b', 101);
        INSERT INTO transactions (id, account_id, import_id, op_date, amount_cents,
            original_concept, raw_json, dedupe_key, category_id) VALUES
            (1, 1, 1, '2026-01-01', -1, 'a', '{}', 'k1', 103),
            (2, 1, 1, '2026-01-01', -1, 'a', '{}', 'k2', 104);
    """)
    c.close()
    c2 = connect(path)
    parents = {r[0]: r[1] for r in c2.execute("SELECT id, parent_id FROM categories WHERE id > 100")}
    assert parents == {101: None, 102: 101, 103: 101, 104: 101, 105: 101}
    assert count_transactions(c2) == 2
    assert [r[0] for r in c2.execute("SELECT category_id FROM transactions ORDER BY id")] == [103, 104]
    c2.close()


def test_taxonomy_pure_helpers(conn):
    a, a1, a2, b, c = _tree(conn)
    cats = services.list_categories(conn)
    assert taxonomy.family_ids(cats, a.id) == {a.id, a1.id, a2.id}
    assert taxonomy.family_ids(cats, a1.id) == {a1.id}
    by_id = {x.id: x for x in cats}
    assert taxonomy.category_label(by_id[a1.id], by_id) == "A_ › A1_"
    assert taxonomy.category_label(by_id[a.id], by_id) == "A_"
    orphan = Category(9999, "AA_huérfana", "#000000", 8888, "sin_clasificar", False)
    out = taxonomy.ordered_categories([by_id[a2.id], by_id[c.id], by_id[a1.id], by_id[b.id],
                                       by_id[a.id], orphan])
    assert [x.name for x in out] == ["A_", "A1_", "A2_", "AA_huérfana", "B_", "C_"]


def test_filter_includes_children_unless_exact(conn):
    a, a1, a2, b, _c = _tree(conn)
    acc, imp = _setup(conn)
    for i, cat in enumerate((a, a1, a2, b)):
        tid = insert_transaction(conn, _tx(acc, imp, f"s{i}"))
        update_transaction(conn, tid, category_id=cat.id)
    assert count_transactions(conn, TransactionFilter(category_id=a.id)) == 3
    assert count_transactions(conn, TransactionFilter(category_id=a.id, exact_category=True)) == 1
    assert count_transactions(conn, TransactionFilter(category_id=a1.id)) == 1


def test_merge_and_delete_keep_two_levels(conn):
    a, a1, a2, _b, _c = _tree(conn)
    taxonomy.delete_category(conn, a.id)  # sin uso: las hijas suben
    assert services.get_category(conn, a1.id).parent_id is None
    assert services.get_category(conn, a2.id).parent_id is None
    # fusionar principal con hijas en una subcategoría
    p = services.create_category(conn, "P_")
    p1 = services.create_category(conn, "P1_", parent_id=p.id)
    q = services.create_category(conn, "Q_")
    q1 = services.create_category(conn, "Q1_", parent_id=q.id)
    taxonomy.merge_categories(conn, p.id, q1.id)
    assert services.get_category(conn, p1.id).parent_id is None
    assert services.get_category(conn, q1.id).parent_id == q.id
    # fusionar una principal en su propia hija
    taxonomy.merge_categories(conn, q.id, q1.id)
    assert services.get_category(conn, q1.id).parent_id is None
    for cat in services.list_categories(conn, include_archived=True):
        parent = services.get_category(conn, cat.parent_id) if cat.parent_id else None
        assert parent is None or parent.parent_id is None
