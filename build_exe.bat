@echo off
rem Genera dist\CamRemote.exe (un solo fichero). Requiere: pip install "flet[all]" pyinstaller
cd /d "%~dp0"
python -m flet.cli pack main.py -y --name CamRemote ^
  --product-name CamRemote --file-description "Control de camaras ARRI y Sony" ^
  --product-version 0.3.0 --file-version 0.3.0.0 ^
  --add-data "assets:assets" "camremote/data:camremote/data" "camremote/protocols:camremote/protocols"
if errorlevel 1 pause
