# A fin de mes

Aplicación de escritorio para hacer las cuentas de fin de mes: importa movimientos bancarios, los clasifica con reglas, categorías y etiquetas, y los analiza.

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

En Ubuntu se recomienda ejecutarla directamente con Python. Para Windows hay un ejecutable generado con PyInstaller (ver abajo).

**Empaquetado y gráficos:** la página «Análisis» usa `PySide6.QtCharts` (que arrastra `Qt6Charts` y `Qt6OpenGLWidgets`); `packaging/afm.spec` lo incluye, no lo excluyas. El cierre de mes se exporta a Excel con `openpyxl`.

## Windows (10 o superior)

Qt 6 no admite versiones anteriores a Windows 10.

- **Ejecutable:** descarga `AFinDeMes-<versión>-win64.zip` (artefacto del workflow `build-windows`), descomprímelo y ejecuta `AFinDeMes.exe`. Si el zip incluye `portable.txt`, los datos se guardan en la carpeta `datos` junto al ejecutable; sin él, en `%LOCALAPPDATA%\AFinDeMes`.
- **Generarlo tú:** en Windows, con Python 3.12 y PowerShell: `.\scripts\build_windows.ps1` (añade `-Portable` para incluir `portable.txt`). Crea el venv, instala dependencias, compila las traducciones, ejecuta `pyinstaller packaging/afm.spec` y deja el zip en `dist\`.
- **Importante:** PyInstaller no hace compilación cruzada; **no genera el `.exe` de Windows desde Linux**. En Linux el mismo spec produce un ejecutable de Linux (útil para probar el empaquetado). El `.exe` se genera en Windows o con el workflow de GitHub Actions (`.github/workflows/build-windows.yml`).
- Registro de errores: `logs/afm.log` dentro del directorio de datos (rotativo). Si ocurre un error inesperado, el diálogo indica su ruta.

## Ubuntu

Se recomienda ejecutar directamente con Python (más estable que Wine):

```
sudo apt install libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
    libxcb-randr0 libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 libxkbcommon-x11-0 libegl1
.venv/bin/python -m afm
```

## Probar el .exe en Wine

Solo si quieres comprobar el ejecutable de Windows: Wine ≥ 9, prefijo de 64 bits configurado como Windows 10 (`WINEARCH=win64 winecfg`).

```
wine AFinDeMes.exe
```

La aplicación detecta Wine y, antes de crear la ventana, fuerza `QT_OPENGL=software`, `QT_QUICK_BACKEND=software` y el estilo Fusion; la versión de Wine queda en el log.

Problemas conocidos: PySide6 6.4 se cuelga en Wine (usa una versión reciente); los gráficos y el primer arranque pueden ser lentos con dibujado por software; los diálogos de archivo nativos pueden verse distintos. Si falla, usa la ejecución directa en Ubuntu.

## Apariencia

En **Ajustes → Apariencia** se elige el tema: *Sistema* (sigue el modo claro u oscuro del sistema operativo), *Claro*, *Oscuro*, *Sepia*, *Medianoche*, *Bosque* y *Alto contraste*. La elección se guarda y se aplica al instante, sin reiniciar.

Para alternar rápido entre claro y oscuro hay un botón con sol o luna al pie de la barra lateral.

Los iconos son de [Lucide](https://lucide.dev) (licencia ISC; el texto está en `resources/icons/LICENSE-lucide.txt`) y se adaptan a los colores del tema.

## Tests y lint

```
QT_QPA_PLATFORM=offscreen .venv/bin/pytest
.venv/bin/ruff check .
```

## Comprobar el empaquetado en Linux

```
.venv/bin/pip install pyinstaller
.venv/bin/pyside6-lrelease locales/afm_en.ts -qm locales/afm_en.qm
.venv/bin/pyinstaller packaging/afm.spec --noconfirm
QT_QPA_PLATFORM=offscreen AFM_SMOKE_TEST=1 dist/AFinDeMes/AFinDeMes   # arranca y se cierra solo
```

## Traducción

La interfaz está en español, preparada para traducirse:

1. `scripts/update_translations.sh` extrae las cadenas a `locales/afm_en.ts`.
2. Traduce el `.ts` con Qt Linguist (`pyside6-linguist`).
3. Compila: `pyside6-lrelease locales/afm_en.ts -qm locales/afm_en.qm`.
4. Cambia el idioma con la clave `language` de la tabla de ajustes (p. ej. `en`); por defecto `es_ES`.

Los textos usan `self.tr()` en clases QObject y `afm.i18n.tr(contexto, texto)` fuera de ellas; nunca f-strings dentro de `tr`.
