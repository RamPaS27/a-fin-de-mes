"""Interpretación de importes y fechas con formatos españoles (sin Qt ni BD)."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

_EXCEL_EPOCH = date(1899, 12, 30)
_CURRENCY_RE = re.compile(r"(€|eur(?:os?)?|\$|usd|£)", re.IGNORECASE)

DATE_FORMATS = (
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%d.%m.%y",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%m/%d/%Y",
    "%m-%d-%Y",
    "%m/%d/%y",
)


def _to_cents(d: Decimal) -> int:
    return int((d * 100).to_integral_value(rounding="ROUND_HALF_UP"))


def _clean_number_text(value: str) -> tuple[str, bool]:
    """Quita moneda, espacios y signos. Devuelve (dígitos y separadores, negativo)."""
    s = _CURRENCY_RE.sub("", value.strip())
    s = re.sub(r"[\s\u00a0\u202f']", "", s)
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1]
    s = s.replace("\u2212", "-")  # menos tipográfico
    if s.endswith("-"):
        negative, s = True, s[:-1]
    elif s.endswith("+"):
        s = s[:-1]
    if s.startswith("-"):
        negative, s = True, s[1:]
    elif s.startswith("+"):
        s = s[1:]
    return s, negative


def _guess_separators(s: str) -> tuple[str | None, str | None]:
    """Devuelve (decimal, miles) para un texto numérico limpio."""
    has_c, has_d = "," in s, "." in s
    if has_c and has_d:
        return (",", ".") if s.rfind(",") > s.rfind(".") else (".", ",")
    for sep, other in ((",", "."), (".", ",")):
        if sep not in s:
            continue
        if s.count(sep) > 1:
            return None, sep
        int_part, frac = s.split(sep)
        if len(frac) != 3:
            return sep, None
        # Ambiguo (p. ej. «1.234»): el punto es de miles salvo «0.123»; la coma, decimal.
        if sep == "." and (int_part in ("", "0") or len(int_part) > 3):
            return sep, None
        return (None, sep) if sep == "." else (sep, None)
    return None, None


def parse_amount(
    value: Any, decimal_sep: str | None = None, thousands_sep: str | None = None
) -> int:
    """Convierte un importe a céntimos enteros. Lanza ValueError si no es válido."""
    if value is None or isinstance(value, bool):
        raise ValueError(f"Importe no válido: {value!r}")
    if isinstance(value, int):
        return value * 100
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Importe no válido: {value!r}")
        return _to_cents(Decimal(repr(value)))
    if isinstance(value, Decimal):
        return _to_cents(value)
    if not isinstance(value, str):
        raise ValueError(f"Importe no válido: {value!r}")  # noqa: TRY004

    s, negative = _clean_number_text(value)
    if not s or not re.fullmatch(r"[\d.,]+", s):
        raise ValueError(f"Importe no válido: {value!r}")
    if decimal_sep is None and thousands_sep is None:
        decimal_sep, thousands_sep = _guess_separators(s)
    else:
        if thousands_sep is None and decimal_sep is not None:
            thousands_sep = "." if decimal_sep == "," else ","
        if decimal_sep is None and thousands_sep is not None:
            decimal_sep = "," if thousands_sep == "." else "."
    if thousands_sep:
        s = s.replace(thousands_sep, "")
    if decimal_sep:
        if s.count(decimal_sep) > 1:
            raise ValueError(f"Importe no válido: {value!r}")
        s = s.replace(decimal_sep, ".")
    if s.count(".") > 1 or "," in s:
        raise ValueError(f"Importe no válido: {value!r}")
    try:
        d = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"Importe no válido: {value!r}") from None
    cents = _to_cents(d)
    return -cents if negative else cents


def detect_number_format(samples: Iterable[Any]) -> tuple[str, str]:
    """Decide (decimal, miles) a partir de textos de ejemplo: («,», «.») o («.», «,»)."""
    comma = dot = 0
    for sample in samples:
        if not isinstance(sample, str):
            continue
        s, _ = _clean_number_text(sample)
        if not re.fullmatch(r"[\d.,]+", s):
            continue
        has_c, has_d = "," in s, "." in s
        if has_c and has_d:
            if s.rfind(",") > s.rfind("."):
                comma += 1
            else:
                dot += 1
        elif has_c:
            if s.count(",") > 1:
                dot += 1
            elif len(s.split(",")[1]) != 3:
                comma += 1
        elif has_d:
            if s.count(".") > 1:
                comma += 1
            elif len(s.split(".")[1]) != 3:
                dot += 1
    if dot > comma:
        return ".", ","
    return ",", "."


def _from_serial(n: float) -> date:
    return _EXCEL_EPOCH + timedelta(days=int(n))


def _strip_time(s: str) -> str:
    s = s.strip()
    s = re.split(r"[T\s]+(?=\d{1,2}:\d{2})", s, maxsplit=1)[0]
    return s.strip()


def parse_date(value: Any, fmt: str | None = None) -> date:
    """Convierte a `date`. Lanza ValueError si no se reconoce."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Fecha no válida: {value!r}")
    if isinstance(value, (int, float)):
        if 1 <= value < 2958466:
            return _from_serial(value)
        raise ValueError(f"Fecha no válida: {value!r}")
    if not isinstance(value, str):
        raise ValueError(f"Fecha no válida: {value!r}")  # noqa: TRY004
    s = _strip_time(value)
    if not s:
        raise ValueError(f"Fecha no válida: {value!r}")
    if fmt is not None:
        formats: tuple[str, ...] = (fmt,)
    else:
        if re.fullmatch(r"\d{5}(\.\d+)?", s):
            return _from_serial(float(s))
        formats = DATE_FORMATS
    for f in formats:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            continue
    raise ValueError(f"Fecha no válida: {value!r}")


def detect_date_format(samples: Iterable[Any]) -> str | None:
    """Primer formato (con preferencia dd/mm) que interpreta todas las muestras de texto."""
    texts = [_strip_time(x) for x in samples if isinstance(x, str) and x.strip()]
    if not texts:
        return None
    for f in DATE_FORMATS:
        try:
            for t in texts:
                datetime.strptime(t, f)
        except ValueError:
            continue
        return f
    return None
