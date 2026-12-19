"""Utilidades compartidas por los tests de interfaz."""
from __future__ import annotations

from datetime import date

from openpyxl import Workbook
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWizard

from afm.ui.import_wizard import PAGE_CONFIRM, PAGE_MAPPING, PAGE_PREVIEW, PAGE_SHEET

MOVEMENTS = [
    (date(2024, 10, 1), "Nómina octubre", 1850.00, 2850.00),
    (date(2024, 10, 2), "Recibo luz Iberdrola", -64.30, 2785.70),
    (date(2024, 10, 3), "Compra Mercadona", -42.15, 2743.55),
    (date(2024, 10, 4), "Cajero", -60.00, 2683.55),
]


def make_xlsx(path, movements=MOVEMENTS, *, sheet="Movimientos", extra_sheet=None,
              title="Extracto de ejemplo"):
    """Libro sintético: título, cabecera y movimientos (con saldo)."""
    wb = Workbook()
    ws = wb.active
    if extra_sheet:
        ws.title = extra_sheet
        ws.append(["Resumen", "sin movimientos"])
        ws = wb.create_sheet(sheet)
    else:
        ws.title = sheet
    ws.append([title])
    ws.append([])
    ws.append(["Fecha", "Concepto", "Importe", "Saldo"])
    for d, concept, amount, balance in movements:
        ws.append([d, concept, amount, balance])
    wb.save(path)
    return path


def click(qtbot, wizard, which):
    button = wizard.button(which)
    qtbot.waitUntil(button.isEnabled, timeout=5000)
    qtbot.mouseClick(button, Qt.LeftButton)


def next_page(qtbot, wizard, expected_id):
    click(qtbot, wizard, QWizard.NextButton)
    qtbot.waitUntil(lambda: wizard.currentId() == expected_id, timeout=5000)


def load_file(qtbot, wizard, path):
    wizard.file_page.set_file(str(path))
    qtbot.waitUntil(wizard.file_page.isComplete, timeout=5000)


def to_mapping(qtbot, wizard, path, *, sheets=False):
    load_file(qtbot, wizard, path)
    if sheets:
        next_page(qtbot, wizard, PAGE_SHEET)
        qtbot.waitUntil(wizard.sheet_page.isComplete, timeout=5000)
    next_page(qtbot, wizard, PAGE_MAPPING)
    qtbot.waitUntil(wizard.mapping_page.isComplete, timeout=5000)


def to_confirm(qtbot, wizard):
    next_page(qtbot, wizard, PAGE_PREVIEW)
    qtbot.waitUntil(wizard.preview_page.isComplete, timeout=10000)
    next_page(qtbot, wizard, PAGE_CONFIRM)
