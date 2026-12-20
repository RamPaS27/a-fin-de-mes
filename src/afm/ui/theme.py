"""Temas de la aplicación: colores semánticos, paleta de Qt y hoja de estilo.

`apply_theme(app, key)` fija el estilo Fusion, una `QPalette` completa y una hoja de estilo de
selectores estrechos (no pisa los `setStyleSheet` en línea de widgets concretos). El tema `system`
se resuelve a `light` o `dark` según el esquema de color del sistema y se reaplica si este cambia.
Los widgets que guardan colores calculados escuchan `theme_manager().theme_changed`.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, fields
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

from afm.db import services
from afm.i18n import tr
from afm.ui.dbaccess import open_db

SYSTEM = "system"
DEFAULT_THEME_KEY = SYSTEM
SETTING_KEY = "theme"


@dataclass(frozen=True)
class Theme:
    key: str
    dark: bool
    window: str
    base: str
    alt_base: str
    sidebar: str
    text: str
    text_secondary: str
    button: str
    border: str
    accent: str
    accent_text: str
    highlight: str
    highlighted_text: str
    error: str
    warning: str
    success: str
    income: str
    expense: str
    selection_soft: str  # fondo suave para resaltar celdas


LIGHT = Theme(
    key="light", dark=False,
    window="#F4F5F7", base="#FFFFFF", alt_base="#F0F2F5", sidebar="#E6E9EF",
    text="#1F2430", text_secondary="#596070", button="#E4E7EC", border="#C5CBD5",
    accent="#2563EB", accent_text="#FFFFFF", highlight="#2563EB", highlighted_text="#FFFFFF",
    error="#B3261E", warning="#8A5A00", success="#1B6E3A", income="#1B7A3E", expense="#B3261E",
    selection_soft="#DCE7FB")

DARK = Theme(
    key="dark", dark=True,
    window="#1E2127", base="#15181D", alt_base="#1B1F25", sidebar="#171A1F",
    text="#E6E8EC", text_secondary="#9AA1AD", button="#2B303A", border="#3D4350",
    accent="#5B9DFF", accent_text="#0B1220", highlight="#3B73D1", highlighted_text="#FFFFFF",
    error="#FF6B6B", warning="#F2B84B", success="#5CCB84", income="#5CCB84", expense="#FF7B7B",
    selection_soft="#2A3A57")

SEPIA = Theme(
    key="sepia", dark=False,
    window="#F1E7D0", base="#FBF5E6", alt_base="#F5ECD6", sidebar="#E7DAB9",
    text="#3B2F20", text_secondary="#6B5B45", button="#E5D8B8", border="#CDBD98",
    accent="#8A4B1F", accent_text="#FFFFFF", highlight="#8A4B1F", highlighted_text="#FFFFFF",
    error="#A32A1E", warning="#7D5200", success="#3F6B25", income="#3F6B25", expense="#A32A1E",
    selection_soft="#EAD9AE")

MIDNIGHT = Theme(
    key="midnight", dark=True,
    window="#0D1224", base="#0A0E1C", alt_base="#10162B", sidebar="#090D1A",
    text="#DDE4F5", text_secondary="#93A0C0", button="#1A2240", border="#2A3560",
    accent="#6EA8FF", accent_text="#07101F", highlight="#3A66C8", highlighted_text="#FFFFFF",
    error="#FF7A7A", warning="#F0C060", success="#62D394", income="#62D394", expense="#FF7A7A",
    selection_soft="#1D2B52")

FOREST = Theme(
    key="forest", dark=True,
    window="#14231B", base="#0F1B14", alt_base="#172A20", sidebar="#0E1812",
    text="#E2EFE5", text_secondary="#9DB5A4", button="#1F3629", border="#35563F",
    accent="#6FCF8E", accent_text="#07140C", highlight="#2F7A4A", highlighted_text="#FFFFFF",
    error="#FF8A80", warning="#F0C060", success="#7BDB9A", income="#7BDB9A", expense="#FF8A80",
    selection_soft="#24412F")

HIGH_CONTRAST = Theme(
    key="high_contrast", dark=True,
    window="#000000", base="#000000", alt_base="#0D0D0D", sidebar="#000000",
    text="#FFFFFF", text_secondary="#E0E0E0", button="#1A1A1A", border="#FFFFFF",
    accent="#FFD400", accent_text="#000000", highlight="#FFD400", highlighted_text="#000000",
    error="#FF7B7B", warning="#FFD400", success="#5CFF8A", income="#5CFF8A", expense="#FF7B7B",
    selection_soft="#1F3F8F")

THEMES: dict[str, Theme] = {t.key: t for t in (LIGHT, DARK, SEPIA, MIDNIGHT, FOREST, HIGH_CONTRAST)}
THEME_KEYS: tuple[str, ...] = (SYSTEM, *THEMES)  # orden del selector


def theme_display_name(key: str) -> str:
    """Nombre visible (traducido) del tema. Las llamadas son literales para que lupdate las recoja."""
    names = {
        SYSTEM: tr("Temas", "Sistema"),
        "light": tr("Temas", "Claro"),
        "dark": tr("Temas", "Oscuro"),
        "sepia": tr("Temas", "Sepia"),
        "midnight": tr("Temas", "Medianoche"),
        "forest": tr("Temas", "Bosque"),
        "high_contrast": tr("Temas", "Alto contraste"),
    }
    return names.get(key, key)


def system_theme() -> Theme:
    """`dark` si el sistema usa esquema oscuro; `light` en cualquier otro caso."""
    hints = QGuiApplication.styleHints()
    if hints is not None and hints.colorScheme() == Qt.ColorScheme.Dark:
        return DARK
    return LIGHT


def resolve_theme(key: str) -> Theme:
    """Tema concreto de una clave (`system` y las claves desconocidas dan el del sistema)."""
    return THEMES.get(key) or system_theme()


# ------------------------------------------------------------------ colores
def mix(color_a: str, color_b: str, weight_a: float) -> str:
    """Mezcla `weight_a` de `color_a` con el resto de `color_b` (hex `#RRGGBB`)."""
    a, b = QColor(color_a), QColor(color_b)
    w = max(0.0, min(1.0, weight_a))
    return QColor(round(a.red() * w + b.red() * (1 - w)),
                  round(a.green() * w + b.green() * (1 - w)),
                  round(a.blue() * w + b.blue() * (1 - w))).name().upper()


def confidence_background(level: str, theme: Theme | None = None) -> str:
    """Fondo suave para un nivel de confianza (`high`, `medium`, `low`): success, warning o error
    mezclados con el fondo del tema, de modo que el texto normal se lee en temas claros y oscuros."""
    theme = theme or current_theme()
    accent = {"high": theme.success, "medium": theme.warning, "low": theme.error}[level]
    return mix(accent, theme.base, 0.28)


def relative_luminance(color: str | QColor) -> float:
    """Luminancia relativa WCAG 2.x (0 negro, 1 blanco)."""
    c = QColor(color)

    def channel(v: int) -> float:
        s = v / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(c.red()) + 0.7152 * channel(c.green()) + 0.0722 * channel(c.blue())


def contrast_ratio(a: str | QColor, b: str | QColor) -> float:
    """Contraste WCAG entre dos colores (1 a 21)."""
    la, lb = relative_luminance(a), relative_luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


# ------------------------------------------------------------------ paleta
def build_palette(theme: Theme) -> QPalette:
    """`QPalette` completa (Active/Inactive y Disabled, todos los roles que usa Fusion)."""
    p = QPalette()
    window, base, text = QColor(theme.window), QColor(theme.base), QColor(theme.text)
    button = QColor(theme.button)
    muted = QColor(mix(theme.text, theme.window, 0.5))  # texto desactivado

    roles: dict[QPalette.ColorRole, QColor] = {
        QPalette.Window: window,
        QPalette.WindowText: text,
        QPalette.Base: base,
        QPalette.AlternateBase: QColor(theme.alt_base),
        QPalette.Text: text,
        QPalette.Button: button,
        QPalette.ButtonText: text,
        QPalette.BrightText: QColor("#FFFFFF" if theme.dark else "#000000"),
        QPalette.Light: button.lighter(130 if not theme.dark else 150),
        QPalette.Midlight: button.lighter(115 if not theme.dark else 125),
        QPalette.Mid: QColor(theme.border),
        QPalette.Dark: button.darker(160),
        QPalette.Shadow: QColor("#000000"),
        QPalette.Highlight: QColor(theme.highlight),
        QPalette.HighlightedText: QColor(theme.highlighted_text),
        QPalette.Link: QColor(theme.accent),
        QPalette.LinkVisited: QColor(mix(theme.accent, theme.text_secondary, 0.5)),
        QPalette.ToolTipBase: QColor(theme.base),
        QPalette.ToolTipText: text,
        QPalette.PlaceholderText: QColor(theme.text_secondary),
        QPalette.Accent: QColor(theme.accent),
    }
    for role, color in roles.items():
        p.setColor(QPalette.Active, role, color)
        p.setColor(QPalette.Inactive, role, color)
        p.setColor(QPalette.Disabled, role, color)

    # Disabled: texto atenuado y selección apagada.
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, muted)
    p.setColor(QPalette.Disabled, QPalette.PlaceholderText,
               QColor(mix(theme.text_secondary, theme.window, 0.6)))
    p.setColor(QPalette.Disabled, QPalette.Highlight, QColor(mix(theme.highlight, theme.window, 0.35)))
    p.setColor(QPalette.Disabled, QPalette.HighlightedText, muted)
    p.setColor(QPalette.Disabled, QPalette.Accent, QColor(mix(theme.accent, theme.window, 0.35)))
    # Inactive: la selección de un widget sin foco sigue legible.
    p.setColor(QPalette.Inactive, QPalette.Highlight,
               QColor(mix(theme.highlight, theme.window, 0.8)))
    return p


# ------------------------------------------------------------ hoja de estilo
def build_stylesheet(theme: Theme) -> str:
    """Hoja de estilo de la aplicación. Solo selectores estrechos (botones, barra lateral, grupos)."""
    t = theme
    hover = mix(t.accent, t.button, 0.18)
    pressed = mix(t.accent, t.button, 0.32)
    primary_hover = mix(t.accent, "#FFFFFF" if t.dark else "#000000", 0.88)
    primary_pressed = mix(t.accent, "#FFFFFF" if t.dark else "#000000", 0.75)
    disabled_bg = mix(t.button, t.window, 0.5)
    disabled_fg = mix(t.text, t.window, 0.45)
    return f"""
QPushButton {{
    background-color: {t.button};
    color: {t.text};
    border: 1px solid {t.border};
    border-radius: 8px;
    padding: 6px 16px;
    min-height: 36px;
}}
QPushButton:hover {{ background-color: {hover}; }}
QPushButton:pressed {{ background-color: {pressed}; }}
QPushButton:focus {{ border: 2px solid {t.accent}; }}
QPushButton:disabled {{
    background-color: {disabled_bg};
    color: {disabled_fg};
    border: 1px solid {mix(t.border, t.window, 0.5)};
}}
QPushButton[role="primary"] {{
    background-color: {t.accent};
    color: {t.accent_text};
    border: 1px solid {t.accent};
    font-weight: bold;
}}
QPushButton[role="primary"]:hover {{ background-color: {primary_hover}; }}
QPushButton[role="primary"]:pressed {{ background-color: {primary_pressed}; }}
QPushButton[role="primary"]:disabled {{
    background-color: {disabled_bg};
    color: {disabled_fg};
    border: 1px solid {mix(t.border, t.window, 0.5)};
}}
QPushButton[role="danger"] {{
    color: {t.error};
    border: 1px solid {t.error};
}}
QPushButton[role="danger"]:hover {{
    background-color: {mix(t.error, t.button, 0.2)};
}}
QPushButton[role="danger"]:pressed {{
    background-color: {mix(t.error, t.button, 0.35)};
}}
QPushButton[role="danger"]:disabled {{
    color: {disabled_fg};
    border: 1px solid {mix(t.border, t.window, 0.5)};
}}
QFrame#side_panel {{
    background-color: {t.sidebar};
    border-right: 1px solid {t.border};
}}
QListWidget#sidebar {{
    background-color: {t.sidebar};
    border: none;
    outline: 0;
    padding: 6px;
}}
QListWidget#sidebar::item {{
    min-height: 44px;
    padding: 0 12px;
    margin: 2px 0;
    border-radius: 8px;
    color: {t.text};
}}
QListWidget#sidebar::item:hover {{ background-color: {mix(t.accent, t.sidebar, 0.15)}; }}
QListWidget#sidebar::item:selected {{
    background-color: {t.accent};
    color: {t.accent_text};
    font-weight: bold;
}}
QGroupBox {{
    border: 1px solid {t.border};
    border-radius: 8px;
    margin-top: 16px;
    padding: 12px 8px 8px 8px;
    font-weight: bold;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    padding: 0 6px;
    color: {t.accent if not t.dark else t.text};
}}
"""


# ------------------------------------------------------------------ gestor
class ThemeManager(QObject):
    """Guarda el tema vigente y avisa de los cambios (`theme_changed`)."""

    theme_changed = Signal(object)  # Theme

    def __init__(self) -> None:
        super().__init__()
        self._key = DEFAULT_THEME_KEY
        self._theme: Theme = LIGHT
        self._hints: object | None = None

    @property
    def key(self) -> str:
        """Clave elegida por el usuario (puede ser `system`)."""
        return self._key

    @property
    def theme(self) -> Theme:
        """Tema concreto aplicado (nunca `system`)."""
        return self._theme

    def apply(self, app: QApplication, key: str) -> Theme:
        theme = resolve_theme(key)
        self._key = key if key in THEMES or key == SYSTEM else SYSTEM
        self._theme = theme
        # Con hoja de estilo, app.style() es el proxy de Qt (sin nombre): ya lo fijamos nosotros.
        # El modo Wine pone Fusion antes de crear la app: no se repite (repintaría todo).
        if not app.styleSheet() and app.style().objectName().lower() != "fusion":
            app.setStyle("Fusion")
        app.setPalette(build_palette(theme))
        app.setStyleSheet(build_stylesheet(theme))
        self._watch_system(app)
        self.theme_changed.emit(theme)
        return theme

    def _watch_system(self, app: QApplication) -> None:
        hints = app.styleHints()
        if hints is None or hints is self._hints:
            return
        self._hints = hints
        hints.colorSchemeChanged.connect(self._system_scheme_changed)

    def _system_scheme_changed(self, *_args: object) -> None:
        app = QApplication.instance()
        if self._key == SYSTEM and isinstance(app, QApplication):
            self.apply(app, SYSTEM)


_manager: ThemeManager | None = None


def theme_manager() -> ThemeManager:
    global _manager
    if _manager is None:
        _manager = ThemeManager()
    return _manager


def current_theme() -> Theme:
    """Tema concreto vigente (si aún no se ha aplicado ninguno, el claro)."""
    return theme_manager().theme


def apply_theme(app: QApplication, key: str) -> Theme:
    """Aplica el tema `key` (`system` incluido) a toda la aplicación y avisa a los widgets."""
    return theme_manager().apply(app, key)


# ------------------------------------------------------------ persistencia
def saved_theme_key(conn: sqlite3.Connection) -> str:
    """Clave guardada en ajustes (`theme`); `system` si no hay o no es válida."""
    key = services.get_setting(conn, SETTING_KEY, DEFAULT_THEME_KEY)
    return key if key in THEME_KEYS else DEFAULT_THEME_KEY


def save_theme_key(key: str, db_path: Path | str | None = None) -> None:
    with open_db(db_path) as conn:
        services.set_setting(conn, SETTING_KEY, key)


def theme_field_names() -> tuple[str, ...]:
    """Nombres de los colores semánticos (todos los campos salvo `key` y `dark`)."""
    return tuple(f.name for f in fields(Theme) if f.name not in ("key", "dark"))
