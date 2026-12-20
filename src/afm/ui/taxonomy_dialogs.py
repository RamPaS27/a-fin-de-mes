"""Diálogos de «Categorías y etiquetas»: edición, elección de destino y búsqueda de parecidos."""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import Qt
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
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.db import services, transactions
from afm.db.connection import fold
from afm.db.connection import transaction as db_transaction
from afm.db.models import NATURES, Category, Rule, Tag
from afm.db.taxonomy import ordered_categories
from afm.i18n import format_date, format_money, tr
from afm.rules import engine
from afm.ui import messages
from afm.ui.dbaccess import open_db
from afm.ui.icons import color_dot_icon
from afm.ui.messages import set_message_style
from afm.ui.widgets.buttons import make_button
from afm.ui.widgets.color import DEFAULT_COLOR, ColorPickerButton

ID_ROLE = Qt.UserRole
NO_PARENT = 0  # ids de SQLite empiezan en 1

CATEGORY = "category"
TAG = "tag"


def nature_label(nature: str) -> str:
    """Etiqueta traducida del tipo de categoría (en la BD se guarda el valor interno)."""
    labels = {
        "necesario": tr("Categories", "Necesario"),
        "prescindible": tr("Categories", "Prescindible"),
        "ingreso": tr("Categories", "Ingreso"),
        "transferencia": tr("Categories", "Transferencia"),
        "sin_clasificar": tr("Categories", "Sin clasificar"),
    }
    return labels.get(nature, nature)


def _buttons(dialog: QDialog, ok_text: str | None = None) -> QDialogButtonBox:
    box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    box.button(QDialogButtonBox.Ok).setText(ok_text or dialog.tr("Aceptar"))
    box.button(QDialogButtonBox.Cancel).setText(dialog.tr("Cancelar"))
    box.accepted.connect(dialog.accept)
    box.rejected.connect(dialog.reject)
    return box


def _name_error(name: str, taken: Sequence[str]) -> str | None:
    if not name:
        return tr("Categories", "El nombre no puede estar vacío")
    if fold(name) in {fold(t) for t in taken}:
        return tr("Categories", "Ya existe «{}»").format(name)
    return None


# ------------------------------------------------------------------- edición
class CategoryEditDialog(QDialog):
    """Crea o edita una categoría: nombre, categoría padre, tipo y color."""

    def __init__(self, categories: Sequence[Category], category: Category | None = None, *,
                 parent_id: int | None = None, excluded_parent_ids: Sequence[int] = (),
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Editar categoría") if category else self.tr("Nueva categoría"))
        self._taken = [c.name for c in categories if category is None or c.id != category.id]

        self.name_edit = QLineEdit(category.name if category else "")
        self.parent_combo = QComboBox()
        self.parent_combo.addItem(self.tr("(ninguna)"), NO_PARENT)
        has_children = category is not None and any(c.parent_id == category.id for c in categories)
        for c in ordered_categories(list(categories)):
            if c.parent_id is not None:  # solo las principales pueden ser padre
                continue
            if category is not None and c.id == category.id or c.id in excluded_parent_ids:
                continue
            self.parent_combo.addItem(color_dot_icon(c.color), c.name, c.id)
        wanted = category.parent_id if category else parent_id
        self.parent_combo.setCurrentIndex(
            max(self.parent_combo.findData(wanted if wanted is not None else NO_PARENT), 0))
        if has_children:
            self.parent_combo.setCurrentIndex(0)
            self.parent_combo.setEnabled(False)
            self.parent_combo.setToolTip(self.tr(
                "Tiene subcategorías, así que no puede ser subcategoría de otra"))
        self.nature_combo = QComboBox()
        for nature in NATURES:
            self.nature_combo.addItem(nature_label(nature), nature)
        self.nature_combo.setCurrentIndex(
            max(self.nature_combo.findData(category.nature if category else "sin_clasificar"), 0))
        self.color_button = ColorPickerButton(category.color if category else DEFAULT_COLOR)
        self.error_label = QLabel()
        set_message_style(self.error_label, "error")
        self.error_label.hide()

        form = QFormLayout()
        form.addRow(self.tr("Nombre:"), self.name_edit)
        form.addRow(self.tr("Categoría padre:"), self.parent_combo)
        form.addRow(self.tr("Tipo:"), self.nature_combo)
        form.addRow(self.tr("Color:"), self.color_button)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error_label)
        layout.addWidget(_buttons(self))

    def values(self) -> dict[str, object]:
        pid = self.parent_combo.currentData()
        return {"name": self.name_edit.text().strip(),
                "parent_id": None if pid in (None, NO_PARENT) else int(pid),
                "nature": self.nature_combo.currentData(), "color": self.color_button.color()}

    def accept(self) -> None:
        error = _name_error(str(self.values()["name"]), self._taken)
        self.error_label.setVisible(error is not None)
        if error:
            self.error_label.setText(error)
            return
        super().accept()


class TagEditDialog(QDialog):
    """Crea una etiqueta o cambia su nombre (`with_color=False`: solo el nombre)."""

    def __init__(self, tags: Sequence[Tag], tag: Tag | None = None, *, with_color: bool = True,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Nueva etiqueta") if tag is None
                            else self.tr("Renombrar etiqueta"))
        self._taken = [t.name for t in tags if tag is None or t.id != tag.id]
        self.name_edit = QLineEdit(tag.name if tag else "")
        self.color_button = ColorPickerButton(tag.color if tag else DEFAULT_COLOR)
        self.error_label = QLabel()
        set_message_style(self.error_label, "error")
        self.error_label.hide()
        form = QFormLayout()
        form.addRow(self.tr("Nombre:"), self.name_edit)
        if with_color:
            form.addRow(self.tr("Color:"), self.color_button)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error_label)
        layout.addWidget(_buttons(self))

    def values(self) -> dict[str, str]:
        return {"name": self.name_edit.text().strip(), "color": self.color_button.color()}

    def accept(self) -> None:
        error = _name_error(self.values()["name"], self._taken)
        self.error_label.setVisible(error is not None)
        if error:
            self.error_label.setText(error)
            return
        super().accept()


# ------------------------------------------------------------------- destino
class TargetDialog(QDialog):
    """Elige la categoría o etiqueta de destino (fusionar, o reasignar antes de borrar)."""

    def __init__(self, title: str, text: str, items: Sequence[tuple[int, str, str]],
                 ok_text: str, parent: QWidget | None = None) -> None:
        """`items`: (id, nombre, color) de los posibles destinos."""
        super().__init__(parent)
        self.setWindowTitle(title)
        self.combo = QComboBox()
        for item_id, name, color in items:
            self.combo.addItem(color_dot_icon(color), name, item_id)
        label = QLabel(text)
        label.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(label)
        layout.addWidget(self.combo)
        if not items:
            layout.addWidget(QLabel(self.tr("No hay ningún otro elemento al que pasarlos.")))
        box = _buttons(self, ok_text)
        box.button(QDialogButtonBox.Ok).setEnabled(bool(items))
        layout.addWidget(box)

    def target_id(self) -> int | None:
        value = self.combo.currentData()
        return None if value is None else int(value)


# ------------------------------------------------------- buscar parecidos
class SimilarSearchDialog(QDialog):
    """Busca en los movimientos anteriores por texto o regex y asigna una categoría o etiqueta.

    Opcionalmente crea una regla con el mismo texto para los movimientos futuros. Los
    movimientos marcados reciben la asignación como manual; la regla no toca los ya existentes.
    """

    def __init__(self, kind: str, target_id: int, db_path: Path | str | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.resize(820, 600)
        self._db_path = db_path
        self._kind = kind
        self._target_id = target_id
        self._searched: tuple[str, bool, bool] | None = None
        self.assigned_count = 0
        self.created_rule: Rule | None = None

        with open_db(db_path) as conn:
            self._categories = {c.id: c.name for c in
                                services.list_categories(conn, include_archived=True)}
            target = (services.get_category(conn, target_id) if kind == CATEGORY
                      else services.get_tag(conn, target_id))
        if target is None:
            raise ValueError("El elemento ya no existe")
        self._target_name = target.name
        self.setWindowTitle(
            self.tr("Buscar movimientos parecidos para la categoría «{}»").format(target.name)
            if kind == CATEGORY else
            self.tr("Buscar movimientos parecidos para la etiqueta «{}»").format(target.name))

        self.pattern_edit = QLineEdit()
        self.pattern_edit.setPlaceholderText(
            self.tr("Texto o expresión regular que debe tener el concepto original"))
        self.regex_check = QCheckBox(self.tr("Expresión regular"))
        self.case_check = QCheckBox(self.tr("Distinguir mayúsculas"))
        self.search_button = make_button(self.tr("Buscar"), "search")
        self.search_button.setDefault(True)
        self.error_label = QLabel()
        set_message_style(self.error_label, "error")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        self.summary_label = QLabel()

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([
            self.tr("Fecha"), self.tr("Concepto"), self.tr("Importe"), self.tr("Categoría"),
            self.tr("Etiquetas")])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setStretchLastSection(True)
        self.all_button = make_button(self.tr("Marcar todos"), "square-check")
        self.none_button = make_button(self.tr("Desmarcar todos"), "square")
        self.rule_check = QCheckBox(self.tr("Crear una regla para los movimientos futuros "
                                            "con este texto"))

        search_row = QHBoxLayout()
        search_row.addWidget(self.pattern_edit, 1)
        search_row.addWidget(self.search_button)
        options = QHBoxLayout()
        options.addWidget(self.regex_check)
        options.addWidget(self.case_check)
        options.addStretch(1)
        marks = QHBoxLayout()
        marks.addWidget(self.summary_label, 1)
        marks.addWidget(self.all_button)
        marks.addWidget(self.none_button)

        ok_text = (self.tr("Asignar la categoría «{}»") if kind == CATEGORY
                   else self.tr("Asignar la etiqueta «{}»")).format(target.name)
        self.buttons = _buttons(self, ok_text)
        self.ok_button = self.buttons.button(QDialogButtonBox.Ok)
        self.ok_button.setEnabled(False)

        layout = QVBoxLayout(self)
        layout.addLayout(search_row)
        layout.addLayout(options)
        layout.addWidget(self.error_label)
        layout.addLayout(marks)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.rule_check)
        layout.addWidget(self.buttons)

        self.search_button.clicked.connect(self.search)
        self.pattern_edit.returnPressed.connect(self.search)
        for signal in (self.pattern_edit.textChanged, self.regex_check.toggled,
                       self.case_check.toggled):
            signal.connect(lambda *_: self._invalidate())
        self.all_button.clicked.connect(lambda: self._mark_all(Qt.Checked))
        self.none_button.clicked.connect(lambda: self._mark_all(Qt.Unchecked))
        self.table.itemChanged.connect(lambda *_: self._update_ok())
        self.rule_check.toggled.connect(lambda *_: self._update_ok())

    # ---------------------------------------------------------- búsqueda
    def _params(self) -> tuple[str, bool, bool]:
        return (self.pattern_edit.text().strip(), self.regex_check.isChecked(),
                self.case_check.isChecked())

    def _invalidate(self) -> None:
        """Si cambia el texto, los resultados dejan de corresponderse con él."""
        self._searched = None
        self._update_ok()

    def _update_ok(self) -> None:
        self.ok_button.setEnabled(
            self._searched is not None
            and (bool(self.checked_ids()) or self.rule_check.isChecked()))

    def search(self) -> None:
        """Busca con el texto actual y rellena la tabla (todo marcado)."""
        pattern, regex, case = self._params()
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.blockSignals(False)
        self._searched = None
        try:
            with open_db(self._db_path) as conn:
                found = engine.find_matching_transactions(
                    pattern, regex=regex, case_sensitive=case, conn=conn)
        except engine.RuleValidationError as e:
            self.error_label.setText("\n".join(e.errors))
            self.error_label.show()
            self.summary_label.setText("")
            self._update_ok()
            return
        self.error_label.hide()
        self.table.blockSignals(True)
        self.table.setRowCount(len(found))
        for r, tx in enumerate(found):
            tags = ", ".join(t.name for t in tx.tags)
            cells = [format_date(tx.op_date), tx.display_concept, format_money(tx.amount_cents),
                     self._categories.get(tx.category_id, "") if tx.category_id else "", tags]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c == 0:
                    item.setData(ID_ROLE, tx.id)
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    item.setCheckState(Qt.Checked)
                elif c == 2:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, item)
        self.table.blockSignals(False)
        self.table.resizeColumnsToContents()
        self.summary_label.setText(self.tr("%n movimiento(s) encontrado(s)", "", len(found)))
        self._searched = (pattern, regex, case)
        self._update_ok()

    def checked_ids(self) -> list[int]:
        return [self.table.item(r, 0).data(ID_ROLE) for r in range(self.table.rowCount())
                if self.table.item(r, 0).checkState() == Qt.Checked]

    def _mark_all(self, state: Qt.CheckState) -> None:
        self.table.blockSignals(True)
        for r in range(self.table.rowCount()):
            self.table.item(r, 0).setCheckState(state)
        self.table.blockSignals(False)
        self._update_ok()

    # ----------------------------------------------------------- guardar
    def _rule_actions(self) -> list[dict[str, object]]:
        if self._kind == CATEGORY:
            return [{"type": "set_category", "value": self._target_id}]
        return [{"type": "add_tags", "value": [self._target_id]}]

    def accept(self) -> None:
        if self._searched is None:
            return
        pattern, regex, case = self._searched
        ids = self.checked_ids()
        try:
            with open_db(self._db_path) as conn, db_transaction(conn):
                if ids and self._kind == CATEGORY:
                    transactions.set_category_many(conn, ids, self._target_id)
                elif ids:
                    transactions.set_tags_many(conn, ids, [self._target_id])
                if self.rule_check.isChecked():
                    name = (self.tr("Concepto casa con «{}»") if regex
                            else self.tr("Concepto contiene «{}»")).format(pattern)
                    self.created_rule = engine.create_rule(
                        name, conditions=[engine.text_condition(
                            pattern, regex=regex, case_sensitive=case)],
                        actions=self._rule_actions(), conn=conn)
        except engine.RuleValidationError as e:
            self.error_label.setText("\n".join(e.errors))
            self.error_label.show()
            return
        except Exception as e:  # noqa: BLE001  (se muestra al usuario, no se pierde en silencio)
            messages.warn(self, self.tr("No se han podido guardar los cambios"), str(e))
            return
        self.assigned_count = len(ids)
        super().accept()
