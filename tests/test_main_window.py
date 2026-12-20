from afm.ui.main_window import MainWindow

EXPECTED = ["Movimientos", "Importar", "Reglas", "Categorías y etiquetas",
            "Análisis", "Gastos fijos", "Bancos", "Ajustes"]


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


def test_sidebar_items_have_icons(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    assert win.sidebar.objectName() == "sidebar"
    for i in range(win.sidebar.count()):
        assert not win.sidebar.item(i).icon().isNull()


def test_theme_button_toggles_and_saves(qtbot):
    from PySide6.QtWidgets import QApplication

    from afm.db import services
    from afm.ui.dbaccess import open_db
    from afm.ui.theme import apply_theme, current_theme

    app = QApplication.instance()
    apply_theme(app, "light")
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        win.theme_button.click()
        assert current_theme().key == "dark"
        with open_db(None) as conn:
            assert services.get_setting(conn, "theme") == "dark"
        assert win.settings_page.theme_combo.currentData() == "dark"
        win.theme_button.click()
        assert current_theme().key == "light"
        with open_db(None) as conn:
            assert services.get_setting(conn, "theme") == "light"
        assert win.settings_page.theme_combo.currentData() == "light"
    finally:
        apply_theme(app, "light")


def test_all_labeled_buttons_have_icons(qtbot):
    from PySide6.QtWidgets import QPushButton

    win = MainWindow()
    qtbot.addWidget(win)
    for i in range(win.stack.count()):
        page = win.stack.widget(i)
        for button in page.findChildren(QPushButton):
            if button.text():
                assert not button.icon().isNull(), (page.title, button.text())


def test_review_button_opens_pending_transactions(qtbot, monkeypatch):
    window = MainWindow()
    qtbot.addWidget(window)
    calls = []
    monkeypatch.setattr(window.transactions_page, "show_filtered",
                        lambda **kw: calls.append(kw))
    window.importer_page.review_requested.emit()
    assert calls and calls[0]["pending_review"] is True
    assert window.sidebar.currentRow() == 0
