# A fin de mes — convenciones

App de escritorio (Python ≥3.11, PySide6 Widgets, SQLite con `sqlite3`) para las cuentas de fin de mes. Paquete `afm` en `src/afm/`. Objetivo: Windows (PyInstaller, que también debería funcionar en Wine); en Ubuntu se ejecuta directamente con Python.

## Reglas de datos
- **Dinero**: siempre en céntimos enteros (`int`). Nunca `float`. Solo se formatea al mostrarlo con `afm.i18n.format_money`.
- **Fechas**: en la BD, texto ISO `YYYY-MM-DD`. Se formatean al mostrarlas con `format_date`.

## Arquitectura
- La interfaz (`afm/ui`) **nunca ejecuta SQL**. Llama a servicios de `afm/db`, `afm/importing`, `afm/rules` y `afm/analytics`.
- Páginas en `afm/ui/pages/`, una por módulo; ventana principal en `afm/ui/main_window.py`.

## Interfaz y temas
- Iconos: `afm.ui.icons.icon("nombre")`, con los SVG de `resources/icons/`.
- Botones: `afm.ui.widgets.buttons.make_button`. Cabeceras de página: `page_header`.
- **Nunca colores fijos en la UI**: usa los de `afm.ui.theme.current_theme()` (`error`, `warning`, `success`, `income`, `expense`, `text_secondary`, `selection_soft`…). Para etiquetas de mensaje, `afm.ui.messages.set_message_style(label, "error")`. Lo que guarde colores calculados debe refrescarse con `theme_manager().theme_changed`.
- Excepciones: colores elegidos por el usuario (categorías, etiquetas) y los de `analytics/`.

## Traducción
- Todo texto visible va en español y pasa por traducción.
- En clases QObject: `self.tr("texto")`. Fuera de ellas: `tr("Contexto", "texto")` de `afm.i18n`.
- **Nunca f-strings dentro de `tr`**: usa marcadores `{}` con `.format()` (`self.tr("Hola {}").format(x)`) o el formato de plurales de Qt (`%n`).
- Idioma: tabla de ajustes (`settings`, clave `language`); por defecto `es_ES`. Se carga `locales/afm_<código>.qm` si existe, más qtbase.
- Actualizar cadenas: `scripts/update_translations.sh` (genera `locales/afm_en.ts`); traducir con Qt Linguist; compilar con `pyside6-lrelease`.

## Comandos
```
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # crear el entorno (si PySide6 no soporta tu Python, usa 3.12/3.13, p. ej. con uv)
.venv/bin/python -m afm                                         # ejecutar
QT_QPA_PLATFORM=offscreen .venv/bin/pytest                      # tests (offscreen obligatorio sin pantalla)
.venv/bin/ruff check .                                          # lint
```
