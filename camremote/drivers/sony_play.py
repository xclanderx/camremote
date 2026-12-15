"""Pantalla PLAYER de la VENICE: lo que enseña su web en Play.* y qué botones deja pulsar.

Las reglas salen de los scripts de la propia cámara (View/Play/*.js y Converter/*.js): el icono de
estado (PlayStatusView), qué botones están activos (PlayControl) y cómo se escribe el número de clip
(ClipInfoView). Python puro: no depende de la interfaz.
"""
from __future__ import annotations

from typing import Any

ICON = "venice_outside_icon_play_{}_web.png"


def _clean(value: Any) -> Any:
    return value.replace("\x00", "").strip() if isinstance(value, str) else value


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def keys(spec: dict) -> list[str]:
    """Propiedades que hay que leer para pintar la pantalla."""
    return list(dict.fromkeys(spec["keys"].values()))


def status_icon(playing: bool, speed: float | None, playable: bool) -> str | None:
    """Icono pequeño de estado, igual que PlayStatusView.js."""
    if not playing:
        return None
    if not playable:
        return ICON.format("playng")
    n = round(speed or 0)
    if n == 0:
        return ICON.format("pause_small")
    if n == 1:
        return ICON.format("play_small")
    return ICON.format(f"ffwd_x{n}_small") if n > 0 else ICON.format(f"frev_x{-n}_small")


def button_icon(name: str, enabled: bool) -> str:
    return ICON.format(f"{name}_large_{'normal' if enabled else 'disable'}")


def enabled_buttons(spec: dict, playing: bool, playable: bool) -> dict[str, bool]:
    """PlayControl.js: en la lista de clips solo valen Play (si se puede), Prev y Next; reproduciendo, todos."""
    ids = [b["id"] for b in spec["buttons"]]
    if playing:
        return dict.fromkeys(ids, True)
    return {i: (playable if i == "PlayPause" else i in ("Prev", "Next")) for i in ids}


def format_text(codec: Any, width: Any, height: Any, bitrate: Any) -> str:
    """Formato del clip con lo que informa la cámara; vacío si no lo sabe."""
    parts = []
    codec = _clean(codec)
    if codec and codec != "Unknown":
        parts.append(str(codec))
    w, h = _num(width), _num(height)
    if w and h:
        parts.append(f"{int(w)}x{int(h)}")
    return " ".join(parts)


def media(spec_slots: dict[str, str], storage: Any, protected: Any) -> dict | None:
    """Tarjeta que se reproduce: {type, slot, protect}."""
    players = storage.get("player") if isinstance(storage, dict) else None
    if not players:
        return None
    name = spec_slots.get(players[0])
    if not name or " " not in name:
        return None
    kind, slot = name.split(" ", 1)
    locked = protected.get(players[0]) if isinstance(protected, dict) else False
    return {"type": kind, "slot": slot, "protect": bool(locked)}


def screen(spec: dict, values: dict[str, Any], slots: dict[str, str], timecode: str | None) -> dict:
    """Todo lo que enseña la pantalla PLAYER en este momento."""
    k = spec["keys"]
    get = lambda name: values.get(k[name])  # noqa: E731
    total = int(_num(get("total")) or 0)
    position = int(_num(get("position")) or 0)
    status = get("status")
    playing = status == spec["playing"]
    playable = bool(get("playable"))
    fps = _clean(get("fps"))
    has_clips = total > 0
    return {
        "has_clips": has_clips,
        "clip": _clean(get("clip")) or "",
        "number": f"{position:03d}" if has_clips else "",
        "total": f"{total:03d}" if has_clips else "",
        "fps": "" if fps in (None, "", "Unknown") else str(fps),
        "format": format_text(get("codec"), get("width"), get("height"), get("bitrate")),
        "playing": playing,
        "icon": status_icon(playing, _num(get("speed")), playable) if has_clips else None,
        "percent": min(100.0, max(0.0, _num(get("percent")) or 0.0)),
        "buttons": enabled_buttons(spec, playing, playable and has_clips),
        "media": media(slots, get("storage"), get("write_protected")),
        "protected": bool(get("protected")),
        "subclip": bool(get("subclip")),
        "flag": None if get("flag") in (None, "ClipFlagNone") else str(get("flag")),
        "mode": _clean(get("mode")),
        "timecode": timecode or "",
        "status": status,
    }
