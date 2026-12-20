from afm.importing.mapping import ROLES
from afm.ui.mapping_widgets import MappingOptions, role_help
from afm.ui.widgets.help import help_button, with_help


def test_help_button_tooltip(qapp):
    assert help_button("hola").toolTip() == "hola"


def test_with_help(qapp):
    from PySide6.QtWidgets import QToolButton
    w = with_help("Etiqueta", "ayuda")
    assert w.findChild(QToolButton).toolTip() == "ayuda"


def test_role_help_all_roles():
    for r in ROLES:
        assert role_help(r)


def test_mapping_options_tooltips(qapp):
    o = MappingOptions()
    for w in (o.header_row, o.date_format, o.decimal_sep, o.amount_mode, o.invert_sign):
        assert w.toolTip()
