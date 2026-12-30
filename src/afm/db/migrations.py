"""Migraciones por PRAGMA user_version: lista ordenada de pasos SQL.

MIGRATIONS[i] lleva de la versión i a la i+1. Nunca se edita un paso ya
publicado: se añade uno nuevo al final.
"""
from __future__ import annotations

import sqlite3

APPLICATION_ID = 0x41464D31  # «AFM1»

_V1 = """
CREATE TABLE bank_profiles (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL UNIQUE,
    file_kind        TEXT NOT NULL DEFAULT 'csv',
    sheet_name       TEXT,
    header_row       INTEGER NOT NULL DEFAULT 0,
    mapping_json     TEXT NOT NULL DEFAULT '{}',
    date_format      TEXT NOT NULL DEFAULT '%d/%m/%Y',
    decimal_sep      TEXT NOT NULL DEFAULT ',',
    thousands_sep    TEXT NOT NULL DEFAULT '.',
    amount_mode      TEXT NOT NULL DEFAULT 'single'
                     CHECK (amount_mode IN ('single', 'debit_credit')),
    invert_sign      INTEGER NOT NULL DEFAULT 0,
    header_signature TEXT,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

CREATE TABLE accounts (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    bank_profile_id INTEGER REFERENCES bank_profiles(id) ON DELETE SET NULL,
    iban            TEXT,
    currency        TEXT NOT NULL DEFAULT 'EUR',
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

CREATE TABLE imports (
    id            INTEGER PRIMARY KEY,
    account_id    INTEGER NOT NULL REFERENCES accounts(id),
    profile_id    INTEGER REFERENCES bank_profiles(id) ON DELETE SET NULL,
    filename      TEXT NOT NULL,
    file_sha256   TEXT NOT NULL,
    imported_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    rows_total    INTEGER NOT NULL DEFAULT 0,
    rows_new      INTEGER NOT NULL DEFAULT 0,
    rows_duplicate INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE categories (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL UNIQUE,
    color     TEXT NOT NULL DEFAULT '#9E9E9E'
              CHECK (color GLOB '#[0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f]'),
    parent_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    nature    TEXT NOT NULL DEFAULT 'sin_clasificar'
              CHECK (nature IN ('necesario', 'prescindible', 'ingreso',
                                'transferencia', 'sin_clasificar')),
    archived  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE tags (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE,
    color TEXT NOT NULL DEFAULT '#9E9E9E'
          CHECK (color GLOB '#[0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f]')
);

CREATE TABLE rules (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    enabled         INTEGER NOT NULL DEFAULT 1,
    priority        INTEGER NOT NULL DEFAULT 100,
    match_mode      TEXT NOT NULL DEFAULT 'all' CHECK (match_mode IN ('all', 'any')),
    conditions_json TEXT NOT NULL DEFAULT '[]',
    actions_json    TEXT NOT NULL DEFAULT '[]',
    stop_processing INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

CREATE TABLE transactions (
    id               INTEGER PRIMARY KEY,
    account_id       INTEGER NOT NULL REFERENCES accounts(id),
    import_id        INTEGER NOT NULL REFERENCES imports(id) ON DELETE CASCADE,
    op_date          TEXT NOT NULL,
    value_date       TEXT,
    amount_cents     INTEGER NOT NULL,
    balance_cents    INTEGER,
    original_concept TEXT NOT NULL,
    raw_json         TEXT NOT NULL,
    concept          TEXT,
    category_id      INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    notes            TEXT,
    concept_source   TEXT NOT NULL DEFAULT 'original'
                     CHECK (concept_source IN ('original', 'rule', 'manual')),
    category_source  TEXT NOT NULL DEFAULT 'none'
                     CHECK (category_source IN ('none', 'rule', 'manual')),
    concept_rule_id  INTEGER REFERENCES rules(id) ON DELETE SET NULL,
    category_rule_id INTEGER REFERENCES rules(id) ON DELETE SET NULL,
    dedupe_key       TEXT NOT NULL,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    UNIQUE (account_id, dedupe_key)
);
CREATE INDEX idx_transactions_op_date ON transactions(op_date);
CREATE INDEX idx_transactions_category_id ON transactions(category_id);
CREATE INDEX idx_transactions_import_id ON transactions(import_id);

CREATE TABLE transaction_tags (
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    tag_id         INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    source         TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('rule', 'manual')),
    PRIMARY KEY (transaction_id, tag_id)
);
CREATE INDEX idx_transaction_tags_tag ON transaction_tags(tag_id);

CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE VIEW v_transactions AS
SELECT t.*, COALESCE(t.concept, t.original_concept) AS display_concept
FROM transactions t;

INSERT INTO categories (name, color, nature) VALUES
    ('Nómina',         '#2E7D32', 'ingreso'),
    ('Supermercado',   '#F9A825', 'necesario'),
    ('Restauración',   '#EF6C00', 'prescindible'),
    ('Ocio',           '#8E24AA', 'prescindible'),
    ('Transporte',     '#1E88E5', 'necesario'),
    ('Vivienda',       '#6D4C41', 'necesario'),
    ('Suministros',    '#00ACC1', 'necesario'),
    ('Salud',          '#E53935', 'necesario'),
    ('Suscripciones',  '#5E35B1', 'prescindible'),
    ('Compras',        '#D81B60', 'prescindible'),
    ('Transferencias', '#757575', 'transferencia'),
    ('Otros',          '#9E9E9E', 'sin_clasificar');
"""

# V2: origen de las notas, para que las reglas puedan escribirlas sin pisar las manuales.
_V2 = """
ALTER TABLE transactions ADD COLUMN notes_source TEXT NOT NULL DEFAULT 'none'
    CHECK (notes_source IN ('none', 'rule', 'manual'));
ALTER TABLE transactions ADD COLUMN notes_rule_id INTEGER REFERENCES rules(id) ON DELETE SET NULL;
UPDATE transactions SET notes_source = 'manual' WHERE notes IS NOT NULL AND notes <> '';
DROP VIEW v_transactions;
CREATE VIEW v_transactions AS
SELECT t.*, COALESCE(t.concept, t.original_concept) AS display_concept
FROM transactions t;
"""

# V3: grupos marcados como «no recurrente» (análisis de gastos recurrentes).
# `category_id` NULL = grupo sin categoría; el índice único trata NULL como 0 (los ids empiezan en 1).
_V3 = """
CREATE TABLE recurring_exclusions (
    id          INTEGER PRIMARY KEY,
    concept_key TEXT NOT NULL,
    category_id INTEGER REFERENCES categories(id) ON DELETE CASCADE,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);
CREATE UNIQUE INDEX idx_recurring_exclusions_key
    ON recurring_exclusions(concept_key, COALESCE(category_id, 0));
"""

# V4: `category_source` admite 'ai' (categoría propuesta por la IA, pendiente de revisar).
# SQLite no permite cambiar un CHECK: se rehace la tabla (con foreign_keys desactivado,
# lo hace `migrate`, para que DROP TABLE no borre en cascada `transaction_tags`).
_V4 = """
DROP VIEW v_transactions;
CREATE TABLE transactions_new (
    id               INTEGER PRIMARY KEY,
    account_id       INTEGER NOT NULL REFERENCES accounts(id),
    import_id        INTEGER NOT NULL REFERENCES imports(id) ON DELETE CASCADE,
    op_date          TEXT NOT NULL,
    value_date       TEXT,
    amount_cents     INTEGER NOT NULL,
    balance_cents    INTEGER,
    original_concept TEXT NOT NULL,
    raw_json         TEXT NOT NULL,
    concept          TEXT,
    category_id      INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    notes            TEXT,
    concept_source   TEXT NOT NULL DEFAULT 'original'
                     CHECK (concept_source IN ('original', 'rule', 'manual')),
    category_source  TEXT NOT NULL DEFAULT 'none'
                     CHECK (category_source IN ('none', 'rule', 'manual', 'ai')),
    concept_rule_id  INTEGER REFERENCES rules(id) ON DELETE SET NULL,
    category_rule_id INTEGER REFERENCES rules(id) ON DELETE SET NULL,
    dedupe_key       TEXT NOT NULL,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    notes_source     TEXT NOT NULL DEFAULT 'none'
                     CHECK (notes_source IN ('none', 'rule', 'manual')),
    notes_rule_id    INTEGER REFERENCES rules(id) ON DELETE SET NULL,
    UNIQUE (account_id, dedupe_key)
);
INSERT INTO transactions_new (
    id, account_id, import_id, op_date, value_date, amount_cents, balance_cents,
    original_concept, raw_json, concept, category_id, notes, concept_source, category_source,
    concept_rule_id, category_rule_id, dedupe_key, created_at, updated_at, notes_source,
    notes_rule_id)
SELECT
    id, account_id, import_id, op_date, value_date, amount_cents, balance_cents,
    original_concept, raw_json, concept, category_id, notes, concept_source, category_source,
    concept_rule_id, category_rule_id, dedupe_key, created_at, updated_at, notes_source,
    notes_rule_id
FROM transactions;
DROP TABLE transactions;
ALTER TABLE transactions_new RENAME TO transactions;
CREATE INDEX idx_transactions_op_date ON transactions(op_date);
CREATE INDEX idx_transactions_category_id ON transactions(category_id);
CREATE INDEX idx_transactions_import_id ON transactions(import_id);
CREATE VIEW v_transactions AS
SELECT t.*, COALESCE(t.concept, t.original_concept) AS display_concept
FROM transactions t;
"""

# V5: las categorías tienen como máximo dos niveles. Las de nivel 3 o más pasan a colgar
# de su categoría raíz.
_V5 = """
WITH RECURSIVE tree(id, root, depth) AS (
    SELECT id, id, 1 FROM categories WHERE parent_id IS NULL
    UNION ALL
    SELECT c.id, tree.root, tree.depth + 1 FROM categories c JOIN tree ON c.parent_id = tree.id
)
UPDATE categories SET parent_id = (SELECT root FROM tree WHERE tree.id = categories.id)
WHERE id IN (SELECT id FROM tree WHERE depth >= 3);
"""

# V6: división virtual de movimientos en partes. El movimiento del banco no cambia; sus partes
# (importe, categoría y nota opcional) van en `transaction_splits` y lo que no se reparte es el
# «resto», que no se guarda: se calcula y lleva la categoría del propio movimiento.
# `v_ledger` da una línea por cada movimiento sin dividir ('whole'), cada parte ('part') y cada
# resto distinto de cero ('remainder'); `id` es siempre el id del movimiento.
# IMPORTANTE: si un paso futuro rehace `transactions` (DROP TABLE + RENAME), debe borrar antes
# `v_ledger` (y `v_transactions`) y volver a crearlas después.
_V6 = """
CREATE TABLE transaction_splits (
    id             INTEGER PRIMARY KEY,
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    position       INTEGER NOT NULL,
    amount_cents   INTEGER NOT NULL CHECK (amount_cents <> 0),
    category_id    INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    notes          TEXT
);
CREATE INDEX idx_transaction_splits_transaction_id ON transaction_splits(transaction_id);

CREATE VIEW v_ledger AS
SELECT t.id, NULL AS split_id, 'whole' AS part_kind, t.account_id, t.import_id, t.op_date,
       t.value_date, t.amount_cents, t.category_id,
       COALESCE(t.concept, t.original_concept) AS display_concept, t.original_concept, t.notes
FROM transactions t
WHERE NOT EXISTS (SELECT 1 FROM transaction_splits s WHERE s.transaction_id = t.id)
UNION ALL
SELECT t.id, s.id, 'part', t.account_id, t.import_id, t.op_date, t.value_date, s.amount_cents,
       s.category_id, COALESCE(t.concept, t.original_concept), t.original_concept,
       COALESCE(NULLIF(s.notes, ''), t.notes)
FROM transaction_splits s JOIN transactions t ON t.id = s.transaction_id
UNION ALL
SELECT t.id, NULL, 'remainder', t.account_id, t.import_id, t.op_date, t.value_date,
       t.amount_cents - (SELECT SUM(s.amount_cents) FROM transaction_splits s
                         WHERE s.transaction_id = t.id),
       t.category_id, COALESCE(t.concept, t.original_concept), t.original_concept, t.notes
FROM transactions t
WHERE EXISTS (SELECT 1 FROM transaction_splits s WHERE s.transaction_id = t.id)
  AND t.amount_cents <> (SELECT SUM(s.amount_cents) FROM transaction_splits s
                         WHERE s.transaction_id = t.id);
"""

# V7: gastos fijos (entradas previstas, sobre todo anuales) y sus vínculos con movimientos reales.
# `months` es una máscara de bits (bit 0 = enero); `start_month`/`end_month` son `YYYY-MM`.
# En `fixed_item_links`, `transaction_id` NULL significa «omitido ese mes»; si se borra el
# movimiento, el vínculo desaparece (en cascada) y la ocurrencia vuelve a estar pendiente.
# IMPORTANTE: si un paso futuro rehace `transactions`, la migración ya desactiva las claves
# foráneas (no se borran vínculos), pero debe respetar el nombre de la tabla.
_V7 = """
CREATE TABLE fixed_items (
    id           INTEGER PRIMARY KEY,
    concept      TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents <> 0),
    category_id  INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    account_id   INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    months       INTEGER NOT NULL CHECK (months BETWEEN 1 AND 4095),
    day          INTEGER CHECK (day BETWEEN 1 AND 31),
    match_text   TEXT,
    start_month  TEXT,
    end_month    TEXT,
    active       INTEGER NOT NULL DEFAULT 1,
    notes        TEXT,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);
CREATE INDEX idx_fixed_items_category_id ON fixed_items(category_id);

CREATE TABLE fixed_item_links (
    id             INTEGER PRIMARY KEY,
    item_id        INTEGER NOT NULL REFERENCES fixed_items(id) ON DELETE CASCADE,
    period         TEXT NOT NULL,
    transaction_id INTEGER REFERENCES transactions(id) ON DELETE CASCADE,
    UNIQUE (item_id, period),
    UNIQUE (transaction_id)
);
"""

# V8: vínculos de transferencia entre cuentas. Un movimiento negativo (`out_tx_id`) se empareja con
# uno positivo de otra cuenta (`in_tx_id`); ninguno de los dos cuenta como ingreso ni gasto.
# Cada movimiento está como mucho en un vínculo (UNIQUE en ambos lados) y, si se borra, el vínculo
# desaparece en cascada. `v_transfer_tx` da una fila por cada lado (out→in e in→out).
# IMPORTANTE: si un paso futuro rehace `transactions`, la migración ya desactiva las claves
# foráneas (no se borran vínculos), pero debe respetar el nombre de la tabla.
_V8 = """
CREATE TABLE transfer_links (
    id        INTEGER PRIMARY KEY,
    out_tx_id INTEGER NOT NULL UNIQUE REFERENCES transactions(id) ON DELETE CASCADE,
    in_tx_id  INTEGER NOT NULL UNIQUE REFERENCES transactions(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    CHECK (out_tx_id <> in_tx_id)
);

CREATE VIEW v_transfer_tx AS
SELECT out_tx_id AS transaction_id, in_tx_id AS other_id, id AS link_id FROM transfer_links
UNION ALL
SELECT in_tx_id, out_tx_id, id FROM transfer_links;
"""

MIGRATIONS: list[str] = [_V1, _V2, _V3, _V4, _V5, _V6, _V7, _V8]
LATEST_VERSION = len(MIGRATIONS)


def get_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(conn: sqlite3.Connection) -> int:
    """Aplica las migraciones pendientes (cada una atómica). Devuelve la versión final.

    Desactiva `foreign_keys` mientras migra (algunos pasos rehacen tablas y DROP TABLE
    borraría en cascada las filas que las referencian), comprueba la integridad referencial
    antes de confirmar cada paso y deja el pragma como estaba.
    """
    version = get_version(conn)
    if version > LATEST_VERSION:
        raise RuntimeError(f"user_version {version} > {LATEST_VERSION}")
    # Evita ejecutar nada si ya está al día (y no toca application_id ajeno).
    if version == LATEST_VERSION:
        return version
    if conn.in_transaction:
        # PRAGMA foreign_keys no tiene efecto dentro de una transacción.
        raise RuntimeError("migrate() no puede ejecutarse dentro de una transacción")
    fk_prev = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        for i in range(version, LATEST_VERSION):
            # executescript hace COMMIT previo; el BEGIN explícito lo hace atómico y la
            # transacción sigue abierta para comprobar las claves foráneas antes del COMMIT.
            try:
                conn.executescript(f"BEGIN;\n{MIGRATIONS[i]}\nPRAGMA user_version = {i + 1};")
                bad = conn.execute("PRAGMA foreign_key_check").fetchall()
                if bad:
                    raise RuntimeError(
                        f"La migración a la versión {i + 1} rompe claves foráneas: "
                        f"{[tuple(r) for r in bad[:5]]}")
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
    finally:
        conn.execute(f"PRAGMA foreign_keys = {'ON' if fk_prev else 'OFF'}")
    return LATEST_VERSION
