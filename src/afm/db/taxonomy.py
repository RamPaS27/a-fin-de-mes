"""Operaciones compuestas sobre categorías y etiquetas: uso, fusión y borrado con reasignación.

Las reglas guardan ids de categoría (`set_category`) y de etiqueta (`add_tags`) dentro de su
JSON; aquí se reescriben junto con los movimientos para que nada quede apuntando a un id que
ya no existe. Todas las funciones son atómicas.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from afm.db import services
from afm.db.connection import transaction
from afm.db.models import Category, Rule

_NOW = "strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')"


@dataclass(frozen=True, slots=True)
class Usage:
    """Cuántos movimientos, reglas y gastos fijos usan una categoría o etiqueta."""

    transactions: int
    rules: int
    fixed_items: int = 0  # solo las categorías (las etiquetas no se usan en gastos fijos)

    @property
    def in_use(self) -> bool:
        return bool(self.transactions or self.rules or self.fixed_items)


# ---------------------------------------------------------------- reglas
def _rules_using_category(rules: list[Rule], category_id: int) -> list[Rule]:
    return [r for r in rules if any(a.get("type") == "set_category" and a.get("value") == category_id
                                    for a in r.actions)]


def _rules_using_tag(rules: list[Rule], tag_id: int) -> list[Rule]:
    return [r for r in rules if any(a.get("type") == "add_tags" and tag_id in (a.get("value") or ())
                                    for a in r.actions)]


def _rewrite_tag_actions(actions: list[dict[str, Any]], old: int, new: int | None
                         ) -> list[dict[str, Any]]:
    """Sustituye (o quita, si `new` es None) la etiqueta `old`; descarta acciones que se queden vacías."""
    out: list[dict[str, Any]] = []
    for a in actions:
        if a.get("type") == "add_tags" and old in (a.get("value") or ()):
            ids = [new if t == old else t for t in a["value"]]
            ids = [t for t in dict.fromkeys(ids) if t is not None]
            if not ids:
                continue
            a = {**a, "value": ids}
        out.append(a)
    return out


# -------------------------------------------------------------- categorías
def category_usage(conn: sqlite3.Connection) -> dict[int, Usage]:
    """Uso de cada categoría (por id): movimientos con esa categoría (en el propio movimiento o
    en alguna de sus partes; cada movimiento cuenta una vez), reglas que la asignan y gastos
    fijos (activos o no) que la tienen."""
    counts = {r[0]: r[1] for r in conn.execute(
        "SELECT category_id, COUNT(DISTINCT tx_id) FROM ("
        "SELECT category_id, id AS tx_id FROM transactions WHERE category_id IS NOT NULL "
        "UNION ALL SELECT category_id, transaction_id FROM transaction_splits "
        "WHERE category_id IS NOT NULL) GROUP BY category_id")}
    fixed = {r[0]: r[1] for r in conn.execute(
        "SELECT category_id, COUNT(*) FROM fixed_items WHERE category_id IS NOT NULL "
        "GROUP BY category_id")}
    rules = services.list_rules(conn)
    return {c.id: Usage(counts.get(c.id, 0), len(_rules_using_category(rules, c.id)),
                        fixed.get(c.id, 0))
            for c in services.list_categories(conn, include_archived=True)}


def descendant_ids(conn: sqlite3.Connection, category_id: int) -> set[int]:
    """Ids de todas las categorías que cuelgan (directa o indirectamente) de `category_id`."""
    children: dict[int | None, list[int]] = {}
    for c in services.list_categories(conn, include_archived=True):
        children.setdefault(c.parent_id, []).append(c.id)
    out: set[int] = set()
    stack = [category_id]
    while stack:
        for child in children.get(stack.pop(), ()):
            if child not in out:
                out.add(child)
                stack.append(child)
    return out


def check_parent(conn: sqlite3.Connection, category_id: int, parent_id: int | None) -> None:
    """Lanza ValueError si poner `parent_id` como padre crearía un ciclo o un tercer nivel."""
    if parent_id is not None and (parent_id == category_id
                                  or parent_id in descendant_ids(conn, category_id)):
        raise ValueError("Una categoría no puede colgar de sí misma ni de una hija suya")
    services.check_max_depth(conn, category_id, parent_id)


def family_ids(categories: list[Category], category_id: int) -> set[int]:
    """La categoría y sus subcategorías."""
    return {category_id} | {c.id for c in categories if c.parent_id == category_id}


def category_label(category: Category, by_id: dict[int, Category]) -> str:
    """«Padre › Hija» para subcategorías; el nombre a secas para las principales."""
    parent = by_id.get(category.parent_id) if category.parent_id is not None else None
    return f"{parent.name} › {category.name}" if parent else category.name


def _name_key(c: Category) -> tuple[str, int]:
    return (c.name.casefold(), c.id)


def ordered_categories(categories: list[Category]) -> list[Category]:
    """Cada principal por nombre con sus subcategorías debajo (también por nombre).

    Las huérfanas o con un padre que falta cuentan como principales."""
    ids = {c.id for c in categories}
    kids: dict[int, list[Category]] = {}
    roots: list[Category] = []
    for c in categories:
        if c.parent_id is not None and c.parent_id in ids and c.parent_id != c.id:
            kids.setdefault(c.parent_id, []).append(c)
        else:
            roots.append(c)
    out: list[Category] = []
    for r in sorted(roots, key=_name_key):
        out.append(r)
        out.extend(sorted(kids.get(r.id, ()), key=_name_key))
    return out


def _move_children_up(conn: sqlite3.Connection, category_id: int) -> None:
    """Las hijas de `category_id` pasan a principales (así nunca hay tres niveles)."""
    conn.execute("UPDATE categories SET parent_id = NULL WHERE parent_id = ?", (category_id,))


def merge_categories(conn: sqlite3.Connection, source_id: int, target_id: int) -> int:
    """Reasigna movimientos, partes de movimientos divididos, reglas y gastos fijos de
    `source_id` a `target_id` y borra la origen.

    Las hijas de la origen pasan a principales. Se conserva el origen (manual/regla) de cada
    asignación. Devuelve cuántos movimientos se reasignaron (en sí mismos o en sus partes; cada
    uno cuenta una vez).
    """
    if source_id == target_id:
        raise ValueError("No se puede fusionar una categoría consigo misma")
    if services.get_category(conn, source_id) is None or services.get_category(conn, target_id) is None:
        raise ValueError("La categoría no existe")
    with transaction(conn):
        # Los movimientos con la categoría o con alguna parte en ella (se tocan todos para
        # contarlos y actualizar `updated_at`; la categoría solo cambia si era la origen).
        moved = conn.execute(
            "UPDATE transactions SET "
            "category_id = CASE WHEN category_id = ?1 THEN ?2 ELSE category_id END, "
            f"updated_at = {_NOW} WHERE category_id = ?1 OR id IN "
            "(SELECT transaction_id FROM transaction_splits WHERE category_id = ?1)",
            (source_id, target_id)).rowcount
        conn.execute("UPDATE transaction_splits SET category_id = ? WHERE category_id = ?",
                     (target_id, source_id))
        conn.execute("UPDATE fixed_items SET category_id = ? WHERE category_id = ?",
                     (target_id, source_id))
        for rule in _rules_using_category(services.list_rules(conn), source_id):
            rule.actions = [{**a, "value": target_id}
                            if a.get("type") == "set_category" and a.get("value") == source_id else a
                            for a in rule.actions]
            services.update_rule(conn, rule)
        # Las hijas de la origen (el destino puede ser una de ellas) pasan a principales.
        _move_children_up(conn, source_id)
        services.delete_category(conn, source_id)
    return moved


def delete_category(conn: sqlite3.Connection, category_id: int, *,
                    reassign_to: int | None = None) -> int:
    """Borra una categoría. Si tiene movimientos, reglas o gastos fijos hay que dar `reassign_to`
    (ValueError si no). Devuelve cuántos movimientos se reasignaron."""
    usage = category_usage(conn).get(category_id)
    if usage is None:
        raise ValueError("La categoría no existe")
    if usage.in_use:
        if reassign_to is None:
            raise ValueError("La categoría está en uso: elige una categoría de destino")
        return merge_categories(conn, category_id, reassign_to)
    with transaction(conn):
        _move_children_up(conn, category_id)
        services.delete_category(conn, category_id)
    return 0


# --------------------------------------------------------------- etiquetas
def tag_usage(conn: sqlite3.Connection) -> dict[int, Usage]:
    """Uso de cada etiqueta (por id): movimientos etiquetados y reglas que la añaden."""
    counts = {r[0]: r[1] for r in conn.execute(
        "SELECT tag_id, COUNT(*) FROM transaction_tags GROUP BY tag_id")}
    rules = services.list_rules(conn)
    return {t.id: Usage(counts.get(t.id, 0), len(_rules_using_tag(rules, t.id)))
            for t in services.list_tags(conn)}


def merge_tags(conn: sqlite3.Connection, source_id: int, target_id: int) -> int:
    """Pasa los usos de la etiqueta `source_id` a `target_id` y borra la origen.

    Si un movimiento tenía las dos queda con una (y manual si alguna lo era). Devuelve cuántos
    movimientos tenían la etiqueta origen.
    """
    if source_id == target_id:
        raise ValueError("No se puede fusionar una etiqueta consigo misma")
    if services.get_tag(conn, source_id) is None or services.get_tag(conn, target_id) is None:
        raise ValueError("La etiqueta no existe")
    with transaction(conn):
        rows = conn.execute("SELECT transaction_id, source FROM transaction_tags WHERE tag_id = ?",
                            (source_id,)).fetchall()
        for tx_id, source in rows:
            conn.execute(
                "INSERT INTO transaction_tags (transaction_id, tag_id, source) VALUES (?,?,?) "
                "ON CONFLICT(transaction_id, tag_id) DO UPDATE SET "
                "source = CASE WHEN excluded.source = 'manual' THEN 'manual' ELSE source END",
                (tx_id, target_id, source))
        for rule in _rules_using_tag(services.list_rules(conn), source_id):
            rule.actions = _rewrite_tag_actions(rule.actions, source_id, target_id)
            services.update_rule(conn, rule)
        services.delete_tag(conn, source_id)  # borra en cascada sus filas de transaction_tags
    return len(rows)


def delete_tag(conn: sqlite3.Connection, tag_id: int) -> None:
    """Borra la etiqueta, la quita de los movimientos y de las acciones de las reglas."""
    with transaction(conn):
        for rule in _rules_using_tag(services.list_rules(conn), tag_id):
            rule.actions = _rewrite_tag_actions(rule.actions, tag_id, None)
            services.update_rule(conn, rule)
        services.delete_tag(conn, tag_id)
