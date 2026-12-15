"""PLAYER de la VENICE con la distribución de la pantalla Play de su propia web (480 x 269).

Posiciones, tamaños y colores son los de Common/css/Play/*.css; qué se muestra y qué botones valen sale
de `drivers/sony_play.py`, que sigue los scripts de la cámara.
"""
from __future__ import annotations

import flet as ft

from ..core.driver import CameraSession
from ..core.params import Param

W, H = 480, 269
TEXT, BG, TOP, MID = "#EEEEEE", "#333333", "#444444", "#222222"
COLUMNS = (0, 161, 322)
ROWS = (0, 195)                     # fila superior e inferior de botones
ORDER = ("Rewind", "PlayPause", "Forward", "Prev", "Stop", "Next")


class VenicePlayer:
    def build(self, sess: CameraSession, screen: dict, width: float, timecode: ft.Text | None = None) -> ft.Control:
        """`timecode`: texto que la app mantiene al día cada fotograma sin redibujar la pantalla."""
        s = width / W
        images = getattr(sess.driver, "play_images", {})

        def at(x, y, w, h, child, **kw) -> ft.Container:
            return ft.Container(child, left=x * s, top=y * s, width=w * s, height=h * s, **kw)

        def text(value, size, x, y, w, h, color=TEXT, align=ft.TextAlign.LEFT) -> ft.Container:
            return at(x, y, w, h, ft.Text(str(value), size=size * s, color=color, max_lines=1, no_wrap=True,
                                          overflow=ft.TextOverflow.ELLIPSIS, text_align=align),
                      alignment=ft.Alignment.CENTER_LEFT)

        def picture(name, x, y, w, h) -> ft.Control:
            data = images.get(name) if name else None
            return at(x, y, w, h, ft.Image(src=data, width=w * s, height=h * s, fit=ft.BoxFit.CONTAIN,
                                           gapless_playback=True) if data else None)

        layers: list[ft.Control] = [
            at(0, 0, W, 74, None, bgcolor=TOP), at(0, 76, W, 117, None, bgcolor=MID), at(0, 195, W, 74, None, bgcolor=TOP)]
        busy = bool(sess.state.values.get(Param.REC))
        for button in screen["buttons"]:
            if button["id"] not in ORDER:
                continue
            slot = ORDER.index(button["id"])
            x, y = COLUMNS[slot % 3], ROWS[slot // 3]
            icon = images.get(f"venice_outside_icon_play_{button['icon']}_large_{'normal' if button['enabled'] else 'disable'}_web.png")
            body = ft.Column([
                ft.Image(src=icon, height=36 * s, fit=ft.BoxFit.CONTAIN, gapless_playback=True) if icon
                else ft.Text(button["label"], size=16 * s, color=TEXT if button["enabled"] else "#777777"),
                ft.Text(button["label"], size=11 * s, color="#AAAAAA" if button["enabled"] else "#666666")],
                spacing=2 * s, alignment=ft.MainAxisAlignment.CENTER, horizontal_alignment=ft.CrossAxisAlignment.CENTER)
            live = button["enabled"] and not busy
            layers.append(at(x, y, 157, 74, body, bgcolor="#000000", alignment=ft.Alignment.CENTER, ink=live,
                             opacity=1 if live else 0.55, tooltip=None if live else "No disponible ahora",
                             on_click=(lambda e, i=button["id"]: sess.action(i)) if live else None))

        if screen["has_clips"]:
            layers += [text("TCR", 16, 4, 84, 36, 16), picture(screen["icon"], 45, 113, 84, 18)]
            if timecode is not None:
                timecode.size, timecode.color, timecode.no_wrap = 28 * s, TEXT, True
                layers.append(at(45, 83, 151, 28, timecode, alignment=ft.Alignment.CENTER_LEFT))
            else:
                layers.append(text(screen["timecode"], 28, 45, 83, 151, 28))
            if screen["fps"]:
                layers.append(text(f"{screen['fps']} fps", 18, 219, 86, 75, 18))
            layers.append(text(f"{screen['number']} / {screen['total']}", 20, 100, 139, 110, 20))
            layers += [at(140, 115, 199, 12, None, bgcolor="#000000", border=ft.Border.all(1, "#666666")),
                       at(142 + (screen["percent"] / 100) * 186, 117, 11, 8, None, bgcolor="#FFAA00")]
        else:
            layers.append(text("No clips", 28, 45, 83, 200, 28, "#888888"))
        if screen["media"]:
            layers.append(text(screen["media"]["type"], 18, 33, 141, 40, 18))
            layers.append(picture(f"venice_outside_icon_play_slot_{screen['media']['slot']}_web.png", 68, 140, 21, 19))
        layers.append(text(screen["clip"], 18, 33, 170, 195, 18))
        if screen["protected"]:
            layers.append(text("🔒", 14, 226, 169, 18, 19))
        layers.append(text(screen["format"], 18, 250, 170, 224, 18))
        return ft.Row([ft.Container(ft.Stack(layers, width=W * s, height=H * s), width=W * s, height=H * s, bgcolor=BG,
                                    clip_behavior=ft.ClipBehavior.HARD_EDGE)],
                      alignment=ft.MainAxisAlignment.CENTER)
