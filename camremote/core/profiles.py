"""Perfiles de configuración: los valores de una cámara guardados para enviarlos a otras más tarde."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .match import BASIC

MAX_FILE = 2_000_000  # un perfil real ocupa unas decenas de KB


def _valid(item: dict) -> bool:
    """Un archivo traído de fuera no puede hacer fallar el envío ni colar otra clase de orden."""
    if not {"key", "label", "kind", "value", "text"} <= set(item):
        return False
    kind, _, name = str(item["key"]).partition(":")
    number = isinstance(item["value"], (int, float))
    if kind == "p":
        return name in {p.value for p in BASIC} and number
    return kind == "s" and bool(name) and (item["kind"] not in ("int", "float") or number)


def parse(data: bytes) -> dict:
    """Perfil a partir del contenido de un archivo; ValueError si no lo es."""
    try:
        if len(data) > MAX_FILE:
            raise ValueError
        profile = json.loads(data.decode("utf-8-sig"))
        if not profile["items"] or not all(_valid(i) for i in profile["items"]):
            raise ValueError
        return {"model_id": "", "camera": "", "saved": "", "name": "", **profile}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("El archivo no es un perfil de CamRemote.") from None


def dump(profile: dict) -> bytes:
    return json.dumps(profile, ensure_ascii=False, indent=1).encode("utf-8")


class ProfileStore:
    def __init__(self, folder: Path):
        self.folder = folder

    def _path(self, name: str) -> Path:
        safe = re.sub(r"[^\w\- ]+", "_", name).strip() or "perfil"
        return self.folder / f"{safe}.json"

    def exists(self, name: str) -> bool:
        return self._path(name).exists()

    def save(self, name: str, model_id: str, camera: str, items: list[dict]) -> dict:
        profile = {"name": name, "model_id": model_id, "camera": camera,
                   "saved": time.strftime("%Y-%m-%d %H:%M"), "items": items}
        self.folder.mkdir(parents=True, exist_ok=True)
        self._path(name).write_bytes(dump(profile))
        return profile

    def add(self, data: bytes, filename: str) -> dict:
        """Incorpora un perfil traído de un archivo, sin pisar otro del mismo nombre."""
        profile = parse(data)
        base = Path(filename).stem or str(profile["name"]) or "perfil"
        name, n = base, 2
        while self.exists(name) and self._path(name).read_bytes() != dump({**profile, "name": name}):
            name, n = f"{base} {n}", n + 1
        profile["name"] = name
        self.folder.mkdir(parents=True, exist_ok=True)
        self._path(name).write_bytes(dump(profile))
        return {**profile, "name": self._path(name).stem}

    def delete(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)

    def list(self) -> list[dict]:
        out = []
        for path in sorted(self.folder.glob("*.json")) if self.folder.exists() else []:
            try:
                out.append({**parse(path.read_bytes()), "name": path.stem})
            except (OSError, ValueError):
                continue  # un fichero estropeado no debe impedir ver los demás
        return out
