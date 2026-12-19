import sys

from PySide6.QtWidgets import QApplication

from afm.i18n import get_language, setup_translations
from afm.ui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("afm")
    setup_translations(app, get_language())
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
