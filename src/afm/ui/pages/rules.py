"""Página «Reglas»: lista ordenable por arrastre, editor, borrado y recálculo global."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.db import services
from afm.db.models import Rule
from afm.rules import engine
from afm.ui import messages
from afm.ui.dbaccess import open_db
from afm.ui.dialogs.rule_editor import RuleEditorDialog
from afm.ui.rule_text import Names, summarize_rule
from afm.ui.widgets.buttons import make_button, page_header

ID_ROLE = Qt.UserRole


class RulesPage(QWidget):
    """Reglas por prioridad (arriba = primero). La casilla de cada fila activa o desactiva."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        super().__init__()
        self.title = self.tr("Reglas")
        self._db_path = db_path
        self._rules: dict[int, Rule] = {}
        self._loading = False

        heading = page_header(self.title, "wand-sparkles")

        self.list = QListWidget()
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.setDefaultDropAction(Qt.MoveAction)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setAlternatingRowColors(True)
        self.list.setWordWrap(True)

        self.new_button = make_button(self.tr("Nueva regla…"), "plus", role="primary")
        self.edit_button = make_button(self.tr("Editar…"), "pencil")
        self.up_button = make_button(self.tr("Subir"), "arrow-up")
        self.down_button = make_button(self.tr("Bajar"), "arrow-down")
        self.delete_button = make_button(self.tr("Borrar"), "trash-2", role="danger")
        self.recompute_button = make_button(self.tr("Recalcular todas las reglas"), "refresh-cw")
        self.status_label = QLabel()
        self._selection_buttons = [self.edit_button, self.up_button, self.down_button,
                                   self.delete_button]

        row = QHBoxLayout()
        for b in (self.new_button, self.edit_button, self.up_button, self.down_button,
                  self.delete_button):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.recompute_button)
        layout = QVBoxLayout(self)
        layout.addWidget(heading)
        layout.addWidget(QLabel(self.tr(
            "Se aplican de arriba abajo: si dos reglas fijan el mismo campo, gana la primera.")))
        layout.addLayout(row)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.status_label)

        self.list.itemSelectionChanged.connect(self._update_buttons)
        self.list.itemChanged.connect(self._item_changed)
        self.list.itemDoubleClicked.connect(lambda *_: self.edit_rule())
        self.list.model().rowsMoved.connect(self._rows_moved)
        self.new_button.clicked.connect(lambda: self.create_rule())
        self.edit_button.clicked.connect(lambda: self.edit_rule())
        self.up_button.clicked.connect(lambda: self.move_selected(-1))
        self.down_button.clicked.connect(lambda: self.move_selected(1))
        self.delete_button.clicked.connect(lambda: self.delete_rule())
        self.recompute_button.clicked.connect(lambda: self.recompute_all())
        self.reload()

    # ------------------------------------------------------------- carga
    def showEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.reload()

    def reload(self) -> None:
        selected = self.selected_rule_id()
        with open_db(self._db_path) as conn:
            rules = services.list_rules(conn)
            counts = engine.rule_effect_counts(conn=conn)
            names = Names(
                {a.id: a.name for a in services.list_accounts(conn)},
                {c.id: c.name for c in services.list_categories(conn, include_archived=True)},
                {t.id: t.name for t in services.list_tags(conn)})
        self._rules = {r.id: r for r in rules}
        self._loading = True
        try:
            self.list.clear()
            for r in rules:
                item = QListWidgetItem(self._text(r, names, counts.get(r.id, 0)))
                item.setData(ID_ROLE, r.id)
                item.setFlags((item.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsDragEnabled)
                              & ~Qt.ItemIsDropEnabled)
                item.setCheckState(Qt.Checked if r.enabled else Qt.Unchecked)
                item.setToolTip(self.tr("Marcada = activa. Arrastra para cambiar la prioridad."))
                self.list.addItem(item)
                if r.id == selected:
                    self.list.setCurrentItem(item)
        finally:
            self._loading = False
        self._update_buttons()

    def _text(self, rule: Rule, names: Names, count: int) -> str:
        return self.tr("{}\n{}\n%n movimiento(s) afectado(s)", "", count).format(
            rule.name, summarize_rule(rule, names))

    def rule_ids(self) -> list[int]:
        return [self.list.item(i).data(ID_ROLE) for i in range(self.list.count())]

    def selected_rule_id(self) -> int | None:
        items = self.list.selectedItems()
        return items[0].data(ID_ROLE) if items else None

    def _update_buttons(self) -> None:
        has = self.selected_rule_id() is not None
        for b in self._selection_buttons:
            b.setEnabled(has)

    def _fail(self, title: str, e: Exception) -> None:
        messages.warn(self, title, "\n".join(e.errors) if isinstance(
            e, engine.RuleValidationError) else str(e))

    # ------------------------------------------------------------- orden
    def _rows_moved(self, *_args) -> None:
        if not self._loading:
            self._persist_order()

    def move_selected(self, delta: int) -> None:
        row = self.list.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < self.list.count():
            return
        # moveRow emite rowsMoved, que guarda el orden (igual que al arrastrar)
        self.list.model().moveRow(self.list.rootIndex(), row, self.list.rootIndex(),
                                  target + 1 if delta > 0 else target)
        self.list.setCurrentRow(target)

    def _persist_order(self) -> None:
        try:
            with open_db(self._db_path) as conn:
                engine.reorder_rules(self.rule_ids(), conn=conn)
        except Exception as e:  # noqa: BLE001
            self._fail(self.tr("No se ha podido cambiar el orden"), e)
        self.reload()

    # ----------------------------------------------------- activar / editar
    def _item_changed(self, item: QListWidgetItem) -> None:
        if self._loading:
            return
        rule = self._rules.get(item.data(ID_ROLE))
        enabled = item.checkState() == Qt.Checked
        if rule is None or rule.enabled == enabled:
            return
        rule.enabled = enabled
        try:
            with open_db(self._db_path) as conn:
                engine.update_rule(rule, conn=conn)
        except Exception as e:  # noqa: BLE001
            self._fail(self.tr("No se ha podido cambiar la regla"), e)
        self.reload()

    def create_rule(self) -> Rule | None:
        return self._edit(None)

    def edit_rule(self, rule_id: int | None = None) -> Rule | None:
        rid = rule_id if rule_id is not None else self.selected_rule_id()
        return self._edit(self._rules[rid]) if rid in self._rules else None

    def _edit(self, rule: Rule | None) -> Rule | None:
        """Abre el editor; al guardar pregunta si se aplica también a los movimientos previos."""
        dlg = RuleEditorDialog(rule, self._db_path, self)
        if dlg.exec() != QDialog.Accepted:
            return None
        draft = dlg.rule()
        try:
            with open_db(self._db_path) as conn:
                if rule is None:
                    last = max((r.priority for r in services.list_rules(conn)), default=0)
                    saved = engine.create_rule(
                        draft.name, conditions=draft.conditions, actions=draft.actions,
                        match_mode=draft.match_mode, stop_processing=draft.stop_processing,
                        priority=last + 10, conn=conn)
                else:
                    engine.update_rule(draft, conn=conn)
                    saved = services.get_rule(conn, draft.id)
                pending = engine.preview_retroactive(saved, conn=conn) if saved.enabled else []
        except Exception as e:  # noqa: BLE001
            self._fail(self.tr("No se ha podido guardar la regla"), e)
            return None
        applied = 0
        if pending and messages.confirm(
                self, self.tr("Aplicar a movimientos anteriores"),
                self.tr("La regla «{}» cambiaría {} movimiento(s) existente(s). "
                        "¿Quieres aplicarla también a ellos?").format(saved.name, len(pending))):
            try:
                with open_db(self._db_path) as conn:
                    applied = engine.apply_retroactive(
                        saved, [tx.id for tx, _b, _a in pending], conn=conn)
            except Exception as e:  # noqa: BLE001
                self._fail(self.tr("No se ha podido aplicar la regla"), e)
        self.status_label.setText(
            self.tr("Regla «{}» guardada; %n movimiento(s) anterior(es) modificado(s).", "",
                    applied).format(saved.name))
        self.reload()
        self.list.setCurrentRow(self.rule_ids().index(saved.id))
        return saved

    # ------------------------------------------------------------ borrar
    def delete_rule(self, rule_id: int | None = None) -> bool:
        rid = rule_id if rule_id is not None else self.selected_rule_id()
        rule = self._rules.get(rid)
        if rule is None:
            return False
        with open_db(self._db_path) as conn:
            affected = engine.rule_effect_counts(conn=conn).get(rule.id, 0)
        if not messages.confirm(
                self, self.tr("Borrar regla"),
                self.tr("Se borrará la regla «{}». Sus efectos sobre {} movimiento(s) se "
                        "deshacerán y se recalcularán con el resto de reglas. ¿Continuar?")
                .format(rule.name, affected)):
            return False
        try:
            with open_db(self._db_path) as conn:
                changed = engine.delete_rule(rule.id, conn=conn)
        except Exception as e:  # noqa: BLE001
            self._fail(self.tr("No se ha podido borrar la regla"), e)
            return False
        self.status_label.setText(
            self.tr("Regla borrada; %n movimiento(s) recalculado(s).", "", changed))
        self.reload()
        return True

    # --------------------------------------------------------- recalcular
    def recompute_all(self) -> bool:
        if not messages.confirm(
                self, self.tr("Recalcular todas las reglas"),
                self.tr("Se deshará todo lo que han hecho las reglas y se volverán a aplicar "
                        "desde cero. Lo editado a mano no se toca. ¿Continuar?")):
            return False
        try:
            with open_db(self._db_path) as conn:
                touched = engine.recompute_all(conn=conn)
        except Exception as e:  # noqa: BLE001
            self._fail(self.tr("No se ha podido recalcular"), e)
            return False
        self.status_label.setText(
            self.tr("Recalculado: %n movimiento(s) modificado(s) por reglas.", "", touched))
        self.reload()
        return True
