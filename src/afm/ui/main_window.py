from pathlib import Path

from PySide6.QtWidgets import QHBoxLayout, QListWidget, QMainWindow, QStackedWidget, QWidget

from afm.ui.pages.ajustes import AjustesPage
from afm.ui.pages.analisis import AnalisisPage
from afm.ui.pages.banks import BanksPage
from afm.ui.pages.categorias import CategoriasPage
from afm.ui.pages.importer import ImporterPage
from afm.ui.pages.reglas import ReglasPage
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
            (self.tr("Reglas"), ReglasPage),
            (self.tr("Categorías y etiquetas"), CategoriasPage),
            (self.tr("Análisis"), AnalisisPage),
            (self.tr("Bancos"), lambda: BanksPage(db_path)),
            (self.tr("Ajustes"), AjustesPage),
        ]
        for title, factory in pages:
            self.sidebar.addItem(title)
            self.stack.addWidget(factory())

        self.sidebar.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.sidebar.setCurrentRow(0)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.sidebar)
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(central)
