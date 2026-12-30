"""Iconos SVG de Lucide: validez, renderizado y adaptación a la paleta del tema."""
import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QIcon, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer

from afm.ui.icons import _SvgIconEngine, color_dot_icon, icon, icons_dir
from afm.ui.theme import apply_theme, theme_manager

SVG_FILES = sorted(icons_dir().glob("*.svg"))
NAMES = [f.stem for f in SVG_FILES]

REQUIRED = [
    "list",
    "file-down",
    "wand-sparkles",
    "tags",
    "chart-pie",
    "landmark",
    "settings",
    "plus",
    "pencil",
    "trash-2",
    "archive",
    "merge",
    "eye",
    "search",
    "arrow-up",
    "arrow-down",
    "refresh-cw",
    "file-input",
    "undo-2",
    "file-spreadsheet",
    "download",
    "upload",
    "folder-open",
    "history",
    "database",
    "palette",
    "chevron-left",
    "chevron-right",
    "text-cursor-input",
    "paintbrush",
    "sun",
    "moon",
    "square-check",
    "square",
    "folder-search",
    "save",
    "x",
    "tag",
    "list-plus",
    "circle-alert",
    "circle-help",
    "scissors",
    "calendar-clock",
    "link",
    "unlink",
    "circle-check",
    "arrow-left-right",
]


@pytest.fixture
def app(qapp):
    """La app real con su paleta, estilo y hoja de estilo restaurados al terminar."""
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


def _dark_pixels(pm: QPixmap) -> list[QColor]:
    image = pm.toImage()
    return [
        image.pixelColor(x, y)
        for x in range(image.width()) for y in range(image.height())
        if image.pixelColor(x, y).alpha() == 255]


def test_required_icons_present_and_licensed():
    assert set(REQUIRED) <= set(NAMES)
    assert (icons_dir() / "LICENSE-lucide.txt").is_file()


@pytest.mark.parametrize("path", SVG_FILES, ids=NAMES)
def test_svg_is_valid(path):
    assert QSvgRenderer(str(path)).isValid()


@pytest.mark.parametrize("name", NAMES)
def test_icon_pixmap_not_null(qapp, name):
    pm = icon(name).pixmap(24)
    assert not pm.isNull()
    assert pm.size() == QSize(24, 24)
    assert _dark_pixels(pm)  # algo se ha dibujado


def test_icon_color_follows_theme(app):
    apply_theme(app, "light")
    light = {c.name() for c in _dark_pixels(icon("list").pixmap(24))}
    apply_theme(app, "dark")
    dark = {c.name() for c in _dark_pixels(icon("list").pixmap(24))}
    assert dark == {app.palette().color(QPalette.Active, QPalette.ButtonText).name()}
    assert light != dark


def test_existing_icon_object_recolors_when_palette_changes(app):
    apply_theme(app, "light")
    ic = icon("plus")
    before = ic.pixmap(24).toImage().pixelColor(12, 12)
    apply_theme(app, "dark")
    after = ic.pixmap(24).toImage().pixelColor(12, 12)
    assert before.name() != after.name()


def test_modes_and_fixed_color(app):
    apply_theme(app, "light")
    ic = icon("eye")
    first = {
        mode: _dark_pixels(ic.pixmap(QSize(24, 24), mode))[0].name()
        for mode in (QIcon.Normal, QIcon.Disabled, QIcon.Selected)}
    assert len(set(first.values())) == 3
    assert first[QIcon.Selected] == app.palette().color(QPalette.HighlightedText).name()
    assert first[QIcon.Disabled] == app.palette().color(QPalette.Disabled, QPalette.ButtonText).name()
    assert _dark_pixels(icon("eye", "#FF0000").pixmap(24))[0].name() == "#ff0000"


def test_scaled_pixmap_respects_device_pixel_ratio(qapp):
    pm = _SvgIconEngine("search").scaledPixmap(QSize(16, 16), QIcon.Normal, QIcon.Off, 2.0)
    assert pm.devicePixelRatio() == 2.0
    assert pm.size() == QSize(32, 32)
    assert _dark_pixels(pm)


def test_clone_keeps_color_and_name(qapp):
    clone = _SvgIconEngine("tag", "#00AA00").clone()
    pm = clone.pixmap(QSize(24, 24), QIcon.Normal, QIcon.Off)
    assert _dark_pixels(pm)[0].name() == "#00aa00"
    assert _dark_pixels(QIcon(icon("tag", "#00AA00")).pixmap(24))[0].name() == "#00aa00"


def test_unknown_name_raises_key_error(qapp):
    with pytest.raises(KeyError):
        icon("no-existe")
    with pytest.raises(KeyError):
        icon("../afm")


def test_color_dot_icon_unaffected(qapp):
    assert not color_dot_icon("#FF0000").pixmap(12).isNull()
