"""Funciones de la VENICE que su web no envía como un ajuste simple: look y LUT de cada salida,
Base ISO, modo de time code, Imager Mode y cadencia de proyecto.

Las propiedades salen de `protocols/sony_web.json` (sección `extra`); los valores que admite cada
lista los declara la cámara, y los nombres se leen de los ficheros de su propia web. Python puro.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from ..core.driver import Setting
from . import sony_menu

PREFIX = "x:"
MENU_PATH = "/Common/javascript/View/FullMenu/WebMenu.js"
_MODE = re.compile(r"Const\.IMAGER_MODE_DISP_\w+\s*=\s*\[\s*(\d+),\s*(\d+),\s*'([^']*)',\s*'([\d.]+)',\s*'([\d.]+)',"
                   r"\s*(true|false),\s*'([^']*)'")


@dataclass
class Change:
    writes: list                       # cuerpos de Property.SetValue, en orden
    keys: list                         # propiedades que hay que releer
    applied: Callable[[dict], bool]
    timeout: float | None = None
    reconfigures: bool = False         # la cámara deja de responder mientras lo aplica
    settle: float = 0.0                # segundos seguidos que debe mantenerse para darlo por hecho


def _part(value: Any, name: str = "main") -> Any:
    return value.get(name) if isinstance(value, dict) else value


def parse_menu_lists(script: str, nodes: dict[str, str]) -> dict[str, tuple]:
    """{id: (número del menú, {posición: (valor que se envía, nombre)})} de los nodos pedidos."""
    wanted = {node: ident for ident, node in nodes.items()}
    out: dict[str, tuple] = {}

    def walk(node):
        if not isinstance(node, sony_menu._Node) or node.kind != "MenuNode" or len(node) < 16:
            return
        if node[1] in wanted:
            values, names = {}, {}
            for a in node[4]:
                if not (isinstance(a, sony_menu._Node) and len(a) >= 3):
                    continue
                index = a[3] if len(a) > 3 else 0
                if a[0] == 1:
                    values[index] = str(a[1])
                elif a[0] == sony_menu.ATTR_NAME_EN or (a[0] == 0 and index not in names):
                    names[index] = " ".join(str(a[1]).split())
            out[wanted[node[1]]] = (node[2], {i: (v, names[i]) for i, v in values.items() if i in names})
        for child in node[3]:
            walk(child)

    walk(sony_menu.parse_tree(script))
    return out


def plain_mode(name: str) -> str:
    """El mismo modo se rotula distinto en el menú y en las constantes: se comparan sin adornos."""
    name = name.replace("Surround View", "SV")
    return " ".join(re.sub(r"\(?\b(FF|S35)\b\)?", " ", name).split())


class Extra:
    def __init__(self, spec: dict | None):
        self.spec = spec or {}
        self.menu: dict[str, tuple] = {}
        self.modes: list[tuple] = []  # (ancho, alto, aspecto ancho, aspecto alto, surround, nombre)

    def load(self, get: Callable[[str], str]) -> None:
        lists = self.spec.get("menu_lists")
        if not lists:
            return
        self.menu = parse_menu_lists(get(MENU_PATH), {i: s["node"] for i, s in lists["items"].items()})
        self.modes = [(int(w), int(h), float(aw), float(ah), sv == "true", name)
                      for w, h, squeeze, aw, ah, sv, name in _MODE.findall(get(self.spec["const"]))
                      if squeeze == "None"]

    def keys(self) -> list[str]:
        if not self.spec:
            return []
        keys = [s["key"] for s in self.spec["cam_lists"]]
        keys += [self.spec["base_iso"]["key"], self.spec["tc_mode"]["read"], "System.Frequency"]
        return list(dict.fromkeys(keys + self.spec["format_keys"]))

    def list_keys(self) -> list[str]:
        if not self.spec:
            return []
        return [s["list"] for s in self.spec["cam_lists"]] + [s["list"] for s in self.spec["menu_lists"]["items"].values()]

    # ------------------------------------------------------------ lectura
    def _mode_now(self, values: dict) -> str | None:
        w, h, aw, ah, sv = (_part(values.get(k)) for k in self.spec["format_keys"])
        try:
            found = next((m for m in self.modes if m[0] == w and m[1] == h and abs(m[2] - aw) < 0.011
                          and abs(m[3] - ah) < 0.011 and m[4] == bool(sv)), None)
        except TypeError:
            return None
        return plain_mode(found[5]) if found else None

    def _position_now(self, ident: str, values: dict) -> str | None:
        """Posición en la lista del menú de lo que la cámara tiene puesto ahora."""
        entries = self.menu.get(ident, (0, {}))[1]
        if ident == "imager_mode":
            now = self._mode_now(values)
            return next((str(i) for i, (_, name) in entries.items() if plain_mode(name) == now), None)
        rate = values.get("System.Frequency")
        if not isinstance(rate, (int, float)):
            return None
        return next((str(i) for i, (_, name) in entries.items() if abs(float(name) - rate) < 0.006), None)

    def settings(self, values: dict, lists: dict) -> list[Setting]:
        if not self.spec:
            return []
        out: list[Setting] = []
        for ident, item in self.spec["menu_lists"]["items"].items():
            entries = self.menu.get(ident, (0, {}))[1]
            offered = [int(x) for x in lists.get(item["list"], []) if str(x).isdigit()]
            options = [(entries[i][1], str(i)) for i in offered if i in entries]
            if options:
                out.append(Setting(PREFIX + ident, item["label"], "Project", "enum",
                                   self._position_now(ident, values), options, sensitive=True))
        iso = self.spec["base_iso"]
        if pair := next((p for p in iso["pairs"] if values.get(iso["key"]) in p), None):
            out.append(Setting(PREFIX + "base_iso", "Base ISO", "Shooting", "enum", values[iso["key"]],
                               [(v, v) for v in pair], sensitive=True))
        tc = self.spec["tc_mode"]
        if values.get(tc["read"]) is not None:
            out.append(Setting(PREFIX + "tc_mode", "Modo de time code", "TC/Media", "enum", str(values[tc["read"]]),
                               [(o[0], o[1]) for o in tc["options"]], sensitive=True))
        for item in self.spec["cam_lists"]:
            now = _part(values.get(item["key"]), item["field"])
            offered = [str(v) for v in lists.get(item["list"], [])]
            if now is not None and offered:
                out.append(Setting(PREFIX + item["id"], item["label"], item["group"], "enum", str(now),
                                   [(v, v) for v in offered]))
        return out

    def replaced(self, values: dict) -> set:
        """Entradas del menú simple que ya se ofrecen aquí."""
        iso = self.spec.get("base_iso")
        if iso and any(values.get(iso["key"]) in p for p in iso["pairs"]):
            return {iso["replaces"]}
        return set()

    # ------------------------------------------------------------ cambios
    def change(self, name: str, value: str, values: dict | None = None) -> Change:
        ident = name[len(PREFIX):]
        slow = self.spec.get("slow", {}).get(ident)
        lists = self.spec["menu_lists"]
        if ident in lists["items"]:
            number, entries = self.menu[ident]
            keys = self.spec["format_keys"] if ident == "imager_mode" else ["System.Frequency"]
            width = self.spec["format_keys"][0]  # vale 0 mientras la cámara se reconfigura
            status = self.spec["status_key"]
            before = _part((values or {}).get(status))

            def ready(now):
                # la cámara anuncia el valor nuevo varios segundos antes de reiniciar su imagen
                return (bool(_part(now.get(width))) and self._position_now(ident, now) == value
                        and (before is None or _part(now.get(status)) == before))

            return Change([{lists["key"]: f"{number},{entries[int(value)][0]}"}],
                          list(dict.fromkeys(keys + [width, status])), ready, slow,
                          reconfigures=True, settle=self.spec["settle"])
        if ident == "base_iso":
            key = self.spec["base_iso"]["key"]
            return Change([{key: value}], [key], lambda now: now.get(key) == value, slow)
        if ident == "tc_mode":
            tc = self.spec["tc_mode"]
            _, _, mode, run = next(o for o in tc["options"] if o[1] == value)
            return Change([{tc["mode"]: mode}, {tc["run"]: run}], [tc["read"]],
                          lambda now: str(now.get(tc["read"])) == value, slow)
        item = next(s for s in self.spec["cam_lists"] if s["id"] == ident)
        return Change([{item["key"]: {item["field"]: value}}], [item["key"]],
                      lambda now: _part(now.get(item["key"]), item["field"]) == value, slow)
