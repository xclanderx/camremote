"""MENU de la VENICE con la distribución de su propia web: iconos, menús a la izquierda y
ajustes a la derecha, con el desplegable sobre el panel derecho.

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
        self.open: dict[str, tuple[str, object, int]] = {}        # cámara -> (ajuste, valor marcado, fila)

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
        at = self.selected.get(cid)          # como la cámara, al abrir no hay ninguna página elegida
        if at and (at[0] >= len(menu) or at[1] >= len(menu[at[0]]["pages"])):
            at = None
        c, p = at or (-1, -1)
        left, offsets = self._left(cid, menu, images, at, s)
        layers: list[ft.Control] = [ft.Row([
            self._icons(menu, images, c, offsets, left, s),
            ft.Container(width=1, height=H * s, bgcolor=BAR),
            ft.Container(left, width=LEFT * s - 1, height=H * s),
            ft.Container(width=2 * s, height=H * s, bgcolor=BAR),
            ft.Container(self._right(sess, menu[c] if at else None, menu[c]["pages"][p] if at else None, s),
                         expand=True, height=H * s),
        ], spacing=0)]
        if cid in self.open:
            setting = next((x for x in sess.driver.settings() if x.name == self.open[cid][0]), None)
            if setting:
                layers.append(self._pulldown(sess, setting, self._label(menu, setting), self.open[cid][2], s))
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
        """Panel derecho. Sin página elegida (como al abrir el menú de la cámara) queda vacío y rayado."""
        title = self._text(page["title"], s, 18, DIM) if page else ft.Container()
        badge = self._badge(f"{category['number']}-{page['number']}", s, 64) if page else ft.Container()
        head = ft.Container(ft.Row([ft.Container(title, expand=True), badge],
                                   vertical_alignment=ft.CrossAxisAlignment.END),
                            height=47 * s, padding=ft.Padding.only(left=16 * s, right=16 * s, bottom=4 * s))
        rows = [self._row(sess, row, index, s) for index, row in enumerate(page["rows"])] if page else []
        rows += [ft.Container(height=ROW * s, bgcolor=BG if i % 2 == 0 else PANEL)  # como la cámara, hasta 10 filas
                 for i in range(len(rows), 10)]
        key = f"venice-{sess.config.id}-{category['number']}-{page['number']}" if page else f"venice-{sess.config.id}-none"
        return ft.Container(ft.Column([
            head, ft.Container(height=1, bgcolor=BAR, margin=ft.Margin.symmetric(horizontal=16 * s)),
            ft.ListView(rows, spacing=0, expand=True, key=key),
        ], spacing=0), bgcolor=PANEL)

    def _bar(self, info: dict | None, s: float) -> ft.Control:
        """Valor y barra con su punto, como las filas de nivel de la cámara (caja de 104 y barra de 188)."""
        box = ft.Container(self._text(info["value"] if info else "", s, 20, STD), width=104 * s, height=40 * s,
                           bgcolor="#000000", padding=ft.Padding.only(left=4 * s), alignment=ft.Alignment.CENTER_LEFT)
        if not info or not info.get("show"):
            return box
        w, dot = 188 * s, 14 * s
        label = lambda text, **pos: ft.Container(self._text(text, s, 12, GREY), top=26 * s, **pos)
        area = ft.Stack([
            ft.Container(height=2 * s, bgcolor=BAR, left=0, right=0, top=14 * s),
            ft.Container(width=dot, height=dot, border_radius=dot / 2, bgcolor=STD, top=8 * s,
                         left=info["spot"] * (w - dot)),
            label(info["min"], left=0), label(info["mid"], left=w / 2 - 12 * s), label(info["max"], right=0)],
            width=w, height=40 * s)
        return ft.Row([box, area], spacing=8 * s)

    def _row(self, sess, row, index, s) -> ft.Control:
        setting = row["setting"]
        kind = row.get("kind") or ("select" if setting is not None else "value")
        text = row.get("text", setting.display() if setting is not None else "")
        if kind == "nav":
            value = ft.Icon(ft.Icons.CHEVRON_RIGHT, size=28 * s, color=STD)
        elif kind == "button":
            value = ft.Container(self._text("Run", s, 20), width=180 * s, height=48 * s, bgcolor="#333333",
                                 border=ft.Border.all(1, "#666666"), alignment=ft.Alignment.CENTER)
        elif kind == "bar":
            value = self._bar(row.get("bar"), s)
        else:
            color = VAL if kind == "select" else STD
            value = ft.Container(self._text(text, s, 20, color), width=300 * s, height=40 * s,
                                 bgcolor="#000000", padding=ft.Padding.only(left=4 * s),
                                 alignment=ft.Alignment.CENTER_LEFT)
        return ft.Container(ft.Row([
            ft.Container(self._text(row["label"], s, 20, STD), expand=True),
            value], spacing=8 * s), height=ROW * s, bgcolor=BG if index % 2 == 0 else PANEL,
            padding=ft.Padding.only(left=16 * s, right=12 * s), ink=True,
            on_click=lambda e: self._press(sess, row, index))

    # ------------------------------------------------------------ cambios
    def _press(self, sess, row: dict, index: int) -> None:
        setting, kind = row["setting"], row.get("kind")
        if setting is None:
            self.toast({"nav": "Esta pantalla solo se abre en la propia cámara.",
                        "button": "Esta acción solo se lanza desde la propia cámara."}.get(
                kind, "Este ajuste solo se puede cambiar en la propia cámara."))
            return
        self.open[sess.config.id] = (setting.name, setting.value, index)
        self.redraw()

    def _pulldown(self, sess, setting: Setting, label: str, index: int, s: float) -> ft.Control:
        """El desplegable de la cámara (PullDown.css): sobre el panel derecho, con flecha a la fila."""
        cid = sess.config.id
        chosen = self.open[cid][1]
        yes_no = setting.kind != "enum"
        options = [("On", True), ("Off", False)] if yes_no else setting.options
        lines = 2 if yes_no else 6              # On/Off es más bajo; el resto se rellena hasta 6 líneas
        list_h = ROW * lines
        height = 36 + list_h + 64 if not yes_no else 200
        buttons_top = 36 + list_h if not yes_no else 134

        def mark(value):
            self.open[cid] = (setting.name, value, index)
            self.redraw()

        def close(send: bool):
            self.open.pop(cid, None)
            if send and chosen != setting.value:
                self._apply(sess, setting, label, chosen)
            self.redraw()

        def item(position: int, text: str, value) -> ft.Control:
            on = text != "" and value == chosen
            dot = ft.Container(width=14 * s, height=14 * s, border_radius=7 * s, bgcolor=ACT,
                               left=3 * s, top=17 * s, visible=on)
            body = ft.Container(self._text(text, s, 18, STD), left=20 * s, right=4 * s, top=0, height=ROW * s,
                                alignment=ft.Alignment.CENTER_LEFT)
            return ft.Container(ft.Stack([body, dot], height=ROW * s), height=ROW * s,
                                bgcolor=PANEL if position % 2 == 0 else BG, ink=bool(text),
                                on_click=(lambda e, v=value: mark(v)) if text else None)

        items = [item(i, text, value) for i, (text, value) in enumerate(options)]
        items += [item(i, "", None) for i in range(len(items), lines)]
        button = lambda text, send, **pos: ft.Container(
            self._text(text, s, 24), width=104 * s, height=64 * s, alignment=ft.Alignment.CENTER, bgcolor="#333333",
            border=ft.Border.all(1, "#666666"), ink=True, on_click=lambda e: close(send), top=buttons_top * s, **pos)
        box = ft.Container(ft.Stack([
            ft.Container(self._text(label, s, 18, STD), left=16 * s, top=14 * s),
            ft.Container(ft.Column(items, spacing=0), left=16 * s, top=36 * s, width=272 * s, height=list_h * s),
            button("Cancel", False, left=8 * s), button("OK", True, right=8 * s)],
            width=304 * s, height=height * s), width=304 * s, height=height * s, bgcolor=BG,
            border=ft.Border.all(1, BAR))
        # la flecha apunta a la fila pulsada (arrowTop = 48·fila + 64) y el cuadro se coloca junto a ella
        arrow_y = ROW * index + 64
        top = min(max(arrow_y - height / 2, 10), 540 - height)
        arrow = ft.Icon(ft.Icons.ARROW_RIGHT, size=36 * s, color=BG)
        layer = ft.Stack([
            ft.Container(box, left=386 * s, top=top * s),
            ft.Container(arrow, left=(386 + 295) * s, top=(arrow_y - 18) * s)], width=W * s, height=H * s)
        # el fondo atenúa todo el menú
        return ft.Container(layer, width=W * s, height=H * s, bgcolor="#80000000", on_click=lambda e: None)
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
