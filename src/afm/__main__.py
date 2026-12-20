import ctypes
import logging
import logging.handlers
import os
import sqlite3
import sys
import threading
import traceback
from pathlib import Path
from types import TracebackType

from afm.db import paths

log = logging.getLogger("afm")

LOG_MAX_BYTES = 1_000_000
LOG_BACKUPS = 3


def setup_logging() -> Path | None:
    """Log rotativo en el directorio de datos. Devuelve su ruta (None si no se pudo crear)."""
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    path: Path | None = paths.log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8")
    except OSError:
        path = None
        handler = logging.StreamHandler()
    handler.setFormatter(fmt)
    root.addHandler(handler)
    return path


def wine_version() -> str | None:
    """Versión de Wine si se ejecuta bajo Wine; None en cualquier otro caso."""
    if sys.platform != "win32":
        return None
    try:
        func = ctypes.WinDLL("ntdll").wine_get_version  # solo existe en Wine
        func.restype = ctypes.c_char_p
        raw = func()
    except (AttributeError, OSError):
        return None
    return raw.decode("ascii", "replace") if raw else "desconocida"


def configure_for_wine() -> None:
    """Dibujado por software: PySide6 6.4 se cuelga en Wine con OpenGL/ANGLE. Antes de QApplication."""
    os.environ.setdefault("QT_OPENGL", "software")
    os.environ.setdefault("QT_QUICK_BACKEND", "software")
    from PySide6.QtCore import QCoreApplication, Qt
    from PySide6.QtWidgets import QApplication

    QCoreApplication.setAttribute(Qt.AA_UseSoftwareOpenGL)
    QApplication.setStyle("Fusion")


_handling = False


def install_excepthook(log_file: Path | None) -> None:
    """Registra las excepciones no capturadas y muestra un diálogo con la ruta del log."""

    def show_dialog(text: str) -> None:
        from PySide6.QtWidgets import QApplication, QMessageBox

        if QApplication.instance() is None:
            return
        from afm.i18n import tr

        where = str(log_file) if log_file else tr("Errores", "(no hay archivo de registro)")
        box = QMessageBox(QMessageBox.Critical, tr("Errores", "Error inesperado"),
                          tr("Errores", "Ha ocurrido un error inesperado.\n\n{}\n\n"
                             "Detalles en el registro:\n{}").format(text, where))
        box.exec()

    def hook(etype: type[BaseException], value: BaseException,
             tb: TracebackType | None) -> None:
        global _handling
        if issubclass(etype, KeyboardInterrupt):
            sys.__excepthook__(etype, value, tb)
            return
        log.critical("Excepción no capturada", exc_info=(etype, value, tb))
        if _handling:  # un fallo dentro del propio diálogo no debe encadenarse
            return
        _handling = True
        try:
            show_dialog("".join(traceback.format_exception_only(etype, value)).strip())
        except Exception:
            log.exception("No se pudo mostrar el diálogo de error")
        finally:
            _handling = False

    sys.excepthook = hook
    threading.excepthook = lambda a: hook(a.exc_type, a.exc_value, a.exc_traceback)


def main() -> int:
    log_file = setup_logging()
    install_excepthook(log_file)
    wine = wine_version()
    if wine is not None:
        configure_for_wine()
        log.info("Wine detectado (versión %s): dibujado por software y estilo Fusion", wine)

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from afm.db.backup import create_backup
    from afm.db.connection import connect
    from afm.i18n import get_language, setup_translations
    from afm.ui.main_window import MainWindow
    from afm.ui.theme import apply_theme, saved_theme_key

    app = QApplication(sys.argv)
    app.setApplicationName("afm")
    icon = paths.resource_dir() / "resources" / "afm.png"
    if icon.is_file():
        app.setWindowIcon(QIcon(str(icon)))
    log.info("Arranque: Python %s, datos en %s", sys.version.split()[0], paths.data_dir())
    try:
        create_backup()
    except (OSError, sqlite3.Error):  # una copia fallida no debe impedir arrancar
        log.exception("No se pudo crear la copia de seguridad")
    conn = connect()
    setup_translations(app, get_language(conn))
    apply_theme(app, saved_theme_key(conn))  # ya fija Fusion (sin repetirlo si Wine lo hizo)
    win = MainWindow()
    win.show()
    if os.environ.get("AFM_SMOKE_TEST"):  # comprobación de arranque (empaquetado/CI): cierra solo
        from PySide6.QtCore import QTimer
        QTimer.singleShot(1500, app.quit)
    try:
        return app.exec()
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
