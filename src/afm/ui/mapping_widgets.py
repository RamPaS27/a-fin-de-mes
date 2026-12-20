"""Piezas compartidas por el editor de perfiles y el asistente de importación."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionComboBox,
    QStylePainter,
    QWidget,
)

from afm.i18n import tr
from afm.importing.mapping import LOW_CONFIDENCE, role_label
from afm.ui.theme import confidence_background
from afm.ui.widgets.help import help_button, with_help

# Formatos de fecha habituales (strptime).
DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%Y-%m-%d", "%m/%d/%Y")


def role_text(role: str) -> str:
    """Nombre del rol para mostrarlo (con la inicial en mayúscula)."""
    label = role_label(role)
    return label[:1].upper() + label[1:]


def role_help(role: str) -> str:
    """Ayuda de cada rol de columna."""
    texts = {
        "op_date": tr("Mapping", "Fecha en que se hizo el movimiento. Obligatoria. Ejemplo: 31/12/2024."),
        "value_date": tr("Mapping", "Fecha en que el banco aplica el movimiento al saldo. Opcional."),
        "concept": tr("Mapping", "Texto que describe el movimiento (comercio, transferencia…). Obligatorio. Puedes elegir varias columnas: se unen con un espacio."),
        "amount": tr("Mapping", "Importe con signo: negativo en los gastos y positivo en los ingresos. Obligatorio en el modo «Una columna de importe». Ejemplo: -12,50."),
        "debit": tr("Mapping", "Solo en el modo «Columnas de cargo y de abono»: lo que sale de la cuenta. El signo da igual: se toma siempre como gasto."),
        "credit": tr("Mapping", "Solo en el modo «Columnas de cargo y de abono»: lo que entra en la cuenta."),
        "balance": tr("Mapping", "Saldo de la cuenta después del movimiento. Opcional; sirve para comprobar los importes."),
        "currency": tr("Mapping", "Divisa del movimiento (EUR, USD…). Opcional e informativa."),
        "ignore": tr("Mapping", "Columnas que no se usan."),
    }
    return texts.get(role, "")


def column_letter(j: int) -> str:
    """0 → A, 25 → Z, 26 → AA…"""
    s, j = "", j + 1
    while j:
        j, r = divmod(j - 1, 26)
        s = chr(65 + r) + s
    return s


def column_label(j: int, name: str = "") -> str:
    """«Nombre (C)» para la columna `j`, o solo «C» si no tiene nombre."""
    letter = column_letter(j)
    return f"{name} ({letter})" if name else letter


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

        h_header = self.tr("Número de la fila del archivo (contando desde 1) que tiene los títulos de las columnas. Elige «Sin cabecera» si los datos empiezan directamente. Si la cabecera cambia de fila, se busca por sus títulos.")
        h_date = self.tr("Cómo escribe el banco las fechas cuando son texto. Las celdas que Excel guarda como fecha se leen bien con cualquier formato.")
        h_dec = self.tr("Carácter que separa los céntimos: coma en 1.234,56 y punto en 1,234.56.")
        h_mode = self.tr("Una columna: un único importe con signo. Cargo y abono: dos columnas, una para lo que sale y otra para lo que entra.")
        h_inv = self.tr("Márcalo si el banco muestra los gastos en positivo y los ingresos en negativo.")
        self.header_row.setToolTip(h_header)
        self.date_format.setToolTip(h_date)
        self.decimal_sep.setToolTip(h_dec)
        self.amount_mode.setToolTip(h_mode)
        self.invert_sign.setToolTip(h_inv)

        form.addRow(with_help(self.tr("Fila de cabecera"), h_header), self.header_row)
        form.addRow(with_help(self.tr("Formato de fecha"), h_date), self.date_format)
        form.addRow(with_help(self.tr("Separador decimal"), h_dec), self.decimal_sep)
        form.addRow(with_help(self.tr("Modo del importe"), h_mode), self.amount_mode)
        inv_row = QWidget()
        inv_lay = QHBoxLayout(inv_row)
        inv_lay.setContentsMargins(0, 0, 0, 0)
        inv_lay.addWidget(self.invert_sign)
        inv_lay.addWidget(help_button(h_inv))
        inv_lay.addStretch(1)
        form.addRow("", inv_row)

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


_NAME_ROLE = Qt.UserRole + 1  # nombre (o letra) para mostrar en el texto del desplegable
_RAW_NAME_ROLE = Qt.UserRole + 2  # nombre tal cual ("" si la columna no tiene)


class ColumnMultiCombo(QComboBox):
    """Desplegable con casillas para elegir varias columnas (por número, desde 0).

    No se cierra al marcar y muestra los nombres elegidos unidos por «, »."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._model = QStandardItemModel(self)
        self.setModel(self._model)
        self.view().setItemDelegate(QStyledItemDelegate(self.view()))
        self.view().installEventFilter(self)
        self.view().viewport().installEventFilter(self)
        self._model.itemChanged.connect(self._item_changed)
        self._loading = False
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(18)

    # --- contenido
    def set_columns(self, names: Sequence[str]) -> None:
        """Una casilla por columna (`names[j]` es el nombre, "" si no tiene). Conserva lo marcado
        por número; una columna marcada fuera de la lista se añade con su letra."""
        self._fill(names, self.checked_columns())

    def checked_columns(self) -> list[int]:
        return [int(self._model.item(i).data(Qt.UserRole)) for i in range(self._model.rowCount())
                if self._model.item(i).checkState() == Qt.Checked]

    def set_checked_columns(self, cols: Sequence[int]) -> None:
        before = self.checked_columns()
        self._fill(self._names_by_column(), list(cols))
        if before != self.checked_columns():
            self.changed.emit()

    def _names_by_column(self) -> list[str]:
        """Nombres reales de las columnas actuales (sin las entradas añadidas por número)."""
        out: list[str] = []
        for i in range(self._model.rowCount()):
            item = self._model.item(i)
            if int(item.data(Qt.UserRole)) == len(out):
                out.append(str(item.data(_RAW_NAME_ROLE) or ""))
        return out

    def _fill(self, names: Sequence[str], checked: Sequence[int]) -> None:
        self._loading = True
        try:
            self._model.clear()
            cols = list(range(len(names))) + sorted({c for c in checked if c >= len(names)})
            for j in cols:
                name = names[j] if j < len(names) else ""
                item = QStandardItem(column_label(j, name))
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if j in checked else Qt.Unchecked)
                item.setData(j, Qt.UserRole)
                item.setData(name or column_letter(j), _NAME_ROLE)
                item.setData(name, _RAW_NAME_ROLE)
                self._model.appendRow(item)
        finally:
            self._loading = False
        self.update()

    # --- interacción
    def _item_changed(self, _item: QStandardItem) -> None:
        if self._loading:
            return
        self.update()
        self.changed.emit()

    def _toggle(self, row: int) -> None:
        item = self._model.item(row)
        if item is not None:
            item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        view = self.view()
        if obj is view.viewport() and event.type() == QEvent.MouseButtonRelease:
            index = view.indexAt(event.position().toPoint())
            if index.isValid():
                self._toggle(index.row())
            return True  # el popup sigue abierto
        if obj is view and event.type() == QEvent.KeyPress and event.key() == Qt.Key_Space:
            self._toggle(view.currentIndex().row())
            return True
        return super().eventFilter(obj, event)

    def display_text(self) -> str:
        names = [str(self._model.item(i).data(_NAME_ROLE)) for i in range(self._model.rowCount())
                 if self._model.item(i).checkState() == Qt.Checked]
        return ", ".join(names) if names else self.tr("(ninguna)")

    def paintEvent(self, _event: object) -> None:
        painter = QStylePainter(self)
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        opt.currentText = self.display_text()
        painter.drawComplexControl(QStyle.CC_ComboBox, opt)
        painter.drawControl(QStyle.CE_ComboBoxLabel, opt)
