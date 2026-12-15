"""Pantalla principal de cámara, con la disposición de las pantallas originales.

ARRI: reproduce la distribución y los colores de la pantalla de inicio que sirve
la propia cámara (FPS · TC · Shutter arriba, estado, datos en gris claro y
EI · ND · WB abajo). Sony: aproximación al visor de VENICE (negro y ámbar); su
web remota aún no se ha podido copiar.
"""
from __future__ import annotations

from dataclasses import dataclass

import flet as ft

from ..core.params import Param, format_value
from .widgets import letter_badge, model_logo


@dataclass(frozen=True)
class Skin:
    frame: str; cell: str; line: str; label: str; value: str
    info_bg: str; info_label: str; info_value: str
    idle: str; idle_text: str; accent: str; top: tuple; bottom: tuple


SKINS = {
    "arri": Skin("#000000", "#282828", "#000000", "#FFFFFF", "#FFFFFF",
                 "#DEDEDE", "#6A6A6A", "#282828", "#484848", "#FFFFFF", "#005CA5",
                 (Param.FPS, Param.TIMECODE, Param.SHUTTER), (Param.EI, Param.ND, Param.WB, Param.TINT)),
    "sony": Skin("#000000", "#0E0E0E", "#3A3A3A", "#B5B5B5", "#FFFFFF",
                 "#161616", "#8C8C8C", "#F2A900", "#222222", "#F2A900", "#F2A900",
                 (Param.FPS, Param.EI, Param.SHUTTER), (Param.ND, Param.WB, Param.TINT, Param.TIMECODE)),
    "red": Skin("#000000", "#111111", "#2A2A2A", "#A8A8A8", "#FFFFFF",
                "#161616", "#8C8C8C", "#E4002B", "#1E1E1E", "#E4002B", "#E4002B",
                (Param.FPS, Param.SHUTTER, Param.EI), (Param.ND, Param.WB, Param.TINT, Param.TIMECODE)),
    "canon": Skin("#000000", "#101010", "#303030", "#B0B0B0", "#FFFFFF",
                  "#161616", "#8C8C8C", "#CC0000", "#1E1E1E", "#CC0000", "#CC0000",
                  (Param.FPS, Param.SHUTTER, Param.EI), (Param.ND, Param.WB, Param.TINT, Param.TIMECODE)),
    "pixboom": Skin("#000000", "#101010", "#303030", "#B0B0B0", "#FFFFFF",
                    "#161616", "#8C8C8C", "#00A3E0", "#1E1E1E", "#00A3E0", "#00A3E0",
                    (Param.FPS, Param.SHUTTER, Param.EI), (Param.ND, Param.WB, Param.TINT, Param.TIMECODE)),
}
TITLES ={Param.FPS: "FPS", Param.TIMECODE: "TC", Param.SHUTTER: "SHUTTER", Param.EI: "EI",
          Param.ND: "ND", Param.WB: "WB", Param.TINT: "CC"}
INFO = ((Param.CLIP, "CLIP"), (Param.MEDIA, "TARJETA"), (Param.BATTERY, "BAT"), (Param.TEMP, "TEMP"))


def _text(p: Param, value) -> str:
    if p == Param.TIMECODE:
        return value or "--:--:--:--"
    if value is None:
        return "—"
    if p == Param.FPS:
        return f"{value:.3f}" if isinstance(value, (int, float)) else str(value)
    if p in (Param.SHUTTER, Param.TINT, Param.ND):
        return format_value(p, value)
    if p == Param.WB:
        return f"{value}K"
    return str(value)


screen_text = _text

# caracteres que puede llegar a ocupar cada cifra grande
_CHARS = {Param.FPS: 6.0, Param.TIMECODE: 11.0, Param.SHUTTER: 6.0, Param.EI: 5.0, Param.ND: 5.0,
          Param.WB: 6.0, Param.TINT: 4.0}
_EXPAND = {Param.TIMECODE: 3}


def value_size(p: Param, row: tuple, width: float) -> float:
    """Tamaño de letra para que la cifra quepa en su casilla con el ancho disponible."""
    cell = width * _EXPAND.get(p, 2) / sum(_EXPAND.get(q, 2) for q in row)
    return max(13.0, min(40.0, (cell - 18) / (_CHARS[p] * 0.58)))


def camera_screen(app, sess, brand_id: str, brand_name: str) -> ft.Control:
    skin = SKINS.get(brand_id, SKINS["sony"])
    st, cid, narrow = sess.state, sess.config.id, app.narrow
    model = app._model(sess.config)
    rec = bool(st.values.get(Param.REC))
    width = (app.page.width or 1280) - (28 if narrow else 330 + 48) - 20  # hueco real de la pantalla

    def cell(p: Param) -> ft.Control:
        editable = p != Param.TIMECODE and app._options(model, st, p) is not None
        blocked = not st.connected or p in st.unsupported
        size = value_size(p, skin.top if p in skin.top else skin.bottom, width)
        value = app._ref(cid, p, ft.Text(_text(p, st.values.get(p)), size=size, color=skin.value,
                                         weight=ft.FontWeight.W_500, max_lines=1, no_wrap=True), scope="screen")
        return ft.Container(
            ft.Column([ft.Text(TITLES[p], size=12, color=skin.label, weight=ft.FontWeight.W_600),
                       ft.Container(value, alignment=ft.Alignment.CENTER, expand=True)],
                      spacing=0, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            bgcolor=skin.cell, border=ft.Border.all(1, skin.line), padding=8, height=96 if narrow else 118,
            expand=3 if p == Param.TIMECODE else 2, ink=editable and not blocked,
            opacity=0.4 if p in st.unsupported else 1,
            on_click=(lambda e: app.param_dialog(sess, p)) if editable and not blocked else None,
            tooltip="Sin mapear en el protocolo" if p in st.unsupported else None)

    state_text = "REC" if rec else ("STBY" if st.connected and st.values.get(Param.REC) is False else
                                    st.status.upper())
    status = ft.Container(
        ft.Row([ft.Row([letter_badge(sess.config.letter, app._color(sess.config), 26),
                        ft.Text(app._nickname(sess.config), size=13, color=skin.idle_text, max_lines=1)],
                       spacing=8, expand=True),
                ft.Text(state_text, size=22, weight=ft.FontWeight.BOLD,
                        color="#FFFFFF" if rec else skin.idle_text),
                ft.Row([model_logo(model, 16)], alignment=ft.MainAxisAlignment.END, expand=True)]),
        bgcolor="#ED473E" if rec else skin.idle, padding=ft.Padding.symmetric(horizontal=14, vertical=8))

    info = ft.Container(
        ft.Row([ft.Column([ft.Text(title, size=11, color=skin.info_label, weight=ft.FontWeight.W_600),
                           app._ref(cid, p, ft.Text(format_value(p, st.values.get(p)), size=13 if narrow else 17,
                                                    max_lines=1, no_wrap=True,
                                                    color=skin.info_value, weight=ft.FontWeight.W_600))],
                          spacing=0, expand=True) for p, title in INFO]),
        bgcolor=skin.info_bg, padding=14)

    blocked = not st.connected or Param.REC in st.unsupported
    rec_button = ft.Container(
        ft.Text("STOP" if rec else "REC", size=26, weight=ft.FontWeight.BOLD,
                color="#FFFFFF" if rec else "#ED473E"),
        height=76, alignment=ft.Alignment.CENTER, bgcolor="#ED473E" if rec else skin.cell,
        border=ft.Border.all(3, "#ED473E"), ink=not blocked, opacity=0.4 if blocked else 1,
        on_click=None if blocked else (lambda e: sess.record(not rec)),
        tooltip="Sin mapear en el protocolo" if Param.REC in st.unsupported else None)

    return ft.Container(
        ft.Column([ft.Row([cell(p) for p in skin.top], spacing=2), status, info,
                   ft.Row([cell(p) for p in skin.bottom], spacing=2), rec_button],
                  spacing=2, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
        bgcolor=skin.frame, padding=6, border=ft.Border.all(3 if rec else 2, "#ED473E" if rec else "#323232"),
        border_radius=6)  # marco rojo = tally de grabación


def tabs(current: str, brand_id: str, pick, with_info: bool = False) -> ft.Control:
    accent = SKINS.get(brand_id, SKINS["sony"]).accent
    return ft.Container(ft.Row([ft.Container(
        ft.Text(label, size=13, weight=ft.FontWeight.BOLD, style=ft.TextStyle(letter_spacing=1.2),
                color="#FFFFFF" if key == current else "#8A929E"),
        border=ft.Border.only(bottom=ft.BorderSide(3, accent if key == current else "#00000000")), ink=True,
        padding=ft.Padding.symmetric(horizontal=22, vertical=10), on_click=lambda e, k=key: pick(k))
        for key, label in (("main", "MAIN"), ("menu", "MENU"), *((("info", "PLAYER"),) if with_info else ()))],
        spacing=0), border=ft.Border.only(bottom=ft.BorderSide(1, "#262B33")))
