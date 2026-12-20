"""Sistema de temas: paletas, contraste, aplicación a la app y selector de Ajustes."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

from afm.db import services
from afm.db.connection import connect
from afm.ui import theme as theme_mod
from afm.ui.pages.ajustes import AjustesPage
from afm.ui.theme import (
    THEME_KEYS,
    THEMES,
    Theme,
    apply_theme,
    build_palette,
    build_stylesheet,
    contrast_ratio,
    current_theme,
    resolve_theme,
    theme_display_name,
    theme_manager,
)

ALL_ROLES = [r for r in QPalette.ColorRole.__members__.values() if r != QPalette.NColorRoles]


@pytest.fixture
def app(qapp):
    """La app real, con su paleta, estilo y hoja de estilo restaurados al terminar."""
    qapp.setStyleSheet("")
    style = qapp.style().objectName()
    palette = QPalette(qapp.palette())
    sheet = qapp.styleSheet()
    manager = theme_manager()
    saved = (manager._key, manager._theme)
    yield qapp
    qapp.setStyleSheet(sheet)
    if style:
        qapp.setStyle(style)
    qapp.setPalette(palette)
    manager._key, manager._theme = saved


def test_theme_keys_and_names():
    assert THEME_KEYS == ("system", "light", "dark", "sepia", "midnight", "forest", "high_contrast")
    names = [theme_display_name(k) for k in THEME_KEYS]
    assert names == ["Sistema", "Claro", "Oscuro", "Sepia", "Medianoche", "Bosque", "Alto contraste"]
    assert theme_display_name("desconocido") == "desconocido"


@pytest.mark.parametrize("key", list(THEMES))
def test_every_theme_has_valid_colors_and_palette(key):
    theme = THEMES[key]
    assert theme.key == key
    for name in theme_mod.theme_field_names():
        assert QColor(getattr(theme, name)).isValid(), name
    palette = build_palette(theme)
    for group in (QPalette.Active, QPalette.Inactive, QPalette.Disabled):
        for role in ALL_ROLES:
            assert palette.color(group, role).isValid()
    assert palette.color(QPalette.Window) == QColor(theme.window)
    assert palette.color(QPalette.Base) == QColor(theme.base)
    assert palette.color(QPalette.Link) == QColor(theme.accent)
    assert palette.color(QPalette.Disabled, QPalette.WindowText) != QColor(theme.text)
    assert palette.color(QPalette.PlaceholderText).isValid()
    assert palette.color(QPalette.ToolTipBase).isValid()


@pytest.mark.parametrize("key", list(THEMES))
def test_dark_flag_matches_window_lightness(key):
    theme = THEMES[key]
    assert (QColor(theme.window).lightness() < 128) == theme.dark


@pytest.mark.parametrize("key", list(THEMES))
def test_text_contrast_wcag(key):
    theme = THEMES[key]
    minimum = 7.0 if key == "high_contrast" else 4.5
    assert contrast_ratio(theme.text, theme.window) >= minimum
    assert contrast_ratio(theme.text, theme.base) >= minimum
    assert contrast_ratio(theme.text, theme.selection_soft) >= 4.5
    assert contrast_ratio(theme.accent_text, theme.accent) >= minimum
    assert contrast_ratio(theme.highlighted_text, theme.highlight) >= 4.5
    assert contrast_ratio(theme.text, theme.sidebar) >= 4.5
    assert contrast_ratio(theme.text_secondary, theme.base) >= 4.5
    for semantic in (theme.error, theme.success, theme.warning, theme.income, theme.expense):
        assert contrast_ratio(semantic, theme.base) >= 4.5


def test_contrast_ratio_extremes():
    assert contrast_ratio("#000000", "#FFFFFF") == pytest.approx(21.0)
    assert contrast_ratio("#777777", "#777777") == pytest.approx(1.0)


@pytest.mark.parametrize("key", list(THEMES))
def test_apply_theme_sets_fusion_palette_and_stylesheet(app, key):
    seen = []
    theme_manager().theme_changed.connect(seen.append)
    try:
        result = apply_theme(app, key)
    finally:
        theme_manager().theme_changed.disconnect(seen.append)
    assert result is THEMES[key]
    assert current_theme() is THEMES[key]
    assert app.palette().color(QPalette.Window) == QColor(THEMES[key].window)
    sheet = app.styleSheet()
    assert 'QPushButton[role="primary"]' in sheet
    assert "QListWidget#sidebar" in sheet and "min-height: 36px" in sheet
    assert seen == [THEMES[key]]
    app.setStyleSheet("")  # sin hoja de estilo, app.style() es el estilo base real
    assert app.style().objectName().lower() == "fusion"


def test_apply_theme_keeps_style_already_set_by_wine_mode(app):
    app.setStyleSheet("")
    app.setStyle("Fusion")
    base = app.style()
    apply_theme(app, "dark")
    apply_theme(app, "light")
    app.setStyleSheet("")
    assert app.style() is base  # no se ha vuelto a crear el estilo


def test_stylesheet_uses_narrow_selectors():
    sheet = build_stylesheet(THEMES["dark"])
    selectors = [ln.split("{")[0].strip() for ln in sheet.splitlines() if ln.rstrip().endswith("{")]
    assert selectors  # nada de «QWidget {…}», «* {…}» ni «QLabel {…}»
    for sel in selectors:
        assert sel.split("::")[0].split(":")[0].split("[")[0].split("#")[0] in (
            "QPushButton", "QListWidget", "QGroupBox", "QFrame"), sel


def test_apply_theme_does_not_override_inline_stylesheets(app, qtbot):
    from afm.ui.widgets.color import ColorLabel

    apply_theme(app, "dark")
    label = ColorLabel("x", "#FF0000")
    qtbot.addWidget(label)
    assert "background-color: #FF0000" in label.styleSheet()


def test_system_theme_follows_color_scheme(app, monkeypatch):
    hints = QGuiApplication.styleHints()
    monkeypatch.setattr(type(hints), "colorScheme", lambda self: Qt.ColorScheme.Dark)
    assert resolve_theme("system").key == "dark"
    assert apply_theme(app, "system").key == "dark"
    assert theme_manager().key == "system"
    monkeypatch.setattr(type(hints), "colorScheme", lambda self: Qt.ColorScheme.Light)
    assert resolve_theme("system").key == "light"
    monkeypatch.setattr(type(hints), "colorScheme", lambda self: Qt.ColorScheme.Unknown)
    assert resolve_theme("nope").key == "light"


def test_system_theme_is_reapplied_on_color_scheme_change(app, monkeypatch):
    hints = QGuiApplication.styleHints()
    scheme = {"v": Qt.ColorScheme.Light}
    monkeypatch.setattr(type(hints), "colorScheme", lambda self: scheme["v"])
    apply_theme(app, "system")
    assert current_theme().key == "light"
    scheme["v"] = Qt.ColorScheme.Dark
    hints.colorSchemeChanged.emit(Qt.ColorScheme.Dark)
    assert current_theme().key == "dark"
    assert app.palette().color(QPalette.Window) == QColor(THEMES["dark"].window)
    # con un tema fijo, el cambio del sistema no lo toca
    apply_theme(app, "sepia")
    hints.colorSchemeChanged.emit(Qt.ColorScheme.Light)
    assert current_theme().key == "sepia"


def test_theme_is_frozen_dataclass():
    with pytest.raises(AttributeError):
        THEMES["light"].window = "#000000"  # type: ignore[misc]
    assert isinstance(THEMES["light"], Theme)


def test_settings_combo_saves_key_and_applies_theme(app, qtbot, tmp_path):
    db_path = tmp_path / "data" / "afm.sqlite"
    page = AjustesPage(db_path)
    qtbot.addWidget(page)
    combo = page.theme_combo
    assert [combo.itemData(i) for i in range(combo.count())] == list(THEME_KEYS)
    assert combo.currentData() == "system"  # valor por defecto
    combo.setCurrentIndex(combo.findData("sepia"))
    conn = connect(db_path)
    try:
        assert services.get_setting(conn, "theme") == "sepia"
    finally:
        conn.close()
    assert current_theme().key == "sepia"
    assert app.palette().color(QPalette.Window) == QColor(THEMES["sepia"].window)
    # al reabrir la página, el combo refleja lo guardado
    page2 = AjustesPage(db_path)
    qtbot.addWidget(page2)
    assert page2.theme_combo.currentData() == "sepia"


def test_saved_theme_key_validates(tmp_path):
    conn = connect(tmp_path / "afm.sqlite")
    try:
        assert theme_mod.saved_theme_key(conn) == "system"
        services.set_setting(conn, "theme", "midnight")
        assert theme_mod.saved_theme_key(conn) == "midnight"
        services.set_setting(conn, "theme", "inexistente")
        assert theme_mod.saved_theme_key(conn) == "system"
    finally:
        conn.close()


def test_analysis_page_redraws_on_theme_change(app, qtbot, tmp_path):
    from afm.ui.pages.analysis import AnalysisPage

    page = AnalysisPage(tmp_path / "data" / "afm.sqlite")
    qtbot.addWidget(page)
    page.show()
    apply_theme(app, "light")
    qtbot.waitUntil(lambda: not page._theme.dark)
    apply_theme(app, "midnight")
    qtbot.waitUntil(lambda: page._theme.dark)
    assert isinstance(QApplication.instance(), QApplication)


def test_group_box_title_is_bold_but_children_are_not(app, qtbot):
    from PySide6.QtWidgets import QGroupBox, QLabel, QVBoxLayout

    apply_theme(app, "light")
    box = QGroupBox("Título")
    label = QLabel("hijo")
    QVBoxLayout(box).addWidget(label)
    qtbot.addWidget(box)
    box.show()
    assert box.font().bold()
    assert not label.font().bold()
