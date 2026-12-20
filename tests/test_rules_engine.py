import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

from afm.db import services
from afm.db.connection import connect
from afm.db.models import NewTransaction, Rule
from afm.db.transactions import (
    get_transaction,
    insert_transaction,
    set_ai_categories,
    set_transaction_tags,
    update_transaction,
)
from afm.importing.mapping import MappingProposal
from afm.importing.pipeline import commit_import, preview_import
from afm.rules import engine
from afm.rules.engine import (
    RuleValidationError,
    TxnView,
    clean_pattern,
    evaluate,
    suggest_rule_from_transaction,
)

NOMINA = "TRANSFERENCIA DE EMPRESA SL CONCEPTO INGRESO MENSUAL"
MERCADONA = "COMPRA TARJ. 5402XXXXXXXX1234 MERCADONA VALENCIA"


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "afm.sqlite")
    yield c
    c.close()


@pytest.fixture
def account(conn):
    return services.create_account(conn, "Cuenta").id


@pytest.fixture
def batch(conn, account):
    return services.create_import(conn, account_id=account, filename="a.csv",
                                  file_sha256="x" * 64).id


def cat(conn, name):
    return services.get_category_by_name(conn, name).id


class Adder:
    def __init__(self, conn, account, batch):
        self.conn, self.account, self.batch, self.n = conn, account, batch, 0

    def __call__(self, concept, cents=-1000, date="2024-10-05"):
        self.n += 1
        return insert_transaction(self.conn, NewTransaction(
            self.account, self.batch, date, cents, concept, "{}", f"k{self.n}"))


@pytest.fixture
def add(conn, account, batch):
    return Adder(conn, account, batch)


def contains(text, field="original_concept", **kw):
    return {"field": field, "op": "contains", "value": text, **kw}


def rename(text):
    return {"type": "set_concept", "value": text}


def categorize(cat_id):
    return {"type": "set_category", "value": cat_id}


def make_rule(conn, name="r", *, conditions, actions, **kw):
    return engine.create_rule(name, conditions=conditions, actions=actions, conn=conn, **kw)


def tx(conn, tx_id):
    return get_transaction(conn, tx_id)


# ------------------------------------------------------------ condiciones
def test_text_comparison_ignores_accents_spaces_and_case(conn, add):
    t = tx(conn, add("  Nómina   de  OCTUBRE "))
    rule = make_rule(conn, conditions=[contains("nomina de octubre")], actions=[rename("X")])
    assert evaluate(t, [rule]).concept == "X"
    r_eq = make_rule(conn, conditions=[{"field": "original_concept", "op": "equals",
                                        "value": "NOMINA DE octubre"}], actions=[rename("Y")])
    assert evaluate(t, [r_eq]).concept == "Y"
    cs = make_rule(conn, conditions=[contains("nomina", case_sensitive=True)],
                   actions=[rename("Z")])
    assert evaluate(t, [cs]).concept is None  # «Nómina» ≠ «nomina» con mayúsculas
    cs2 = make_rule(conn, conditions=[contains("Nomina", case_sensitive=True)],
                    actions=[rename("Z")])
    assert evaluate(t, [cs2]).concept == "Z"  # pero las tildes se ignoran igualmente


def test_operators_amount_day_account_and_modes(conn, add, account):
    t = tx(conn, add("PAGO RECIBO", -4500, "2024-10-28"))

    def hit(*conds, mode="all"):
        r = make_rule(conn, conditions=list(conds), actions=[rename("ok")], match_mode=mode)
        return evaluate(t, [r]).concept == "ok"

    amount = lambda op, value=None: {"field": "amount", "op": op, "value": value}
    assert hit(amount("is_expense"))
    assert not hit(amount("is_income"))
    assert hit(amount("gt", 4000), amount("lt", 5000))  # en valor absoluto
    assert hit(amount("between", [4500, 4500]))
    assert hit(amount("equals", 4500))
    assert not hit(amount("gt", 4500))
    assert hit({"field": "op_date_day", "op": "equals", "value": 28})
    assert hit({"field": "op_date_day", "op": "between", "value": [25, 31]})
    assert hit({"field": "account_id", "op": "equals", "value": account})
    assert not hit({"field": "account_id", "op": "equals", "value": account + 1})
    assert hit(contains("recibo"), {"field": "original_concept", "op": "starts_with",
                                    "value": "pago"})
    assert not hit(contains("recibo"), contains("luz"))
    assert hit(contains("recibo"), contains("luz"), mode="any")
    assert hit({"field": "original_concept", "op": "ends_with", "value": "RECIBO"})
    assert hit({"field": "original_concept", "op": "regex", "value": r"^pago\s+rec\w+$"})


# -------------------------------------------------- prioridad y stop
def test_priority_first_rule_wins_and_stop_processing(conn, add):
    t_id = add("SUPERMERCADO DIA")
    late = make_rule(conn, "tarde", priority=50, conditions=[contains("dia")],
                     actions=[rename("Tarde"), categorize(cat(conn, "Otros"))])
    early = make_rule(conn, "pronto", priority=10, conditions=[contains("supermercado")],
                      actions=[rename("Pronto"), categorize(cat(conn, "Supermercado"))])
    ch = evaluate(tx(conn, t_id), [late, early])  # el orden de la lista no importa
    assert (ch.concept, ch.concept_rule_id) == ("Pronto", early.id)
    assert (ch.category_id, ch.category_rule_id) == (cat(conn, "Supermercado"), early.id)
    assert ch.matched_rule_ids == [early.id, late.id]

    stop = make_rule(conn, "stop", priority=10, stop_processing=True,
                     conditions=[contains("supermercado")], actions=[rename("Parada")])
    tag = services.create_tag(conn, "compra")
    tagger = make_rule(conn, "etiqueta", priority=20, conditions=[contains("dia")],
                       actions=[{"type": "add_tags", "value": [tag.id]}])
    ch = evaluate(tx(conn, t_id), [stop, tagger])
    assert ch.concept == "Parada" and ch.tag_ids == [] and ch.matched_rule_ids == [stop.id]
    ch = evaluate(tx(conn, t_id), [tagger])
    assert ch.tag_ids == [tag.id]


def test_priority_ties_break_by_id_and_disabled_rules_are_ignored(conn, add):
    t = tx(conn, add("CAFE"))
    a = make_rule(conn, "a", conditions=[contains("cafe")], actions=[rename("A")])
    b = make_rule(conn, "b", conditions=[contains("cafe")], actions=[rename("B")])
    assert evaluate(t, [b, a]).concept == "A"
    off = Rule(a.id, a.name, False, a.priority, a.match_mode, a.conditions, a.actions,
               a.stop_processing, a.created_at)
    assert evaluate(t, [off, b]).concept == "B"


def test_original_concept_is_evaluated_unless_display_concept_is_explicit(conn, add):
    t = tx(conn, add("INGRESO MENSUAL"))
    first = make_rule(conn, "nómina", priority=1, conditions=[contains("ingreso mensual")],
                      actions=[rename("Nómina")])
    on_original = make_rule(conn, "orig", priority=2, conditions=[contains("ingreso mensual")],
                            actions=[{"type": "set_notes", "value": "ve el original"}])
    on_display = make_rule(conn, "disp", priority=3,
                           conditions=[contains("nomina", field="display_concept")],
                           actions=[categorize(cat(conn, "Nómina"))])
    ch = evaluate(t, [first, on_original])
    assert ch.concept == "Nómina" and ch.notes == "ve el original"  # coincide por el original
    assert evaluate(t, [on_display]).category_id is None  # el display aún es el original
    ch = evaluate(t, [first, on_display])  # …pero ve el concepto fijado por la regla anterior
    assert ch.category_id == cat(conn, "Nómina")


# --------------------------------------------------------------- manual
def test_manual_fields_are_never_overwritten(conn, add):
    t_id = add("INGRESO MENSUAL", 185000)
    update_transaction(conn, t_id, concept="Sueldo", category_id=cat(conn, "Otros"),
                       notes="mi nota")
    tag = services.create_tag(conn, "fijo")
    rule = make_rule(conn, conditions=[contains("ingreso")], actions=[
        rename("Nómina"), categorize(cat(conn, "Nómina")),
        {"type": "set_notes", "value": "de regla"}, {"type": "add_tags", "value": [tag.id]}])
    ch = evaluate(tx(conn, t_id), [rule])
    assert (ch.concept, ch.category_id, ch.notes) == (None, None, None)
    assert ch.tag_ids == [tag.id]

    assert engine.recompute_all(conn=conn) == 1
    after = tx(conn, t_id)
    assert (after.display_concept, after.concept_source) == ("Sueldo", "manual")
    assert (after.category_id, after.category_source) == (cat(conn, "Otros"), "manual")
    assert (after.notes, after.notes_source) == ("mi nota", "manual")
    assert [(g.id, g.source) for g in after.tags] == [(tag.id, "rule")]


def test_manual_tag_is_not_downgraded_to_rule(conn, add):
    t_id = add("INGRESO MENSUAL")
    tag = services.create_tag(conn, "fijo")
    set_transaction_tags(conn, t_id, [tag.id], source="manual")
    make_rule(conn, conditions=[contains("ingreso")],
              actions=[{"type": "add_tags", "value": [tag.id]}])
    engine.recompute_all(conn=conn)
    assert [g.source for g in tx(conn, t_id).tags] == ["manual"]


# ----------------------------------------------------- retroactivo
def test_retroactive_preview_then_apply(conn, add):
    ids = [add(NOMINA, 185000, f"2024-0{m}-28") for m in (7, 8, 9)]
    other = add("RECIBO LUZ", -6430)
    nomina_cat = cat(conn, "Nómina")
    rule = make_rule(conn, "Nómina", conditions=[contains("ingreso mensual")],
                     actions=[rename("Nómina"), categorize(nomina_cat)])

    preview = engine.preview_retroactive(rule, conn=conn)
    assert sorted(t.id for t, _, _ in preview) == sorted(ids)
    _, before, after = preview[0]
    assert before.concept == NOMINA and before.category_id is None
    assert after.concept == "Nómina" and after.category_id == nomina_cat
    assert tx(conn, ids[0]).display_concept == NOMINA  # la vista previa no escribe

    changed = engine.apply_retroactive(rule, ids[:2], conn=conn)
    assert changed == 2
    for i in ids[:2]:
        t = tx(conn, i)
        assert (t.display_concept, t.concept_source, t.concept_rule_id) == ("Nómina", "rule", rule.id)
        assert (t.category_id, t.category_source, t.category_rule_id) == (nomina_cat, "rule", rule.id)
        assert t.original_concept == NOMINA  # el original sigue ahí
    assert tx(conn, ids[2]).concept_source == "original"
    assert tx(conn, other).concept_source == "original"
    # lo ya aplicado deja de aparecer en la vista previa
    assert [t.id for t, _, _ in engine.preview_retroactive(rule, conn=conn)] == [ids[2]]


def test_retroactive_preview_of_unsaved_draft_rule(conn, add):
    t_id = add("BIZUM CENA")
    draft = Rule(0, "borrador", True, 100, "all", [contains("bizum")], [rename("Bizum")],
                 False, "")
    assert [t.id for t, _, _ in engine.preview_retroactive(draft, conn=conn)] == [t_id]
    with pytest.raises(ValueError):
        engine.apply_retroactive(draft, [t_id], conn=conn)


def test_deleting_rule_recomputes_affected_transactions(conn, add):
    t_id, other = add("INGRESO MENSUAL", 185000), add("BIZUM", -500)
    tag = services.create_tag(conn, "fijo")
    low = make_rule(conn, "baja", priority=200, conditions=[contains("ingreso")],
                    actions=[rename("Ingreso genérico"), categorize(cat(conn, "Otros"))])
    top = make_rule(conn, "alta", priority=10, conditions=[contains("ingreso mensual")],
                    actions=[rename("Nómina"), categorize(cat(conn, "Nómina")),
                             {"type": "add_tags", "value": [tag.id]},
                             {"type": "set_notes", "value": "de regla"}])
    engine.recompute_all(conn=conn)
    t = tx(conn, t_id)
    assert (t.display_concept, t.concept_rule_id, t.notes_rule_id) == ("Nómina", top.id, top.id)
    assert [g.source for g in t.tags] == ["rule"]

    assert engine.delete_rule(top.id, conn=conn) == 1
    t = tx(conn, t_id)  # cae a la regla de menor prioridad, no al original
    assert (t.display_concept, t.concept_rule_id) == ("Ingreso genérico", low.id)
    assert (t.category_id, t.category_rule_id) == (cat(conn, "Otros"), low.id)
    assert (t.notes, t.notes_source, t.tags) == (None, "none", [])

    assert engine.delete_rule(low.id, conn=conn) == 1
    t = tx(conn, t_id)
    assert (t.display_concept, t.concept, t.concept_source) == ("INGRESO MENSUAL", None, "original")
    assert (t.category_id, t.category_source) == (None, "none")
    assert tx(conn, other).concept_source == "original"


def test_editing_rule_recomputes_what_it_did_but_does_not_spread(conn, add):
    a, b = add("INGRESO MENSUAL", 185000), add("INGRESO EXTRA", 5000)
    rule = make_rule(conn, conditions=[contains("ingreso mensual")], actions=[rename("Nómina")])
    engine.apply_retroactive(rule, [a], conn=conn)
    assert tx(conn, a).display_concept == "Nómina"

    edited = services.get_rule(conn, rule.id)
    edited.conditions = [contains("ingreso")]  # ahora también coincide b
    edited.actions = [rename("Ingresos")]
    engine.update_rule(edited, conn=conn)
    assert tx(conn, a).display_concept == "Ingresos"  # recalculado con la nueva definición
    assert tx(conn, b).concept_source == "original"  # no se extiende sin vista previa

    edited.conditions = [contains("no coincide con nada")]
    engine.update_rule(edited, conn=conn)
    assert (tx(conn, a).display_concept, tx(conn, a).concept_source) == ("INGRESO MENSUAL", "original")

    disabled = services.get_rule(conn, rule.id)
    disabled.conditions = [contains("ingreso mensual")]
    engine.update_rule(disabled, conn=conn)
    engine.apply_retroactive(disabled, [a], conn=conn)
    assert tx(conn, a).concept_source == "rule"
    disabled.enabled = False
    engine.update_rule(disabled, conn=conn)
    assert tx(conn, a).concept_source == "original"


def test_recompute_all_resets_rule_fields_and_reapplies_active_rules(conn, add):
    t_id = add("INGRESO MENSUAL", 185000)
    tag = services.create_tag(conn, "fijo")
    rule = make_rule(conn, conditions=[contains("ingreso mensual")],
                     actions=[rename("Nómina"), {"type": "add_tags", "value": [tag.id]}])
    engine.recompute_all(conn=conn)
    assert tx(conn, t_id).display_concept == "Nómina"
    # Se cambia la regla sin recalcular (directamente en la BD): recompute_all lo corrige.
    services.update_rule(conn, Rule(rule.id, rule.name, False, rule.priority, rule.match_mode,
                                    rule.conditions, rule.actions, False, rule.created_at))
    assert engine.recompute_all(conn=conn) == 0
    t = tx(conn, t_id)
    assert (t.display_concept, t.concept_source, t.concept_rule_id) == ("INGRESO MENSUAL", "original", None)
    assert t.tags == []


def test_revert_to_original(conn, add):
    t_id = add("INGRESO MENSUAL", 185000)
    update_transaction(conn, t_id, concept="Sueldo", category_id=cat(conn, "Otros"), notes="n")
    engine.revert_to_original(t_id, ["concept"], conn=conn)
    t = tx(conn, t_id)
    assert (t.display_concept, t.concept_source) == ("INGRESO MENSUAL", "original")
    assert t.category_source == "manual" and t.notes == "n"
    engine.revert_to_original(t_id, ["category", "notes"], conn=conn)
    t = tx(conn, t_id)
    assert (t.category_id, t.category_source, t.notes, t.notes_source) == (None, "none", None, "none")
    with pytest.raises(ValueError):
        engine.revert_to_original(t_id, ["amount"], conn=conn)

    rule = make_rule(conn, conditions=[contains("ingreso")], actions=[rename("Nómina")])
    engine.apply_retroactive(rule, [t_id], conn=conn)
    assert tx(conn, t_id).concept_source == "rule"
    engine.revert_to_original(t_id, ["concept"], conn=conn)
    t = tx(conn, t_id)
    assert (t.display_concept, t.concept_rule_id) == ("INGRESO MENSUAL", None)


# ------------------------------------------------- categorías de la IA
def test_ai_category_kept_when_no_rule_sets_category(conn, add):
    t_id = add("INGRESO MENSUAL", 185000)
    otros = cat(conn, "Otros")
    assert set_ai_categories(conn, {t_id: otros}) == 1
    rule = make_rule(conn, conditions=[contains("ingreso")], actions=[rename("Nómina")])
    assert engine.preview_retroactive(rule, conn=conn)[0][2].category_id == otros
    engine.apply_retroactive(rule, [t_id], conn=conn)
    t = tx(conn, t_id)
    assert (t.display_concept, t.concept_source) == ("Nómina", "rule")
    assert (t.category_id, t.category_source, t.category_rule_id) == (otros, "ai", None)
    engine.recompute_all(conn=conn)
    t = tx(conn, t_id)
    assert (t.category_id, t.category_source, t.category_rule_id) == (otros, "ai", None)
    engine.delete_rule(rule.id, conn=conn)
    assert (tx(conn, t_id).category_id, tx(conn, t_id).category_source) == (otros, "ai")


def test_rule_category_replaces_ai_category(conn, add):
    t_id, other = add("INGRESO MENSUAL", 185000), add("RECIBO LUZ", -6430)
    otros, nomina = cat(conn, "Otros"), cat(conn, "Nómina")
    set_ai_categories(conn, {t_id: otros, other: otros})
    rule = make_rule(conn, conditions=[contains("ingreso")], actions=[categorize(nomina)])
    preview = engine.preview_retroactive(rule, conn=conn)
    assert [(t.id, before.category_id, after.category_id) for t, before, after in preview] == [
        (t_id, otros, nomina)]
    assert engine.apply_retroactive(rule, [t_id], conn=conn) == 1
    t = tx(conn, t_id)
    assert (t.category_id, t.category_source, t.category_rule_id) == (nomina, "rule", rule.id)
    assert (tx(conn, other).category_id, tx(conn, other).category_source) == (otros, "ai")
    assert engine.recompute_all(conn=conn) == 1
    assert (tx(conn, other).category_id, tx(conn, other).category_source) == (otros, "ai")


def test_ai_category_with_rule_without_preview_projects_current(conn, add):
    t_id = add("BIZUM CENA")
    ocio = cat(conn, "Ocio")
    set_ai_categories(conn, {t_id: ocio})
    tag = services.create_tag(conn, "bizum")
    draft = Rule(0, "borrador", True, 100, "all", [contains("bizum")],
                 [{"type": "add_tags", "value": [tag.id]}], False, "")
    [(_, before, after)] = engine.preview_retroactive(draft, conn=conn)
    assert (before.category_id, after.category_id) == (ocio, ocio)
    assert (before.tag_ids, after.tag_ids) == ((), (tag.id,))


def test_revert_ai_category(conn, add):
    t_id = add("BIZUM CENA")
    set_ai_categories(conn, {t_id: cat(conn, "Ocio")})
    engine.revert_to_original(t_id, ["category"], conn=conn)
    t = tx(conn, t_id)
    assert (t.category_id, t.category_source, t.category_rule_id) == (None, "none", None)


# ------------------------------------------------------------ validación
def test_invalid_regex_is_rejected_with_translatable_message(conn):
    with pytest.raises(RuleValidationError) as exc:
        make_rule(conn, conditions=[{"field": "original_concept", "op": "regex",
                                     "value": "pago (sin cerrar"}], actions=[rename("X")])
    assert "expresión regular no válida" in exc.value.errors[0]
    assert services.list_rules(conn) == []  # no se guardó nada

    good = make_rule(conn, conditions=[{"field": "original_concept", "op": "regex",
                                        "value": r"pago \d+"}], actions=[rename("X")])
    good.conditions = [{"field": "original_concept", "op": "regex", "value": "[a-"}]
    with pytest.raises(RuleValidationError):
        engine.update_rule(good, conn=conn)
    assert services.get_rule(conn, good.id).conditions[0]["value"] == r"pago \d+"


def test_unvalidated_bad_regex_never_breaks_evaluation(conn, add):
    t = tx(conn, add("PAGO"))
    bad = services.create_rule(conn, "mala", conditions=[
        {"field": "original_concept", "op": "regex", "value": "("}], actions=[rename("X")])
    assert not evaluate(t, [bad])


@pytest.mark.parametrize("conditions, actions", [
    ([], [rename("X")]),
    ([contains("a")], []),
    ([{"field": "foo", "op": "contains", "value": "a"}], [rename("X")]),
    ([{"field": "amount", "op": "contains", "value": "a"}], [rename("X")]),
    ([{"field": "amount", "op": "gt", "value": 10.5}], [rename("X")]),  # nunca float
    ([{"field": "amount", "op": "between", "value": [5, 1]}], [rename("X")]),
    ([{"field": "op_date_day", "op": "equals", "value": 40}], [rename("X")]),
    ([contains("")], [rename("X")]),
    ([contains("a")], [rename("  ")]),
    ([contains("a")], [{"type": "borrar", "value": 1}]),
])
def test_validation_errors(conn, conditions, actions):
    with pytest.raises(RuleValidationError):
        make_rule(conn, conditions=conditions, actions=actions)


def test_references_to_missing_category_or_tag_are_rejected(conn):
    with pytest.raises(RuleValidationError):
        make_rule(conn, conditions=[contains("a")], actions=[categorize(9999)])
    with pytest.raises(RuleValidationError):
        make_rule(conn, conditions=[contains("a")], actions=[{"type": "add_tags", "value": [9999]}])


def test_deleted_category_in_a_rule_does_not_break_applying(conn, add):
    t_id = add("INGRESO MENSUAL")
    c = services.create_category(conn, "Temporal")
    make_rule(conn, conditions=[contains("ingreso")], actions=[rename("Nómina"), categorize(c.id)])
    services.delete_category(conn, c.id)
    engine.recompute_all(conn=conn)
    t = tx(conn, t_id)
    assert (t.display_concept, t.category_id) == ("Nómina", None)


# --------------------------------------------------------------- sugerencia
def test_suggest_pattern_from_transfer_concept(conn, add):
    t = tx(conn, add(NOMINA, 185000))
    s = suggest_rule_from_transaction(t)
    assert s.pattern == NOMINA  # no hay nada variable que quitar
    assert s.conditions == [{"field": "original_concept", "op": "contains", "value": NOMINA,
                             "case_sensitive": False}]
    assert s.actions == []  # sin concepto editado ni categoría no hay nada que sugerir

    update_transaction(conn, t.id, concept="Nómina", category_id=cat(conn, "Nómina"))
    s = suggest_rule_from_transaction(tx(conn, t.id))
    assert s.concept == "Nómina" and s.category_id == cat(conn, "Nómina")
    assert s.actions == [rename("Nómina"), categorize(cat(conn, "Nómina"))]
    # la regla sugerida es válida y coincide con el movimiento de origen
    rule = make_rule(conn, s.name, conditions=s.conditions, actions=s.actions)
    assert evaluate(tx(conn, t.id), [rule]).matched_rule_ids == [rule.id]


def test_suggest_pattern_strips_card_numbers(conn, add):
    t = tx(conn, add(MERCADONA, -4215))
    s = suggest_rule_from_transaction(t)
    assert s.pattern == "MERCADONA VALENCIA"
    # el patrón es un fragmento del concepto, así que la regla coincide con el original
    rule = make_rule(conn, conditions=s.conditions, actions=[rename("Mercadona")])
    assert evaluate(t, [rule]).concept == "Mercadona"
    # y con otra compra del mismo comercio con otra tarjeta y fecha
    other = TxnView(1, "2024-11-02", -900, "COMPRA TARJ. 4000XXXXXXXX9876 MERCADONA VALENCIA")
    assert evaluate(other, [rule]).concept == "Mercadona"


@pytest.mark.parametrize("concept, expected", [
    ("COMPRA EN AMAZON *1234 12/10/2024", "COMPRA EN AMAZON"),
    ("PAGO MOVIL SPOTIFY 9,99 EUR", "PAGO MOVIL SPOTIFY"),
    ("RECIBO ENDESA ENERGIA REF 0012345678901", "RECIBO ENDESA ENERGIA"),
    ("2024-10-05 BIZUM DE MARIA 25,00€", "BIZUM DE MARIA"),
    ("ADEUDO 1.234,56 EUR SEGUROS XYZ 05.10.24", "SEGUROS XYZ"),
    ("12345678", "12345678"),  # nada útil: se deja el concepto completo
    ("  CAFE   BAR   PEPE  ", "CAFE BAR PEPE"),
])
def test_clean_pattern(concept, expected):
    assert clean_pattern(concept) == expected


# ------------------------------------------------------------ importación
MAPPING = MappingProposal(header_row=0, columns={"op_date": 0, "concept": [1], "amount": 2},
                          date_format="%d/%m/%Y")


def test_rules_apply_on_import_preview_and_commit(conn, account, tmp_path):
    nomina_cat = cat(conn, "Nómina")
    tag = services.create_tag(conn, "fijo")
    rule = make_rule(conn, "nómina", conditions=[contains("ingreso mensual")],
                     actions=[rename("Nómina"), categorize(nomina_cat),
                              {"type": "add_tags", "value": [tag.id]}])
    p = tmp_path / "a.csv"
    p.write_text("Fecha;Concepto;Importe\n"
                 f"28/10/2024;{NOMINA};1.850,00\n"
                 "29/10/2024;Recibo luz;-64,30\n", encoding="utf-8")
    prev = preview_import(p, account, MAPPING, conn=conn)
    by_concept = {r.parsed.original_concept: r.rule_result for r in prev.rows}
    assert by_concept[NOMINA].concept == "Nómina" and by_concept[NOMINA].concept_rule_id == rule.id
    assert not by_concept["Recibo luz"]

    commit_import(prev, "a.csv", None, conn=conn)
    rows = {t.original_concept: t for t in
            (get_transaction(conn, r[0]) for r in conn.execute("SELECT id FROM transactions"))}
    t = rows[NOMINA]
    assert (t.display_concept, t.concept_source, t.concept_rule_id) == ("Nómina", "rule", rule.id)
    assert (t.category_id, t.category_source, t.category_rule_id) == (nomina_cat, "rule", rule.id)
    assert [(g.id, g.source) for g in t.tags] == [(tag.id, "rule")]
    assert t.original_concept == NOMINA
    assert rows["Recibo luz"].concept_source == "original"

    # reimportar el mismo archivo no duplica nada ni vuelve a evaluar filas duplicadas
    prev2 = preview_import(p, account, MAPPING, conn=conn)
    assert prev2.rows_new == 0 and all(r.rule_result is None for r in prev2.rows)
