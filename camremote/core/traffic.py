"""Registro del tráfico de red en bruto (hex/texto), un fichero por cámara y sesión.

Estos logs son la materia prima del agente `camera-protocol-engineer`:
permiten verificar o descubrir el mapeo de comandos comparando lo que se envía
y lo que responde la cámara.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from .paths import DATA_HOME

LOG_DIR = Path(os.environ.get("CAMREMOTE_LOG_DIR", DATA_HOME / "logs"))


class TrafficLog:
    def __init__(self, camera_name: str, protocol: str):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() else "_" for c in camera_name)
        self.path = LOG_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}_{protocol}_{safe}.log"
        self._lock = threading.Lock()

    def write(self, direction: str, data: bytes | str, note: str = "") -> None:
        ts = time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"
        if isinstance(data, bytes):
            body = data.hex(" ")
        else:
            body = data
        line = f"{ts} {direction} {note + ' ' if note else ''}{body}\n"
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            f.write(line)
