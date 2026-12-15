"""Asistente «Igualar cámaras», perfiles de configuración y «Igualar time code»."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import flet as ft

from ..core import match
from ..core.params import PARAM_INFO, Param, format_value
from ..core.profiles import ProfileStore, dump
from ..core.sync import TimecodeRun
from .arri_menu import _aliases, load_menu
from .widgets import MUTED, OK_GREEN, REC_RED, TEXT, WARN, letter_badge, section_label

WIDTH = 520
STEPS = ("Cámaras", "Qué igualar", "Revisar", "Resultado")


class Assistant:
    def __init__(self, app, profiles: ProfileStore):
        self.app = app
        self.page: ft.Page = app.page
        self.store = profiles
        self.profile: dict | None = None  # perfil que se está enviando (None: se copia de una cámara)

    # ------------------------------------------------------------ utilidades
    def _connected(self) -> list:
        return [(cfg, s) for cfg in self.app.configs
                if (s := self.app.sessions.get(cfg.id)) and s.state.connected]

    def _badge(self, cfg, extra: str = "") -> ft.Row:
        return ft.Row([letter_badge(cfg.letter, self.app._color(cfg), 22),
                       ft.Text(cfg.name + extra, size=14, color=TEXT)], spacing=8, tight=True)

    def _recording(self, sessions) -> list[str]:
        return [s.config.name for s in sessions if s.state.values.get(Param.REC)]

    def _open(self, title: str) -> None:
        self.body = ft.Column(spacing=10, scroll=ft.ScrollMode.AUTO, expand=True)
        self.title = ft.Text(title, size=20, weight=ft.FontWeight.W_700, color=TEXT)
        self.dialog = ft.AlertDialog(
            modal=True, title=self.title,
            content=ft.Container(self.body, width=min(WIDTH, (self.page.width or 1280) - 80),
                                 height=min(480, (self.page.height or 800) - 200)))
        self.page.show_dialog(self.dialog)

    def _show(self, controls: list, actions: list) -> None:
        self.body.controls = controls
        self.dialog.actions = actions
        self.page.update()

    def _cancel(self, label: str = "Cancelar") -> ft.Control:
        return ft.TextButton(label, on_click=lambda e: self.page.pop_dialog())

    # ------------------------------------------------------------ paso 1
    def start(self) -> None:
        cameras = self._connected()
        if len(cameras) < 2:
            self.app.toast("Hacen falta al menos dos cámaras conectadas para igualarlas.")
            return
        selected = self.app.selected
        self.source_id = selected if any(c.id == selected for c, _ in cameras) else cameras[0][0].id
        self.target_ids = {c.id for c, _ in cameras} - {self.source_id}
        self.keys: set[str] = set()
        self.with_tc = False
        self.query = ""
        self.profile = None
        self._open("Igualar cámaras")
        self.step_cameras()

    def _heading(self, step: int) -> ft.Control:
        if self.profile:
            return section_label(f"Perfil «{self.profile['name']}»")
        return section_label(f"Paso {step + 1} de {len(STEPS)} · {STEPS[step]}")

    def step_cameras(self) -> None:
        cameras = self._connected()

        def pick_source(e):
            self.source_id = e.control.value
            self.target_ids = {c.id for c, _ in cameras} - {self.source_id}
            self.keys.clear()
            self.step_cameras()

        def toggle(e, cid):
            self.target_ids ^= {cid}
            self.step_cameras()

        source = ft.RadioGroup(
            value=self.source_id, on_change=pick_source,
            content=ft.Column([ft.Row([ft.Radio(value=c.id), self._badge(c)], spacing=4) for c, _ in cameras],
                              spacing=0))
        targets = [ft.Row([ft.Checkbox(value=c.id in self.target_ids, on_change=lambda e, i=c.id: toggle(e, i)),
                           self._badge(c)], spacing=4) for c, _ in cameras if c.id != self.source_id]
        self._show([self._heading(0), ft.Text("Copiar los ajustes de:", color=MUTED), source,
                    ft.Text("a estas cámaras:", color=MUTED), *targets],
                   [self._cancel(), ft.Button("Siguiente", disabled=not self.target_ids,
                                              on_click=lambda e: self.step_what())])

    # ------------------------------------------------------------ paso 2
    def _source(self):
        return self.app.sessions[self.source_id]

    def _menu_settings(self, source=None) -> list[tuple[str, str, str, str]]:
        """[(clave, sección del menú, rótulo, valor)] de lo que se puede copiar, con los nombres de la cámara."""
        source = source or self._source()
        own = match.settings_of(source)
        menu = load_menu(source.config.model_id)
        rows: dict[str, tuple[str, str]] = {}
        if menu:
            for page in menu["pages"].values():
                for row in page["rows"]:
                    for name in _aliases(row.get("var", "")):
                        if name in own and match.copyable(name, own[name]):
                            rows.setdefault(name, (page["title"].title() or "Menú", row["label"]))
                            break
        else:
            rows = {n: (s.group, s.label) for n, s in own.items() if match.copyable(n, s)}
        # los básicos ya tienen su propia casilla arriba
        basic = {"ExposureIndex", "FPSNominal", "ShutterNominal", "WBCurrentKelvin", "WBCurrentColorComp",
                 "NDFilterPosition"}
        return sorted(((f"s:{n}", group, label, own[n].display()) for n, (group, label) in rows.items()
                       if n not in basic), key=lambda r: (r[1], r[2]))

    def step_what(self) -> None:
        source = self._source()
        self.settings_rows = self._menu_settings()
        self.labels = {key: f"{group} › {label}" for key, group, label, _ in self.settings_rows}

        def toggle(e, key):
            self.keys.add(key) if e.control.value else self.keys.discard(key)
            self._refresh_next()

        self._toggle = toggle
        basic = []
        for param in match.BASIC:
            value = source.state.values.get(param)
            if value is None or param in source.state.unsupported:
                continue
            key = f"p:{param.value}"
            basic.append(ft.Checkbox(label=f"{PARAM_INFO[param].label}:  {format_value(param, value)}",
                                     value=key in self.keys, on_change=lambda e, k=key: toggle(e, k)))

        def tc(e):
            self.with_tc = e.control.value
            self._refresh_next()

        self.results_box = ft.Column(spacing=0)
        search = ft.TextField(label=f"Buscar entre {len(self.settings_rows)} ajustes del menú", value=self.query,
                              prefix_icon=ft.Icons.SEARCH, width=WIDTH, on_change=lambda e: self._search(e.control.value))
        self.next_button = ft.Button("Revisar", on_click=lambda e: self.step_review())
        self._fill_results()
        self._show([self._heading(1), ft.Row([ft.Container(box, width=240) for box in basic], wrap=True, spacing=8, run_spacing=0),
                    ft.Checkbox(label="Time code (hora de este equipo)", value=self.with_tc, on_change=tc),
                    ft.Divider(), search, self.results_box],
                   [self._cancel(), ft.TextButton("Atrás", on_click=lambda e: self.step_cameras()), self.next_button])
        self._refresh_next()

    def _refresh_next(self) -> None:
        self.next_button.disabled = not (self.keys or self.with_tc)
        self.next_button.text = f"Revisar ({len(self.keys) + self.with_tc})"
        self.page.update()

    def _search(self, text: str) -> None:
        self.query = text
        self._fill_results()
        self.page.update()

    def _fill_results(self) -> None:
        words = self.query.lower().split()
        found = [r for r in self.settings_rows
                 if (words and all(w in f"{r[1]} {r[2]}".lower() for w in words)) or (not words and r[0] in self.keys)]
        self.results_box.controls = [
            ft.Checkbox(label=f"{group} › {label}:  {value}", value=key in self.keys,
                        on_change=lambda e, k=key: self._toggle(e, k)) for key, group, label, value in found[:30]]
        if words and not found:
            self.results_box.controls = [ft.Text("Nada coincide.", color=MUTED)]
        elif len(found) > 30:
            self.results_box.controls.append(ft.Text(f"{len(found) - 30} más: afina la búsqueda.", color=MUTED))

    # ------------------------------------------------------------ paso 3
    def step_review(self) -> None:
        targets = [s for cfg, s in self._connected() if cfg.id in self.target_ids]
        if self.profile:
            source, items = None, self.profile["items"]
        else:
            source = self._source()
            items = match.snapshot(source, list(self.keys), self.labels)
        self.changes = match.plan(items, targets)
        out: list[ft.Control] = [self._heading(2)]
        for session in targets:
            out.append(self._badge(session.config))
            mine = [c for c in self.changes if c.cid == session.config.id]
            same = sum(c.same for c in mine)
            if self.profile and same:  # con un perfil entero, solo interesa lo que difiere
                out.append(ft.Text(f"{same} ajuste(s) ya coinciden.", size=13, color=MUTED))
                mine = [c for c in mine if not c.same]
            if self.profile:  # de un modelo a otro hay decenas que no existen: una línea basta
                absent = [c for c in mine if c.problem and c.problem.startswith("esta cámara no tiene")]
                if absent:
                    out.append(ft.Text(f"{len(absent)} ajuste(s) no existen en esta cámara o no deja cambiarlos ahora.",
                                       size=13, color=WARN))
                    mine = [c for c in mine if c not in absent]
            for change in mine:
                if change.problem:
                    text, color = f"{change.label}: no se cambia, {change.problem}", WARN
                elif change.same:
                    text, color = f"{change.label}: ya está en {change.new}", MUTED
                else:
                    text, color = f"{change.label}:  {change.old}  →  {change.new}", TEXT
                out.append(ft.Text(text, size=13, color=color))
        tc_sessions = [source, *targets] if self.with_tc else []
        if self.with_tc:
            out += [ft.Divider(), ft.Text("Time code: la referencia y las elegidas reciben a la vez la hora de este "
                                          "equipo.", size=13, color=TEXT), *self._tc_notes(tc_sessions)]
        recording = self._recording([*([source] if source else []), *targets])
        if recording:
            out.append(ft.Text("Grabando: " + ", ".join(recording) + ". Para antes de igualar.", color=REC_RED))
        todo = sum(c.applicable for c in self.changes)
        if self.with_tc:
            label = f"Aplicar {todo} cambio(s) y time code" if todo else "Igualar time code"
        else:
            label = f"Aplicar {todo} cambio(s)"
        back = (lambda e: self.step_profile_targets()) if self.profile else (lambda e: self.step_what())
        self._show(out, [self._cancel(), ft.TextButton("Atrás", on_click=back),
                         ft.Button(label, disabled=bool(recording) or not (todo or self.with_tc),
                                   on_click=lambda e: self.page.run_task(self.apply, tc_sessions))])

    # ------------------------------------------------------------ paso 4
    async def apply(self, tc_sessions: list) -> None:
        todo = [c for c in self.changes if c.applicable]
        results: dict[tuple[str, str], str | None] = {}

        def report(change, error):
            results[(change.cid, change.key)] = error

        self._show([self._heading(3), ft.ProgressRing(), ft.Text("Aplicando…", color=MUTED)], [])

        async def send(batch: list) -> None:
            for change in batch:
                results.pop((change.cid, change.key), None)
            for cid in {c.cid for c in batch}:
                self.app.sessions[cid].apply_changes([c for c in batch if c.cid == cid], report)
            for _ in range(1800):  # hasta 3 minutos: algunos cambios reinician la señal
                if all((c.cid, c.key) in results for c in batch):
                    break
                await asyncio.sleep(0.1)

        await send(todo)
        # unos ajustes dependen de otros (cadencia, formato…): una segunda pasada con lo que no quedó
        again = [c for c in todo if results.get((c.cid, c.key))
                 or match.still_different(self.app.sessions[c.cid], c)]
        if again:
            await send(again)

        out: list[ft.Control] = [self._heading(3)]
        for cid in [c.id for c in self.app.configs if any(x.cid == c.id for x in todo)]:
            session = self.app.sessions[cid]
            out.append(self._badge(session.config))
            mine = [c for c in todo if c.cid == cid]
            if self.profile and len(mine) > 12:  # solo lo que falló, y el recuento del resto
                ok = [c for c in mine if not results.get((cid, c.key), "x")
                      and not match.still_different(session, c)]
                out.append(ft.Text(f"✓ {len(ok)} ajuste(s) aplicados", size=13, color=OK_GREEN))
                mine = [c for c in mine if c not in ok]
            for change in mine:
                key = (cid, change.key)
                error = results.get(key, "sin respuesta")
                if not error and match.still_different(session, change):
                    error = "se aplicó, pero otro cambio lo ha vuelto a mover"
                out.append(ft.Text(f"✗ {change.label}: {error}" if error else f"✓ {change.label}: {change.new}",
                                   size=13, color=WARN if error else OK_GREEN))
        if tc_sessions:
            run = await self._send_timecode(tc_sessions, None)
            out += [ft.Divider(), *self._tc_report(run)]
        self._show(out, [ft.Button("Cerrar", on_click=lambda e: self.page.pop_dialog())])

    # ------------------------------------------------------------ perfiles
    def profiles(self, camera_id: str | None = None) -> None:
        self.profile = None
        self.with_tc = False
        self._open("Perfiles de configuración")
        self.step_profiles(camera_id)

    def step_profiles(self, camera_id: str | None = None) -> None:
        cameras = self._connected()
        ids = [c.id for c, _ in cameras]
        chosen = camera_id if camera_id in ids else (self.app.selected if self.app.selected in ids else
                                                     (ids[0] if ids else None))
        camera = ft.Dropdown(label="Cámara", value=chosen, width=260,
                             options=[ft.DropdownOption(key=c.id, text=f"{c.letter} · {c.name}") for c, _ in cameras])
        name = ft.TextField(label="Nombre del perfil", width=260)

        def save(e):
            title = (name.value or "").strip()
            if not title or not camera.value:
                name.error = "Pon un nombre" if camera.value else "No hay cámara conectada"
                name.update()
                return
            if self.store.exists(title) and save_button.data != title:
                save_button.data, save_button.text = title, "Sustituir el que ya existe"
                self.page.update()
                return
            session = self.app.sessions[camera.value]
            rows = self._menu_settings(session)
            labels = {key: f"{group} › {label}" for key, group, label, _ in rows}
            items = match.snapshot(session, None, labels)
            profile = self.store.save(title, session.config.model_id, session.config.name, items)
            self.step_profiles(camera.value)
            self.page.run_task(self._export, profile, True)  # pregunta dónde dejarlo en el ordenador

        save_button = ft.Button("Guardar perfil", icon=ft.Icons.SAVE, disabled=not cameras, on_click=save)
        stored = []
        for profile in self.store.list():
            model = self.app.catalog.models.get(profile["model_id"])
            stored.append(ft.Row([
                ft.Column([ft.Text(profile["name"], size=15, color=TEXT, weight=ft.FontWeight.W_600),
                           ft.Text(f"{model.name if model else profile['camera']} · {len(profile['items'])} ajustes · "
                                   f"{profile['saved']}", size=12, color=MUTED)], spacing=1, expand=True),
                ft.Button("Enviar", icon=ft.Icons.SEND, on_click=lambda e, p=profile: self.send_profile(p)),
                ft.OutlinedButton("Guardar en…", icon=ft.Icons.SAVE_ALT,
                                  on_click=lambda e, p=profile: self.page.run_task(self._export, p)),
                ft.IconButton(ft.Icons.DELETE_OUTLINE, tooltip="Borrar perfil",
                              on_click=lambda e, p=profile: self._confirm_delete(p))]))
        self._show([section_label("Guardar desde una cámara"), camera, name, save_button, ft.Divider(),
                    section_label("Perfiles guardados"),
                    *(stored or [ft.Text("Todavía no hay ninguno.", color=MUTED)]),
                    ft.OutlinedButton("Cargar desde el ordenador", icon=ft.Icons.UPLOAD_FILE,
                                      on_click=lambda e: self.page.run_task(self._import))],
                   [self._cancel("Cerrar")])

    async def _export(self, profile: dict, just_saved: bool = False) -> None:
        data = dump(profile)
        try:
            path = await ft.FilePicker().save_file(
                dialog_title="Guardar perfil", file_name=f"{profile['name']}.json",
                file_type=ft.FilePickerFileType.CUSTOM, allowed_extensions=["json"], src_bytes=data)
            if not path:
                # cancelado (en navegador y móvil el propio diálogo escribe el archivo)
                if just_saved and not self.page.web and self.page.platform.is_desktop():
                    self.app.toast(f"«{profile['name']}» queda solo en la app. Con «Guardar en…» eliges carpeta.")
                return
            if not self.page.web and self.page.platform.is_desktop():
                path = path if path.lower().endswith(".json") else path + ".json"
                Path(path).write_bytes(data)
        except Exception as e:  # carpeta sin permiso, disco lleno…
            self.app.toast(f"No se ha podido guardar: {e}")
            return
        self.app.toast(f"Perfil guardado en {path}")

    async def _import(self) -> None:
        try:
            files = await ft.FilePicker().pick_files(
                dialog_title="Cargar perfil", file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["json"], allow_multiple=True, with_data=True)
        except Exception as e:
            self.app.toast(f"No se ha podido abrir: {e}")
            return
        loaded, failed = [], []
        for file in files or []:
            try:
                data = file.bytes if file.bytes is not None else Path(file.path).read_bytes()
                loaded.append(self.store.add(data, file.name)["name"])
            except (OSError, ValueError, TypeError):
                failed.append(file.name)
        if not files:
            return
        self.step_profiles()
        message = ["Cargado: " + ", ".join(loaded)] if loaded else []
        if failed:
            message.append("No son perfiles de CamRemote: " + ", ".join(failed))
        self.app.toast(". ".join(message))

    def _confirm_delete(self, profile: dict) -> None:
        def delete(e):
            self.store.delete(profile["name"])
            self.step_profiles()

        self._show([ft.Text(f"¿Borrar el perfil «{profile['name']}»? No se puede deshacer.", color=TEXT)],
                   [ft.TextButton("Cancelar", on_click=lambda e: self.step_profiles()),
                    ft.Button("Borrar", bgcolor=REC_RED, color="white", on_click=delete)])

    def send_profile(self, profile: dict) -> None:
        cameras = self._connected()
        if not cameras:
            self.app.toast("No hay cámaras conectadas.")
            return
        self.profile = profile
        same_model = {c.id for c, _ in cameras if c.model_id == profile["model_id"]}
        self.target_ids = same_model or set()
        self.step_profile_targets()

    def step_profile_targets(self) -> None:
        profile = self.profile
        cameras = self._connected()

        def toggle(e, cid):
            self.target_ids ^= {cid}
            self.step_profile_targets()

        boxes = [ft.Row([ft.Checkbox(value=c.id in self.target_ids, on_change=lambda e, i=c.id: toggle(e, i)),
                         self._badge(c, "" if c.model_id == profile["model_id"] else "  (otro modelo)")], spacing=4)
                 for c, _ in cameras]
        other = any(c.id in self.target_ids and c.model_id != profile["model_id"] for c, _ in cameras)
        self._show([self._heading(0), ft.Text("Enviar a estas cámaras:", color=MUTED), *boxes,
                    *([ft.Text("El perfil es de otro modelo: solo se aplicará lo que coincida.", size=13,
                               color=WARN)] if other else [])],
                   [ft.TextButton("Atrás", on_click=lambda e: self.profiles()),
                    ft.Button("Revisar", disabled=not self.target_ids, on_click=lambda e: self.step_review())])

    # ------------------------------------------------------------ time code
    def _tc_notes(self, sessions: list) -> list[ft.Control]:
        out: list[ft.Control] = []
        rates = set()
        for session in sessions:
            info = session.driver.timecode_info()
            if not info:
                out.append(ft.Text(f"{session.config.name}: no admite ajustar el time code desde la app.",
                                   size=13, color=WARN))
                continue
            rates.add(info["rate"])
            if not info["ready"]:
                out.append(ft.Text(f"{session.config.name}: pasará a modo Preset y Free run.", size=13, color=WARN))
        if len(rates) > 1:
            out.append(ft.Text("Las cadencias de proyecto no coinciden (" + ", ".join(sorted(map(str, rates)))
                               + "): los cuadros del time code no serán comparables.", size=13, color=WARN))
        return out

    async def _send_timecode(self, sessions: list, manual) -> TimecodeRun | None:
        usable = [s for s in sessions if s.driver.timecode_info()]
        if not usable:
            return None
        drop = any(s.driver.timecode_info()["drop"] for s in usable)
        run = TimecodeRun({s.config.id: s.config.name for s in usable}, manual, drop)
        for session in usable:
            session.record_sync(run)
        for _ in range(300):
            # el disparo informa antes de que termine la medición del desfase
            if run.done and len(run.offsets) >= len(run.names) - len(run.failures()):
                break
            await asyncio.sleep(0.1)
        return run

    def _tc_report(self, run: TimecodeRun | None) -> list[ft.Control]:
        if run is None:
            return [ft.Text("Ninguna cámara admite ajustar el time code.", color=WARN)]
        out: list[ft.Control] = [ft.Text(f"Time code enviado: {run.text()}  (diferencia de envío "
                                         f"{run.spread_ms()} ms)", size=13, color=TEXT)]
        for cid, name in run.names.items():
            error = run.results.get(cid, ("sin respuesta", None))[0]
            offset = run.offsets.get(cid)
            if error:
                out.append(ft.Text(f"✗ {name}: {error}", size=13, color=REC_RED))
            elif offset is None:
                out.append(ft.Text(f"? {name}: enviado, sin poder comprobarlo", size=13, color=WARN))
            else:
                good = abs(offset) < 0.5
                out.append(ft.Text(f"{'✓' if good else '✗'} {name}: {offset:+.2f} s respecto al valor enviado",
                                   size=13, color=OK_GREEN if good else WARN))
        measured = [v for v in run.offsets.values() if v is not None]
        if len(measured) > 1:
            out.append(ft.Text(f"Diferencia entre cámaras: {max(measured) - min(measured):.2f} s (medida por red, "
                               "aproximada). Para exactitud de cuadro, sincroniza por el conector TC.",
                               size=12, color=MUTED))
        return out

    # ------------------------------------------------------------ solo time code
    def timecode(self) -> None:
        cameras = self._connected()
        if not cameras:
            self.app.toast("No hay cámaras conectadas.")
            return
        sessions = [s for _, s in cameras]
        mode = ft.RadioGroup(value="clock", content=ft.Column([
            ft.Radio(value="clock", label=f"Hora de este equipo (ahora {time.strftime('%H:%M:%S')})"),
            ft.Radio(value="manual", label="Un valor concreto")], spacing=0))
        value = ft.TextField(label="Time code (HH:MM:SS:FF)", value="01:00:00:00", width=220)
        recording = self._recording(sessions)

        def send(e):
            manual = None
            if mode.value == "manual":
                parts = (value.value or "").replace(";", ":").replace(".", ":").split(":")
                ok = len(parts) == 4 and all(p.strip().isdigit() for p in parts)
                numbers = tuple(int(p) for p in parts) if ok else ()
                if not ok or not (numbers[0] < 24 and numbers[1] < 60 and numbers[2] < 60 and numbers[3] < 60):
                    value.error = "Formato HH:MM:SS:FF"
                    value.update()
                    return
                manual = numbers
            self.page.run_task(self._run_timecode, sessions, manual)

        self._open("Igualar time code")
        self._show([ft.Row([self._badge(c) for c, _ in cameras], wrap=True, spacing=16), mode, value,
                    *self._tc_notes(sessions),
                    *([ft.Text("Grabando: " + ", ".join(recording) + ". Para antes de cambiar el time code.",
                               color=REC_RED)] if recording else [])],
                   [self._cancel(), ft.Button("Igualar", disabled=bool(recording), on_click=send)])

    async def _run_timecode(self, sessions: list, manual) -> None:
        self._show([ft.ProgressRing(), ft.Text("Enviando y comprobando…", color=MUTED)], [])
        run = await self._send_timecode(sessions, manual)
        self._show(self._tc_report(run), [ft.Button("Cerrar", on_click=lambda e: self.page.pop_dialog())])
