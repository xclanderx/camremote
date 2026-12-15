"""Qué filas del menú enseña la web de la VENICE según el estado de la cámara. Python puro.

La web decide la visibilidad con reglas en su JavaScript (FM_NotifyFunction.js): según el valor de
una propiedad, un ajuste se muestra u oculta (por ejemplo, «Camera ID» de una cifra o de dos). Aquí
están esas mismas reglas, con las constantes de su Const.js. Si no se conoce el valor de la
propiedad, la fila queda como en el menú de la cámara (visible).
"""
from __future__ import annotations

import re

VARIABLE, PRESET, USER_FILE = 0, 1, 2     # Const.VARIABLE / PRESET / USER_FILE
TWO_DIGIT_OFF = 0                         # Const.TWO_DIGIT_CAMERAID_OFF
MONITOR_CH1_CH2 = 0                       # Const.AUDIOMONITORCH1_CH2
PAINT_ON = 1                              # Const.PAINT_CONTROL_VALUE_ON

# La cámara da por sí misma si estos ajustes se ven: propiedad «<nombre>.Visiable».
VISIBLE_PROPERTY = {
    "L3_AXS_MAIN_REC_FORMAT": "AxsMainRecFormat.Visiable",
    "L3_SXS_OUTPUT_DE_SQUEEZE": "SxsOutputDeSqueeze.Visiable",
    "L3_EXTENSION_SYSTEM_LEVEL_GAUGE_ADJUST": "ExtensionSystemLevelGaugeAdjust.Visiable",
    "L3_EXTENSION_SYSTEM_LEVEL_GAUGE_RESET": "ExtensionSystemLevelGaugeReset.Visiable",
    "L3_EXTENSION_SYSTEM_MINI_LEVEL_GAUGE_ADJUST": "ExtensionSystemMiniLevelGaugeAdjust.Visiable",
    "L3_EXTENSION_SYSTEM_MINI_LEVEL_GAUGE_RESET": "ExtensionSystemMiniLevelGaugeReset.Visiable",
    "L3_PL_LENS_DATA_INPUT": "PlLensDataInput.Visiable",
}

# nombre de la web de cada clave -> el ajuste que la lleva (para pedirlas a la cámara)
KEYS = ("PAINT_CONTROL_ONOFF", "CLIPNAMING_CAMERAID_TWO_DIGIT_ONOFF", "SW_AUDIO_MONITORCH",
        "USER_BOX_SELECT", "USER_BOX_2_SELECT",
        "MARKER_USER_BOX_1_USER_FILE_SELECT", "MARKER_USER_BOX_2_USER_FILE_SELECT")

_FILE = re.compile(r"^L3_USER_BOX(_2)?_USER_FILE_(\d+)_")


def properties(senders: dict[str, str], prefix: str = "P.System.Menu.") -> list[str]:
    """Propiedades de la cámara que hay que leer para aplicar las reglas."""
    found = [senders[k] for k in KEYS if k in senders]
    return found + [prefix + p for p in VISIBLE_PROPERTY.values()]


def _number(raw) -> int | None:
    if isinstance(raw, dict):
        raw = next(iter(raw.values()), None)
    if isinstance(raw, bool):
        return int(raw)
    try:
        return int(float(str(raw)))
    except (TypeError, ValueError):
        return None


def shown(item: str, notify: str, senders: dict[str, str], values: dict, prefix: str = "P.System.Menu.") -> bool:
    """¿Enseña la web esta fila ahora? `item` es el identificador del nodo y `notify` su regla."""
    def val(key: str) -> int | None:
        return _number(values.get(senders.get(key, ""))) if key in senders else None

    if item in VISIBLE_PROPERTY:
        flag = _number(values.get(prefix + VISIBLE_PROPERTY[item]))
        return True if flag is None else bool(flag)
    if notify == "CAMID_SETTING":
        two = val("CLIPNAMING_CAMERAID_TWO_DIGIT_ONOFF")
        if two is not None:
            return (two == TWO_DIGIT_OFF) == (item == "L3_CAMERAID")
    elif notify == "AUDIO_MONITOR_CH":
        channel = val("SW_AUDIO_MONITORCH")
        if channel is not None:
            return (channel == MONITOR_CH1_CH2) == (item == "L3_MONITOR_CH12")
    elif notify == "SDR_GAIN":
        paint = val("PAINT_CONTROL_ONOFF")
        if paint is not None:
            return paint != 0
    elif notify == "REMOTE_CONTROL_ENABLE":
        paint = val("PAINT_CONTROL_ONOFF")
        if paint is not None:
            return paint != PAINT_ON
    elif notify.startswith("USER_BOX_") or notify in ("ASPECT_RATIO_PIXELS", "USER_BOX_FRAME_LINE_FILE_SETTING",
                                                      "USER_FILE_ASPECT_RATIO_PIXELS"):
        return _user_box(item, notify, val)
    return True


def _user_box(item: str, notify: str, val) -> bool:
    second = item.startswith("L3_USER_BOX_2_") or notify.startswith("USER_BOX_2") or item == "L3_ASPECT_RATIO_PIXELS_2"
    choice = val("USER_BOX_2_SELECT" if second else "USER_BOX_SELECT")
    if choice is None:
        return True
    if notify in ("USER_BOX_1_PRESET", "USER_BOX_2_PRESET"):
        return choice == PRESET
    if notify in ("USER_BOX_1_VARIABLE", "USER_BOX_2_VARIABLE",
                  "USER_BOX_1_VARIABLE_ASPECT_TYPE", "USER_BOX_2_VARIABLE_ASPECT_TYPE"):
        return choice == VARIABLE
    if notify in ("USER_BOX_1_VARIABLE_PRESET", "USER_BOX_2_VARIABLE_PRESET", "ASPECT_RATIO_PIXELS"):
        return choice != USER_FILE
    if notify in ("USER_BOX_FRAME_LINE_FILE_SETTING", "USER_FILE_ASPECT_RATIO_PIXELS"):
        match = _FILE.match(item)
        if choice != USER_FILE or not match:
            return False
        number = val("MARKER_USER_BOX_2_USER_FILE_SELECT" if match.group(1) else "MARKER_USER_BOX_1_USER_FILE_SELECT")
        return number is None or number == int(match.group(2))
    return True


def page_shown(item: str, notify: str, senders: dict[str, str], values: dict) -> bool:
    """Las páginas completas también se ocultan (p. ej. «User Gamma» con el control de paint apagado)."""
    if notify == "PAINT_MENU" and item == "L2_USER_GAMMA" and "PAINT_CONTROL_ONOFF" in senders:
        paint = _number(values.get(senders["PAINT_CONTROL_ONOFF"]))
        return paint is None or paint != 0
    return True
