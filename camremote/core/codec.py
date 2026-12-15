"""Codec binario genérico dirigido por tablas (JSON).

El formato exacto de cada protocolo (cabecera, códigos, IDs de variable) vive
en camremote/protocols/*.json, no en el código. Así, completar o corregir un
protocolo es editar datos y no hace falta tocar Python.
"""
from __future__ import annotations

import struct
from typing import Any

_FMT = {
    "u8": ">B", "i8": ">b",
    "u16be": ">H", "i16be": ">h", "u16le": "<H",
    "u32be": ">I", "i32be": ">i", "u32le": "<I",
    "f32be": ">f", "f32le": "<f",
}


def encode_value(vtype: str, value: Any) -> bytes:
    if vtype == "string":
        raw = str(value).encode("utf-8")
        return struct.pack(">H", len(raw)) + raw
    if vtype == "bool":
        return struct.pack(">B", 1 if value else 0)
    if vtype.startswith("fixed"):  # fixedN_u32be: valor * N como entero
        mult, base = vtype[5:].split("_", 1)
        return struct.pack(_FMT[base], int(round(float(value) * int(mult))))
    return struct.pack(_FMT[vtype], value)


def decode_value(vtype: str, data: bytes, offset: int = 0) -> tuple[Any, int]:
    if vtype == "string":
        (n,) = struct.unpack_from(">H", data, offset)
        s = data[offset + 2: offset + 2 + n].decode("utf-8", "replace")
        return s, offset + 2 + n
    if vtype == "bool":
        return bool(data[offset]), offset + 1
    if vtype.startswith("fixed"):
        mult, base = vtype[5:].split("_", 1)
        fmt = _FMT[base]
        (v,) = struct.unpack_from(fmt, data, offset)
        return v / int(mult), offset + struct.calcsize(fmt)
    fmt = _FMT[vtype]
    (v,) = struct.unpack_from(fmt, data, offset)
    return v, offset + struct.calcsize(fmt)


class FrameCodec:
    """Cabecera definida en JSON: lista de campos {name, type}; uno se llama 'length'."""

    def __init__(self, framing: dict):
        self.fields: list[dict] = framing["header"]
        self.length_includes_header: bool = framing.get("length_includes_header", True)
        self.header_size = sum(struct.calcsize(_FMT[f["type"]]) for f in self.fields)

    def pack(self, payload: bytes, **header: int) -> bytes:
        total = len(payload) + (self.header_size if self.length_includes_header else 0)
        out = b""
        for f in self.fields:
            v = total if f["name"] == "length" else header.get(f["name"], 0)
            out += struct.pack(_FMT[f["type"]], v)
        return out + payload

    def unpack_header(self, data: bytes) -> dict:
        res, off = {}, 0
        for f in self.fields:
            res[f["name"]], off = decode_value(f["type"], data, off)
        return res

    def payload_len(self, header: dict) -> int:
        n = header["length"]
        return n - self.header_size if self.length_includes_header else n
