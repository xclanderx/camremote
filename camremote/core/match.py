"""Igualar ajustes entre cámaras: qué se puede copiar de la cámara de referencia a cada una.

Los ajustes básicos (FPS, obturador, EI, ND, WB, tinte) son comunes a todas las marcas. El resto
se casa por nombre de variable y, en las listas, por el texto del valor (el número cambia entre modelos).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .driver import CameraSession, Setting
from .params import PARAM_INFO, Param, format_value

BASIC = (Param.FPS, Param.SHUTTER, Param.EI, Param.ND, Param.WB, Param.TINT)
# lo que identifica a cada cámara, su red o su reloj no se copia
EXCLUDED = re.compile(r"Camera(Index|ID)|ReelCount|Network|WLan|Wifi|Password|License|SystemDate|^TC|Timecode$|"
                      r"^Playback|Serial|Hostname|CAPServer", re.I)
FIRST = ("ProjectRate", "SensorFormat", "RecCodecType")  # cambian los límites de lo demás: van antes


@dataclass
class Change:
    cid: str
    key: str  # "p:<parámetro>" o "s:<variable>"
    label: str
    old: str
    new: str
    value: Any = None
    problem: str | None = None  # por qué no se puede
    same: bool = False

    @property
    def applicable(self) -> bool:
        return not self.problem and not self.same


def settings_of(session: CameraSession) -> dict[str, Setting]:
    if not session.state.connected:
        return {}
    return {s.name: s for s in session.driver.settings()}


def copyable(name: str, setting: Setting) -> bool:
    return not setting.sensitive and not EXCLUDED.search(name)


def snapshot(source: CameraSession, keys: list[str] | None = None,
             labels: dict[str, str] | None = None) -> list[dict]:
    """Valores actuales de una cámara como datos: [{key, label, kind, value, text}].
    Sin `keys`, todo lo que se puede copiar."""
    labels = labels or {}
    own = settings_of(source)
    if keys is None:
        keys = [f"p:{p.value}" for p in BASIC] + [f"s:{n}" for n in labels_to_names(labels, own)]
    out = []
    for key in keys:
        kind, name = key.split(":", 1)
        if kind == "p":
            param = Param(name)
            value = source.state.values.get(param)
            if value is not None and param not in source.state.unsupported:
                out.append({"key": key, "label": PARAM_INFO[param].label, "kind": "param", "value": value,
                            "text": format_value(param, value)})
        elif (setting := own.get(name)) and copyable(name, setting) and setting.value is not None:
            out.append({"key": key, "label": labels.get(key, setting.label), "kind": setting.kind,
                        "value": setting.value, "text": setting.display()})
    return out


def labels_to_names(labels: dict[str, str], own: dict[str, Setting]) -> list[str]:
    """Variables de «todo»: las que tienen rótulo de menú (sin menú, todas las copiables)."""
    named = [key[2:] for key in labels if key.startswith("s:")]
    return named or [n for n, s in own.items() if copyable(n, s)]


def _basic(item: dict, target: CameraSession) -> Change:
    param = Param(item["key"][2:])
    value = item["value"]
    old = target.state.values.get(param)
    change = Change(target.config.id, item["key"], item["label"], format_value(param, old), item["text"], value)
    options = target.state.options.get(param)
    if param in target.state.unsupported or old is None:
        change.problem = "esta cámara no lo ofrece"
    elif old == value:
        change.same = True
    elif options and param in (Param.EI, Param.ND) and value not in options:
        change.problem = "ese valor no está disponible en esta cámara"
    elif options and param in (Param.WB, Param.TINT) and not options[0] <= value <= options[-1]:
        change.problem = "fuera del rango de esta cámara"
    return change


def _setting(item: dict, target: Setting | None, cid: str) -> Change:
    kind, value, wanted = item["kind"], item["value"], item["text"]
    change = Change(cid, item["key"], item["label"], "—", wanted, value)
    if target is None:
        change.problem = "esta cámara no tiene este ajuste o no deja cambiarlo ahora"
        return change
    change.old = target.display()
    if kind != target.kind:
        change.problem = "el ajuste es distinto en este modelo"
    elif kind == "enum":
        match = next((v for text, v in target.options if text == wanted), None)
        if match is None:
            change.problem = f"no ofrece «{wanted}»"
        else:
            change.value, change.same = match, match == target.value
    elif kind in ("int", "float") and ((target.min is not None and value < target.min)
                                       or (target.max is not None and value > target.max)):
        change.problem = "fuera del rango de esta cámara"
    else:
        change.same = value == target.value
    return change


def order(item: dict) -> tuple[int, int]:
    """Primero lo que cambia los límites del resto; los ajustes básicos, al final."""
    kind, name = item["key"].split(":", 1)
    if kind == "s":
        return (0, FIRST.index(name)) if name in FIRST else (1, 0)
    return 2, [p.value for p in BASIC].index(name)


def plan(items: list[dict], targets: list[CameraSession]) -> list[Change]:
    """Cambios (y motivos por los que alguno no se puede) para llevar `items` a cada cámara, en orden de envío."""
    out: list[Change] = []
    for target in targets:
        theirs = settings_of(target)
        for item in sorted(items, key=order):
            kind, name = item["key"].split(":", 1)
            if kind == "p":
                out.append(_basic(item, target))
            elif not EXCLUDED.search(name):  # un perfil editado a mano no puede tocar la red ni la identidad
                setting = theirs.get(name)
                out.append(_setting(item, setting if setting and not setting.sensitive else None, target.config.id))
    return out


def still_different(session: CameraSession, change: Change) -> bool:
    """Tras aplicar todo: ¿otro cambio ha vuelto a mover este valor?"""
    kind, name = change.key.split(":", 1)
    if kind == "p":
        return session.state.values.get(Param(name)) != change.value
    setting = settings_of(session).get(name)
    return setting is not None and setting.value != change.value
