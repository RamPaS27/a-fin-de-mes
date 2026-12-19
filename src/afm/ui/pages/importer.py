"""Página «Importar»: lanza el asistente y muestra el historial de importaciones."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.db import services
from afm.i18n import format_date
from afm.importing import pipeline
from afm.ui import messages
from afm.ui.dbaccess import open_db
from afm.ui.import_wizard import ImportWizard

ID_ROLE = Qt.UserRole


class ImporterPage(QWidget):
    def __init__(self, db_path: Path | str | None = None) -> None:
        super().__init__()
        self.title = self.tr("Importar")
        self._db_path = db_path
        self.wizard: ImportWizard | None = None

        heading = QLabel(self.title)
        font = heading.font()
        font.setPointSize(font.pointSize() + 6)
        font.setBold(True)
        heading.setFont(font)

        self.import_button = QPushButton(self.tr("Importar extracto…"))
        self.undo_button = QPushButton(self.tr("Deshacer importación"))
        self.status = QLabel()
        self.history = QTableWidget(0, 6)
        self.history.setHorizontalHeaderLabels([
            self.tr("Fecha"), self.tr("Archivo"), self.tr("Cuenta"), self.tr("Filas"),
            self.tr("Nuevas"), self.tr("Duplicadas")])
        self.history.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.history.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.history.setSelectionMode(QAbstractItemView.SingleSelection)
        self.history.horizontalHeader().setStretchLastSection(True)
        self.history.verticalHeader().hide()

        buttons = QHBoxLayout()
        buttons.addWidget(self.import_button)
        buttons.addWidget(self.undo_button)
        buttons.addStretch(1)
        layout = QVBoxLayout(self)
        layout.addWidget(heading)
        layout.addLayout(buttons)
        layout.addWidget(self.status)
        layout.addWidget(QLabel(self.tr("Historial de importaciones")))
        layout.addWidget(self.history, 1)

        self.import_button.clicked.connect(self.open_wizard)
        self.undo_button.clicked.connect(self.undo_selected)
        self.history.itemSelectionChanged.connect(self._update_buttons)
        self.refresh()

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self.refresh()  # otras páginas pueden haber cambiado cuentas o movimientos

    # ----------------------------------------------------------- historial
    def refresh(self) -> None:
        with open_db(self._db_path) as conn:
            records = pipeline.list_imports(conn=conn)
            accounts = {a.id: a.name for a in services.list_accounts(conn)}
        self.history.setRowCount(len(records))
        for i, r in enumerate(records):
            when = f"{format_date(r.imported_at[:10])} {r.imported_at[11:16]}".strip()
            cells = [when, r.filename, accounts.get(r.account_id, ""), str(r.rows_total),
                     str(r.rows_new), str(r.rows_duplicate)]
            for j, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if j >= 3:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if j == 0:
                    item.setData(ID_ROLE, r.id)
                self.history.setItem(i, j, item)
        self.history.resizeColumnsToContents()
        self._update_buttons()

    def selected_import_id(self) -> int | None:
        rows = self.history.selectionModel().selectedRows()
        return self.history.item(rows[0].row(), 0).data(ID_ROLE) if rows else None

    def _update_buttons(self) -> None:
        self.undo_button.setEnabled(self.selected_import_id() is not None)

    def undo_selected(self) -> None:
        import_id = self.selected_import_id()
        if import_id is None:
            return
        row = self.history.selectionModel().selectedRows()[0].row()
        filename = self.history.item(row, 1).text()
        new = int(self.history.item(row, 4).text())
        if not messages.confirm(
                self, self.tr("Deshacer importación"),
                self.tr("¿Deshacer la importación de «{}»? Se borrarán sus {} movimientos, "
                        "incluidos los que hayas modificado después.").format(filename, new)):
            return
        with open_db(self._db_path) as conn:
            pipeline.undo_import(import_id, conn=conn)
        self.status.setText(self.tr("Importación deshecha: «{}».").format(filename))
        self.refresh()

    # ------------------------------------------------------------ asistente
    def open_wizard(self) -> ImportWizard:
        wizard = ImportWizard(self._db_path, self)
        wizard.setAttribute(Qt.WA_DeleteOnClose)
        wizard.imported.connect(self._imported)
        wizard.destroyed.connect(lambda: setattr(self, "wizard", None))
        self.wizard = wizard
        wizard.open()
        return wizard

    def _imported(self, import_id: int) -> None:
        with open_db(self._db_path) as conn:
            record = services.get_import(conn, import_id)
        if record is not None:
            self.status.setText(self.tr(
                "Importación completada: {} nuevos y {} duplicados.").format(
                    record.rows_new, record.rows_duplicate))
        self.refresh()
