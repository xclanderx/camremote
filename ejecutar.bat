@echo off
cd /d "%~dp0"
set "PY="
py -3 -c "import sys; sys.exit(sys.version_info<(3,10))" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(sys.version_info<(3,10))" >nul 2>&1 && set "PY=python"
if not defined PY (
  echo Falta Python. Se va a instalar con winget...
  winget install -e --id Python.Python.3.13
  echo Cuando termine, cierra esta ventana y vuelve a abrir ejecutar.bat
  pause
  exit /b
)
%PY% arrancar.py
if errorlevel 1 pause
