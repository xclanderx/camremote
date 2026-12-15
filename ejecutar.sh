#!/usr/bin/env bash
# CamRemote en Linux: instala lo que falte y abre la app. Uso: bash ejecutar.sh
cd "$(dirname "$0")" || exit 1

python_ok() { python3 -c 'import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; }
gtk_ok() { { ldconfig -p || /sbin/ldconfig -p; } 2>/dev/null | grep -q 'libgtk-3\.so'; }

if ! python_ok || ! gtk_ok; then
  echo "Faltan paquetes del sistema; se van a instalar (pide tu contraseña)."
  if command -v apt-get >/dev/null; then
    sudo apt-get update && sudo apt-get install -y python3 python3-venv libgtk-3-0
  elif command -v dnf >/dev/null; then
    sudo dnf install -y python3 gtk3
  elif command -v pacman >/dev/null; then
    sudo pacman -S --needed python gtk3
  else
    echo "Instala Python 3.10 o posterior (con venv) y GTK 3, y vuelve a ejecutar."
    exit 1
  fi
fi
exec python3 arrancar.py "$@"
