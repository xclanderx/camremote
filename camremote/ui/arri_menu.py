"""MENU de las cámaras ARRI: solo la pantalla, con el árbol y el aspecto de cada modelo.

El árbol (páginas, filas, submenús y variable de cada fila) está en
`data/menus/<modelo>.json`, sacado de la propia cámara o del simulador de ARRI
(ver `tools/arri_menu.py`). Los valores y lo que se puede cambiar salen en vivo
de la cámara. Estilos: «modern» (ALEXA 35, Mini LF), «classic» (ALEXA LF) y «mini» (ALEXA Mini).
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import flet as ft

from ..core.driver import CameraSession, Setting

MENUS = Path(__file__).resolve().parents[1] / "data" / "menus"

DARK, BLUE, INK, GREY = "#282828", "#005CA5", "#282828", "#A5A5A5"
W, H, SIDE, ROW, HEADER, FONT = 800, 480, 265, 80, 40, 26  # medidas de la pantalla original
LF_BLUE, LF_YELLOW = "#55AAFF", "#FFFF00"
MINI_NAVY, MINI_SIDE, MINI_ROW, MINI_HEADER = "#004080", 100, 59, 48

_cache: dict[str, dict | None] = {}


def load_menu(model_id: str) -> dict | None:
    if model_id not in _cache:
        path = MENUS / f"{model_id}.json"
        menu = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        if menu and menu.get("style") == "classic":
            _bind_by_label(menu)
        _cache[model_id] = menu
    return _cache[model_id]


def _bind_by_label(menu: dict) -> None:
    """El menú clásico no declara variables: se toman de los menús modernos cuando el rótulo es
    el mismo en la misma página, o es un rótulo de varias palabras que solo designa una variable."""
    by_page: dict[tuple[str, str], str] = {}
    by_label: dict[str, set[str]] = {}
    for name in ("alexa_mini_lf", "alexa35"):
        path = MENUS / f"{name}.json"
        if not path.exists():
            continue
        for page in json.loads(path.read_text(encoding="utf-8"))["pages"].values():
            for row in page["rows"]:
                if var := row.get("var"):
                    by_page.setdefault((page["title"].lower(), row["label"].lower()), var)
                    by_label.setdefault(row["label"].lower(), set()).add(var)
    for page in menu["pages"].values():
        for row in page["rows"]:
            label = row["label"].lower()
            var = by_page.get((page["title"].lower(), label))
            if not var and " " in label and len(by_label.get(label, ())) == 1:
                var = next(iter(by_label[label]))
            if var and "target" not in row:
                row["var"] = var


def _aliases(var: str) -> tuple[str, ...]:
    """La web pinta algunas filas con una variable de presentación y escribe en otra."""
    return (var, var[:-4]) if var.endswith("Read") else (var, EDITS[var]) if var in EDITS else (var,)


# variable que pinta la fila -> variable que escribe (leído de la acción de la fila en la web de la cámara)
EDITS = {"SensorFormatName": "SensorFormat"}

# casillas que escriben en otras variables: (destinos, invertido). Sin invertir, cada destino recibe lo contrario
# de lo que muestra la fila; invertido, el destino significa lo contrario (p. ej. «bloquear» frente a «desbloqueado»).
TOGGLES = {
    "NetworkWLanIsOn": (("NetworkWLanIsOn_Set",), False),
    "IsMvfTouchUnlocked": (("MvfTouchLock",), True),
    "NetworkWLanAntennaExternalEnable": (("NetworkWLanAntennaExternalDisable",), True),
    "SDI2DirectionIsInput": (("SDI2DirectionIsOutput",), True),
    "ButtonsEVFAllShallLock": (("ButtonEVF_M_ShallLock", "ButtonsWheelScreenShallLock", "ButtonEVFRECShallLock",
                                "ButtonEVFUS1ShallLock", "ButtonEVFUS2ShallLock", "ButtonPEAKShallLock",
                                "ButtonPLAYShallLock", "ButtonEXPShallLock"), False),
    "ButtonsLensAllShallLock": (("ButtonLensIrisShallLock", "ButtonLensRETShallLock", "ButtonLensRET1ShallLock",
                                 "ButtonLensVTRShallLock"), False),
    "ButtonsCamAllShallLock": (("SwitchNDShallLock", "SwitchUSShallLock", "SwitchEIShallLock", "SwitchWBShallLock",
                                "ButtonAWShallLock", "ButtonCamRECShallLock", "ButtonsUser1to8ShallLock"), False),
}


def _toggle(sess: CameraSession, row: dict, settings: dict) -> tuple[bool, list[tuple[str, bool]]] | None:
    """Casilla indirecta: (estado actual, [(variable, valor a enviar)])."""
    spec = TOGGLES.get(row.get("var", ""))
    if not spec or not sess.state.connected:
        return None
    targets, inverted = spec
    names = [n for n in targets if n in settings]
    declared = getattr(sess.driver, "vars", {})
    if not names:
        return None
    if entry := declared.get(row["var"]):
        state = bool(entry.get("value"))
    else:  # la cámara no declara la casilla: se deduce de las variables que sí escribe
        values = [bool(declared[n].get("value")) for n in names if n in declared]
        if not values:
            return None
        state = not any(values) if inverted else all(values)
    return state, [(n, state if inverted else not state) for n in names]


def visible(sess: CameraSession, row: dict) -> bool:
    """La cámara oculta las filas cuya variable no declara (otro accesorio u otra configuración)."""
    declared = getattr(sess.driver, "vars", None)
    var = row.get("var")
    if (not var or not sess.state.connected or not declared or not hasattr(sess.driver, "display")
            or row.get("target") or row.get("cmd") or row.get("push") or row.get("vars")):
        return True
    if any(a in declared for a in _aliases(var)):
        return True
    return var in TOGGLES and any(t in declared for t in TOGGLES[var][0])


def shown_rows(sess: CameraSession, page: dict) -> list[dict]:
    return [r for r in page["rows"] if visible(sess, r)]


class ArriMenu:
    def __init__(self, page: ft.Page, redraw, toast):
        self.page, self.redraw, self.toast = page, redraw, toast
        self.paths: dict[str, list[str]] = {}  # id de cámara -> páginas abiertas, desde la raíz
        self.marks: dict[tuple[str, str], str] = {}  # (cámara, página) -> última fila elegida

    # ------------------------------------------------------------ estado
    def _path(self, cid: str, menu: dict) -> list[str]:
        root, pages = menu["root"], menu["pages"]
        path = [p for p in self.paths.get(cid, []) if p in pages] or [root]
        if len(path) == 1 and menu.get("style") not in ("classic", "mini"):  # como la cámara: abre la primera categoría
            first = next((r["target"] for r in pages[root]["rows"] if "target" in r), None)
            path = [root, first] if first else path
        self.paths[cid] = path
        return path

    def _open(self, cid: str, path: list[str]) -> None:
        self.paths[cid] = path
        self.redraw()

    @staticmethod
    def _settings(sess: CameraSession) -> dict[str, Setting]:
        return {s.name: s for s in sess.driver.settings()} if sess.state.connected else {}

    def _value(self, sess: CameraSession, row: dict, settings: dict) -> tuple[Setting | None, str]:
        var = row.get("var")
        if (names := row.get("vars")) and sess.state.connected:  # texto que la cámara arma con varias variables
            read = getattr(sess.driver, "display", None)
            parts = [p for n in names if read and (p := (read(n) or "").strip())]
            return None, (parts[0] if row.get("first") else " ".join(parts)) if parts else ""
        if not var or not sess.state.connected:
            return None, ""
        for name in _aliases(var):
            if s := settings.get(name):
                if s.kind == "bool":
                    return s, "On" if s.value else "Off"
                return s, "" if s.value is None else s.display()
        read = getattr(sess.driver, "display", None)
        return None, (read(var) if read else None) or ""

    def signature(self, sess: CameraSession, model_id: str) -> tuple:
        """Lo que se ve ahora: si cambia (también desde la propia cámara), hay que redibujar."""
        menu = load_menu(model_id)
        if not menu or not sess.state.connected:
            return ()
        settings = self._settings(sess)
        return tuple(self._value(sess, row, settings)[1]
                     for pid in self._path(sess.config.id, menu)
                     for row in shown_rows(sess, menu["pages"][pid]))

    # ------------------------------------------------------------ dibujo
    def build(self, sess: CameraSession, model_id: str, available: float) -> ft.Control:
        menu = load_menu(model_id)
        assert menu
        settings = self._settings(sess)
        if menu.get("style") == "classic":
            screen = self._classic(sess, menu, settings, available)
        elif menu.get("style") == "mini":
            screen = self._mini(sess, menu, settings, available)
        else:
            screen = self._modern(sess, menu, settings, available)
        return ft.Row([screen], alignment=ft.MainAxisAlignment.CENTER)

    def _modern(self, sess, menu, settings, available) -> ft.Control:
        cid, path, pages = sess.config.id, self._path(sess.config.id, menu), menu["pages"]
        compact = available < 520  # móvil: solo el panel activo, a todo el ancho
        s = min(1.15, available / (W - SIDE if compact else W))
        height = H * s
        body = self._pane(sess, menu, settings, path, len(path) - 1, s, compact)
        if compact:
            return ft.Container(body, width=(W - SIDE) * s, height=height, clip_behavior=ft.ClipBehavior.HARD_EDGE)

        ancestors = path[:-1]
        step = SIDE / max(1, len(ancestors))
        layers: list[ft.Control] = []
        for i, pid in enumerate(ancestors):
            if i == 0:
                layer = self._sidebar(cid, pages, path, s)
            else:
                layer = self._pane(sess, menu, settings, path, i, s, False)
            layers.append(ft.Container(layer, left=i * step * s, top=0, height=height))
        if len(path) > 2:  # niveles anteriores atenuados; pulsarlos vuelve atrás
            for i in range(len(ancestors)):
                layers.append(ft.Container(
                    left=i * step * s, top=0, width=step * s, height=height, bgcolor="#59000000",
                    on_click=lambda e, i=i: self._open(cid, path[:max(2, i + 1)] if i else [path[0], path[1]])))
        return ft.Container(
            ft.Row([ft.Container(ft.Stack(layers, width=SIDE * s, height=height), width=SIDE * s, height=height,
                                 clip_behavior=ft.ClipBehavior.HARD_EDGE, bgcolor=DARK),
                    ft.Container(body, width=(W - SIDE) * s, height=height)], spacing=0),
            width=W * s, height=height, bgcolor=DARK, clip_behavior=ft.ClipBehavior.HARD_EDGE)

    def _sidebar(self, cid, pages, path, s) -> ft.Control:
        rows = []
        for row in pages[path[0]]["rows"]:
            target = row.get("target")
            selected = len(path) > 1 and path[1] == target
            rows.append(ft.Container(
                ft.Text(row["label"], size=FONT * s, color="#FFFFFF", max_lines=2),
                height=ROW * s, width=SIDE * s, padding=ft.Padding.only(left=20 * s, right=6 * s),
                alignment=ft.Alignment.CENTER_LEFT, bgcolor=BLUE if selected else DARK, ink=bool(target),
                on_click=(lambda e, t=target: self._open(cid, [path[0], t])) if target else None))
        return ft.Container(ft.ListView(rows, spacing=0), width=SIDE * s, height=H * s, bgcolor=DARK)

    def _pane(self, sess, menu, settings, path, level, s, compact) -> ft.Control:
        cid, pid = sess.config.id, path[level]
        page = menu["pages"][pid]
        active = level == len(path) - 1
        width = (W - SIDE) * s
        back = [ft.Container(ft.Icon(ft.Icons.CHEVRON_LEFT, color="#FFFFFF", size=30 * s), ink=True,
                             on_click=lambda e: self._open(cid, path[:-1]))] if compact and active and level else []
        header = ft.Container(
            ft.Row([*back, ft.Text(page["title"] or "MENU", size=FONT * s, color="#FFFFFF",
                                   weight=ft.FontWeight.W_600, max_lines=1, expand=True)], spacing=4),
            height=HEADER * s, width=width, bgcolor=DARK, padding=ft.Padding.only(left=20 * s if not back else 4))
        rows = []
        for n, row in enumerate(shown_rows(sess, page)):
            setting, text = self._value(sess, row, settings)
            target = row.get("target")
            toggle = _toggle(sess, row, settings)
            enabled = bool(target or setting or toggle)
            if target:
                selected = not active and path[level + 1] == target
            else:
                selected = active and self.marks.get((cid, pid)) == f"{n}"
            color = "#FFFFFF" if selected else (INK if enabled else GREY)
            right: list[ft.Control] = []
            if toggle or (setting is not None and setting.kind == "bool"):
                on = toggle[0] if toggle else bool(setting.value)
                right = [ft.Icon(ft.Icons.CHECK_BOX if on else ft.Icons.CHECK_BOX_OUTLINE_BLANK,
                                 size=34 * s, color=color)]
            else:
                if text:
                    right.append(ft.Text(text, size=FONT * s, color=color, max_lines=2,
                                         text_align=ft.TextAlign.RIGHT))
                if target:
                    right.append(ft.Icon(ft.Icons.CHEVRON_RIGHT, size=34 * s, color=color))
            rows.append(ft.Container(
                ft.Row([ft.Text(row["label"], size=FONT * s, color=color, max_lines=2, expand=True), *right],
                       spacing=8 * s, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                height=ROW * s, padding=ft.Padding.only(left=20 * s, right=12 * s),
                bgcolor=(BLUE if active else "#6E6E6E") if selected else "#FFFFFF", ink=active,
                on_click=(lambda e, n=n, r=row, st=setting: self._press(sess, path, level, n, r, st))
                if active else None))
        if not rows:
            rows = [ft.Container(ft.Text("Esta página solo se ve en la cámara.", size=22 * s, color=GREY),
                                 padding=20 * s)]
        return ft.Container(
            ft.Column([header, ft.Container(ft.ListView(rows, spacing=0, key=f"{cid}-{pid}"), height=(H - HEADER) * s,
                                            width=width, bgcolor="#FFFFFF")], spacing=0),
            width=width, height=H * s, bgcolor="#FFFFFF")

    def _classic(self, sess, menu, settings, available) -> ft.Control:
        """ALEXA LF: pantalla LCD clásica (400×240), un nivel cada vez."""
        cid, path, pages = sess.config.id, self._path(sess.config.id, menu), menu["pages"]
        pid = path[-1]
        page = pages[pid]
        s = min(1.8, available / 400)
        rows = []
        for n, row in enumerate(shown_rows(sess, page)):
            setting, text = self._value(sess, row, settings)
            target = row.get("target")
            selected = self.marks.get((cid, pid)) == f"{n}"
            color = LF_YELLOW if selected else ("#000000" if target or setting else "#8C8C8C")
            right = ">" if target else text
            rows.append(ft.Container(
                ft.Row([ft.Text(row["label"], size=17 * s, color=color, expand=True, max_lines=1),
                        ft.Text(right, size=17 * s, color=color, max_lines=1)], spacing=8),
                height=34 * s, padding=ft.Padding.symmetric(horizontal=12 * s), ink=True,
                bgcolor="#000000" if selected else "#FFFFFF",
                on_click=lambda e, n=n, r=row, st=setting: self._press(sess, path, len(path) - 1, n, r, st)))

        def key(label: str, action, enabled: bool = True) -> ft.Control:
            return ft.Container(ft.Text(label, size=14 * s, color="#000000" if enabled else "#8C8C8C",
                                        weight=ft.FontWeight.W_600),
                                padding=ft.Padding.symmetric(horizontal=14 * s, vertical=4 * s), ink=enabled,
                                on_click=action if enabled else None)

        title = " > ".join(pages[p]["title"] for p in path[1:]) or page["title"]
        header = ft.Container(
            ft.Row([ft.Text(title.upper(), size=17 * s, color="#000000", expand=True, max_lines=1),
                    key("BACK", lambda e: self._open(cid, path[:-1]), len(path) > 1),
                    key("HOME", lambda e: self._open(cid, path[:1]), len(path) > 1)], spacing=0),
            height=32 * s, bgcolor=LF_BLUE, padding=ft.Padding.only(left=12 * s))
        return ft.Container(
            ft.Column([header, ft.ListView(rows, spacing=0, expand=True, key=f"{cid}-{pid}")], spacing=0),
            width=400 * s, height=240 * s, bgcolor="#FFFFFF", border=ft.Border.all(4, "#000000"))

    def _mini(self, sess, menu, settings, available) -> ft.Control:
        """ALEXA Mini: lista de 800×480 con HOME / MENU / BACK a la izquierda, un nivel cada vez."""
        cid, path, pages = sess.config.id, self._path(sess.config.id, menu), menu["pages"]
        pid = path[-1]
        page = pages[pid]
        compact = available < 520  # móvil: sin la columna negra; se vuelve desde la cabecera
        s = min(1.15, available / (W - MINI_SIDE if compact else W))
        width, deeper = (W - MINI_SIDE) * s, len(path) > 1
        cursor = self.marks.get((cid, pid), "0")  # la cámara siempre tiene una fila bajo el cursor
        rows = []
        for n, row in enumerate(shown_rows(sess, page)):
            setting, text = self._value(sess, row, settings)
            target = row.get("target")
            toggle = _toggle(sess, row, settings)
            selected = cursor == f"{n}"
            color = LF_YELLOW if selected else ("#000000" if target or setting or toggle else "#808080")
            right: list[ft.Control] = []
            if toggle or (setting is not None and setting.kind == "bool"):
                on = toggle[0] if toggle else bool(setting.value)
                right = [ft.Icon(ft.Icons.CHECK_BOX if on else ft.Icons.CHECK_BOX_OUTLINE_BLANK,
                                 size=40 * s, color=color)]
            else:
                if text:
                    right.append(ft.Text(text, size=34 * s, color=color, max_lines=1))
                if target:
                    right.append(ft.Icon(ft.Icons.ARROW_RIGHT_ALT, size=46 * s, color=color))
            rows.append(ft.Container(
                ft.Row([ft.Text(row["label"], size=34 * s, color=color, max_lines=1, expand=True), *right],
                       spacing=8 * s, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                height=MINI_ROW * s, padding=ft.Padding.only(left=6 * s, right=14 * s), ink=True,
                bgcolor="#000000" if selected else "#FFFFFF",
                on_click=lambda e, n=n, r=row, st=setting: self._press(sess, path, len(path) - 1, n, r, st)))

        def side(label: str, action) -> ft.Control:
            return ft.Container(ft.Text(label, size=26 * s, color="#FFFFFF" if deeper else "#808080",
                                        weight=ft.FontWeight.W_600),
                                width=90 * s, height=60 * s, alignment=ft.Alignment.CENTER, bgcolor="#303030",
                                border_radius=ft.BorderRadius.only(top_right=10 * s, bottom_right=10 * s),
                                ink=deeper, on_click=action if deeper else None)

        body: list[ft.Control] = []
        if deeper:  # la raíz no lleva cabecera
            back = [ft.Container(ft.Icon(ft.Icons.CHEVRON_LEFT, color="#FFFFFF", size=34 * s), ink=True,
                                 on_click=lambda e: self._open(cid, path[:-1]))] if compact else []
            body.append(ft.Container(
                ft.Row([*back, ft.Text(page["title"], size=34 * s, color="#FFFFFF", max_lines=1, expand=True,
                                       weight=ft.FontWeight.W_600)], spacing=4),
                height=MINI_HEADER * s, width=width, bgcolor=MINI_NAVY, padding=ft.Padding.only(left=6 * s),
                border=ft.Border.only(bottom=ft.BorderSide(2, "#000000"))))
        height = H * s - (MINI_HEADER * s if deeper else 0)
        body.append(ft.Container(ft.ListView(rows, spacing=0, key=f"{cid}-{pid}"), width=width, height=height,
                                 bgcolor="#FFFFFF"))
        screen = ft.Container(ft.Column(body, spacing=0), width=width, height=H * s, bgcolor="#FFFFFF")
        if not compact:
            column = ft.Column([side("HOME", lambda e: self._open(cid, path[:1])),
                                ft.Container(ft.Text("M\nE\nN\nU", size=34 * s, color="#808080",
                                                     text_align=ft.TextAlign.CENTER),
                                             height=360 * s, width=MINI_SIDE * s, alignment=ft.Alignment.CENTER),
                                side("BACK", lambda e: self._open(cid, path[:-1]))], spacing=0)
            screen = ft.Row([ft.Container(column, width=MINI_SIDE * s, height=H * s, bgcolor="#000000"), screen],
                            spacing=0, tight=True)
        return ft.Container(screen, bgcolor="#000000", clip_behavior=ft.ClipBehavior.HARD_EDGE)

    # ------------------------------------------------------------ pulsaciones
    def _press(self, sess, path, level, index, row, setting: Setting | None) -> None:
        cid, pid = sess.config.id, path[level]
        if target := row.get("target"):
            self.marks[(cid, pid)] = f"{index}"
            self._open(cid, [*path[:level + 1], target])
            return
        settings = self._settings(sess)
        if toggle := _toggle(sess, row, settings):
            self.marks[(cid, pid)] = f"{index}"
            self._toggle_press(sess, row["label"], toggle[1], any(settings[n].sensitive for n, _ in toggle[1]))
            return
        if setting is None:
            if not sess.state.connected:
                self.toast("Conecta la cámara para cambiar este ajuste.")
            elif row.get("var"):
                self.toast("La cámara no permite cambiarlo ahora (solo lectura).")
            else:
                self.toast("Esta orden solo se puede hacer en la propia cámara.")
            return
        self.marks[(cid, pid)] = f"{index}"
        if setting.kind == "bool":
            self._apply(sess, setting, row["label"], not setting.value)
        else:
            style = (load_menu(sess.config.model_id) or {}).get("style")
            self._editor(sess, setting, row["label"], style)
        self.redraw()

    def _toggle_press(self, sess, label: str, changes: list[tuple[str, bool]], sensitive: bool) -> None:
        """Casilla que escribe en una o varias variables distintas de la que muestra."""
        def send(e=None):
            if e is not None:
                self.page.pop_dialog()
            for name, value in changes:
                sess.set_setting(name, value)

        if not sensitive:
            send()
        else:
            self.page.show_dialog(ft.AlertDialog(
                title=ft.Text("¿Seguro?"),
                content=ft.Text(f"Cambiar «{label}» puede cortar la conexión con la cámara."),
                actions=[ft.TextButton("Cancelar", on_click=lambda e: self.page.pop_dialog()),
                         ft.Button("Cambiar", bgcolor="#E5322D", color="white", on_click=send)]))
        self.redraw()

    def _apply(self, sess, setting: Setting, label: str, value) -> None:
        if not setting.sensitive:
            sess.set_setting(setting.name, value)
            return

        def confirmed(e):
            self.page.pop_dialog()
            sess.set_setting(setting.name, value)

        self.page.show_dialog(ft.AlertDialog(
            title=ft.Text("¿Seguro?"),
            content=ft.Text(f"Cambiar «{label}» puede cortar la conexión con la cámara o afectar a su "
                            "configuración. Puede que haya que deshacerlo en la propia cámara."),
            actions=[ft.TextButton("Cancelar", on_click=lambda e: self.page.pop_dialog()),
                     ft.Button("Cambiar", bgcolor="#E5322D", color="white", on_click=confirmed)]))

    def _editor(self, sess, setting: Setting, label: str, style: str | None = None) -> None:
        """Editor como el de la cámara: título, valores en blanco y «cancel» / «set» abajo."""
        s = min(1.0, ((self.page.width or 1280) - 40) / 655)
        chosen = {"v": setting.value}
        lcd = style in ("classic", "mini")
        title_color = MINI_NAVY if style == "mini" else (LF_BLUE if style == "classic" else DARK)
        mark, mark_text = ("#000000", LF_YELLOW) if lcd else (BLUE, "#FFFFFF")
        field = None

        def done(e):
            value = chosen["v"]
            if field is not None:
                text = (field.value or "").strip()
                if setting.kind == "str":
                    value = text
                else:
                    try:
                        number = float(re.sub(",", ".", text))
                    except ValueError:
                        field.error = "Escribe un número"
                        field.update()
                        return
                    value = int(number) if number.is_integer() else number
            self.page.pop_dialog()
            if value != setting.value:
                self._apply(sess, setting, label, value)

        if setting.kind == "enum":
            items: list[ft.Control] = []

            def paint():
                items.clear()
                for text, v in setting.options:
                    on = v == chosen["v"]
                    items.append(ft.Container(
                        ft.Text(text, size=(36 if on else 28) * s, color=mark_text if on else INK),
                        height=64 * s, padding=ft.Padding.only(left=45 * s), alignment=ft.Alignment.CENTER_LEFT,
                        bgcolor=mark if on else "#FFFFFF", ink=True, on_click=lambda e, v=v: pick(v)))

            def pick(v):
                chosen["v"] = v
                paint()
                self.page.update()

            paint()
            listing = ft.ListView(items, spacing=0)
            body: ft.Control = listing
            current = next((i for i, (_, v) in enumerate(setting.options) if v == setting.value), 0)
        else:
            bounds = f"{setting.min:g} … {setting.max:g}" if setting.min is not None and setting.max is not None else None
            field = ft.TextField(value="" if setting.value is None else str(setting.value), helper=bounds,
                                 autofocus=True, color=INK, text_size=34 * s, border_color=BLUE, on_submit=done)
            body = ft.Container(field, padding=40 * s, alignment=ft.Alignment.CENTER)

        def tab(text, action) -> ft.Control:
            return ft.Container(ft.Text(text, size=24 * s, color="#FFFFFF"), width=135 * s, height=48 * s,
                                alignment=ft.Alignment.CENTER, border=ft.Border.all(1, GREY),
                                border_radius=6, ink=True, on_click=action)

        content = ft.Column([
            ft.Container(ft.Text(label, size=FONT * s, color="#000000" if style == "classic" else "#FFFFFF"),
                         height=60 * s, bgcolor=title_color,
                         alignment=ft.Alignment.CENTER),
            ft.Container(body, height=355 * s, bgcolor="#FFFFFF"),
            ft.Container(ft.Row([tab("cancel", lambda e: self.page.pop_dialog()), tab("set", done)],
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                         height=65 * s, bgcolor=DARK, padding=ft.Padding.symmetric(horizontal=65 * s))],
            spacing=0, tight=True, width=655 * s, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.page.show_dialog(ft.AlertDialog(content=content, content_padding=0, bgcolor=DARK,
                                             inset_padding=ft.Padding.all(10),
                                             shape=ft.RoundedRectangleBorder(radius=2)))
        if setting.kind == "enum" and current > 2:  # que el valor actual quede a la vista, como en la cámara
            async def reveal():
                await asyncio.sleep(0.3)
                await listing.scroll_to(offset=(current - 2) * 64 * s, duration=0)

            self.page.run_task(reveal)
