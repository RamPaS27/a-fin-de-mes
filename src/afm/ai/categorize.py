"""Pide a una IA la categoría de los movimientos que ninguna regla ha categorizado.

Privacidad: a la IA solo se envía el concepto, si es ingreso o gasto y los nombres (con la
naturaleza) de las categorías no archivadas. Nunca importes, fechas, cuentas ni IBAN.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from afm.ai.providers import AIError, Provider
from afm.db import services, transactions
from afm.db.connection import fold
from afm.db.models import Transaction
from afm.i18n import tr

MAX_CONCEPT_CHARS = 200

SYSTEM_PROMPT = (
    "Eres un asistente que clasifica movimientos bancarios de un particular en español. "
    "Recibirás un JSON con la lista de categorías posibles (nombre y naturaleza) y una lista de "
    "movimientos (id, concepto y tipo: «ingreso» o «gasto»). Para cada movimiento elige la "
    "categoría que mejor encaje, usando EXACTAMENTE uno de los nombres de la lista, o null si "
    "no hay ninguna razonable. Responde SOLO con un JSON del tipo "
    '[{"id": 1, "category": "Nombre"}, {"id": 2, "category": null}], sin explicaciones.'
)


@dataclass(slots=True)
class SuggestResult:
    """`candidates`: movimientos sin categoría considerados; `assigned`: los que han recibido
    categoría de la IA; `unmatched`: los que la IA no supo (o no pudo) categorizar."""
    candidates: int
    assigned: int
    unmatched: int
    error: str | None = None


@dataclass(slots=True)
class _Group:
    concept: str
    kind: str  # 'ingreso' | 'gasto'
    tx_ids: list[int]


def _group_candidates(txs: list[Transaction]) -> tuple[list[_Group], int]:
    """Agrupa por concepto normalizado y tipo. Devuelve (grupos, movimientos sin concepto)."""
    groups: dict[tuple[str, str], _Group] = {}
    blank = 0
    for t in txs:
        concept = " ".join((t.display_concept or "").split())[:MAX_CONCEPT_CHARS]
        if not concept:
            blank += 1
            continue
        kind = "ingreso" if t.amount_cents > 0 else "gasto"
        g = groups.setdefault((fold(concept), kind), _Group(concept, kind, []))
        g.tx_ids.append(t.id)
    return list(groups.values()), blank


def _parse_answer(text: str) -> dict[int, str | None]:
    """`{id: nombre | None}` a partir de la respuesta, con texto o bloques ```json alrededor."""
    decoder = json.JSONDecoder()
    data = None
    for i, ch in enumerate(text):
        if ch in "[{":
            try:
                data, _ = decoder.raw_decode(text, i)
            except ValueError:
                continue
            if isinstance(data, dict):  # p. ej. {"results": [...]}
                data = next((v for v in data.values() if isinstance(v, list)), None)
            if isinstance(data, list):
                break
            data = None
    if not isinstance(data, list):
        raise AIError(tr("AI", "No se entendió la respuesta de la IA."))
    out: dict[int, str | None] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            key = int(item.get("id"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        cat = item.get("category")
        out[key] = cat if isinstance(cat, str) else None
    return out


def suggest_categories(conn: sqlite3.Connection, *, tx_ids: list[int] | None = None,
                       import_id: int | None = None, provider: Provider,
                       batch_size: int = 40) -> SuggestResult:
    """Propone categorías para los movimientos sin categoría y sin origen (entre `tx_ids` o del
    lote `import_id`; sin ninguno, todos) y las guarda con origen «ai».

    Si falla un lote se conserva lo asignado por los anteriores y se devuelve el error.
    """
    txs = transactions.list_ai_candidates(conn, tx_ids=tx_ids, import_id=import_id)
    cats = services.list_categories(conn)  # no archivadas
    by_name: dict[str, int] = {}
    for c in cats:
        by_name.setdefault(fold(c.name), c.id)
    groups, blank = _group_candidates(txs)
    result = SuggestResult(len(txs), 0, blank)
    if not groups:
        return result
    if not cats:
        result.unmatched += sum(len(g.tx_ids) for g in groups)
        return result

    cat_list = [{"name": c.name, "nature": c.nature} for c in cats]
    size = max(1, batch_size)
    # Ningún SELECT/transacción queda abierto durante la llamada de red.
    for start in range(0, len(groups), size):
        batch = groups[start:start + size]
        payload = {
            "categories": cat_list,
            "items": [{"id": n, "concept": g.concept, "type": g.kind}
                      for n, g in enumerate(batch, 1)],
        }
        try:
            answer = _parse_answer(provider.complete(
                SYSTEM_PROMPT, json.dumps(payload, ensure_ascii=False)))
        except AIError as e:
            result.error = str(e)
            return result
        assignments: dict[int, int] = {}
        for n, g in enumerate(batch, 1):
            cat_id = by_name.get(fold(answer.get(n) or ""))
            if cat_id is None:
                result.unmatched += len(g.tx_ids)
            else:
                assignments.update(dict.fromkeys(g.tx_ids, cat_id))
        result.assigned += transactions.set_ai_categories(conn, assignments)
    return result


def test_connection(provider: Provider) -> None:
    """Lanza `AIError` si no se puede hablar con la IA."""
    reply = provider.complete("Responde solo con la palabra OK.", "OK")
    if not reply.strip():
        raise AIError(tr("AI", "La IA ha devuelto una respuesta vacía."))


test_connection.__test__ = False  # type: ignore[attr-defined]  # no es un test de pytest
