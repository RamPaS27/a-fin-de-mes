"""Página «Importar»: lanza el asistente y muestra el historial de importaciones."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.ai.categorize import suggest_categories
from afm.ai.config import make_provider
from afm.db import services, transactions
from afm.db.transfers import find_transfer_pairs
from afm.i18n import format_date
from afm.importing import pipeline
from afm.ui import messages
from afm.ui.dbaccess import open_db
from afm.ui.import_wizard import ImportWizard
from afm.ui.widgets.buttons import make_button, page_header
from afm.ui.workers import TaskRunner

ID_ROLE = Qt.UserRole


class ImporterPage(QWidget):
    review_requested = Signal()

    def __init__(self, db_path: Path | str | None = None) -> None:
        super().__init__()
        self.title = self.tr("Importar")
        self._db_path = db_path
        self.wizard: ImportWizard | None = None
        self._runner = TaskRunner(self)
        self._ai_generation = 0
        self._status_base = ""

        heading = page_header(self.title, "file-down")

        self.import_button = make_button(self.tr("Importar extracto…"), "file-input", role="primary")
        self.undo_button = make_button(self.tr("Deshacer importación"), "undo-2", role="danger")
        self.status = QLabel()
        self.review_button = make_button(self.tr("Revisar"), "wand-sparkles")
        self.review_button.hide()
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
        status_row = QHBoxLayout()
        status_row.addWidget(self.status)
        status_row.addWidget(self.review_button)
        status_row.addStretch(1)
        layout.addLayout(status_row)
        layout.addWidget(QLabel(self.tr("Historial de importaciones")))
        layout.addWidget(self.history, 1)

        self.import_button.clicked.connect(self.open_wizard)
        self.undo_button.clicked.connect(self.undo_selected)
        self.review_button.clicked.connect(self.review_requested)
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
        self._ai_generation += 1
        self.review_button.hide()
        self._set_status(self.tr("Importación deshecha: «{}».").format(filename))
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
            pairs = len(find_transfer_pairs(conn, import_id=import_id))
        self._ai_generation += 1
        self.review_button.hide()
        parts = []
        if record is not None:
            parts.append(self.tr("Importación completada: {} nuevos y {} duplicados.").format(
                record.rows_new, record.rows_duplicate))
        if pairs:  # forma parte del mensaje base: el de la IA se añade detrás
            parts.append(self.tr(
                "Hay %n posible(s) transferencia(s) entre cuentas: revísala(s) en "
                "Movimientos › Buscar transferencias…", "", pairs))
        if parts:
            self._set_status(" ".join(parts))
        self.refresh()
        self._start_ai(import_id)

    # ------------------------------------------------------------------ IA
    def _set_status(self, text: str, kind: str = "") -> None:
        self._status_base = text
        self.status.setText(text)
        messages.set_message_style(self.status, kind)

    def _start_ai(self, import_id: int) -> None:
        with open_db(self._db_path) as conn:
            provider = make_provider(conn)
            pending = 0 if provider is not None else len(
                transactions.list_ai_candidates(conn, import_id=import_id))
        if provider is None:
            if pending:
                self.status.setText(self._status_base + " " + self.tr(
                    "Puedes activar la IA en Ajustes para sugerir sus categorías."))
            return
        generation = self._ai_generation
        self.status.setText(self._status_base + " " + self.tr(
            "Consultando a la IA las categorías de los movimientos nuevos…"))
        db_path = self._db_path

        def job():  # en otro hilo: conexión propia
            with open_db(db_path) as conn:
                return suggest_categories(conn, import_id=import_id, provider=provider)

        self._runner.run(
            job,
            lambda result: self._ai_done(generation, result),
            lambda exc: self._ai_failed(generation, str(exc)),
            background=True)

    def _ai_done(self, generation: int, result) -> None:  # type: ignore[no-untyped-def]
        if generation != self._ai_generation:
            return
        self.status.setText(self._status_base)
        if result.error:
            self._ai_failed(generation, result.error)
            return
        if result.assigned:
            self.status.setText(self._status_base + " " + self.tr(
                "La IA ha propuesto la categoría de %n movimiento(s). "
                "Revísalos en Movimientos.", "", result.assigned))
            self.review_button.show()
        self.refresh()

    def _ai_failed(self, generation: int, error: str) -> None:
        if generation != self._ai_generation:
            return
        self._set_status(self._status_base + " " + self.tr(
            "No se pudo consultar a la IA: {}").format(error), "error")
