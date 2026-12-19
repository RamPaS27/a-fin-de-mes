#!/usr/bin/env bash
# Extrae las cadenas traducibles de src/ a locales/afm_en.ts
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p locales
LUPDATE="${LUPDATE:-pyside6-lupdate}"
command -v "$LUPDATE" >/dev/null || LUPDATE=".venv/bin/pyside6-lupdate"
"$LUPDATE" $(find src -name '*.py' | sort) -ts locales/afm_en.ts
echo "Generado locales/afm_en.ts. Tradúcelo con Qt Linguist y compila con:"
echo "  pyside6-lrelease locales/afm_en.ts -qm locales/afm_en.qm"
