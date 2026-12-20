"""Asistente de importación: archivo y cuenta, hoja, mapeo, vista previa y confirmación."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QWizard,
    QWizardPage,
)

from afm.db import services
from afm.db.models import BankProfile
from afm.i18n import format_date, format_money
from afm.importing import profiles as profile_service
from afm.importing.mapping import (
    MULTI_ROLES,
    ROLES,
    MappingProposal,
    propose_mapping,
)
from afm.importing.pipeline import ImportPreview, commit_import, preview_import
from afm.importing.readers import Grid, detect_kind, read_grid
from afm.ui import messages
from afm.ui.bank_dialogs import AccountDialog
from afm.ui.dbaccess import open_db
from afm.ui.duplicates_dialog import DuplicatesDialog
from afm.ui.mapping_widgets import (
    MappingOptions,
    column_letter,
    confidence_color,
    confidence_level,
    role_text,
)
from afm.ui.messages import set_message_style
from afm.ui.theme import current_theme, theme_manager
from afm.ui.widgets.buttons import make_button
from afm.ui.workers import TaskRunner, is_large

PAGE_FILE, PAGE_SHEET, PAGE_MAPPING, PAGE_PREVIEW, PAGE_CONFIRM = range(5)
MAPPING_PREVIEW_ROWS = 30
FILE_FILTER_EXTENSIONS = "*.xlsx *.xls *.csv *.html *.htm"
ERROR_STYLE = "error"  # tipos de mensaje de `set_message_style`
WARNING_STYLE = "warning"


@dataclass
class ImportSession:
    """Estado compartido por las páginas."""

    path: str = ""
    account_id: int | None = None
    grid: Grid | None = None
    sheet: str | None = None
    grid_version: int = 0  # cambia cada vez que se lee otra rejilla
    mapping: MappingProposal | None = None
    profile_id: int | None = None
    preview: ImportPreview | None = None
    account_name: str = ""
    categories: dict[int, str] = field(default_factory=dict)
    tags: dict[int, str] = field(default_factory=dict)

    @property
    def rows(self) -> int:
        return len(self.grid.rows) if self.grid else 0


@dataclass
class PreviewResult:
    preview: ImportPreview
    categories: dict[int, str]
    tags: dict[int, str]
    account_name: str


def _status_label() -> QLabel:
    label = QLabel()
    label.setWordWrap(True)
    label.hide()
    return label


def _with_alpha(color: str, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(alpha)
    return c


def _show(label: QLabel, text: str, style: str = "") -> None:
    set_message_style(label, style)
    label.setText(text)
    label.setVisible(bool(text))


def _big_font(label: QLabel) -> None:
    font = label.font()
    font.setBold(True)
    label.setFont(font)


# ------------------------------------------------------------------ asistente
class ImportWizard(QWizard):
    """Asistente en cinco pasos. Emite `imported(import_id)` al terminar."""

    imported = Signal(int)

    def __init__(self, db_path: Path | str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Importar movimientos"))
        self.setOption(QWizard.NoBackButtonOnStartPage)
        self.resize(900, 640)
        self.db_path = db_path
        self.session = ImportSession()
        self.runner = TaskRunner(self)
        self.import_id: int | None = None
        self.committing = False

        self.file_page = FilePage(self)
        self.sheet_page = SheetPage(self)
        self.mapping_page = MappingPage(self)
        self.preview_page = PreviewPage(self)
        self.confirm_page = ConfirmPage(self)
        for page_id, page in (
            (PAGE_FILE, self.file_page), (PAGE_SHEET, self.sheet_page),
            (PAGE_MAPPING, self.mapping_page), (PAGE_PREVIEW, self.preview_page),
            (PAGE_CONFIRM, self.confirm_page),
        ):
            self.setPage(page_id, page)
        self.setStartId(PAGE_FILE)

        self.setButtonText(QWizard.NextButton, self.tr("Siguiente >"))
        self.setButtonText(QWizard.BackButton, self.tr("< Atrás"))
        self.setButtonText(QWizard.CancelButton, self.tr("Cancelar"))
        self.setButtonText(QWizard.FinishButton, self.tr("Importar"))

    # Lectura del archivo: siempre en segundo plano (no se sabe su tamaño hasta leerlo) --------
    def load_grid(self, path: str, sheet: str | None, on_done, on_error) -> None:  # type: ignore[no-untyped-def]
        self.runner.run(lambda: read_grid(path, sheet), on_done, on_error, background=True)

    def set_grid(self, path: str, grid: Grid) -> None:
        s = self.session
        s.path, s.grid = path, grid
        s.sheet = grid.sheet or None
        s.grid_version += 1
        s.mapping = s.preview = s.profile_id = None

    # Confirmación ----------------------------------------------------------------------
    def done(self, result: int) -> None:
        if self.committing:  # no se puede cancelar a medias
            return
        if result == QDialog.Accepted and self.import_id is None:
            self._commit()
            return
        super().done(result)

    def _commit(self) -> None:
        s = self.session
        preview = s.preview
        assert preview is not None
        profile_id, filename, db_path = s.profile_id, Path(s.path).name, self.db_path

        def job() -> int:
            with open_db(db_path) as conn:
                return commit_import(preview, filename, profile_id, conn=conn)

        self.committing = True
        self.button(QWizard.CancelButton).setEnabled(False)
        self.button(QWizard.BackButton).setEnabled(False)
        self.confirm_page.set_committing(True)
        self.runner.run(job, self._committed, self._commit_failed,
                        background=is_large(preview.rows_total))

    def _committed(self, import_id: object) -> None:
        self.committing = False
        self.import_id = int(import_id)  # type: ignore[call-overload]
        self.imported.emit(self.import_id)
        super().done(QDialog.Accepted)

    def _commit_failed(self, exc: Exception) -> None:
        self.committing = False
        self.button(QWizard.CancelButton).setEnabled(True)
        self.button(QWizard.BackButton).setEnabled(True)
        self.confirm_page.set_committing(False)
        self.confirm_page.show_error(
            self.tr("No se ha podido importar: {}").format(exc))


# ----------------------------------------------------------- 1. archivo y cuenta
class FilePage(QWizardPage):
    def __init__(self, wizard: ImportWizard) -> None:
        super().__init__()
        self.wiz = wizard
        self.setTitle(self.tr("Archivo y cuenta"))
        self.setSubTitle(self.tr("Elige el extracto del banco (.xlsx, .xls, .csv o .html) "
                                 "y la cuenta a la que pertenece."))
        self._loading = False
        self._token = 0

        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText(self.tr("Ruta del archivo"))
        self.browse_button = make_button(self.tr("Examinar…"), "folder-search")
        self.account_combo = QComboBox()
        self.new_account_button = make_button(self.tr("Nueva cuenta…"), "plus")
        self.status = _status_label()
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()

        file_row = QHBoxLayout()
        file_row.addWidget(self.path_edit, 1)
        file_row.addWidget(self.browse_button)
        account_row = QHBoxLayout()
        account_row.addWidget(self.account_combo, 1)
        account_row.addWidget(self.new_account_button)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(self.tr("Archivo")))
        layout.addLayout(file_row)
        layout.addSpacing(12)
        layout.addWidget(QLabel(self.tr("Cuenta")))
        layout.addLayout(account_row)
        layout.addSpacing(12)
        layout.addWidget(self.progress)
        layout.addWidget(self.status)
        layout.addStretch(1)

        self.browse_button.clicked.connect(self.browse)
        self.path_edit.editingFinished.connect(self._load)
        self.account_combo.currentIndexChanged.connect(self._account_changed)
        self.new_account_button.clicked.connect(self.new_account)
        self.reload_accounts()

    # --- cuentas
    def reload_accounts(self, select_id: int | None = None) -> None:
        with open_db(self.wiz.db_path) as conn:
            accounts = services.list_accounts(conn)
        keep = select_id if select_id is not None else self.account_combo.currentData()
        self.account_combo.blockSignals(True)
        self.account_combo.clear()
        for a in accounts:
            self.account_combo.addItem(a.name, a.id)
        i = self.account_combo.findData(keep)
        self.account_combo.setCurrentIndex(i if i >= 0 else (0 if accounts else -1))
        self.account_combo.blockSignals(False)
        self._account_changed()

    def _account_changed(self) -> None:
        s = self.wiz.session
        s.account_id = self.account_combo.currentData()
        s.account_name = self.account_combo.currentText()
        s.preview = None
        self.completeChanged.emit()

    def new_account(self) -> None:
        with open_db(self.wiz.db_path) as conn:
            profiles = services.list_profiles(conn)
        dlg = AccountDialog(profiles, parent=self)
        if dlg.exec() != QDialog.Accepted:
            return
        v = dlg.values()
        with open_db(self.wiz.db_path) as conn:
            acc = services.create_account(conn, v.name, bank_profile_id=v.bank_profile_id,
                                          iban=v.iban, currency=v.currency)
        self.reload_accounts(acc.id)

    # --- archivo
    def browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, self.tr("Elegir extracto"), self.path_edit.text(),
            self.tr("Extractos ({});;Todos los archivos (*)").format(FILE_FILTER_EXTENSIONS))
        if path:
            self.set_file(path)

    def set_file(self, path: str) -> None:
        self.path_edit.setText(path)
        self._load()

    def _load(self) -> None:
        s = self.wiz.session
        path = self.path_edit.text().strip()
        if not path:
            return
        if path == s.path and s.grid is not None and not self._loading:
            return
        self._token += 1
        token = self._token
        self._loading = True
        s.grid = None
        s.path = ""
        _show(self.status, self.tr("Leyendo el archivo…"))
        self.progress.setVisible(True)
        self.completeChanged.emit()

        def done(grid: object) -> None:
            if token != self._token:
                return
            self._loading = False
            self.progress.hide()
            assert isinstance(grid, Grid)
            if not grid.rows:
                _show(self.status, self.tr("El archivo no contiene datos."), ERROR_STYLE)
            else:
                _show(self.status, self.tr("Archivo leído: {} filas.").format(len(grid.rows)))
                self.wiz.set_grid(path, grid)
            self.completeChanged.emit()

        def failed(exc: Exception) -> None:
            if token != self._token:
                return
            self._loading = False
            self.progress.hide()
            _show(self.status, self.tr("No se ha podido leer el archivo: {}").format(exc),
                  ERROR_STYLE)
            self.completeChanged.emit()

        if not Path(path).is_file():
            failed(FileNotFoundError(self.tr("no existe el archivo")))
            return
        self.wiz.load_grid(path, None, done, failed)

    # --- QWizardPage
    def isComplete(self) -> bool:
        s = self.wiz.session
        return (not self._loading and s.grid is not None and bool(s.grid.rows)
                and s.path == self.path_edit.text().strip() and s.account_id is not None)

    def nextId(self) -> int:
        grid = self.wiz.session.grid
        return PAGE_SHEET if grid and len(grid.sheet_names) > 1 else PAGE_MAPPING


# ------------------------------------------------------------------- 2. hoja
class SheetPage(QWizardPage):
    def __init__(self, wizard: ImportWizard) -> None:
        super().__init__()
        self.wiz = wizard
        self.setTitle(self.tr("Hoja"))
        self.setSubTitle(self.tr("El libro tiene varias hojas: elige la de los movimientos."))
        self._loading = False
        self._token = 0
        self.sheet_combo = QComboBox()
        self.status = _status_label()
        layout = QVBoxLayout(self)
        layout.addWidget(self.sheet_combo)
        layout.addWidget(self.status)
        layout.addStretch(1)
        self.sheet_combo.currentIndexChanged.connect(self._sheet_changed)

    def initializePage(self) -> None:
        s = self.wiz.session
        assert s.grid is not None
        self.sheet_combo.blockSignals(True)
        self.sheet_combo.clear()
        self.sheet_combo.addItems(s.grid.sheet_names)
        self.sheet_combo.setCurrentText(s.sheet or "")
        self.sheet_combo.blockSignals(False)
        _show(self.status, "")

    def _sheet_changed(self) -> None:
        s = self.wiz.session
        name = self.sheet_combo.currentText()
        if not name or name == s.sheet:
            return
        self._token += 1
        token = self._token
        self._loading = True
        self.completeChanged.emit()

        def done(grid: object) -> None:
            if token != self._token:
                return
            self._loading = False
            assert isinstance(grid, Grid)
            if grid.rows:
                _show(self.status, "")
                self.wiz.set_grid(s.path, grid)
            else:
                s.sheet = None  # fuerza una nueva lectura al elegir otra hoja
                _show(self.status, self.tr("La hoja «{}» está vacía.").format(name),
                      ERROR_STYLE)
            self.completeChanged.emit()

        def failed(exc: Exception) -> None:
            if token != self._token:
                return
            self._loading = False
            _show(self.status, self.tr("No se ha podido leer la hoja: {}").format(exc),
                  ERROR_STYLE)
            self.completeChanged.emit()

        self.wiz.load_grid(s.path, name, done, failed)

    def isComplete(self) -> bool:
        s = self.wiz.session
        return (not self._loading and s.grid is not None and bool(s.grid.rows)
                and s.sheet == self.sheet_combo.currentText())

    def nextId(self) -> int:
        return PAGE_MAPPING


# ------------------------------------------------------------------ 3. mapeo
class MappingPage(QWizardPage):
    def __init__(self, wizard: ImportWizard) -> None:
        super().__init__()
        self.wiz = wizard
        self.setTitle(self.tr("Columnas"))
        self.setSubTitle(self.tr("Indica qué es cada columna. El color indica la confianza de la "
                                 "propuesta: verde, ámbar o rojo."))
        self._built_version = -1
        self._busy = False
        self._token = 0
        self._profiles: dict[int, BankProfile] = {}
        self._base = MappingProposal()
        self._width = 0
        self._roles: list[str | None] = []
        self._conf: list[float | None] = []
        self._profile_id: int | None = None
        self._dirty = False
        self.role_combos: list[QComboBox] = []

        self.profile_combo = QComboBox()
        self.options = MappingOptions()
        self.table = QTableWidget()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.warnings = QLabel()
        self.warnings.setWordWrap(True)
        self.warnings.hide()
        self.status = _status_label()
        self.save_name_edit = QLineEdit()
        self.save_name_edit.setPlaceholderText(self.tr("Nombre del banco"))
        self.save_button = make_button(self.tr("Guardar como perfil"), "save")

        top = QHBoxLayout()
        top.addWidget(QLabel(self.tr("Perfil de banco")))
        top.addWidget(self.profile_combo, 1)
        save = QHBoxLayout()
        save.addWidget(self.save_name_edit, 1)
        save.addWidget(self.save_button)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.options)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.warnings)
        layout.addWidget(self.status)
        layout.addLayout(save)

        self.profile_combo.activated.connect(self._profile_chosen)
        self.options.changed.connect(self._options_changed)
        self.save_button.clicked.connect(self.save_profile)
        self.save_name_edit.textChanged.connect(self._refresh_save_button)
        theme_manager().theme_changed.connect(self._theme_changed)

    def _theme_changed(self, *_args: object) -> None:
        self._refresh_colors()
        self._highlight_header()

    # --- construcción
    def initializePage(self) -> None:
        s = self.wiz.session
        grid = s.grid
        assert grid is not None
        if s.grid_version == self._built_version:
            return  # se vuelve a la página sin haber cambiado el archivo: se conservan los cambios
        self._built_version = s.grid_version
        self._populate_table(grid)
        db_path = self.wiz.db_path

        def job() -> tuple[list[BankProfile], int | None, MappingProposal]:
            with open_db(db_path) as conn:
                profs = profile_service.list_profiles(conn)
                match = profile_service.auto_select_profile(conn, grid)
            if match:
                return profs, match[0].id, match[1]
            return profs, None, propose_mapping(grid)

        self._token += 1
        token = self._token
        self._busy = True
        _show(self.status, self.tr("Analizando el archivo…"))
        self.completeChanged.emit()

        def done(result: object) -> None:
            if token != self._token:
                return
            profs, profile_id, mapping = result  # type: ignore[misc]
            self._busy = False
            _show(self.status, "")
            self._profiles = {p.id: p for p in profs}
            self._fill_profile_combo(profile_id)
            self._set_mapping(mapping, profile_id)
            if profile_id is not None:
                _show(self.status, self.tr("Se ha reconocido el perfil «{}».")
                      .format(self._profiles[profile_id].name))

        def failed(exc: Exception) -> None:
            if token != self._token:
                return
            self._busy = False
            _show(self.status, self.tr("No se ha podido analizar el archivo: {}").format(exc),
                  ERROR_STYLE)
            self.completeChanged.emit()

        self.wiz.runner.run(job, done, failed, background=is_large(len(grid.rows)))

    def _fill_profile_combo(self, select_id: int | None) -> None:
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        self.profile_combo.addItem(self.tr("(propuesta automática)"), None)
        for p in self._profiles.values():
            self.profile_combo.addItem(p.name, p.id)
        self.profile_combo.setCurrentIndex(max(0, self.profile_combo.findData(select_id)))
        self.profile_combo.blockSignals(False)

    def _profile_chosen(self) -> None:
        grid = self.wiz.session.grid
        assert grid is not None
        profile_id = self.profile_combo.currentData()
        profile = self._profiles.get(profile_id) if profile_id is not None else None
        self._token += 1
        token = self._token
        self._busy = True
        self.completeChanged.emit()

        def job() -> MappingProposal:
            if profile is not None:
                return profile_service.mapping_from_profile(profile, grid)
            return propose_mapping(grid)

        def done(mapping: object) -> None:
            if token != self._token:
                return
            self._busy = False
            self._set_mapping(mapping, profile_id)  # type: ignore[arg-type]

        def failed(exc: Exception) -> None:
            if token != self._token:
                return
            self._busy = False
            _show(self.status, str(exc), ERROR_STYLE)
            self.completeChanged.emit()

        self.wiz.runner.run(job, done, failed, background=is_large(len(grid.rows)))

    def _populate_table(self, grid: Grid) -> None:
        rows = grid.rows[:MAPPING_PREVIEW_ROWS]
        self._width = max((len(r) for r in grid.rows), default=0)
        t = self.table
        t.clear()
        t.setColumnCount(self._width)
        t.setRowCount(len(rows) + 1)  # la fila 0 lleva el desplegable de rol de cada columna
        t.setHorizontalHeaderLabels([column_letter(j) for j in range(self._width)])
        t.setVerticalHeaderLabels([""] + [str(i + 1) for i in range(len(rows))])
        self.role_combos = []
        for j in range(self._width):
            combo = QComboBox()
            combo.addItem(self.tr("(sin asignar)"), None)
            for role in ROLES:
                combo.addItem(role_text(role), role)
            combo.currentIndexChanged.connect(lambda _i, col=j: self._role_changed(col))
            self.role_combos.append(combo)
            t.setCellWidget(0, j, combo)
        for i, row in enumerate(rows):
            for j in range(self._width):
                value = row[j] if j < len(row) else None
                item = QTableWidgetItem(_cell_text(value))
                item.setToolTip(item.text())
                t.setItem(i + 1, j, item)
        t.resizeColumnsToContents()
        for j in range(self._width):
            t.setColumnWidth(j, max(t.columnWidth(j), 130))

    # --- mapeo <-> controles
    def _set_mapping(self, mapping: MappingProposal, profile_id: int | None) -> None:
        self._base = mapping
        self._profile_id = profile_id
        self._dirty = False
        self._roles = [None] * self._width
        self._conf = [None] * self._width
        for role, value in mapping.columns.items():
            for j in (value if isinstance(value, list) else [value]):
                if 0 <= j < self._width:
                    self._roles[j] = role
                    self._conf[j] = None if role == "ignore" else mapping.confidence.get(role, 0.0)
        for j, combo in enumerate(self.role_combos):
            combo.blockSignals(True)
            combo.setCurrentIndex(max(0, combo.findData(self._roles[j])))
            combo.blockSignals(False)
        self.options.set_values(
            header_row=mapping.header_row, date_format=mapping.date_format,
            decimal_sep=mapping.decimal_sep, amount_mode=mapping.amount_mode,
            invert_sign=mapping.invert_sign)
        if profile_id is not None and profile_id in self._profiles:
            self.save_name_edit.setText(self._profiles[profile_id].name)
        self._refresh_all()

    def current_mapping(self) -> MappingProposal:
        cols: dict[str, int | list[int]] = {}
        conf: dict[str, float] = {}
        for j, role in enumerate(self._roles):
            if role is None:
                continue
            if role in MULTI_ROLES:
                cols.setdefault(role, [])
                cols[role].append(j)  # type: ignore[union-attr]
            else:
                cols[role] = j
            c = self._conf[j]
            conf[role] = min(conf.get(role, 1.0), 1.0 if c is None else c)
        o = self.options.values()
        return MappingProposal(
            header_row=o["header_row"], columns=cols,  # type: ignore[arg-type]
            date_format=str(o["date_format"]), decimal_sep=str(o["decimal_sep"]),
            thousands_sep=str(o["thousands_sep"]), amount_mode=str(o["amount_mode"]),
            invert_sign=bool(o["invert_sign"]), date_order=self._base.date_order,
            confidence=conf, warnings=list(self._base.warnings))

    def _role_changed(self, col: int) -> None:
        role = self.role_combos[col].currentData()
        if role is not None and role not in MULTI_ROLES:
            for j, other in enumerate(self._roles):  # un rol único solo puede estar en una columna
                if j != col and other == role:
                    self._roles[j], self._conf[j] = None, None
                    self.role_combos[j].blockSignals(True)
                    self.role_combos[j].setCurrentIndex(0)
                    self.role_combos[j].blockSignals(False)
        self._roles[col] = role
        self._conf[col] = None if role in (None, "ignore") else 1.0  # elegido por el usuario
        self._dirty = True
        self._refresh_all()

    def _options_changed(self) -> None:
        self._dirty = True
        self._refresh_all()

    # --- presentación
    def _refresh_all(self) -> None:
        self._refresh_colors()
        self._highlight_header()
        self._refresh_warnings()
        self._refresh_save_button()
        self.completeChanged.emit()

    def _refresh_colors(self) -> None:
        for combo, role, conf in zip(self.role_combos, self._roles, self._conf, strict=True):
            level = "none" if role is None or role == "ignore" else confidence_level(conf)
            combo.setProperty("confidenceLevel", level)
            if level == "none":
                combo.setStyleSheet("")
                combo.setToolTip("")
            else:
                combo.setStyleSheet(
                    f"QComboBox {{ background-color: {confidence_color(level)}; "
                    f"color: {current_theme().text}; }}")
                combo.setToolTip(self.tr("Confianza: {} %").format(round((conf or 0) * 100)))

    def _highlight_header(self) -> None:
        header = self.options.get_header_row()
        for i in range(1, self.table.rowCount()):
            is_header = header is not None and i - 1 == header
            for j in range(self._width):
                item = self.table.item(i, j)
                if item is None:
                    continue
                font = item.font()
                font.setBold(is_header)
                item.setFont(font)
                if is_header:
                    item.setBackground(QBrush(QColor(current_theme().selection_soft)))
                    item.setForeground(QBrush(QColor(current_theme().text)))
                else:
                    item.setData(Qt.BackgroundRole, None)
                    item.setData(Qt.ForegroundRole, None)

    def warning_lines(self) -> list[str]:
        m = self.current_mapping()
        lines = list(self._base.warnings) + m.problems()
        if not m.problems() and m.is_low_confidence:
            lines.append(self.tr("La propuesta tiene poca confianza: revisa las columnas."))
        return lines

    def _refresh_warnings(self) -> None:
        lines = self.warning_lines()
        _show(self.warnings, "\n".join(f"• {x}" for x in lines), WARNING_STYLE)

    def _refresh_save_button(self) -> None:
        self.save_button.setEnabled(
            not self._busy and bool(self.save_name_edit.text().strip())
            and not self.current_mapping().problems())

    # --- perfil
    def save_profile(self) -> None:
        s = self.wiz.session
        assert s.grid is not None
        name = self.save_name_edit.text().strip()
        mapping = self.current_mapping()
        existing = next((p for p in self._profiles.values() if p.name == name), None)
        if existing is not None and not messages.confirm(
                self, self.tr("Guardar perfil"),
                self.tr("Ya existe el perfil «{}». ¿Quieres actualizarlo con estas columnas?")
                .format(name)):
            return
        kind = detect_kind(s.path)
        try:
            with open_db(self.wiz.db_path) as conn:
                saved = profile_service.save_profile(
                    conn, name, mapping, s.grid, file_kind="csv" if kind == "text" else kind,
                    sheet_name=s.grid.sheet or None)
                profs = profile_service.list_profiles(conn)
        except ValueError as exc:
            _show(self.status, str(exc), ERROR_STYLE)
            return
        self._profiles = {p.id: p for p in profs}
        self._fill_profile_combo(saved.id)
        self._profile_id = saved.id
        self._dirty = False
        _show(self.status, self.tr("Perfil «{}» guardado.").format(saved.name))

    # --- QWizardPage
    def isComplete(self) -> bool:
        return not self._busy and bool(self.role_combos) and not self.current_mapping().problems()

    def validatePage(self) -> bool:
        s = self.wiz.session
        s.mapping = self.current_mapping()
        s.profile_id = None if self._dirty else self._profile_id
        s.preview = None
        return not s.mapping.problems()


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        text = value.isoformat()  # type: ignore[attr-defined]
        return text[:-9] if text.endswith("T00:00:00") else text.replace("T", " ")
    return str(value)


# ------------------------------------------------------------ 4. vista previa
class PreviewModel(QAbstractTableModel):
    STATUS = ("new", "duplicate", "invalid")

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._rows: list = []
        self._categories: dict[int, str] = {}
        self._tags: dict[int, str] = {}
        self._headers = [
            self.tr("Estado"), self.tr("Fecha"), self.tr("Importe"),
            self.tr("Concepto original"), self.tr("Concepto (reglas)"),
            self.tr("Categoría (reglas)"), self.tr("Etiquetas (reglas)"),
            self.tr("Notas (reglas)"), self.tr("Errores"),
        ]

    def set_result(self, result: PreviewResult) -> None:
        self.beginResetModel()
        self._rows = result.preview.rows
        self._categories, self._tags = result.categories, result.tags
        self.endResetModel()

    def status_text(self, status: str, force: bool = False) -> str:
        if status == "duplicate" and force:
            return self.tr("Duplicado (se importará)")
        return {"new": self.tr("Nuevo"), "duplicate": self.tr("Duplicado"),
                "invalid": self.tr("Con error")}[status]

    def refresh(self) -> None:
        """Repinta todas las filas (cambian los duplicados marcados)."""
        if self._rows:
            self.dataChanged.emit(self.index(0, 0),
                                  self.index(len(self._rows) - 1, len(self._headers) - 1))

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._headers)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole):  # type: ignore[no-untyped-def]
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self._headers[section]
        return None

    def _text(self, row, col: int) -> str:  # type: ignore[no-untyped-def]
        p, rules = row.parsed, row.rule_result
        if col == 0:
            return self.status_text(row.status, row.force)
        if col == 1:
            return format_date(p.op_date) if p.op_date else ""
        if col == 2:
            return format_money(p.amount_cents) if p.amount_cents is not None else ""
        if col == 3:
            return p.original_concept
        if col == 8:
            return "; ".join(row.errors)
        if rules is None:
            return ""
        if col == 4:
            return rules.concept or ""
        if col == 5:
            return self._categories.get(rules.category_id, "") if rules.category_id else ""
        if col == 6:
            return ", ".join(self._tags.get(t, "") for t in rules.tag_ids)
        return rules.notes or ""

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):  # type: ignore[no-untyped-def]
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            return self._text(row, index.column())
        if role == Qt.TextAlignmentRole and index.column() == 2:
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.UserRole:
            return row.status
        if role == Qt.BackgroundRole:
            if row.status == "invalid":
                return QBrush(_with_alpha(current_theme().error, 70))
            if row.status == "duplicate" and not row.force:
                return QBrush(_with_alpha(current_theme().text_secondary, 50))
        return None


class PreviewPage(QWizardPage):
    def __init__(self, wizard: ImportWizard) -> None:
        super().__init__()
        self.wiz = wizard
        self.setTitle(self.tr("Vista previa"))
        self.setSubTitle(self.tr(
            "Así quedarán los movimientos. Los duplicados no se importan salvo que los marques."))
        self._ready = False
        self._asked_duplicates = False
        self._token = 0
        self.model = PreviewModel(self)
        self.view = QTableView()
        self.view.setModel(self.model)
        self.view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.view.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.view.horizontalHeader().setStretchLastSection(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        self.status = _status_label()
        self.already_label = _status_label()
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        _big_font(self.summary_label)
        self.duplicates_button = make_button(self.tr("Revisar duplicados ({})…").format(0), "merge")
        self.duplicates_button.clicked.connect(self._review_duplicates)
        self.duplicates_button.hide()
        layout = QVBoxLayout(self)
        layout.addWidget(self.progress)
        layout.addWidget(self.status)
        layout.addWidget(self.already_label)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.summary_label)
        buttons = QHBoxLayout()
        buttons.addWidget(self.duplicates_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

    def initializePage(self) -> None:
        s = self.wiz.session
        assert s.mapping is not None and s.account_id is not None
        path, account_id, mapping, sheet = s.path, s.account_id, s.mapping, s.sheet
        db_path = self.wiz.db_path
        self._token += 1
        token = self._token
        self._ready = False
        self._asked_duplicates = False
        self.duplicates_button.hide()
        self.progress.show()
        _show(self.status, self.tr("Calculando la vista previa…"))
        _show(self.already_label, "")
        _show(self.summary_label, "")
        self.model.set_result(PreviewResult(ImportPreview("", 0, ""), {}, {}, ""))
        self.completeChanged.emit()

        def job() -> PreviewResult:
            with open_db(db_path) as conn:
                preview = preview_import(path, account_id, mapping, conn=conn, sheet=sheet)
                cats = {c.id: c.name for c in services.list_categories(conn, include_archived=True)}
                tags = {t.id: t.name for t in services.list_tags(conn)}
                acc = services.get_account(conn, account_id)
            return PreviewResult(preview, cats, tags, acc.name if acc else "")

        def done(result: object) -> None:
            if token != self._token:
                return
            assert isinstance(result, PreviewResult)
            self.progress.hide()
            s.preview, s.categories, s.tags = result.preview, result.categories, result.tags
            s.account_name = result.account_name or s.account_name
            self.model.set_result(result)
            self.view.resizeColumnsToContents()
            self._show_summary(result.preview)
            self._ready = True
            self.completeChanged.emit()

        def failed(exc: Exception) -> None:
            if token != self._token:
                return
            self.progress.hide()
            _show(self.status, self.tr("No se ha podido calcular la vista previa: {}").format(exc),
                  ERROR_STYLE)
            self.completeChanged.emit()

        self.wiz.runner.run(job, done, failed, background=is_large(s.rows))

    def _show_summary(self, p: ImportPreview) -> None:
        _show(self.status, "")
        dups = p.duplicate_rows
        self.duplicates_button.setText(self.tr("Revisar duplicados ({})…").format(len(dups)))
        self.duplicates_button.setVisible(bool(dups))
        new_amounts = [r.parsed.amount_cents for r in p.rows
                       if (r.status == "new" or (r.status == "duplicate" and r.force))
                       and r.parsed.amount_cents is not None]
        income = sum(a for a in new_amounts if a > 0)
        expenses = sum(a for a in new_amounts if a < 0)
        self.summary_label.setText(
            self.tr("Total: {} · Nuevos: {} · Duplicados: {} · Con error: {}").format(
                p.rows_total, p.rows_new, p.rows_duplicate, p.rows_invalid)
            + ("\n" + self.tr("Se importarán %n duplicado(s) marcado(s).", "", p.rows_forced)
               if p.rows_forced else "")
            + "\n"
            + self.tr("Entradas a importar: {} · Salidas a importar: {}").format(
                format_money(income), format_money(expenses)))
        self.summary_label.show()
        if p.file_already_imported:
            when = format_date(p.already_imported[0].imported_at[:10])
            _show(self.already_label,
                  self.tr("Este archivo ya se importó antes en esta cuenta (el {}).").format(when),
                  WARNING_STYLE)

    def ask_duplicates(self) -> bool:
        """Abre la ventana de duplicados; `True` si se aceptó (y entonces refresca la página)."""
        s = self.wiz.session
        p = s.preview
        if p is None or not p.duplicate_rows:
            return False
        dialog = DuplicatesDialog(p.duplicate_rows, p.existing, s.categories, self)
        accepted = dialog.exec() == QDialog.Accepted
        if accepted:
            self.model.refresh()
            self._show_summary(p)
        return accepted

    def _review_duplicates(self) -> None:
        self._asked_duplicates = True  # ya los ha revisado: no se vuelve a preguntar al avanzar
        self.ask_duplicates()

    def validatePage(self) -> bool:
        p = self.wiz.session.preview
        if not self._asked_duplicates and p is not None and p.duplicate_rows:
            self._asked_duplicates = True
            self.ask_duplicates()  # aceptar o cancelar, se puede avanzar
        return True

    def isComplete(self) -> bool:
        return self._ready

    def cleanupPage(self) -> None:
        self._token += 1  # descarta un cálculo en curso al volver atrás
        self.progress.hide()


# ------------------------------------------------------------- 5. confirmar
class ConfirmPage(QWizardPage):
    def __init__(self, wizard: ImportWizard) -> None:
        super().__init__()
        self.wiz = wizard
        self.setTitle(self.tr("Confirmar"))
        self.setFinalPage(True)
        self._committing = False
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.force_check = QCheckBox(self.tr("Importar de todas formas"))
        self.force_check.hide()
        self.message = _status_label()
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        layout = QVBoxLayout(self)
        layout.addWidget(self.summary)
        layout.addWidget(self.force_check)
        layout.addWidget(self.message)
        layout.addWidget(self.progress)
        layout.addStretch(1)
        self.force_check.toggled.connect(self.completeChanged)

    def initializePage(self) -> None:
        s = self.wiz.session
        p = s.preview
        assert p is not None
        self.force_check.setChecked(False)
        self.force_check.setVisible(p.file_already_imported)
        lines = [
            self.tr("Archivo: {}").format(Path(s.path).name),
            self.tr("Cuenta: {}").format(s.account_name),
            self.tr("Se importarán %n movimiento(s) nuevo(s).", "", p.rows_new),
        ]
        if p.rows_forced:
            lines.append(self.tr("Se importarán %n duplicado(s) marcado(s).", "", p.rows_forced))
        lines.append(self.tr("Se omitirán %n duplicado(s).", "", p.rows_duplicate - p.rows_forced))
        if p.rows_invalid:
            lines.append(self.tr("Se omitirán %n fila(s) con error.", "", p.rows_invalid))
        self.summary.setText("\n".join(lines))
        if p.rows_to_import == 0:
            _show(self.message, self.tr("No hay movimientos nuevos que importar."), WARNING_STYLE)
        elif p.file_already_imported:
            _show(self.message, self.tr("Este archivo ya se importó antes en esta cuenta."),
                  WARNING_STYLE)
        else:
            _show(self.message, "")

    def set_committing(self, value: bool) -> None:
        self._committing = value
        self.progress.setVisible(value)
        if value:
            _show(self.message, self.tr("Importando…"))
        self.completeChanged.emit()

    def show_error(self, text: str) -> None:
        _show(self.message, text, ERROR_STYLE)

    def isComplete(self) -> bool:
        p = self.wiz.session.preview
        if p is None or self._committing or p.rows_to_import == 0:
            return False
        return not p.file_already_imported or self.force_check.isChecked()

