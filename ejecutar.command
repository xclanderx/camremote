#!/bin/bash
# CamRemote en macOS: instala lo que falte y abre la app (doble clic).
cd "$(dirname "$0")" || exit 1

buscar() {
  for p in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 \
           /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
    "$p" -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1 && { echo "$p"; return; }
  done
}

PY="$(buscar)"
if [ -z "$PY" ] && command -v brew >/dev/null; then
  echo "Falta Python: instalándolo con Homebrew..."
  brew install python && PY="$(buscar)"
fi
if [ -z "$PY" ]; then
  echo "Falta Python 3.10 o posterior. Instálalo desde la página que se abre y vuelve a abrir este archivo."
  open "https://www.python.org/downloads/macos/"
  read -r -p "Pulsa Intro para cerrar."
  exit 1
fi
exec "$PY" arrancar.py "$@"
