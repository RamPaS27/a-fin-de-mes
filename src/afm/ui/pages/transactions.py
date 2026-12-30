"""Página «Movimientos»: tabla con carga diferida, filtros, edición en línea y menú contextual."""
from __future__ import annotations

import dataclasses
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QDate,
    QEvent,
    QLocale,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QRect,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QAction, QColor, QFontMetrics, QIcon, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from afm.ai import categorize
from afm.ai import config as ai_config
from afm.db import services, splits, transactions, transfers
from afm.db.connection import transaction as db_transaction
from afm.db.models import Account, Category, Tag, Transaction, TransactionFilter, TransactionTotals
from afm.db.splits import REMAINDER, NewSplit, SplitLine, split_lines
from afm.db.taxonomy import category_label
from afm.i18n import format_date, format_money
from afm.rules import engine
from afm.ui import messages
from afm.ui.dbaccess import open_db
from afm.ui.icons import (
    amount_color,
    badge_icon,
    color_dot_icon,
    color_dot_with_icon,
    contrast_text_color,
    expense_color,
    icon,
    income_color,
    muted_color,
)
from afm.ui.rule_dialog import RuleDialog
from afm.ui.split_dialog import SplitDialog
from afm.ui.theme import current_theme, theme_manager
from afm.ui.transaction_dialogs import (
    NO_CATEGORY,
    CategoryDialog,
    RawRowDialog,
    TagsDialog,
    fill_category_combo,
)
from afm.ui.transfer_dialogs import TransferLinkDialog, TransferSuggestionsDialog
from afm.ui.widgets.buttons import make_button, page_header
from afm.ui.workers import TaskRunner

_ROOT = QModelIndex()
TX_ROLE = Qt.UserRole + 1  # el `Transaction` completo de la fila

COL_DATE, COL_ACCOUNT, COL_CONCEPT, COL_CATEGORY, COL_TAGS, COL_AMOUNT, COL_BALANCE, COL_NOTES = range(8)
PAGE_SIZE = 200

# Periodos del selector rápido.
PERIOD_ALL, PERIOD_THIS_MONTH, PERIOD_LAST_MONTH, PERIOD_MONTH, PERIOD_RANGE = (
    "all", "this_month", "last_month", "month", "range")


# ------------------------------------------------------------------ periodos
def month_range(year: int, month: int) -> tuple[str, str]:
    """Primer y último día (ISO) de un mes."""
    first = date(year, month, 1)
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    return first.isoformat(), (nxt - timedelta(days=1)).isoformat()


def period_range(kind: str, today: date, *, year: int | None = None, month: int | None = None,
                 date_from: date | None = None, date_to: date | None = None
                 ) -> tuple[str | None, str | None]:
    """Rango (desde, hasta) ISO de un periodo; `(None, None)` es «todo»."""
    if kind == PERIOD_THIS_MONTH:
        return month_range(today.year, today.month)
    if kind == PERIOD_LAST_MONTH:
        last = today.replace(day=1) - timedelta(days=1)
        return month_range(last.year, last.month)
    if kind == PERIOD_MONTH and year and month:
        return month_range(year, month)
    if kind == PERIOD_RANGE:
        return (date_from.isoformat() if date_from else None,
                date_to.isoformat() if date_to else None)
    return None, None


# -------------------------------------------------------------------- modelo
class TransactionsModel(QAbstractTableModel):
    """Movimientos filtrados, cargados por páginas (`canFetchMore`/`fetchMore`).

    Las ediciones se guardan con origen «manual» y solo recargan la fila editada: así la fila no
    desaparece ni cambia de sitio aunque ya no cumpla el filtro, hasta el siguiente `reload`.
    """

    totals_changed = Signal()
    edited = Signal()
    failed = Signal(str)

    def __init__(self, db_path: Path | str | None = None, parent: QObject | None = None,
                 page_size: int = PAGE_SIZE) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self.page_size = page_size
        self.show_original = False
        self.filter = TransactionFilter()
        self.rows: list[Transaction] = []
        self.total = 0
        self.pending_count = 0  # categorías propuestas por la IA sin revisar (toda la BD)
        self.totals = TransactionTotals(0, 0, 0)
        self.accounts: dict[int, Account] = {}
        self.categories: list[Category] = []
        self.category_by_id: dict[int, Category] = {}
        self.tags: list[Tag] = []
        self.rule_names: dict[int, str] = {}
        self._headers = [
            self.tr("Fecha"), self.tr("Cuenta"), self.tr("Concepto"), self.tr("Categoría"),
            self.tr("Etiquetas"), self.tr("Importe"), self.tr("Saldo"), self.tr("Notas")]
        self._rule_icon = QIcon()
        self._manual_icon = QIcon()
        self._split_icon = icon("scissors")  # se recolorea solo con la paleta
        self._transfer_icon = icon("arrow-left-right")
        self._ai_icons: dict[str, QIcon] = {}
        self._build_badges()
        theme_manager().theme_changed.connect(self._theme_changed)

    def _build_badges(self) -> None:
        """Insignias del concepto (regla / manual) con los colores accent y warning del tema."""
        theme = current_theme()
        self._rule_icon = badge_icon(self.tr("R", "inicial de «regla», icono del concepto"),
                                     theme.accent)
        self._manual_icon = badge_icon(self.tr("M", "inicial de «manual», icono del concepto"),
                                       theme.warning)
        self._ai_icons.clear()  # `_ai_icon` los vuelve a crear con los colores del tema

    def _ai_icon(self, dot_color: str | None) -> QIcon:
        """Varita de la IA (color de acento) con el punto de la categoría, si lo hay."""
        key = dot_color or ""
        if key not in self._ai_icons:
            theme = current_theme()
            self._ai_icons[key] = (
                color_dot_with_icon(dot_color, "wand-sparkles", theme.accent, theme.base,
                                    theme.highlighted_text, theme.highlight)
                if dot_color else icon("wand-sparkles", theme.accent))
        return self._ai_icons[key]

    def _theme_changed(self, *_args: object) -> None:
        """Recalcula los colores guardados y repinta todas las celdas."""
        self._build_badges()
        if self.rows:
            self.dataChanged.emit(self.index(0, 0),
                                  self.index(len(self.rows) - 1, COL_NOTES))

    # ------------------------------------------------------------- carga
    def reload_reference(self) -> None:
        """Cuentas, categorías, etiquetas y nombres de reglas (para mostrar y para los combos)."""
        with open_db(self._db_path) as conn:
            self.accounts = {a.id: a for a in services.list_accounts(conn)}
            self.categories = services.list_categories(conn, include_archived=True)
            self.tags = services.list_tags(conn)
            self.rule_names = {r.id: r.name for r in services.list_rules(conn)}
        self.category_by_id = {c.id: c for c in self.categories}

    def set_filter(self, f: TransactionFilter) -> None:
        self.filter = f
        self.reload()

    def reload(self) -> None:
        """Vuelve a leer la primera página con el filtro actual y recalcula los totales."""
        with open_db(self._db_path) as conn:
            self.total = transactions.count_transactions(conn, self.filter)
            self.totals = transactions.transaction_totals(conn, self.filter)
            first = transactions.list_transactions(conn, self.filter, limit=self.page_size)
            self.pending_count = transactions.count_pending_review(conn)
        self.beginResetModel()
        self.rows = first
        self.endResetModel()
        self.totals_changed.emit()

    def canFetchMore(self, parent: QModelIndex | QPersistentModelIndex = _ROOT) -> bool:
        return not parent.isValid() and len(self.rows) < self.total

    def fetchMore(self, parent: QModelIndex | QPersistentModelIndex = _ROOT) -> None:
        if not self.canFetchMore(parent):
            return
        with open_db(self._db_path) as conn:
            more = transactions.list_transactions(
                conn, self.filter, limit=self.page_size, offset=len(self.rows))
        if not more:
            self.total = len(self.rows)  # se borraron movimientos desde la última carga
            return
        first = len(self.rows)
        self.beginInsertRows(QModelIndex(), first, first + len(more) - 1)
        self.rows.extend(more)
        self.endInsertRows()

    def set_show_original(self, value: bool) -> None:
        if value == self.show_original or not self.rows:
            self.show_original = value
            return
        self.show_original = value
        self.dataChanged.emit(self.index(0, COL_CONCEPT),
                              self.index(len(self.rows) - 1, COL_CONCEPT))

    # ------------------------------------------------------------ acceso
    def transaction_at(self, row: int) -> Transaction:
        return self.rows[row]

    def row_of(self, tx_id: int) -> int | None:
        return next((i for i, t in enumerate(self.rows) if t.id == tx_id), None)

    def refresh_rows(self, tx_ids: Iterable[int]) -> None:
        """Relee de la BD esas filas (ya cargadas) y recalcula los totales."""
        wanted = {i for i in tx_ids if self.row_of(i) is not None}
        if wanted:
            with open_db(self._db_path) as conn:
                fresh = {t.id: t for t in transactions.get_transactions(conn, list(wanted))}
            for tx_id, tx in fresh.items():
                row = self.row_of(tx_id)
                if row is not None:
                    self.rows[row] = tx
                    self.dataChanged.emit(self.index(row, 0), self.index(row, len(self._headers) - 1))
        with open_db(self._db_path) as conn:
            self.totals = transactions.transaction_totals(conn, self.filter)
            self.pending_count = transactions.count_pending_review(conn)
        self.totals_changed.emit()

    def uncategorized_ids(self, tx_ids: Sequence[int] | None = None) -> list[int]:
        """Ids sin categoría (ni propuesta de la IA) entre `tx_ids` o, sin ellos, entre todos los
        del filtro actual (también los que aún no se han cargado en la tabla)."""
        with open_db(self._db_path) as conn:
            if tx_ids is not None:
                return [t.id for t in transactions.get_transactions(conn, list(tx_ids))
                        if t.category_id is None and t.category_source == "none"]
            f = dataclasses.replace(self.filter, uncategorized=True, pending_review=False)
            return [t.id for t in transactions.list_transactions(conn, f)
                    if t.category_source == "none"]

    # ------------------------------------------------------------ edición
    def _write(self, tx_ids: Sequence[int], action: Callable[[sqlite3.Connection], None]) -> bool:
        try:
            with open_db(self._db_path) as conn, db_transaction(conn):
                action(conn)
        except (sqlite3.Error, ValueError) as e:  # ValueError: partes no válidas
            self.failed.emit(str(e))
            return False
        self.refresh_rows(tx_ids)
        self.edited.emit()
        return True

    def set_concept(self, tx_id: int, text: str) -> bool:
        """Concepto manual; vacío = volver al original (`update_transaction` lo resuelve)."""
        return self._write([tx_id], lambda c: transactions.update_transaction(
            c, tx_id, concept=text))

    def set_notes(self, tx_id: int, text: str) -> bool:
        return self._write([tx_id], lambda c: transactions.update_transaction(
            c, tx_id, notes=text))

    def set_category(self, tx_ids: Sequence[int], category_id: int | None) -> bool:
        return self._write(tx_ids, lambda c: transactions.set_category_many(
            c, tx_ids, category_id))

    def set_splits(self, tx_id: int, parts: Sequence[NewSplit], *,
                   category_id: int | None = transactions.UNSET) -> bool:
        """Guarda las partes del movimiento (vacío = quitar la división). Si se da `category_id`,
        también la categoría del resto (la del movimiento) como categoría manual."""
        def action(conn: sqlite3.Connection) -> None:
            splits.set_splits(conn, tx_id, parts)
            if category_id is not transactions.UNSET:
                transactions.update_transaction(conn, tx_id, category_id=category_id)

        return self._write([tx_id], action)

    def link_transfer(self, tx_a: int, tx_b: int) -> bool:
        """Vincula dos movimientos como transferencia entre cuentas."""
        return self.link_transfers([(tx_a, tx_b)])

    def link_transfers(self, pairs: Sequence[tuple[int, int]]) -> bool:
        """Vincula varias parejas a la vez: si una falla no se vincula ninguna."""
        def action(conn: sqlite3.Connection) -> None:
            for a, b in pairs:
                transfers.link_transfer(conn, a, b)

        return self._write([i for pair in pairs for i in pair], action)

    def unlink_transfer(self, tx_id: int) -> bool:
        """Quita el vínculo del movimiento; se refrescan los dos lados."""
        row = self.row_of(tx_id)
        ref = self.rows[row].transfer if row is not None else None
        ids = [tx_id] if ref is None else [tx_id, ref.other_id]
        return self._write(ids, lambda c: transfers.unlink_transfer(c, tx_id))

    def transfer_suggestions(self, date_from: str | None = None, date_to: str | None = None
                             ) -> list[transfers.TransferSuggestion]:
        """Parejas de movimientos del mismo día e importe opuesto entre cuentas distintas."""
        with open_db(self._db_path) as conn:
            return transfers.find_transfer_pairs(conn, date_from=date_from, date_to=date_to)

    def accept_ai(self, tx_ids: Sequence[int]) -> bool:
        """Da por buenas las categorías propuestas por la IA (pasan a «manual»)."""
        return self._write(tx_ids, lambda c: transactions.accept_ai_categories(c, tx_ids))

    def set_tags(self, tx_ids: Sequence[int], tag_ids: Sequence[int], *, replace: bool = True
                 ) -> bool:
        return self._write(tx_ids, lambda c: transactions.set_tags_many(
            c, tx_ids, tag_ids, replace=replace))

    def revert(self, tx_ids: Sequence[int], fields: Sequence[str]) -> bool:
        """«Restaurar original»: `concept`, `category` y/o `notes` (ver `engine.revert_to_original`)."""
        def action(conn: sqlite3.Connection) -> None:
            for tx_id in tx_ids:
                engine.revert_to_original(tx_id, fields, conn=conn)

        return self._write(tx_ids, action)

    # -------------------------------------------------------------- Qt
    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = _ROOT) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = _ROOT) -> int:
        return 0 if parent.isValid() else len(self._headers)

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int = Qt.DisplayRole) -> Any:
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self._headers[section]
        if (orientation == Qt.Horizontal and role == Qt.TextAlignmentRole
                and section in (COL_AMOUNT, COL_BALANCE)):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        base = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        col = index.column()
        if col in (COL_CATEGORY, COL_TAGS, COL_NOTES) or (
                col == COL_CONCEPT and not self.show_original):
            return base | Qt.ItemIsEditable
        return base

    def concept_modified(self, tx: Transaction) -> bool:
        return tx.display_concept != tx.original_concept

    def concept_origin_text(self, tx: Transaction) -> str:
        """Frase sobre quién cambió el concepto (vacía si es el original)."""
        if not self.concept_modified(tx):
            return ""
        if tx.concept_source == "rule":
            name = self.rule_names.get(tx.concept_rule_id) if tx.concept_rule_id else None
            if name:
                return self.tr("Cambiado por la regla «{}»").format(name)
            return self.tr("Cambiado por una regla")
        return self.tr("Cambiado manualmente")

    def line_category_name(self, category_id: int | None) -> str:
        cat = self.category_by_id.get(category_id) if category_id else None
        return category_label(cat, self.category_by_id) if cat else self.tr("Sin categoría")

    def split_line_text(self, line: SplitLine) -> str:
        """«Supermercado: 30,00 €» o, para el resto, «Resto (Sin categoría): 7,50 €»."""
        money = format_money(abs(line.amount_cents))
        name = self.line_category_name(line.category_id)
        if line.kind == REMAINDER:
            return self.tr("Resto ({}): {}").format(name, money)
        return self.tr("{}: {}").format(name, money)

    def split_lines_of(self, tx: Transaction) -> list[SplitLine]:
        return split_lines(tx.amount_cents, tx.category_id, tx.splits)

    def transfer_text(self, tx: Transaction) -> str:
        """Aviso de un movimiento vinculado (vacío si no lo está): «Transferencia con «cuenta» ·
        fecha · importe» y, en otra línea, el concepto del otro movimiento."""
        ref = tx.transfer
        if ref is None:
            return ""
        acc = self.accounts.get(ref.other_account_id)
        head = self.tr("Transferencia con «{}» · {} · {}").format(
            acc.name if acc else "", format_date(ref.other_op_date[:10]),
            format_money(ref.other_amount_cents))
        return f"{head}\n{ref.other_concept}"

    def _tooltip(self, tx: Transaction, col: int) -> str:
        if col == COL_ACCOUNT and tx.transfer is not None:
            return self.transfer_text(tx)
        if col == COL_CATEGORY and tx.splits:
            return "\n".join(self.split_line_text(ln) for ln in self.split_lines_of(tx))
        lines = [self.tr("Concepto original: {}").format(tx.original_concept)]
        origin = self.concept_origin_text(tx)
        if origin and col == COL_CONCEPT:
            lines.append(origin)
        if col == COL_CATEGORY and tx.category_source == "rule":
            name = self.rule_names.get(tx.category_rule_id) if tx.category_rule_id else None
            lines.append(self.tr("Categoría asignada por la regla «{}»").format(name)
                         if name else self.tr("Categoría asignada por una regla"))
        if col == COL_CATEGORY and tx.category_source == "ai":
            lines.append(self.tr("Categoría sugerida por la IA; pendiente de validar"))
        return "\n".join(lines)

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.DisplayRole) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        tx, col = self.rows[index.row()], index.column()
        if role == TX_ROLE:
            return tx
        if role == Qt.ToolTipRole:
            return self._tooltip(tx, col)
        if role == Qt.DisplayRole:
            return self._display(tx, col)
        if role == Qt.EditRole:
            return {COL_CONCEPT: tx.display_concept, COL_NOTES: tx.notes or "",
                    COL_CATEGORY: tx.category_id or NO_CATEGORY,
                    COL_TAGS: [t.id for t in tx.tags]}.get(col)
        if role == Qt.DecorationRole:
            if col == COL_ACCOUNT and tx.transfer is not None:
                return self._transfer_icon
            if col == COL_CATEGORY and tx.splits:
                return self._split_icon
            if col == COL_CATEGORY and tx.category_source == "ai":
                cat = self.category_by_id.get(tx.category_id) if tx.category_id else None
                return self._ai_icon(cat.color if cat else None)
            if col == COL_CATEGORY and tx.category_id in self.category_by_id:
                return color_dot_icon(self.category_by_id[tx.category_id].color)
            if col == COL_CONCEPT and not self.show_original and self.concept_modified(tx):
                return self._rule_icon if tx.concept_source == "rule" else self._manual_icon
        if role == Qt.TextAlignmentRole and col in (COL_AMOUNT, COL_BALANCE):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.ForegroundRole:
            if col == COL_AMOUNT and tx.amount_cents:
                return QColor(income_color() if tx.amount_cents > 0 else expense_color())
            if (col == COL_CATEGORY and not tx.splits
                    and tx.category_id not in self.category_by_id):
                return QColor(muted_color())
        return None

    def _display(self, tx: Transaction, col: int) -> str:
        if col == COL_DATE:
            return format_date(tx.op_date)
        if col == COL_ACCOUNT:
            acc = self.accounts.get(tx.account_id)
            return acc.name if acc else ""
        if col == COL_CONCEPT:
            return tx.original_concept if self.show_original else tx.display_concept
        if col == COL_CATEGORY:
            if tx.splits:
                return self.tr("Dividido (%n)", "", len(self.split_lines_of(tx)))
            return self.line_category_name(tx.category_id)
        if col == COL_TAGS:
            return ", ".join(t.name for t in tx.tags)
        if col == COL_AMOUNT:
            return format_money(tx.amount_cents)
        if col == COL_BALANCE:
            return "" if tx.balance_cents is None else format_money(tx.balance_cents)
        return tx.notes or ""

    def setData(self, index: QModelIndex | QPersistentModelIndex, value: Any,
                role: int = Qt.EditRole) -> bool:
        if role != Qt.EditRole or not index.isValid():
            return False
        tx, col = self.rows[index.row()], index.column()
        if col == COL_CONCEPT and not self.show_original:
            text = str(value or "").strip()
            if text == tx.display_concept:
                return False
            return self.set_concept(tx.id, text)
        if col == COL_NOTES:
            text = str(value or "").strip()
            return False if text == (tx.notes or "") else self.set_notes(tx.id, text)
        if col == COL_CATEGORY:
            cid = None if value in (None, NO_CATEGORY) else int(value)
            return False if cid == tx.category_id else self.set_category([tx.id], cid)
        if col == COL_TAGS:
            return self.set_tags([tx.id], list(value), replace=True)
        return False


# ----------------------------------------------------------------- delegados
class CategoryDelegate(QStyledItemDelegate):
    """Edita la categoría con un desplegable con el color de cada una. En un movimiento
    dividido no hay desplegable: avisa con `split_edit_requested` para abrir el diálogo."""

    split_edit_requested = Signal(QModelIndex)

    def __init__(self, model: TransactionsModel, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._model = model

    def createEditor(self, parent: QWidget, option: QStyleOptionViewItem,
                     index: QModelIndex | QPersistentModelIndex) -> QWidget | None:
        tx = index.data(TX_ROLE)
        if tx is not None and tx.splits:
            self.split_edit_requested.emit(QModelIndex(index))
            return None
        combo = QComboBox(parent)
        cats = [c for c in self._model.categories if not c.archived]
        current = index.data(Qt.EditRole)
        if current and current not in {c.id for c in cats} and current in self._model.category_by_id:
            cats.append(self._model.category_by_id[current])  # archivada pero en uso
        fill_category_combo(combo, cats, empty_text=self.tr("Sin categoría"),
                            current_id=current or None)
        combo.activated.connect(lambda _i: self._finish(combo))
        QTimer.singleShot(0, combo.showPopup)
        return combo

    def _finish(self, combo: QComboBox) -> None:
        self.commitData.emit(combo)
        self.closeEditor.emit(combo)

    def setEditorData(self, editor: QWidget, index: QModelIndex | QPersistentModelIndex) -> None:
        idx = editor.findData(index.data(Qt.EditRole) or NO_CATEGORY)  # type: ignore[attr-defined]
        editor.setCurrentIndex(max(idx, 0))  # type: ignore[attr-defined]

    def setModelData(self, editor: QWidget, model: Any, index: QModelIndex) -> None:
        model.setData(index, editor.currentData(), Qt.EditRole)  # type: ignore[attr-defined]


class TagsDelegate(QStyledItemDelegate):
    """Dibuja las etiquetas como «chips» de color."""

    PAD_X, GAP, MARGIN = 6, 4, 2

    def _chips(self, tx: Transaction, fm: QFontMetrics) -> list[tuple[str, str, int]]:
        return [(t.name, t.color, fm.horizontalAdvance(t.name) + 2 * self.PAD_X) for t in tx.tags]

    def sizeHint(self, option: QStyleOptionViewItem,
                 index: QModelIndex | QPersistentModelIndex):  # type: ignore[no-untyped-def]
        size = super().sizeHint(option, index)
        tx = index.data(TX_ROLE)
        if tx is not None:
            chips = self._chips(tx, option.fontMetrics)
            size.setWidth(sum(w + self.GAP for *_, w in chips) + 2 * self.MARGIN)
        return size

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex | QPersistentModelIndex) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        tx = index.data(TX_ROLE)
        if tx is None:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        fm = option.fontMetrics
        x, h = option.rect.left() + self.MARGIN, fm.height() + 4
        y = option.rect.top() + (option.rect.height() - h) // 2
        for name, color, width in self._chips(tx, fm):
            if x + width > option.rect.right():
                painter.setPen(option.palette.text().color())
                painter.drawText(QRect(x, y, option.rect.right() - x, h),
                                 Qt.AlignLeft | Qt.AlignVCenter, "…")
                break
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(QRect(x, y, width, h), 7, 7)
            painter.setPen(contrast_text_color(color))
            painter.drawText(QRect(x, y, width, h), Qt.AlignCenter, name)
            x += width + self.GAP
        painter.restore()


class TransactionsView(QTableView):
    """Tabla que avisa (en vez de abrir un editor en línea) al editar las etiquetas."""

    tags_edit_requested = Signal(QModelIndex)

    def edit(self, index: QModelIndex | QPersistentModelIndex, trigger: Any = None,
             event: QEvent | None = None) -> bool:
        """`edit(index)` (un argumento) es el slot público; con tres, el virtual de Qt."""
        if index.isValid() and index.column() == COL_TAGS and (
                trigger is None or trigger == QAbstractItemView.AllEditTriggers
                or bool(trigger & self.editTriggers())):
            self.tags_edit_requested.emit(QModelIndex(index))
            return False
        if trigger is None:
            return super().edit(index)
        return super().edit(index, trigger, event)  # type: ignore[arg-type]


# -------------------------------------------------------------------- página
class TransactionsPage(QWidget):
    def __init__(self, db_path: Path | str | None = None, *,
                 today: Callable[[], date] = date.today, page_size: int = PAGE_SIZE) -> None:
        super().__init__()
        self.title = self.tr("Movimientos")
        self._db_path = db_path
        self._today = today
        self._building = True

        heading = page_header(self.title, "list")

        self.model = TransactionsModel(db_path, self, page_size)
        self.model.reload_reference()
        theme_manager().theme_changed.connect(self._theme_changed)

        # --- filtros
        t = self._today()
        self.period_combo = QComboBox()
        for label, kind in ((self.tr("Todo"), PERIOD_ALL), (self.tr("Este mes"), PERIOD_THIS_MONTH),
                            (self.tr("Mes anterior"), PERIOD_LAST_MONTH),
                            (self.tr("Un mes…"), PERIOD_MONTH), (self.tr("Rango…"), PERIOD_RANGE)):
            self.period_combo.addItem(label, kind)
        self.month_combo = QComboBox()
        for m in range(1, 13):
            name = QLocale().monthName(m, QLocale.LongFormat)
            self.month_combo.addItem(name[:1].upper() + name[1:], m)
        self.month_combo.setCurrentIndex(t.month - 1)
        self.year_spin = QSpinBox()
        self.year_spin.setRange(1990, 2100)
        self.year_spin.setValue(t.year)
        self.from_edit = QDateEdit(QDate(t.year, t.month, 1))
        self.to_edit = QDateEdit(QDate(t.year, t.month, t.day))
        for e in (self.from_edit, self.to_edit):
            e.setCalendarPopup(True)
        self.account_combo = QComboBox()
        self.category_combo = QComboBox()
        self.tag_combo = QComboBox()
        self.kind_combo = QComboBox()
        for label, kind in ((self.tr("Ingresos y gastos"), None), (self.tr("Solo ingresos"), "income"),
                            (self.tr("Solo gastos"), "expense")):
            self.kind_combo.addItem(label, kind)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(self.tr("Buscar en el concepto o las notas…"))
        self.search_edit.setClearButtonEnabled(True)
        self.uncategorized_check = QCheckBox(self.tr("Solo sin categoría"))
        self.pending_review_check = QCheckBox(self.tr("Pendientes de revisar ({})").format(0))
        self.original_check = QCheckBox(self.tr("Mostrar concepto original"))
        self.ai_suggest_button = make_button(
            self.tr("Sugerir categorías con IA"), "wand-sparkles",
            tooltip=self.tr("Pide a la IA la categoría de los movimientos sin categoría "
                            "del filtro actual"))
        self.ai_suggest_button.setVisible(False)
        self.hide_transfers_check = QCheckBox(self.tr("Ocultar transferencias entre cuentas"))
        self.find_transfers_button = make_button(
            self.tr("Buscar transferencias…"), "arrow-left-right",
            tooltip=self.tr("Propone vincular los movimientos del mismo día e importe opuesto "
                            "entre cuentas distintas, dentro del periodo del filtro"))
        self.transfer_status_label = QLabel()
        self.transfer_status_label.setVisible(False)
        self.ai_status_label = QLabel()
        self.ai_status_label.setVisible(False)
        self._ai_runner = TaskRunner(self)
        self._fill_filter_combos()

        row1 = QHBoxLayout()
        for w in (QLabel(self.tr("Periodo:")), self.period_combo, self.month_combo,
                  self.year_spin, self.from_edit, self.to_edit, self.account_combo,
                  self.category_combo, self.tag_combo, self.kind_combo):
            row1.addWidget(w)
        row1.addStretch(1)
        row2 = QHBoxLayout()
        row2.addWidget(self.search_edit, 1)
        row2.addWidget(self.uncategorized_check)
        row2.addWidget(self.pending_review_check)
        row2.addWidget(self.original_check)
        row2.addWidget(self.ai_suggest_button)
        row2.addWidget(self.ai_status_label)
        row3 = QHBoxLayout()
        row3.addWidget(self.hide_transfers_check)
        row3.addWidget(self.find_transfers_button)
        row3.addWidget(self.transfer_status_label)
        row3.addStretch(1)

        # --- tabla
        self.table = TransactionsView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setStretchLastSection(True)
        self.category_delegate = CategoryDelegate(self.model, self.table)
        self.table.setItemDelegateForColumn(COL_CATEGORY, self.category_delegate)
        self.table.setItemDelegateForColumn(COL_TAGS, TagsDelegate(self.table))
        self._set_initial_widths()

        # --- barra inferior
        self.count_label = QLabel()
        self.income_label = QLabel()
        self.expense_label = QLabel()
        self.balance_label = QLabel()
        bottom = QHBoxLayout()
        bottom.addWidget(self.count_label)
        bottom.addStretch(1)
        for w in (self.income_label, self.expense_label, self.balance_label):
            w.setStyleSheet("font-weight: bold;")
            bottom.addWidget(w)
            bottom.addSpacing(16)

        layout = QVBoxLayout(self)
        layout.addWidget(heading)
        layout.addLayout(row1)
        layout.addLayout(row2)
        layout.addLayout(row3)
        layout.addWidget(self.table, 1)
        layout.addLayout(bottom)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self.reload)
        self._exact_category = False  # solo la categoría elegida, sin sus subcategorías
        self.category_combo.setToolTip(self.tr(
            "Al elegir una categoría principal también se muestran los movimientos de sus "
            "subcategorías."))
        self.category_combo.currentIndexChanged.connect(self._category_changed)
        for combo in (self.period_combo, self.month_combo, self.account_combo,
                      self.category_combo, self.tag_combo, self.kind_combo):
            combo.currentIndexChanged.connect(self._filters_changed)
        self.year_spin.valueChanged.connect(self._filters_changed)
        self.from_edit.dateChanged.connect(self._filters_changed)
        self.to_edit.dateChanged.connect(self._filters_changed)
        self.uncategorized_check.toggled.connect(self._filters_changed)
        self.pending_review_check.toggled.connect(self._filters_changed)
        self.hide_transfers_check.toggled.connect(self._filters_changed)
        self.find_transfers_button.clicked.connect(lambda: self.find_transfers())
        self.ai_suggest_button.clicked.connect(lambda: self.suggest_with_ai())
        self.search_edit.textChanged.connect(lambda _t: self._search_timer.start())
        self.original_check.toggled.connect(self.model.set_show_original)
        self.model.totals_changed.connect(self._update_totals)
        self.model.failed.connect(
            lambda text: messages.warn(self, self.tr("No se ha podido guardar el cambio"), text))
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.tags_edit_requested.connect(lambda idx: self.edit_tags([idx.row()]))
        self.category_delegate.split_edit_requested.connect(lambda idx: self.edit_split(idx.row()))
        self.table.verticalScrollBar().valueChanged.connect(self._maybe_fetch_more)

        self._building = False
        self._update_filter_visibility()
        self.reload()

    # ---------------------------------------------------------- filtros
    def _set_initial_widths(self) -> None:
        for col, w in ((COL_DATE, 90), (COL_ACCOUNT, 120), (COL_CONCEPT, 340), (COL_CATEGORY, 140),
                       (COL_TAGS, 160), (COL_AMOUNT, 100), (COL_BALANCE, 100)):
            self.table.setColumnWidth(col, w)

    def _fill_filter_combos(self) -> None:
        """(Re)crea los desplegables de cuenta, categoría y etiqueta conservando la elección."""
        prev = (self.account_combo.currentData(), self.category_combo.currentData(),
                self.tag_combo.currentData())
        self._building, was = True, getattr(self, "_building", False)
        self.account_combo.clear()
        self.account_combo.addItem(self.tr("Todas las cuentas"), None)
        for a in self.model.accounts.values():
            self.account_combo.addItem(a.name, a.id)
        fill_category_combo(self.category_combo, self.model.categories,
                            empty_text=self.tr("Todas las categorías"), current_id=prev[1])
        self.tag_combo.clear()
        self.tag_combo.addItem(self.tr("Todas las etiquetas"), None)
        for g in self.model.tags:
            self.tag_combo.addItem(color_dot_icon(g.color), g.name, g.id)
        for combo, value in ((self.account_combo, prev[0]), (self.tag_combo, prev[2])):
            combo.setCurrentIndex(max(combo.findData(value), 0))
        self._building = was

    def _category_changed(self, *_args: Any) -> None:
        if not self._building:
            self._exact_category = False  # una elección del usuario vuelve al filtro normal

    def _filters_changed(self, *_args: Any) -> None:
        if self._building:
            return
        self.category_combo.setEnabled(not self.uncategorized_check.isChecked())
        self._update_filter_visibility()
        self.reload()

    def _update_filter_visibility(self) -> None:
        kind = self.period_combo.currentData()
        for w in (self.month_combo, self.year_spin):
            w.setVisible(kind == PERIOD_MONTH)
        for w in (self.from_edit, self.to_edit):
            w.setVisible(kind == PERIOD_RANGE)

    def current_filter(self) -> TransactionFilter:
        d_from, d_to = period_range(
            self.period_combo.currentData(), self._today(),
            year=self.year_spin.value(), month=self.month_combo.currentData(),
            date_from=self.from_edit.date().toPython(), date_to=self.to_edit.date().toPython())
        cat = self.category_combo.currentData()
        return TransactionFilter(
            date_from=d_from, date_to=d_to, account_id=self.account_combo.currentData(),
            category_id=None if cat in (None, NO_CATEGORY) else cat,
            exact_category=self._exact_category and cat not in (None, NO_CATEGORY),
            uncategorized=self.uncategorized_check.isChecked(),
            pending_review=self.pending_review_check.isChecked(),
            tag_id=self.tag_combo.currentData(), text=self.search_edit.text().strip() or None,
            kind=self.kind_combo.currentData(),
            hide_transfers=self.hide_transfers_check.isChecked())

    def reload(self) -> None:
        """Aplica los filtros actuales y vuelve a cargar la tabla."""
        self._search_timer.stop()
        self.model.set_filter(self.current_filter())
        self._update_ai_visibility()

    def show_filtered(self, *, category_id: int | None = None, tag_id: int | None = None,
                      uncategorized: bool = False, date_from: str | None = None,
                      date_to: str | None = None, account_id: int | None = None,
                      text: str | None = None, kind: str | None = None,
                      pending_review: bool = False, exact_category: bool = False) -> None:
        """Deja solo los filtros indicados; el resto se queda en «todo».

        `exact_category`: con una categoría principal, no incluye sus subcategorías.

        Sin fechas, todo el periodo; con `date_from` y/o `date_to` (ISO), el rango. `uncategorized`
        muestra solo los movimientos sin categoría; `pending_review`, solo los de categoría
        propuesta por la IA sin validar. `kind` es 'income' o 'expense'.
        """
        self.model.reload_reference()
        self._fill_filter_combos()
        self._building = True
        try:
            if date_from or date_to:
                self.period_combo.setCurrentIndex(self.period_combo.findData(PERIOD_RANGE))
                t = self._today()
                for edit, iso, fallback in ((self.from_edit, date_from, date(1990, 1, 1)),
                                            (self.to_edit, date_to, t)):
                    d = date.fromisoformat(iso) if iso else fallback
                    edit.setDate(QDate(d.year, d.month, d.day))
            else:
                self.period_combo.setCurrentIndex(self.period_combo.findData(PERIOD_ALL))
            self.account_combo.setCurrentIndex(max(self.account_combo.findData(account_id), 0))
            self.kind_combo.setCurrentIndex(max(self.kind_combo.findData(kind), 0))
            self.uncategorized_check.setChecked(uncategorized)
            self.pending_review_check.setChecked(pending_review)
            self.hide_transfers_check.setChecked(False)
            self.search_edit.setText(text or "")
            self.category_combo.setCurrentIndex(
                max(self.category_combo.findData(category_id if category_id is not None
                                                 else NO_CATEGORY), 0))
            self.tag_combo.setCurrentIndex(max(self.tag_combo.findData(tag_id), 0))
            self._exact_category = exact_category
        finally:
            self._building = False
        self._filters_changed()

    def showEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._building:
            self.model.reload_reference()  # otras páginas pueden haber cambiado datos
            self._fill_filter_combos()
            self.reload()

    def _theme_changed(self, *_args: object) -> None:
        self._update_totals()

    # --------------------------------------------------------- totales
    def _update_totals(self) -> None:
        tot = self.model.totals
        self.count_label.setText(self.tr("%n movimiento(s)", "", tot.count))
        self.pending_review_check.setText(
            self.tr("Pendientes de revisar ({})").format(self.model.pending_count))
        self.income_label.setText(self.tr("Ingresos: {}").format(format_money(tot.income_cents)))
        self.expense_label.setText(self.tr("Gastos: {}").format(format_money(tot.expense_cents)))
        self.balance_label.setText(self.tr("Balance: {}").format(format_money(tot.balance_cents)))
        for label, cents in ((self.income_label, tot.income_cents),
                             (self.expense_label, tot.expense_cents),
                             (self.balance_label, tot.balance_cents)):
            label.setStyleSheet(f"font-weight: bold; color: {amount_color(cents)};")

    def _maybe_fetch_more(self, value: int) -> None:
        bar = self.table.verticalScrollBar()
        slack = 3 * max(self.table.verticalHeader().defaultSectionSize(), 1)
        if value >= bar.maximum() - slack and self.model.canFetchMore():
            self.model.fetchMore()

    # --------------------------------------------------------- selección
    def selected_rows(self) -> list[int]:
        return sorted({i.row() for i in self.table.selectionModel().selectedRows()})

    def _selected_ids(self, rows: Sequence[int]) -> list[int]:
        return [self.model.transaction_at(r).id for r in rows]

    # ---------------------------------------------------- menú contextual
    def _show_context_menu(self, pos: QPoint) -> None:
        index = self.table.indexAt(pos)
        if index.isValid() and index.row() not in self.selected_rows():
            self.table.selectRow(index.row())
        menu = self.build_context_menu(self.selected_rows())
        if menu is not None:
            menu.exec(self.table.viewport().mapToGlobal(pos))

    def build_context_menu(self, rows: Sequence[int]) -> QMenu | None:
        if not rows:
            return None
        menu = QMenu(self)
        menu.setToolTipsVisible(True)  # los avisos de las acciones desactivadas
        many = len(rows) > 1
        restore = menu.addMenu(self.tr("Restaurar original"))
        for text, fields in ((self.tr("Concepto"), ["concept"]),
                             (self.tr("Categoría"), ["category"]),
                             (self.tr("Todo"), ["concept", "category", "notes"])):
            restore.addAction(text, lambda f=fields: self.restore_original(rows, f))
        menu.addSeparator()
        menu.addAction(self.tr("Asignar categoría a la selección…") if many
                       else self.tr("Asignar categoría…"), lambda: self.assign_category(rows))
        menu.addAction(self.tr("Asignar etiquetas a la selección…") if many
                       else self.tr("Asignar etiquetas…"), lambda: self.edit_tags(rows))
        txs = [self.model.transaction_at(r) for r in rows]
        if not many:
            tx = txs[0]
            split: QAction = menu.addAction(
                self.tr("Editar división…") if tx.splits else self.tr("Dividir…"),
                lambda: self.edit_split(rows[0]))
            split.setEnabled(bool(tx.splits) or tx.amount_cents != 0)
            if tx.splits:
                menu.addAction(self.tr("Quitar división"), lambda: self.remove_split(rows[0]))
            if tx.transfer is not None:
                split.setEnabled(False)
                split.setToolTip(self.tr("Desvincula la transferencia para poder dividirlo"))
            menu.addSeparator()
            self._add_transfer_actions(menu, rows[0], tx)
        menu.addSeparator()
        validate: QAction = menu.addAction(
            self.tr("Validar categorías de la selección") if many else self.tr("Validar categoría"),
            lambda: self.validate_ai_categories(rows))
        validate.setEnabled(any(t.category_source == "ai" for t in txs))
        suggest: QAction = menu.addAction(
            self.tr("Sugerir categoría con IA"), lambda: self.suggest_with_ai(rows))
        suggest.setEnabled(
            not self._ai_runner.busy and self._ai_available()
            and any(t.category_id is None and t.category_source == "none" for t in txs))
        menu.addSeparator()
        rule: QAction = menu.addAction(self.tr("Crear regla a partir de este movimiento…"),
                                       lambda: self.create_rule(rows[0]))
        raw: QAction = menu.addAction(self.tr("Ver fila original del banco"),
                                      lambda: self.show_raw_row(rows[0]))
        rule.setEnabled(not many)
        raw.setEnabled(not many)
        return menu

    def _add_transfer_actions(self, menu: QMenu, row: int, tx: Transaction) -> None:
        if tx.transfer is not None:
            menu.addAction(self.tr("Ir al movimiento vinculado"), lambda: self.goto_linked(row))
            menu.addAction(self.tr("Desvincular transferencia"), lambda: self.unlink_transfer(row))
            return
        link: QAction = menu.addAction(self.tr("Vincular con otro movimiento…"),
                                       lambda: self.link_transfer(row))
        if tx.splits:
            link.setEnabled(False)
            link.setToolTip(self.tr("Un movimiento dividido no se puede vincular: quita antes "
                                    "la división"))
        elif tx.amount_cents == 0:
            link.setEnabled(False)
            link.setToolTip(self.tr("Un movimiento de importe cero no puede ser una "
                                    "transferencia"))

    # --------------------------------------------------------- acciones
    def restore_original(self, rows: Sequence[int], fields: Sequence[str]) -> None:
        ids = self._selected_ids(rows)
        has_notes = any(self.model.transaction_at(r).notes for r in rows)
        if "notes" in fields and has_notes and not messages.confirm(
                self, self.tr("Restaurar original"),
                self.tr("Se restaurarán también el concepto y la categoría, y se borrarán "
                        "las notas. ¿Continuar?")):
            return
        self.model.revert(ids, fields)

    def assign_category(self, rows: Sequence[int]) -> None:
        dlg = CategoryDialog([c for c in self.model.categories if not c.archived], len(rows), self)
        if dlg.exec() != QDialog.Accepted:
            return
        divided = sum(1 for r in rows if self.model.transaction_at(r).splits)
        if divided and not messages.confirm(
                self, self.tr("Asignar categoría"),
                self.tr("%n movimiento(s) de la selección está(n) dividido(s): la categoría "
                        "solo se aplicará a su resto, no a sus partes. ¿Continuar?", "",
                        divided)):
            return
        self.model.set_category(self._selected_ids(rows), dlg.category_id())

    def edit_split(self, row: int) -> None:
        """Abre el diálogo de división del movimiento y guarda las partes al aceptar."""
        tx = self.model.transaction_at(row)
        dlg = SplitDialog(tx, self.model.categories, self)
        if dlg.exec() != QDialog.Accepted:
            return
        if dlg.remainder_category_changed():
            self.model.set_splits(tx.id, dlg.parts(), category_id=dlg.remainder_category_id())
        else:
            self.model.set_splits(tx.id, dlg.parts())

    def remove_split(self, row: int) -> None:
        self.model.set_splits(self.model.transaction_at(row).id, [])

    # ------------------------------------------------------- transferencias
    def _account_names(self) -> dict[int, str]:
        return {a.id: a.name for a in self.model.accounts.values()}

    def _set_transfer_status(self, text: str) -> None:
        self.transfer_status_label.setText(text)
        self.transfer_status_label.setVisible(bool(text))
        messages.set_message_style(self.transfer_status_label, "success" if text else "")

    def _transfers_linked(self, n: int) -> None:
        self._set_transfer_status(self.tr("Se ha(n) vinculado %n transferencia(s)", "", n))

    def link_transfer(self, row: int) -> None:
        """Elige en un diálogo el otro lado de la transferencia del movimiento y los vincula."""
        tx = self.model.transaction_at(row)
        dlg = TransferLinkDialog(tx, self._db_path, self, accounts=self._account_names())
        if dlg.exec() != QDialog.Accepted:
            return
        other_id = dlg.selected_transaction_id()
        if other_id is not None and self.model.link_transfer(tx.id, other_id):
            self._transfers_linked(1)

    def unlink_transfer(self, row: int) -> None:
        if self.model.unlink_transfer(self.model.transaction_at(row).id):
            self._set_transfer_status(self.tr("Transferencia desvinculada"))

    def goto_linked(self, row: int) -> None:
        """Selecciona el otro lado de la transferencia; si no está cargado en la tabla, muestra
        solo los movimientos de su día y su cuenta."""
        ref = self.model.transaction_at(row).transfer
        if ref is None:
            return
        target = self.model.row_of(ref.other_id)
        if target is None:
            day = ref.other_op_date[:10]
            self.show_filtered(date_from=day, date_to=day, account_id=ref.other_account_id)
            target = self.model.row_of(ref.other_id)
            while target is None and self.model.canFetchMore():
                self.model.fetchMore()
                target = self.model.row_of(ref.other_id)
        if target is None:
            return
        self.table.selectRow(target)
        self.table.scrollTo(self.model.index(target, COL_DATE), QAbstractItemView.PositionAtCenter)

    def find_transfers(self) -> None:
        """Propone las parejas del periodo del filtro actual y vincula las que se marquen."""
        f = self.current_filter()
        dlg = TransferSuggestionsDialog(
            self.model.transfer_suggestions(f.date_from, f.date_to), self,
            accounts=self._account_names())
        if dlg.exec() != QDialog.Accepted:
            return
        pairs = dlg.selected_pairs()
        if pairs and self.model.link_transfers(pairs):
            self._transfers_linked(len(pairs))

    # ------------------------------------------------------------------- IA
    def _ai_available(self) -> bool:
        with open_db(self._db_path) as conn:
            return ai_config.make_provider(conn) is not None

    def _update_ai_visibility(self) -> None:
        """El botón «Sugerir categorías con IA» solo se ve con la IA activada en Ajustes."""
        with open_db(self._db_path) as conn:
            enabled = ai_config.is_enabled(conn)
        self.ai_suggest_button.setVisible(enabled)

    def _set_ai_status(self, text: str, kind: str = "") -> None:
        self.ai_status_label.setText(text)
        self.ai_status_label.setVisible(bool(text))
        messages.set_message_style(self.ai_status_label, kind)

    def validate_ai_categories(self, rows: Sequence[int]) -> None:
        """Da por buenas las categorías de la IA de las filas indicadas (las demás no cambian)."""
        ids = [t.id for t in (self.model.transaction_at(r) for r in rows)
               if t.category_source == "ai"]
        if ids:
            self.model.accept_ai(ids)

    def suggest_with_ai(self, rows: Sequence[int] | None = None) -> None:
        """Pide a la IA la categoría de los movimientos sin categoría: los de `rows` o, sin ellas,
        todos los del filtro actual. Se ejecuta en segundo plano."""
        if self._ai_runner.busy:
            return
        with open_db(self._db_path) as conn:
            provider = ai_config.make_provider(conn)
        if provider is None:
            self._set_ai_status(self.tr("La IA no está configurada: falta activarla o el token."),
                                "error")
            return
        ids = self.model.uncategorized_ids(
            None if rows is None else self._selected_ids(rows))
        if not ids:
            self._set_ai_status(self.tr("No hay movimientos sin categoría que consultar."))
            return
        self.ai_suggest_button.setEnabled(False)
        self._set_ai_status(self.tr("Consultando a la IA…"))
        db_path = self._db_path

        def job() -> categorize.SuggestResult:
            with open_db(db_path) as conn:  # la conexión se abre en el hilo de trabajo
                return categorize.suggest_categories(conn, tx_ids=ids, provider=provider)

        self._ai_runner.run(job, self._ai_done, self._ai_failed, background=True)

    def _ai_done(self, result: categorize.SuggestResult) -> None:
        self.ai_suggest_button.setEnabled(True)
        if result.error:
            self._set_ai_status(result.error, "error")
        else:
            self._set_ai_status(
                self.tr("La IA ha propuesto la categoría de %n movimiento(s)", "", result.assigned),
                "success")
        self.reload()

    def _ai_failed(self, exc: Exception) -> None:
        self.ai_suggest_button.setEnabled(True)
        self._set_ai_status(str(exc) or repr(exc), "error")

    def edit_tags(self, rows: Sequence[int]) -> None:
        """Diálogo de selección múltiple. Una fila: edita sus etiquetas; varias: añade o sustituye."""
        if not rows:
            return
        bulk = len(rows) > 1
        current = [] if bulk else [t.id for t in self.model.transaction_at(rows[0]).tags]
        dlg = TagsDialog(self.model.tags, current, len(rows), self, bulk=bulk)
        if dlg.exec() == QDialog.Accepted:
            self.model.set_tags(self._selected_ids(rows), dlg.selected_ids(),
                                replace=(not bulk) or dlg.replace())

    def create_rule(self, row: int) -> None:
        """Abre el diálogo de regla con la propuesta de `suggest_rule_from_transaction`."""
        tx = self.model.transaction_at(row)
        dlg = RuleDialog(tx, self._db_path, self)
        if dlg.exec() == QDialog.Accepted:
            self.model.reload_reference()  # hay una regla nueva (sus nombres salen en los tooltips)
            self.model.refresh_rows([t.id for t in self.model.rows])

    def show_raw_row(self, row: int) -> None:
        RawRowDialog(self.model.transaction_at(row), self).exec()
