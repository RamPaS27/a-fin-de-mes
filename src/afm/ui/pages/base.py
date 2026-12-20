from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from afm.ui.widgets.buttons import page_header


class PlaceholderPage(QWidget):
    """Página provisional: título y aviso de que está pendiente."""

    def __init__(self, title: str) -> None:
        super().__init__()
        self.title = title
        layout = QVBoxLayout(self)
        heading = page_header(title, "list")
        note = QLabel(self.tr("Próximamente."))
        layout.addWidget(heading)
        layout.addWidget(note)
        layout.addStretch(1)
        layout.setAlignment(heading, Qt.AlignTop)
