"""Diálogos de alta y edición de cuentas y de perfiles de banco."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from afm.db.models import Account, BankProfile
from afm.importing.mapping import MULTI_ROLES, ROLES, MappingProposal
from afm.importing.profiles import NO_HEADER, mapping_to_json
from afm.ui.mapping_widgets import MappingOptions, format_columns, parse_columns, role_text
from afm.ui.messages import set_message_style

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
    mapping: dict[str, Any]
    date_format: str
    decimal_sep: str
    thousands_sep: str
    amount_mode: str
    invert_sign: bool


class ProfileDialog(QDialog):
    """Nombre, hoja, fila de cabecera, rol de cada columna, formatos, modo e inversión del signo."""

    def __init__(self, profile: BankProfile | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Nuevo perfil de banco") if profile is None
                            else self.tr("Editar perfil de banco"))
        self._file_kind = profile.file_kind if profile else "csv"

        self.name_edit = QLineEdit()
        self.sheet_edit = QLineEdit()
        self.sheet_edit.setPlaceholderText(self.tr("(la primera con datos)"))
        self.options = MappingOptions()
        self.role_edits: dict[str, QLineEdit] = {}
        self.error = _error_label()

        columns = QGroupBox(self.tr("Columnas de cada rol (letras, p. ej. A o B, C)"))
        cform = QFormLayout(columns)
        for role in ROLES:
            edit = QLineEdit()
            edit.setPlaceholderText(self.tr("varias columnas permitidas") if role in MULTI_ROLES
                                    else "")
            self.role_edits[role] = edit
            cform.addRow(role_text(role), edit)

        if profile is not None:
            self.name_edit.setText(profile.name)
            self.sheet_edit.setText(profile.sheet_name or "")
            self.options.set_values(
                header_row=None if profile.header_row == NO_HEADER else profile.header_row,
                date_format=profile.date_format, decimal_sep=profile.decimal_sep,
                amount_mode=profile.amount_mode, invert_sign=profile.invert_sign)
            for role, value in profile.mapping.get("columns", {}).items():
                if role in self.role_edits:
                    cols = value if isinstance(value, list) else [value]
                    self.role_edits[role].setText(format_columns(cols))
        else:
            self.options.set_values(header_row=0, date_format="%d/%m/%Y", decimal_sep=",",
                                    amount_mode="single", invert_sign=False)

        top = QFormLayout()
        top.addRow(self.tr("Nombre"), self.name_edit)
        top.addRow(self.tr("Hoja"), self.sheet_edit)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.options)
        layout.addWidget(columns)
        layout.addWidget(self.error)
        layout.addWidget(_buttons(self))

    def _mapping(self) -> MappingProposal:
        cols: dict[str, int | list[int]] = {}
        for role, edit in self.role_edits.items():
            try:
                parsed = parse_columns(edit.text())
            except ValueError as exc:
                raise ValueError(
                    self.tr("Columna no válida para «{}»: {}").format(role_text(role), exc)
                ) from exc
            if not parsed:
                continue
            if role not in MULTI_ROLES and len(parsed) > 1:
                raise ValueError(self.tr("«{}» admite una sola columna.").format(role_text(role)))
            cols[role] = parsed if role in MULTI_ROLES else parsed[0]
        o = self.options.values()
        return MappingProposal(
            header_row=o["header_row"], columns=cols, date_format=str(o["date_format"]),  # type: ignore[arg-type]
            decimal_sep=str(o["decimal_sep"]), thousands_sep=str(o["thousands_sep"]),
            amount_mode=str(o["amount_mode"]), invert_sign=bool(o["invert_sign"]))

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
        return ProfileValues(
            name=self.name_edit.text().strip(), file_kind=self._file_kind,
            sheet_name=self.sheet_edit.text().strip() or None,
            header_row=NO_HEADER if m.header_row is None else m.header_row,
            mapping=mapping_to_json(m), date_format=m.date_format, decimal_sep=m.decimal_sep,
            thousands_sep=m.thousands_sep, amount_mode=m.amount_mode, invert_sign=m.invert_sign)
