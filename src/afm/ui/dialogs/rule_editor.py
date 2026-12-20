"""Editor completo de una regla: condiciones, acciones, prueba con un concepto y vista previa."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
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
from afm.db.models import Rule
from afm.i18n import format_date, format_money
from afm.rules import engine
from afm.ui.dbaccess import open_db
from afm.ui.messages import set_message_style
from afm.ui.rule_text import field_label, op_label
from afm.ui.transaction_dialogs import NO_CATEGORY, TagsDialog, fill_category_combo
from afm.ui.widgets.buttons import make_button

CHANGE_DELAY_MS = 200
NUMERIC_FIELDS = ("amount", "op_date_day")


def cents_to_text(cents: int) -> str:
    """Céntimos -> «12,50» sin pasar por float."""
    sign = "-" if cents < 0 else ""
    euros, rest = divmod(abs(cents), 100)
    return f"{sign}{euros},{rest:02d}"


def parse_cents(text: str) -> int:
    """«12,50» o «12.5» -> 1250. Lanza `ValueError` si no es un importe con ≤2 decimales."""
    raw = text.strip().replace("€", "").replace(" ", "")
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValueError(text) from None
    cents = value * 100
    if not value.is_finite() or cents != cents.to_integral_value():
        raise ValueError(text)
    return int(cents)


class ConditionRow(QWidget):
    """Una condición: campo, operador, valor (o dos valores) y casilla de mayúsculas."""

    changed = Signal()
    remove_requested = Signal(object)

    def __init__(self, accounts: list[tuple[int, str]], cond: dict[str, Any] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._accounts = accounts
        self.field_combo = QComboBox()
        for f in engine.FIELDS:
            self.field_combo.addItem(field_label(f), f)
        self.op_combo = QComboBox()
        self.value_edit = QLineEdit()
        self.value2_edit = QLineEdit()
        self.account_combo = QComboBox()
        for aid, name in accounts:
            self.account_combo.addItem(name, aid)
        self.case_check = QCheckBox(self.tr("Mayúsculas"))
        self.remove_button = make_button(self.tr("Quitar"), "x")
        self.remove_button.setToolTip(self.tr("Quitar esta condición"))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        for w in (self.field_combo, self.op_combo, self.value_edit, self.value2_edit,
                  self.account_combo, self.case_check, self.remove_button):
            layout.addWidget(w)
        layout.setStretchFactor(self.value_edit, 1)
        layout.setStretchFactor(self.value2_edit, 1)

        cond = cond or {"field": "original_concept", "op": "contains", "value": ""}
        self.field_combo.setCurrentIndex(max(self.field_combo.findData(cond.get("field")), 0))
        self._fill_ops()
        self.op_combo.setCurrentIndex(max(self.op_combo.findData(cond.get("op")), 0))
        self._load_value(cond)
        self.case_check.setChecked(bool(cond.get("case_sensitive", False)))
        self._update_visibility()

        self.field_combo.currentIndexChanged.connect(self._field_changed)
        self.op_combo.currentIndexChanged.connect(self._op_changed)
        self.value_edit.textChanged.connect(lambda *_: self.changed.emit())
        self.value2_edit.textChanged.connect(lambda *_: self.changed.emit())
        self.account_combo.currentIndexChanged.connect(lambda *_: self.changed.emit())
        self.case_check.toggled.connect(lambda *_: self.changed.emit())
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(self))

    @property
    def field(self) -> str:
        return self.field_combo.currentData()

    @property
    def op(self) -> str:
        return self.op_combo.currentData()

    def _fill_ops(self) -> None:
        self.op_combo.blockSignals(True)
        self.op_combo.clear()
        for op in engine.OPS_BY_FIELD[self.field]:
            self.op_combo.addItem(op_label(op), op)
        self.op_combo.blockSignals(False)

    def _load_value(self, cond: dict[str, Any]) -> None:
        value, fld = cond.get("value"), cond.get("field")
        if fld == "account_id":
            self.account_combo.setCurrentIndex(max(self.account_combo.findData(value), 0))
        elif fld == "amount" and isinstance(value, int):
            self.value_edit.setText(cents_to_text(value))
        elif fld == "amount" and isinstance(value, (list, tuple)) and len(value) == 2:
            self.value_edit.setText(cents_to_text(value[0]))
            self.value2_edit.setText(cents_to_text(value[1]))
        elif isinstance(value, (list, tuple)) and len(value) == 2:
            self.value_edit.setText(str(value[0]))
            self.value2_edit.setText(str(value[1]))
        elif value is not None:
            self.value_edit.setText(str(value))

    def _update_visibility(self) -> None:
        fld, op = self.field, self.op
        no_value = op in ("is_expense", "is_income")
        self.account_combo.setVisible(fld == "account_id")
        self.value_edit.setVisible(fld != "account_id" and not no_value)
        self.value2_edit.setVisible(op == "between")
        self.case_check.setVisible(fld in engine.TEXT_FIELDS)
        self.value_edit.setPlaceholderText(
            self.tr("Expresión regular") if op == "regex"
            else self.tr("Texto") if fld in engine.TEXT_FIELDS
            else self.tr("Importe en euros") if fld == "amount" else self.tr("Número"))

    def _field_changed(self) -> None:
        self._fill_ops()
        self._update_visibility()
        self.changed.emit()

    def _op_changed(self) -> None:
        self._update_visibility()
        self.changed.emit()

    def condition(self) -> dict[str, Any]:
        """La condición como la guarda el motor. Lanza `ValueError(mensaje)` si el valor no se
        puede interpretar (p. ej. «abc» en un importe)."""
        fld, op = self.field, self.op
        cond: dict[str, Any] = {"field": fld, "op": op}
        if op in ("is_expense", "is_income"):
            cond["value"] = None
        elif fld == "account_id":
            cond["value"] = self.account_combo.currentData()
        elif fld in engine.TEXT_FIELDS:
            cond["value"] = self.value_edit.text()
        else:
            texts = [self.value_edit.text()] + ([self.value2_edit.text()] if op == "between"
                                                else [])
            try:
                nums = [parse_cents(t) if fld == "amount" else int(t.strip()) for t in texts]
            except ValueError:
                raise ValueError(
                    self.tr("«{}»: el valor no es un número válido").format(field_label(fld))
                ) from None
            cond["value"] = nums if op == "between" else nums[0]
        if fld in engine.TEXT_FIELDS:
            cond["case_sensitive"] = self.case_check.isChecked()
        return cond


class RuleEditorDialog(QDialog):
    """Crea o edita una regla. `rule()` devuelve el borrador válido tras aceptar."""

    def __init__(self, rule: Rule | None = None, db_path: Path | str | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Editar regla") if rule else self.tr("Nueva regla"))
        self.resize(900, 760)
        self._db_path = db_path
        self._source = rule
        self._tag_ids: list[int] = []
        self._rows: list[ConditionRow] = []
        with open_db(db_path) as conn:
            categories = services.list_categories(conn)
            self._all_categories = {c.id: c.name for c in
                                    services.list_categories(conn, include_archived=True)}
            self._tags = services.list_tags(conn)
            self._accounts = [(a.id, a.name) for a in services.list_accounts(conn)]

        # --- general
        self.name_edit = QLineEdit(rule.name if rule else "")
        self.mode_combo = QComboBox()
        self.mode_combo.addItem(self.tr("Se cumplen todas las condiciones"), "all")
        self.mode_combo.addItem(self.tr("Se cumple alguna condición"), "any")
        if rule:
            self.mode_combo.setCurrentIndex(self.mode_combo.findData(rule.match_mode))
        form = QFormLayout()
        form.addRow(self.tr("Nombre:"), self.name_edit)
        form.addRow(self.tr("Aplicar cuando:"), self.mode_combo)

        # --- condiciones
        self.conditions_box = QGroupBox(self.tr("Condiciones"))
        self.rows_layout = QVBoxLayout()
        self.add_condition_button = make_button(self.tr("Añadir condición"), "list-plus")
        box_layout = QVBoxLayout(self.conditions_box)
        box_layout.addLayout(self.rows_layout)
        box_layout.addWidget(self.add_condition_button, 0, Qt.AlignLeft)

        # --- acciones
        self.actions_box = QGroupBox(self.tr("Acciones"))
        self.concept_check = QCheckBox(self.tr("Nuevo concepto:"))
        self.concept_edit = QLineEdit()
        self.category_check = QCheckBox(self.tr("Categoría:"))
        self.category_combo = QComboBox()
        self.tags_check = QCheckBox(self.tr("Etiquetas:"))
        self.tags_button = QPushButton()
        self.notes_check = QCheckBox(self.tr("Notas:"))
        self.notes_edit = QLineEdit()
        self.stop_check = QCheckBox(self.tr("Detener el resto de reglas si esta coincide"))
        actions_form = QFormLayout(self.actions_box)
        actions_form.addRow(self.concept_check, self.concept_edit)
        actions_form.addRow(self.category_check, self.category_combo)
        tags_row = QHBoxLayout()
        tags_row.addWidget(self.tags_button)
        tags_row.addStretch(1)
        actions_form.addRow(self.tags_check, tags_row)
        actions_form.addRow(self.notes_check, self.notes_edit)
        actions_form.addRow(self.stop_check)

        # --- errores
        self.error_label = QLabel()
        set_message_style(self.error_label, "error")
        self.error_label.setWordWrap(True)

        # --- probar
        self.test_box = QGroupBox(self.tr("Probar"))
        self.test_edit = QLineEdit()
        self.test_edit.setPlaceholderText(self.tr("Escribe un concepto de ejemplo"))
        self.test_result = QLabel()
        self.test_result.setWordWrap(True)
        test_layout = QVBoxLayout(self.test_box)
        test_layout.addWidget(self.test_edit)
        test_layout.addWidget(self.test_result)

        # --- vista previa
        self.preview_box = QGroupBox(self.tr("Vista previa"))
        self.preview_button = make_button(self.tr("Ver movimientos afectados"), "eye")
        self.preview_label = QLabel()
        self.preview = QTableWidget(0, 5)
        self.preview.setHorizontalHeaderLabels([
            self.tr("Fecha"), self.tr("Concepto antes"), self.tr("Concepto después"),
            self.tr("Categoría antes"), self.tr("Categoría después")])
        self.preview.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.preview.setSelectionMode(QAbstractItemView.NoSelection)
        self.preview.verticalHeader().hide()
        self.preview.horizontalHeader().setStretchLastSection(True)
        top = QHBoxLayout()
        top.addWidget(self.preview_button)
        top.addWidget(self.preview_label, 1)
        preview_layout = QVBoxLayout(self.preview_box)
        preview_layout.addLayout(top)
        preview_layout.addWidget(self.preview, 1)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText(self.tr("Guardar"))
        self.buttons.button(QDialogButtonBox.Cancel).setText(self.tr("Cancelar"))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.conditions_box)
        layout.addWidget(self.actions_box)
        layout.addWidget(self.error_label)
        layout.addWidget(self.test_box)
        layout.addWidget(self.preview_box, 1)
        layout.addWidget(self.buttons)

        self._load(rule, categories)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(CHANGE_DELAY_MS)
        self._timer.timeout.connect(self.refresh)
        for signal in (self.mode_combo.currentIndexChanged, self.concept_edit.textChanged,
                       self.concept_check.toggled, self.category_check.toggled,
                       self.category_combo.currentIndexChanged, self.tags_check.toggled,
                       self.notes_check.toggled, self.notes_edit.textChanged,
                       self.stop_check.toggled, self.test_edit.textChanged):
            signal.connect(lambda *_: self._timer.start())
        self.add_condition_button.clicked.connect(lambda: self.add_condition())
        self.tags_button.clicked.connect(self._pick_tags)
        self.preview_button.clicked.connect(self.update_preview)
        self.refresh()

    # ------------------------------------------------------------ carga
    def _load(self, rule: Rule | None, categories: list) -> None:
        category_id = None
        if rule:
            for act in rule.actions:
                typ, value = act.get("type"), act.get("value")
                if typ == "set_concept":
                    self.concept_check.setChecked(True)
                    self.concept_edit.setText(str(value))
                elif typ == "set_category":
                    self.category_check.setChecked(True)
                    category_id = value
                elif typ == "add_tags":
                    self.tags_check.setChecked(True)
                    self._tag_ids = list(value or ())
                elif typ == "set_notes":
                    self.notes_check.setChecked(True)
                    self.notes_edit.setText(str(value))
            self.stop_check.setChecked(rule.stop_processing)
        fill_category_combo(self.category_combo, categories, empty_text=self.tr("Elige…"),
                            current_id=category_id)
        self._update_tags_button()
        for cond in (rule.conditions if rule and rule.conditions else [None]):
            self.add_condition(cond)

    def add_condition(self, cond: dict[str, Any] | None = None) -> ConditionRow:
        row = ConditionRow(self._accounts, cond)
        row.changed.connect(lambda: self._timer.start())
        row.remove_requested.connect(self.remove_condition)
        self._rows.append(row)
        self.rows_layout.addWidget(row)
        if hasattr(self, "_timer"):
            self._timer.start()
        return row

    def remove_condition(self, row: ConditionRow) -> None:
        if row in self._rows:
            self._rows.remove(row)
            self.rows_layout.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
            self._timer.start()

    @property
    def condition_rows(self) -> list[ConditionRow]:
        return list(self._rows)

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

    # ---------------------------------------------------------- borrador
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
        if self.notes_check.isChecked():
            out.append({"type": "set_notes", "value": self.notes_edit.text().strip()})
        return out

    def build(self) -> tuple[Rule, list[str]]:
        """Borrador actual y sus errores (los del valor de cada fila y los del motor)."""
        errors: list[str] = []
        conditions: list[dict[str, Any]] = []
        for row in self._rows:
            try:
                conditions.append(row.condition())
            except ValueError as e:
                errors.append(str(e))
        actions = self.actions()
        mode = self.mode_combo.currentData()
        if not errors:
            errors = engine.validate_rule(conditions=conditions, actions=actions,
                                          match_mode=mode)
        src = self._source
        rule = Rule(src.id if src else 0, self.name_edit.text().strip(),
                    src.enabled if src else True, src.priority if src else 100, mode,
                    conditions, actions, self.stop_check.isChecked(),
                    src.created_at if src else "")
        return rule, errors

    def rule(self) -> Rule:
        """El borrador (con nombre automático si se dejó en blanco)."""
        rule, _ = self.build()
        if not rule.name:
            rule.name = self._auto_name(rule)
        return rule

    def _auto_name(self, rule: Rule) -> str:
        for cond in rule.conditions:
            if isinstance(cond.get("value"), str) and cond["value"].strip():
                return cond["value"].strip()
        return self.tr("Regla nueva")

    # ------------------------------------------------- validación en vivo
    def refresh(self) -> None:
        """Validación en vivo (también de la regex) y resultado de la prueba."""
        self._timer.stop()
        rule, errors = self.build()
        self.error_label.setText("\n".join(errors))
        self.error_label.setVisible(bool(errors))
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(not errors)
        self._update_test(rule, errors)

    def _update_test(self, rule: Rule, errors: list[str]) -> None:
        sample = self.test_edit.text()
        if not sample.strip():
            self.test_result.setText("")
            return
        if errors:
            self.test_result.setText(self.tr("Corrige los errores para probar la regla."))
            return
        view = engine.TxnView(0, date.today().isoformat(), 0, sample)
        probe = Rule(rule.id, rule.name, True, rule.priority, rule.match_mode, rule.conditions,
                     rule.actions, rule.stop_processing, rule.created_at)
        ch = engine.evaluate(view, [probe])
        if not ch.matched_rule_ids:
            self.test_result.setText(self.tr("No coincide: el movimiento no cambiaría."))
            return
        parts = [self.tr("concepto «{}»").format(ch.concept)] if ch.concept is not None else []
        if ch.category_id is not None:
            parts.append(self.tr("categoría {}").format(
                self._all_categories.get(ch.category_id, "?")))
        if ch.tag_ids:
            parts.append(self.tr("etiquetas {}").format(", ".join(
                t.name for t in self._tags if t.id in ch.tag_ids)))
        if ch.notes is not None:
            parts.append(self.tr("notas «{}»").format(ch.notes))
        self.test_result.setText(self.tr("Coincide → {}").format(", ".join(parts)))

    # ------------------------------------------------------- vista previa
    def update_preview(self) -> None:
        """Lista los movimientos existentes que cambiaría la regla, con antes y después."""
        self.preview.setRowCount(0)
        rule, errors = self.build()
        if errors:
            self.preview_label.setText(self.tr("Corrige los errores para ver la vista previa."))
            return
        with open_db(self._db_path) as conn:
            changes = engine.preview_retroactive(rule, conn=conn)
        self.preview.setRowCount(len(changes))
        for r, (tx, before, after) in enumerate(changes):
            cells = [format_date(tx.op_date), before.concept, after.concept,
                     self._category_name(before.category_id),
                     self._category_name(after.category_id)]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(format_money(tx.amount_cents))
                self.preview.setItem(r, c, item)
        self.preview.resizeColumnsToContents()
        self.preview_label.setText(
            self.tr("La regla cambiaría %n movimiento(s) existente(s).", "", len(changes)))

    def _category_name(self, category_id: int | None) -> str:
        return self._all_categories.get(category_id, "") if category_id is not None else ""

    def accept(self) -> None:
        _rule, errors = self.build()
        if errors:
            self.error_label.setText("\n".join(errors))
            self.error_label.show()
            return
        super().accept()
