"""Página «Bancos»: perfiles de banco y cuentas (alta, edición y borrado)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.db import services
from afm.importing import pipeline
from afm.ui import messages
from afm.ui.bank_dialogs import AccountDialog, ProfileDialog
from afm.ui.dbaccess import open_db
from afm.ui.widgets.buttons import make_button, page_header

ID_ROLE = Qt.UserRole


class _ListPanel(QGroupBox):
    """Lista con los botones Añadir, Editar y Borrar."""

    def __init__(self, title: str, *, primary_add: bool = False) -> None:
        super().__init__(title)
        self.list = QListWidget()
        self.add_button = make_button(self.tr("Añadir…"), "plus", role="primary" if primary_add else "normal")
        self.edit_button = make_button(self.tr("Editar…"), "pencil")
        self.delete_button = make_button(self.tr("Borrar"), "trash-2", role="danger")
        buttons = QHBoxLayout()
        for b in (self.add_button, self.edit_button, self.delete_button):
            buttons.addWidget(b)
        buttons.addStretch(1)
        layout = QVBoxLayout(self)
        layout.addWidget(self.list, 1)
        layout.addLayout(buttons)
        self.list.currentItemChanged.connect(self._update_buttons)
        self._update_buttons()

    def _update_buttons(self) -> None:
        has = self.selected_id() is not None
        self.edit_button.setEnabled(has)
        self.delete_button.setEnabled(has)

    def selected_id(self) -> int | None:
        item = self.list.currentItem()
        return None if item is None else item.data(ID_ROLE)

    def set_items(self, items: list[tuple[int, str]], select_id: int | None = None) -> None:
        self.list.clear()
        for item_id, text in items:
            item = QListWidgetItem(text)
            item.setData(ID_ROLE, item_id)
            self.list.addItem(item)
            if item_id == select_id:
                self.list.setCurrentItem(item)
        self._update_buttons()


class BanksPage(QWidget):
    def __init__(self, db_path: Path | str | None = None) -> None:
        super().__init__()
        self.title = self.tr("Bancos")
        self._db_path = db_path

        heading = page_header(self.title, "landmark")

        self.profiles = _ListPanel(self.tr("Perfiles de banco"), primary_add=True)
        self.accounts = _ListPanel(self.tr("Cuentas"))
        self.profiles.add_button.clicked.connect(self.add_profile)
        self.profiles.edit_button.clicked.connect(self.edit_profile)
        self.profiles.delete_button.clicked.connect(self.delete_profile)
        self.profiles.list.itemDoubleClicked.connect(lambda _i: self.edit_profile())
        self.accounts.add_button.clicked.connect(self.add_account)
        self.accounts.edit_button.clicked.connect(self.edit_account)
        self.accounts.delete_button.clicked.connect(self.delete_account)
        self.accounts.list.itemDoubleClicked.connect(lambda _i: self.edit_account())

        lists = QHBoxLayout()
        lists.addWidget(self.profiles)
        lists.addWidget(self.accounts)
        layout = QVBoxLayout(self)
        layout.addWidget(heading)
        layout.addLayout(lists, 1)
        self.refresh()

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self.refresh()

    # ------------------------------------------------------------ datos
    def refresh(self, *, profile_id: int | None = None, account_id: int | None = None) -> None:
        with open_db(self._db_path) as conn:
            profiles = services.list_profiles(conn)
            accounts = services.list_accounts(conn)
        names = {p.id: p.name for p in profiles}
        self.profiles.set_items([(p.id, p.name) for p in profiles],
                                profile_id or self.profiles.selected_id())
        self.accounts.set_items(
            [(a.id, a.name if a.bank_profile_id is None
              else "{} ({})".format(a.name, names.get(a.bank_profile_id, "")))
             for a in accounts],
            account_id or self.accounts.selected_id())

    def _report(self, text: str) -> None:
        messages.warn(self, self.tr("No se ha podido completar la operación"), text)

    # ---------------------------------------------------------- perfiles
    def add_profile(self) -> None:
        dlg = ProfileDialog(parent=self)
        if dlg.exec() != ProfileDialog.Accepted:
            return
        v = dlg.values()
        try:
            with open_db(self._db_path) as conn:
                p = services.create_profile(
                    conn, v.name, file_kind=v.file_kind, sheet_name=v.sheet_name,
                    header_row=v.header_row, mapping=v.mapping, date_format=v.date_format,
                    decimal_sep=v.decimal_sep, thousands_sep=v.thousands_sep,
                    amount_mode=v.amount_mode, invert_sign=v.invert_sign,
                    header_signature=v.header_signature)
        except sqlite3.IntegrityError:
            self._report(self.tr("Ya existe un perfil llamado «{}».").format(v.name))
            return
        self.refresh(profile_id=p.id)

    def edit_profile(self) -> None:
        pid = self.profiles.selected_id()
        if pid is None:
            return
        with open_db(self._db_path) as conn:
            profile = services.get_profile(conn, pid)
        if profile is None:
            self.refresh()
            return
        dlg = ProfileDialog(profile, parent=self)
        if dlg.exec() != ProfileDialog.Accepted:
            return
        v = dlg.values()
        profile.name, profile.file_kind, profile.sheet_name = v.name, v.file_kind, v.sheet_name
        profile.header_row, profile.mapping = v.header_row, v.mapping
        profile.date_format, profile.decimal_sep = v.date_format, v.decimal_sep
        profile.thousands_sep, profile.amount_mode = v.thousands_sep, v.amount_mode
        profile.invert_sign = v.invert_sign
        profile.header_signature = v.header_signature
        try:
            with open_db(self._db_path) as conn:
                services.update_profile(conn, profile)
        except sqlite3.IntegrityError:
            self._report(self.tr("Ya existe un perfil llamado «{}».").format(v.name))
            return
        self.refresh(profile_id=pid)

    def delete_profile(self) -> None:
        pid = self.profiles.selected_id()
        if pid is None:
            return
        name = self.profiles.list.currentItem().text()
        if not messages.confirm(
                self, self.tr("Borrar perfil"),
                self.tr("¿Borrar el perfil «{}»? Las cuentas que lo usan se quedarán sin perfil.")
                .format(name)):
            return
        with open_db(self._db_path) as conn:
            services.delete_profile(conn, pid)
        self.refresh()

    # ----------------------------------------------------------- cuentas
    def add_account(self) -> None:
        with open_db(self._db_path) as conn:
            profiles = services.list_profiles(conn)
        dlg = AccountDialog(profiles, parent=self)
        if dlg.exec() != AccountDialog.Accepted:
            return
        v = dlg.values()
        with open_db(self._db_path) as conn:
            acc = services.create_account(conn, v.name, bank_profile_id=v.bank_profile_id,
                                          iban=v.iban, currency=v.currency)
        self.refresh(account_id=acc.id)

    def edit_account(self) -> None:
        aid = self.accounts.selected_id()
        if aid is None:
            return
        with open_db(self._db_path) as conn:
            account = services.get_account(conn, aid)
            profiles = services.list_profiles(conn)
        if account is None:
            self.refresh()
            return
        dlg = AccountDialog(profiles, account, parent=self)
        if dlg.exec() != AccountDialog.Accepted:
            return
        v = dlg.values()
        with open_db(self._db_path) as conn:
            services.update_account(conn, aid, name=v.name, bank_profile_id=v.bank_profile_id,
                                    iban=v.iban, currency=v.currency)
        self.refresh(account_id=aid)

    def delete_account(self) -> None:
        aid = self.accounts.selected_id()
        if aid is None:
            return
        with open_db(self._db_path) as conn:
            account = services.get_account(conn, aid)
            if account is None:
                self.refresh()
                return
            if pipeline.list_imports(aid, conn=conn):
                self._report(self.tr(
                    "La cuenta «{}» tiene importaciones. Deshazlas antes en la página "
                    "«Importar» para poder borrarla.").format(account.name))
                return
        if not messages.confirm(self, self.tr("Borrar cuenta"),
                                self.tr("¿Borrar la cuenta «{}»?").format(account.name)):
            return
        try:
            with open_db(self._db_path) as conn:
                services.delete_account(conn, aid)
        except sqlite3.IntegrityError:
            self._report(self.tr("La cuenta «{}» tiene datos asociados y no se puede borrar.")
                         .format(account.name))
            return
        self.refresh()
