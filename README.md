# A fin de mes

Aplicación de escritorio para hacer las cuentas de fin de mes: importa movimientos bancarios, los clasifica con reglas, categorías y etiquetas, y los analiza.

Estado: base del proyecto (ventana principal con páginas provisionales; sin lógica de negocio todavía).

## Instalación

```
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

Requiere Python ≥3.11. Si PySide6 no tiene paquetes para tu versión de Python, crea el entorno con 3.12 o 3.13 (p. ej. `uv venv --python 3.12`).

## Ejecución

```
.venv/bin/python -m afm     # o: .venv/bin/afm
```

En Ubuntu se recomienda ejecutarla directamente con Python. Para Windows se generará un ejecutable con PyInstaller (que debería funcionar también en Wine).

**Empaquetado y gráficos:** la página «Análisis» usa `PySide6.QtCharts` (que arrastra `Qt6Charts` y `Qt6OpenGLWidgets`). No lo excluyas en PyInstaller y, si hace falta, añádelo con `--hidden-import PySide6.QtCharts`. El cierre de mes se exporta a Excel con `openpyxl`.

## Tests y lint

```
QT_QPA_PLATFORM=offscreen .venv/bin/pytest
.venv/bin/ruff check .
```

## Traducción

La interfaz está en español, preparada para traducirse:

1. `scripts/update_translations.sh` extrae las cadenas a `locales/afm_en.ts`.
2. Traduce el `.ts` con Qt Linguist (`pyside6-linguist`).
3. Compila: `pyside6-lrelease locales/afm_en.ts -qm locales/afm_en.qm`.
4. Cambia el idioma con la clave `language` de la tabla de ajustes (p. ej. `en`); por defecto `es_ES`.

Los textos usan `self.tr()` en clases QObject y `afm.i18n.tr(contexto, texto)` fuera de ellas; nunca f-strings dentro de `tr`.
