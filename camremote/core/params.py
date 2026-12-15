"""Parámetros de cámara comunes a todas las marcas.

Este módulo es Python puro (sin dependencias) para que funcione igual en
Windows, macOS, Linux, Android e iOS.
"""
from __future__ import annotations

import enum
from dataclasses import dataclass


class Param(str, enum.Enum):
    # Ajustables
    FPS = "fps"
    SHUTTER = "shutter"        # ángulo de obturador en grados
    EI = "ei"                  # Exposure Index / ISO
    WB = "wb"                  # temperatura de color en Kelvin
    TINT = "tint"              # tinte (+/- CC)
    ND = "nd"                  # filtro ND interno
    # Solo lectura (estado)
    REC = "rec"
    TIMECODE = "timecode"
    CLIP = "clip"
    MEDIA = "media"            # minutos restantes en la tarjeta
    BATTERY = "battery"        # voltios
    TEMP = "temp"              # temperatura del sensor/cámara, °C


@dataclass(frozen=True)
class ParamInfo:
    label: str
    unit: str = ""
    settable: bool = True


PARAM_INFO: dict[Param, ParamInfo] = {
    Param.FPS: ParamInfo("FPS", "fps"),
    Param.SHUTTER: ParamInfo("Shutter", "°"),
    Param.EI: ParamInfo("EI / ISO"),
    Param.WB: ParamInfo("White Balance", "K"),
    Param.TINT: ParamInfo("Tint", "CC"),
    Param.ND: ParamInfo("ND"),
    Param.REC: ParamInfo("REC", settable=False),
    Param.TIMECODE: ParamInfo("Timecode", settable=False),
    Param.CLIP: ParamInfo("Clip", settable=False),
    Param.MEDIA: ParamInfo("Media", "min", settable=False),
    Param.BATTERY: ParamInfo("Batería", "V", settable=False),
    Param.TEMP: ParamInfo("Temp", "°C", settable=False),
}

SETTABLE = [p for p, i in PARAM_INFO.items() if i.settable]


def format_value(param: Param, value) -> str:
    if value is None:
        return "—"
    info = PARAM_INFO[param]
    if param == Param.SHUTTER and isinstance(value, str) and "/" in value:
        return value  # velocidad (1/48), no ángulo
    if param == Param.TINT and isinstance(value, (int, float)):
        return f"{value:+g}"
    if param == Param.ND and value in (0, "0", "CLEAR", "Clear"):
        return "Clear"
    if isinstance(value, float):
        value = f"{value:g}"
    return f"{value}{(' ' + info.unit) if info.unit and info.unit not in '°' else info.unit}"
