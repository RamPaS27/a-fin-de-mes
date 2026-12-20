"""Página «Categorías y etiquetas»: árbol de categorías y lista de etiquetas."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QPushButton,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afm.db import services, taxonomy
from afm.db.models import Category, Tag
from afm.ui import messages
from afm.ui.dbaccess import open_db
from afm.ui.icons import color_dot_icon, muted_color
from afm.ui.taxonomy_dialogs import (
    CATEGORY,
    TAG,
    CategoryEditDialog,
    SimilarSearchDialog,
    TagEditDialog,
    TargetDialog,
    nature_label,
)
from afm.ui.widgets import color as color_widgets
from afm.ui.widgets.buttons import make_button, page_header
from afm.ui.widgets.color import ColorLabel

ID_ROLE = Qt.UserRole
COL_NAME, COL_NATURE, COL_COLOR, COL_COUNT = range(4)
TAG_COL_NAME, TAG_COL_COLOR, TAG_COL_COUNT = range(3)


def _tree(headers: list[str]) -> QTreeWidget:
    tree = QTreeWidget()
    tree.setColumnCount(len(headers))
    tree.setHeaderLabels(headers)
    tree.setSelectionMode(QAbstractItemView.SingleSelection)
    tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
    tree.setAlternatingRowColors(True)
    tree.setUniformRowHeights(True)
    tree.header().setStretchLastSection(False)
    tree.header().setSectionResizeMode(0, tree.header().ResizeMode.Stretch)
    return tree


class CategoriasPage(QWidget):
    """Dos pestañas: categorías (árbol padre/hijas) y etiquetas (lista plana)."""

    view_category_requested = Signal(int)  # id de categoría: abrir Movimientos filtrada
    view_tag_requested = Signal(int)

    def __init__(self, db_path: Path | str | None = None) -> None:
        super().__init__()
        self.title = self.tr("Categorías y etiquetas")
        self._db_path = db_path
        self._categories: dict[int, Category] = {}
        self._tags: dict[int, Tag] = {}
        self._cat_usage: dict[int, taxonomy.Usage] = {}
        self._tag_usage: dict[int, taxonomy.Usage] = {}

        heading = page_header(self.title, "tags")

        # --- categorías
        self.category_tree = _tree([self.tr("Nombre"), self.tr("Tipo"), self.tr("Color"),
                                    self.tr("Movimientos")])
        self.new_category_button = make_button(self.tr("Nueva"), "plus", role="primary")
        self.new_subcategory_button = make_button(self.tr("Nueva subcategoría"), "list-plus")
        self.edit_category_button = make_button(self.tr("Editar…"), "pencil")
        self.archive_category_button = make_button(self.tr("Archivar"), "archive")
        self.merge_category_button = make_button(self.tr("Fusionar…"), "merge")
        self.delete_category_button = make_button(self.tr("Borrar"), "trash-2", role="danger")
        self.view_category_button = make_button(self.tr("Ver movimientos"), "eye")
        self.find_category_button = make_button(self.tr("Buscar movimientos parecidos…"), "search")
        self._category_selection_buttons = [
            self.new_subcategory_button, self.edit_category_button, self.archive_category_button,
            self.merge_category_button, self.delete_category_button, self.view_category_button,
            self.find_category_button]
        categories_tab = self._tab(self.category_tree, [
            self.new_category_button, self.new_subcategory_button, self.edit_category_button,
            self.archive_category_button, self.merge_category_button,
            self.delete_category_button], [self.view_category_button, self.find_category_button])

        # --- etiquetas
        self.tag_tree = _tree([self.tr("Nombre"), self.tr("Color"), self.tr("Usos")])
        self.new_tag_button = make_button(self.tr("Nueva"), "plus", role="primary")
        self.rename_tag_button = make_button(self.tr("Renombrar…"), "text-cursor-input")
        self.color_tag_button = make_button(self.tr("Cambiar color…"), "paintbrush")
        self.merge_tag_button = make_button(self.tr("Fusionar…"), "merge")
        self.delete_tag_button = make_button(self.tr("Borrar"), "trash-2", role="danger")
        self.view_tag_button = make_button(self.tr("Ver movimientos"), "eye")
        self.find_tag_button = make_button(self.tr("Buscar movimientos parecidos…"), "search")
        self._tag_selection_buttons = [
            self.rename_tag_button, self.color_tag_button, self.merge_tag_button,
            self.delete_tag_button, self.view_tag_button, self.find_tag_button]
        tags_tab = self._tab(self.tag_tree, [
            self.new_tag_button, self.rename_tag_button, self.color_tag_button,
            self.merge_tag_button, self.delete_tag_button],
            [self.view_tag_button, self.find_tag_button])

        self.tabs = QTabWidget()
        self.tabs.addTab(categories_tab, self.tr("Categorías"))
        self.tabs.addTab(tags_tab, self.tr("Etiquetas"))

        layout = QVBoxLayout(self)
        layout.addWidget(heading)
        layout.addWidget(self.tabs, 1)

        self.category_tree.itemSelectionChanged.connect(self._update_buttons)
        self.tag_tree.itemSelectionChanged.connect(self._update_buttons)
        self.category_tree.itemDoubleClicked.connect(lambda *_: self.edit_category())
        self.new_category_button.clicked.connect(lambda: self.create_category())
        self.new_subcategory_button.clicked.connect(self._create_subcategory)
        self.edit_category_button.clicked.connect(lambda: self.edit_category())
        self.archive_category_button.clicked.connect(lambda: self.toggle_archive_category())
        self.merge_category_button.clicked.connect(lambda: self.merge_category())
        self.delete_category_button.clicked.connect(lambda: self.delete_category())
        self.view_category_button.clicked.connect(lambda: self.view_category_transactions())
        self.find_category_button.clicked.connect(lambda: self.find_similar(CATEGORY))
        self.new_tag_button.clicked.connect(lambda: self.create_tag())
        self.rename_tag_button.clicked.connect(lambda: self.rename_tag())
        self.color_tag_button.clicked.connect(lambda: self.change_tag_color())
        self.merge_tag_button.clicked.connect(lambda: self.merge_tag())
        self.delete_tag_button.clicked.connect(lambda: self.delete_tag())
        self.view_tag_button.clicked.connect(lambda: self.view_tag_transactions())
        self.find_tag_button.clicked.connect(lambda: self.find_similar(TAG))

        self.reload()

    def _tab(self, tree: QTreeWidget, buttons: list[QPushButton], extra: list[QPushButton]
             ) -> QWidget:
        tab = QWidget()
        column = QVBoxLayout()
        column.setSpacing(8)
        for b in buttons:
            column.addWidget(b)
        column.addSpacing(12)
        for b in extra:
            column.addWidget(b)
        column.addStretch(1)
        layout = QHBoxLayout(tab)
        layout.addWidget(tree, 1)
        layout.addLayout(column)
        return tab

    # ------------------------------------------------------------- carga
    def showEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.reload()  # otras páginas (Movimientos, Reglas) pueden haber cambiado los usos

    def reload(self) -> None:
        """Vuelve a leer categorías y etiquetas conservando la selección."""
        sel_cat, sel_tag = self.selected_category_id(), self.selected_tag_id()
        with open_db(self._db_path) as conn:
            self._categories = {c.id: c for c in
                                services.list_categories(conn, include_archived=True)}
            self._cat_usage = taxonomy.category_usage(conn)
            self._tags = {t.id: t for t in services.list_tags(conn)}
            self._tag_usage = taxonomy.tag_usage(conn)
        self._fill_categories(sel_cat)
        self._fill_tags(sel_tag)
        self._update_buttons()

    def _fill_categories(self, select_id: int | None) -> None:
        tree = self.category_tree
        tree.clear()
        children: dict[int | None, list[Category]] = {}
        for c in self._categories.values():
            parent = c.parent_id if c.parent_id in self._categories else None
            children.setdefault(parent, []).append(c)
        for group in children.values():
            group.sort(key=lambda c: (c.name.casefold(), c.id))

        def add(parent_item: QTreeWidgetItem | None, parent_id: int | None) -> None:
            for c in children.get(parent_id, ()):
                item = QTreeWidgetItem(parent_item) if parent_item else QTreeWidgetItem(tree)
                name = (self.tr("{} (archivada)").format(c.name) if c.archived else c.name)
                item.setText(COL_NAME, name)
                item.setIcon(COL_NAME, color_dot_icon(c.color))
                item.setData(COL_NAME, ID_ROLE, c.id)
                item.setText(COL_NATURE, nature_label(c.nature))
                item.setData(COL_NATURE, ID_ROLE, c.nature)
                item.setText(COL_COUNT, str(self._cat_usage[c.id].transactions))
                item.setTextAlignment(COL_COUNT, Qt.AlignRight | Qt.AlignVCenter)
                if c.archived:
                    for col in (COL_NAME, COL_NATURE, COL_COUNT):
                        item.setForeground(col, QBrush(QColor(muted_color())))
                tree.setItemWidget(item, COL_COLOR, ColorLabel(c.color, c.color))
                add(item, c.id)

        add(None, None)
        tree.expandAll()
        tree.resizeColumnToContents(COL_NATURE)
        tree.resizeColumnToContents(COL_COLOR)
        tree.resizeColumnToContents(COL_COUNT)
        self._select(tree, select_id)

    def _fill_tags(self, select_id: int | None) -> None:
        tree = self.tag_tree
        tree.clear()
        for t in sorted(self._tags.values(), key=lambda t: (t.name.casefold(), t.id)):
            item = QTreeWidgetItem(tree)
            item.setText(TAG_COL_NAME, t.name)
            item.setIcon(TAG_COL_NAME, color_dot_icon(t.color))
            item.setData(TAG_COL_NAME, ID_ROLE, t.id)
            item.setText(TAG_COL_COUNT, str(self._tag_usage[t.id].transactions))
            item.setTextAlignment(TAG_COL_COUNT, Qt.AlignRight | Qt.AlignVCenter)
            tree.setItemWidget(item, TAG_COL_COLOR, ColorLabel(t.color, t.color))
        tree.resizeColumnToContents(TAG_COL_COLOR)
        tree.resizeColumnToContents(TAG_COL_COUNT)
        self._select(tree, select_id)

    @staticmethod
    def _select(tree: QTreeWidget, item_id: int | None) -> None:
        if item_id is None:
            return
        stack = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
        while stack:
            item = stack.pop()
            if item.data(0, ID_ROLE) == item_id:
                tree.setCurrentItem(item)
                return
            stack.extend(item.child(i) for i in range(item.childCount()))

    # -------------------------------------------------------- selección
    def selected_category_id(self) -> int | None:
        items = self.category_tree.selectedItems()
        return items[0].data(COL_NAME, ID_ROLE) if items else None

    def selected_tag_id(self) -> int | None:
        items = self.tag_tree.selectedItems()
        return items[0].data(TAG_COL_NAME, ID_ROLE) if items else None

    def select_category(self, category_id: int) -> None:
        self._select(self.category_tree, category_id)

    def select_tag(self, tag_id: int) -> None:
        self._select(self.tag_tree, tag_id)

    def _update_buttons(self) -> None:
        cat = self._categories.get(self.selected_category_id() or 0)
        for b in self._category_selection_buttons:
            b.setEnabled(cat is not None)
        if cat is not None:
            self.archive_category_button.setText(
                self.tr("Restaurar") if cat.archived else self.tr("Archivar"))
        tag_selected = self.selected_tag_id() is not None
        for b in self._tag_selection_buttons:
            b.setEnabled(tag_selected)

    def _run(self, title: str, action: Callable[..., object]) -> bool:
        """Ejecuta una escritura; si falla lo cuenta al usuario. Siempre recarga la vista."""
        try:
            with open_db(self._db_path) as conn:
                action(conn)
        except Exception as e:  # noqa: BLE001  (se muestra al usuario, no se pierde en silencio)
            messages.warn(self, title, str(e))
            self.reload()
            return False
        self.reload()
        return True

    # -------------------------------------------------------- categorías
    def _create_subcategory(self) -> None:
        sel = self._categories.get(self.selected_category_id() or 0)
        if sel is not None and sel.parent_id in self._categories:
            sel = self._categories[sel.parent_id]  # bajo la principal de la subcategoría elegida
        self.create_category(parent_id=sel.id if sel else None)

    def create_category(self, parent_id: int | None = None) -> Category | None:
        dlg = CategoryEditDialog(list(self._categories.values()), parent_id=parent_id,
                                 parent=self)
        if dlg.exec() != QDialog.Accepted:
            return None
        v = dlg.values()
        created: list[Category] = []

        def action(conn):  # type: ignore[no-untyped-def]
            created.append(services.create_category(
                conn, v["name"], color=v["color"], parent_id=v["parent_id"], nature=v["nature"]))

        if not self._run(self.tr("No se ha podido crear la categoría"), action):
            return None
        self.select_category(created[0].id)
        return created[0]

    def edit_category(self, category_id: int | None = None) -> bool:
        cid = category_id if category_id is not None else self.selected_category_id()
        cat = self._categories.get(cid or 0)
        if cat is None:
            return False
        with open_db(self._db_path) as conn:
            excluded = taxonomy.descendant_ids(conn, cat.id)
        dlg = CategoryEditDialog(list(self._categories.values()), cat,
                                 excluded_parent_ids=sorted(excluded), parent=self)
        if dlg.exec() != QDialog.Accepted:
            return False
        v = dlg.values()

        def action(conn):  # type: ignore[no-untyped-def]
            taxonomy.check_parent(conn, cat.id, v["parent_id"])
            services.update_category(conn, Category(
                cat.id, v["name"], v["color"], v["parent_id"], v["nature"], cat.archived))

        ok = self._run(self.tr("No se ha podido guardar la categoría"), action)
        if ok:
            self.select_category(cat.id)
        return ok

    def toggle_archive_category(self, category_id: int | None = None) -> bool:
        cid = category_id if category_id is not None else self.selected_category_id()
        cat = self._categories.get(cid or 0)
        if cat is None:
            return False
        return self._run(
            self.tr("No se ha podido cambiar la categoría"),
            lambda conn: services.update_category(conn, Category(
                cat.id, cat.name, cat.color, cat.parent_id, cat.nature, not cat.archived)))

    def _destinations(self, exclude_id: int) -> list[tuple[int, str, str]]:
        """Categorías no archivadas (salvo `exclude_id`), con su ruta «Padre › Hija»."""
        def path(c: Category) -> str:
            names, seen = [c.name], {c.id}
            while c.parent_id in self._categories and c.parent_id not in seen:
                c = self._categories[c.parent_id]
                seen.add(c.id)
                names.append(c.name)
            return " › ".join(reversed(names))

        items = [(c.id, path(c), c.color) for c in self._categories.values()
                 if c.id != exclude_id and not c.archived]
        return sorted(items, key=lambda i: i[1].casefold())

    def merge_category(self, category_id: int | None = None) -> bool:
        """Fusiona la categoría en otra que se elige: reasigna movimientos y reglas."""
        cid = category_id if category_id is not None else self.selected_category_id()
        cat = self._categories.get(cid or 0)
        if cat is None:
            return False
        usage = self._cat_usage[cat.id]
        dlg = TargetDialog(
            self.tr("Fusionar categoría"),
            self.tr("Los movimientos y las reglas de «{}» ({} movimientos, {} reglas) pasarán a "
                    "la categoría que elijas y «{}» desaparecerá.").format(
                        cat.name, usage.transactions, usage.rules, cat.name),
            self._destinations(cat.id), self.tr("Fusionar"), self)
        if dlg.exec() != QDialog.Accepted or dlg.target_id() is None:
            return False
        target = dlg.target_id()
        return self._run(self.tr("No se ha podido fusionar la categoría"),
                         lambda conn: taxonomy.merge_categories(conn, cat.id, target))

    def delete_category(self, category_id: int | None = None) -> bool:
        """Borra la categoría; si tiene movimientos o reglas, pide una categoría de destino."""
        cid = category_id if category_id is not None else self.selected_category_id()
        cat = self._categories.get(cid or 0)
        if cat is None:
            return False
        usage = self._cat_usage[cat.id]
        target: int | None = None
        if usage.in_use:
            dlg = TargetDialog(
                self.tr("Borrar categoría"),
                self.tr("«{}» se usa en {} movimientos y {} reglas. Elige la categoría a la que "
                        "pasarán antes de borrarla.").format(
                            cat.name, usage.transactions, usage.rules),
                self._destinations(cat.id), self.tr("Reasignar y borrar"), self)
            if dlg.exec() != QDialog.Accepted or dlg.target_id() is None:
                return False
            target = dlg.target_id()
        elif not messages.confirm(self, self.tr("Borrar categoría"),
                                  self.tr("¿Borrar la categoría «{}»?").format(cat.name)):
            return False
        return self._run(self.tr("No se ha podido borrar la categoría"),
                         lambda conn: taxonomy.delete_category(conn, cat.id, reassign_to=target))

    def view_category_transactions(self, category_id: int | None = None) -> None:
        cid = category_id if category_id is not None else self.selected_category_id()
        if cid is not None:
            self.view_category_requested.emit(cid)

    # --------------------------------------------------------- etiquetas
    def create_tag(self) -> Tag | None:
        dlg = TagEditDialog(list(self._tags.values()), parent=self)
        if dlg.exec() != QDialog.Accepted:
            return None
        v = dlg.values()
        created: list[Tag] = []
        if not self._run(self.tr("No se ha podido crear la etiqueta"),
                         lambda conn: created.append(
                             services.create_tag(conn, v["name"], color=v["color"]))):
            return None
        self.select_tag(created[0].id)
        return created[0]

    def rename_tag(self, tag_id: int | None = None) -> bool:
        tid = tag_id if tag_id is not None else self.selected_tag_id()
        tag = self._tags.get(tid or 0)
        if tag is None:
            return False
        dlg = TagEditDialog(list(self._tags.values()), tag, with_color=False, parent=self)
        if dlg.exec() != QDialog.Accepted:
            return False
        name = dlg.values()["name"]
        ok = self._run(self.tr("No se ha podido renombrar la etiqueta"),
                       lambda conn: services.update_tag(conn, Tag(tag.id, name, tag.color)))
        if ok:
            self.select_tag(tag.id)
        return ok

    def change_tag_color(self, tag_id: int | None = None) -> bool:
        tid = tag_id if tag_id is not None else self.selected_tag_id()
        tag = self._tags.get(tid or 0)
        if tag is None:
            return False
        chosen = color_widgets.choose_color(self, tag.color)
        if chosen is None or chosen == tag.color:
            return False
        ok = self._run(self.tr("No se ha podido cambiar el color"),
                       lambda conn: services.update_tag(conn, Tag(tag.id, tag.name, chosen)))
        if ok:
            self.select_tag(tag.id)
        return ok

    def merge_tag(self, tag_id: int | None = None) -> bool:
        tid = tag_id if tag_id is not None else self.selected_tag_id()
        tag = self._tags.get(tid or 0)
        if tag is None:
            return False
        usage = self._tag_usage[tag.id]
        items = sorted(((t.id, t.name, t.color) for t in self._tags.values() if t.id != tag.id),
                       key=lambda i: i[1].casefold())
        dlg = TargetDialog(
            self.tr("Fusionar etiqueta"),
            self.tr("Los movimientos y las reglas de «{}» ({} usos, {} reglas) pasarán a la "
                    "etiqueta que elijas y «{}» desaparecerá.").format(
                        tag.name, usage.transactions, usage.rules, tag.name),
            items, self.tr("Fusionar"), self)
        if dlg.exec() != QDialog.Accepted or dlg.target_id() is None:
            return False
        target = dlg.target_id()
        return self._run(self.tr("No se ha podido fusionar la etiqueta"),
                         lambda conn: taxonomy.merge_tags(conn, tag.id, target))

    def delete_tag(self, tag_id: int | None = None) -> bool:
        tid = tag_id if tag_id is not None else self.selected_tag_id()
        tag = self._tags.get(tid or 0)
        if tag is None:
            return False
        usage = self._tag_usage[tag.id]
        text = self.tr("¿Borrar la etiqueta «{}»?").format(tag.name)
        if usage.in_use:
            text += "\n" + self.tr(
                "Se quitará de {} movimientos y de {} reglas.").format(
                    usage.transactions, usage.rules)
        if not messages.confirm(self, self.tr("Borrar etiqueta"), text):
            return False
        return self._run(self.tr("No se ha podido borrar la etiqueta"),
                         lambda conn: taxonomy.delete_tag(conn, tag.id))

    def view_tag_transactions(self, tag_id: int | None = None) -> None:
        tid = tag_id if tag_id is not None else self.selected_tag_id()
        if tid is not None:
            self.view_tag_requested.emit(tid)

    # ------------------------------------------------- buscar parecidos
    def find_similar(self, kind: str) -> SimilarSearchDialog | None:
        """Abre la búsqueda de movimientos parecidos para la categoría o etiqueta elegida."""
        target = self.selected_category_id() if kind == CATEGORY else self.selected_tag_id()
        if target is None:
            return None
        dlg = SimilarSearchDialog(kind, target, self._db_path, self)
        dlg.exec()
        self.reload()
        return dlg
