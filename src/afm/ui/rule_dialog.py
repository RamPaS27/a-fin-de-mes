"""Diálogo compacto «Crear regla»: precargado desde un movimiento, con vista previa retroactiva.

La edición completa de reglas vive en la página «Reglas»; aquí solo se ajusta lo que propone
`suggest_rule_from_transaction` y se decide a qué movimientos anteriores se aplica.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.db import services
from afm.db.models import Rule, Transaction
from afm.i18n import format_date
from afm.rules import engine
from afm.ui import messages
from afm.ui.dbaccess import open_db
from afm.ui.messages import set_message_style
from afm.ui.transaction_dialogs import NO_CATEGORY, TagsDialog, fill_category_combo

ID_ROLE = Qt.UserRole
PREVIEW_DELAY_MS = 250


class RuleDialog(QDialog):
    """Crea una regla «el concepto original contiene …» y la aplica a movimientos existentes."""

    def __init__(self, tx: Transaction, db_path: Path | str | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Crear regla a partir de este movimiento"))
        self.resize(760, 560)
        self._db_path = db_path
        self._tag_ids: list[int] = []
        self.created_rule: Rule | None = None
        self.applied_count = 0

        suggestion = engine.suggest_rule_from_transaction(tx)
        with open_db(db_path) as conn:
            categories = services.list_categories(conn)
            self._tags = services.list_tags(conn)

        self.name_edit = QLineEdit(suggestion.name)
        self.pattern_edit = QLineEdit(suggestion.pattern)
        self.concept_check = QCheckBox(self.tr("Cambiar el concepto a:"))
        self.concept_edit = QLineEdit()
        self.category_check = QCheckBox(self.tr("Asignar la categoría:"))
        self.category_combo = QComboBox()
        self.tags_check = QCheckBox(self.tr("Añadir etiquetas:"))
        self.tags_button = QPushButton()
        for action in suggestion.actions:
            if action["type"] == "set_concept":
                self.concept_check.setChecked(True)
                self.concept_edit.setText(action["value"])
            elif action["type"] == "set_category":
                self.category_check.setChecked(True)
        fill_category_combo(self.category_combo, categories, empty_text=self.tr("Elige…"),
                            current_id=suggestion.category_id)
        self._update_tags_button()

        self.error_label = QLabel()
        set_message_style(self.error_label, "error")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        self.summary_label = QLabel()
        self.apply_check = QCheckBox(self.tr("Aplicar a los movimientos anteriores marcados"))
        self.apply_check.setChecked(True)
        self.preview = QTableWidget(0, 5)
        self.preview.setHorizontalHeaderLabels([
            self.tr("Fecha"), self.tr("Concepto antes"), self.tr("Concepto después"),
            self.tr("Categoría antes"), self.tr("Categoría después")])
        self.preview.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.preview.setSelectionMode(QAbstractItemView.NoSelection)
        self.preview.verticalHeader().hide()
        self.preview.horizontalHeader().setStretchLastSection(True)
        self._categories = {c.id: c.name for c in categories}

        form = QFormLayout()
        form.addRow(self.tr("Nombre:"), self.name_edit)
        form.addRow(self.tr("Si el concepto original contiene:"), self.pattern_edit)
        form.addRow(self.concept_check, self.concept_edit)
        form.addRow(self.category_check, self.category_combo)
        tags_row = QHBoxLayout()
        tags_row.addWidget(self.tags_button)
        tags_row.addStretch(1)
        form.addRow(self.tags_check, tags_row)

        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.button(QDialogButtonBox.Ok).setText(self.tr("Crear regla"))
        box.button(QDialogButtonBox.Cancel).setText(self.tr("Cancelar"))
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error_label)
        layout.addWidget(self.summary_label)
        layout.addWidget(self.preview, 1)
        layout.addWidget(self.apply_check)
        layout.addWidget(box)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(PREVIEW_DELAY_MS)
        self._timer.timeout.connect(self.update_preview)
        for signal in (self.pattern_edit.textChanged, self.concept_edit.textChanged,
                       self.concept_check.toggled, self.category_check.toggled,
                       self.category_combo.currentIndexChanged, self.tags_check.toggled):
            signal.connect(lambda *_: self._timer.start())
        self.tags_button.clicked.connect(self._pick_tags)
        self.update_preview()

    # --------------------------------------------------------------- regla
    def _update_tags_button(self) -> None:
        names = [t.name for t in self._tags if t.id in self._tag_ids]
        self.tags_button.setText(", ".join(names) if names else self.tr("Elegir…"))

    def _pick_tags(self) -> None:
        dlg = TagsDialog(self._tags, self._tag_ids, parent=self)
        if dlg.exec() == QDialog.Accepted:
            self._tag_ids = dlg.selected_ids()
            self.tags_check.setChecked(bool(self._tag_ids))
            self._update_tags_button()
            self._timer.start()

    def conditions(self) -> list[dict[str, Any]]:
        return [{"field": "original_concept", "op": "contains",
                 "value": self.pattern_edit.text().strip(), "case_sensitive": False}]

    def actions(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if self.concept_check.isChecked():
            out.append({"type": "set_concept", "value": self.concept_edit.text().strip()})
        if self.category_check.isChecked():
            cid = self.category_combo.currentData()
            out.append({"type": "set_category",
                        "value": None if cid in (None, NO_CATEGORY) else cid})
        if self.tags_check.isChecked():
            out.append({"type": "add_tags", "value": list(self._tag_ids)})
        return out

    def draft(self) -> Rule:
        return Rule(0, self.name_edit.text().strip(), True, 100, "all", self.conditions(),
                    self.actions(), False, "")

    # ------------------------------------------------------- vista previa
    def checked_ids(self) -> list[int]:
        return [self.preview.item(r, 0).data(ID_ROLE) for r in range(self.preview.rowCount())
                if self.preview.item(r, 0).checkState() == Qt.Checked]

    def update_preview(self) -> None:
        """Recalcula qué movimientos existentes cambiaría la regla tal como está ahora."""
        self._timer.stop()
        self.preview.setRowCount(0)
        draft = self.draft()
        errors = engine.validate_rule(conditions=draft.conditions, actions=draft.actions)
        self.error_label.setVisible(bool(errors))
        self.error_label.setText("\n".join(errors))
        if errors:
            self.summary_label.setText("")
            return
        with open_db(self._db_path) as conn:
            changes = engine.preview_retroactive(draft, conn=conn)
        self.preview.setRowCount(len(changes))
        for r, (tx, before, after) in enumerate(changes):
            cells = [format_date(tx.op_date), before.concept, after.concept,
                     self._category_name(before.category_id),
                     self._category_name(after.category_id)]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c == 0:
                    item.setData(ID_ROLE, tx.id)
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    item.setCheckState(Qt.Checked)
                self.preview.setItem(r, c, item)
        self.preview.resizeColumnsToContents()
        self.summary_label.setText(
            self.tr("La regla cambiaría %n movimiento(s) existente(s):", "", len(changes)))

    def _category_name(self, category_id: int | None) -> str:
        return self._categories.get(category_id, "") if category_id is not None else ""

    # ------------------------------------------------------------ guardar
    def accept(self) -> None:
        """Valida, crea la regla y, si se pide, la aplica a los movimientos marcados."""
        draft = self.draft()
        try:
            with open_db(self._db_path) as conn:
                rule = engine.create_rule(
                    draft.name or self.pattern_edit.text().strip(),
                    conditions=draft.conditions, actions=draft.actions, conn=conn)
                if self.apply_check.isChecked() and self.checked_ids():
                    self.applied_count = engine.apply_retroactive(
                        rule, self.checked_ids(), conn=conn)
        except engine.RuleValidationError as e:
            self.error_label.setText("\n".join(e.errors))
            self.error_label.show()
            return
        except Exception as e:  # noqa: BLE001  (se muestra al usuario, no se pierde en silencio)
            messages.warn(self, self.tr("No se ha podido crear la regla"), str(e))
            return
        self.created_rule = rule
        super().accept()
