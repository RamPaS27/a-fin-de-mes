from afm.ui.main_window import MainWindow

EXPECTED = ["Movimientos", "Importar", "Reglas", "Categorías y etiquetas",
            "Análisis", "Bancos", "Ajustes"]


def test_navigate_pages(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    assert win.sidebar.count() == win.stack.count() == len(EXPECTED)
    for i, name in enumerate(EXPECTED):
        win.sidebar.setCurrentRow(i)
        assert win.sidebar.item(i).text() == name
        assert win.stack.currentIndex() == i
        assert win.stack.currentWidget().title == name
