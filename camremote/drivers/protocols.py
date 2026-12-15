"""Carga de mapas de protocolo. Un fichero en ~/.camremote/protocols/ tiene
prioridad sobre el incluido en la app (útil para probar mapas nuevos sin
reconstruir la app, también en móvil)."""
from __future__ import annotations

import json
from pathlib import Path

from ..core.paths import DATA_HOME

BUNDLED = Path(__file__).resolve().parent.parent / "protocols"
USER = DATA_HOME / "protocols"


def protocol_path(name: str) -> Path:
    user = USER / f"{name}.json"
    return user if user.exists() else BUNDLED / f"{name}.json"


def load_protocol(name: str) -> dict:
    return json.loads(protocol_path(name).read_text(encoding="utf-8"))
