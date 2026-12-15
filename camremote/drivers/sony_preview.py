"""Cómo muestra la web de la VENICE el valor de cada fila del menú (FM_PreviewFunction.js). Python puro.

Cada fila trae de la cámara su lista de atributos (nombres y valores del desplegable, o unidad,
decimales y márgenes de la barra). Aquí se aplica la misma conversión que hace su web. Lo que la
web calcula con otros datos que aquí no se leen se deja sin valor, nunca se inventa.
"""
from __future__ import annotations

# atributos de los desplegables (Const.PULLDOWN_ATTR_*)
NAME, VALUE = 0, 1
# atributos de las barras (Const.PROGRESSBAR_ATTR_*)
CONVERT, SHOW_BAR, MID_SHOW, SIGN, MIN_SIGN, MID_SIGN, MAX_SIGN = 1, 2, 3, 4, 5, 6, 7
MIN, MID, MAX = 8, 9, 10
DIGIT, DIGIT_MIN, DIGIT_MID, DIGIT_MAX = 13, 14, 15, 16
UNIT, UNIT_MIN, UNIT_MID, UNIT_MAX = 17, 18, 19, 20

UNITS = {0: "", 1: "V", 2: "min", 3: "%", 4: "/", 5: ":", 6: "-", 7: "dB", 8: "ISO", 9: "K", 10: "°C", 11: "H",
         12: "m", 13: "ft", 14: "feet", 15: "∞", 16: "inch", 17: "Ah", 18: "GB", 19: "P", 20: "Hz", 21: "ms",
         22: ".", 23: "+", 24: "-", 25: "±", 26: "mW"}

# Conversiones de FM_ViewConverter.js: 1 sin cambio, 3 (tensión de la fuente) entre 100, 11 y 29 sin cambio.
CONVERSIONS = {1: 1, 3: 100, 11: 1, 29: 1}

LISTS = {"PULLDOWN", "OUTPUT_FORMAT", "USER_FRAME_LINE_SETTING_FOR_PULLDOWN", "USER_FRAME_LINE_VARIABLE_ASPECT_TYPE"}
BARS = {"PROGRESSBAR", "ZEBRA_ITEM", "USER_BOX_PRESET_SCALING", "VF_MONITOR_PEAKING_LEVEL", "USER_FRAME_LINE_SETTING"}
RUN = {21, 22}     # tipos de fila que son un botón «Run» (Const.ITEM_TYPE_L3_FILE / EXECUTE)


def _int(raw) -> int | None:
    if isinstance(raw, dict):
        raw = next(iter(raw.values()), None)
    if isinstance(raw, bool):
        return int(raw)
    try:
        return int(float(str(raw)))
    except (TypeError, ValueError):
        return None


def _attr(attrs: list, ident: int):
    for a in attrs:
        if a[0] == ident:
            try:
                return int(a[1])
            except (TypeError, ValueError):
                return a[1]
    return None


def _shown(value, attrs: list, sign: int, digit: int, unit: int | None) -> str:
    """Valor con decimales, signo y unidad, como `getShowValue` más la unidad de `PROGRESSBAR`."""
    places = _attr(attrs, digit)
    number = float(value)
    text = f"{number / 10 ** places:.{places}f}" if places else str(int(number)) if number == int(number) else str(number)
    if _attr(attrs, sign):
        if float(text) > 0:
            text = UNITS[23] + text
        elif float(text) == 0:
            text = UNITS[25] + text
    suffix = UNITS.get(_attr(attrs, unit) or 0, "") if unit is not None else ""
    return text + suffix


def bar(row: dict, values: dict) -> dict | None:
    """Texto de la barra (valor, mínimo, medio y máximo) y posición del punto, de 0 a 1."""
    attrs = row.get("attrs") or []
    raw = _int(values.get((row.get("props") or [None])[0]))
    kind = _attr(attrs, CONVERT)
    divisor = 1 if kind is None or kind == 0 else CONVERSIONS.get(kind)   # sin tipo: la web no convierte
    if raw is None or divisor is None:   # conversión que la web de la cámara tampoco implementa: sin valor
        return None
    raw = raw / divisor if divisor != 1 else raw
    low, high = _attr(attrs, MIN), _attr(attrs, MAX)
    try:
        spot = (raw - low) / (high - low) if high != low else 0.0
    except TypeError:
        spot = 0.0
    edge = lambda key, sign, digit, unit: (
        _shown(_attr(attrs, key), attrs, sign, digit, unit) if isinstance(_attr(attrs, key), (int, float)) else "")
    return {"value": _shown(raw, attrs, SIGN, DIGIT, UNIT), "spot": min(1.0, max(0.0, spot)),
            "show": bool(_attr(attrs, SHOW_BAR)),   # algunas filas solo enseñan el valor, sin barra
            "min": edge(MIN, MIN_SIGN, DIGIT_MIN, UNIT_MIN), "mid": edge(MID, MID_SIGN, DIGIT_MID, UNIT_MID)
            if _attr(attrs, MID_SHOW) else "", "max": edge(MAX, MAX_SIGN, DIGIT_MAX, UNIT_MAX)}


def _name(attrs: list, number: int | None) -> str | None:
    last = None
    for ident, text, *_ in attrs:
        if ident == NAME:
            last = str(text)
        elif ident == VALUE and _int(text) == number and last is not None:
            return last
    return None


def text(row: dict, values: dict) -> str | None:
    """Lo que escribe la web en la casilla de valor de la fila, o None si no se sabe."""
    func, attrs = row.get("preview") or "", row.get("attrs") or []
    props = [p for p in row.get("props") or [] if p]
    raws = [values.get(p) for p in props]
    first = raws[0] if raws else None
    if func in LISTS or func == "PULLDOWN":
        for raw in raws:     # «Overlay» y «Frame Line» guardan el valor en la segunda propiedad
            if (name := _name(attrs, _int(raw))) is not None:
                return name
        return None
    if func in BARS:
        info = bar(row, values)
        return info["value"] if info else None
    if func == "CAMERAID_SETTING":
        n = _int(first)
        return chr(n) if n and 0 < n < 0x110000 else None
    if func == "TWO_DIGIT_CAMERAID_SETTING":
        n = _int(first)
        return None if n is None else chr((n >> 8) & 0xFF) + chr(n & 0xFF)
    if func == "REELNUM_SETTING":
        n = _int(first)
        return None if n is None else f"{n:03d}"[-3:]
    if func == "TIMECODE_SETTING":
        n = _int(first)
        return None if n is None else ":".join(f"{(n >> s) & 0xFF:02d}" for s in (24, 16, 8, 0))
    if func == "KEYBOARD":
        return "---" if first in (None, "") else str(first)
    if func == "ASPECT_RATIO_PIXELS":
        return "---" if first in (None, "") else str(first)
    if func == "SYNC_SHIFT":
        return "0(0.000 μs)" if _int(first) == 0 else None
    return None


def describe(row: dict, setting, values: dict) -> dict:
    """Cómo se pinta la fila: nav (lleva a otra pantalla), select (desplegable), button, bar o value."""
    if row.get("nav"):
        return {"kind": "nav"}
    if setting is not None:
        return {"kind": "select", "text": setting.display()}
    if row.get("type") in RUN:
        return {"kind": "button", "text": "Run"}
    if (row.get("preview") or "") in BARS:
        return {"kind": "bar", "bar": bar(row, values)}
    return {"kind": "value", "text": text(row, values) or "", "plain": row.get("type") == 16}
