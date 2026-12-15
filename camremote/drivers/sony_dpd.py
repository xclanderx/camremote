"""Descripción de propiedades de las cámaras Sony por PTP (respuesta de GetAllExtDevicePropInfo, versión 3).

Formato según libgphoto2 (camlibs/ptp2/ptp-pack.c, ptp_unpack_Sony_DPD). Python puro.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any

_INTS = {1: "b", 2: "B", 3: "h", 4: "H", 5: "i", 6: "I", 7: "q", 8: "Q"}
_STRING, _ARRAY = 0xFFFF, 0x4000


@dataclass
class Prop:
    code: int
    kind: int
    writable: bool
    state: int  # 0 desactivada, 1 activa, 2 solo se muestra
    current: Any
    values: list | None = None            # opciones que admite ahora
    range: tuple | None = None            # (mínimo, máximo, paso)

    @property
    def settable(self) -> bool:
        return self.writable and self.state == 1


class _Reader:
    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def num(self, fmt: str) -> int:
        value = struct.unpack_from("<" + fmt, self.data, self.pos)[0]
        self.pos += struct.calcsize("<" + fmt)
        return value

    def value(self, kind: int) -> Any:
        if kind in _INTS:
            return self.num(_INTS[kind])
        if kind == _STRING:
            n = self.num("B")
            text = self.data[self.pos:self.pos + 2 * n].decode("utf-16-le", "replace").rstrip("\0")
            self.pos += 2 * n
            return text
        if kind & _ARRAY and kind & ~_ARRAY in _INTS:
            return [self.num(_INTS[kind & ~_ARRAY]) for _ in range(self.num("I"))]
        raise ValueError(f"Tipo de dato desconocido: {kind:04x}")


def parse(blob: bytes) -> dict[int, Prop]:
    """{código: propiedad}. Se detiene en la primera entrada que no se entiende."""
    out: dict[int, Prop] = {}
    r = _Reader(blob)
    r.pos = 8  # número de entradas y un cero
    try:
        while r.pos + 6 < len(blob):
            code, kind, get_set, state = r.num("H"), r.num("H"), r.num("B"), r.num("B")
            r.value(kind)  # valor de fábrica
            prop = Prop(code, kind, bool(get_set), state, r.value(kind))
            form = r.num("B")
            if form == 1:
                prop.range = (r.value(kind), r.value(kind), r.value(kind))
            elif form == 2:
                prop.values = [r.value(kind) for _ in range(r.num("H"))]
                # las cámaras recientes añaden una segunda lista (las disponibles ahora); la siguiente
                # propiedad empezaría por un código 0x5xxx o 0xDxxx, así que un número pequeño es su tamaño
                if r.pos + 2 <= len(blob) and struct.unpack_from("<H", blob, r.pos)[0] < 0x200:
                    prop.values = [r.value(kind) for _ in range(r.num("H"))]
            out[code] = prop
    except (struct.error, ValueError):
        pass
    return out
