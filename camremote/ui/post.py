"""Diálogo «Jam sync»: dejar las cámaras enganchadas al time code de una de ellas."""
from __future__ import annotations

import asyncio
import re

import flet as ft

from ..core import match
from .assistant import Assistant
from .widgets import MUTED, OK_GREEN, REC_RED, TEXT, WARN, section_label

# avisos que declara la propia cámara sobre la señal de time code
WARNINGS = {"TCWarningInSignalMissing": "no le llega señal por el conector TC",
            "TCWarningJamSyncNeeded": "pide hacer jam sync",
            "TCWarningInSignalFpsMismatch": "la cadencia de la señal no coincide",
            "TCWarningInSignalIncompatible": "la señal no es compatible",
            "TCWarningInSignalDropMismatch": "la señal tiene otro modo drop frame",
            "TCWarningBNCNotLTC": "la señal no es time code (LTC)"}


def norm(label: str) -> str:
    """«Jam sync» y «JAMSYNC» son la misma opción según el modelo."""
    return re.sub(r"\s", "", label).lower()


def mode_of(session) -> tuple[str, str]:
    """(variable que fija el modo de TC, texto de Jam sync). La ALEXA 35 lo hace con TCModeGui."""
    if "TCModeGui" in match.settings_of(session):
        return "TCModeGui", "Jam Sync (TC in)"
    return "TCMode", "Jam sync"


class PostDialogs(Assistant):
    # ------------------------------------------------------------ jam sync
    def jam(self) -> None:
        cameras = self._connected()
        if len(cameras) < 2:
            self.app.toast("Hacen falta al menos dos cámaras conectadas.")
            return
        self.source_id = cameras[0][0].id
        self.source_ready = False
        self.results: dict[str, list[tuple[str, str]]] = {}  # id -> [(texto, color)]
        self._open("Jam sync")
        self.step_jam()

    def _tc_state(self, session) -> str:
        own = match.settings_of(session)
        parts = [own[n].display() for n in ("TCMode", "TCConnectorMode") if n in own]
        return " · ".join(parts) or "sin datos de time code"

    def step_jam(self) -> None:
        cameras = self._connected()
        recording = self._recording([s for _, s in cameras])

        def pick(e):
            self.source_id, self.source_ready, self.results = e.control.value, False, {}
            self.step_jam()

        source = ft.RadioGroup(value=self.source_id, on_change=pick, content=ft.Column(
            [ft.Row([ft.Radio(value=c.id), self._badge(c), ft.Text(self._tc_state(s), size=12, color=MUTED)],
                    spacing=8, wrap=True) for c, s in cameras], spacing=0))
        out: list[ft.Control] = [section_label("1 · Cámara que da el time code"), source]
        out.append(ft.Row([ft.Button("Preparar la fuente", disabled=bool(recording),
                                     on_click=lambda e: self.page.run_task(self._prepare_source))]))
        out += [ft.Text(t, size=13, color=c) for t, c in self.results.get(self.source_id, [])]
        out += [ft.Divider(), section_label("2 · Las demás, de una en una"),
                ft.Text("Une con un cable de time code el conector TC de la fuente y el de la cámara, y pulsa su "
                        "botón. Cuando salga en verde puedes desconectar y pasar a la siguiente.",
                        size=13, color=TEXT)]
        for cfg, session in cameras:
            if cfg.id == self.source_id:
                continue
            out.append(ft.Row([self._badge(cfg), ft.Button(
                "Enganchar", disabled=bool(recording) or not self.source_ready,
                on_click=lambda e, i=cfg.id: self.page.run_task(self._jam_camera, i))], spacing=12, wrap=True))
            out += [ft.Text(t, size=13, color=c) for t, c in self.results.get(cfg.id, [])]
        out.append(ft.Text("Según ARRI, el desfase es menor de un fotograma cada ocho horas: repite el jam sync "
                           "pasado ese tiempo o si apagas una cámara. No uses después «Igualar TC»: sacaría a las "
                           "cámaras de Jam sync.", size=12, color=MUTED))
        if recording:
            out.append(ft.Text("Grabando: " + ", ".join(recording) + ". Para antes de cambiar el time code.",
                               color=REC_RED))
        self._show(out, [self._cancel("Cerrar")])

    async def _change(self, session, wanted: list[tuple[str, str]]) -> list[str]:
        """Pone en la cámara [(variable, texto de la opción)] en ese orden; devuelve los fallos."""
        changes, errors = [], []
        own = match.settings_of(session)
        for name, label in wanted:
            setting = own.get(name)
            if not setting:
                errors.append(f"la cámara no deja cambiar {name}")
                continue
            if setting.kind == "bool":
                value = label == "Sí"
            else:
                value = next((v for text, v in setting.options if norm(text) == norm(label)), None)
                if value is None:
                    errors.append(f"{name} no ofrece «{label}»")
                    continue
            if setting.value != value:
                changes.append(match.Change(session.config.id, f"s:{name}", name, "", label, value))
        done: dict[str, str | None] = {}
        if changes:
            session.apply_changes(changes, lambda c, error: done.__setitem__(c.key, error))
            for _ in range(200):
                if len(done) >= len(changes):
                    break
                await asyncio.sleep(0.1)
        errors += [f"{c.label}: {done.get(c.key, 'sin respuesta')}" for c in changes if done.get(c.key, "x")]
        return errors

    async def _prepare_source(self) -> None:
        cid = self.source_id
        self.results[cid] = [("Preparando…", MUTED)]
        self.step_jam()
        session = self.app.sessions[cid]
        wanted = [(mode_of(session)[0], "Preset")]
        if "TCIsFreeRun" in match.settings_of(session):
            wanted.append(("TCIsFreeRun", "Sí"))
        errors = await self._change(session, wanted)
        self.source_ready = not errors
        lines = [(f"✗ {e}", WARN) for e in errors] or [("✓ En Preset y Free run", OK_GREEN)]
        if not errors and await self._change(session, [("TCConnectorMode", "TC Out")]):
            lines.append(("La cámara no deja poner su conector TC en «TC Out» desde la red. Sigue con el paso 2: "
                          "si las demás no enganchan, revisa el conector en el menú de esta cámara.", WARN))
        self.results[cid] = lines
        self.step_jam()

    async def _jam_camera(self, cid: str) -> None:
        self.results[cid] = [("Enganchando…", MUTED)]
        self.step_jam()
        session, source = self.app.sessions[cid], self.app.sessions[self.source_id]
        mode, jam = mode_of(session)
        # pasar antes por Preset obliga a tomar de nuevo el time code si ya estaba en Jam sync
        errors = await self._change(session, [("TCConnectorMode", "TC In"), (mode, "Preset")])
        errors += await self._change(session, [(mode, jam)])
        if not errors:
            await asyncio.sleep(4.0)  # que la cámara lea la señal y la app tenga lecturas nuevas
            errors = [text for var, text in WARNINGS.items() if session.driver.flag(var)]
            mine, theirs = session.driver.tc_clock.offset, source.driver.tc_clock.offset
            if mine is None or theirs is None:
                errors.append("no se ha podido comparar su time code con el de la fuente")
            elif abs((mine - theirs + 43200) % 86400 - 43200) > 0.6:
                errors.append("su time code no coincide con el de la fuente: revisa el cable")
        lines = [(f"✗ {e}", WARN) for e in errors]
        if errors:  # sin enganchar no se deja a medias: vuelve a Preset
            back = await self._change(session, [(mode, "Preset")])
            lines.append((f"No ha enganchado; sigue en Jam sync ({back[0]})" if back else
                          "No ha enganchado: se ha dejado en Preset. Revisa el cable y repite.", WARN))
        self.results[cid] = lines or [
            ("✓ En Jam sync, sin avisos y con el mismo time code. Ya puedes desconectar.", OK_GREEN)]
        self.step_jam()
