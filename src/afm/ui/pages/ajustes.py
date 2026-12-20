"""Página «Ajustes»: ubicación de datos, exportar/importar la BD, copias, CSV/Excel e idioma."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from PySide6.QtCore import QLocale, QSignalBlocker, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from afm.ai import categorize
from afm.ai import config as ai_config
from afm.ai.providers import PROVIDERS, AIError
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
from afm.ui.widgets.help import help_button
from afm.ui.workers import TaskRunner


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

        # ---- inteligencia artificial
        self.ai_enabled_check = QCheckBox(
            self.tr("Sugerir la categoría de los movimientos nuevos con IA"))
        self.ai_provider_combo = QComboBox()
        self.ai_model_edit = QLineEdit()
        self.ai_token_edit = QLineEdit()
        self.ai_token_edit.setEchoMode(QLineEdit.Password)
        self.ai_save_token_button = make_button(self.tr("Guardar token"), "save")
        self.ai_delete_token_button = make_button(self.tr("Borrar token"), "trash-2", role="danger")
        self.ai_test_button = make_button(self.tr("Probar conexión"), "wand-sparkles")
        self.ai_status = QLabel()
        self.ai_status.setWordWrap(True)
        self._ai_runner = TaskRunner(self)

        privacy = QLabel(self.tr(
            "Solo se envía el concepto del movimiento, si es ingreso o gasto, y los nombres de "
            "tus categorías. Nunca importes, fechas ni cuentas. El token se guarda en tu carpeta "
            "de datos, fuera de la base de datos."))
        privacy.setWordWrap(True)
        token_help = self.tr(
            "Crea un token de acceso personal (PAT) de grano fino en GitHub: Settings → "
            "Developer settings → Personal access tokens → Fine-grained tokens, con el permiso "
            "«Models: read».")
        self.ai_help_label = QLabel(token_help)
        self.ai_help_label.setWordWrap(True)

        ai_box = QGroupBox(self.tr("Inteligencia artificial"))
        v = QVBoxLayout(ai_box)
        v.addWidget(self.ai_enabled_check)
        v.addWidget(privacy)
        self.ai_controls = QWidget()
        cv = QVBoxLayout(self.ai_controls)
        cv.setContentsMargins(0, 0, 0, 0)
        for text, widget in ((self.tr("Proveedor:"), self.ai_provider_combo),
                             (self.tr("Modelo:"), self.ai_model_edit)):
            row = QHBoxLayout()
            row.addWidget(QLabel(text))
            row.addWidget(widget, 1)
            cv.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel(self.tr("Token:")))
        row.addWidget(self.ai_token_edit, 1)
        row.addWidget(help_button(token_help))
        cv.addLayout(row)
        cv.addWidget(self.ai_help_label)
        row = QHBoxLayout()
        row.addWidget(self.ai_save_token_button)
        row.addWidget(self.ai_delete_token_button)
        row.addWidget(self.ai_test_button)
        row.addStretch(1)
        cv.addLayout(row)
        cv.addWidget(self.ai_status)
        v.addWidget(self.ai_controls)

        layout = QVBoxLayout(self)
        layout.addWidget(heading)
        layout.addWidget(data_box)
        layout.addWidget(backups_box)
        layout.addWidget(appearance_box)
        layout.addWidget(lang_box)
        layout.addWidget(ai_box)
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
        self.ai_enabled_check.toggled.connect(self._ai_enabled_changed)
        self.ai_provider_combo.currentIndexChanged.connect(self._ai_provider_changed)
        self.ai_model_edit.editingFinished.connect(self._ai_model_changed)
        self.ai_save_token_button.clicked.connect(self.ai_save_token)
        self.ai_delete_token_button.clicked.connect(self.ai_delete_token)
        self.ai_test_button.clicked.connect(self.ai_test_connection)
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
        self._fill_ai()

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

    # ------------------------------------------------------------ inteligencia artificial
    def _fill_ai(self) -> None:
        try:
            with open_db(self._db_path) as conn:
                enabled = ai_config.is_enabled(conn)
                provider = ai_config.get_provider_name(conn)
                model = services.get_setting(conn, ai_config.KEY_MODEL) or ""
        except sqlite3.Error:
            enabled, provider, model = False, ai_config.DEFAULT_PROVIDER, ""
        widgets = (self.ai_enabled_check, self.ai_provider_combo, self.ai_model_edit)
        blockers = [QSignalBlocker(w) for w in widgets]
        self.ai_enabled_check.setChecked(enabled)
        self.ai_provider_combo.clear()
        for key in PROVIDERS:
            self.ai_provider_combo.addItem(self.tr("GitHub Copilot (GitHub Models)"), key)
        self.ai_provider_combo.setCurrentIndex(max(self.ai_provider_combo.findData(provider), 0))
        self.ai_model_edit.setText(model)
        for b in blockers:
            b.unblock()
        cls = PROVIDERS.get(provider) or PROVIDERS[ai_config.DEFAULT_PROVIDER]
        self.ai_model_edit.setPlaceholderText(cls.default_model)
        self._update_ai_state()

    def _update_ai_state(self) -> None:
        self.ai_controls.setEnabled(self.ai_enabled_check.isChecked())
        self.ai_token_edit.setPlaceholderText(
            self.tr("Token guardado") if ai_config.load_token() else "")
        self.ai_delete_token_button.setEnabled(ai_config.load_token() is not None)

    def _set_ai_status(self, text: str, kind: str = "") -> None:
        self.ai_status.setText(text)
        messages.set_message_style(self.ai_status, kind)

    def _ai_enabled_changed(self, checked: bool) -> None:
        with open_db(self._db_path) as conn:
            ai_config.set_enabled(conn, checked)
        self._update_ai_state()

    def _ai_provider_changed(self) -> None:
        with open_db(self._db_path) as conn:
            ai_config.set_provider_name(conn, self.ai_provider_combo.currentData())
        self._fill_ai()

    def _ai_model_changed(self) -> None:
        with open_db(self._db_path) as conn:
            ai_config.set_model(conn, self.ai_model_edit.text())

    def ai_save_token(self) -> None:
        token = self.ai_token_edit.text().strip()
        if not token:
            self._set_ai_status(self.tr("Escribe el token antes de guardarlo."), "warning")
            return
        try:
            ai_config.save_token(token)
        except OSError as e:
            self._set_ai_status(str(e), "error")
            return
        self.ai_token_edit.clear()
        self._update_ai_state()
        self._set_ai_status(self.tr("Token guardado."), "success")

    def ai_delete_token(self) -> None:
        try:
            ai_config.save_token(None)
        except OSError as e:
            self._set_ai_status(str(e), "error")
            return
        self.ai_token_edit.clear()
        self._update_ai_state()
        self._set_ai_status(self.tr("Token borrado."), "success")

    def ai_test_connection(self) -> None:
        with open_db(self._db_path) as conn:
            provider = ai_config.make_provider(conn)
        if provider is None:
            self._set_ai_status(self.tr("Falta el token."), "error")
            return
        self.ai_test_button.setEnabled(False)
        self._set_ai_status(self.tr("Probando la conexión…"))
        self._ai_runner.run(lambda: categorize.test_connection(provider),
                            self._ai_test_done, self._ai_test_failed, background=True)

    def _ai_test_done(self, _result: object) -> None:
        self.ai_test_button.setEnabled(True)
        self._set_ai_status(self.tr("Conexión correcta"), "success")

    def _ai_test_failed(self, exc: Exception) -> None:
        self.ai_test_button.setEnabled(True)
        self._set_ai_status(str(exc) if isinstance(exc, AIError) else repr(exc), "error")
