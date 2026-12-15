"""Driver PIXBOOM Spark: la API de su web de control (HTTP + WebSocket de eventos).

La cámara empuja su estado completo por WebSocket (`state.snapshot`) y recibe las
órdenes por HTTP. Solo admite un cliente de control a la vez. Los nombres salen de
`protocols/pixboom_web.json`, verificados contra una Spark real. Python puro.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import socket
import time
from typing import Any

from ..core.driver import CameraDriver, CommandRejected, NotSupported, Setting
from ..core.params import Param
from ..core.traffic import TrafficLog
from .mjpeg import MjpegView
from .protocols import load_protocol
from .wsclient import WebSocket, WebSocketError


def _num(text: Any) -> float | None:
    m = re.search(r"-?\d+(?:\.\d+)?", str(text))
    return float(m.group(0)) if m else None


class _Busy(CommandRejected):
    """La cámara está cambiando de pantalla (resolución o modo)."""


def _tidy(x: float | None) -> float | int | None:
    return int(x) if x is not None and float(x).is_integer() else x


class PixboomWebDriver(CameraDriver):
    driver_id = "pixboom_web"
    TIMEOUT = 6.0

    def __init__(self, config, model, emit, protocol: dict | None = None):
        super().__init__(config, model, emit)
        self.p = protocol or load_protocol("pixboom_web")
        self.t = self.p["timing"]
        self.traffic = TrafficLog(config.name, "pixboom_web")
        self.ws: WebSocket | None = None
        self.snap: dict = {}
        self.seq = 0
        self.last_rx = 0.0
        self.last_ping = 0.0
        self.granted = False
        # identidad estable por cámara (la web oficial usa una por pestaña)
        self.client_id = "web-" + hashlib.sha1(f"camremote:{config.id}".encode()).hexdigest()[:32]
        self.source_ip = getattr(config, "source_ip", "") or os.environ.get("CAMREMOTE_SOURCE_IP") or None

    # ------------------------------------------------------------ conexión
    def _host(self) -> str:
        return self.config.host

    def _port(self) -> int:
        return int(self.p.get("port", 80))

    def _local_candidates(self) -> list[str]:
        """IPs de este equipo en el mismo /24 que la cámara (Wi-Fi de la Spark + router de casa en el mismo rango)."""
        prefix = self._host().rsplit(".", 1)[0] + "."
        try:
            found = {a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
        except OSError:
            found = set()
        return sorted(ip for ip in found if ip.startswith(prefix))

    def _open_socket(self) -> WebSocket:
        """Abre el WebSocket. Si el sistema elige otra interfaz del mismo rango, prueba con cada IP local."""
        attempts: list[str | None] = [self.source_ip] if self.source_ip else [None, *self._local_candidates()]
        last: Exception | None = None
        for ip in attempts:
            try:
                ws = WebSocket(self._host(), self._port(), self.p["paths"]["events"],
                               timeout=self.TIMEOUT if len(attempts) == 1 else 3.0, source_ip=ip)
                ws.sock.settimeout(self.TIMEOUT)
                self.source_ip = ip
                self.traffic.write("--", f"conectado desde {ip or 'la interfaz por defecto'}")
                return ws
            except (OSError, WebSocketError) as e:
                last = e
                self.traffic.write("!!", f"origen {ip or 'auto'}: {e}")
        raise last or ConnectionError("Sin conexión con la Spark.")

    def connect(self) -> None:
        self.disconnect()
        self.snap, self.granted = {}, False
        self.traffic.write("--", f"conectar {self._host()}:{self._port()} origen={self.source_ip or 'auto'}")
        self.ws = self._open_socket()
        self._send_hello()
        deadline = time.monotonic() + self.TIMEOUT
        while time.monotonic() < deadline and not (self.granted and self.snap):
            self._pump(0.3)
        if not (self.granted and self.snap):
            self.disconnect()
        if not self.granted:
            raise ConnectionError("La Spark ya está controlada por otro cliente. Cierra su interfaz web o la "
                                  "app de Pixboom en otros equipos y vuelve a intentarlo.")
        if not self.snap:
            raise ConnectionError("La Spark aceptó la conexión pero no envía su estado.")
        self.last_rx = time.monotonic()
        self._publish()

    def disconnect(self) -> None:
        if self.ws:
            self.ws.close()
        self.ws = None
        self.granted = False

    def _send_hello(self) -> None:
        msg = {"type": "hello", "clientId": self.client_id, "deviceName": "CamRemote",
               "deviceInfo": {"app": "CamRemote", "platform": os.name}}
        self.traffic.write(">>", json.dumps(msg))
        assert self.ws
        self.ws.send(json.dumps(msg))

    def _pump(self, first_timeout: float = 0.05) -> int:
        """Procesa los mensajes que haya; devuelve cuántos. Mantiene el latido."""
        assert self.ws
        count, timeout = 0, first_timeout
        while count < 60:
            raw = self.ws.recv(timeout)
            timeout = 0.02
            if raw is None:
                break
            count += 1
            self.last_rx = time.monotonic()
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            self._handle(msg)
        now = time.monotonic()
        if now - self.last_ping >= self.t["ping_seconds"]:
            self.ws.send(json.dumps({"type": "ping"}))
            self.last_ping = now
        return count

    def _handle(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "state.snapshot" and isinstance(msg.get("data"), dict):
            self.snap, self.seq = msg["data"], msg.get("seq", self.seq)
        elif kind == "command.result" and isinstance(msg.get("state"), dict):
            self.snap = msg["state"]
        elif kind == "control.granted":
            self.granted = True
            self.traffic.write("<<", json.dumps(msg), "control.granted")
        elif kind == "control.denied":
            self.granted = False
            self.traffic.write("<<", json.dumps(msg), "control.denied")
        elif kind == "control.available" and not self.granted:
            self._send_hello()
        elif kind == "control.revoked":
            self.traffic.write("<<", json.dumps(msg), "control.revoked")
            raise ConnectionError("Otro cliente ha tomado el control de la Spark.")
        elif kind == "wifi.off":
            raise ConnectionError("La Spark ha apagado su Wi-Fi.")
        elif kind == "command.result":
            self.traffic.write("<<", json.dumps(msg)[:400], "command.result")

    def poll(self) -> None:
        if not self.ws:
            raise ConnectionError("Sin conexión con la Spark.")
        try:
            self._pump()
        except (OSError, WebSocketError) as e:
            raise ConnectionError(f"Se perdió la conexión con la Spark: {e}") from e
        if time.monotonic() - self.last_rx > self.t["stale_seconds"]:
            raise ConnectionError("La Spark dejó de enviar su estado.")
        if not self.granted:
            raise ConnectionError("La Spark ya no concede el control a este equipo.")
        self._publish()

    # ------------------------------------------------------------ lectura
    def _group(self, source: str) -> dict:
        g = (self.snap.get("quickParams") or {}).get(source)
        return g if isinstance(g, dict) else {}

    def _items(self, source: str) -> list[dict]:
        out = []
        for item in self._group(source).get("items") or []:
            if isinstance(item, dict) and item.get("index") is not None:
                out.append({"index": int(item["index"]), "label": str(item.get("label", "")),
                            "num": _num(item.get("label")), "disabled": bool(item.get("disabled"))})
        return out

    def _recording(self) -> bool:
        rec = self.snap.get("recording") or {}
        return bool(self.snap.get("isRecording") or rec.get("isRecording"))

    def unsupported(self) -> set[Param]:
        return {Param.ND, Param.TIMECODE, Param.MEDIA, Param.TINT}

    def _publish(self) -> None:
        s = self.snap
        values: dict[Param, Any] = {}
        options: dict[Param, list] = {}
        for param, key in ((Param.FPS, "fps"), (Param.SHUTTER, "shutter"), (Param.EI, "ei")):
            src = self.p["params"][key]["source"]
            values[param] = _tidy(_num(self._group(src).get("value")))
            nums = [_tidy(i["num"]) for i in self._items(src) if i["num"] is not None and not i["disabled"]]
            if nums:
                options[param] = nums
        wb = _num(s.get("whiteBalance")) or _num(self._group("whiteBalance").get("value"))
        values[Param.WB] = _tidy(wb)
        wb_nums = [i["num"] for i in self._items("whiteBalance") if i["num"] is not None and not i["disabled"]]
        if len(wb_nums) >= 2:
            options[Param.WB] = [_tidy(min(wb_nums)), _tidy(max(wb_nums))]
        cc = re.search(r"([+-]\d+(?:\.\d+)?)\s*CC", str(self._group("whiteBalance").get("value", "")))
        values[Param.TINT] = _tidy(float(cc.group(1))) if cc else None
        values[Param.REC] = self._recording()
        values[Param.CLIP] = s.get("reel") or (s.get("info") or {}).get("reel")
        temp = (s.get("thermal") or {}).get("sensor", s.get("temperature"))
        values[Param.TEMP] = None if temp is None else round(float(temp), 1)
        volts = s.get("voltage")
        values[Param.BATTERY] = None if volts is None else round(float(volts), 1)
        self._emit(values=values, options=options)

    def _wait_for(self, check, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while True:
            self._pump(0.2)
            if check():
                self._publish()
                return True
            if time.monotonic() >= deadline:
                self._publish()
                return False

    # ------------------------------------------------------------ órdenes HTTP
    def _http(self, method: str, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
        conn = http.client.HTTPConnection(self._host(), self._port(), timeout=timeout or self.TIMEOUT,
                                          source_address=(self.source_ip, 0) if self.source_ip else None)
        try:
            payload = None
            headers = {}
            if body is not None:
                payload = json.dumps({**body, "clientId": self.client_id})
                headers["Content-Type"] = "text/plain;charset=UTF-8"
            self.traffic.write(">>", f"{method} {path} {payload or ''}")
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", "replace")
        finally:
            conn.close()
        self.traffic.write("<<", f"HTTP {resp.status} {raw[:400]}")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        if resp.status >= 400 or (isinstance(data, dict) and data.get("ok") is False):
            err = data.get("error") if isinstance(data, dict) else None
            if isinstance(err, dict):
                code, text = err.get("code", f"HTTP_{resp.status}"), err.get("message") or err.get("code")
            else:
                code, text = (err or f"HTTP_{resp.status}"), (data.get("message") if isinstance(data, dict) else None)
            if code == "CAMERA_TRANSITION_BUSY":
                raise _Busy("La Spark está cambiando de pantalla; inténtalo en unos segundos.")
            raise CommandRejected(f"La Spark ha rechazado la orden ({code}){': ' + str(text) if text else ''}.")
        return data if isinstance(data, dict) else {}

    def _retry_busy(self, call):
        """La Spark contesta CAMERA_TRANSITION_BUSY mientras cambia de resolución o de modo: esperar y repetir."""
        for attempt in range(3):
            try:
                return call()
            except _Busy as e:
                if attempt == 2:
                    raise CommandRejected(str(e)) from None
                self._settle(8.0)
                time.sleep(1.0)

    def _check_ready(self, what: str) -> bool:
        if not self.ws or not self.granted:
            raise CommandRejected(f"{what}: sin control de la Spark.")
        # igual que la web oficial: comprobar la salud con el mismo cliente antes de ordenar
        health = self._http("GET", f"{self.p['paths']['health']}?clientId={self.client_id}&command={int(time.time()*1000)}")
        if health.get("ok") is not True:
            raise CommandRejected(f"{what}: la Spark no está lista.")
        return True

    def _command(self, path_key: str, body: dict, what: str, checked: bool = False) -> dict:
        if not checked:
            self._check_ready(what)
        if not self.ws or not self.granted:
            raise CommandRejected(f"{what}: sin control de la Spark.")
        data = self._retry_busy(lambda: self._http("POST", self.p["paths"][path_key], body,
                                                   timeout=self.t["command_timeout"]))
        state = data.get("data") if isinstance(data.get("data"), dict) else None
        if state and "quickParams" in state:
            self.snap = state
        return data

    def _settle(self, seconds: float = 12.0) -> None:
        """Tras cambiar de resolución o de modo la cámara tarda unos segundos en estar lista: esperar."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and not self._recording() and self.snap.get("activeMode") != "playback" and (
                self.snap.get("cameraTransitionBusy") or self.snap.get("canAdjustParams") is False):
            self._pump(0.3)
        self._publish()

    def _locked_reason(self) -> str | None:
        self._settle()
        if self.snap.get("canAdjustParams") is False:
            return "la cámara no permite ajustar ahora (¿grabando o en reproducción?)"
        if self._recording():
            return "la cámara está grabando"
        if self.snap.get("activeMode") == "playback":
            return "la cámara está en reproducción"
        if self.snap.get("cameraTransitionBusy"):
            return "la cámara está cambiando de modo"
        return None

    def _choose(self, source: str, value: Any, nearest: bool) -> dict:
        items = [i for i in self._items(source) if i["num"] is not None]
        if not items:
            raise NotSupported(f"{source}: la cámara no ofrece opciones")
        target = _num(value)
        if target is None:
            raise CommandRejected(f"{source}: valor no numérico ({value}).")
        if nearest:
            lo, hi = min(i["num"] for i in items), max(i["num"] for i in items)
            if not lo <= target <= hi:
                raise CommandRejected(f"{source}={value} fuera del rango de la cámara ({lo:g}–{hi:g}).")
            pick = min(items, key=lambda i: abs(i["num"] - target))
        else:
            pick = next((i for i in items if abs(i["num"] - target) < 0.01), None)
            if not pick:
                raise CommandRejected(f"{source}={value} no está disponible ahora en la cámara.")
        if pick["disabled"]:
            raise CommandRejected(f"{source}={pick['label']} no está disponible con la configuración actual.")
        return pick

    def set_param(self, param: Param, value: Any) -> None:
        if param in self.unsupported() or param.value not in self.p["params"]:
            raise NotSupported(f"{param.value}: la cámara no lo permite")
        if reason := self._locked_reason():
            raise CommandRejected(f"{param.value}: {reason}.")
        spec = self.p["params"][param.value]
        pick = self._choose(spec["source"], value, nearest=param == Param.WB)
        self._post_param(spec, pick, f"{param.value}={value}")

    def _post_param(self, spec: dict, pick: dict, what: str) -> None:
        if not self.ws or not self.granted:
            raise CommandRejected(f"{what}: sin control de la Spark.")
        health = self._http("GET", f"{self.p['paths']['health']}?clientId={self.client_id}&command={int(time.time()*1000)}")
        if health.get("ok") is not True:
            raise CommandRejected(f"{what}: la Spark no está lista.")
        data = self._retry_busy(lambda: self._http("POST", f"{self.p['paths']['params']}/{spec['api']}",
                                                   {"optionIndex": pick["index"]}, timeout=self.t["command_timeout"]))
        state = data.get("data") if isinstance(data.get("data"), dict) else None
        if state and "quickParams" in state:
            self.snap = state

        def applied() -> bool:
            g = self._group(spec["source"])
            return g.get("currentIndex") == pick["index"] or str(g.get("value")) == pick["label"]

        if not self._wait_for(applied, self.t["confirm_seconds"]):
            raise CommandRejected(f"La Spark no ha aplicado {what}: no está disponible con su configuración actual.")

    def record(self, start: bool) -> None:
        if confirm := self.prepare_record(start)():
            confirm()

    def prepare_record(self, start: bool):
        self._pump(0.1)
        if self._recording() is start:
            return lambda: None
        if start:
            self._settle()  # tras cambiar de resolución/modo no admite grabar hasta acabar la transición
        rec = self.snap.get("recording") or {}
        available = rec.get("availableCommands") or []
        cmds = self.p["record"]
        command = cmds["start"] if start else (cmds["stop"] if cmds["stop"] in available or not available
                                                 else cmds["stop_buffer"])
        if available and command not in available:
            raise CommandRejected(f"La Spark no admite ahora «{command}» (admite: {', '.join(available) or 'nada'}).")
        what_ = "REC" if start else "STOP"
        health = self._check_ready(what_)

        def fire():
            self._command("record", {"command": command}, what_, checked=health)
            return lambda: self._confirm_record(start)

        return fire

    def _confirm_record(self, start: bool) -> None:
        if not self._wait_for(lambda: self._recording() is start, self.t["confirm_seconds"]):
            what = "empezado a grabar" if start else "parado la grabación"
            raise CommandRejected(f"La Spark no ha {what}.")

    # ------------------------------------------------------------ resto de funciones
    def settings(self) -> list[Setting]:
        out = []
        for name, spec in self.p["settings"].items():
            items = self._items(spec["source"])
            if not items:
                continue
            cur = self._group(spec["source"]).get("currentIndex")
            out.append(Setting(name, spec["label"], spec["group"], "enum", cur,
                               [(i["label"], i["index"]) for i in items if not i["disabled"]]))
        return out

    def set_setting(self, name: str, value: Any) -> None:
        spec = self.p["settings"].get(name)
        if not spec:
            raise NotSupported(f"{name}: la cámara no permite cambiarlo")
        if reason := self._locked_reason():
            raise CommandRejected(f"{spec['label']}: {reason}.")
        pick = next((i for i in self._items(spec["source"]) if i["index"] == value and not i["disabled"]), None)
        if not pick:
            raise CommandRejected(f"{spec['label']}: valor no admitido ({value}).")
        self._post_param(spec, pick, spec["label"])

    def info(self) -> list[tuple[str, list[tuple[str, str]]]]:
        s = self.snap
        out: list[tuple[str, list[tuple[str, str]]]] = []
        cam = [(k, str(v)) for k, v in (("N.º de serie", s.get("cameraSn")), ("Carrete", s.get("reel")),
                                         ("Salida de vídeo", s.get("outputFormat")),
                                         ("Puertos de salida", s.get("outputPorts"))) if v]
        if cam:
            out.append(("Cámara", cam))
        st = s.get("storage") or {}
        if st.get("freeGb") is not None and st.get("totalGb") is not None:
            out.append(("Almacenamiento", [("Libre", f"{st['freeGb']} GB de {st['totalGb']} GB")]))
        th = s.get("thermal") or {}
        temps = [(k, f"{v:.1f} °C") for k, v in (("Sensor", th.get("sensor")), ("Procesador", th.get("soc")))
                 if isinstance(v, (int, float))]
        if temps:
            out.append(("Temperatura", temps))
        rec = [("Modo", self.p["record_profiles"].get(s.get("recordProfile"), s.get("recordProfile")))]
        if s.get("recordLocked"):
            rec.append(("Bloqueo", "Grabación bloqueada en la cámara"))
        if rec[0][1]:
            out.append(("Grabación", rec))
        files = (s.get("playback") or {}).get("files") or []
        rows = [(str(f.get("index", i) + 1), f"{f.get('name', '?')} · {f.get('duration', '')} · "
                                             f"{f.get('fps', '')} fps · {f.get('resolution', '')}")
                for i, f in enumerate(files) if isinstance(f, dict)]
        if rows:
            out.append((f"Clips ({len(rows)})", rows[::-1]))
        return out

    def live_view(self) -> MjpegView | None:
        """La Spark solo da imagen al cliente que tiene el control."""
        live = self.p.get("live")
        if not live or not self.granted:
            return None
        return MjpegView(self._host(), int(live["port"]), f"{live['path']}?clientId={self.client_id}",
                         self.source_ip, counter=live.get("counter", ""))

    def actions(self) -> dict[str, str]:
        available = (self.snap.get("recording") or {}).get("availableCommands") or []
        return {c: label for c, label in self.p["record_actions"].items() if c in available}

    def run_action(self, name: str) -> None:
        if name.startswith("PlaySeek:") and name[9:].isdigit():
            return self._seek(int(name[9:]))
        if name.startswith("PlayGoto:") and name[9:].isdigit():
            return self._load_clip(int(name[9:]) - 1)
        labels = self.p["playback"]["labels"]
        if name in labels:
            return self._playback(name)
        if name not in self.actions():
            raise NotSupported(f"{name}: la cámara no ofrece esta orden")
        self._command("record", {"command": name}, self.p["record_actions"][name])
        self._pump(0.3)
        self._publish()
        self._emit(notice=f"{self.p['record_actions'][name]}: orden enviada")

    # ------------------------------------------------------------ reproducción
    def playback_actions(self) -> list[tuple[str, str]]:
        return list(self.p["playback"]["labels"].items())

    def _files(self) -> list[dict]:
        files = (self.snap.get("playback") or {}).get("files")
        return [f for f in files if isinstance(f, dict)] if isinstance(files, list) else []

    def playback_status(self) -> dict | None:
        if self.snap.get("activeMode") != "playback":
            return None
        pb = self.snap.get("playback") or {}
        files = self._files()
        name = pb.get("selectedFile")
        index = next((i for i, f in enumerate(files) if f.get("name") == name), 0)
        total_frames = pb.get("totalFrames") or 0
        frames = pb.get("currentFrames") or 0
        percent = round(100 * frames / total_frames) if total_frames else int(pb.get("percent") or 0)
        return {"index": index + 1, "total": len(files) or None, "name": name,
                "percent": max(0, min(100, percent)),
                "playing": str(pb.get("state", "")).lower() == "playing",
                "clips": tuple(str(f.get("name", "—")) for f in files), "seekable": total_frames > 0}

    def _set_mode(self, mode: str, label: str) -> None:
        if self.snap.get("activeMode") == mode:
            return
        self._command("mode", {"mode": mode}, label)
        if not self._wait_for(lambda: self.snap.get("activeMode") == mode and not self.snap.get("cameraTransitionBusy"),
                              self.t["confirm_seconds"] + 6):
            raise CommandRejected(f"{label}: la Spark no ha cambiado de modo.")

    def _load_clip(self, index: int) -> None:
        files = self._files()
        if self.snap.get("activeMode") != "playback":
            raise CommandRejected("Ir al clip: abre antes la reproducción.")
        if not 0 <= index < len(files):
            raise CommandRejected(f"Ir al clip {index + 1}: la tarjeta tiene {len(files)} clips.")
        self._command("playback", {"command": self.p["playback"]["commands"]["load_clip"], "index": files[index]["index"]
                                   if "index" in files[index] else index}, f"Ir al clip {index + 1}")
        name = files[index].get("name")
        if not self._wait_for(lambda: (self.snap.get("playback") or {}).get("selectedFile") == name, 6):
            raise CommandRejected(f"Ir al clip {index + 1}: la Spark no cargó el clip.")
        self._emit(notice=f"Ir al clip {index + 1}: hecho")

    def _seek(self, percent: int) -> None:
        """Salta a un punto del clip (0-100 %), igual que la barra de la web de la cámara."""
        if self.snap.get("activeMode") != "playback":
            raise CommandRejected("Ir a un punto del clip: abre antes la reproducción.")
        total = (self.snap.get("playback") or {}).get("totalFrames") or 0
        if not total or not 0 <= percent <= 100:
            raise CommandRejected("Ir a un punto del clip: no es posible ahora.")
        frame = round(total * percent / 100)
        self._command("playback", {"command": self.p["playback"]["commands"]["seek"],
                                   "frame": max(0, frame - 1), "percent": percent}, "Ir a un punto del clip")
        self._pump(0.4)
        self._publish()

    def _playback(self, name: str) -> None:
        label = self.p["playback"]["labels"][name]
        cmds = self.p["playback"]["commands"]
        if self._recording():
            raise CommandRejected(f"{label}: la cámara está grabando.")
        if name == "PlayOpen":
            self._set_mode(self.p["modes"]["playback"], label)
        elif name == "PlayEnd":
            self._set_mode(self.p["modes"]["live"], label)
        else:
            if self.snap.get("activeMode") != "playback":
                raise CommandRejected(f"{label}: abre antes la reproducción.")
            if name in ("PlayPrev", "PlayNext"):
                now = self.playback_status() or {}
                target = (now.get("index", 1) - 1) + (1 if name == "PlayNext" else -1)
                return self._load_clip(target)
            playing = bool((self.playback_status() or {}).get("playing"))
            if name in ("PlayStep", "PlayStepBack"):
                if playing:
                    raise CommandRejected(f"{label}: pausa antes la reproducción.")
                command = cmds["step_forward" if name == "PlayStep" else "step_backward"]
                self._command("playback", {"command": command, "frames": 1}, label)
                self._pump(0.4)
                return self._publish()
            if name == "PlayFast":
                if not playing:
                    raise CommandRejected(f"{label}: solo mientras se reproduce.")
                speed = {1: 2, 2: 4}.get((self.snap.get("playback") or {}).get("speed"), 1)
                self._command("playback", {"command": cmds["fast_forward"], "speed": speed}, label)
                self._pump(0.4)
                self._publish()
                return self._emit(notice=f"{label}: x{speed}")
            self._command("playback", {"command": cmds["play" if name == "PlayGo" else "pause"]}, label)
            self._pump(0.4)
        self._publish()
        self._emit(notice=f"{label}: orden enviada")
