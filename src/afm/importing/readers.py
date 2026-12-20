"""Lectura de extractos bancarios (xlsx, xls BIFF, HTML disfrazado de xls, CSV/TXT)."""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

Cell = str | int | float | date | datetime | time | None


@dataclass
class Grid:
    rows: list[list[Cell]]
    sheet: str = ""
    sheet_names: list[str] = field(default_factory=list)


def _read_head(path: Path, n: int = 2048) -> bytes:
    with open(path, "rb") as f:
        return f.read(n)


def detect_kind(path: str | Path) -> str:
    """Tipo por contenido: 'xlsx', 'xls', 'html' o 'text'."""
    head = _read_head(Path(path))
    if head.startswith(b"PK\x03\x04"):
        return "xlsx"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "xls"
    low = head.lower()
    if b"<html" in low or b"<table" in low:
        return "html"
    return "text"


def _norm(v: Any) -> Cell:
    if isinstance(v, str):
        v = v.replace("\u00a0", " ").strip()
        return v or None
    return v


def _clean_rows(rows: list[list[Any]]) -> list[list[Cell]]:
    """Normaliza celdas, quita filas vacías y rectangulariza."""
    clean = [[_norm(c) for c in r] for r in rows]
    clean = [r for r in clean if any(c is not None for c in r)]
    if not clean:
        return []
    width = max(len(r) for r in clean)
    return [r + [None] * (width - len(r)) for r in clean]


def _drop_empty_columns(rows: list[list[Cell]]) -> list[list[Cell]]:
    if not rows:
        return []
    keep = [j for j in range(len(rows[0])) if any(r[j] is not None for r in rows)]
    return [[r[j] for j in keep] for r in rows]


def _trim(rows: list[list[Any]]) -> list[list[Cell]]:
    """Normaliza celdas, quita filas y columnas vacías y rectangulariza."""
    return _drop_empty_columns(_clean_rows(rows))


def _pick(names: list[str], sheet: str | int | None) -> int:
    if sheet is None:
        return 0
    if isinstance(sheet, int):
        return sheet
    return names.index(sheet)


def _read_xlsx(path: Path, sheet: str | int | None) -> Grid:
    from openpyxl import load_workbook

    # Se abre como flujo: openpyxl rechaza extensiones que no sean .xlsx.
    stream = open(path, "rb")  # noqa: SIM115
    wb = load_workbook(stream, read_only=True, data_only=True)
    try:
        names = list(wb.sheetnames)
        if sheet is None:
            # Primera hoja con datos.
            for name in names:
                rows = _trim([list(r) for r in wb[name].iter_rows(values_only=True)])
                if rows:
                    return Grid(rows, name, names)
            return Grid([], names[0] if names else "", names)
        name = names[_pick(names, sheet)]
        rows = _trim([list(r) for r in wb[name].iter_rows(values_only=True)])
        return Grid(rows, name, names)
    finally:
        wb.close()
        stream.close()


def _xls_rows(sh: Any, book: Any) -> list[list[Any]]:
    import xlrd

    out: list[list[Any]] = []
    for r in range(sh.nrows):
        row: list[Any] = []
        for c in range(sh.ncols):
            t, v = sh.cell_type(r, c), sh.cell_value(r, c)
            if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
                row.append(None)
            elif t == xlrd.XL_CELL_DATE:
                try:
                    row.append(xlrd.xldate_as_datetime(v, book.datemode))
                except (xlrd.XLDateError, OverflowError, ValueError):
                    row.append(None)
            elif t == xlrd.XL_CELL_BOOLEAN:
                row.append(bool(v))
            else:
                row.append(v)
        out.append(row)
    return out


def _read_xls(path: Path, sheet: str | int | None) -> Grid:
    import xlrd

    book = xlrd.open_workbook(str(path))
    try:
        names = book.sheet_names()
        if sheet is None:
            for i, name in enumerate(names):
                rows = _trim(_xls_rows(book.sheet_by_index(i), book))
                if rows:
                    return Grid(rows, name, names)
            return Grid([], names[0] if names else "", names)
        i = _pick(names, sheet)
        return Grid(_trim(_xls_rows(book.sheet_by_index(i), book)), names[i], names)
    finally:
        book.release_resources()


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._stack: list[list[list[str]]] = []
        self._cell: list[str] | None = None
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "table":
            self._stack.append([])
        elif not self._stack:
            return
        elif tag == "tr":
            self._stack[-1].append([])
        elif tag in ("td", "th"):
            if not self._stack[-1]:
                self._stack[-1].append([])
            self._cell = []
        elif tag in ("script", "style"):
            self._skip += 1
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._stack and self._cell is not None:
            text = re.sub(r"\s+", " ", "".join(self._cell)).strip()
            self._stack[-1][-1].append(text)
            self._cell = None
        elif tag == "table" and self._stack:
            self.tables.append(self._stack.pop())
            self._cell = None
        elif tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._cell is not None and not self._skip:
            self._cell.append(data)


def _read_html(path: Path) -> Grid:
    parser = _TableParser()
    parser.feed(_decode(path.read_bytes()))
    parser.close()
    parser.tables.extend(parser._stack)  # tablas sin cerrar
    if not parser.tables:
        return Grid([], "", [])
    best = max(parser.tables, key=lambda t: sum(len(r) for r in t))
    return Grid(_trim(best), "", [])


def _delimiter_score(lines: list[str], delim: str) -> float:
    counts = [len(next(csv.reader([ln], delimiter=delim))) for ln in lines]
    mode, freq = Counter(counts).most_common(1)[0]
    return 0.0 if mode < 2 else freq + 0.001 * mode


def _detect_delimiter(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()][:50]
    if not lines:
        return ";"
    scores = {d: _delimiter_score(lines, d) for d in ";,\t"}
    best = max(scores, key=lambda d: scores[d])
    try:
        sniffed = csv.Sniffer().sniff("\n".join(lines), delimiters=";,\t").delimiter
        if scores[sniffed] >= scores[best]:
            return sniffed
    except csv.Error:
        pass
    return best if scores[best] > 0 else ";"


def _read_text(path: Path) -> Grid:
    return grid_from_text(_decode(path.read_bytes()), keep_empty_columns=False)


def grid_from_text(text: str, *, keep_empty_columns: bool = True) -> Grid:
    """Rejilla a partir de texto pegado (CSV o celdas de una hoja de cálculo, con tabuladores).

    Con `keep_empty_columns` las columnas vacías se conservan, para que los números de
    columna no se muevan cuando en pocas líneas una columna no tiene datos."""
    text = text.lstrip("\ufeff").rstrip("\r\n")
    delim = _detect_delimiter(text)
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    clean = _clean_rows(rows)
    return Grid(clean if keep_empty_columns else _drop_empty_columns(clean), "", [])


def read_grid(path: str | Path, sheet: str | int | None = None) -> Grid:
    """Lee un fichero como rejilla de celdas. `sheet` (nombre o índice) elige hoja;
    `Grid.sheet_names` lista las disponibles."""
    p = Path(path)
    kind = detect_kind(p)
    if kind == "xlsx":
        return _read_xlsx(p, sheet)
    if kind == "xls":
        return _read_xls(p, sheet)
    if kind == "html":
        return _read_html(p)
    return _read_text(p)


def list_sheets(path: str | Path) -> list[str]:
    """Nombres de hojas del fichero (lista vacía si no tiene hojas)."""
    return read_grid(path).sheet_names
