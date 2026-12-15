"""Punto de entrada. `python main.py` en escritorio; `build_exe.bat` genera CamRemote.exe;
`flet build apk|ipa|macos|linux` para otras plataformas."""
import sys
from pathlib import Path

import flet as ft

from camremote.ui.app import main

# Dentro de un .exe de PyInstaller los recursos se extraen en sys._MEIPASS.
BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))

if __name__ == "__main__":
    ft.run(main, assets_dir=str(BASE / "assets"))
