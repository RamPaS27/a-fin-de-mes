"""Textos legibles de las reglas: nombres de campos y operadores, y el resumen de una regla."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from afm.db.models import Rule
from afm.i18n import format_money, tr

_CTX = "RuleText"


def _t(text: str) -> str:
    return tr(_CTX, text)


def field_label(name: str) -> str:
    return {
        "original_concept": _t("Concepto original"),
        "display_concept": _t("Concepto mostrado"),
        "amount": _t("Importe"),
        "account_id": _t("Cuenta"),
        "op_date_day": _t("Día del mes"),
    }.get(name, name)


def op_label(name: str) -> str:
    return {
        "contains": _t("contiene"),
        "equals": _t("es igual a"),
        "starts_with": _t("empieza por"),
        "ends_with": _t("termina en"),
        "regex": _t("coincide con la regex"),
        "gt": _t("es mayor que"),
        "lt": _t("es menor que"),
        "between": _t("está entre"),
        "is_expense": _t("es un gasto"),
        "is_income": _t("es un ingreso"),
    }.get(name, name)


@dataclass(slots=True)
class Names:
    """Nombres de cuentas, categorías y etiquetas por id (para los resúmenes)."""

    accounts: dict[int, str] = field(default_factory=dict)
    categories: dict[int, str] = field(default_factory=dict)
    tags: dict[int, str] = field(default_factory=dict)


def _subject(fld: str) -> str:
    return {
        "original_concept": _t("el concepto"),
        "display_concept": _t("el concepto mostrado"),
        "amount": _t("el importe"),
        "account_id": _t("la cuenta"),
        "op_date_day": _t("el día del mes"),
    }.get(fld, fld)


def condition_text(cond: dict[str, Any], names: Names) -> str:
    fld, op, value = cond.get("field"), cond.get("op"), cond.get("value")
    subject = _subject(str(fld))
    if op in ("is_expense", "is_income"):
        return _t("el movimiento {}").format(op_label(op))
    if fld == "amount":
        if op == "between" and isinstance(value, (list, tuple)) and len(value) == 2:
            shown = _t("{} y {}").format(format_money(value[0]), format_money(value[1]))
        else:
            shown = format_money(value) if isinstance(value, int) else str(value)
        return f"{subject} {op_label(op)} {shown}"
    if fld == "account_id":
        shown = names.accounts.get(value, str(value))
        return f"{subject} {op_label(op)} «{shown}»"
    if op == "between" and isinstance(value, (list, tuple)) and len(value) == 2:
        return "{} {} {}".format(subject, op_label(op), _t("{} y {}").format(*value))
    if fld in ("original_concept", "display_concept"):
        return f'{subject} {op_label(op)} "{value}"'
    return f"{subject} {op_label(op)} {value}"


def action_text(act: dict[str, Any], names: Names) -> str:
    typ, value = act.get("type"), act.get("value")
    if typ == "set_concept":
        return _t('concepto "{}"').format(value)
    if typ == "set_category":
        return _t("categoría {}").format(names.categories.get(value, "?"))
    if typ == "add_tags":
        return _t("etiquetas {}").format(
            ", ".join(names.tags.get(t, "?") for t in value or ()))
    if typ == "set_notes":
        return _t('notas "{}"').format(value)
    return str(typ)


def summarize_rule(rule: Rule, names: Names) -> str:
    """«Si el concepto contiene "X" → concepto "Y", categoría Z»."""
    joiner = _t(" y ") if rule.match_mode == "all" else _t(" o ")
    conds = joiner.join(condition_text(c, names) for c in rule.conditions)
    acts = ", ".join(action_text(a, names) for a in rule.actions)
    text = _t("Si {} → {}").format(conds, acts)
    if rule.stop_processing:
        text += _t(" (y no sigue con las demás reglas)")
    return text
