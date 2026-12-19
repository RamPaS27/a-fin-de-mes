import logging
import sqlite3
import sys

from PySide6.QtWidgets import QApplication

from afm.db.backup import create_backup
from afm.db.connection import connect
from afm.i18n import get_language, setup_translations
from afm.ui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("afm")
    try:
        create_backup()
    except (OSError, sqlite3.Error):  # una copia fallida no debe impedir arrancar
        logging.getLogger(__name__).exception("No se pudo crear la copia de seguridad")
    conn = connect()
    setup_translations(app, get_language(conn))
    win = MainWindow()
    win.show()
    try:
        return app.exec()
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
