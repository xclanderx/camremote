"""Dónde guarda la app sus datos. En móvil y en las apps de `flet build` lo dice Flet; si no, ~/.camremote."""
from __future__ import annotations

import os
from pathlib import Path

DATA_HOME = Path(os.environ.get("FLET_APP_STORAGE_DATA") or (Path.home() / ".camremote"))
