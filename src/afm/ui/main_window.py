from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from afm.db import paths, services
from afm.ui.dbaccess import open_db
from afm.ui.icons import icon
from afm.ui.pages.ajustes import AjustesPage
from afm.ui.pages.analysis import AnalysisPage
from afm.ui.pages.banks import BanksPage
from afm.ui.pages.categories import CategoriasPage
from afm.ui.pages.fixed import FixedPage
from afm.ui.pages.importer import ImporterPage
from afm.ui.pages.rules import RulesPage
from afm.ui.pages.transactions import TransactionsPage
from afm.ui.theme import SETTING_KEY, apply_theme, current_theme, theme_display_name, theme_manager

SIDEBAR_WIDTH = 220
SIDEBAR_ICON_SIZE = 24
SIDEBAR_ITEM_HEIGHT = 44


class MainWindow(QMainWindow):
    def __init__(self, db_path: Path | str | None = None) -> None:
        """`db_path=None` usa la BD de la aplicación."""
        super().__init__()
        self.setWindowTitle(self.tr("A fin de mes"))
        self.resize(1100, 700)

        self._db_path = db_path
        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setIconSize(QSize(SIDEBAR_ICON_SIZE, SIDEBAR_ICON_SIZE))
        self.sidebar.setFrameShape(QListWidget.NoFrame)
        self.stack = QStackedWidget()

        # (título, icono, atributo con la página, fábrica); Ajustes va siempre la última
        pages = [
            (self.tr("Movimientos"), "list", "transactions_page",
             lambda: TransactionsPage(db_path)),
            (self.tr("Importar"), "file-down", "importer_page", lambda: ImporterPage(db_path)),
            (self.tr("Reglas"), "wand-sparkles", "rules_page", lambda: RulesPage(db_path)),
            (self.tr("Categorías y etiquetas"), "tags", "categories_page",
             lambda: CategoriasPage(db_path)),
            (self.tr("Análisis"), "chart-pie", "analysis_page", lambda: AnalysisPage(db_path)),
            (self.tr("Gastos fijos"), "calendar-clock", "fixed_page",
             lambda: FixedPage(db_path)),
            (self.tr("Bancos"), "landmark", "banks_page", lambda: BanksPage(db_path)),
            (self.tr("Ajustes"), "settings", "settings_page", lambda: AjustesPage(db_path)),
        ]
        self._factories = [factory for _title, _icon, _attr, factory in pages]
        self._page_attrs = [attr for _title, _icon, attr, _factory in pages]
        for title, icon_name, attr, factory in pages:
            item = QListWidgetItem(icon(icon_name), title)
            item.setSizeHint(QSize(0, SIDEBAR_ITEM_HEIGHT + 4))
            self.sidebar.addItem(item)
            page = factory()
            setattr(self, attr, page)
            self.stack.addWidget(page)

        self._connect_pages()
        self.settings_page.database_replaced.connect(self.reload_pages)

        self.sidebar.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.sidebar.setCurrentRow(0)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_side_panel())
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(central)

    def _build_side_panel(self) -> QWidget:
        """Columna izquierda: logo y nombre, lista de páginas y botón de tema."""
        panel = QFrame()
        panel.setObjectName("side_panel")
        panel.setFixedWidth(SIDEBAR_WIDTH)
        col = QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        brand = QWidget()
        row = QHBoxLayout(brand)
        row.setContentsMargins(14, 14, 14, 8)
        logo = QLabel()
        pixmap = QPixmap(str(paths.resource_dir() / "resources" / "afm.png"))
        if not pixmap.isNull():
            logo.setPixmap(pixmap.scaled(40, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        name = QLabel(self.tr("A fin de mes"))
        font = name.font()
        font.setPointSize(font.pointSize() + 2)
        font.setBold(True)
        name.setFont(font)
        row.addWidget(logo)
        row.addWidget(name, 1)

        self.theme_button = QPushButton()
        self.theme_button.setIconSize(QSize(SIDEBAR_ICON_SIZE, SIDEBAR_ICON_SIZE))
        self.theme_button.setCursor(Qt.PointingHandCursor)
        self.theme_button.clicked.connect(self.toggle_theme)
        self._update_theme_button()
        theme_manager().theme_changed.connect(self._on_theme_changed)

        footer = QWidget()
        frow = QHBoxLayout(footer)
        frow.setContentsMargins(10, 8, 10, 12)
        frow.addWidget(self.theme_button)

        col.addWidget(brand)
        col.addWidget(self.sidebar, 1)
        col.addWidget(footer)
        return panel

    def _on_theme_changed(self, _theme: object) -> None:
        self._update_theme_button()

    def _update_theme_button(self) -> None:
        """Muestra la acción que ofrece: pasar a Oscuro (luna) o a Claro (sol)."""
        dark = current_theme().dark
        target = "light" if dark else "dark"
        self.theme_button.setIcon(icon("sun" if dark else "moon"))
        self.theme_button.setText(theme_display_name(target))
        self.theme_button.setToolTip(self.tr("Cambiar a tema {}").format(
            theme_display_name(target).lower()))

    def toggle_theme(self) -> None:
        """Alterna entre Claro y Oscuro, lo guarda y sincroniza el combo de Ajustes."""
        key = "light" if current_theme().dark else "dark"
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, key)
        with open_db(self._db_path) as conn:
            services.set_setting(conn, SETTING_KEY, key)
        self.settings_page.set_theme_key(key)
        self._update_theme_button()

    def _connect_pages(self) -> None:
        self.categories_page.view_category_requested.connect(
            lambda cid: self.show_transactions(category_id=cid))
        self.categories_page.view_tag_requested.connect(
            lambda tid: self.show_transactions(tag_id=tid))
        self.importer_page.review_requested.connect(
            lambda: self.show_transactions(pending_review=True))
        self.analysis_page.view_transactions_requested.connect(
            lambda request: self.show_transactions(**request.as_kwargs()))

    def reload_pages(self) -> None:
        """Recrea todas las páginas (salvo Ajustes) tras reemplazar la base de datos."""
        current = self.stack.currentIndex()
        for i, factory in enumerate(self._factories[:-1]):
            old = self.stack.widget(i)
            self.stack.removeWidget(old)
            old.deleteLater()
            page = factory()
            setattr(self, self._page_attrs[i], page)
            self.stack.insertWidget(i, page)
        self.stack.setCurrentIndex(current)
        self._connect_pages()

    def show_transactions(self, *, category_id: int | None = None, tag_id: int | None = None,
                          **filters: Any) -> None:
        """Abre la página Movimientos filtrada (categoría, etiqueta, periodo, cuenta, texto…).

        `filters` son los demás argumentos de `TransactionsPage.show_filtered`.
        """
        self.transactions_page.show_filtered(category_id=category_id, tag_id=tag_id, **filters)
        self.sidebar.setCurrentRow(0)
