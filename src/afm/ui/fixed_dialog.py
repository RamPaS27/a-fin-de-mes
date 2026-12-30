"""Editor de un gasto fijo (`FixedItemDialog`)."""
from __future__ import annotations

from dataclasses import replace
from datetime import date

from PySide6.QtCore import QLocale, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from afm.db.fixed import FixedItem, mask_to_months, months_to_mask
from afm.db.models import Account, Category
from afm.i18n import cents_to_text, parse_money
from afm.ui import messages
from afm.ui.transaction_dialogs import NO_CATEGORY, fill_category_combo
from afm.ui.widgets.buttons import make_button

ANY_ACCOUNT = 0  # ids de SQLite empiezan en 1


def month_abbreviation(month: int) -> str:
    """Abreviatura local del mes (1-12), con la inicial en mayúscula y sin punto final."""
    name = QLocale().monthName(month, QLocale.ShortFormat).rstrip(".")
    return name[:1].upper() + name[1:]


def month_name(month: int) -> str:
    """Nombre local completo del mes (1-12), con la inicial en mayúscula."""
    name = QLocale().monthName(month, QLocale.LongFormat)
    return name[:1].upper() + name[1:]


class _MonthLimit(QWidget):
    """Mes opcional `YYYY-MM`: casilla, mes y año."""

    def __init__(self, label: str, value: str | None) -> None:
        super().__init__()
        self.check = QCheckBox(label)
        self.month = QComboBox()
        for m in range(1, 13):
            self.month.addItem(QLocale().monthName(m, QLocale.LongFormat).capitalize(), m)
        self.year = QSpinBox()
        self.year.setRange(1900, 2200)
        self.year.setButtonSymbols(QSpinBox.NoButtons)
        today = date.today()
        year, month = today.year, today.month
        if value:
            year, month = int(value[:4]), int(value[5:7])
        self.year.setValue(year)
        self.month.setCurrentIndex(month - 1)
        self.check.setChecked(bool(value))
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.check, 1)
        row.addWidget(self.month)
        row.addWidget(self.year)
        self.check.toggled.connect(self._sync)
        self._sync()

    def _sync(self) -> None:
        self.month.setEnabled(self.check.isChecked())
        self.year.setEnabled(self.check.isChecked())

    def value(self) -> str | None:
        if not self.check.isChecked():
            return None
        return f"{self.year.value():04d}-{self.month.currentData():02d}"

    def set_value(self, value: str | None) -> None:
        self.check.setChecked(bool(value))
        if value:
            self.year.setValue(int(value[:4]))
            self.month.setCurrentIndex(int(value[5:7]) - 1)


class FixedItemDialog(QDialog):
    """Crea o edita un gasto fijo.

    Campos: concepto, tipo (gasto o ingreso) e importe, categoría, cuenta («Cualquiera»), los
    12 meses (con «Todos» y «Ninguno»), día opcional, texto para reconocerlo en los movimientos,
    vigencia (mes de inicio y de fin opcionales; iguales = cargo único), activo y notas.
    `item()` devuelve el `FixedItem` resultante (con el `id` del original, o 0 si es nuevo).
    """

    def __init__(self, categories: list[Category], accounts: list[Account],
                 item: FixedItem | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._original = item
        self.setWindowTitle(self.tr("Editar gasto fijo") if item else self.tr("Nuevo gasto fijo"))

        self.concept = QLineEdit(item.concept if item else "")
        self.kind = QComboBox()
        self.kind.addItem(self.tr("Gasto"), -1)
        self.kind.addItem(self.tr("Ingreso"), 1)
        if item and item.amount_cents > 0:
            self.kind.setCurrentIndex(1)
        self.amount = QLineEdit(cents_to_text(abs(item.amount_cents)) if item else "")
        self.amount.setPlaceholderText(self.tr("0,00"))
        self.amount.setAlignment(Qt.AlignRight)
        amount_row = QHBoxLayout()
        amount_row.addWidget(self.kind)
        amount_row.addWidget(self.amount, 1)

        self.category = QComboBox()
        fill_category_combo(self.category, categories, empty_text=self.tr("Sin categoría"),
                            current_id=item.category_id if item else None)
        self.account = QComboBox()
        self.account.addItem(self.tr("Cualquiera"), ANY_ACCOUNT)
        for a in accounts:
            self.account.addItem(a.name, a.id)
        if item and item.account_id is not None:
            self.account.setCurrentIndex(max(self.account.findData(item.account_id), 0))

        self.month_checks: list[QCheckBox] = []
        selected = set(item.month_list) if item else set(range(1, 13))
        grid = QGridLayout()
        for m in range(1, 13):
            box = QCheckBox(month_abbreviation(m))
            box.setChecked(m in selected)
            self.month_checks.append(box)
            grid.addWidget(box, (m - 1) // 6, (m - 1) % 6)
        self.all_button = make_button(self.tr("Todos"), "square-check")
        self.none_button = make_button(self.tr("Ninguno"), "square")
        self.all_button.clicked.connect(lambda: self.set_months(range(1, 13)))
        self.none_button.clicked.connect(lambda: self.set_months([]))
        month_buttons = QHBoxLayout()
        month_buttons.addWidget(self.all_button)
        month_buttons.addWidget(self.none_button)
        month_buttons.addStretch(1)
        months_box = QVBoxLayout()
        months_box.addLayout(grid)
        months_box.addLayout(month_buttons)

        self.has_day = QCheckBox(self.tr("Día fijo del mes"))
        self.day = QSpinBox()
        self.day.setRange(1, 31)
        self.day.setValue(item.day if item and item.day else 1)
        self.has_day.setChecked(bool(item and item.day))
        self.day.setEnabled(self.has_day.isChecked())
        self.has_day.toggled.connect(self.day.setEnabled)
        day_row = QHBoxLayout()
        day_row.addWidget(self.has_day, 1)
        day_row.addWidget(self.day)

        self.match_text = QLineEdit(item.match_text or "" if item else "")
        self.match_text.setPlaceholderText(self.tr("Por defecto, el concepto"))
        self.match_text.setToolTip(self.tr(
            "Palabras que deben aparecer en el concepto del movimiento para reconocerlo."))

        self.start = _MonthLimit(self.tr("Desde"), item.start_month if item else None)
        self.end = _MonthLimit(self.tr("Hasta"), item.end_month if item else None)
        self.active = QCheckBox(self.tr("Activo"))
        self.active.setChecked(item.active if item else True)
        self.notes = QPlainTextEdit(item.notes or "" if item else "")
        self.notes.setFixedHeight(64)

        self.error = QLabel()
        self.error.setWordWrap(True)
        messages.set_message_style(self.error, "error")
        self.error.hide()

        form = QFormLayout()
        form.addRow(self.tr("Concepto:"), self.concept)
        form.addRow(self.tr("Importe:"), amount_row)
        form.addRow(self.tr("Categoría:"), self.category)
        form.addRow(self.tr("Cuenta:"), self.account)
        form.addRow(self.tr("Meses:"), months_box)
        form.addRow(self.tr("Día:"), day_row)
        form.addRow(self.tr("Reconocer por:"), self.match_text)
        form.addRow(self.tr("Vigencia:"), self.start)
        form.addRow("", self.end)
        form.addRow("", self.active)
        form.addRow(self.tr("Notas:"), self.notes)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(self.tr("Aceptar"))
        buttons.button(QDialogButtonBox.Cancel).setText(self.tr("Cancelar"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error)
        layout.addWidget(buttons)

    # ------------------------------------------------------------ meses
    def set_months(self, months: list[int] | range) -> None:
        wanted = set(months)
        for m, box in enumerate(self.month_checks, start=1):
            box.setChecked(m in wanted)

    def selected_months(self) -> list[int]:
        return [m for m, box in enumerate(self.month_checks, start=1) if box.isChecked()]

    # ----------------------------------------------------------- valores
    def _problem(self) -> str | None:
        if not self.concept.text().strip():
            return self.tr("El concepto no puede estar vacío.")
        try:
            cents = parse_money(self.amount.text())
        except ValueError:
            return self.tr("El importe no es válido (por ejemplo, 125,50).")
        if cents <= 0:
            return self.tr("El importe debe ser mayor que 0.")
        if not self.selected_months():
            return self.tr("Marca al menos un mes.")
        start, end = self.start.value(), self.end.value()
        if start and end and end < start:
            return self.tr("El mes final no puede ser anterior al inicial.")
        return None

    def item(self) -> FixedItem:
        """El gasto fijo descrito por el formulario (llamar solo si el diálogo se ha aceptado)."""
        cents = abs(parse_money(self.amount.text())) * int(self.kind.currentData())
        category = self.category.currentData()
        account = self.account.currentData()
        base = self._original or FixedItem(
            0, "", cents, None, None, 1, None, None, None, None, True, None, "")
        return replace(
            base,
            concept=self.concept.text().strip(),
            amount_cents=cents,
            category_id=None if category in (None, NO_CATEGORY) else int(category),
            account_id=None if account in (None, ANY_ACCOUNT) else int(account),
            months=months_to_mask(self.selected_months()),
            day=self.day.value() if self.has_day.isChecked() else None,
            match_text=self.match_text.text().strip() or None,
            start_month=self.start.value(),
            end_month=self.end.value(),
            active=self.active.isChecked(),
            notes=self.notes.toPlainText().strip() or None)

    def accept(self) -> None:
        problem = self._problem()
        if problem:
            self.error.setText(problem)
            self.error.show()
            return
        super().accept()


__all__ = ["FixedItemDialog", "mask_to_months", "month_abbreviation"]
