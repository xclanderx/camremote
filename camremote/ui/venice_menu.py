"""MENU de la VENICE con la distribución de su propia web: iconos, menús a la izquierda y
ajustes a la derecha, con el desplegable encima de la columna izquierda.

El árbol y los iconos los da la cámara (ver `drivers/sony_menu.tree`). Las medidas y colores son
los de sus hojas de estilo (FullMenu/RootMenu.css y PullDown.css).
"""
from __future__ import annotations

import flet as ft

from ..core.driver import CameraSession, Setting

W, H, ICONS, LEFT, ROW = 1004, 560, 64, 300, 48
BG, PANEL, BAR, STD, GREY, DIM = "#262626", "#1C1C1C", "#4D4D4D", "#E6E6E6", "#888888", "#999999"
ACT, VAL, BADGE = "#FFAA00", "#FAAA00", "#AAAAAA"


class VeniceMenu:
    def __init__(self, page: ft.Page, redraw, toast):
        self.page, self.redraw, self.toast = page, redraw, toast
        self.selected: dict[str, tuple[int, int]] = {}            # cámara -> (menú, página)
        self.open: dict[str, tuple[str, object]] = {}             # cámara -> (ajuste, valor marcado)

    def _text(self, text, s, size=20, color=STD, **kw) -> ft.Text:
        return ft.Text(text, size=size * s, color=color, max_lines=1, no_wrap=True,
                       overflow=ft.TextOverflow.ELLIPSIS, **kw)

    def _badge(self, text: str, s: float, width: float) -> ft.Container:
        return ft.Container(self._text(text, s, 18, "#000000"), width=width * s, height=20 * s,
                            bgcolor=BADGE, alignment=ft.Alignment.CENTER)

    def _icon(self, images: dict, name: str, size: float, fallback: str) -> ft.Control:
        if data := images.get(name):
            return ft.Image(src=data, width=size, height=size, gapless_playback=True)
        return ft.Container(ft.Text(fallback[:1], color=STD, size=size * 0.5), width=size, height=size,
                            alignment=ft.Alignment.CENTER)

    # ------------------------------------------------------------ pantalla
    def build(self, sess: CameraSession, menu: list[dict], width: float) -> ft.Control:
        cid, s = sess.config.id, width / W
        images = getattr(sess.driver, "menu_images", {})
        c, p = self.selected.get(cid, (0, 0))
        if c >= len(menu) or p >= len(menu[c]["pages"]):
            c, p = 0, 0
        left, offsets = self._left(cid, menu, images, (c, p), s)
        layers: list[ft.Control] = [ft.Row([
            self._icons(menu, images, c, offsets, left, s),
            ft.Container(width=1, height=H * s, bgcolor=BAR),
            ft.Container(left, width=LEFT * s - 1, height=H * s),
            ft.Container(width=2 * s, height=H * s, bgcolor=BAR),
            ft.Container(self._right(sess, menu[c], menu[c]["pages"][p], s), expand=True, height=H * s),
        ], spacing=0)]
        if cid in self.open:
            setting = next((x for x in sess.driver.settings() if x.name == self.open[cid][0]), None)
            if setting:
                layers.append(self._pulldown(sess, setting, self._label(menu, setting), s))
        return ft.Row([ft.Container(ft.Stack(layers, width=W * s, height=H * s), width=W * s, height=H * s,
                                    bgcolor=BG, clip_behavior=ft.ClipBehavior.HARD_EDGE)],
                      alignment=ft.MainAxisAlignment.CENTER, scroll=ft.ScrollMode.AUTO)  # móvil: se desliza

    @staticmethod
    def _label(menu: list[dict], setting: Setting) -> str:
        return next((r["label"] for m in menu for page in m["pages"] for r in page["rows"]
                     if r["setting"] and r["setting"].name == setting.name), setting.label)

    def _select(self, cid: str, at: tuple[int, int]) -> None:
        self.selected[cid] = at
        self.open.pop(cid, None)
        self.redraw()

    def _icons(self, menu, images, current, offsets, listing, s) -> ft.Control:
        def jump(i):
            async def go():
                await listing.scroll_to(offset=offsets[i], duration=300)
            self.page.run_task(go)

        icons = [ft.Container(self._icon(images, m["selected" if i == current else "icon"], 48 * s, m["title"]),
                              tooltip=m["title"], ink=True, on_click=lambda e, i=i: jump(i))
                 for i, m in enumerate(menu)]
        return ft.Container(ft.Column(icons, spacing=8 * s), width=(ICONS - 1) * s, height=H * s,
                            padding=ft.Padding.only(left=8 * s, top=44 * s))

    def _left(self, cid, menu, images, at, s):
        rows, offsets, y = [], [], 0.0
        for i, m in enumerate(menu):
            offsets.append(y)
            rows.append(ft.Container(ft.Row([
                self._icon(images, m["header"], 28 * s, m["title"]),
                ft.Container(self._text(m["title"], s, 18, DIM), expand=True),
                self._badge(str(m["number"]), s, 32)], spacing=8 * s, vertical_alignment=ft.CrossAxisAlignment.END),
                height=ROW * s, padding=ft.Padding.only(left=8 * s, right=8 * s, bottom=4 * s),
                border=ft.Border.only(bottom=ft.BorderSide(1, BAR))))
            y += ROW * s
            for j, page in enumerate(m["pages"]):
                on = (i, j) == at
                rows.append(ft.Container(ft.Row([
                    ft.Container(self._text(page["title"], s, 20, ACT if on else STD), expand=True),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, size=28 * s, color=ACT, visible=on)], spacing=0),
                    height=ROW * s, padding=ft.Padding.only(left=8 * s, right=4 * s), ink=True,
                    on_click=lambda e, at=(i, j): self._select(cid, at)))
                y += ROW * s
        return ft.ListView(rows, spacing=0, key=f"venice-{cid}"), offsets

    def _right(self, sess, category, page, s) -> ft.Control:
        head = ft.Container(ft.Row([
            ft.Container(self._text(page["title"], s, 18, DIM), expand=True),
            self._badge(f"{category['number']}-{page['number']}", s, 64)],
            vertical_alignment=ft.CrossAxisAlignment.END),
            height=47 * s, padding=ft.Padding.only(left=16 * s, right=16 * s, bottom=4 * s))
        rows = [self._row(sess, row, index, s) for index, row in enumerate(page["rows"])]
        rows += [ft.Container(height=ROW * s, bgcolor=BG if i % 2 == 0 else PANEL)  # como la cámara, hasta 10 filas
                 for i in range(len(rows), 10)]
        return ft.Container(ft.Column([
            head, ft.Container(height=1, bgcolor=BAR, margin=ft.Margin.symmetric(horizontal=16 * s)),
            ft.ListView(rows, spacing=0, expand=True, key=f"venice-{sess.config.id}-{category['number']}-{page['number']}"),
        ], spacing=0), bgcolor=PANEL)

    def _row(self, sess, row, index, s) -> ft.Control:
        setting = row["setting"]
        value = ft.Container(width=300 * s, height=40 * s)
        if setting is not None:
            value = ft.Container(self._text(setting.display(), s, 20, VAL), width=300 * s, height=40 * s,
                                 bgcolor="#000000", padding=ft.Padding.only(left=4 * s),
                                 alignment=ft.Alignment.CENTER_LEFT)
        return ft.Container(ft.Row([
            ft.Container(self._text(row["label"], s, 20, STD if setting is not None else GREY), expand=True),
            value], spacing=8 * s), height=ROW * s, bgcolor=BG if index % 2 == 0 else PANEL,
            padding=ft.Padding.only(left=16 * s, right=12 * s), ink=True,
            on_click=lambda e: self._press(sess, setting))

    # ------------------------------------------------------------ cambios
    def _press(self, sess, setting: Setting | None) -> None:
        if setting is None:
            self.toast("Este ajuste solo se puede cambiar en la propia cámara.")
            return
        self.open[sess.config.id] = (setting.name, setting.value)
        self.redraw()

    def _pulldown(self, sess, setting: Setting, label: str, s: float) -> ft.Control:
        cid = sess.config.id
        chosen = self.open[cid][1]
        options = setting.options if setting.kind == "enum" else [("On", True), ("Off", False)]

        def mark(value):
            self.open[cid] = (setting.name, value)
            self.redraw()

        def close(send: bool):
            self.open.pop(cid, None)
            if send and chosen != setting.value:
                self._apply(sess, setting, label, chosen)
            self.redraw()

        items = [ft.Container(self._text(text, s, 18, ACT if value == chosen else STD), height=ROW * s, bgcolor=BG,
                              padding=ft.Padding.only(left=20 * s), alignment=ft.Alignment.CENTER_LEFT, ink=True,
                              on_click=lambda e, v=value: mark(v)) for text, value in options]
        button = lambda text, send: ft.Container(
            self._text(text, s, 24), width=104 * s, height=56 * s, alignment=ft.Alignment.CENTER, bgcolor="#333333",
            border=ft.Border.all(1, "#666666"), ink=True, on_click=lambda e: close(send))
        box = ft.Container(ft.Column([
            ft.Container(self._text(label, s, 18), height=36 * s, padding=ft.Padding.only(top=12 * s)),
            ft.Container(ft.ListView(items, spacing=0, key=f"venice-pd-{cid}-{setting.name}"), height=288 * s,
                         border=ft.Border.symmetric(vertical=ft.BorderSide(1, BAR))),
            ft.Row([button("Cancel", False), button("OK", True)], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
        ], spacing=6 * s), width=304 * s, height=396 * s, bgcolor=BG, border=ft.Border.all(1, "#555555"),
            padding=ft.Padding.symmetric(horizontal=12 * s))
        # el fondo atenúa el resto y, como en la cámara, el desplegable tapa la columna izquierda
        return ft.Container(ft.Stack([ft.Container(box, left=ICONS * s, top=50 * s)], width=W * s, height=H * s),
                            width=W * s, height=H * s, bgcolor="#80000000", on_click=lambda e: None)

    def _apply(self, sess, setting: Setting, label: str, value) -> None:
        if not setting.sensitive:
            sess.set_setting(setting.name, value)
            return

        def confirmed(e):
            self.page.pop_dialog()
            sess.set_setting(setting.name, value)

        self.page.show_dialog(ft.AlertDialog(
            title=ft.Text("¿Seguro?"),
            content=ft.Text(f"Cambiar «{label}» reconfigura la cámara; puede que tarde un poco en volver."),
            actions=[ft.TextButton("Cancelar", on_click=lambda e: self.page.pop_dialog()),
                     ft.Button("Cambiar", bgcolor="#E5322D", color="white", on_click=confirmed)]))
