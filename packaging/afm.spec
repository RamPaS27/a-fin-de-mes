# -*- mode: python ; coding: utf-8 -*-
# PyInstaller (onedir, sin consola). Ejecutar desde la raíz:  pyinstaller packaging/afm.spec
# PyInstaller NO compila de forma cruzada: el .exe de Windows se genera en Windows.
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent

# Módulos de Qt que la aplicación no usa (reducen mucho el tamaño).
# NO excluir QtCharts, QtOpenGL ni QtOpenGLWidgets (los usa la página «Análisis») ni QtSvg (iconos SVG).
EXCLUDES = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel", "PySide6.QtWebSockets", "PySide6.QtWebView",
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtQuickControls2",
    "PySide6.QtQuick3D", "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic", "PySide6.Qt3DAnimation", "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtSpatialAudio",
    "PySide6.QtDataVisualization", "PySide6.QtGraphs", "PySide6.QtPdf", "PySide6.QtPdfWidgets",
    "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtPositioning", "PySide6.QtLocation",
    "PySide6.QtSensors", "PySide6.QtSerialPort", "PySide6.QtSerialBus", "PySide6.QtRemoteObjects",
    "PySide6.QtScxml", "PySide6.QtStateMachine", "PySide6.QtTest", "PySide6.QtDesigner",
    "PySide6.QtHelp", "PySide6.QtSvgWidgets", "PySide6.QtTextToSpeech",
    "PySide6.QtNetworkAuth", "PySide6.QtHttpServer", "PySide6.QtSql", "PySide6.QtUiTools",
    "PySide6.QtConcurrent", "PySide6.QtDBus", "PySide6.QtNetwork",
    "tkinter", "unittest", "pytest",
]

datas = [(str(ROOT / "resources"), "resources")]
locales = sorted((ROOT / "locales").glob("*.qm"))
datas += [(str(f), "locales") for f in locales]
if not locales:
    print("AVISO: no hay locales/*.qm; compila las traducciones con pyside6-lrelease")

icon = ROOT / "resources" / "afm.ico"

a = Analysis(
    [str(ROOT / "src" / "afm" / "__main__.py")],
    pathex=[str(ROOT / "src")],
    datas=datas,
    hiddenimports=["PySide6.QtCharts", "PySide6.QtOpenGLWidgets", "PySide6.QtSvg", "xlrd", "openpyxl"],
    excludes=EXCLUDES,
    noarchive=False,
)
# Bibliotecas/plugins que PyInstaller arrastra por los plugins de Qt aunque no se usen.
_UNUSED = ("qt6quick", "qt6qml", "qt6pdf", "qt6virtualkeyboard", "qtvirtualkeyboard",
           "qpdf", "qt63d", "qt6webengine", "qt6multimedia", "qt6designer")
a.binaries = [b for b in a.binaries if not any(u in b[0].lower().replace("/", "") for u in _UNUSED)]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AFinDeMes",
    console=False,  # sin consola
    icon=str(icon) if sys.platform == "win32" else None,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="AFinDeMes")
