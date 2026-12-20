"""Piezas compartidas por el editor de perfiles y el asistente de importación."""
from __future__ import annotations

import re
from datetime import date

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QCheckBox, QComboBox, QFormLayout, QSpinBox, QWidget

from afm.importing.mapping import LOW_CONFIDENCE, role_label
from afm.ui.theme import confidence_background

# Formatos de fecha habituales (strptime).
DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%Y-%m-%d", "%m/%d/%Y")


def role_text(role: str) -> str:
    """Nombre del rol para mostrarlo (con la inicial en mayúscula)."""
    label = role_label(role)
    return label[:1].upper() + label[1:]


def column_letter(j: int) -> str:
    """0 → A, 25 → Z, 26 → AA…"""
    s, j = "", j + 1
    while j:
        j, r = divmod(j - 1, 26)
        s = chr(65 + r) + s
    return s


def parse_columns(text: str) -> list[int]:
    """«A, C» → [0, 2]. Lanza ValueError si algún elemento no es una columna válida."""
    out: list[int] = []
    for part in re.split(r"[\s,;]+", text.strip()):
        if not part:
            continue
        if not re.fullmatch(r"[A-Za-z]{1,3}", part):
            raise ValueError(part)
        n = 0
        for ch in part.upper():
            n = n * 26 + ord(ch) - 64
        if (n - 1) not in out:
            out.append(n - 1)
    return out


def format_columns(cols: list[int]) -> str:
    return ", ".join(column_letter(j) for j in cols)


def confidence_level(value: float | None) -> str:
    """'none' (sin asignar), 'high' (verde), 'medium' (ámbar) o 'low' (rojo)."""
    if value is None:
        return "none"
    if value >= 0.85:
        return "high"
    return "medium" if value >= LOW_CONFIDENCE else "low"


def confidence_color(level: str) -> str:
    """Fondo del nivel de confianza (`high`, `medium`, `low`) según el tema vigente."""
    return confidence_background(level)


def thousands_for(decimal_sep: str) -> str:
    return "." if decimal_sep == "," else ","



class MappingOptions(QWidget):
    """Fila de cabecera, formato de fecha, separador decimal, modo del importe y signo."""

    changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)

        self.header_row = QSpinBox()
        self.header_row.setRange(0, 9999)
        self.header_row.setSpecialValueText(self.tr("Sin cabecera"))

        self.date_format = QComboBox()
        example = date(2024, 12, 31)
        for fmt in DATE_FORMATS:
            self.date_format.addItem(f"{example.strftime(fmt)}  ({fmt})", fmt)

        self.decimal_sep = QComboBox()
        self.decimal_sep.addItem(self.tr("Coma (1.234,56)"), ",")
        self.decimal_sep.addItem(self.tr("Punto (1,234.56)"), ".")

        self.amount_mode = QComboBox()
        self.amount_mode.addItem(self.tr("Una columna de importe"), "single")
        self.amount_mode.addItem(self.tr("Columnas de cargo y de abono"), "debit_credit")

        self.invert_sign = QCheckBox(self.tr("Invertir el signo del importe"))

        form.addRow(self.tr("Fila de cabecera"), self.header_row)
        form.addRow(self.tr("Formato de fecha"), self.date_format)
        form.addRow(self.tr("Separador decimal"), self.decimal_sep)
        form.addRow(self.tr("Modo del importe"), self.amount_mode)
        form.addRow("", self.invert_sign)

        self.header_row.valueChanged.connect(self.changed)
        self.date_format.currentIndexChanged.connect(self.changed)
        self.decimal_sep.currentIndexChanged.connect(self.changed)
        self.amount_mode.currentIndexChanged.connect(self.changed)
        self.invert_sign.toggled.connect(self.changed)

    # `header_row` es 0-based o None; en el spin, 0 = sin cabecera y n = fila n (1-based).
    def get_header_row(self) -> int | None:
        v = self.header_row.value()
        return v - 1 if v else None

    def set_values(self, *, header_row: int | None, date_format: str, decimal_sep: str,
                   amount_mode: str, invert_sign: bool) -> None:
        """Rellena los controles sin emitir `changed`."""
        widgets = (self.header_row, self.date_format, self.decimal_sep, self.amount_mode,
                   self.invert_sign)
        for w in widgets:
            w.blockSignals(True)
        try:
            self.header_row.setValue(0 if header_row is None else header_row + 1)
            i = self.date_format.findData(date_format)
            if i < 0:  # formato propio guardado en un perfil
                self.date_format.addItem(date_format, date_format)
                i = self.date_format.count() - 1
            self.date_format.setCurrentIndex(i)
            self.decimal_sep.setCurrentIndex(max(0, self.decimal_sep.findData(decimal_sep)))
            self.amount_mode.setCurrentIndex(max(0, self.amount_mode.findData(amount_mode)))
            self.invert_sign.setChecked(invert_sign)
        finally:
            for w in widgets:
                w.blockSignals(False)

    def values(self) -> dict[str, object]:
        dec = str(self.decimal_sep.currentData())
        return {
            "header_row": self.get_header_row(),
            "date_format": str(self.date_format.currentData()),
            "decimal_sep": dec,
            "thousands_sep": thousands_for(dec),
            "amount_mode": str(self.amount_mode.currentData()),
            "invert_sign": self.invert_sign.isChecked(),
        }
