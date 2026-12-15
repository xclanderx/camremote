"""Descripción de los ajustes ARRI, leída como texto del script que sirve la cámara.

La cámara dice en all.cgi qué variables se pueden escribir (readonly=0), su
tipo y sus límites. El script aporta lo que falta: a qué lista de valores
pertenece cada variable y los rótulos oficiales en inglés.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..core.driver import Setting

_DEF = re.compile(r'\b\w\.(\w+)=\s*\{\s*name:\s*"\1"(.{0,400}?)\}[;,)]', re.S)
_CHARS = re.compile(r'[,{]\s*(\w+)\s*:\s*"(\w+)"\s*\.split\(""\)')  # letras: Character:"ABC…".split("")
_TABLE = re.compile(r'[,{]\s*(\w+)\s*:\s*(?:"([\w ]+)"\s*\.split\(" "\)|\[\s*((?:"\w+"\s*,?\s*)+)\])')
_ENUM_TEXT = re.compile(r'\.en(?:\.(ENUM_\w+)|\["(ENUM_[^"]+)"\])="((?:[^"\\]|\\.){0,80})"')

GROUPS = (  # (prefijo de la variable, grupo)
    (r"Sensor|Shutter|ExposureIndex|Exposure|FPS|ND|WB|Iris", "Imagen y exposición"),
    (r"Recording|Rec|PreRec|Project|Reel|Clip|Anamorph", "Grabación"),
    (r"Card|Media|USB", "Soportes"),
    (r"Look|Texture|Color|CDL|Frameline", "Look y encuadre"),
    (r"EVF|VF", "Visor"),
    (r"SDI|Monitor|FalseColor|Peaking|Zebra|Overlay|Magnification", "Monitorado"),
    (r"Audio", "Audio"),
    (r"TC|Time|Sync|Genlock", "Timecode y sincronía"),
    (r"Lens|LDS|LDA|Focus|LBUS|Wrs", "Óptica y motores"),
    (r"User|Switch|Button|GPIO", "Botones de usuario"),
    (r"Network|WLan|Wlan|CAP|Ethernet", "Red"),
    (r"System|Fan|Power|Bat|Tally|Camera|License", "Sistema"),
)
KINDS = {"bool": "bool", "int": "int", "float": "float", "enumint": "enum", "string": "str"}


def parse_command(script: str, tag: str, action: str, last: bool = False) -> str | None:
    """Identificador de una orden sin parámetros en el script `tag`. Si la web la envía desde varios
    sitios con identificadores distintos, solo se acepta cuando el protocolo pide el último (`last`)."""
    found = list(dict.fromkeys(re.findall(
        rf'\.push\("(_[\w-]+)"\);\s*\w+\.push\("{re.escape(tag)}"\);\s*\w+\.publishSysCmd\("{action}"', script)))
    return found[-1] if found and (last or len(found) == 1) else None


def parse_playback(script: str) -> dict[str, str]:
    """Identificadores de las órdenes de reproducción (Prepare, Go, Stop, End, Prev, Next) del script
    Behavior_Playback. Solo se acepta una orden si su identificador es único."""
    out: dict[str, str] = {}
    for key, name in (("Prepare", "PlayBackPrepare"), ("Go", "PlayBackGo"),
                      ("Stop", "PlayBackStop"), ("End", "PlayBackEnd")):
        ids = set()
        for m in re.finditer(rf'publishSysCmd\("{name}"', script):
            found = re.findall(r'\w\.push\("(_[\w-]{10,})"\)', script[max(0, m.start() - 700):m.start()])
            if found:
                ids.add(found[-1])
        if len(ids) == 1:
            out[key] = ids.pop()
    skips: dict[str, set[str]] = {}
    for ident, step in re.findall(
            r'\.push\("(_[\w-]+)"\);\s*\w+\.push\((-?1)\);\s*\w+\.push\("Behavior_Playback"\);\s*'
            r'\w+\.publishSysCmd\("PlayBackSkipClip"', script):
        skips.setdefault(step, set()).add(ident)
    for key, step in (("Prev", "-1"), ("Next", "1")):
        if len(skips.get(step, ())) == 1:
            out[key] = next(iter(skips[step]))
    return out


def humanize(name: str) -> str:
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|_", " ", name)
    return " ".join(words.split())


def group_of(name: str) -> str:
    return next((group for prefix, group in GROUPS if re.match(prefix, name)), "Otros")


@dataclass
class Meta:
    types: dict[str, str] = field(default_factory=dict)        # variable -> tipo
    local: set[str] = field(default_factory=set)               # internas de la web: no se escriben
    tables: dict[str, list[str]] = field(default_factory=dict)  # tipo -> valores
    texts: dict[str, str] = field(default_factory=dict)        # ENUM_tipo_valor -> rótulo

    @classmethod
    def parse(cls, script: str) -> "Meta":
        meta = cls()
        for m in _DEF.finditer(script):
            name, body = m.group(1), m.group(2).split("};")[0]
            if t := re.search(r'\btype:\s*"([\w\[\]]+)"', body):
                meta.types[name] = t.group(1)
            if re.search(r"\blocal:\s*!0", body):
                meta.local.add(name)
        wanted = set(meta.types.values())
        for m in _TABLE.finditer(script):
            if m.group(1) in wanted and m.group(1) not in meta.tables:
                meta.tables[m.group(1)] = (m.group(2).split(" ") if m.group(2)
                                           else re.findall(r'"(\w+)"', m.group(3)))
        for m in _CHARS.finditer(script):
            if m.group(1) in wanted:
                meta.tables.setdefault(m.group(1), list(m.group(2)))
        for m in _ENUM_TEXT.finditer(script):
            meta.texts[m.group(1) or m.group(2)] = re.sub(
                r"\\u([0-9a-fA-F]{4})", lambda u: chr(int(u.group(1), 16)), m.group(3)).replace('\\"', '"')
        return meta

    def label(self, type_name: str, token: str) -> str:
        text = self.texts.get(f"ENUM_{type_name}_{token}")
        return text or humanize(token.capitalize() if type_name == "Color" else token)


def build_settings(variables: dict, meta: Meta, sensitive: str) -> list[Setting]:
    out = []
    for name, entry in variables.items():
        kind = KINDS.get(entry.get("type"))
        if (not kind or entry.get("readonly") != 0 or name.startswith("_") or name in meta.local
                or name.endswith(("_Local", "_Temp")) or re.search("password|passwd", name, re.I)):
            continue
        s = Setting(name, humanize(name), group_of(name), kind, entry.get("value"),
                    sensitive=bool(re.search(sensitive, name)))
        if kind == "enum":
            type_name = meta.types.get(name, "")
            table = meta.tables.get(type_name)
            if not table:
                continue  # sin lista de valores no se ofrece
            props = entry.get("properties")
            current = entry.get("value")
            for i, token in enumerate(table):
                allowed = not isinstance(props, list) or (i < len(props) and props[i] & 3 == 3)
                if allowed or i == current:
                    s.options.append((meta.label(type_name, token), i))
        elif kind in ("int", "float"):
            lo, hi = entry.get("min"), entry.get("max")
            s.min = lo if isinstance(lo, (int, float)) and abs(lo) < 2e9 else None
            s.max = hi if isinstance(hi, (int, float)) and abs(hi) < 2e9 else None
        out.append(s)
    return sorted(out, key=lambda s: (s.group, s.label))
