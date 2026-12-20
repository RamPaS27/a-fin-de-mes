"""Página «Ajustes»: ubicación de datos, exportar/importar la BD, copias, CSV/Excel e idioma."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from PySide6.QtCore import QLocale, QSignalBlocker, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from afm.analytics.export import export_transactions
from afm.db import backup, paths, services
from afm.db.backup import BackupError
from afm.i18n import DEFAULT_LANGUAGE, LOCALES_DIR, get_language
from afm.ui import messages
from afm.ui.dbaccess import open_db
from afm.ui.theme import (
    DEFAULT_THEME_KEY,
    THEME_KEYS,
    apply_theme,
    save_theme_key,
    saved_theme_key,
    theme_display_name,
)
from afm.ui.widgets.buttons import make_button, page_header


def available_languages() -> list[tuple[str, str]]:
    """(código, nombre) de los idiomas: «es_ES» más los `afm_<código>.qm` de `locales/`."""
    langs = {DEFAULT_LANGUAGE: "Español"}
    if LOCALES_DIR.is_dir():
        for qm in sorted(LOCALES_DIR.glob("afm_*.qm")):
            code = qm.stem[len("afm_"):]
            if code != DEFAULT_LANGUAGE:
                name = QLocale(code).nativeLanguageName()
                langs[code] = name[:1].upper() + name[1:] if name else code
    return list(langs.items())


def _format_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1024 / 1024:.1f} MB"


class AjustesPage(QWidget):
    database_replaced = Signal()  # tras importar o restaurar: hay que recargar todas las páginas

    def __init__(self, db_path: Path | str | None = None) -> None:
        super().__init__()
        self.title = self.tr("Ajustes")
        self._db_path = db_path

        heading = page_header(self.title, "settings")

        # ---- datos
        self.path_label = QLabel()
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(self.path_label.textInteractionFlags()
                                                | self.path_label.textInteractionFlags().TextSelectableByMouse)
        self.portable_label = QLabel()
        self.open_folder_button = make_button(self.tr("Abrir carpeta"), "folder-open")
        self.export_db_button = make_button(self.tr("Exportar base de datos…"), "download")
        self.import_db_button = make_button(self.tr("Importar base de datos…"), "upload", role="danger")
        self.export_tx_button = make_button(self.tr("Exportar movimientos…"), "file-spreadsheet")
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)

        data_box = QGroupBox(self.tr("Datos"))
        v = QVBoxLayout(data_box)
        v.addWidget(self.path_label)
        v.addWidget(self.portable_label)
        row = QHBoxLayout()
        for b in (self.open_folder_button, self.export_db_button, self.import_db_button,
                  self.export_tx_button):
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)

        # ---- copias
        self.backups_list = QListWidget()
        self.restore_button = make_button(self.tr("Restaurar"), "history", role="danger")
        self.open_backups_button = make_button(self.tr("Abrir carpeta de copias"), "folder-open")
        self.keep_spin = QSpinBox()
        self.keep_spin.setRange(1, 1000)
        backups_box = QGroupBox(self.tr("Copias de seguridad"))
        v = QVBoxLayout(backups_box)
        v.addWidget(self.backups_list)
        row = QHBoxLayout()
        row.addWidget(self.restore_button)
        row.addWidget(self.open_backups_button)
        row.addStretch(1)
        row.addWidget(QLabel(self.tr("Copias a conservar:")))
        row.addWidget(self.keep_spin)
        v.addLayout(row)

        # ---- idioma
        self.language_combo = QComboBox()
        lang_box = QGroupBox(self.tr("Idioma"))
        v = QVBoxLayout(lang_box)
        v.addWidget(self.language_combo)

        # ---- apariencia
        self.theme_combo = QComboBox()
        appearance_box = QGroupBox(self.tr("Apariencia"))
        v = QVBoxLayout(appearance_box)
        row = QHBoxLayout()
        row.addWidget(QLabel(self.tr("Tema:")))
        row.addWidget(self.theme_combo, 1)
        v.addLayout(row)

        layout = QVBoxLayout(self)
        layout.addWidget(heading)
        layout.addWidget(data_box)
        layout.addWidget(backups_box)
        layout.addWidget(appearance_box)
        layout.addWidget(lang_box)
        layout.addWidget(self.status_label)
        layout.addStretch(1)

        self.open_folder_button.clicked.connect(self.open_data_folder)
        self.open_backups_button.clicked.connect(self.open_backups_folder)
        self.export_db_button.clicked.connect(self.export_db)
        self.import_db_button.clicked.connect(self.import_db)
        self.export_tx_button.clicked.connect(self.export_movements)
        self.restore_button.clicked.connect(self.restore_selected)
        self.backups_list.itemSelectionChanged.connect(self._update_buttons)
        self.keep_spin.editingFinished.connect(self._save_keep)
        self.language_combo.currentIndexChanged.connect(self._language_changed)
        self.theme_combo.currentIndexChanged.connect(self._theme_changed)
        self.refresh()

    # ------------------------------------------------------------ rutas
    @property
    def db_file(self) -> Path:
        return Path(self._db_path) if self._db_path else paths.db_path()

    @property
    def backups_dir(self) -> Path:
        return self.db_file.parent / paths.BACKUPS_DIRNAME

    def refresh(self) -> None:
        self.path_label.setText(self.tr("Base de datos: {}").format(self.db_file))
        portable = paths.portable_base() is not None
        self.portable_label.setText(self.tr("Modo portable: {}").format(
            self.tr("activado") if portable else self.tr("desactivado")))
        with QSignalBlocker(self.keep_spin):
            self.keep_spin.setValue(backup.get_keep(self.db_file))
        self._fill_backups()
        self._fill_languages()
        self._fill_themes()

    def _fill_backups(self) -> None:
        self.backups_list.clear()
        loc = QLocale()
        for info in backup.list_backups(self.db_file, self.backups_dir):
            text = self.tr("{} — {}").format(
                loc.toString(info.created, QLocale.ShortFormat), _format_size(info.size_bytes))
            item = QListWidgetItem(text)
            item.setData(0x0100, str(info.path))
            self.backups_list.addItem(item)
        self._update_buttons()

    def _fill_languages(self) -> None:
        try:
            with open_db(self._db_path) as conn:
                current = get_language(conn)
        except sqlite3.Error:
            current = DEFAULT_LANGUAGE
        with QSignalBlocker(self.language_combo):
            self.language_combo.clear()
            for code, name in available_languages():
                self.language_combo.addItem(name, code)
            idx = self.language_combo.findData(current)
            self.language_combo.setCurrentIndex(max(idx, 0))

    def _fill_themes(self) -> None:
        try:
            with open_db(self._db_path) as conn:
                current = saved_theme_key(conn)
        except sqlite3.Error:
            current = DEFAULT_THEME_KEY
        with QSignalBlocker(self.theme_combo):
            self.theme_combo.clear()
            for key in THEME_KEYS:
                self.theme_combo.addItem(theme_display_name(key), key)
            self.theme_combo.setCurrentIndex(max(self.theme_combo.findData(current), 0))

    def _update_buttons(self) -> None:
        self.restore_button.setEnabled(self.backups_list.currentItem() is not None)

    @staticmethod
    def _open_folder(folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def open_data_folder(self) -> None:
        self._open_folder(self.db_file.parent)

    def open_backups_folder(self) -> None:
        self._open_folder(self.backups_dir)

    # ------------------------------------------------------------ exportar / importar
    def export_db(self) -> Path | None:
        path = messages.ask_save_file(self, self.tr("Exportar base de datos"),
                                      "afm.sqlite", self.tr("Base de datos SQLite (*.sqlite)"))
        if not path:
            return None
        if not path.lower().endswith(".sqlite"):
            path += ".sqlite"
        try:
            out = backup.export_database(path, self.db_file)
        except BackupError as e:
            messages.warn(self, self.tr("No se ha podido exportar"), str(e))
            return None
        self.status_label.setText(self.tr("Base de datos exportada a {}").format(out))
        return out

    def import_db(self) -> bool:
        path = messages.ask_open_file(self, self.tr("Importar base de datos"),
                                      self.tr("Base de datos SQLite (*.sqlite *.db);;Todos (*)"))
        if not path:
            return False
        try:
            backup.validate_database_file(path)
        except BackupError as e:
            messages.warn(self, self.tr("No se puede importar"), str(e))
            return False
        return self._replace(path)

    def restore_selected(self) -> bool:
        item = self.backups_list.currentItem()
        if item is None:
            return False
        return self._replace(item.data(0x0100), restore=True)

    def _replace(self, path: str, *, restore: bool = False) -> bool:
        if not messages.confirm(
                self, self.tr("Reemplazar los datos"),
                self.tr("Esto reemplazará todos los datos actuales por los del archivo. "
                        "Antes se hará una copia de seguridad de los datos actuales.\n\n"
                        "¿Continuar?")):
            return False
        try:
            (backup.restore_backup if restore else backup.import_database)(
                path, self.db_file, self.backups_dir)
        except BackupError as e:
            messages.warn(self, self.tr("No se puede importar"), str(e))
            return False
        self.refresh()
        self.status_label.setText(self.tr("Datos reemplazados desde {}").format(path))
        self.database_replaced.emit()
        return True

    def export_movements(self) -> Path | None:
        path = messages.ask_save_file(
            self, self.tr("Exportar movimientos"), "movimientos.xlsx",
            self.tr("Libro de Excel (*.xlsx);;CSV (*.csv)"))
        if not path:
            return None
        if not path.lower().endswith((".xlsx", ".csv")):
            path += ".xlsx"
        try:
            with open_db(self._db_path) as conn:
                out = export_transactions(conn, path)
        except OSError as e:
            messages.warn(self, self.tr("No se ha podido exportar"), str(e))
            return None
        self.status_label.setText(self.tr("Movimientos exportados a {}").format(out))
        return out

    # ------------------------------------------------------------ ajustes
    def _save_keep(self) -> None:
        with open_db(self._db_path) as conn:
            services.set_setting(conn, "backup_keep", str(self.keep_spin.value()))

    def _language_changed(self) -> None:
        code = self.language_combo.currentData()
        with open_db(self._db_path) as conn:
            services.set_setting(conn, "language", code)
        messages.info(self, self.tr("Idioma"),
                      self.tr("Reinicia la aplicación para aplicar el nuevo idioma."))

    def _theme_changed(self) -> None:
        """Aplica el tema al momento (sin reiniciar) y lo guarda."""
        key = self.theme_combo.currentData()
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, key)
        save_theme_key(key, self._db_path)

    def set_theme_key(self, key: str) -> None:
        """Refleja en el combo un tema cambiado desde fuera (p. ej. el botón sol/luna)."""
        with QSignalBlocker(self.theme_combo):
            self.theme_combo.setCurrentIndex(max(self.theme_combo.findData(key), 0))
