"""Aviso de versión nueva: mira la última publicada en GitHub. Python puro.

No envía nada del usuario ni de sus cámaras, y sin internet (lo normal en la red de rodaje)
simplemente no dice nada.
"""
from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass

from .. import __version__

REPOSITORY = "xclanderx/camremote"
LATEST = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
PAGE = f"https://github.com/{REPOSITORY}/releases/latest"


@dataclass
class Release:
    version: str
    url: str


def number(version: str) -> tuple[int, ...] | None:
    """«v1.2.3» -> (1, 2, 3); None si no es un número de versión."""
    if not re.fullmatch(r"v?\d+(\.\d+){1,3}", version.strip()):
        return None
    parts = [int(p) for p in version.strip().lstrip("v").split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def newer(data: dict, current: str = __version__) -> Release | None:
    tag = str(data.get("tag_name", ""))
    found, mine = number(tag), number(current)
    if not found or not mine or found <= mine or data.get("draft") or data.get("prerelease"):
        return None
    url = str(data.get("html_url", ""))
    # solo se abre una página de este repositorio, diga lo que diga la respuesta
    return Release(tag.lstrip("v"), url if url.startswith(f"https://github.com/{REPOSITORY}/") else PAGE)


def check(timeout: float = 6.0) -> Release | None:
    request = urllib.request.Request(LATEST, headers={"Accept": "application/vnd.github+json",
                                                      "User-Agent": "CamRemote"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            data = json.loads(reply.read(1_000_000))
    except (OSError, ValueError):
        return None
    return newer(data) if isinstance(data, dict) else None
