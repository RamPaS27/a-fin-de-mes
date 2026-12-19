from pathlib import Path
from typing import Any

from PySide6.QtWidgets import QHBoxLayout, QListWidget, QMainWindow, QStackedWidget, QWidget

from afm.ui.pages.ajustes import AjustesPage
from afm.ui.pages.analysis import AnalysisPage
from afm.ui.pages.banks import BanksPage
from afm.ui.pages.categories import CategoriasPage
from afm.ui.pages.importer import ImporterPage
from afm.ui.pages.rules import RulesPage
from afm.ui.pages.transactions import TransactionsPage


class MainWindow(QMainWindow):
    def __init__(self, db_path: Path | str | None = None) -> None:
        """`db_path=None` usa la BD de la aplicación."""
        super().__init__()
        self.setWindowTitle(self.tr("A fin de mes"))
        self.resize(1100, 700)

        self.sidebar = QListWidget()
        self.sidebar.setFixedWidth(200)
        self.stack = QStackedWidget()

        pages = [
            (self.tr("Movimientos"), lambda: TransactionsPage(db_path)),
            (self.tr("Importar"), lambda: ImporterPage(db_path)),
            (self.tr("Reglas"), lambda: RulesPage(db_path)),
            (self.tr("Categorías y etiquetas"), lambda: CategoriasPage(db_path)),
            (self.tr("Análisis"), lambda: AnalysisPage(db_path)),
            (self.tr("Bancos"), lambda: BanksPage(db_path)),
            (self.tr("Ajustes"), lambda: AjustesPage(db_path)),
        ]
        self._factories = [factory for _title, factory in pages]
        for title, factory in pages:
            self.sidebar.addItem(title)
            self.stack.addWidget(factory())

        self._connect_pages()
        self.stack.widget(6).database_replaced.connect(self.reload_pages)

        self.sidebar.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.sidebar.setCurrentRow(0)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.sidebar)
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(central)

    def _connect_pages(self) -> None:
        self.transactions_page = self.stack.widget(0)
        categories_page = self.stack.widget(3)
        categories_page.view_category_requested.connect(
            lambda cid: self.show_transactions(category_id=cid))
        categories_page.view_tag_requested.connect(
            lambda tid: self.show_transactions(tag_id=tid))
        self.stack.widget(4).view_transactions_requested.connect(
            lambda request: self.show_transactions(**request.as_kwargs()))

    def reload_pages(self) -> None:
        """Recrea todas las páginas (salvo Ajustes) tras reemplazar la base de datos."""
        current = self.stack.currentIndex()
        for i, factory in enumerate(self._factories[:-1]):
            old = self.stack.widget(i)
            self.stack.removeWidget(old)
            old.deleteLater()
            self.stack.insertWidget(i, factory())
        self.stack.setCurrentIndex(current)
        self._connect_pages()

    def show_transactions(self, *, category_id: int | None = None, tag_id: int | None = None,
                          **filters: Any) -> None:
        """Abre la página Movimientos filtrada (categoría, etiqueta, periodo, cuenta, texto…).

        `filters` son los demás argumentos de `TransactionsPage.show_filtered`.
        """
        self.transactions_page.show_filtered(category_id=category_id, tag_id=tag_id, **filters)
        self.sidebar.setCurrentRow(0)
