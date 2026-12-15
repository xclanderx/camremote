"""Interfaz principal (Flet: mismo código para Windows, macOS, Linux, Android, iOS)."""
from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path

import flet as ft

from ..core.paths import DATA_HOME
from ..core import diagnostics, discovery
from ..core.catalog import CameraConfig, CameraStore, Catalog, normalize_ip
from ..core.discovery import Device
from ..core.driver import CameraSession
from ..core.params import PARAM_INFO, Param, format_value
from ..core.profiles import ProfileStore
from ..core.tcclock import aligned_texts
from ..core import updates
from .. import __version__
from ..core.sync import SyncRun
from ..drivers import create_driver
from .arri_menu import ArriMenu, load_menu
from .assistant import Assistant
from .post import PostDialogs
from .functions import FunctionsView
from .venice_menu import VeniceMenu
from .venice_player import VenicePlayer
from .screen import camera_screen, screen_text, tabs
from .widgets import (BG, CAMERA_COLORS, LINE, MUTED, OK_GREEN, OLD_COLORS, PANEL, PANEL_2, REC_RED, TEXT, WARN,
                      camera_icon, letter_badge, logo, model_logo, section_label, status_dot)

NARROW = 760  # px: por debajo, diseño de una columna (móvil)


class CamRemoteApp:
    def __init__(self, page: ft.Page):
        self.page = page
        diagnostics.setup_logging()
        self._diagnosing = False
        self.catalog = Catalog()
        self.store = CameraStore(DATA_HOME / "cameras.json")
        self.configs: list[CameraConfig] = self.store.load()
        self.sessions: dict[str, CameraSession] = {}
        self.selected: str | None = None
        self._dirty: set[str] = set()
        self._dirty_lock = threading.Lock()
        self._mobile_detail = False
        self.multi = False  # vista de todas las cámaras a la vez
        self._refs: list[tuple[str, Param, ft.Text, str]] = []
        self._sigs: dict[str, tuple] = {}
        self._live: dict = {}  # id de cámara -> lector de imagen en directo
        self._live_off: set[str] = set()  # cámaras con la imagen oculta
        self._live_box: tuple | None = None  # (id, hueco de la imagen, último fotograma pintado)
        self._slots: dict[str, ft.Container] = {}
        self._tab: dict[str, str] = {}
        self._notices: dict[str, str] = {}
        self.functions = FunctionsView(page)
        self.arri = ArriMenu(page, self.render, self.toast)
        self.venice = VeniceMenu(page, self.render, self.toast)
        self.venice_player = VenicePlayer()
        self.assistant = Assistant(self, ProfileStore(DATA_HOME / "profiles"))
        self.post = PostDialogs(self, self.assistant.store)
        self._as_list: set[str] = set()  # cámaras ARRI cuyo MENU se ve como lista con buscador

        self._shown = (0, 0)
        self.update: updates.Release | None = None  # versión nueva publicada
        page.title = "CamRemote"
        page.theme_mode = ft.ThemeMode.DARK
        page.bgcolor = BG
        page.padding = 0
        page.theme = ft.Theme(color_scheme_seed="#1E9BD7")
        try:
            page.window.width, page.window.height = 1280, 820
            page.window.min_width, page.window.min_height = 380, 600
        except AttributeError:
            pass
        page.on_resize = lambda e: self.render()
        page.on_keyboard_event = self.on_key

        self.root = ft.Container(expand=True)
        page.add(ft.SafeArea(self.root, expand=True))

        if self._assign_ids():
            self._save()
        for cfg in self.configs:
            self._start_session(cfg)
        if self.configs:
            self.selected = self.configs[0].id
        self.render()
        page.run_task(self._ui_pump)
        page.run_task(self._follow_cameras)
        page.run_task(self._live_pump)
        page.run_task(self._check_updates)

    # ------------------------------------------------------------ sesiones
    def _start_session(self, cfg: CameraConfig) -> None:
        model = self.catalog.models[cfg.model_id]
        sess = CameraSession(create_driver(cfg, model), self._on_session_change)
        self.sessions[cfg.id] = sess
        sess.start()

    async def _check_updates(self) -> None:
        """Al arrancar y cada seis horas; sin internet no hace ni dice nada."""
        while True:
            found = await asyncio.to_thread(updates.check)
            if found and found != self.update:
                self.update = found
                self.render()
                self.toast(f"Hay una versión nueva de CamRemote: {found.version}")
            await asyncio.sleep(6 * 3600)

    def update_banner(self) -> list[ft.Control]:
        if not self.update:
            return []
        return [ft.Container(
            ft.Row([ft.Icon(ft.Icons.SYSTEM_UPDATE, size=18, color="white"),
                    ft.Text(f"Versión {self.update.version} disponible · Descargar", size=13, color="white",
                            expand=True)], spacing=8),
            bgcolor="#1E7A3C", border_radius=8, padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            url=self.update.url, ink=True)]

    async def _follow_cameras(self) -> None:
        """Sigue a cada cámara aunque el router le cambie la IP: apunta su tarjeta de red mientras está
        conectada y, si se pierde, la busca por esa tarjeta."""
        swept = 0.0
        while True:
            await asyncio.sleep(5)
            real = [c for c in self.configs if not c.simulate]
            unknown = [c for c in real if not c.mac and self.sessions[c.id].state.connected]
            if unknown:
                table = await asyncio.to_thread(discovery.arp_table)
                learnt = [c for c in unknown if c.host in table]
                for c in learnt:
                    c.mac = table[c.host]
                if learnt:
                    self._save()
            lost = any(c.mac and not self.sessions[c.id].state.connected for c in real if c.id in self.sessions)
            if lost and time.monotonic() - swept > 30:
                alive = await asyncio.to_thread(discovery.present, discovery.auto_subnets())
                swept = time.monotonic()
                self._relocate(alive)

    def _relocate(self, alive: dict[str, str]) -> None:
        done = []
        for cfg, ip in discovery.moved(self.configs, alive):
            sess = self.sessions[cfg.id]
            if sess.state.connected and sess.state.values.get(Param.REC):
                continue  # grabando no se toca
            self.sessions.pop(cfg.id).stop()
            done.append(f"«{cfg.name}» ha pasado de {cfg.host} a {ip}")
            cfg.host = ip
            self._start_session(cfg)
        if done:
            self._save()
            self.render()
            self.toast(". ".join(done))

    def _on_session_change(self, sess: CameraSession) -> None:  # hilo de red
        with self._dirty_lock:
            self._dirty.add(sess.config.id)

    def _signature(self, sess: CameraSession) -> tuple:
        st = sess.state
        # El texto de estado ("Conectando…") no cuenta: se actualiza en sitio.
        tab = self._tab.get(sess.config.id)
        in_menu = tab == "menu"  # no redibujar mientras se busca
        playing = sess.driver.playback_status() if tab == "info" and st.connected else None
        # el porcentaje no cuenta: se actualiza en sitio, sin redibujar (un redibujo pierde los clics)
        key = (playing["index"], playing["name"], playing["playing"]) if playing else None
        if tab == "info" and st.connected and (own := getattr(sess.driver, "play_screen", None)) and (now := own()):
            # la pantalla PLAYER de la VENICE se redibuja entera cuando cambia algo de lo que enseña
            key = (key, now["clip"], now["number"], now["total"], now["fps"], now["format"], now["icon"],
                   now["media"] and tuple(now["media"].values()), tuple(b["enabled"] for b in now["buttons"]),
                   round(now["percent"]))
        screen = self.arri.signature(sess, sess.config.model_id) if self._camera_menu(sess.config) else ()
        return (screen, st.connected, st.error, st.notice, st.revision, frozenset(st.unsupported),
                () if in_menu else tuple(sorted((p.value, str(v)) for p, v in st.options.items())),
                bool(st.values.get(Param.REC)), key)

    async def _ui_pump(self) -> None:
        """Refresca en el hilo de la UI lo que cambió en los hilos de red.

        Cambios estructurales (conexión, REC, errores) -> redibujo completo.
        Cambios de valores (timecode, EI…) -> solo se actualizan los textos,
        para no destruir controles mientras el usuario pulsa.
        """
        while True:
            await asyncio.sleep(0.1)
            with self._dirty_lock:
                dirty, self._dirty = self._dirty, set()
            ticked = self._tick_timecodes()
            if ticked and not dirty:
                self.page.update()
            if not dirty:
                continue
            dirty &= set(self.sessions)
            changed = {cid for cid in dirty if self._sigs.get(cid) != self._signature(self.sessions[cid])}
            if changed and self.multi and (not self.narrow or self._mobile_detail):
                self.render()
                continue
            if (self.selected in changed and (not self.narrow or self._mobile_detail)) or self._counts() != self._shown:
                self.render()  # la cámara visible cambió de estado: redibujo completo
                continue
            for cid in changed:  # otras cámaras: solo se rehace su tarjeta
                self._sigs[cid] = self._signature(self.sessions[cid])
                slot = self._slots.get(cid)
                cfg = self._cfg(cid)
                if slot and cfg:
                    self._refs = [r for r in self._refs if not (r[0] == cid and r[3] == "card")]
                    slot.content = self.camera_card(cfg)
            for cid in dirty:
                sess = self.sessions[cid]
                st = sess.state
                for rcid, p, txt, scope in self._refs:
                    if rcid != cid:
                        continue
                    if scope == "screen" and p != Param.TIMECODE:
                        txt.value = screen_text(p, st.values.get(p))
                    elif p == "status":
                        txt.value = "REC" if st.values.get(Param.REC) else st.status
                    elif p == Param.TIMECODE:
                        continue  # lo pinta _tick_timecodes, todas a la vez
                    else:
                        txt.value = format_value(p, st.values.get(p))
            live = self.functions.live  # progreso de la reproducción, en sitio
            if live and live[0] in dirty:
                now = self.sessions[live[0]].driver.playback_status()
                if now:
                    shown = max(0, min(100, now["percent"]))
                    if not isinstance(live[1], ft.Slider):
                        live[1].value = shown / 100
                    elif not live[1].data:  # mientras se arrastra no se mueve sola
                        live[1].value = shown
                    live[2].value = f"{now['percent']} %"
            self.page.update()

    def _tick_timecodes(self) -> bool:
        """Pone en todos los textos de time code lo que marca cada cámara en este mismo instante."""
        changed = False
        texts = aligned_texts({cid: s.driver.tc_clock for cid, s in self.sessions.items() if s.state.connected},
                              time.monotonic())
        for cid, p, txt, scope in self._refs:
            if p != Param.TIMECODE or cid not in self.sessions:
                continue
            sess = self.sessions[cid]
            value = texts.get(cid) or sess.state.values.get(p)
            value = screen_text(p, value) if scope == "screen" else value or "--:--:--:--"
            if txt.value != value:
                txt.value, changed = value, True
        return changed

    def _ref(self, cid: str, p: Param, txt: ft.Text, scope: str = "detail") -> ft.Text:
        self._refs.append((cid, p, txt, scope))
        return txt

    def _save(self) -> None:
        self.store.save(self.configs)

    # ------------------------------------------------------------ helpers
    def _model(self, cfg: CameraConfig):
        return self.catalog.models[cfg.model_id]

    def _brand(self, cfg: CameraConfig):
        return self.catalog.brands[self._model(cfg).brand]

    def _cfg(self, cid: str | None) -> CameraConfig | None:
        return next((c for c in self.configs if c.id == cid), None)

    @property
    def narrow(self) -> bool:
        return (self.page.width or 1280) < NARROW

    def _color(self, cfg: CameraConfig) -> str:
        """Color elegido para la cámara, para distinguir dos del mismo modelo."""
        return cfg.color or TEXT

    def _free_letter(self) -> str:
        used = {c.letter for c in self.configs}
        return next((x for x in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if x not in used), "A")

    def _free_color(self) -> str:
        used = {c.color for c in self.configs}
        return next((x for x in CAMERA_COLORS if x not in used), CAMERA_COLORS[len(self.configs) % len(CAMERA_COLORS)])

    def _assign_ids(self) -> bool:
        """Letra y color a las cámaras que aún no los tienen."""
        changed = False
        for cfg in self.configs:
            if not cfg.letter:
                cfg.letter, changed = self._free_letter(), True
            if cfg.color in OLD_COLORS:
                cfg.color, changed = OLD_COLORS[cfg.color], True
            if not cfg.color:
                cfg.color, changed = self._free_color(), True
        return changed

    def _nickname(self, cfg: CameraConfig) -> str:
        """Nombre puesto por el usuario; vacío si es el del modelo (ya lo dice su logotipo)."""
        return "" if cfg.name == self._model(cfg).name else cfg.name

    def _camera_menu(self, cfg: CameraConfig) -> bool:
        """¿Se está viendo el MENU como la pantalla de la propia cámara?"""
        return (self._tab.get(cfg.id) == "menu" and cfg.id not in self._as_list
                and (load_menu(cfg.model_id) is not None or bool(self._own_menu(cfg.id))))

    def _own_menu(self, cid: str) -> list:
        """Menú que la propia cámara describe (VENICE); vacío si no hay o no está conectada."""
        sess = self.sessions.get(cid)
        screen = getattr(sess.driver, "menu_screen", None) if sess and sess.state.connected else None
        return screen() if screen else []

    def _toggle_list(self, cid: str) -> None:
        self._as_list ^= {cid}
        self.render()

    def menu_content(self, sess: CameraSession) -> list[ft.Control]:
        cfg = sess.config
        own = self._own_menu(cfg.id)
        if load_menu(cfg.model_id) is None and not own:
            return self.functions.build(sess)
        if cfg.id in self._as_list:
            return [ft.Row([ft.TextButton("Volver al menú de la cámara", icon=ft.Icons.ARROW_BACK,
                                          on_click=lambda e: self._toggle_list(cfg.id))]), *self.functions.build(sess)]
        width = (self.page.width or 1280) - (28 if self.narrow else 330 + 48) - 4
        if not self.narrow:  # que la pantalla quepa entera sin desplazar la página
            width = min(width, ((self.page.height or 820) - 250) / 480 * 800)
        screen = (self.venice.build(sess, own, max(640, width if self.narrow else
                                                   min(width, ((self.page.height or 820) - 250) / 560 * 1004))) if own
                  else self.arri.build(sess, cfg.model_id, max(320, width)))
        return [screen,
                ft.Row([ft.TextButton("Buscar un ajuste y acciones", icon=ft.Icons.SEARCH,
                                      on_click=lambda e: self._toggle_list(cfg.id))],
                       alignment=ft.MainAxisAlignment.CENTER)]

    def identity_dialog(self, cfg: CameraConfig) -> None:
        """Cambio rápido de letra y color."""
        letter, swatches, chosen = self.identity_fields(cfg.letter, cfg.color)

        def save(e):
            cfg.letter, cfg.color = letter.value or cfg.letter, chosen["color"]
            self._save()
            self.page.pop_dialog()
            self.render()

        self.page.show_dialog(ft.AlertDialog(
            title=ft.Text("Letra y color"),
            content=ft.Column([letter, section_label("Color"), swatches], tight=True, spacing=14, width=360),
            actions=[ft.TextButton("Cancelar", on_click=lambda e: self.page.pop_dialog()),
                     ft.Button("Guardar", on_click=save)]))

    def identity_fields(self, current_letter: str, current_color: str):
        """Campo de letra (siempre mayúscula) y muestras de color; chosen["color"] es el elegido."""
        chosen = {"color": current_color}
        letter = ft.TextField(label="Letra de cámara", value=current_letter, max_length=1, width=160,
                              capitalization=ft.TextCapitalization.CHARACTERS, text_size=22,
                              text_align=ft.TextAlign.CENTER)

        def upper(e):
            value = (letter.value or "").upper()[-1:]
            if value != letter.value:
                letter.value = value
                letter.update()

        letter.on_change = upper
        swatches = ft.Row(wrap=True, spacing=8, run_spacing=8)

        def paint():
            swatches.controls = [ft.Container(
                width=34, height=34, border_radius=17, bgcolor=c, ink=True, tooltip=c,
                border=ft.Border.all(3, "#FFFFFF" if c == chosen["color"] else "#00000000"),
                on_click=lambda e, c=c: pick(c)) for c in CAMERA_COLORS]

        def pick(c):
            chosen["color"] = c
            paint()
            self.page.update()

        paint()
        return letter, swatches, chosen

    def show_tab(self, cid: str, tab: str) -> None:
        self._tab[cid] = tab
        self.render()

    def _state_color(self, sess: CameraSession) -> str:
        st = sess.state
        if st.values.get(Param.REC):
            return REC_RED
        if st.connected:
            return OK_GREEN if not st.error else WARN
        return MUTED

    def toast(self, msg: str) -> None:
        self.page.show_dialog(ft.SnackBar(ft.Text(msg)))

    # ------------------------------------------------------------ layout
    def render(self) -> None:
        self._refs = []
        self._live_box = None  # lo vuelve a poner live_panel si hay imagen a la vista
        self._sigs = {cid: self._signature(s) for cid, s in self.sessions.items()}
        if self.narrow:
            body = self.detail_panel() if (self._mobile_detail and (self.selected or self.multi)) \
                else self.sidebar(expand=True)
        else:
            body = ft.Row([self.sidebar(width=330), ft.VerticalDivider(width=1, color=LINE),
                           ft.Container(self.detail_panel(), expand=True)], spacing=0, expand=True)
        # No sustituir page.controls: en Flet 1.x eso cierra los diálogos abiertos.
        self.root.content = body
        self._stop_hidden_views()
        self._tick_timecodes()
        self.page.update()

    def _counts(self) -> tuple[int, int]:
        """(conectadas, grabando) para la cabecera de la lista."""
        states = [s.state for s in self.sessions.values()]
        return sum(1 for s in states if s.connected), sum(1 for s in states if s.values.get(Param.REC))

    def sidebar(self, width=None, expand=None) -> ft.Control:
        any_rec = any(s.state.values.get(Param.REC) for s in self.sessions.values())
        # El clic va en el contenedor fijo (slot), no en la tarjeta, que se rehace con cada cambio de estado.
        self._slots = {c.id: ft.Container(self.camera_card(c), border_radius=10, ink=True,
                                          on_click=lambda e, cid=c.id: self.select(cid))
                       for c in self.configs}
        online, recording = self._shown = self._counts()

        def chip(color: str, text: str) -> ft.Control:
            return ft.Container(ft.Row([status_dot(color, 8), ft.Text(text, size=12, color=TEXT)], spacing=6, tight=True),
                                bgcolor=PANEL_2, border_radius=20, padding=ft.Padding.symmetric(horizontal=10, vertical=5))

        return ft.Container(
            width=width, expand=expand, bgcolor=PANEL, padding=16,
            content=ft.Column([
                ft.Row([ft.Container(ft.Icon(ft.Icons.VIDEOCAM, color="white", size=20), width=34, height=34,
                                     border_radius=9, bgcolor="#1E6FD9", alignment=ft.Alignment.CENTER),
                        ft.Column([ft.Text("CamRemote", size=18, weight=ft.FontWeight.BOLD, color=TEXT),
                                   ft.Text(f"Control remoto de cámaras de cine · v{__version__}", size=11,
                                           color=MUTED)],
                                  spacing=0, expand=True),
                        ft.IconButton(ft.Icons.ADD, tooltip="Añadir cámara", on_click=lambda e: self.add_camera_dialog())],
                       spacing=10),
                *self.update_banner(),
                ft.Row([chip(OK_GREEN if online else MUTED, f"{online}/{len(self.configs)} conectadas"),
                        chip(REC_RED if recording else MUTED, f"{recording} grabando")], spacing=6),
                ft.Row([
                    ft.Button("REC ALL", icon=ft.Icons.FIBER_MANUAL_RECORD, bgcolor=REC_RED, color="white",
                              expand=True, on_click=lambda e: self.rec_all(True), tooltip="F9"),
                    ft.Button("STOP ALL", icon=ft.Icons.STOP, bgcolor=PANEL_2, color=TEXT,
                              expand=True, on_click=lambda e: self.rec_all(False), tooltip="F10"),
                ]),
                ft.Row([ft.OutlinedButton("Igualar cámaras", icon=ft.Icons.TUNE, expand=True,
                                          on_click=lambda e: self.assistant.start())]),
                ft.Row([ft.OutlinedButton("Igualar TC", icon=ft.Icons.SCHEDULE, expand=True,
                                          on_click=lambda e: self.assistant.timecode()),
                        ft.OutlinedButton("Perfiles", icon=ft.Icons.BOOKMARKS_OUTLINED, expand=True,
                                          on_click=lambda e: self.assistant.profiles())]),
                ft.Row([ft.OutlinedButton("Jam sync", icon=ft.Icons.CABLE, expand=True,
                                          on_click=lambda e: self.post.jam())]),
                ft.Container(
                    ft.Row([ft.Icon(ft.Icons.GRID_VIEW, size=18, color="white" if self.multi else MUTED),
                            ft.Text("Multivista", size=14, color="white" if self.multi else TEXT)], spacing=10),
                    bgcolor="#1E6FD9" if self.multi else PANEL_2, border_radius=8, ink=True,
                    padding=ft.Padding.symmetric(horizontal=12, vertical=10), on_click=lambda e: self.show_multiview()),
                ft.Container(height=2),
                section_label(f"Cámaras · {len(self.configs)}"),
                self.camera_list(),
                ft.Divider(color=LINE, height=1),
                ft.Row([ft.TextButton("Añadir cámara", icon=ft.Icons.ADD_A_PHOTO_OUTLINED,
                                      on_click=lambda e: self.add_camera_dialog()),
                        ft.TextButton("Diagnóstico", icon=ft.Icons.BUG_REPORT_OUTLINED, on_click=self.run_diagnostics)],
                       wrap=True, spacing=0),
            ], spacing=10, expand=True),
        )

    def camera_list(self) -> ft.Control:
        """Las tarjetas, que se reordenan arrastrándolas."""
        if not self.configs:
            return ft.Container(ft.Text("Aún no hay cámaras.\nPulsa «Añadir cámara».", color=MUTED,
                                        text_align=ft.TextAlign.CENTER),
                                padding=30, alignment=ft.Alignment.TOP_CENTER, expand=True)
        # con ratón se arrastra la tarjeta entera; en táctil, manteniéndola pulsada (si no, no se podría desplazar)
        touch = self.page.platform in (ft.PagePlatform.ANDROID, ft.PagePlatform.IOS)
        items = []
        for cid, slot in self._slots.items():
            item = ft.Container(slot, padding=ft.Padding.only(bottom=8))
            items.append(ft.Container(item, key=cid) if touch else ft.ReorderableDragHandle(item, key=cid))
        return ft.ReorderableListView(items, show_default_drag_handles=touch, expand=True,
                                      on_reorder=lambda e: self.move_camera(e.old_index, e.new_index))

    def move_camera(self, old: int, new: int) -> None:
        self.configs.insert(new, self.configs.pop(old))
        self._save()
        self.render()

    def camera_menu_items(self, cfg: CameraConfig) -> list[ft.PopupMenuItem]:
        """Las opciones de una cámara: las mismas en los tres puntos y con el botón derecho."""
        return [
            ft.PopupMenuItem(content="Editar", icon=ft.Icons.EDIT, on_click=lambda e: self.add_camera_dialog(cfg)),
            ft.PopupMenuItem(content="Letra y color", icon=ft.Icons.PALETTE, on_click=lambda e: self.identity_dialog(cfg)),
            ft.PopupMenuItem(content="Guardar o enviar perfil", icon=ft.Icons.BOOKMARKS_OUTLINED,
                             on_click=lambda e: self.assistant.profiles(cfg.id)),
            ft.PopupMenuItem(content="Reconectar", icon=ft.Icons.REFRESH, on_click=lambda e: self.reconnect(cfg)),
            ft.PopupMenuItem(content="Eliminar", icon=ft.Icons.DELETE_OUTLINE, on_click=lambda e: self.remove(cfg)),
        ]

    def camera_card(self, cfg: CameraConfig) -> ft.Control:
        sess = self.sessions[cfg.id]
        st = sess.state
        rec = bool(st.values.get(Param.REC))
        sel = cfg.id == self.selected
        sub = cfg.host + (" · SIM" if cfg.simulate else "")
        tc = st.values.get(Param.TIMECODE) or "--:--:--:--"
        body = ft.Column([
            ft.Row([ft.Container(logo(self._brand(cfg), 16), width=70, alignment=ft.Alignment.CENTER_LEFT),
                    ft.Container(expand=True),
                    self._ref(cfg.id, "status", ft.Text(
                        "REC" if rec else st.status, size=11, color=REC_RED if rec else MUTED,
                        weight=ft.FontWeight.BOLD if rec else None), scope="card"),
                    status_dot(self._state_color(sess))]),
            ft.Row([letter_badge(cfg.letter, self._color(cfg), 34),
                    ft.Column([model_logo(self._model(cfg), 18),
                               *([ft.Text(self._nickname(cfg), size=14, weight=ft.FontWeight.W_600, color=TEXT)]
                                 if self._nickname(cfg) else [])], spacing=3, expand=True)], spacing=10),
            ft.Row([ft.Text(sub, size=12, color=MUTED, expand=True),
                    self._ref(cfg.id, Param.TIMECODE, ft.Text(tc, size=12, color=TEXT, font_family="Consolas"),
                              scope="card")]),
        ], spacing=4)
        card = ft.Container(
            bgcolor=PANEL_2 if sel else BG, border_radius=10, clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            border=ft.Border.all(2 if rec else 1, REC_RED if rec else ("#3B82F6" if sel else LINE)),
            content=ft.Column([ft.Container(height=4, bgcolor=REC_RED if rec else self._color(cfg)),
                               ft.Container(body, padding=12)], spacing=0))
        return ft.ContextMenu(content=card, secondary_items=self.camera_menu_items(cfg))

    def detail_panel(self) -> ft.Control:
        cfg = self._cfg(self.selected)
        if self.multi:
            return self.multiview()
        if not cfg:
            return ft.Container(ft.Column([
                ft.Row([logo(b, 34) for b in self.catalog.brands.values()], spacing=32, run_spacing=16, wrap=True,
                       alignment=ft.MainAxisAlignment.CENTER),
                ft.Text("Selecciona o añade una cámara", color=MUTED, size=16)],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER, alignment=ft.MainAxisAlignment.CENTER, spacing=24),
                expand=True, alignment=ft.Alignment.CENTER)

        sess = self.sessions[cfg.id]
        st, model = sess.state, self._model(cfg)
        rec = bool(st.values.get(Param.REC))
        back = [ft.IconButton(ft.Icons.ARROW_BACK, on_click=lambda e: self._back())] if self.narrow else []

        title = ft.Column([ft.Row([model_logo(model, 28), ft.Text(self._nickname(cfg), size=20, color=TEXT,
                                                                  weight=ft.FontWeight.BOLD)], spacing=12, wrap=True),
                           ft.Text(cfg.host + ("  ·  modo simulación" if cfg.simulate else ""),
                                   color=MUTED, size=13)], spacing=2, expand=True)
        rec_blocked = not st.connected or Param.REC in st.unsupported
        rec_btn = ft.Container(
            ft.Row([ft.Icon(ft.Icons.STOP if rec else ft.Icons.FIBER_MANUAL_RECORD, size=18,
                            color="white" if rec else REC_RED),
                    ft.Text("STOP" if rec else "REC", size=14, weight=ft.FontWeight.BOLD,
                            color="white" if rec else REC_RED)], spacing=6, tight=True),
            padding=ft.Padding.symmetric(horizontal=18, vertical=9), border_radius=8,
            bgcolor=REC_RED if rec else PANEL_2, border=ft.Border.all(2, REC_RED), ink=not rec_blocked,
            opacity=0.4 if rec_blocked else 1, tooltip="Sin mapear en el protocolo" if Param.REC in st.unsupported else None,
            on_click=None if rec_blocked else (lambda e: sess.record(not rec)))
        status_chip = ft.Container(
            ft.Row([status_dot(self._state_color(sess), 8),
                    self._ref(cfg.id, "status", ft.Text(st.status, color=TEXT, size=12))], spacing=6, tight=True),
            bgcolor=PANEL_2, border_radius=20, padding=ft.Padding.symmetric(horizontal=12, vertical=6))
        menu = ft.PopupMenuButton(items=self.camera_menu_items(cfg))
        identity = [ft.Container(letter_badge(cfg.letter, self._color(cfg), 46), ink=True, tooltip="Letra y color",
                                 on_click=lambda e: self.identity_dialog(cfg)),
                    ft.Container(logo(self._brand(cfg), 30), padding=ft.Padding.only(left=4, right=12)),
                    ft.Container(camera_icon(model, self._color(cfg), 80 if self.narrow else 110), padding=ft.Padding.only(right=10))]
        if self.narrow:  # móvil: tres filas, sin elementos que se expandan dentro de filas que saltan de línea
            header = ft.Column([
                ft.Row([*back, *identity, ft.Container(expand=True), menu], vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([title]),
                ft.Row([status_chip, ft.Container(expand=True), rec_btn])], spacing=8)
        else:
            header = ft.Row([*back, *identity, title, status_chip, rec_btn, menu],
                            vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=8)

        banner = []
        if st.error:
            banner.append(ft.Container(ft.Column([
                ft.Text(st.error, color=WARN, size=12),
                ft.Row([ft.TextButton("Reintentar", icon=ft.Icons.REFRESH, on_click=lambda e: self.reconnect(cfg)),
                        ft.TextButton("Editar cámara", icon=ft.Icons.EDIT, on_click=lambda e: self.add_camera_dialog(cfg)),
                        ft.TextButton("Generar informe", icon=ft.Icons.BUG_REPORT_OUTLINED,
                                      on_click=self.run_diagnostics)], wrap=True),
            ], spacing=4), bgcolor="#2A2112", padding=10, border_radius=8))
        if st.notice:
            banner.append(ft.Container(ft.Text(st.notice, color=TEXT, size=12), bgcolor=PANEL_2,
                                       padding=10, border_radius=8))
        if st.connected and st.unsupported and not cfg.simulate and model.driver == "sony_http":
            banner.append(ft.Container(ft.Column([
                ft.Text("El control de esta cámara todavía no está implementado: genera el informe con ella "
                        "conectada y la contraseña correcta, y adjúntalo.", color=MUTED, size=12),
                ft.TextButton("Generar informe de la cámara", icon=ft.Icons.BUG_REPORT_OUTLINED,
                              on_click=self.run_diagnostics)], spacing=4),
                bgcolor=PANEL_2, padding=10, border_radius=8))

        brand = self._brand(cfg)
        tab = self._tab.get(cfg.id, "main")
        info = sess.driver.info() if sess.state.connected else []
        if tab == "info" and not info:
            tab = "main"
        own_play = getattr(sess.driver, "play_screen", None) if tab == "info" and sess.state.connected else None
        if own_play and (screen := own_play()):
            width = min((self.page.width or 1280) - (28 if self.narrow else 330 + 48) - 4, 640)
            content = [self.venice_player.build(sess, screen, max(320, width), self._ref(
                cfg.id, Param.TIMECODE, ft.Text(sess.state.values.get(Param.TIMECODE) or "--:--:--:--")))]
        else:
            content = self.menu_content(sess) if tab == "menu" else \
                self.functions.build_info(info, sess) if tab == "info" else [camera_screen(self, sess, brand.id, brand.name)]
        if tab != "menu":
            content = [*self.live_panel(sess), *content]
        return ft.Container(
            padding=14 if self.narrow else 24, expand=True,
            content=ft.Column([header, tabs(tab, brand.id, lambda t: self.show_tab(cfg.id, t), bool(info)), *banner,
                               *content],
                              spacing=12, scroll=ft.ScrollMode.AUTO, expand=True,
                              horizontal_alignment=ft.CrossAxisAlignment.STRETCH))

    # ------------------------------------------------------------ imagen en directo
    def live_panel(self, sess: CameraSession) -> list[ft.Control]:
        """Imagen de la cámara que está a la vista (solo las que la ofrecen)."""
        cid = sess.config.id
        view = sess.driver.live_view() if sess.state.connected else None
        if not view:
            return []
        shown = cid not in self._live_off

        def toggle(e):
            self._live_off ^= {cid}
            self.render()

        button = ft.TextButton("Ocultar imagen" if shown else "Ver imagen en directo",
                               icon=ft.Icons.VIDEOCAM_OFF if shown else ft.Icons.VIDEOCAM, on_click=toggle)
        row = ft.Row([button], alignment=ft.MainAxisAlignment.END)
        if not shown:
            return [row]
        reader = self._live.get(cid)
        if not reader or reader.key != view.key:
            if reader:
                reader.stop()
            reader = self._live[cid] = view
            reader.start()
        width = min(560, (self.page.width or 1280) - (28 if self.narrow else 330 + 48))
        waiting = ft.Text("Esperando la imagen de la cámara…", size=12, color=MUTED)
        image = ft.Image(src=reader.frame, fit=ft.BoxFit.CONTAIN, gapless_playback=True, width=width,
                         height=width * 9 / 16) if reader.frame else None
        box = ft.Container(image or waiting, width=width, height=width * 9 / 16, bgcolor="#000000",
                           alignment=ft.Alignment.CENTER, border_radius=6)
        self._live_box = (cid, box, reader.serial)
        return [row, ft.Row([box], alignment=ft.MainAxisAlignment.CENTER)]

    def _stop_hidden_views(self) -> None:
        """Solo se descarga la imagen de la cámara que se está viendo."""
        shown = self._live_box[0] if self._live_box else None
        for cid in [c for c in self._live if c != shown]:
            self._live.pop(cid).stop()

    async def _live_pump(self) -> None:
        while True:
            await asyncio.sleep(0.08)
            if not self._live_box:
                continue
            cid, box, serial = self._live_box
            reader = self._live.get(cid)
            if not reader or reader.serial == serial or not reader.frame:
                continue
            self._live_box = (cid, box, reader.serial)
            if isinstance(box.content, ft.Image):
                box.content.src = reader.frame
            else:
                box.content = ft.Image(src=reader.frame, fit=ft.BoxFit.CONTAIN, gapless_playback=True,
                                       width=box.width, height=box.height)
            try:
                box.update()
            except RuntimeError:  # la vista se ha redibujado entre tanto
                pass

    @staticmethod
    def _options(model, st, p: Param):
        """Valores elegibles: los que declara la cámara y, si no, los del catálogo."""
        return st.options.get(p) or model.options.get(p.value) or None

    # ------------------------------------------------------------ acciones
    def select(self, cid: str) -> None:
        self.selected = cid
        self.multi = False
        self._mobile_detail = True
        self.render()

    def show_multiview(self) -> None:
        self.multi = True
        self._mobile_detail = True
        self.render()

    def multiview(self) -> ft.Control:
        """Todas las cámaras a la vez: estado, valores clave y REC de cada una."""
        def tile(cfg: CameraConfig) -> ft.Control:
            sess = self.sessions[cfg.id]
            st = sess.state
            rec = bool(st.values.get(Param.REC))
            blocked = not st.connected or Param.REC in st.unsupported

            def mini(p: Param, title: str) -> ft.Control:
                return ft.Column([ft.Text(title, size=10, color=MUTED),
                                  self._ref(cfg.id, p, ft.Text(screen_text(p, st.values.get(p)), size=16, color=TEXT,
                                                               weight=ft.FontWeight.W_600), scope="screen")],
                                 spacing=0, expand=True)

            head = ft.Row([ft.Container(logo(self._brand(cfg), 14), width=56, alignment=ft.Alignment.CENTER_LEFT),
                           letter_badge(cfg.letter, self._color(cfg), 24),
                           ft.Row([model_logo(self._model(cfg), 14),
                                   ft.Text(self._nickname(cfg), size=13, color=TEXT, max_lines=1)],
                                  spacing=8, expand=True),
                           ft.Text("REC" if rec else st.status, size=11, color=REC_RED if rec else MUTED,
                                   weight=ft.FontWeight.BOLD if rec else None),
                           status_dot(self._state_color(sess))], spacing=8)
            tc = self._ref(cfg.id, Param.TIMECODE, ft.Text(screen_text(Param.TIMECODE, st.values.get(Param.TIMECODE)),
                                                           size=30, color=TEXT, font_family="Consolas",
                                                           weight=ft.FontWeight.W_500), scope="screen")
            button = ft.Container(
                ft.Text("STOP" if rec else "REC", size=15, weight=ft.FontWeight.BOLD, color="white" if rec else REC_RED),
                height=40, expand=True, alignment=ft.Alignment.CENTER, border_radius=8, bgcolor=REC_RED if rec else PANEL_2,
                border=ft.Border.all(2, REC_RED), ink=not blocked, opacity=0.4 if blocked else 1,
                on_click=None if blocked else (lambda e, s=sess, r=rec: s.record(not r)))
            card = ft.Container(
                ft.Column([head, ft.Container(tc, alignment=ft.Alignment.CENTER, padding=ft.Padding.symmetric(vertical=6)),
                           ft.Row([mini(Param.FPS, "FPS"), mini(Param.SHUTTER, "SHUTTER"), mini(Param.EI, "EI"),
                                   mini(Param.WB, "WB")]),
                           ft.Row([button, ft.IconButton(ft.Icons.OPEN_IN_FULL, tooltip="Abrir cámara",
                                                         on_click=lambda e, c=cfg.id: self.select(c))])], spacing=8),
                width=380, padding=14, border_radius=12, bgcolor=PANEL,
                border=ft.Border.all(2, REC_RED if rec else LINE))
            return ft.ContextMenu(content=card, secondary_items=self.camera_menu_items(cfg))

        header = ft.Row([ft.Text("Multivista", size=22, weight=ft.FontWeight.BOLD, color=TEXT, expand=True),
                         *([ft.IconButton(ft.Icons.ARROW_BACK, on_click=lambda e: self._back())] if self.narrow else [])])
        grid = ft.Row([tile(c) for c in self.configs], wrap=True, spacing=14, run_spacing=14,
                      vertical_alignment=ft.CrossAxisAlignment.START)
        return ft.Container(ft.Column([header, grid] if self.configs else [header, ft.Text("Aún no hay cámaras.", color=MUTED)],
                                      spacing=16, scroll=ft.ScrollMode.AUTO, expand=True),
                            padding=14 if self.narrow else 24, expand=True)

    def _back(self) -> None:
        self._mobile_detail = False
        self.render()

    def rec_all(self, start: bool) -> None:
        """REC / STOP a la vez en todas las cámaras: ninguna dispara hasta que todas están listas."""
        ready, excluded = [], []
        for cfg in self.configs:
            s = self.sessions.get(cfg.id)
            label = f"{cfg.letter} · {cfg.name}"
            if s and s.state.connected and Param.REC not in s.state.unsupported:
                ready.append((s, label))
            else:
                excluded.append(f"{label}: " + ("sin conexión" if not (s and s.state.connected)
                                                else "no admite grabación remota"))
        run = SyncRun(start, {s.config.id: label for s, label in ready})
        for s, _ in ready:
            s.record_sync(run)
        if ready:
            self.page.run_task(self._report_sync, run, excluded)
        elif excluded:
            self._sync_alert(start, excluded)

    async def _report_sync(self, run: SyncRun, excluded: list[str]) -> None:
        for _ in range(300):  # hasta 30 s
            if run.done:
                break
            await asyncio.sleep(0.1)
        what = "REC" if run.start else "STOP"
        problems = run.failures() + excluded
        late = run.spread_ms()
        if late > 200:
            problems.append(f"Las órdenes salieron con {late} ms de diferencia: alguna cámara tardó en responder.")
        if problems:
            self._sync_alert(run.start, problems)
        else:
            self.toast(f"{what} en {len(run.names)} cámara(s) a la vez (diferencia de envío: {late} ms)")

    def _sync_alert(self, start: bool, problems: list[str]) -> None:
        """Un fallo de grabación no puede pasar desapercibido: se queda en pantalla hasta cerrarlo."""
        self.page.show_dialog(ft.AlertDialog(
            modal=True, title=ft.Text("Revisa: REC ALL" if start else "Revisa: STOP ALL", color=REC_RED),
            content=ft.Column([ft.Text(p) for p in problems], tight=True, spacing=8, width=420),
            actions=[ft.Button("Entendido", on_click=lambda e: self.page.pop_dialog())]))

    def on_key(self, e: ft.KeyboardEvent) -> None:
        if e.key == "F9":
            self.rec_all(True)
        elif e.key == "F10":
            self.rec_all(False)

    def reconnect(self, cfg: CameraConfig) -> None:
        self.sessions.pop(cfg.id).stop()
        self._start_session(cfg)
        self.render()

    def remove(self, cfg: CameraConfig) -> None:
        def confirm(e):
            self.page.pop_dialog()
            self.sessions.pop(cfg.id).stop()
            self.configs.remove(cfg)
            self._save()
            self.selected = self.configs[0].id if self.configs else None
            self._mobile_detail = False
            self.render()
        self.page.show_dialog(ft.AlertDialog(
            title=ft.Text(f"¿Eliminar «{cfg.name}»?"),
            actions=[ft.TextButton("Cancelar", on_click=lambda e: self.page.pop_dialog()),
                     ft.Button("Eliminar", bgcolor=REC_RED, color="white", on_click=confirm)]))

    def param_dialog(self, sess: CameraSession, p: Param) -> None:
        model = self._model(sess.config)
        opts = self._options(model, sess.state, p)
        current = sess.state.values.get(p)

        def apply(v):
            sess.set(p, v)
            self.page.pop_dialog()

        if p in (Param.WB, Param.TINT):  # rango continuo [min, max]
            lo, hi = opts
            step = 100 if p == Param.WB else 1
            val = ft.Text(format_value(p, current), size=32, weight=ft.FontWeight.BOLD)
            slider = ft.Slider(min=lo, max=hi, divisions=max(1, int((hi - lo) / step)),
                               value=min(max(current if isinstance(current, (int, float)) else lo, lo), hi),
                               on_change=lambda e: (setattr(val, "value", format_value(p, int(e.control.value))), val.update()))
            presets = [ft.OutlinedButton(f"{k} K", on_click=lambda e, k=k: apply(k))
                       for k in (3200, 4300, 5600, 6500)] if p == Param.WB else \
                      [ft.OutlinedButton("0", on_click=lambda e: apply(0))]
            content = ft.Column([val, slider, ft.Row(presets, wrap=True)], tight=True, width=420,
                                horizontal_alignment=ft.CrossAxisAlignment.CENTER)
            actions = [ft.TextButton("Cancelar", on_click=lambda e: self.page.pop_dialog()),
                       ft.Button("Aplicar", on_click=lambda e: apply(int(slider.value)))]
        else:  # lista de valores
            chips = [ft.Container(
                ft.Text(format_value(p, v), size=16, color="white" if v == current else TEXT,
                        weight=ft.FontWeight.BOLD if v == current else None),
                padding=ft.Padding.symmetric(horizontal=16, vertical=12), border_radius=10,
                bgcolor="#1E6FD9" if v == current else PANEL_2, ink=True,
                on_click=lambda e, v=v: apply(v)) for v in opts]
            content = ft.Container(ft.Row(chips, wrap=True, spacing=8, run_spacing=8), width=460)
            actions = [ft.TextButton("Cerrar", on_click=lambda e: self.page.pop_dialog())]

        self.page.show_dialog(ft.AlertDialog(
            title=ft.Text(f"{PARAM_INFO[p].label} · {sess.config.name}"), content=content, actions=actions))

    # ------------------------------------------------------------ diagnóstico
    async def run_diagnostics(self, e=None) -> None:
        if self._diagnosing:
            return
        self._diagnosing = True
        self.toast("Generando informe (tarda unos segundos)…")
        try:
            states = {cid: s.state for cid, s in self.sessions.items()}
            path, findings = await asyncio.to_thread(
                diagnostics.build_report, list(self.configs), states, self.catalog)
        except Exception as err:
            self.toast(f"No se pudo generar el informe: {err}")
            return
        finally:
            self._diagnosing = False

        self.page.show_dialog(ft.AlertDialog(
            title=ft.Text("Informe generado"),
            content=ft.Column(
                [ft.Text(str(path), size=12, selectable=True, color=TEXT),
                 ft.Text("Adjunta este .zip para analizar el error. Incluye IPs, registros y la web de la cámara; "
                         "no contraseñas.",
                         size=12, color=MUTED),
                 *[ft.Text(f"• {f}", size=12, color=WARN) for f in findings]],
                tight=True, spacing=8, width=420, scroll=ft.ScrollMode.AUTO),
            actions=[ft.TextButton("Cerrar", on_click=lambda e: self.page.pop_dialog()),
                     ft.Button("Abrir carpeta", icon=ft.Icons.FOLDER_OPEN,
                               on_click=lambda e: diagnostics.open_folder(path))]))

    # ------------------------------------------------------------ alta/edición
    def add_camera_dialog(self, editing: CameraConfig | None = None) -> None:
        brands = list(self.catalog.brands.values())
        state = {"brand": self._model(editing).brand if editing else brands[0].id}

        name = ft.TextField(label="Nombre (p. ej. A-Cam)", value=editing.name if editing else "")
        host = ft.TextField(label="IP de la cámara", value=editing.host if editing else "", hint_text="192.168.1.50")
        user = ft.TextField(label="Usuario", value=editing.user if editing else "", hint_text="admin",
                            helper="Vacío = admin", autocorrect=False)
        pwd = ft.TextField(label="Contraseña", value=editing.password if editing else "",
                           password=True, can_reveal_password=True)
        sim = ft.Switch(label="Modo simulación (sin cámara)", value=editing.simulate if editing else False)
        model_dd = ft.Dropdown(label="Modelo", expand=True)
        letter, swatches, chosen = self.identity_fields(
            editing.letter if editing else self._free_letter(), editing.color if editing else self._free_color())
        brand_row = ft.Row(spacing=8, run_spacing=8, wrap=True)
        unverified = ft.Text("El protocolo de esta marca aún no está verificado: la app comprobará que la cámara "
                             "responde en la red, pero no podrá controlarla todavía.", size=12, color=MUTED)

        def fill_models():
            user.visible = state["brand"] == "sony"  # el control web de ARRI no pide usuario
            ms = self.catalog.models_for(state["brand"])
            unverified.visible = all(m.driver == "unverified" for m in ms)
            model_dd.options = [ft.DropdownOption(key=m.id, text=m.name) for m in ms]
            keep = editing and self._model(editing).brand == state["brand"]
            model_dd.value = editing.model_id if keep else ms[0].id

        def brand_tiles():
            brand_row.controls = [ft.Container(
                logo(b, 26), width=112, height=64, alignment=ft.Alignment.CENTER, border_radius=12,
                bgcolor=PANEL_2 if b.id == state["brand"] else BG, ink=True,
                border=ft.Border.all(2, b.accent if b.id == state["brand"] else LINE),
                on_click=lambda e, bid=b.id: pick(bid), tooltip=b.name) for b in brands]

        def pick(bid):
            state["brand"] = bid
            brand_tiles(); fill_models()
            self.page.update()

        def save(e):
            if not host.value.strip() and not sim.value:
                host.error = "Indica la IP"; host.update(); return
            model = self.catalog.models[model_dd.value]
            if editing:
                editing.name = name.value.strip() or model.name
                if (normalize_ip(host.value), model.id) != (editing.host, editing.model_id):
                    editing.mac = ""  # puede ser otra cámara: se vuelve a aprender al conectar
                editing.model_id, editing.host = model.id, normalize_ip(host.value) or "sim"
                editing.password, editing.simulate = pwd.value, sim.value
                editing.user = user.value.strip()
                editing.letter, editing.color = letter.value or editing.letter, chosen["color"]
                self.sessions.pop(editing.id).stop()
                cfg = editing
            else:
                cfg = CameraConfig(name=name.value.strip() or model.name, model_id=model.id,
                                   host=host.value.strip() or "sim", password=pwd.value, simulate=sim.value,
                                   user=user.value.strip(), letter=letter.value or self._free_letter(),
                                   color=chosen["color"])
                self.configs.append(cfg)
            self._save()
            self._start_session(cfg)
            self.page.pop_dialog()
            self.select(cfg.id)

        def use_device(dev: Device):
            if dev.brand and dev.brand != state["brand"]:
                state["brand"] = dev.brand
                brand_tiles(); fill_models()
            if dev.model_id:
                model_dd.value = dev.model_id
            host.value, host.error = dev.ip, None
            sim.value = False
            results.controls = [ft.Text(f"Seleccionada {dev.ip}. Revisa el modelo y pulsa Guardar.",
                                        size=12, color=OK_GREEN)]
            self.page.update()

        search_btn, results, cancel = self.network_search(use_device)

        brand_tiles(); fill_models()
        self.page.show_dialog(ft.AlertDialog(
            title=ft.Text("Editar cámara" if editing else "Añadir cámara"),
            content=ft.Column([*search_btn, results, section_label("Marca"), brand_row, unverified, model_dd, name,
                               host, user, pwd, section_label("Identificación"), letter, swatches, sim],
                              tight=True, spacing=14, width=380, scroll=ft.ScrollMode.AUTO,
                              horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            actions=[ft.TextButton("Cancelar", on_click=lambda e: self.page.pop_dialog()),
                     ft.Button("Guardar", on_click=save)],
            on_dismiss=lambda e: cancel.set()))

    # ------------------------------------------------------------ búsqueda en red
    def network_search(self, on_pick):
        """Controles de búsqueda para el diálogo: (controles, lista de resultados, evento de cancelación)."""
        cancel = threading.Event()
        # Normalmente no hay que escribir nada: se detectan las redes activas al pulsar «Buscar».
        subnet = ft.TextField(label="Otro rango (opcional)", hint_text="192.168.1", dense=True, expand=True,
                              helper="Vacío = detección automática")
        manual = ft.Container(ft.Row([subnet]), padding=ft.Padding.only(top=8), visible=False)

        def toggle_manual(e):
            manual.visible = not manual.visible
            if not manual.visible:
                subnet.value, subnet.error = "", None
            self.page.update()

        def describe(nets):
            if not nets:
                return "No se detecta ninguna red: conecta el equipo a la red, por cable o al Wi-Fi de la cámara."
            names = [f"{n}.x (cable directo)" if discovery.is_cable(n) else f"{n}.x" for n in nets]
            return "Redes detectadas (Wi-Fi y Ethernet): " + ", ".join(names)

        detected = ft.Text(describe(discovery.auto_subnets()), size=12, color=MUTED, expand=True)
        bar = ft.ProgressBar(value=0, visible=False)
        results = ft.Column(spacing=6, tight=True)
        button = ft.Button("Buscar en la red", icon=ft.Icons.WIFI_FIND)

        def row(dev: Device) -> ft.Control:
            brand = self.catalog.brands.get(dev.brand)
            model = self.catalog.models.get(dev.model_id)
            unknown = "No responde (puede ser una cámara)" if dev.mute else "Equipo sin identificar"
            title = model.name if model else dev.name or ("Cámara " + brand.name if brand else unknown)
            # con modelo conocido manda su logotipo; el de la marca solo si no se sabe cuál es
            side = [] if model else [ft.Container(
                logo(brand, 16) if brand else ft.Icon(ft.Icons.DEVICE_UNKNOWN, color=MUTED),
                width=62, alignment=ft.Alignment.CENTER_LEFT)]
            return ft.Container(
                ft.Row([*side,
                        ft.Column([model_logo(model, 24) if model else
                                   ft.Text(title, size=15, color=TEXT, weight=ft.FontWeight.W_700),
                                   ft.Text(f"{model.name}  ·  {dev.ip}" if model else dev.ip, size=13, color=TEXT),
                                   ft.Text(", ".join(dev.evidence) or
                                           "puertos " + ", ".join(map(str, sorted(dev.ports))), size=11, color=MUTED)],
                                  spacing=4, expand=True)]),
                bgcolor=BG, border=ft.Border.all(1, LINE), border_radius=8, padding=10, ink=True,
                on_click=lambda e, d=dev: on_pick(d))

        async def search(e):
            typed = (subnet.value or "").strip() if manual.visible else ""
            try:  # se detecta en cada búsqueda: la red puede cambiar con el diálogo abierto
                nets = discovery.parse_subnets(typed) if typed else discovery.auto_subnets()
            except ValueError as err:
                subnet.error = str(err); self.page.update(); return
            detected.value = ("Rango indicado: " + ", ".join(f"{n}.x" for n in nets)) if typed else describe(nets)
            if not nets:
                self.page.update(); return
            subnet.error = None
            cancel.clear()
            done = {"v": 0.0}
            button.disabled, bar.visible, bar.value = True, True, 0
            results.controls = [ft.Text("Buscando…", size=12, color=MUTED)]
            # Las cámaras que la app ya tiene conectadas aparecen seguro: mientras las controla,
            # su servidor web puede no atender a la sonda de búsqueda.
            live = {c.host: Device(c.host, self._model(c).brand, c.model_id, evidence=["ya añadida y conectada"])
                    for c in self.configs
                    if not c.simulate and self.sessions[c.id].state.connected
                    and c.host.count(".") == 3 and discovery.in_nets(c.host, nets)}
            partial = dict(live)

            others_open = {"v": False}

            def show(devices, searching=False):
                """Solo las cámaras; el resto de equipos, plegado por si alguna no se reconoce."""
                cameras = [d for d in devices if d.is_camera]
                # los que no contestan a la vista: una cámara con mala conexión no puede decir quién es
                silent = [d for d in devices if not d.is_camera and d.mute]
                others = [d for d in devices if not d.is_camera and not d.mute]
                items = [row(d) for d in cameras + silent]
                if silent and not searching:
                    items.append(ft.Text(
                        "Hay equipos que están en la red pero no responden. Si es una cámara, apágala y enciéndela, "
                        "acércala al router y vuelve a buscar.", size=12, color=WARN))
                if searching:
                    items.append(ft.Text("Buscando…", size=12, color=MUTED))
                else:
                    if not cameras:
                        items.append(ft.Text(
                            "No se ha reconocido ninguna cámara. Comprueba que está encendida y en la misma "
                            "red o Wi-Fi que este equipo, o escribe la IP a mano.", size=12, color=WARN))
                    if discovery.cable_unresolved(nets, devices):
                        items.append(ft.Text(
                            "Hay un cable de red sin dirección configurada (169.254.x.x). Si la cámara va por ese cable "
                            "con IP fija (p. ej. 192.168.8.101), pon al adaptador Ethernet de este equipo una IP de la "
                            "misma red (p. ej. 192.168.8.10, máscara 255.255.255.0) y vuelve a buscar.",
                            size=12, color=WARN))
                    if others:
                        def toggle(e):
                            others_open["v"] = not others_open["v"]
                            show(devices)
                            self.page.update()

                        text = "Ocultar los demás equipos" if others_open["v"] else \
                            f"Ver otros equipos de la red que no parecen cámaras ({len(others)})"
                        items.append(ft.TextButton(text, on_click=toggle))
                        if others_open["v"]:
                            items += [row(d) for d in others]
                results.controls = items

            task = asyncio.create_task(asyncio.to_thread(
                discovery.discover, nets, cancel=cancel, known=[c.host for c in self.configs],
                on_device=lambda d: partial.__setitem__(d.ip, partial.get(d.ip) or d),
                progress=lambda n, total: done.update(v=n / total)))
            shown = 0
            while not task.done():
                bar.value = done["v"]
                if len(partial) != shown:  # ir mostrando lo que aparece
                    shown = len(partial)
                    show(discovery.sort_devices(list(partial.values())), searching=True)
                self.page.update()
                await asyncio.sleep(0.25)
            button.disabled, bar.visible = False, False
            if cancel.is_set():
                return
            try:
                devices = {d.ip: d for d in task.result()}
                warnings = []
                for c in self.configs:  # el router puede haber dado esa IP a otra cámara
                    seen = devices.get(c.host)
                    if (seen and seen.model_id and not c.simulate and seen.model_id != c.model_id
                            and seen.model_id in self.catalog.models and c.model_id in self.catalog.models):
                        warnings.append(f"En {c.host} está ahora una {self.catalog.models[seen.model_id].name}, "
                                        f"pero la tienes guardada como {self.catalog.models[c.model_id].name} "
                                        f"(«{c.name}»). Edítala o reserva su IP en el router.")
                        live.pop(c.host, None)
                table = await asyncio.to_thread(discovery.arp_table)
                for first, second in discovery.double_addresses(table, nets):
                    warnings.append(f"El mismo equipo responde en {first} y en {second}. Si es una cámara por Wi-Fi, "
                                    "su IP de cable está en la misma red y fallará a ratos: pon su LAN IP Mode en "
                                    "DHCP (o una IP de otra red) y reiníciala.")
                for ip, dev in live.items():
                    if ip in devices:
                        # lo que la app ya sabe de la cámara manda sobre lo que anuncie su web
                        found = devices[ip]
                        found.brand, found.model_id, found.name = dev.brand, dev.model_id, ""
                        found.evidence.append("ya añadida y conectada")
                    else:
                        devices[ip] = dev
                # guardada pero sin conectar, y el equipo no dice el modelo (p. ej. Sony sin contraseña)
                for c in self.configs:
                    found = devices.get(c.host)
                    if (found and not found.model_id and not c.simulate and c.model_id in self.catalog.models
                            and found.brand == self._model(c).brand):
                        found.model_id, found.name = c.model_id, ""
                        found.evidence.append("modelo según tu lista de cámaras")
                devices = discovery.sort_devices(list(devices.values()))
            except Exception as err:  # p. ej. permiso de red denegado
                results.controls = [ft.Text(f"La búsqueda falló: {err}", size=12, color=WARN)]
            else:
                show(devices)
                results.controls[:0] = [ft.Text(t, size=12, color=WARN) for t in warnings]
            self.page.update()

        button.on_click = search
        info = ft.Row([detected, ft.IconButton(ft.Icons.TUNE, tooltip="Indicar otro rango a mano",
                                               icon_size=18, on_click=toggle_manual)])
        # El margen superior del campo manual evita que se recorte su etiqueta flotante.
        return [button, info, manual, bar], results, cancel


def main(page: ft.Page) -> None:
    CamRemoteApp(page)
