"""Motor de reglas: evalúa reglas sobre movimientos y guarda el resultado.

Modelo de una regla (`afm.db.models.Rule`):

* ``conditions``: lista de ``{"field", "op", "value", "case_sensitive"}``, combinadas con
  ``match_mode`` (``all`` = todas, ``any`` = alguna).

  =================  ==========================================================
  campo              operadores
  =================  ==========================================================
  original_concept   contains, equals, starts_with, ends_with, regex
  display_concept    (igual que el anterior)
  amount             equals, gt, lt, between, is_expense, is_income
  account_id         equals
  op_date_day        equals, gt, lt, between (día del mes, 1-31)
  =================  ==========================================================

  Los importes están en céntimos enteros y se comparan **en valor absoluto**: el signo se
  consulta con ``is_expense`` / ``is_income``. ``between`` lleva ``[mínimo, máximo]``, ambos
  incluidos. Las comparaciones de texto ignoran tildes y espacios repetidos y, salvo
  ``case_sensitive``, también las mayúsculas.

* ``actions``: lista de ``{"type", "value"}`` con ``set_concept`` (texto), ``set_category``
  (id de categoría), ``add_tags`` (lista de ids de etiqueta) y ``set_notes`` (texto).

* ``priority`` (menor número = antes; empata el id) y ``stop_processing``.

Semántica al evaluar un movimiento: las reglas se recorren por prioridad; **la primera que
fija un campo (concepto, categoría, notas) gana** y las posteriores no lo pisan; las etiquetas
se acumulan. Si una regla que coincide tiene ``stop_processing``, no se evalúa ninguna más.
La evaluación parte siempre del concepto original (o del concepto manual si lo hay), nunca
de lo que dejó una ejecución anterior de las reglas, y solo ``display_concept`` ve el
concepto fijado por reglas anteriores de la misma pasada. Los campos con origen ``manual``
no se tocan jamás. La categoría con origen ``ai`` (propuesta por la IA, sin revisar) cuenta
como «sin regla»: se conserva si ninguna regla fija categoría y, si alguna lo hace, la regla
manda (origen ``rule``).
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Protocol

from afm.db import services
from afm.db.connection import transaction, use_connection
from afm.db.models import Rule, Transaction
from afm.db.transactions import add_transaction_tag, get_transactions
from afm.i18n import tr

TEXT_FIELDS = ("original_concept", "display_concept")
FIELDS = (*TEXT_FIELDS, "amount", "account_id", "op_date_day")
TEXT_OPS = ("contains", "equals", "starts_with", "ends_with", "regex")
NUMBER_OPS = ("equals", "gt", "lt", "between")
OPS_BY_FIELD: dict[str, tuple[str, ...]] = {
    "original_concept": TEXT_OPS,
    "display_concept": TEXT_OPS,
    "amount": (*NUMBER_OPS, "is_expense", "is_income"),
    "account_id": ("equals",),
    "op_date_day": NUMBER_OPS,
}
ACTION_TYPES = ("set_concept", "set_category", "add_tags", "set_notes")
MATCH_MODES = ("all", "any")
REVERTIBLE_FIELDS = ("concept", "category", "notes")


class RuleValidationError(ValueError):
    """Regla no válida; `errors` contiene los mensajes (ya traducidos) para mostrar."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = list(errors)
        super().__init__("\n".join(self.errors))


# ------------------------------------------------------------------ texto
def normalize_text(text: object, case_sensitive: bool = False) -> str:
    """Quita tildes y espacios repetidos (y, salvo `case_sensitive`, mayúsculas)."""
    s = "" if text is None else str(text)
    if not case_sensitive:
        s = s.casefold()
    s = unicodedata.normalize("NFD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.split())


def _strip_accents(text: str) -> str:
    s = unicodedata.normalize("NFD", text)
    return unicodedata.normalize("NFC", "".join(c for c in s if not unicodedata.combining(c)))


@lru_cache(maxsize=512)
def _compile(pattern: str, case_sensitive: bool) -> re.Pattern[str]:
    return re.compile(_strip_accents(pattern), 0 if case_sensitive else re.IGNORECASE)


# ------------------------------------------------------------ validación
def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_rule(*, conditions: Sequence[dict[str, Any]], actions: Sequence[dict[str, Any]],
                  match_mode: str = "all", priority: int = 100) -> list[str]:
    """Devuelve los errores (traducidos) de la definición; lista vacía si es válida."""
    errors: list[str] = []
    if match_mode not in MATCH_MODES:
        errors.append(tr("Rules", "Modo de combinación no válido: {}").format(match_mode))
    if not _is_int(priority):
        errors.append(tr("Rules", "La prioridad debe ser un número entero"))
    if not conditions:
        errors.append(tr("Rules", "La regla necesita al menos una condición"))
    for i, cond in enumerate(conditions, 1):
        errors += [tr("Rules", "Condición {}: {}").format(i, e) for e in _condition_errors(cond)]
    if not actions:
        errors.append(tr("Rules", "La regla necesita al menos una acción"))
    for i, act in enumerate(actions, 1):
        errors += [tr("Rules", "Acción {}: {}").format(i, e) for e in _action_errors(act)]
    return errors


def _condition_errors(cond: dict[str, Any]) -> list[str]:
    fld, op, value = cond.get("field"), cond.get("op"), cond.get("value")
    if fld not in FIELDS:
        return [tr("Rules", "campo desconocido «{}»").format(fld)]
    if op not in OPS_BY_FIELD[fld]:
        return [tr("Rules", "el operador «{}» no se puede usar con el campo «{}»").format(op, fld)]
    if op in ("is_expense", "is_income"):
        return []
    if fld in TEXT_FIELDS:
        if not isinstance(value, str) or not value.strip():
            return [tr("Rules", "el texto a comparar no puede estar vacío")]
        if op == "regex":
            try:
                re.compile(_strip_accents(value))
            except re.error as e:
                if e.pos is None:
                    return [tr("Rules", "expresión regular no válida: {}").format(e.msg)]
                return [tr("Rules", "expresión regular no válida: {} (posición {})")
                        .format(e.msg, e.pos)]
            except (RecursionError, OverflowError):
                return [tr("Rules", "expresión regular demasiado compleja")]
        return []
    if op == "between":
        if (not isinstance(value, (list, tuple)) or len(value) != 2
                or not all(_is_int(v) for v in value)):
            return [tr("Rules", "«entre» necesita dos números enteros [mínimo, máximo]")]
        if value[0] > value[1]:
            return [tr("Rules", "el mínimo no puede ser mayor que el máximo")]
        return []
    if not _is_int(value):
        return [tr("Rules", "el valor debe ser un número entero (importes en céntimos)")]
    if fld == "op_date_day" and not 1 <= value <= 31:
        return [tr("Rules", "el día debe estar entre 1 y 31")]
    return []


def _action_errors(act: dict[str, Any]) -> list[str]:
    typ, value = act.get("type"), act.get("value")
    if typ not in ACTION_TYPES:
        return [tr("Rules", "acción desconocida «{}»").format(typ)]
    if typ == "set_concept" and (not isinstance(value, str) or not value.strip()):
        return [tr("Rules", "el concepto no puede estar vacío")]
    if typ == "set_notes" and not isinstance(value, str):
        return [tr("Rules", "las notas deben ser texto")]
    if typ == "set_category" and not _is_int(value):
        return [tr("Rules", "hay que indicar una categoría")]
    if typ == "add_tags" and (not isinstance(value, (list, tuple)) or not value
                              or not all(_is_int(v) for v in value)):
        return [tr("Rules", "hay que indicar al menos una etiqueta")]
    return []


def _check_references(conn: sqlite3.Connection, actions: Sequence[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    for act in actions:
        if act.get("type") == "set_category" and services.get_category(conn, act["value"]) is None:
            errors.append(tr("Rules", "La categoría {} no existe").format(act["value"]))
        elif act.get("type") == "add_tags":
            errors += [tr("Rules", "La etiqueta {} no existe").format(t)
                       for t in act["value"] if services.get_tag(conn, t) is None]
    return errors


# ------------------------------------------------------------ evaluación
class TxnLike(Protocol):
    """Lo que el motor lee de un movimiento (lo cumple `afm.db.models.Transaction`)."""

    account_id: int
    op_date: str
    amount_cents: int
    original_concept: str
    concept: str | None
    concept_source: str
    category_id: int | None
    category_source: str
    notes: str | None
    notes_source: str


@dataclass(slots=True)
class TxnView:
    """Movimiento aún sin guardar (p. ej. una fila de la vista previa de importación)."""

    account_id: int
    op_date: str
    amount_cents: int
    original_concept: str
    concept: str | None = None
    concept_source: str = "original"
    category_id: int | None = None
    category_source: str = "none"
    notes: str | None = None
    notes_source: str = "none"


@dataclass(slots=True)
class Changes:
    """Lo que las reglas fijan para un movimiento (`None` = ninguna regla toca ese campo)."""

    concept: str | None = None
    concept_rule_id: int | None = None
    category_id: int | None = None
    category_rule_id: int | None = None
    notes: str | None = None
    notes_rule_id: int | None = None
    tag_ids: list[int] = field(default_factory=list)
    matched_rule_ids: list[int] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.concept is not None or self.category_id is not None
                    or self.notes is not None or self.tag_ids)


def _num_matches(op: str, actual: int, value: Any) -> bool:
    if op == "equals":
        return actual == value
    if op == "gt":
        return actual > value
    if op == "lt":
        return actual < value
    return value[0] <= actual <= value[1]  # between


def _text_matches(op: str, text: str, value: str, case_sensitive: bool) -> bool:
    if op == "regex":
        try:
            return _compile(value, case_sensitive).search(
                normalize_text(text, case_sensitive=True)) is not None
        except (re.error, RecursionError, OverflowError):
            return False  # regla guardada sin validar: no coincide, no rompe la importación
    a, b = normalize_text(text, case_sensitive), normalize_text(value, case_sensitive)
    if op == "contains":
        return b in a
    if op == "equals":
        return a == b
    if op == "starts_with":
        return a.startswith(b)
    return a.endswith(b)  # ends_with


def _condition_matches(cond: dict[str, Any], txn: TxnLike, display: str) -> bool:
    fld, op, value = cond.get("field"), cond.get("op"), cond.get("value")
    try:
        if fld in TEXT_FIELDS:
            text = txn.original_concept if fld == "original_concept" else display
            return _text_matches(op, text, value, bool(cond.get("case_sensitive", False)))
        if fld == "amount":
            if op == "is_expense":
                return txn.amount_cents < 0
            if op == "is_income":
                return txn.amount_cents > 0
            return _num_matches(op, abs(txn.amount_cents), value)
        if fld == "account_id":
            return txn.account_id == value
        if fld == "op_date_day":
            return _num_matches(op, int(txn.op_date[8:10]), value)
    except (TypeError, ValueError, IndexError):
        return False  # definición corrupta
    return False


def rule_matches(rule: Rule, txn: TxnLike, display: str | None = None) -> bool:
    """¿Cumple el movimiento las condiciones de la regla (esté o no activa)?"""
    if display is None:
        display = txn.concept if txn.concept_source == "manual" and txn.concept \
            else txn.original_concept
    results = (_condition_matches(c, txn, display) for c in rule.conditions)
    if not rule.conditions:
        return False
    return all(results) if rule.match_mode == "all" else any(results)


def sort_rules(rules: Iterable[Rule]) -> list[Rule]:
    return sorted(rules, key=lambda r: (r.priority, r.id))


def evaluate(txn: TxnLike, rules: Iterable[Rule]) -> Changes:
    """Resultado de aplicar las reglas activas a `txn`, sin tocar la BD."""
    ch = Changes()
    manual_concept = txn.concept_source == "manual"
    display = txn.concept if manual_concept and txn.concept else txn.original_concept
    for rule in sort_rules(rules):
        if not rule.enabled or not rule_matches(rule, txn, display):
            continue
        ch.matched_rule_ids.append(rule.id)
        for act in rule.actions:
            typ, value = act.get("type"), act.get("value")
            if typ == "set_concept":
                if not manual_concept and ch.concept is None and value:
                    ch.concept, ch.concept_rule_id, display = value, rule.id, value
            elif typ == "set_category":
                if (txn.category_source != "manual" and ch.category_id is None
                        and value is not None):
                    ch.category_id, ch.category_rule_id = value, rule.id
            elif typ == "set_notes":
                if txn.notes_source != "manual" and ch.notes is None and value:
                    ch.notes, ch.notes_rule_id = value, rule.id
            elif typ == "add_tags":
                ch.tag_ids += [t for t in value or () if t not in ch.tag_ids]
        if rule.stop_processing:
            break
    return ch


# ------------------------------------------------------- acceso a la BD
def _active_rules(conn: sqlite3.Connection, *, extra: Rule | None = None) -> list[Rule]:
    """Reglas activas con las acciones que apuntan a categorías/etiquetas borradas filtradas.

    Si se da `extra` (una regla en borrador o editada sin guardar) sustituye a la de su id o se
    añade al final.
    """
    rules = [r for r in services.list_rules(conn) if extra is None or r.id != extra.id]
    if extra is not None:
        rules.append(extra)
    cats = {c.id for c in services.list_categories(conn, include_archived=True)}
    tags = {t.id for t in services.list_tags(conn)}
    clean: list[Rule] = []
    for r in rules:
        if not r.enabled:
            continue
        acts: list[dict[str, Any]] = []
        for a in r.actions:
            if a.get("type") == "set_category" and a.get("value") not in cats:
                continue
            if a.get("type") == "add_tags":
                a = {**a, "value": [t for t in a.get("value") or () if t in tags]}
            acts.append(a)
        clean.append(Rule(r.id, r.name, r.enabled, r.priority, r.match_mode, r.conditions, acts,
                          r.stop_processing, r.created_at))
    return clean


def _now_sql() -> str:
    return "strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')"


def _write_changes(conn: sqlite3.Connection, txn: Transaction, ch: Changes) -> bool:
    """Deja el movimiento como mandan las reglas (`ch`), respetando lo manual.

    Los campos con origen ``rule`` que `ch` ya no fija vuelven a su valor original. Devuelve
    True si algo cambió.
    """
    sets: list[str] = []
    args: list[Any] = []

    def field_update(col: str, cur_src: str, cur_val: Any, cur_rule: int | None,
                     new_val: Any, new_rule: int | None, none_src: str, src_col: str,
                     rule_col: str) -> None:
        if cur_src == "manual":
            return
        if new_val is not None:
            target = (new_val, "rule", new_rule)
        elif cur_src == "rule":
            target = (None, none_src, None)
        else:
            return
        if target != (cur_val, cur_src, cur_rule):
            sets.extend([f"{col} = ?", f"{src_col} = ?", f"{rule_col} = ?"])
            args.extend(target)

    field_update("concept", txn.concept_source, txn.concept, txn.concept_rule_id,
                 ch.concept, ch.concept_rule_id, "original", "concept_source", "concept_rule_id")
    field_update("category_id", txn.category_source, txn.category_id, txn.category_rule_id,
                 ch.category_id, ch.category_rule_id, "none", "category_source",
                 "category_rule_id")
    field_update("notes", txn.notes_source, txn.notes, txn.notes_rule_id,
                 ch.notes, ch.notes_rule_id, "none", "notes_source", "notes_rule_id")
    changed = bool(sets)
    if sets:
        conn.execute(f"UPDATE transactions SET {', '.join(sets)}, updated_at = {_now_sql()} "
                     "WHERE id = ?", [*args, txn.id])

    current_rule_tags = {t.id for t in txn.tags if t.source == "rule"}
    wanted = set(ch.tag_ids)
    for tag_id in current_rule_tags - wanted:
        conn.execute("DELETE FROM transaction_tags WHERE transaction_id = ? AND tag_id = ? "
                     "AND source = 'rule'", (txn.id, tag_id))
        changed = True
    current_all = {t.id for t in txn.tags}
    for tag_id in wanted - current_all:
        add_transaction_tag(conn, txn.id, tag_id, source="rule")
        changed = True
    return changed


def _recompute(conn: sqlite3.Connection, txns: Iterable[Transaction], rules: list[Rule]) -> int:
    """Reevalúa y guarda los movimientos con `rules`. Devuelve cuántos cambiaron."""
    n = 0
    for tx in txns:
        if _write_changes(conn, tx, evaluate(tx, rules)):
            n += 1
    return n


def apply_changes(conn: sqlite3.Connection, tx_id: int, changes: Changes) -> bool:
    """Guarda en un movimiento ya insertado el resultado de `evaluate` (lo usa la importación)."""
    txs = get_transactions(conn, [tx_id])
    return bool(txs) and _write_changes(conn, txs[0], changes)


# ------------------------------------------------------------ importación
def apply_on_import(rows: Iterable[Any], account_id: int, *,
                    conn: sqlite3.Connection | None = None) -> None:
    """Calcula `row.rule_result` (un `Changes`) de las filas nuevas (y duplicados forzados) de la vista previa.

    `rows` son `PreviewRow` (tienen `.parsed`, `.status` y `.rule_result`). No escribe en la BD:
    `commit_import` guarda el resultado junto con el movimiento.
    """
    with use_connection(conn) as c:
        rules = _active_rules(c)
        for row in rows:
            if row.status != "new" and not (row.status == "duplicate"
                                            and getattr(row, "force", False)):
                continue
            p = row.parsed
            row.rule_result = evaluate(
                TxnView(account_id, p.op_date, p.amount_cents, p.original_concept), rules)


# ---------------------------------------------------------- retroactivo
@dataclass(frozen=True, slots=True)
class TxnState:
    """Campos editables de un movimiento que pueden cambiar las reglas."""

    concept: str  # el que se muestra
    category_id: int | None
    notes: str | None
    tag_ids: tuple[int, ...]


def _state(tx: Transaction) -> TxnState:
    return TxnState(tx.display_concept, tx.category_id, tx.notes,
                    tuple(sorted(t.id for t in tx.tags)))


def _projected(tx: Transaction, ch: Changes) -> TxnState:
    """Estado que tendría `tx` tras aplicar `ch` (lo manual se conserva; la categoría de la IA,
    solo si ninguna regla fija otra)."""
    if tx.concept_source == "manual":
        concept = tx.display_concept
    else:
        concept = ch.concept if ch.concept is not None else tx.original_concept
    if tx.category_source == "manual" or (tx.category_source == "ai" and ch.category_id is None):
        category = tx.category_id  # lo manual se queda; lo de la IA, si ninguna regla lo fija
    else:
        category = ch.category_id
    notes = tx.notes if tx.notes_source == "manual" else ch.notes
    tags = {t.id for t in tx.tags if t.source == "manual"} | set(ch.tag_ids)
    return TxnState(concept, category, notes, tuple(sorted(tags)))


def preview_retroactive(rule: Rule, *, conn: sqlite3.Connection | None = None
                        ) -> list[tuple[Transaction, TxnState, TxnState]]:
    """Movimientos existentes que la regla cambiaría: ``(movimiento, antes, después)``.

    `rule` puede ser un borrador sin guardar (id 0) o una regla guardada con cambios sin
    guardar; "después" tiene en cuenta el resto de reglas activas y sus prioridades.
    """
    with use_connection(conn) as c:
        rules = _active_rules(c, extra=rule)
        out: list[tuple[Transaction, TxnState, TxnState]] = []
        for tx in get_transactions(c):
            ch = evaluate(tx, rules)
            if rule.id not in ch.matched_rule_ids:
                continue
            before, after = _state(tx), _projected(tx, ch)
            if before != after:
                out.append((tx, before, after))
        return out


def apply_retroactive(rule: Rule, txn_ids: Iterable[int], *,
                      conn: sqlite3.Connection | None = None) -> int:
    """Aplica la regla (guardada en la BD) a los movimientos indicados.

    Reevalúa esos movimientos con todas las reglas activas. Devuelve cuántos cambiaron.
    """
    with use_connection(conn) as c, transaction(c):
        if services.get_rule(c, rule.id) is None:
            raise ValueError(tr("Rules", "La regla no está guardada"))
        return _recompute(c, get_transactions(c, list(txn_ids)), _active_rules(c))


def recompute_all(*, conn: sqlite3.Connection | None = None) -> int:
    """Deshace todo lo que hicieron las reglas y las vuelve a aplicar desde cero.

    Los campos con origen ``rule`` vuelven a su valor original, se quitan las etiquetas con
    source ``rule`` y se reaplican las reglas activas (la categoría de la IA se conserva salvo
    que una regla fije otra). Devuelve cuántos movimientos quedan modificados por alguna regla.
    """
    with use_connection(conn) as c, transaction(c):
        c.execute("DELETE FROM transaction_tags WHERE source = 'rule'")
        c.execute(
            "UPDATE transactions SET "
            "concept = CASE WHEN concept_source = 'rule' THEN NULL ELSE concept END, "
            "concept_rule_id = CASE WHEN concept_source = 'rule' THEN NULL ELSE concept_rule_id END, "
            "concept_source = CASE WHEN concept_source = 'rule' THEN 'original' "
            "ELSE concept_source END, "
            "category_id = CASE WHEN category_source = 'rule' THEN NULL ELSE category_id END, "
            "category_rule_id = CASE WHEN category_source = 'rule' THEN NULL "
            "ELSE category_rule_id END, "
            "category_source = CASE WHEN category_source = 'rule' THEN 'none' "
            "ELSE category_source END, "
            "notes = CASE WHEN notes_source = 'rule' THEN NULL ELSE notes END, "
            "notes_rule_id = CASE WHEN notes_source = 'rule' THEN NULL ELSE notes_rule_id END, "
            "notes_source = CASE WHEN notes_source = 'rule' THEN 'none' ELSE notes_source END "
            "WHERE concept_source = 'rule' OR category_source = 'rule' OR notes_source = 'rule'")
        rules = _active_rules(c)
        touched = 0
        for tx in get_transactions(c):
            ch = evaluate(tx, rules)
            if ch:
                touched += 1
            _write_changes(c, tx, ch)
        return touched


def revert_to_original(tx_id: int, fields: Iterable[str], *,
                       conn: sqlite3.Connection | None = None) -> None:
    """Quita las anulaciones (manuales o de reglas) de `fields`: ``concept``, ``category``
    y/o ``notes``. El concepto vuelve al original del banco.

    Se queda así hasta que se vuelvan a aplicar las reglas (recálculo o edición de la regla).
    """
    fields = list(fields)
    bad = [f for f in fields if f not in REVERTIBLE_FIELDS]
    if bad:
        raise ValueError(tr("Rules", "Campo no reversible: {}").format(", ".join(bad)))
    sets = []
    if "concept" in fields:
        sets.append("concept = NULL, concept_source = 'original', concept_rule_id = NULL")
    if "category" in fields:
        sets.append("category_id = NULL, category_source = 'none', category_rule_id = NULL")
    if "notes" in fields:
        sets.append("notes = NULL, notes_source = 'none', notes_rule_id = NULL")
    if not sets:
        return
    with use_connection(conn) as c:
        c.execute(f"UPDATE transactions SET {', '.join(sets)}, updated_at = {_now_sql()} "
                  "WHERE id = ?", (tx_id,))


# ------------------------------------------------- crear, editar y borrar
def _validated(conn: sqlite3.Connection, *, conditions: Sequence[dict[str, Any]],
               actions: Sequence[dict[str, Any]], match_mode: str, priority: int) -> None:
    errors = validate_rule(conditions=conditions, actions=actions, match_mode=match_mode,
                           priority=priority)
    if not errors:
        errors = _check_references(conn, actions)
    if errors:
        raise RuleValidationError(errors)


def create_rule(name: str, *, conditions: list[dict[str, Any]], actions: list[dict[str, Any]],
                match_mode: str = "all", priority: int = 100, enabled: bool = True,
                stop_processing: bool = False, conn: sqlite3.Connection | None = None) -> Rule:
    """Valida y guarda una regla. No toca movimientos ya existentes (usa la vista previa
    retroactiva para eso). Lanza `RuleValidationError` si no es válida."""
    with use_connection(conn) as c:
        _validated(c, conditions=conditions, actions=actions, match_mode=match_mode,
                   priority=priority)
        return services.create_rule(c, name, conditions=conditions, actions=actions,
                                    match_mode=match_mode, priority=priority, enabled=enabled,
                                    stop_processing=stop_processing)


def _affected_ids(conn: sqlite3.Connection, rule: Rule) -> list[int]:
    """Movimientos que la regla ha tocado o que cumplen su definición (esté activa o no)."""
    ids = {r[0] for r in conn.execute(
        "SELECT id FROM transactions WHERE concept_rule_id = ?1 OR category_rule_id = ?1 "
        "OR notes_rule_id = ?1", (rule.id,))}
    probe = Rule(rule.id, rule.name, True, rule.priority, rule.match_mode, rule.conditions,
                 rule.actions, rule.stop_processing, rule.created_at)
    ids.update(tx.id for tx in get_transactions(conn) if rule_matches(probe, tx))
    return sorted(ids)


def update_rule(rule: Rule, *, conn: sqlite3.Connection | None = None) -> int:
    """Valida y guarda la regla editada y recalcula los movimientos que afectaba.

    Se recalculan los que la regla había tocado o cumplían su definición anterior (con todas
    las reglas activas), de modo que ya no queda nada de lo que dejó la versión antigua. Los
    movimientos que solo cumplen la nueva definición no se tocan: para eso está la vista
    previa retroactiva. Devuelve cuántos movimientos cambiaron.
    """
    with use_connection(conn) as c, transaction(c):
        old = services.get_rule(c, rule.id)
        if old is None:
            raise ValueError(tr("Rules", "La regla no existe"))
        _validated(c, conditions=rule.conditions, actions=rule.actions,
                   match_mode=rule.match_mode, priority=rule.priority)
        affected = _affected_ids(c, old)
        services.update_rule(c, rule)
        return _recompute(c, get_transactions(c, affected), _active_rules(c))


def delete_rule(rule_id: int, *, conn: sqlite3.Connection | None = None) -> int:
    """Borra la regla y recalcula los movimientos afectados. Devuelve cuántos cambiaron."""
    with use_connection(conn) as c, transaction(c):
        old = services.get_rule(c, rule_id)
        if old is None:
            return 0
        affected = _affected_ids(c, old)
        services.delete_rule(c, rule_id)
        return _recompute(c, get_transactions(c, affected), _active_rules(c))


def rule_effect_counts(*, conn: sqlite3.Connection | None = None) -> dict[int, int]:
    """Movimientos que cada regla ha tocado ahora mismo (concepto, categoría o notas)."""
    with use_connection(conn) as c:
        counts: dict[int, int] = {}
        for r in c.execute(
                "SELECT rule_id, COUNT(DISTINCT id) FROM ("
                "SELECT id, concept_rule_id AS rule_id FROM transactions "
                "UNION ALL SELECT id, category_rule_id FROM transactions "
                "UNION ALL SELECT id, notes_rule_id FROM transactions) "
                "WHERE rule_id IS NOT NULL GROUP BY rule_id"):
            counts[r[0]] = r[1]
        return counts


def reorder_rules(rule_ids: Sequence[int], *, conn: sqlite3.Connection | None = None) -> int:
    """Da prioridad 10, 20, 30… a las reglas en el orden indicado y recalcula todo.

    Cambiar el orden puede cambiar qué regla gana, así que se rehacen los efectos de las
    reglas. Devuelve cuántos movimientos quedan modificados por alguna regla.
    """
    with use_connection(conn) as c:
        with transaction(c):
            for i, rid in enumerate(rule_ids, 1):
                c.execute("UPDATE rules SET priority = ? WHERE id = ?", (i * 10, rid))
        return recompute_all(conn=c)


# -------------------------------------------------------------- sugerencia
_SEP = "\x00"
_NOISE = [
    # fechas: 31/12/2024, 31-12-24, 2024-12-31, 31.12.2024 y 31/12
    r"(?<!\d)\d{4}[/\-.]\d{1,2}[/\-.]\d{1,2}(?!\d)",
    r"(?<!\d)\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}(?!\d)",
    r"(?<![\d/])\d{1,2}/\d{1,2}(?![\d/])",
    # horas
    r"(?<!\d)\d{1,2}:\d{2}(?::\d{2})?(?!\d)",
    # tarjetas: 5402XXXXXXXX1234, XXXX1234, **** 1234, *1234
    r"(?<![\w*])\d{0,6}[Xx*]{3,}[\dXx*]*\d{2,4}(?!\d)",
    r"(?<![\w*])\d{4}(?:[ \-]\d{4}){3}(?!\d)",
    r"\*+\s?\d{2,4}(?!\d)",
    # referencias largas (6+ dígitos, con prefijo de letras opcional: IBAN, REF...)
    r"(?<![\w])[A-Za-z]{0,3}\d{6,}[A-Za-z0-9]*",
    # importes: 1.234,56 EUR · 12,50 · -12.5€ · 50 EUR
    r"(?<![\w.,])[-+]?\d{1,3}(?:\.\d{3})+,\d{2}(?!\d)\s?(?:EUR|€)?",
    r"(?<![\w.,])[-+]?\d+[.,]\d{1,2}(?!\d)\s?(?:EUR|€)?",
    r"(?<![\w.,])\d+\s?(?:EUR|€)(?!\w)",
]
_NOISE_RE = [re.compile(p) for p in _NOISE]
_TRAILING_LABEL = re.compile(
    r"\s*\b(?:ref(?:erencia)?|n[úu]m(?:ero)?|nro|id|mandato|operaci[óo]n)\b[.:\-\s]*$",
    re.IGNORECASE)
_EDGE_PUNCT = " \t.,;:-_/*#()"


@dataclass(slots=True)
class RuleSuggestion:
    name: str
    pattern: str
    conditions: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    concept: str  # concepto actual del movimiento
    category_id: int | None  # categoría actual del movimiento


def clean_pattern(concept: str) -> str:
    """Parte estable de un concepto bancario, sin fechas, tarjetas, referencias ni importes.

    Como el patrón se usa con «contiene», tiene que ser un fragmento contiguo del concepto:
    lo variable parte el texto en trozos y se elige el que más letras tiene (a igualdad, el
    último, donde suele estar el comercio). Si no queda nada útil se devuelve el concepto
    completo con los espacios normalizados.
    """
    text = concept
    for rx in _NOISE_RE:
        text = rx.sub(_SEP, text)
    best, best_letters = "", 2
    for seg in text.split(_SEP):
        seg = " ".join(seg.split()).strip(_EDGE_PUNCT)
        seg = _TRAILING_LABEL.sub("", seg).strip(_EDGE_PUNCT)
        letters = sum(ch.isalpha() for ch in seg)
        if letters >= best_letters:
            best, best_letters = seg, letters
    full = " ".join(concept.split())
    if not best or normalize_text(best) not in normalize_text(concept):
        return full
    return best


def suggest_rule_from_transaction(txn: Transaction) -> RuleSuggestion:
    """Propone una regla «el concepto original contiene …» a partir de un movimiento.

    Sugiere el concepto y la categoría actuales del movimiento como acciones (el concepto solo
    si difiere del original del banco, porque si no la regla no cambiaría nada).
    """
    pattern = clean_pattern(txn.original_concept)
    conditions = [{"field": "original_concept", "op": "contains", "value": pattern,
                   "case_sensitive": False}]
    actions: list[dict[str, Any]] = []
    concept = txn.display_concept
    if normalize_text(concept) != normalize_text(txn.original_concept):
        actions.append({"type": "set_concept", "value": concept})
    if txn.category_id is not None:
        actions.append({"type": "set_category", "value": txn.category_id})
    return RuleSuggestion(tr("Rules", "Concepto contiene «{}»").format(pattern), pattern,
                          conditions, actions, concept, txn.category_id)


# ------------------------------------------------------------- búsqueda
def text_condition(pattern: str, *, regex: bool = False, case_sensitive: bool = False
                   ) -> dict[str, Any]:
    """Condición «el concepto original contiene / casa con `pattern`»."""
    return {"field": "original_concept", "op": "regex" if regex else "contains",
            "value": pattern.strip(), "case_sensitive": case_sensitive}


def find_matching_transactions(pattern: str, *, regex: bool = False, case_sensitive: bool = False,
                               conn: sqlite3.Connection | None = None) -> list[Transaction]:
    """Movimientos existentes cuyo concepto original cumple el texto o la expresión regular.

    Usa exactamente la misma comparación que una regla (sin tildes, sin distinguir mayúsculas
    salvo `case_sensitive`), de modo que lo que se encuentra es lo que una regla con ese patrón
    cogería. Ordenados del más reciente al más antiguo. Lanza `RuleValidationError` si el
    patrón está vacío o la expresión regular no es válida.
    """
    cond = text_condition(pattern, regex=regex, case_sensitive=case_sensitive)
    errors = _condition_errors(cond)
    if errors:
        raise RuleValidationError(errors)
    probe = Rule(0, "", True, 100, "all", [cond], [], False, "")
    with use_connection(conn) as c:
        found = [tx for tx in get_transactions(c) if rule_matches(probe, tx)]
    found.sort(key=lambda t: (t.op_date, t.id), reverse=True)
    return found
