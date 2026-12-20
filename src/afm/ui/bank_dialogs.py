"""Diálogos de alta y edición de cuentas y de perfiles de banco."""
from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.db.models import Account, BankProfile
from afm.i18n import format_date, format_money
from afm.importing.mapping import (
    ROLES,
    MappingProposal,
    apply_mapping,
    header_signature,
    propose_mapping,
)
from afm.importing.profiles import NO_HEADER, header_names, mapping_to_json, profile_headers
from afm.importing.readers import Grid, grid_from_text
from afm.ui.icons import amount_color
from afm.ui.mapping_widgets import (
    ColumnMultiCombo,
    MappingOptions,
    column_label,
    role_help,
    role_text,
)
from afm.ui.messages import set_message_style
from afm.ui.theme import current_theme, theme_manager
from afm.ui.widgets.buttons import make_button
from afm.ui.widgets.help import with_help

CURRENCIES = ("EUR", "USD", "GBP", "CHF")


def _buttons(dialog: QDialog) -> QDialogButtonBox:
    box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    box.button(QDialogButtonBox.Ok).setText(dialog.tr("Aceptar"))
    box.button(QDialogButtonBox.Cancel).setText(dialog.tr("Cancelar"))
    box.accepted.connect(dialog.accept)
    box.rejected.connect(dialog.reject)
    return box


def _error_label() -> QLabel:
    label = QLabel()
    set_message_style(label, "error")
    label.setWordWrap(True)
    label.hide()
    return label


@dataclass
class AccountValues:
    name: str
    iban: str | None
    currency: str
    bank_profile_id: int | None


class AccountDialog(QDialog):
    def __init__(self, profiles: list[BankProfile], account: Account | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Nueva cuenta") if account is None
                            else self.tr("Editar cuenta"))
        self.name_edit = QLineEdit()
        self.iban_edit = QLineEdit()
        self.currency_combo = QComboBox()
        self.currency_combo.addItems(CURRENCIES)
        self.profile_combo = QComboBox()
        self.profile_combo.addItem(self.tr("(sin perfil)"), None)
        for p in profiles:
            self.profile_combo.addItem(p.name, p.id)
        self.error = _error_label()

        if account is not None:
            self.name_edit.setText(account.name)
            self.iban_edit.setText(account.iban or "")
            if self.currency_combo.findText(account.currency) < 0:
                self.currency_combo.addItem(account.currency)
            self.currency_combo.setCurrentText(account.currency)
            self.profile_combo.setCurrentIndex(
                max(0, self.profile_combo.findData(account.bank_profile_id)))

        form = QFormLayout()
        form.addRow(self.tr("Nombre"), self.name_edit)
        form.addRow(self.tr("IBAN"), self.iban_edit)
        form.addRow(self.tr("Divisa"), self.currency_combo)
        form.addRow(self.tr("Perfil de banco"), self.profile_combo)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error)
        layout.addWidget(_buttons(self))

    def accept(self) -> None:
        if not self.name_edit.text().strip():
            self.error.setText(self.tr("El nombre de la cuenta no puede estar vacío."))
            self.error.show()
            return
        super().accept()

    def values(self) -> AccountValues:
        iban = self.iban_edit.text().replace(" ", "").upper()
        return AccountValues(self.name_edit.text().strip(), iban or None,
                             self.currency_combo.currentText(),
                             self.profile_combo.currentData())


@dataclass
class ProfileValues:
    name: str
    file_kind: str
    sheet_name: str | None
    header_row: int  # NO_HEADER (-1) si no hay cabecera
    mapping: dict[str, Any]  # incluye `headers` si se conocen los nombres de columna
    date_format: str
    decimal_sep: str
    thousands_sep: str
    amount_mode: str
    invert_sign: bool
    header_signature: str | None = None


COLUMN_ROLES = tuple(r for r in ROLES if r != "ignore")
DEFAULT_COLUMNS = 26  # sin nombres, se ofrecen las letras A–Z
PREVIEW_DELAY_MS = 250


def _with_alpha(color: str, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(alpha)
    return c


class ProfileDialog(QDialog):
    """Nombre, hoja, fila de cabecera, columna de cada rol (por nombre), formatos, modo e
    inversión del signo, con un ejemplo pegado que se interpreta al instante."""

    def __init__(self, profile: BankProfile | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Nuevo perfil de banco") if profile is None
                            else self.tr("Editar perfil de banco"))
        self.resize(1000, 650)
        self._file_kind = profile.file_kind if profile else "csv"
        self._saved_headers = profile_headers(profile) if profile else []
        self._saved_signature = profile.header_signature if profile else None

        self.name_edit = QLineEdit()
        self.sheet_edit = QLineEdit()
        self.sheet_edit.setPlaceholderText(self.tr("(la primera con datos)"))
        h_sheet = self.tr("Solo para Excel con varias hojas: nombre de la hoja con los movimientos. Si lo dejas vacío, se usa la primera hoja con datos.")
        self.sheet_edit.setToolTip(h_sheet)
        self.options = MappingOptions()
        self.role_combos: dict[str, QComboBox] = {}
        self.error = _error_label()

        columns = QGroupBox(self.tr("Columnas"))
        cform = QFormLayout(columns)
        for role in COLUMN_ROLES:
            combo: QComboBox = ColumnMultiCombo() if role == "concept" else QComboBox()
            if role != "concept":
                combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                combo.setMinimumContentsLength(18)
            combo.setToolTip(role_help(role))
            self.role_combos[role] = combo
            cform.addRow(with_help(role_text(role), role_help(role)), combo)

        selection: dict[str, list[int]] = {}
        if profile is not None:
            self.name_edit.setText(profile.name)
            self.sheet_edit.setText(profile.sheet_name or "")
            self.options.set_values(
                header_row=None if profile.header_row == NO_HEADER else profile.header_row,
                date_format=profile.date_format, decimal_sep=profile.decimal_sep,
                amount_mode=profile.amount_mode, invert_sign=profile.invert_sign)
            for role, value in profile.mapping.get("columns", {}).items():
                if role in self.role_combos:
                    selection[role] = list(value) if isinstance(value, list) else [value]
        else:
            self.options.set_values(header_row=0, date_format="%d/%m/%Y", decimal_sep=",",
                                    amount_mode="single", invert_sign=False)

        # --- ejemplo y vista previa
        self.example_edit = QPlainTextEdit()
        self.example_edit.setPlaceholderText(self.tr(
            "Pega aquí la línea de títulos y dos o tres movimientos, copiados del CSV o de Excel"))
        self.example_edit.setTabChangesFocus(True)
        self.detect_button = make_button(self.tr("Detectar columnas"), "wand-sparkles")
        self.detect_button.setEnabled(False)
        self.preview = QTableWidget(0, 6)
        self.preview.setHorizontalHeaderLabels([
            self.tr("Fecha"), self.tr("Fecha valor"), self.tr("Concepto"), self.tr("Importe"),
            self.tr("Saldo"), self.tr("Errores")])
        self.preview.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.preview.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.preview.verticalHeader().hide()
        self.preview.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.preview.horizontalHeader().setStretchLastSection(True)
        self.status = QLabel()
        self.status.setWordWrap(True)

        example = QGroupBox(self.tr("Probar con un ejemplo"))
        elay = QVBoxLayout(example)
        elay.addWidget(self.example_edit, 1)
        detect_row = QHBoxLayout()
        detect_row.addWidget(self.detect_button)
        detect_row.addStretch(1)
        elay.addLayout(detect_row)
        elay.addWidget(self.preview, 2)
        elay.addWidget(self.status)

        top = QFormLayout()
        top.addRow(self.tr("Nombre"), self.name_edit)
        top.addRow(with_help(self.tr("Hoja"), h_sheet), self.sheet_edit)
        left = QWidget()
        llay = QVBoxLayout(left)
        llay.setContentsMargins(0, 0, 0, 0)
        llay.addLayout(top)
        llay.addWidget(self.options)
        llay.addWidget(columns)
        llay.addStretch(1)
        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(left)
        splitter.addWidget(example)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([420, 560])
        layout = QVBoxLayout(self)
        layout.addWidget(splitter, 1)
        layout.addWidget(self.error)
        layout.addWidget(_buttons(self))

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(PREVIEW_DELAY_MS)
        self._timer.timeout.connect(self.refresh_preview)

        self._rebuild_columns(selection)
        self.refresh_preview()

        self.example_edit.textChanged.connect(self._example_changed)
        self.options.changed.connect(self._options_changed)
        for combo in self.role_combos.values():
            (combo.changed if isinstance(combo, ColumnMultiCombo)  # type: ignore[attr-defined]
             else combo.currentIndexChanged).connect(self._schedule)
        self.detect_button.clicked.connect(self.detect_columns)
        theme_manager().theme_changed.connect(self._schedule)

    # ------------------------------------------------------------ ejemplo y columnas
    def _example_grid(self) -> Grid | None:
        text = self.example_edit.toPlainText()
        if not text.strip():
            return None
        grid = grid_from_text(text)
        return grid if grid.rows else None

    def _has_header(self) -> bool:
        return self.options.get_header_row() is not None

    def _column_names(self, grid: Grid | None, selection: dict[str, list[int]]) -> list[str]:
        """Nombre de cada columna ("" si no tiene): el del ejemplo, el guardado en el perfil o,
        si no hay ninguno, las letras A–Z (o más si hay una columna elegida posterior)."""
        if grid is not None:
            width = max(len(r) for r in grid.rows)
            names = (header_names(grid, 0) or []) if self._has_header() else []
            return (names + [""] * width)[:max(width, len(names))]
        if self._saved_headers and self._has_header():
            return list(self._saved_headers)
        last = max((c for cols in selection.values() for c in cols), default=-1)
        return [""] * max(DEFAULT_COLUMNS, last + 1)

    def _selection(self) -> dict[str, list[int]]:
        out: dict[str, list[int]] = {}
        for role, combo in self.role_combos.items():
            if isinstance(combo, ColumnMultiCombo):
                cols = combo.checked_columns()
            else:
                data = combo.currentData()
                cols = [] if data is None else [int(data)]
            if cols:
                out[role] = cols
        return out

    def _rebuild_columns(self, selection: dict[str, list[int]] | None = None) -> None:
        """Rellena los desplegables con los nombres de columna, conservando lo elegido por número."""
        if selection is None:
            selection = self._selection()
        names = self._column_names(self._example_grid(), selection)
        for role, combo in self.role_combos.items():
            cols = selection.get(role, [])
            combo.blockSignals(True)
            try:
                if isinstance(combo, ColumnMultiCombo):
                    combo.set_columns(names)
                    combo.set_checked_columns(cols)
                else:
                    self._fill_single(combo, names, cols[0] if cols else None)
            finally:
                combo.blockSignals(False)

    def _fill_single(self, combo: QComboBox, names: Sequence[str], current: int | None) -> None:
        combo.clear()
        combo.addItem(self.tr("(ninguna)"), None)
        entries = list(range(len(names)))
        if current is not None and current >= len(names):
            entries.append(current)  # fuera de la lista: se conserva con su letra
        for j in entries:
            combo.addItem(column_label(j, names[j] if j < len(names) else ""), j)
        combo.setCurrentIndex(max(0, combo.findData(current)) if current is not None else 0)

    def _example_changed(self) -> None:
        self.detect_button.setEnabled(self._example_grid() is not None)
        self._rebuild_columns()
        self._schedule()

    def _options_changed(self) -> None:
        self._rebuild_columns()  # con o sin cabecera cambian los nombres
        self._schedule()

    def _schedule(self, *_args: object) -> None:
        self._timer.start()

    # ------------------------------------------------------------------- mapeo
    def _mapping(self) -> MappingProposal:
        cols: dict[str, int | list[int]] = {}
        for role, found in self._selection().items():
            cols[role] = found if isinstance(self.role_combos[role], ColumnMultiCombo) else found[0]
        o = self.options.values()
        return MappingProposal(
            header_row=o["header_row"], columns=cols, date_format=str(o["date_format"]),  # type: ignore[arg-type]
            decimal_sep=str(o["decimal_sep"]), thousands_sep=str(o["thousands_sep"]),
            amount_mode=str(o["amount_mode"]), invert_sign=bool(o["invert_sign"]))

    def _show_status(self, text: str, kind: str = "") -> None:
        set_message_style(self.status, kind)
        self.status.setText(text)

    def refresh_preview(self) -> None:
        """Aplica el mapeo al ejemplo pegado y rellena la tabla y la etiqueta de estado."""
        self._timer.stop()
        self.preview.setRowCount(0)
        grid = self._example_grid()
        if grid is None:
            self._show_status(self.tr("Pega un ejemplo para ver aquí cómo se leería."), "muted")
            return
        m = self._mapping()
        # El número de fila del control cuenta sobre el archivo real; en lo pegado la cabecera,
        # si la hay, es la primera línea.
        m = dataclasses.replace(m, header_row=0 if m.header_row is not None else None)
        problems = m.problems()
        if problems:
            self._show_status("\n".join(problems), "warning")
            return
        try:
            rows = apply_mapping(grid, m)
        except ValueError as exc:
            self._show_status(str(exc), "warning")
            return
        error_fill = QBrush(_with_alpha(current_theme().error, 70))
        self.preview.setRowCount(len(rows))
        for i, row in enumerate(rows):
            cells = [
                format_date(row.op_date) if row.op_date else "",
                format_date(row.value_date) if row.value_date else "",
                row.original_concept,
                "" if row.amount_cents is None else format_money(row.amount_cents),
                "" if row.balance_cents is None else format_money(row.balance_cents),
                "; ".join(row.errors),
            ]
            for j, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if j in (3, 4):
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if j == 3 and row.amount_cents is not None:
                    item.setForeground(QBrush(QColor(amount_color(row.amount_cents))))
                if row.errors:
                    item.setBackground(error_fill)
                self.preview.setItem(i, j, item)
        bad = sum(1 for r in rows if r.errors)
        self._show_status(self.tr("{} movimientos leídos, {} con errores").format(len(rows), bad),
                          "warning" if bad else "success")

    def detect_columns(self) -> None:
        """Propone las columnas y las opciones a partir del ejemplo pegado."""
        grid = self._example_grid()
        if grid is None:
            return
        p = propose_mapping(grid)
        header_row = self.options.get_header_row()
        if p.header_row is None:
            header_row = None
        elif header_row is None:
            header_row = 0
        self.options.set_values(
            header_row=header_row, date_format=p.date_format, decimal_sep=p.decimal_sep,
            amount_mode=p.amount_mode, invert_sign=p.invert_sign)
        selection = {role: p.cols(role) for role in COLUMN_ROLES if p.cols(role)}
        self._rebuild_columns(selection)
        self.refresh_preview()
        if p.warnings:
            text = "\n".join([self.status.text(), *p.warnings])
            self._show_status(text, "warning")

    # --------------------------------------------------------------- aceptar
    def accept(self) -> None:
        try:
            if not self.name_edit.text().strip():
                raise ValueError(self.tr("El nombre del perfil no puede estar vacío."))
            problems = self._mapping().problems()
            if problems:
                raise ValueError("\n".join(problems))
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        super().accept()

    def values(self) -> ProfileValues:
        m = self._mapping()
        grid = self._example_grid()
        headers: list[str] | None = None
        signature: str | None = None
        if m.header_row is not None:
            if grid is not None:
                headers = header_names(grid, 0)
                signature = header_signature(grid, 0)
            else:  # sin ejemplo se conserva lo que ya tenía el perfil
                headers = self._saved_headers or None
                signature = self._saved_signature
        return ProfileValues(
            name=self.name_edit.text().strip(), file_kind=self._file_kind,
            sheet_name=self.sheet_edit.text().strip() or None,
            header_row=NO_HEADER if m.header_row is None else m.header_row,
            mapping=mapping_to_json(m, headers), date_format=m.date_format,
            decimal_sep=m.decimal_sep, thousands_sep=m.thousands_sep,
            amount_mode=m.amount_mode, invert_sign=m.invert_sign, header_signature=signature)
