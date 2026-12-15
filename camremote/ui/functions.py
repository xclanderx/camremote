"""Pantalla «Todas las funciones»: cada ajuste y acción que declara la cámara."""
from __future__ import annotations

import flet as ft

from ..core.driver import CameraSession, Setting
from ..core.params import Param
from .widgets import LINE, MUTED, PANEL, PANEL_2, REC_RED, TEXT, WARN, section_label

LIMIT = 60  # filas dibujadas a la vez: mantener fluida la interfaz


class FunctionsView:
    def __init__(self, page: ft.Page):
        self.page = page
        self.query: dict[str, str] = {}
        self.group: dict[str, str] = {}
        self.live: tuple | None = None  # (id de cámara, barra, texto) del progreso de reproducción

    def build(self, sess: CameraSession) -> list[ft.Control]:
        cid = sess.config.id
        settings = sess.driver.settings() if sess.state.connected else []
        actions = sess.driver.actions() if sess.state.connected else {}
        if not settings and not actions:
            return [ft.Text("Conecta la cámara para ver sus funciones." if not sess.state.connected else
                            "Esta cámara todavía no declara más funciones a la app.", color=MUTED)]
        groups = sorted({s.group for s in settings})
        if self.group.get(cid) not in groups:
            self.group[cid] = groups[0] if groups else ""
        rows = ft.Column(spacing=2)
        chips = ft.Row(wrap=True, spacing=6, run_spacing=6)

        def fill():
            words = self.query.get(cid, "").lower().split()
            if words:
                found = [s for s in settings if all(w in f"{s.label} {s.name} {s.group}".lower() for w in words)]
            else:
                found = [s for s in settings if s.group == self.group[cid]]
            rows.controls = [self.row(sess, s) for s in found[:LIMIT]]
            if len(found) > LIMIT:
                rows.controls.append(ft.Text(f"{len(found) - LIMIT} más: afina la búsqueda.", color=MUTED, size=12))
            if not found:
                rows.controls = [ft.Text("Ningún ajuste coincide.", color=MUTED)]
            chips.controls = [ft.Container(
                ft.Text(g, size=12, color="white" if g == self.group[cid] and not words else TEXT),
                bgcolor="#005CA5" if g == self.group[cid] and not words else PANEL_2, border_radius=4,
                padding=ft.Padding.symmetric(horizontal=10, vertical=7), ink=True,
                on_click=lambda e, g=g: pick(g)) for g in groups]

        def pick(g):
            self.group[cid], self.query[cid] = g, ""
            search.value = ""
            fill()
            self.page.update()

        def typed(e):
            self.query[cid] = e.control.value or ""
            fill()
            self.page.update()

        search = ft.TextField(label=f"Buscar entre {len(settings)} ajustes", value=self.query.get(cid, ""),
                              dense=True, on_change=typed, prefix_icon=ft.Icons.SEARCH)
        fill()
        top = []
        if actions:
            top = [section_label("Acciones"), ft.Row(
                [ft.OutlinedButton(label, on_click=lambda e, n=name: sess.action(n)) for name, label in actions.items()],
                wrap=True, spacing=8, run_spacing=8), ft.Divider(color=LINE)]
        return [*top, section_label("Ajustes"), search, chips, rows]

    ICONS = {"PlayStep": ft.Icons.ARROW_RIGHT, "PlayStepBack": ft.Icons.ARROW_LEFT, "PlayFast": ft.Icons.FAST_FORWARD,
             "PlayOpen": ft.Icons.VIDEO_LIBRARY, "PlayPrev": ft.Icons.SKIP_PREVIOUS, "PlayGo": ft.Icons.PLAY_ARROW,
             "PlayStop": ft.Icons.PAUSE, "PlayNext": ft.Icons.SKIP_NEXT, "PlayEnd": ft.Icons.STOP}

    def playback_panel(self, sess: CameraSession) -> ft.Control | None:
        """Panel de reproducción de clips (solo si la cámara la ofrece)."""
        buttons = sess.driver.playback_actions() if sess.state.connected else []
        if not buttons:
            return None
        recording = bool(sess.state.values.get(Param.REC))

        def button(name: str, label: str) -> ft.Control:
            return ft.Container(
                ft.Column([ft.Icon(self.ICONS.get(name, ft.Icons.PLAY_ARROW), size=26, color=TEXT),
                           ft.Text(label, size=11, color=TEXT, text_align=ft.TextAlign.CENTER)],
                          spacing=4, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                width=104, padding=ft.Padding.symmetric(horizontal=6, vertical=12), border_radius=10,
                bgcolor=PANEL_2, ink=not recording, opacity=0.4 if recording else 1,
                on_click=None if recording else (lambda e, n=name: sess.action(n)))

        now = sess.driver.playback_status()
        status: list[ft.Control] = []
        self.live = None
        if now:
            bar = ft.ProgressBar(value=max(0, min(100, now["percent"])) / 100, color="#1E6FD9", bgcolor=PANEL_2, height=8)
            percent = ft.Text(f"{now['percent']} %", size=12, color=MUTED)
            if now.get("seekable"):  # la barra sirve además para saltar a un punto del clip
                def seek(e):
                    e.control.data = False
                    sess.action(f"PlaySeek:{round(float(e.control.value))}")

                bar = ft.Slider(min=0, max=100, value=max(0, min(100, now["percent"])), active_color="#1E6FD9",
                                disabled=recording, tooltip="Ir a un punto del clip", data=False,
                                on_change_start=lambda e: setattr(e.control, "data", True), on_change_end=seek)
            self.live = (sess.config.id, bar, percent)
            where = f"Clip {now['index']}" + (f" de {now['total']}" if now["total"] else "")
            status = [ft.Container(ft.Column([
                ft.Row([ft.Text(where, size=13, color=MUTED),
                        ft.Text("Reproduciendo" if now["playing"] else "En pausa", size=13, weight=ft.FontWeight.W_600,
                                color="#2ECC71" if now["playing"] else TEXT, expand=True, text_align=ft.TextAlign.RIGHT)]),
                ft.Text(now["name"] or "—", size=15, weight=ft.FontWeight.W_600, color=TEXT, selectable=True),
                bar, percent], spacing=6),
                bgcolor=PANEL_2, border_radius=10, padding=12)]
            if now["clips"]:
                picker = ft.Dropdown(
                    label="Ir al clip", dense=True, value=str(now["index"]), width=520,
                    options=[ft.DropdownOption(key=str(i), text=f"{i} · {name.rsplit('.', 1)[0]}")
                             for i, name in enumerate(now["clips"], 1)],
                    on_select=lambda e: sess.action(f"PlayGoto:{e.control.value}") if e.control.value else None)
                status.append(picker)
        return ft.Container(
            ft.Column([section_label("Reproducción"), *status,
                       ft.Row([button(n, l) for n, l in buttons], wrap=True, spacing=8, run_spacing=8),
                       ft.Text("Solo con la cámara en espera (STBY). Reproduce la tarjeta seleccionada en la cámara; "
                               "El último botón devuelve la cámara a su pantalla normal.",
                               size=12, color=MUTED)], spacing=10),
            bgcolor=PANEL, border_radius=12, padding=14)

    def build_info(self, info, sess: CameraSession | None = None) -> list[ft.Control]:
        """Pestaña INFO: reproducción y datos de solo lectura que declara la cámara."""
        out: list[ft.Control] = []
        if sess is not None and (panel := self.playback_panel(sess)):
            out.append(panel)
        for title, rows in info:
            out.append(section_label(title))
            out.append(ft.Column([ft.Container(
                ft.Row([ft.Text(label, size=13, color=MUTED, expand=True),
                        ft.Text(value, size=14, weight=ft.FontWeight.W_600, color=TEXT, selectable=True)]),
                bgcolor=PANEL, border=ft.Border.only(bottom=ft.BorderSide(1, LINE)),
                padding=ft.Padding.symmetric(horizontal=12, vertical=8)) for label, value in rows], spacing=0))
        return out

    def row(self, sess: CameraSession, s: Setting) -> ft.Control:
        return ft.Container(
            ft.Row([ft.Column([ft.Text(s.label, size=14, color=TEXT), ft.Text(s.name, size=10, color=MUTED)],
                              spacing=0, expand=True),
                    *([ft.Icon(ft.Icons.WARNING_AMBER, size=16, color=WARN)] if s.sensitive else []),
                    ft.Text(s.display(), size=15, weight=ft.FontWeight.W_600, color=TEXT)]),
            bgcolor=PANEL, border=ft.Border.only(bottom=ft.BorderSide(1, LINE)), ink=True,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8), on_click=lambda e: self.edit(sess, s))

    def edit(self, sess: CameraSession, s: Setting) -> None:
        page = self.page
        close = ft.TextButton("Cancelar", on_click=lambda e: page.pop_dialog())

        def apply(value):
            page.pop_dialog()
            if not s.sensitive:
                sess.set_setting(s.name, value)
                return

            def confirmed(e):
                page.pop_dialog()
                sess.set_setting(s.name, value)

            page.show_dialog(ft.AlertDialog(
                title=ft.Text("¿Seguro?"),
                content=ft.Text(f"Cambiar «{s.label}» puede cortar la conexión con la cámara o afectar a su "
                                "configuración. Puede que haya que deshacerlo en la propia cámara."),
                actions=[ft.TextButton("Cancelar", on_click=lambda e: page.pop_dialog()),
                         ft.Button("Cambiar", bgcolor=REC_RED, color="white", on_click=confirmed)]))

        actions = [close]
        if s.kind in ("enum", "bool"):
            options = s.options if s.kind == "enum" else [("Sí", True), ("No", False)]
            content = ft.Column([ft.Row([ft.Container(
                ft.Text(label, size=14, color="white" if v == s.value else TEXT),
                bgcolor="#005CA5" if v == s.value else PANEL_2, border_radius=6, ink=True,
                padding=ft.Padding.symmetric(horizontal=14, vertical=11),
                on_click=lambda e, v=v: apply(v)) for label, v in options], wrap=True, spacing=8, run_spacing=8)],
                tight=True, width=460, scroll=ft.ScrollMode.AUTO)
        else:
            bounds = f"Entre {s.min:g} y {s.max:g}" if s.min is not None and s.max is not None else None
            field = ft.TextField(value="" if s.value is None else str(s.value), helper=bounds, autofocus=True)

            def send(e):
                text = (field.value or "").strip()
                if s.kind != "str":
                    try:
                        value = float(text.replace(",", "."))
                    except ValueError:
                        field.error = "Escribe un número"
                        field.update()
                        return
                    text = int(value) if value.is_integer() else value
                apply(text)

            field.on_submit = send
            content = ft.Column([field], tight=True, width=360)
            actions.append(ft.Button("Aplicar", on_click=send))
        page.show_dialog(ft.AlertDialog(title=ft.Text(s.label), content=content, actions=actions))
