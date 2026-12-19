"""Propuesta automática de columnas, firma de cabecera y aplicación de un mapeo a una rejilla.

Sin interfaz: solo `afm.i18n.tr` para los avisos traducibles. Los índices de fila y de columna
son 0-based sobre `Grid.rows`. Las fechas resultantes son texto ISO y el dinero, céntimos enteros.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any

from afm.i18n import tr
from afm.importing.parsing import (
    detect_date_format,
    detect_number_format,
    parse_amount,
    parse_date,
)
from afm.importing.readers import Cell, Grid

ROLES = (
    "op_date", "value_date", "concept", "amount", "debit", "credit", "balance", "currency",
    "ignore",
)
MULTI_ROLES = ("concept", "ignore")  # admiten varias columnas
HEADER_SCAN_ROWS = 30
LOW_CONFIDENCE = 0.6
_BALANCE_MIN_RATIO = 0.8
_SERIAL_RANGE = (20000, 80000)  # números de serie de Excel plausibles como fecha (1954-2118)

# Palabras clave de cabecera, ya sin tildes ni mayúsculas. El orden decide: «fecha valor» antes
# que «fecha», «saldo» antes que «importe»…
_HEADER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (role, re.compile(rx))
    for role, rx in (
        ("value_date", r"\bf\.? ?valor\b|\bfecha( de)? valor\b"),
        ("op_date", r"^(fecha( de)?( operaci[oó]n| contable| mov\w*)?|f\.? ?oper\w*)$"),
        ("balance", r"\bsaldo\b|\bbalance\b|\bdisponible\b"),
        ("debit", r"\bcargos?\b|\bdebe\b|\bgastos?\b|\bsalidas?\b"),
        ("credit", r"\babonos?\b|\bhaber\b|\bingresos?\b|\bentradas?\b"),
        ("amount", r"\bimporte\b|\bcantidad\b|\bamount\b|\bmonto\b"),
        ("currency", r"\bdivisa\b|\bmoneda\b"),
        ("concept", r"\bconcepto\b|\bdescripci[oó]n\b|\bdetalle\b|\bmovimiento\b|\bobservaciones\b|\bm[aá]s datos\b"),
    )
)
_DATE_TEXT_RE = re.compile(r"^\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4}(?:[T\s]+\d{1,2}:\d{2}.*)?$")


# ------------------------------------------------------------------ modelos
@dataclass
class MappingProposal:
    """Configuración de columnas. También es lo que el usuario corrige a mano y lo que se guarda."""

    header_row: int | None = None
    columns: dict[str, int | list[int]] = field(default_factory=dict)
    date_format: str = "%d/%m/%Y"
    decimal_sep: str = ","
    thousands_sep: str = "."
    amount_mode: str = "single"  # 'single' | 'debit_credit'
    invert_sign: bool = False
    date_order: str | None = None  # 'asc' | 'desc' | None (no se sabe)
    confidence: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def cols(self, role: str) -> list[int]:
        v = self.columns.get(role)
        if v is None:
            return []
        return list(v) if isinstance(v, list) else [v]

    def required_roles(self) -> list[str]:
        pay = ["debit", "credit"] if self.amount_mode == "debit_credit" else ["amount"]
        return ["op_date", "concept", *pay]

    def problems(self) -> list[str]:
        """Motivos (traducidos) por los que el mapeo no se puede aplicar."""
        out = []
        if not self.cols("op_date"):
            out.append(tr("Mapping", "Falta la columna de fecha de la operación"))
        if not self.cols("concept"):
            out.append(tr("Mapping", "Falta la columna de concepto"))
        if self.amount_mode == "debit_credit":
            if not (self.cols("debit") or self.cols("credit")):
                out.append(tr("Mapping", "Falta la columna de cargo o de abono"))
        elif not self.cols("amount"):
            out.append(tr("Mapping", "Falta la columna de importe"))
        return out

    def overall_confidence(self) -> float:
        """Confianza mínima entre los roles necesarios (0 si falta alguno)."""
        pay = ["debit", "credit"] if self.amount_mode == "debit_credit" else ["amount"]
        vals = [self.confidence.get(r, 0.0) if self.cols(r) else None
                for r in ("op_date", "concept")]
        pay_vals = [self.confidence.get(r, 0.0) for r in pay if self.cols(r)]
        vals.append(min(pay_vals) if pay_vals else None)
        return min((0.0 if v is None else v) for v in vals)

    @property
    def is_low_confidence(self) -> bool:
        return self.overall_confidence() < LOW_CONFIDENCE


@dataclass
class ParsedRow:
    row_index: int  # índice en `Grid.rows`
    op_date: str | None
    value_date: str | None
    amount_cents: int | None
    balance_cents: int | None
    original_concept: str
    raw: dict[str, Any]  # cabecera → valor original (fechas/horas como texto ISO para ser JSON)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def role_label(role: str) -> str:
    labels = {
        "op_date": tr("Mapping", "fecha de operación"),
        "value_date": tr("Mapping", "fecha valor"),
        "concept": tr("Mapping", "concepto"),
        "amount": tr("Mapping", "importe"),
        "debit": tr("Mapping", "cargo"),
        "credit": tr("Mapping", "abono"),
        "balance": tr("Mapping", "saldo"),
        "currency": tr("Mapping", "divisa"),
        "ignore": tr("Mapping", "ignorar"),
    }
    return labels.get(role, role)


# ------------------------------------------------------------- utilidades
def _norm_text(v: Cell) -> str:
    if not isinstance(v, str):
        return ""
    s = unicodedata.normalize("NFKD", v)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def _classify_header(cell: Cell) -> str | None:
    s = _norm_text(cell)
    if not s or len(s) > 40:
        return None
    for role, rx in _HEADER_PATTERNS:
        if rx.search(s):
            return role
    return None


def _is_dateish(cell: Cell, allow_serial: bool = False) -> bool:
    if isinstance(cell, (datetime, date)):
        return True
    if isinstance(cell, str):
        s = cell.strip()
        if not _DATE_TEXT_RE.match(s):
            return False
        try:
            parse_date(s)
        except ValueError:
            return False
        return True
    if allow_serial and isinstance(cell, (int, float)) and not isinstance(cell, bool):
        return _SERIAL_RANGE[0] <= cell <= _SERIAL_RANGE[1]
    return False


def _to_cents(cell: Cell, dec: str | None = None, thou: str | None = None) -> int | None:
    if cell is None or isinstance(cell, (bool, datetime, date, time)):
        return None
    if isinstance(cell, str) and (not cell.strip() or _is_dateish(cell)):
        return None
    try:
        return parse_amount(cell, dec, thou)
    except ValueError:
        return None


def _filled(cell: Cell) -> bool:
    return cell is not None and not (isinstance(cell, str) and not cell.strip())


def _json_safe(v: Any) -> Any:
    if isinstance(v, (datetime, date, time)):
        return v.isoformat()
    return v


def _col_letter(j: int) -> str:
    s = ""
    j += 1
    while j:
        j, r = divmod(j - 1, 26)
        s = chr(65 + r) + s
    return s


def column_names(grid: Grid, header_row: int | None) -> list[str]:
    """Nombres únicos de columna: la cabecera si existe, y si no la letra de la columna."""
    width = max((len(r) for r in grid.rows), default=0)
    names: list[str] = []
    seen: dict[str, int] = {}
    for j in range(width):
        base = ""
        if header_row is not None and 0 <= header_row < len(grid.rows):
            row = grid.rows[header_row]
            if j < len(row) and _filled(row[j]):
                base = str(row[j]).strip()
        base = base or _col_letter(j)
        seen[base] = seen.get(base, 0) + 1
        names.append(base if seen[base] == 1 else f"{base} ({seen[base]})")
    return names


# ------------------------------------------------------------- cabeceras
def _header_score(row: Sequence[Cell]) -> tuple[int, int]:
    """(celdas que encajan, roles distintos)."""
    roles = [r for r in (_classify_header(c) for c in row) if r]
    return len(roles), len(set(roles))


def _has_data_below(grid: Grid, i: int) -> bool:
    return any(any(_is_dateish(c, True) for c in r) for r in grid.rows[i + 1:i + 6])


def _first_data_row(grid: Grid) -> int | None:
    """Primera fila con una fecha y un número: el comienzo de los datos si no hay cabecera."""
    for i, row in enumerate(grid.rows):
        if any(_is_dateish(c) for c in row) and any(
            _to_cents(c) is not None and not _is_dateish(c) for c in row
        ):
            return i
    return None


def find_header_row(grid: Grid) -> int | None:
    """Fila de cabecera: la que más celdas casan con palabras clave en las primeras 30 filas."""
    cands = []
    for i, row in enumerate(grid.rows[:HEADER_SCAN_ROWS]):
        n, distinct = _header_score(row)
        if n >= 2 and distinct >= 2 and _has_data_below(grid, i):
            cands.append((-n, i))
    if cands:
        return min(cands)[1]
    # Cabecera con nombres no reconocidos: fila de solo texto justo encima de los datos.
    d = _first_data_row(grid)
    if d:
        row = grid.rows[d - 1]
        cells = [c for c in row if _filled(c)]
        if len(cells) >= 2 and all(
            isinstance(c, str) and not _is_dateish(c) and _to_cents(c) is None for c in cells
        ):
            return d - 1
    return None


def header_signature(grid: Grid, header_row: int | None) -> str:
    """Nombres de cabecera normalizados (sin tildes ni signos) unidos con «|»."""
    if header_row is None or not (0 <= header_row < len(grid.rows)):
        width = max((len(r) for r in grid.rows), default=0)
        return f"sin_cabecera:{width}"
    parts = []
    for c in grid.rows[header_row]:
        parts.append(re.sub(r"[^a-z0-9]+", " ", _norm_text(c if isinstance(c, str) else
                                                            ("" if c is None else str(c)))).strip())
    while parts and not parts[-1]:
        parts.pop()
    return "|".join(parts)


def match_profile(grid: Grid, profiles: Sequence[Any]) -> Any | None:
    """Primer perfil guardado cuya firma coincide con alguna cabecera del archivo.

    Acepta cualquier objeto con `header_signature` (p. ej. `BankProfile`). No hace falta que la
    cabecera esté en la misma fila que cuando se guardó el perfil.
    """
    sigs = {}
    for i, row in enumerate(grid.rows[:HEADER_SCAN_ROWS]):
        if any(_filled(c) for c in row):
            sigs.setdefault(header_signature(grid, i), i)
    headerless = header_signature(grid, None)
    for p in profiles:
        sig = getattr(p, "header_signature", None)
        if not sig:
            continue
        if sig.startswith("sin_cabecera:"):
            if sig == headerless and find_header_row(grid) is None:
                return p
        elif sig in sigs:
            return p
    return None


def locate_header_row(grid: Grid, signature: str) -> int | None:
    """Fila donde está la cabecera con esa firma (None si no hay o el perfil no tiene cabecera)."""
    for i, row in enumerate(grid.rows[:HEADER_SCAN_ROWS]):
        if any(_filled(c) for c in row) and header_signature(grid, i) == signature:
            return i
    return None


# ---------------------------------------------------- estadísticas de columnas
@dataclass
class _Col:
    filled: int = 0
    dates: int = 0
    numbers: int = 0
    text: int = 0
    text_len: int = 0
    total: int = 1

    @property
    def date_ratio(self) -> float:
        return self.dates / self.filled if self.filled else 0.0

    @property
    def num_ratio(self) -> float:
        return self.numbers / self.filled if self.filled else 0.0

    @property
    def fill(self) -> float:
        return self.filled / self.total

    @property
    def avg_len(self) -> float:
        return self.text_len / self.text if self.text else 0.0


def _col_stats(rows: Sequence[Sequence[Cell]], width: int, serial_cols: set[int]) -> list[_Col]:
    stats = [_Col(total=max(len(rows), 1)) for _ in range(width)]
    for r in rows:
        for j in range(width):
            c = r[j] if j < len(r) else None
            if not _filled(c):
                continue
            s = stats[j]
            s.filled += 1
            if _is_dateish(c, j in serial_cols):
                s.dates += 1
            elif _to_cents(c) is not None:
                s.numbers += 1
            elif isinstance(c, str):
                s.text += 1
                s.text_len += len(c)
    return stats


def _column(rows: Sequence[Sequence[Cell]], j: int) -> list[Cell]:
    return [r[j] if j < len(r) else None for r in rows]


def _amounts(rows: Sequence[Sequence[Cell]], cols: dict[str, list[int]], dec: str,
             thou: str) -> list[int | None]:
    """Importe por fila a partir de las columnas de importe o de cargo/abono."""
    out: list[int | None] = []
    for r in rows:
        if cols.get("amount"):
            out.append(_to_cents(r[cols["amount"][0]] if cols["amount"][0] < len(r) else None,
                                 dec, thou))
            continue
        vals = []
        for role in ("credit", "debit"):
            j = cols[role][0] if cols.get(role) else None
            v = _to_cents(r[j], dec, thou) if j is not None and j < len(r) else None
            vals.append(None if v is None else abs(v))
        cr, db = vals
        out.append(None if cr is None and db is None else (cr or 0) - (db or 0))
    return out


def _verify(amounts: Sequence[int | None], balances: Sequence[int | None]
            ) -> tuple[float, str | None, bool]:
    """Comprueba saldo[i] ≈ saldo[i±1] + importe. Devuelve (proporción, orden, signo invertido).

    Orden ascendente: saldo[i+1] − saldo[i] = importe[i+1]; descendente: saldo[i] − saldo[i+1] =
    importe[i]. Con el signo invertido, el importe del archivo es el opuesto al del movimiento.
    Proporción 0 si ninguna hipótesis supera el umbral.
    """
    hits: dict[tuple[str, int], tuple[int, int]] = {}
    for order in ("asc", "desc"):
        for sign in (1, -1):
            ok = n = 0
            for i in range(len(amounts) - 1):
                b0, b1 = balances[i], balances[i + 1]
                a = amounts[i + 1] if order == "asc" else amounts[i]
                if a is None or b0 is None or b1 is None:
                    continue
                diff = (b1 - b0) if order == "asc" else (b0 - b1)
                n += 1
                ok += abs(diff - sign * a) <= 1
            hits[(order, sign)] = (ok, n)
    ratios = {k: ok / n for k, (ok, n) in hits.items() if n >= 2}
    if not ratios or max(ratios.values()) < _BALANCE_MIN_RATIO:
        return 0.0, None, False
    top = max(ratios.values())
    winners = [k for k, v in ratios.items() if v >= top - 1e-9]
    orders = {o for o, _ in winners}
    signs = {s for _, s in winners}
    return top, (orders.pop() if len(orders) == 1 else None), signs == {-1}


def _complementary(rows: Sequence[Sequence[Cell]], a: int, b: int) -> bool:
    """Dos columnas que casi nunca se rellenan a la vez y cubren casi todas las filas."""
    if not rows:
        return False
    both = either = 0
    for r in rows:
        fa = a < len(r) and _filled(r[a])
        fb = b < len(r) and _filled(r[b])
        both += fa and fb
        either += fa or fb
    return both <= 0.05 * len(rows) and either >= 0.8 * len(rows)


# --------------------------------------------------------------- propuesta
def propose_mapping(grid: Grid) -> MappingProposal:
    """Propone cabecera y columnas a partir de las palabras clave y del contenido."""
    p = MappingProposal()
    if not grid.rows:
        p.warnings.append(tr("Mapping", "El archivo no contiene datos"))
        return p

    width = max(len(r) for r in grid.rows)
    p.header_row = find_header_row(grid)
    start = p.header_row + 1 if p.header_row is not None else (_first_data_row(grid) or 0)

    # 1) Roles según la cabecera (una columna por rol; el concepto admite varias).
    cols: dict[str, list[int]] = {}
    conf: dict[str, float] = {}
    from_header: set[str] = set()
    if p.header_row is not None:
        for j, cell in enumerate(grid.rows[p.header_row]):
            role = _classify_header(cell)
            if role is None:
                continue
            if role == "concept" or role not in cols:
                cols.setdefault(role, []).append(j)
                from_header.add(role)
    if "amount" in cols and ("debit" in cols or "credit" in cols):
        cols.pop("debit", None)
        cols.pop("credit", None)
        from_header -= {"debit", "credit"}

    # 2) Recorte de filas finales sin fecha y estadísticas de contenido.
    serial_cols = {j for r in ("op_date", "value_date") for j in cols.get(r, [])}
    body = grid.rows[start:]
    stats = _col_stats(body, width, serial_cols)
    date_cols = [j for j in range(width) if stats[j].date_ratio >= 0.6 and stats[j].filled]
    ref = (cols.get("op_date") or date_cols or [None])[0]
    last = -1
    if ref is not None:
        for i, r in enumerate(body):
            if ref < len(r) and _is_dateish(r[ref], ref in serial_cols):
                last = i
    if last >= 0:
        dropped = len(body) - (last + 1)
        body = body[:last + 1]
        if dropped:
            p.warnings.append(tr("Mapping", "Se descartan {} filas finales sin fecha válida").format(dropped))
        stats = _col_stats(body, width, serial_cols)
    else:
        p.warnings.append(tr("Mapping", "No se ha encontrado ninguna fecha válida en los datos"))

    used = {j for v in cols.values() for j in v}

    def free(pred) -> list[int]:
        return [j for j in range(width) if j not in used and pred(stats[j])]

    def check_header_role(role: str, ok: bool) -> None:
        if role not in from_header:
            return
        conf[role] = 0.95 if ok else 0.45
        if not ok:
            p.warnings.append(
                tr("Mapping", "La columna «{}» no parece contener datos de tipo {}").format(
                    grid.rows[p.header_row][cols[role][0]], role_label(role)))

    # 3) Fechas.
    for role in ("op_date", "value_date"):
        if role in cols:
            check_header_role(role, all(stats[j].date_ratio >= 0.6 for j in cols[role]))
    cand = free(lambda s: s.date_ratio >= 0.6 and s.filled)
    if "op_date" not in cols and cand:
        cols["op_date"] = [cand.pop(0)]
        used.add(cols["op_date"][0])
        conf["op_date"] = 0.75 if not cand else 0.6
    if "value_date" not in cols and cand:
        cols["value_date"] = [cand.pop(0)]
        used.add(cols["value_date"][0])
        conf["value_date"] = 0.5

    # 4) Importes y saldo: primero el formato numérico, luego ajuste con comprobación de saldo.
    num_cols = [j for j in range(width) if stats[j].num_ratio >= 0.9 and stats[j].fill >= 0.15]
    samples = [c for j in num_cols for c in _column(body, j) if isinstance(c, str)]
    p.decimal_sep, p.thousands_sep = detect_number_format(samples)
    dec, thou = p.decimal_sep, p.thousands_sep

    for role in ("amount", "debit", "credit", "balance"):
        if role in cols:
            check_header_role(role, stats[cols[role][0]].num_ratio >= 0.6)

    free_num = [j for j in num_cols if j not in used]
    paying = any(r in cols for r in ("amount", "debit", "credit"))
    verified = False

    def attempt(amount_cols: dict[str, list[int]], bal: int | None) -> tuple[float, str | None, bool]:
        if bal is None:
            return 0.0, None, False
        return _verify(_amounts(body, amount_cols, dec, thou), [_to_cents(c, dec, thou)
                                                                 for c in _column(body, bal)])

    def result_roles(ac: dict[str, list[int]], bal: int | None, invert: bool,
                     order: str | None, c: float) -> None:
        nonlocal verified
        for role, js in ac.items():
            cols[role] = js
            used.update(js)
            conf[role] = c
        if bal is not None:
            cols["balance"] = [bal]
            used.add(bal)
            conf["balance"] = c
        p.invert_sign = invert
        p.date_order = order
        verified = c >= 0.9

    if not paying:
        bal_known = cols["balance"][0] if "balance" in cols else None
        choices: list[tuple[float, dict[str, list[int]], int | None, str | None, bool]] = []
        bal_opts = [bal_known] if bal_known is not None else [None, *free_num]
        for b in bal_opts:
            rest = [j for j in free_num if j != b]
            if len(rest) == 1:
                configs = [{"amount": [rest[0]]}]
            elif len(rest) == 2:
                configs = [{"debit": [rest[0]], "credit": [rest[1]]}]
            else:
                continue
            for ac in configs:
                ratio, order, inv = attempt(ac, b)
                if ratio and "debit" in ac and inv:  # signo al revés = cargo y abono cambiados
                    ac, inv = {"debit": ac["credit"], "credit": ac["debit"]}, False
                if ratio:
                    choices.append((ratio, ac, b, order, inv))
        if choices:
            ratio, ac, b, order, inv = max(choices, key=lambda t: t[0])
            result_roles(ac, b, inv, order, 0.95)
        else:
            _fallback_amounts(p, body, free_num, bal_known, cols, conf, used)
    else:
        bal_opts = [cols["balance"][0]] if "balance" in cols else free_num
        best = None
        for b in bal_opts:
            ratio, order, inv = attempt({r: cols[r] for r in ("amount", "debit", "credit")
                                         if r in cols}, b)
            if ratio and (best is None or ratio > best[0]):
                best = (ratio, order, inv, b)
        if best:
            _, order, inv, b = best
            for r in ("amount", "debit", "credit", "balance"):
                if r in cols:
                    conf[r] = 0.98
            cols["balance"], conf["balance"] = [b], 0.98
            used.add(b)
            p.invert_sign, p.date_order, verified = inv, order, True
        else:
            for r in ("amount", "debit", "credit"):
                if r in cols:
                    conf.setdefault(r, 0.7)
            if "balance" in cols:
                conf.setdefault("balance", 0.8)

    p.amount_mode = "debit_credit" if ("debit" in cols or "credit" in cols) else "single"
    if verified:
        if p.invert_sign:
            p.warnings.append(tr("Mapping", "El signo de los importes se ha invertido tras comprobarlo con el saldo"))
    elif "balance" in cols:
        p.warnings.append(tr("Mapping", "No se ha podido confirmar el importe con el saldo"))
    if p.amount_mode == "single" and cols.get("amount"):
        amts = [a for a in _amounts(body, {"amount": cols["amount"]}, dec, thou) if a is not None]
        if len(amts) >= 5 and all(a >= 0 for a in amts) and not verified:
            conf["amount"] = min(conf.get("amount", 0.5), 0.5)
            p.warnings.append(tr("Mapping", "Todos los importes son positivos: revisa el signo"))

    # 5) Concepto: columnas de texto libre; la de mayor longitud media si no hay cabecera.
    if "concept" in cols:
        check_header_role("concept", any(stats[j].text for j in cols["concept"]))
    else:
        texts = free(lambda s: s.text >= 0.6 * s.filled and s.filled and s.avg_len > 0)
        if texts:
            texts.sort(key=lambda j: -stats[j].avg_len)
            cols["concept"] = [texts[0]]
            used.add(texts[0])
            close = len(texts) > 1 and stats[texts[1]].avg_len >= 0.8 * stats[texts[0]].avg_len
            conf["concept"] = 0.5 if close else 0.65
    if "currency" in cols:
        conf["currency"] = 0.9

    # 6) Orden por fechas si el saldo no lo ha dado.
    if p.date_order is None and cols.get("op_date"):
        ds = [parse_date(c) for c in _column(body, cols["op_date"][0]) if _is_dateish(c)
              ] if _all_text_dates(body, cols["op_date"][0]) else []
        if len(ds) >= 2 and ds[0] != ds[-1]:
            p.date_order = "asc" if ds[0] < ds[-1] else "desc"

    # 7) Formato de fecha.
    texts_d = [c for r in ("op_date", "value_date") for j in cols.get(r, [])
               for c in _column(body, j) if isinstance(c, str) and c.strip()]
    if texts_d:
        fmt = detect_date_format(texts_d)
        if fmt:
            p.date_format = fmt
        else:
            p.warnings.append(tr("Mapping", "Las fechas tienen formatos distintos: revisa el formato"))

    # 8) Lo no asignado se ignora; avisos finales.
    assigned = {j for r, js in cols.items() for j in js}
    cols["ignore"] = [j for j in range(width) if j not in assigned]
    p.columns = {r: (js if r in MULTI_ROLES else js[0]) for r, js in cols.items()
                 if js and (r != "ignore" or js)}
    p.confidence = {r: v for r, v in conf.items() if r in p.columns}
    if "concept" in p.columns:
        p.confidence.setdefault("concept", 0.95 if "concept" in from_header else 0.65)
    for r in p.required_roles():
        if r not in p.columns:
            if not (r in ("debit", "credit") and ("debit" in p.columns or "credit" in p.columns)):
                p.warnings.append(
                    tr("Mapping", "No se ha encontrado la columna de {}").format(role_label(r)))
        elif p.confidence.get(r, 0) < LOW_CONFIDENCE:
            p.warnings.append(
                tr("Mapping", "Confianza baja en la columna de {}: revisa la asignación").format(
                    role_label(r)))
    return p


def _all_text_dates(body: Sequence[Sequence[Cell]], j: int) -> bool:
    return all(_is_dateish(c, True) for c in _column(body, j) if _filled(c))


def _fallback_amounts(p: MappingProposal, body: Sequence[Sequence[Cell]], free_num: list[int],
                      bal_known: int | None, cols: dict[str, list[int]], conf: dict[str, float],
                      used: set[int]) -> None:
    """Sin saldo con el que comprobar: reparto por forma de las columnas, con confianza baja."""
    nums = [j for j in free_num if j != bal_known]
    bal = bal_known

    def put(role: str, j: int, c: float) -> None:
        cols[role] = [j]
        used.add(j)
        conf[role] = c

    if len(nums) == 1 and bal is None:
        put("amount", nums[0], 0.7)
    elif len(nums) == 1:
        put("amount", nums[0], 0.8)
    elif len(nums) >= 2 and _complementary(body, nums[0], nums[1]):
        put("debit", nums[0], 0.45)
        put("credit", nums[1], 0.45)
        if len(nums) >= 3 and bal is None:
            put("balance", nums[2], 0.5)
        p.warnings.append(tr("Mapping", "Se supone que la primera columna numérica es el cargo y la segunda el abono"))
    elif len(nums) == 2 and bal is None:
        put("amount", nums[0], 0.4)
        put("balance", nums[1], 0.4)
    elif nums:
        put("amount", nums[0], 0.3)
    if bal is not None:
        conf.setdefault("balance", 0.8)


# -------------------------------------------------------------- aplicación
def apply_mapping(grid: Grid, mapping: MappingProposal) -> list[ParsedRow]:
    """Convierte las filas de datos según el mapeo. Los errores quedan en `ParsedRow.errors`.

    Se omiten en silencio las filas anteriores a la primera fecha válida y las posteriores a la
    última (títulos, totales, pies). Si ninguna fila tiene fecha válida, todas son erróneas.
    """
    if (probs := mapping.problems()):
        raise ValueError("; ".join(probs))
    start = mapping.header_row + 1 if mapping.header_row is not None else 0
    names = column_names(grid, mapping.header_row)
    dec, thou = mapping.decimal_sep, mapping.thousands_sep
    c_op = mapping.cols("op_date")[0]
    c_val = (mapping.cols("value_date") or [None])[0]
    c_bal = (mapping.cols("balance") or [None])[0]
    concept_cols = mapping.cols("concept")
    fmt = mapping.date_format

    def cell(r: Sequence[Cell], j: int | None) -> Cell:
        return r[j] if j is not None and j < len(r) else None

    def to_date(c: Cell) -> str:
        if isinstance(c, (int, float)) and not isinstance(c, bool):
            if not _SERIAL_RANGE[0] <= c <= _SERIAL_RANGE[1]:
                raise ValueError(c)
            return parse_date(c).isoformat()
        return parse_date(c, None if isinstance(c, (datetime, date)) else fmt).isoformat()

    def valid_date(c: Cell) -> bool:
        try:
            to_date(c)
        except ValueError:
            return False
        return _filled(c)

    body = list(enumerate(grid.rows))[start:]
    body = [(i, r) for i, r in body if any(_filled(c) for c in r)]
    good = [k for k, (_, r) in enumerate(body) if valid_date(cell(r, c_op))]
    lo, hi = (good[0], good[-1]) if good else (0, len(body) - 1)

    out: list[ParsedRow] = []
    for i, r in body[lo:hi + 1]:
        errors: list[str] = []
        op_date = value_date = None
        try:
            op_date = to_date(cell(r, c_op))
        except ValueError:
            errors.append(tr("Mapping", "Fecha no válida: {}").format(cell(r, c_op)))
        if c_val is not None and _filled(cell(r, c_val)):
            try:
                value_date = to_date(cell(r, c_val))
            except ValueError:
                errors.append(tr("Mapping", "Fecha valor no válida: {}").format(cell(r, c_val)))

        amount = None
        if mapping.amount_mode == "debit_credit":
            vals = []
            for role in ("credit", "debit"):
                c = cell(r, (mapping.cols(role) or [None])[0])
                if not _filled(c):
                    vals.append(None)
                    continue
                v = _to_cents(c, dec, thou)
                if v is None:
                    errors.append(tr("Mapping", "Importe no válido: {}").format(c))
                vals.append(None if v is None else abs(v))
            cr, db = vals
            if cr is None and db is None:
                if not any(e.startswith(tr("Mapping", "Importe no válido")) for e in errors):
                    errors.append(tr("Mapping", "Importe vacío"))
            else:
                amount = (cr or 0) - (db or 0)
        else:
            c = cell(r, mapping.cols("amount")[0])
            if not _filled(c):
                errors.append(tr("Mapping", "Importe vacío"))
            else:
                amount = _to_cents(c, dec, thou)
                if amount is None:
                    errors.append(tr("Mapping", "Importe no válido: {}").format(c))
        if amount is not None and mapping.invert_sign:
            amount = -amount

        balance = None
        if c_bal is not None and _filled(cell(r, c_bal)):
            balance = _to_cents(cell(r, c_bal), dec, thou)
            if balance is None:
                errors.append(tr("Mapping", "Saldo no válido: {}").format(cell(r, c_bal)))

        concept = " ".join(
            s for s in (str(cell(r, j)).strip() for j in concept_cols if _filled(cell(r, j))) if s)
        raw = {names[j]: _json_safe(r[j]) if j < len(r) else None for j in range(len(names))}
        out.append(ParsedRow(i, op_date, value_date, amount, balance, concept, raw, errors))
    return out
