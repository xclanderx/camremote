"""Driver Sony (VENICE 2) por el control web de la propia cámara.

Hace lo mismo que su página rmt.html, descrita en protocols/sony_web.json:
HTTP Digest para pedir las credenciales del canal de control y WebSocket con
MessagePack para leer y cambiar propiedades. Lo que la cámara no declare queda
sin soporte y no se envía; cada cambio se comprueba volviendo a leerlo.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any

from ..core.driver import AuthError, CameraDriver, CommandRejected, NotSupported, Setting
from ..core.params import Param
from ..core.traffic import TrafficLog
from . import savona, sony_extra, sony_menu, sony_play, sony_rules
from .protocols import load_protocol

MAX_BODY = 8_000_000
SQ_SETTING = "slow_and_quick"


def digest_header(challenge: str, user: str, password: str, method: str, uri: str) -> str | None:
    """Cabecera Authorization para un desafío Digest (MD5), o None si no lo es."""
    if not challenge.lower().startswith("digest"):
        return None
    f = {k.lower(): v1 or v2 for k, v1, v2 in re.findall(r'(\w+)=(?:"([^"]*)"|([^\s,]+))', challenge)}
    if "nonce" not in f:
        return None
    md5 = lambda s: hashlib.md5(s.encode("utf-8")).hexdigest()
    ha1, ha2 = md5(f"{user}:{f.get('realm', '')}:{password}"), md5(f"{method}:{uri}")
    out = [f'username="{user}"', f'realm="{f.get("realm", "")}"', f'nonce="{f["nonce"]}"', f'uri="{uri}"']
    if "auth" in f.get("qop", "").split(","):
        nc, cnonce = "00000001", os.urandom(8).hex()
        response = md5(f"{ha1}:{f['nonce']}:{nc}:{cnonce}:auth:{ha2}")
        out += ["qop=auth", f"nc={nc}", f'cnonce="{cnonce}"']
    else:
        response = md5(f"{ha1}:{f['nonce']}:{ha2}")
    out += [f'response="{response}"', "algorithm=MD5"]
    if "opaque" in f:
        out.append(f'opaque="{f["opaque"]}"')
    return "Digest " + ", ".join(out)


def unit(value: Any) -> Any:
    """Algunas propiedades llegan como {unidad: valor} («cam», «main»…)."""
    if isinstance(value, dict):
        for name in ("cam", "main"):
            if name in value:
                return value[name]
        return next(iter(value.values())) if len(value) == 1 else None
    return value


def _number(v: Any) -> float | int | None:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    f = round(f, 3)
    return int(f) if f.is_integer() else f


def speed_wire(raw: Any) -> str:
    """Formato con el que la web envía una velocidad de obturación (siempre dos decimales)."""
    text = str(raw)
    if "." not in text:
        return text + ".00"
    return text + "0" if len(text) - text.index(".") == 2 else text


class SonyWebDriver(CameraDriver):
    driver_id = "sony_web"
    TIMEOUT = 5
    CONFIRM = 3.0          # segundos para ver aplicado un cambio
    FPS_CONFIRM = 12.0     # a 1 fps la cámara real tarda unos 8 s en aplicarlo
    REC_CONFIRM = 5.0
    PROCESS_WAIT = 20.0    # resultado de un proceso (balance automático)
    MAX_FAILURES = 3
    SLOW_EVERY = 10        # cada cuántos sondeos se releen listas, bloqueos y menú

    def __init__(self, config, model, emit, protocol: dict | None = None):
        super().__init__(config, model, emit)
        self.p = protocol or load_protocol("sony_web")
        self.port = self.p.get("port", 80)
        self.base = f"http://{config.host}:{self.port}"
        self.traffic = TrafficLog(config.name, "sony_web")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.client: savona.Client | None = None
        self.values: dict[str, Any] = {}      # propiedad -> valor tal como llega
        self.lists: dict[str, list] = {}      # propiedad -> valores que ofrece la cámara
        self.known: list[str] = []            # propiedades de estado que la cámara admite
        self.menu: list[sony_menu.MenuItem] | None = None
        self.menu_pages: list[dict] = []
        self.menu_senders: dict[str, str] = {}
        self.menu_images: dict[str, bytes] = {}
        self.play_images: dict[str, bytes] = {}   # iconos de la pantalla PLAYER
        self.extra = sony_extra.Extra(self.p.get("extra"))
        self.menu_keys: list[str] = []
        self.wb_types: dict[tuple, str] = {}  # (temperatura, tinte) guardados en la cámara -> tipo
        self._failures = 0
        self._polls = 0

    @property
    def user(self) -> str:
        return self.config.user or self.p.get("user", "admin")

    def target(self) -> str:
        return f"{self.config.host}:{self.port}"

    def key(self, name: str) -> str:
        return self.p["keys"][name]

    # ------------------------------------------------------------ HTTP
    def _denied(self) -> AuthError:
        if not self.config.password:
            return AuthError("La cámara pide usuario y contraseña. Edita la cámara y escribe los de su control web.")
        return AuthError(f"La cámara ha rechazado el usuario «{self.user}» o la contraseña. Edita la cámara y "
                         "escribe los de su control web.")

    def _get(self, path: str) -> str:
        return self._get_bytes(path).decode("utf-8", "replace")

    def _get_bytes(self, path: str) -> bytes:
        """GET con Digest: un único intento autenticado (reintentar podría bloquear el acceso)."""
        headers: dict[str, str] = {}
        while True:
            try:
                with self.opener.open(urllib.request.Request(self.base + path, headers=headers),
                                      timeout=self.TIMEOUT * 3) as r:
                    return r.read(MAX_BODY)
            except urllib.error.HTTPError as e:
                e.close()
                self.traffic.write("<<", f"HTTP {e.code}", path)
                if e.code != 401:
                    raise
                auth = digest_header(e.headers.get("WWW-Authenticate", ""), self.user, self.config.password,
                                     "GET", path)
                if headers or not self.config.password or not auth:
                    raise self._denied() from None
                headers = {"Authorization": auth}

    def _open_socket(self) -> savona.WebSocket:
        path = self.p["paths"]["socket"]
        try:
            return savona.WebSocket(self.config.host, self.port, path, self.TIMEOUT)
        except savona.HandshakeError as e:
            auth = digest_header(e.headers.get("www-authenticate", ""), self.user, self.config.password, "GET", path)
            if e.status != 401 or not auth:
                raise
        try:
            return savona.WebSocket(self.config.host, self.port, path, self.TIMEOUT, {"Authorization": auth})
        except savona.HandshakeError as e:
            if e.status == 401:
                raise self._denied() from None
            raise

    # ------------------------------------------------------------ canal de control
    def _open_channel(self) -> None:
        try:
            reply = self._get(self.p["paths"]["credentials"]).strip()
        except urllib.error.HTTPError as e:
            raise ConnectionError(f"La cámara no ofrece el control web de la VENICE (HTTP {e.code}).") from None
        user, sep, password = reply.partition(":")
        if not sep or len(reply) > 200 or "<" in reply:
            raise ConnectionError("La cámara no ha entregado las credenciales del canal de control.")
        self.client = savona.Client(self._open_socket())
        try:  # nunca se registran estas credenciales
            self.client.request("Alternate.Authentication.Basic",
                                [{"username": user, "password": password}], self.TIMEOUT)
        except savona.SavonaError as e:
            if e.code == 403:
                raise self._denied() from None
            self.traffic.write("!!", f"autenticación del canal: {e}")  # la web también sigue adelante

    def _request(self, method: str, params: list) -> Any:
        if not self.client:
            raise ConnectionError("Sin canal de control con la cámara.")
        return self.client.request(method, params, self.TIMEOUT)

    def _read(self, keys: list[str]) -> dict:
        wanted = {k: ["*"] for k in keys}
        wanted[self.key("keepalive")] = ["cam"]
        result = self._request("Property.GetValue", [wanted])
        return {k: v for k, v in result.items() if k in keys} if isinstance(result, dict) else {}

    def _read_supported(self, keys: list[str]) -> dict:
        """Lee en bloque; si la cámara rechaza alguna, divide hasta aislarla."""
        if not keys:
            return {}
        try:
            return self._read(keys)
        except savona.SavonaError as e:
            if len(keys) == 1:
                self.traffic.write("!!", f"{keys[0]}: la cámara no la admite ({e})")
                return {}
            half = len(keys) // 2
            return {**self._read_supported(keys[:half]), **self._read_supported(keys[half:])}

    def _capability(self, key: str) -> list:
        try:
            result = self._request("Capability.GetValue", [[key]])
            listed = result[key][2]
        except (savona.SavonaError, KeyError, IndexError, TypeError):
            return []
        return list(listed) if isinstance(listed, list) else []

    def _read_slow(self) -> None:
        for name in ("ei", "fps", "shutter_angle_list", "shutter_speed_list"):
            self.lists[self.key(name)] = self._capability(self.key(name))
        self._read_wb_types()
        self.values.update(self._read_supported(self.extra.keys()))
        for key in self.extra.list_keys():
            self.lists[key] = self._capability(key)
        if self.menu_keys:
            self.values.update(self._read_supported(self.menu_keys))

    def _read_wb_types(self) -> None:
        """La cámara da tres listas paralelas (la primera posición es el valor actual)."""
        keys = [self.key(n) for n in ("wb", "tint", "wb_type")]
        try:
            result = self._request("Capability.GetValue", [[keys[0]]])
            temps, tints, types = (list(result[k][2])[1:] for k in keys)
        except (savona.SavonaError, KeyError, IndexError, TypeError):
            return
        self.wb_types = {(_number(k), _number(t)): kind for k, t, kind in zip(temps, tints, types)}

    def _wb_body(self, param: Param, value: int) -> tuple[dict, list[str]]:
        """La cámara solo aplica el balance si recibe a la vez temperatura, tinte y tipo."""
        pair = {"wb": _number(self._value("wb")), "tint": _number(self._value("tint"))}
        pair[param.value] = value
        if pair["wb"] is None or pair["tint"] is None:
            raise CommandRejected("La cámara no informa de la temperatura y el tinte actuales.")
        body = {self.key(n): str(v) for n, v in pair.items()}
        names = ["wb", "tint"]
        if self.key("wb_type") in self.values:
            body[self.key("wb_type")] = self.wb_types.get((pair["wb"], pair["tint"]), self.p["wb_user_type"])
            names.append("wb_type")
        if self.key("wb_edit") in self.values:
            body[self.key("wb_edit")] = False  # con un valor no guardado la cámara lo vuelve a activar sola
            names.append("wb_edit")
        return body, names

    def _locked(self, param: Param) -> bool:
        name = self.p["lock_status_keys"].get(param.value) or self.key(self.p["locks"][param.value])
        try:
            result = self._request("Property.GetStatus", [{name: None}])
        except savona.SavonaError:
            return False  # sin información: que decida la cámara
        return isinstance(result, dict) and unit(result.get(name)) == "Locked"

    # ------------------------------------------------------------ conexión
    def connect(self) -> None:
        self.traffic.write("--", f"conectando a {self.base}")
        self._failures, self._polls = 0, 0
        self.values = {}
        self.tc_clock.reset()
        try:
            self._open_channel()
            state_keys = [v for n, v in self.p["keys"].items()
                          if n != "keepalive" and not n.endswith("_list")]
            if spec := self.p.get("playback"):  # lo que enseña la pantalla PLAYER
                state_keys += [k for k in sony_play.keys(spec) if k not in state_keys]
            before = time.monotonic()
            self.values = self._read_supported(state_keys)
            self._observe_clock(before, time.monotonic())
            self.known = list(self.values)
            if not self.known:
                raise ConnectionError("La cámara no ha devuelto ninguna propiedad por el canal de control.")
            if self.menu is None:
                self._load_menu()
            self.menu_keys = [item.key for item in self.menu or []]
            if spec := self.p.get("timecode_set"):  # para saber si se puede fijar el time code
                self.menu_keys += [k for k in (spec["set"], spec["mode"], spec["drop"]) if k not in self.menu_keys]
            if self.menu_pages:  # lo que la cámara usa para decidir qué filas enseña
                wanted = sony_rules.properties(self.menu_senders) + sony_menu.row_properties(self.menu_pages)
                self.menu_keys += [k for k in dict.fromkeys(wanted) if k not in self.menu_keys]
            self._read_slow()
            self._load_play_images()
        except Exception as e:
            self.traffic.write("!!", f"{type(e).__name__}: {e}")
            raise
        self._log_state()
        self._publish()

    def _load_menu(self) -> None:
        try:
            script, converter = self._get(self.p["paths"]["menu"]), self._get(self.p["paths"]["menu_converter"])
            self.menu = sony_menu.build(script, converter, self.p["menu_sensitive"], self.p["menu_hidden"])
            self.menu_pages = sony_menu.tree(script, converter)
            self.menu_senders = sony_menu.parse_senders(converter)
            self._load_menu_images()
        except (urllib.error.HTTPError, ValueError, IndexError, TypeError) as e:
            self.traffic.write("!!", f"menú no disponible: {type(e).__name__}: {e}")
            self.menu = []
        self.traffic.write("--", f"menú: {len(self.menu)} ajustes")
        try:
            self.extra.load(self._get)
        except (urllib.error.HTTPError, ValueError, IndexError, TypeError) as e:
            self.traffic.write("!!", f"funciones del menú no disponibles: {type(e).__name__}: {e}")

    def _load_menu_images(self) -> None:
        """Iconos del menú, leídos de la propia cámara. Sin ellos el menú se ve igual, con iniciales."""
        spec = self.p.get("extra") or {}
        groups = [spec.get("shooting_icons") or {}, *self.menu_pages]
        for name in {g.get(k) for g in groups for k in ("icon", "selected", "header")}:
            if not name or name in self.menu_images or not re.fullmatch(r"[\w-]+\.png", name):
                continue
            try:
                data = self._get_bytes(spec["menu_images"] + name)
            except (urllib.error.HTTPError, OSError, KeyError):
                continue
            if data.startswith(b"\x89PNG"):
                self.menu_images[name] = data

    def menu_screen(self) -> list[dict]:
        """El menú como lo ordena la cámara, con el ajuste de cada fila que se puede cambiar."""
        if not self.client or not self.menu_pages:
            return []
        spec = self.p.get("extra") or {}
        values = {k: unit(v) for k, v in self.values.items()}
        senders = self.menu_senders
        return sony_menu.place(
            self.menu_pages, self.settings(), spec.get("menu_nodes") or {}, spec.get("shooting_icons"),
            values=values,
            shown=lambda item, notify: sony_rules.shown(item, notify, senders, values),
            page_shown=lambda item, notify: sony_rules.page_shown(item, notify, senders, values))

    def _log_state(self) -> None:
        for key in self.known:
            self.traffic.write("--", f"{key} = {json.dumps(self.values.get(key), default=str)[:300]}")
        for key, listed in self.lists.items():
            self.traffic.write("--", f"lista {key} = {json.dumps(listed, default=str)[:600]}")
        self.traffic.write("--", f"{sum(k in self.values for k in self.menu_keys)} ajustes de menú legibles")

    def disconnect(self) -> None:
        client, self.client = self.client, None
        if client:
            try:
                client.close()
            except OSError:
                pass

    def poll(self) -> None:
        try:
            if not self.client:
                self._open_channel()
            before = time.monotonic()
            self.values.update(self._read_supported(self.known))
            self._observe_clock(before, time.monotonic())
            self._polls += 1
            if self._polls % self.SLOW_EVERY == 0:
                self._read_slow()
        except OSError as e:  # un corte breve del Wi-Fi no debe tirar la conexión
            self._failures += 1
            self.traffic.write("!!", f"sondeo fallido {self._failures}/{self.MAX_FAILURES}: {e}")
            self.disconnect()
            if self._failures >= self.MAX_FAILURES:
                raise
            return
        self._failures = 0
        self._publish()

    def _observe_clock(self, before: float, after: float) -> None:
        """Alimenta el reloj de time code (el que usa la pantalla para enseñar todas las cámaras a la vez)."""
        text = self._value("timecode")
        match = self._TC.match(text) if isinstance(text, str) else None
        if match:
            h, m, s, _ = (int(g) for g in match.groups())
            self.tc_clock.observe(h * 3600 + m * 60 + s, before, after)

    # ------------------------------------------------------------ lectura
    def _value(self, name: str) -> Any:
        return unit(self.values.get(self.key(name)))

    def _shutter_mode(self) -> str | None:
        mode = self._value("shutter_mode")
        return mode if mode in ("Angle", "Speed") else None

    def _choices(self, param: Param) -> dict[Any, Any]:
        """etiqueta -> valor que se envía, solo con lo que ofrece la cámara."""
        out: dict[Any, Any] = {}
        if param == Param.ND:
            if self.key("nd") in self.values:
                out = {label: int(n) for n, label in self.p["nd_values"].items()}
        elif param == Param.EI:
            for raw in self.lists.get(self.key("ei"), []):
                if (n := _number(str(raw).replace("EI", ""))) is not None:
                    out[n] = raw
        elif param == Param.FPS:
            for raw in self.lists.get(self.key("fps"), []):
                if (n := _number(raw)) is not None:
                    out[n / 100 if n == self.p["fps_decimal"] else n] = n
        elif param == Param.SHUTTER:
            mode = self._shutter_mode()
            if mode:
                for raw in self.lists.get(self.key(f"shutter_{mode.lower()}_list"), []):
                    out[self._shutter_label(mode, raw)] = raw
            out.pop(None, None)
        return out

    @staticmethod
    def _shutter_label(mode: str, raw: Any) -> Any:
        if mode == "Angle":
            return _number(raw)
        text = str(raw).strip()
        if not text or text == "None":
            return None
        text = text[:-3] if text.endswith(".00") else text
        return text if text.startswith("1/") else f"1/{text}"

    def _recording(self) -> bool | None:
        status = self._value("rec")
        if status in self.p["rec"]["recording"]:
            return True
        return False if status in (*self.p["rec"]["standby"], self.p["rec"]["no_media"]) else None

    def _current(self, param: Param) -> Any:
        if param == Param.EI:
            raw = self._value("ei")
            return None if raw is None else _number(str(raw).replace("EI", ""))
        if param == Param.ND:
            n = _number(self._value("nd"))
            if n is None or n in self.p["nd_special"]:
                return None
            if n > self.p["nd_clear_above"]:
                n = 1
            return self.p["nd_values"].get(str(n))
        if param == Param.FPS:
            if self._value("fps_enabled") is False:  # S&Q apagado: rueda a la cadencia del proyecto
                project = _number(self._value("project_fps"))
                return None if project is None else round(project, 2)
            n = _number(self._value("fps"))
            if n is None:
                return None
            return n / 100 if _number(self._value("fps_denominator")) == 100 else n
        if param == Param.SHUTTER:
            mode = self._shutter_mode()
            if not mode:
                return None
            raw = self._value(f"shutter_{mode.lower()}")
            return None if raw is None else self._shutter_label(mode, raw)
        return _number(self._value(param.value))  # WB y tinte

    def _media_minutes(self) -> int | None:
        times = self.values.get(self.key("media_time"))
        if not isinstance(times, dict):
            return None
        active = self.values.get(self.key("media_active"))
        recorder = active.get("recorder") if isinstance(active, dict) else None
        recorder = recorder if isinstance(recorder, list) else []
        for slot in [*[s for s in self.p["media_slots"] if s in recorder], *self.p["media_slots"]]:
            if (seconds := _number(times.get(slot))) is not None:
                return int(max(0, seconds) // 60)
        return None

    def _publish(self) -> None:
        values: dict[Param, Any] = {}
        options: dict[Param, list] = {}
        for param in (Param.FPS, Param.SHUTTER, Param.EI, Param.ND, Param.WB, Param.TINT):
            values[param] = self._current(param)
            if param in (Param.WB, Param.TINT):
                options[param] = list(self.p["limits"][param.value])
            else:
                options[param] = list(self._choices(param))
        values[Param.REC] = self._recording()
        tc = self._value("timecode")
        values[Param.TIMECODE] = tc if isinstance(tc, str) and tc else None
        clip = self._value("clip")
        clip = clip.rstrip("\x00 ") if isinstance(clip, str) else None  # llega terminado en NUL
        values[Param.CLIP] = clip or None
        values[Param.MEDIA] = self._media_minutes()
        volts = _number(self._value("battery"))
        values[Param.BATTERY] = round(volts, 1) if volts and volts > 0 else None
        self._emit(values=values, options={p: o for p, o in options.items() if o})

    def unsupported(self) -> set[Param]:
        missing = {Param.TEMP}  # la web no da una temperatura en grados
        needs = {Param.FPS: "fps", Param.EI: "ei", Param.ND: "nd", Param.SHUTTER: "shutter_mode", Param.WB: "wb",
                 Param.TINT: "tint", Param.REC: "rec", Param.TIMECODE: "timecode", Param.CLIP: "clip",
                 Param.MEDIA: "media_time", Param.BATTERY: "battery"}
        for param, name in needs.items():
            if self.key(name) not in self.values:
                missing.add(param)
        for param in (Param.FPS, Param.EI, Param.SHUTTER):
            if not self._choices(param):
                missing.add(param)
        return missing

    # ------------------------------------------------------------ órdenes
    def _write(self, body: dict, what: str) -> None:
        self.traffic.write(">>", f"Property.SetValue {json.dumps(body, default=str)}", what)
        try:
            reply = self._request("Property.SetValue", [body])
        except savona.SavonaError as e:
            self.traffic.write("<<", f"error {e}")
            raise CommandRejected(f"La cámara ha rechazado {what} ({e}).") from None
        self.traffic.write("<<", json.dumps(reply, default=str)[:300])

    def _confirm(self, applied, keys: list[str], timeout: float) -> bool:
        """Relee hasta ver el cambio: que la cámara admita la orden no basta."""
        deadline = time.monotonic() + timeout
        while True:
            self.values.update(self._read_supported(keys))
            if applied():
                self._publish()
                return True
            if time.monotonic() >= deadline:
                self._publish()
                return False
            time.sleep(0.2)

    def _confirm_reconfigured(self, applied, keys: list[str], timeout: float, settle: float) -> bool:
        """Como `_confirm`, pero aguanta que la cámara deje de contestar, reabre el canal y exige que
        el cambio se mantenga `settle` segundos: antes de eso puede no haber terminado."""
        deadline = time.monotonic() + timeout
        since = None
        while True:
            try:
                if not self.client:
                    self._open_channel()
                self.values.update(self._read_supported(keys))
                if not applied():
                    since = None
                elif since is None:
                    since = time.monotonic()
                if since is not None and time.monotonic() - since >= settle:
                    self._publish()
                    return True
            except OSError as e:
                since = None
                self.traffic.write("!!", f"la cámara se está reconfigurando: {e}")
                self.disconnect()
            if time.monotonic() >= deadline:
                return False
            time.sleep(1.0)

    def set_param(self, param: Param, value: Any) -> None:
        if param not in (Param.FPS, Param.SHUTTER, Param.EI, Param.ND, Param.WB, Param.TINT) \
                or param in self.unsupported():
            raise NotSupported(f"{param.value}: la cámara no lo ofrece")
        if self._locked(param):
            raise CommandRejected(f"La cámara tiene bloqueado {param.value} ahora mismo.")
        names = [param.value]
        if param in (Param.WB, Param.TINT):
            mode = self._value("wb_mode")
            if mode != self.p["wb_manual_mode"]:
                raise CommandRejected("El balance de blancos solo se puede ajustar con la cámara en modo "
                                      f"temperatura/tinte (ahora: {mode}).")
            lo, hi = self.p["limits"][param.value]
            number = _number(value)
            if number is None or not lo <= number <= hi or number != int(number):
                raise CommandRejected(f"{param.value}={value} fuera del rango de la cámara ({lo}–{hi}).")
            value = int(number)
            self.values.update(self._read_supported([self.key("wb"), self.key("tint")]))
            body, names = self._wb_body(param, value)
        else:
            choices = self._choices(param)
            if value not in choices:
                raise CommandRejected(f"{param.value}={value} no está disponible ahora en la cámara.")
            raw = choices[value]
            if param == Param.EI:
                body = {self.key("ei"): raw}
            elif param == Param.ND:
                body = {self.key("nd_mode"): "PresetClear" if raw == 1 else "Preset", self.key("nd"): raw}
            elif param == Param.FPS:
                body = {self.key("fps_enabled"): True, self.key("fps"): raw,
                        self.key("fps_denominator"): 100 if raw == self.p["fps_decimal"] else 1}
                names = ["fps", "fps_enabled", "fps_denominator"]
            else:
                mode = self._shutter_mode()
                names = [f"shutter_{mode.lower()}", "shutter_mode"]
                body = {self.key("shutter_mode"): mode,
                        self.key(names[0]): speed_wire(raw) if mode == "Speed" else raw}
        what = f"{param.value}={value}"
        self._write(body, what)
        timeout = self.FPS_CONFIRM if param == Param.FPS else self.CONFIRM
        if not self._confirm(lambda: self._current(param) == value, [self.key(n) for n in names], timeout):
            raise CommandRejected(f"La cámara no ha aplicado {what}.")

    def record(self, start: bool) -> None:
        if confirm := self.prepare_record(start)():
            confirm()

    def prepare_record(self, start: bool):
        """La web solo tiene el botón REC (alterna): se pulsa una vez y solo si hace falta."""
        if Param.REC in self.unsupported():
            raise NotSupported("grabación: la cámara no informa de su estado")
        key = self.key("rec")
        self.values.update(self._read_supported([key]))
        state = self._recording()
        if state is start:
            self._publish()
            return lambda: None
        if start and self._value("rec") == self.p["rec"]["no_media"]:
            raise CommandRejected("La cámara indica que no hay tarjeta para grabar.")
        if state is None:
            raise CommandRejected(f"La cámara está en «{self._value('rec')}»: no se pulsa REC.")
        spec = self.p["rec"]["key"]

        def fire():
            self.traffic.write(">>", f'Button.SendKeys ["{spec}"]', "REC" if start else "STOP")
            try:
                reply = self._request("Button.SendKeys", [[spec]])
            except savona.SavonaError as e:
                raise CommandRejected(f"La cámara ha rechazado el botón REC ({e}).") from None
            self.traffic.write("<<", json.dumps(reply, default=str)[:300])
            return lambda: self._confirm_record(start, key)

        return fire

    def _confirm_record(self, start: bool, key: str) -> None:
        if not self._confirm(lambda: self._recording() is start, [key], self.REC_CONFIRM):
            what = "empezado a grabar" if start else "parado la grabación"
            raise CommandRejected(f"La cámara no ha {what} (estado: {self._value('rec')}).")

    # ------------------------------------------------------------ time code
    _TC = re.compile(r"^\s*(\d+)[:;.](\d+)[:;.](\d+)[:;.](\d+)\s*$")

    def _tc_fps(self) -> float | None:
        fps = _number(self._value("project_fps"))
        return fps if fps and fps > 0 else None

    def timecode_info(self) -> dict | None:
        spec = self.p.get("timecode_set")
        fps = self._tc_fps()
        if not spec or fps is None or spec["set"] not in self.values or self.key("timecode") not in self.values:
            return None
        mode = unit(self.values.get(spec["mode"]))
        label = next((o[0] for o in self.p["extra"]["tc_mode"]["options"] if o[1] == str(mode)), None)
        fractional = abs(fps - round(fps)) > 0.01
        drop = fractional and str(unit(self.values.get(spec["drop"]))) == spec["drop_value"]
        free = str(mode) == spec["free_run"]
        return {"mode": label, "free_run": free, "ready": free, "rate": f"{fps:g}", "fps": round(fps), "drop": drop}

    def _tc_packed(self, value: tuple[int, int, int, int], info: dict) -> int:
        """Una cifra por byte (h, min, s, cuadro), con las mismas reglas de cuadros que su pantalla."""
        h, m, s, f = value
        f = min(f, info["fps"] - 1)
        fps = self._tc_fps() or 0
        if abs(fps - 23.976) < 0.01:
            f -= f % 4  # a 23.98 solo admite cuadros múltiplos de 4
        if info["drop"] and s == 0 and m % 10:
            f = max(f, 2)  # en drop frame no existen los cuadros 00 y 01
        return h << 24 | m << 16 | s << 8 | f

    def prepare_timecode(self, value: tuple[int, int, int, int]):
        spec = self.p.get("timecode_set")
        if not self.timecode_info():
            raise NotSupported("time code: la cámara no lo ofrece")
        if self._recording():
            raise CommandRejected("No se cambia el time code mientras graba.")
        keys = [spec["mode"], spec["set"], spec["drop"], self.key("project_fps")]
        self.values.update(self._read_supported(keys))
        info = self.timecode_info()
        if not info["ready"]:  # con Preset R-Run o Regen el valor no se mantendría
            self.set_setting(sony_extra.PREFIX + "tc_mode", spec["free_run"])
            self.values.update(self._read_supported(keys))
            info = self.timecode_info()
        body = {spec["set"]: str(self._tc_packed(value, info))}

        def fire():
            self._write(body, "time code")

        return fire

    def timecode_offset(self, expected) -> float | None:
        """La cámara da el time code con cuadros: se lee tras aplicar el valor y se compara con el reloj."""
        key, fps = self.key("timecode"), self._tc_fps()
        if fps is None:
            return None
        time.sleep(0.3)  # que la cámara ya haya aplicado el valor
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            before = time.monotonic()
            got = self._read_supported([key])
            after = time.monotonic()
            text = unit(got.get(key))
            match = self._TC.match(text) if isinstance(text, str) else None
            if match:
                self.values.update(got)
                self._publish()
                h, m, s, f = (int(g) for g in match.groups())
                diff = h * 3600 + m * 60 + s + f / fps - expected((before + after) / 2)
                return (diff + 43200) % 86400 - 43200
            time.sleep(0.05)
        return None

    # ------------------------------------------------------------ todas las funciones
    def settings(self) -> list[Setting]:
        values = dict(self.values)
        out = []
        enabled = unit(values.get(self.key("fps_enabled")))
        if isinstance(enabled, bool):
            out.append(Setting(SQ_SETTING, "Slow & Quick Motion", "Shooting", "bool", enabled))
        replaced = self.extra.replaced(values)
        for item in self.menu or []:
            if item.key not in values or item.key in replaced:
                continue
            raw = unit(values[item.key])
            if isinstance(raw, bool):
                raw = int(raw)
            if raw is None or isinstance(raw, (dict, list)):
                continue
            out.append(Setting(item.key, item.label, item.group, "enum", str(raw), list(item.options),
                               sensitive=item.sensitive))
        return out + self.extra.settings(self.values, self.lists)

    def set_setting(self, name: str, value: Any) -> None:
        setting = next((s for s in self.settings() if s.name == name), None)
        if not setting:
            raise NotSupported(f"{name}: la cámara no permite cambiarlo")
        if name.startswith(sony_extra.PREFIX):
            return self._set_extra(setting, value)
        timeout = self.p["slow_settings"].get(name, self.CONFIRM)
        if name == SQ_SETTING:
            timeout = self.FPS_CONFIRM
            if not isinstance(value, bool):
                raise CommandRejected(f"{setting.label}: valor no admitido ({value}).")
            key = self.key("fps_enabled")
            body = {key: value}
            for extra in ("fps", "fps_denominator"):  # la web los envía juntos
                if (v := self._value(extra)) is not None:
                    body[self.key(extra)] = v
            applied = lambda: self._value("fps_enabled") is value
        else:
            if not any(v == value for _, v in setting.options):
                raise CommandRejected(f"{setting.label}: valor no admitido ({value}).")
            key, body = name, {name: value}
            applied = lambda: str(int(v) if isinstance(v := unit(self.values.get(name)), bool) else v) == value
        self._write(body, setting.label)
        if not self._confirm(applied, [key], timeout):
            raise CommandRejected(f"La cámara no ha aplicado «{setting.label}»: no está disponible con su "
                                  "configuración actual.")

    def _set_extra(self, setting: Setting, value: Any) -> None:
        if not any(v == value for _, v in setting.options):
            raise CommandRejected(f"{setting.label}: valor no admitido ({value}).")
        change = self.extra.change(setting.name, value, self.values)
        for body in change.writes:
            try:
                self._write(body, setting.label)
            except OSError:
                if not change.reconfigures:
                    raise
                self.disconnect()  # ya está reconfigurándose: se comprueba releyendo
        applied, timeout = lambda: change.applied(self.values), change.timeout or self.CONFIRM
        done = (self._confirm_reconfigured(applied, change.keys, timeout, change.settle) if change.reconfigures
                else self._confirm(applied, change.keys, timeout))
        if not done:
            raise CommandRejected(f"La cámara no ha aplicado «{setting.label}»: puede que pida confirmación en su "
                                  "pantalla o que no esté disponible con su configuración actual.")
        self._read_slow()  # un cambio de modo altera las listas de lo demás

    # ------------------------------------------------------------ PLAYER
    def _load_play_images(self) -> None:
        """Iconos de la pantalla PLAYER, leídos de la propia cámara (sin ellos se ve con texto)."""
        spec = self.p.get("playback")
        if not spec:
            return
        names = [sony_play.button_icon(b["icon"], on) for b in spec["buttons"] for on in (True, False)]
        names += [sony_play.ICON.format(n) for n in ("pause_small", "play_small", "playng", "call_small", "slot_A", "slot_B")]
        names += [sony_play.ICON.format(f"{d}_x{n}_small") for d in ("ffwd", "frev") for n in (2, 4, 8, 16, 32)]
        for name in names:
            if name in self.play_images:
                continue
            try:
                data = self._get_bytes(spec["images"] + name)
            except (urllib.error.HTTPError, OSError):
                continue
            if data.startswith(b"\x89PNG"):
                self.play_images[name] = data

    def play_screen(self) -> dict | None:
        """La pantalla PLAYER como la enseña la cámara; None si esta no la ofrece."""
        spec = self.p.get("playback")
        if not spec or not self.client or not any(v in self.values for v in spec["keys"].values()):
            return None
        raw = {spec["keys"][n] for n in spec.get("raw", [])}
        values = {k: (v if k in raw else unit(v)) for k, v in self.values.items()}
        out = sony_play.screen(spec, values, self.p["media_slots"], self._value("timecode"))
        out["buttons"] = [{**b, "enabled": out["buttons"].get(b["id"], False)} for b in spec["buttons"]]
        return out

    def info(self) -> list[tuple[str, list[tuple[str, str]]]]:
        screen = self.play_screen() if self.client else None
        if not screen:
            return []
        rows = [("Clip", screen["clip"] or "—"),
                ("Posición", f"{screen['number']} / {screen['total']}" if screen["has_clips"] else "Sin clips"),
                ("Formato", screen["format"] or "—"), ("Imágenes por segundo", screen["fps"] or "—"),
                ("Protegido", "Sí" if screen["protected"] else "No")]
        if screen["media"]:
            rows.append(("Tarjeta", f"{screen['media']['type']} {screen['media']['slot']}"))
        return [("Reproducción", rows)]

    def playback_actions(self) -> list[tuple[str, str]]:
        spec = self.p.get("playback")
        return [(b["id"], b["label"]) for b in spec["buttons"]] if spec and self.play_screen() else []

    def playback_status(self) -> dict | None:
        screen = self.play_screen()
        if not screen or not screen["has_clips"]:
            return None
        return {"index": int(screen["number"]), "total": int(screen["total"]), "name": screen["clip"],
                "percent": round(screen["percent"]), "playing": screen["playing"], "clips": []}

    def _play_key(self, name: str) -> None:
        spec = self.p["playback"]
        button = next(b for b in spec["buttons"] if b["id"] == name)
        if self._recording():
            raise CommandRejected("No se reproduce mientras la cámara graba.")
        if not self.play_screen()["buttons"][[b["id"] for b in spec["buttons"]].index(name)]["enabled"]:
            raise CommandRejected(f"«{button['label']}» no está disponible ahora en la cámara.")
        self.traffic.write(">>", f'Button.SendKeys ["{button["key"]}"]', button["label"])
        try:
            reply = self._request("Button.SendKeys", [[button["key"]]])
        except savona.SavonaError as e:
            raise CommandRejected(f"La cámara ha rechazado «{button['label']}» ({e}).") from None
        self.traffic.write("<<", json.dumps(reply, default=str)[:300])
        time.sleep(0.4)  # la cámara tarda un instante en cambiar de estado
        self.values.update(self._read_supported(sony_play.keys(spec)))
        self._publish()

    def actions(self) -> dict[str, str]:
        if self.key("wb_mode") not in self.values:
            return {}
        return {name: spec["label"] for name, spec in self.p["actions"].items()}

    def run_action(self, name: str) -> None:
        if name in {b["id"] for b in self.p.get("playback", {}).get("buttons", [])}:
            return self._play_key(name)
        if name not in self.actions():
            raise NotSupported(f"{name}: la cámara no ofrece esta orden")
        spec = self.p["actions"][name]
        self.traffic.write(">>", f'Process.Execute.AutomaticAdjustment ["{spec["process"]}"]', spec["label"])
        try:
            reply = self._request("Process.Execute.AutomaticAdjustment", [[spec["process"]]])
        except savona.SavonaError as e:
            raise CommandRejected(f"La cámara ha rechazado «{spec['label']}» ({e}).") from None
        self.traffic.write("<<", json.dumps(reply, default=str)[:300])
        number = reply.get(spec["process"]) if isinstance(reply, dict) else None
        outcome = self.client.wait_process(number, self.PROCESS_WAIT) if number is not None else None
        self.traffic.write("<<", f"resultado del proceso: {outcome}")
        if outcome is None:
            self._emit(notice=f"{spec['label']}: orden enviada; la cámara no ha comunicado el resultado")
            return
        kind, detail = outcome
        if kind != "Completed":
            codes = " ".join(str(x) for x in (detail[0] if detail and isinstance(detail[0], list) else detail))
            raise CommandRejected(f"La cámara no ha podido completar «{spec['label']}» ({codes or kind}). "
                                  "Revisa que haya imagen válida (luz suficiente, sin barras de color ni reproducción).")
        self.values.update(self._read_supported([self.key("wb"), self.key("tint")]))
        self._publish()
        self._emit(notice=f"{spec['label']}: completado ({self._current(Param.WB)} K, tinte {self._current(Param.TINT)})")
