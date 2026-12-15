"""Driver ARRI por el control web de la propia cámara (HTTP + JSON).

Es el mismo mecanismo que usa la página que sirve la cámara, descrito en
protocols/arri_web.json: all.cgi / update.cgi para leer, set.cgi para ajustar y
call.cgi para grabar. Las listas de valores (EI, ND, estados) y las órdenes de
grabación se leen de los scripts de la cámara conectada, de modo que siempre
corresponden a su firmware. Lo que la cámara no declare queda sin soporte y no
se envía. Los scripts descargados solo se analizan como texto; nunca se ejecutan.
"""
from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.request
from typing import Any

from ..core.driver import CameraDriver, CommandRejected, NotSupported, Setting
from ..core.params import Param
from ..core.traffic import TrafficLog
from . import arri_meta
from .protocols import load_protocol

MAX_BODY = 8_000_000


def parse_type_table(script: str, name: str, must_contain: list[str]) -> list[str] | None:
    """Lista de valores del tipo enumerado `name`; su posición es el número que usa la cámara."""
    pattern = rf'[,{{]\s*{re.escape(name)}\s*:\s*(?:"([\w ]+)"\s*\.split\(" "\)|\[\s*((?:"\w+"\s*,?\s*)+)\])'
    for m in re.finditer(pattern, script):
        items = m.group(1).split(" ") if m.group(1) else re.findall(r'"(\w+)"', m.group(2))
        if all(x in items for x in must_contain):
            return items
    return None


def parse_rec_command(script: str, action: str) -> str | None:
    """Identificador de la orden RecordingStart / RecordingStop (solo si es único)."""
    found = set(re.findall(
        rf'\.push\("(_[\w-]+)"\);\s*\w+\.push\("Behavior_Remote"\);\s*\w+\.publishSysCmd\("{action}"', script))
    return found.pop() if len(found) == 1 else None


def ei_label(token: str) -> int | str:
    m = re.fullmatch(r"EI_(\d+)(_LOW_NOISE)?", token)
    if not m:
        return token
    return f"{m.group(1)} LN" if m.group(2) else int(m.group(1))


def _number(v: Any) -> float | int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if isinstance(v, int):
        return v
    v = round(v, 3)
    return int(v) if v.is_integer() else v


class ArriWebDriver(CameraDriver):
    driver_id = "arri_web"
    TIMEOUT = 5
    ALL_TIMEOUT = 12      # all.cgi trae ~1500 variables: lento con Wi-Fi flojo
    MAX_FAILURES = 3      # sondeos fallidos seguidos antes de dar la conexión por perdida
    CONFIRM = 4.0         # segundos para que la cámara informe del ajuste cambiado
    REC_CONFIRM = 4.0     # segundos para ver el cambio de estado tras REC/STOP
    SCRIPT_TIMEOUT = 25

    def __init__(self, config, model, emit, protocol: dict | None = None):
        super().__init__(config, model, emit)
        self.p = protocol or load_protocol("arri_web")
        self.base = f"http://{config.host}:{self.p.get('port', 80)}"
        self.traffic = TrafficLog(config.name, "arri_web")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.vars: dict[str, dict] = {}
        self._id: Any = None
        self._types: dict[str, list[str]] | None = None
        self._rec: dict[bool, str] = {}
        self._nd: tuple[str, str] | None = None  # (variable, tipo) que usa esta cámara
        self._meta = arri_meta.Meta()
        self._actions: dict[str, str] = {}
        self._tc_cmd: str | None = None
        self._play: dict[str, str] = {}
        self._failures = 0

    def target(self) -> str:
        return f"{self.config.host}:{self.p.get('port', 80)}"

    # ------------------------------------------------------------ red
    def _fetch(self, path: str, body: dict | None = None, timeout: float | None = None) -> str:
        data = json.dumps(body, separators=(",", ":")).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data else "GET")
        if data:
            req.add_header("Content-Type", "application/json;charset=utf-8")
        with self.opener.open(req, timeout=timeout or self.TIMEOUT) as r:
            raw = r.read(MAX_BODY)
        return raw.decode("utf-8", "replace")

    def _json(self, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
        text = self._fetch(path, body, timeout)
        try:
            data = json.loads(text, strict=False)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            self.traffic.write("<<", text[:300], path)
            if "NoLicense" in text:
                raise ConnectionError("La cámara no tiene la licencia de control Wi-Fi (WiFi Remote Access).")
            raise ConnectionError(f"Respuesta inesperada de {path}: ¿es una cámara ARRI?")
        return data

    # ------------------------------------------------------------ conexión
    def connect(self) -> None:
        self.traffic.write("--", f"conectando a {self.base}")
        self._id, self.vars, self._failures = None, {}, 0
        self.tc_clock.reset()
        try:
            if "NoLicense" in self._fetch(self.p["paths"]["license"]):
                raise ConnectionError("La cámara no tiene la licencia de control Wi-Fi (WiFi Remote Access).")
            if self._types is None:
                self._load_scripts()
            self._read_all()
        except Exception as e:
            self.traffic.write("!!", f"{type(e).__name__}: {e}")
            raise
        nd = self.p["settings"]["nd"]
        self._nd = next(((v, t) for v, t in ((nd["var"], nd["type"]), (nd["alt_var"], nd["alt_type"]))
                         if self._raw(v) is not None), None)
        self._log_variables()
        self._publish()

    def _load_scripts(self) -> None:
        script = self._fetch(self.p["paths"]["types_script"], timeout=self.SCRIPT_TIMEOUT)
        types = {}
        for name, must in self.p["types"].items():
            table = parse_type_table(script, name, must)
            if table:
                types[name] = table
            else:
                self.traffic.write("!!", f"tipo {name} no encontrado en el script de la cámara")
        try:
            rec = self._fetch(self.p["paths"]["rec_script"], timeout=self.SCRIPT_TIMEOUT)
        except urllib.error.HTTPError as e:
            self.traffic.write("!!", f"script de grabación: HTTP {e.code}")
            rec = ""
        start, stop = parse_rec_command(rec, "RecordingStart"), parse_rec_command(rec, "RecordingStop")
        self._rec = {True: start, False: stop} if start and stop else {}
        self.traffic.write("--", f"tipos: {', '.join(types) or 'ninguno'}; grabación: {self._rec or 'no encontrada'}")
        self._meta = arri_meta.Meta.parse(script)
        scripts = {"Behavior_Remote": rec}
        pb = self.p.get("playback")
        wanted = {spec["script"] for spec in self.p["actions"].values()} | ({pb["script"]} if pb else set())
        for tag in wanted - set(scripts):
            try:
                scripts[tag] = self._fetch(f"/js/controllers/{tag}-dg.min.js", timeout=self.SCRIPT_TIMEOUT)
            except urllib.error.HTTPError as e:
                self.traffic.write("!!", f"script {tag}: HTTP {e.code}")
                scripts[tag] = ""
        absent = set(self.model.options.get("no_actions", []))  # funciones que este modelo no tiene
        self._actions = {name: found for name, spec in self.p["actions"].items()
                         if name not in absent and (found := arri_meta.parse_command(scripts[spec["script"]], spec["script"], name,
                                                           spec.get("last", False)))}
        self._play = arri_meta.parse_playback(scripts[pb["script"]]) if pb else {}
        self._tc_cmd = self._find_timecode_command(scripts)
        self.traffic.write("--", f"acciones: {', '.join(self._actions) or 'ninguna'}; "
                                 f"reproducción: {', '.join(self._play) or 'ninguna'}")
        self._types = types

    def _find_timecode_command(self, scripts: dict[str, str]) -> str | None:
        spec = self.p["timecode_set"]
        for tag in spec["scripts"]:
            if tag not in scripts:
                try:
                    scripts[tag] = self._fetch(f"/js/controllers/{tag}-dg.min.js", timeout=self.SCRIPT_TIMEOUT)
                except urllib.error.HTTPError as e:
                    self.traffic.write("!!", f"script {tag}: HTTP {e.code}")
                    continue
            first = re.escape(spec["vars"][0])
            if m := re.search(rf'\.push\("(_[\w-]+)"\);\s*\w+\.push\("{first}"\)', scripts[tag]):
                return m.group(1)
        self.traffic.write("!!", "orden de time code no encontrada")
        return None

    def _read_all(self) -> None:
        data = self._json(self.p["paths"]["all"], timeout=self.ALL_TIMEOUT)
        if not isinstance(data.get("variables"), dict) or "id" not in data:
            if "NoLicense" in str(data.get("result", "")):
                raise ConnectionError("La cámara no tiene la licencia de control Wi-Fi (WiFi Remote Access).")
            raise ConnectionError("La cámara no ha devuelto sus variables (all.cgi).")
        self.vars = {}
        self._merge(data["variables"])
        self._id = data["id"]

    def _merge(self, variables: dict) -> None:
        for name, entry in variables.items():
            if isinstance(entry, dict):
                self.vars.setdefault(name, {}).update(entry)

    def _log_variables(self) -> None:
        """Deja en el registro lo que declara la cámara de las variables que usamos."""
        names = []
        for spec in self.p["settings"].values():
            names += [spec.get(k) for k in ("var", "alt_var", "min_var", "max_var")]
        st = self.p["status"]
        names += [st["state"]["var"], st["card_selected"], *st["timecode"], *st["battery"],
                  *st["clip"]["a"], *st["clip"]["b"], st["media_seconds"]["a"], st["media_seconds"]["b"]]
        for name in filter(None, names):
            self.traffic.write("--", f"{name} = {json.dumps(self.vars.get(name))[:300]}")
        self.traffic.write("--", f"la cámara declara {len(self.vars)} variables")

    def poll(self) -> None:
        try:
            self._refresh()
        except OSError as e:  # un corte breve del Wi-Fi no debe tirar la conexión
            self._failures += 1
            self.traffic.write("!!", f"sondeo fallido {self._failures}/{self.MAX_FAILURES}: {e}")
            if self._failures >= self.MAX_FAILURES:
                raise
            self._id = None
            return
        self._failures = 0
        self._publish()

    def _refresh(self) -> None:
        before = time.monotonic()
        self._fetch_variables()
        if (second := self._tc_seconds()) is not None:
            self.tc_clock.observe(second, before, time.monotonic())

    def _fetch_variables(self) -> None:
        if self._id is None:
            self._read_all()
            return
        data = self._json(f"{self.p['paths']['update']}?id={self._id}")
        if isinstance(data.get("variables"), dict):
            self._merge(data["variables"])
        elif "Invalid id" in str(data.get("ERROR", "")):
            self._read_all()
        elif "NoLicense" in str(data.get("result", "")):
            raise ConnectionError("La cámara no tiene la licencia de control Wi-Fi (WiFi Remote Access).")

    # ------------------------------------------------------------ lectura
    def _raw(self, name: str) -> Any:
        return self.vars.get(name, {}).get("value")

    def _table(self, type_name: str) -> list[str]:
        return (self._types or {}).get(type_name, [])

    def _token(self, var: str, type_name: str) -> str | None:
        v, table = self._raw(var), self._table(type_name)
        return table[v] if type(v) is int and 0 <= v < len(table) else None

    def _label(self, param: Param, token: str) -> Any:
        if param == Param.EI:
            return ei_label(token)
        return self.p["nd_labels"].get(token, token)

    def _enum_spec(self, param: Param) -> tuple[str, str] | None:
        if param == Param.ND:
            return self._nd
        spec = self.p["settings"][param.value]
        return spec["var"], spec["type"]

    def _choices(self, param: Param) -> dict[Any, int]:
        """etiqueta -> número, solo con los valores que la cámara permite elegir ahora."""
        spec = self._enum_spec(param)
        if not spec:
            return {}
        var, type_name = spec
        props = self.vars.get(var, {}).get("properties")
        out = {}
        for i, token in enumerate(self._table(type_name)):
            if isinstance(props, list) and (i >= len(props) or props[i] & 3 != 3):  # 1 visible, 2 habilitado
                continue
            out[self._label(param, token)] = i
        return out

    def _limits(self, spec: dict) -> tuple[float | None, float | None]:
        entry = self.vars.get(spec["var"], {})
        lo = entry.get("min", self._raw(spec.get("min_var", "")))
        hi = entry.get("max", self._raw(spec.get("max_var", "")))
        return _number(lo), _number(hi)

    def _publish(self) -> None:
        values: dict[Param, Any] = {}
        options: dict[Param, list] = {}
        st = self.p["status"]

        for param in (Param.EI, Param.ND):
            spec = self._enum_spec(param)
            if spec:
                token = self._token(*spec)
                values[param] = None if token is None else self._label(param, token)
                if choices := self._choices(param):
                    options[param] = list(choices)
        for param in (Param.FPS, Param.SHUTTER, Param.WB, Param.TINT):
            spec = self.p["settings"][param.value]
            values[param] = _number(self._raw(spec["var"]))
            lo, hi = self._limits(spec)
            if lo is None or hi is None or lo >= hi:
                continue
            if param in (Param.WB, Param.TINT):
                options[param] = [lo, hi]
            elif listed := [v for v in self.model.options.get(param.value, []) if lo <= v <= hi]:
                options[param] = listed

        token = self._token(st["state"]["var"], st["state"]["type"])
        values[Param.REC] = None if token is None else token in st["state"]["recording"]

        tc = [self._raw(n) for n in st["timecode"]]
        if all(type(x) is int for x in tc[:3]):
            values[Param.TIMECODE] = ":".join(f"{x:02d}" for x in tc if type(x) is int)

        card = "b" if self._raw(st["card_selected"]) else "a"
        values[Param.CLIP] = self._clip_name(card)
        degrees = _number(self._raw(st["temperature"]))
        values[Param.TEMP] = None if degrees is None else round(degrees, 1)
        seconds = self._raw(st["media_seconds"][card])
        if type(seconds) is int:
            values[Param.MEDIA] = max(0, min(seconds, st["media_seconds"]["max"])) // 60
        volts = [v for v in (_number(self._raw(n)) for n in st["battery"]) if v and v > 0]
        values[Param.BATTERY] = round(volts[0], 1) if volts else None

        self._emit(values=values, options=options)

    def _clip_name(self, card: str) -> str | None:
        """Último clip grabado en la tarjeta (o el que se está grabando); sin clips, bobina y siguiente."""
        st = self.p["status"]
        spec = st["clip_table"]
        table, last = (self._raw(n) for n in spec[card])
        if isinstance(table, list) and type(last) is int and 0 <= last < len(table):
            row = table[last]
            col = self._name_col(table)
            name = row[col] if isinstance(row, list) and len(row) > col else None
            if isinstance(name, str) and name:
                short = re.match(r"[A-Za-z]_\d{3,4}C\d{3,4}", name)
                return short.group(0) if short else name.rsplit(".", 1)[0]
        reel, upcoming = (self._raw(n) for n in st["clip"][card])
        if type(reel) is int and type(upcoming) is int:
            return f"R{reel:04d} C{upcoming:03d}"
        return None

    def unsupported(self) -> set[Param]:
        st = self.p["status"]
        missing = set()
        if self._raw(st["temperature"]) is None:
            missing.add(Param.TEMP)
        for key, spec in self.p["settings"].items():
            param = Param(key)
            if param in (Param.EI, Param.ND):
                enum_spec = self._enum_spec(param)
                if not enum_spec or self._raw(enum_spec[0]) is None or not self._table(enum_spec[1]):
                    missing.add(param)
            elif self._raw(spec["var"]) is None:
                missing.add(param)
        if not self._rec or self._token(st["state"]["var"], st["state"]["type"]) is None:
            missing.add(Param.REC)
        card = ("a", "b")
        for param, names in ((Param.TIMECODE, st["timecode"][:1]), (Param.BATTERY, st["battery"]),
                             (Param.CLIP, [st["clip"][c][0] for c in card]),
                             (Param.MEDIA, [st["media_seconds"][c] for c in card])):
            if all(self._raw(n) is None for n in names):
                missing.add(param)
        return missing

    # ------------------------------------------------------------ órdenes
    def set_param(self, param: Param, value: Any) -> None:
        if param.value not in self.p["settings"] or param in self.unsupported():
            raise NotSupported(f"{param.value}: la cámara no lo ofrece")
        if param in (Param.EI, Param.ND):
            var = self._enum_spec(param)[0]
            choices = self._choices(param)
            if value not in choices:
                raise CommandRejected(f"{param.value}={value} no está disponible ahora en la cámara.")
            wire: Any = choices[value]
        else:
            spec = self.p["settings"][param.value]
            var = spec["var"]
            if _number(value) is None:
                raise CommandRejected(f"{param.value}: valor no numérico ({value}).")
            lo, hi = self._limits(spec)
            if (lo is not None and value < lo) or (hi is not None and value > hi):
                raise CommandRejected(f"{param.value}={value} fuera del rango de la cámara ({lo}–{hi}).")
            wire = value
        self._send({var: wire}, f"{param.value}={value}")

    def _send(self, body: dict, what: str) -> None:
        self.traffic.write(">>", f"{self.p['paths']['set']} {json.dumps(body)}")
        reply = self._json(self.p["paths"]["set"], body)
        self.traffic.write("<<", json.dumps(reply)[:500])
        if reply.get("result") != 1:
            raise CommandRejected(f"La cámara ha rechazado {what} (respuesta {reply.get('result')}).")
        # La cámara real responde «correcto» a cambios que luego no aplica: solo vale lo que ella informe.
        deadline = time.monotonic() + self.CONFIRM
        while True:
            try:
                self._refresh()
            except OSError as e:  # la cámara tarda a veces en contestar al sondeo: releer todo en vez de fallar
                self.traffic.write("!!", f"confirmación de «{what}»: {e}")
                self._id = None
                if time.monotonic() >= deadline:
                    raise
            if self.interrupted() or all(self._applied(var, wire) for var, wire in body.items()):
                self._publish()
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        self._publish()
        raise CommandRejected(f"La cámara no ha aplicado {what}: no está disponible con su configuración actual.")

    def _applied(self, var: str, wire: Any) -> bool:
        now = self._raw(var)
        if _number(wire) is not None and _number(now) is not None:
            return abs(now - wire) < 0.002
        return now == wire

    def record(self, start: bool) -> None:
        if Param.REC in self.unsupported():
            raise NotSupported("grabación: la cámara no ofrece la orden")
        self.poll()
        if self._recording() is start:  # ya está así: la cámara rechazaría la orden (STOP sin grabar = -1012)
            return
        self._confirm_record(start, self._call(self._rec[start], "REC" if start else "STOP"))

    def prepare_record(self, start: bool):
        if Param.REC in self.unsupported():
            raise NotSupported("grabación: la cámara no ofrece la orden")
        self.poll()
        if self._recording() is start:
            return lambda: None
        command, what = self._rec[start], "REC" if start else "STOP"
        path = self.p["paths"]["call"]
        body = json.dumps({"command": command, "set": {}}, separators=(",", ":")).encode()
        conn = http.client.HTTPConnection(self.config.host, self.p.get("port", 80), timeout=self.TIMEOUT)
        conn.connect()  # fuera del disparo: el saludo TCP por Wi-Fi tarda distinto en cada cámara

        def fire():
            try:
                conn.request("POST", path, body, {"Content-Type": "application/json;charset=utf-8"})
                reply = json.loads(conn.getresponse().read(MAX_BODY), strict=False)
            except (OSError, ValueError, http.client.HTTPException) as e:
                self.traffic.write("!!", f"{what} simultáneo: {e}; se reenvía")
                detail = self._call(command, what)
            else:
                self.traffic.write(">>", f"{path} {body.decode()}", f"{what} simultáneo")
                self.traffic.write("<<", json.dumps(reply)[:500])
                detail = self._result(reply, what)
            finally:
                conn.close()
            return lambda: self._confirm_record(start, detail)

        return fire

    def _confirm_record(self, start: bool, detail: str) -> None:
        """Que la cámara admita la orden no basta: comprobar que cambia de estado."""
        deadline = time.monotonic() + self.REC_CONFIRM
        while True:
            self.poll()
            if self._recording() is start or self.interrupted():
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(0.25)
        what = "empezado a grabar" if start else "parado la grabación"
        raise CommandRejected(f"La cámara no ha {what}. {self._rec_hint(start)}{detail}".strip())

    def _name_col(self, table) -> int:
        """Columna del nombre de archivo en la tabla de clips: cambia según modelo (ALEXA 35: 16, Mini LF: 14)."""
        fixed = self.p["status"]["clip_table"]["name_field"]
        rows = [r for r in table if isinstance(r, list)] if isinstance(table, list) else []
        for r in rows[:3]:
            if len(r) > fixed and isinstance(r[fixed], str) and "." in r[fixed]:
                return fixed
        for r in rows[:3]:
            for i, v in enumerate(r):
                if isinstance(v, str) and re.search(r"\.\w{2,4}$", v):
                    return i
        return fixed

    def _recording(self) -> bool | None:
        st = self.p["status"]["state"]
        token = self._token(st["var"], st["type"])
        return None if token is None else token in st["recording"]

    def _rec_hint(self, start: bool) -> str:
        st = self.p["status"]
        card = "b" if self._raw(st["card_selected"]) else "a"
        if start and self._raw(st["media_seconds"][card]) == 0:
            return "La tarjeta seleccionada no tiene tiempo disponible: revisa que haya tarjeta y esté formateada. "
        return ""

    def _call(self, command: str, what: str) -> str:
        body = {"command": command, "set": {}}
        self.traffic.write(">>", f"{self.p['paths']['call']} {json.dumps(body)}", what)
        reply = self._json(self.p["paths"]["call"], body)
        self.traffic.write("<<", json.dumps(reply)[:500])
        return self._result(reply, what)

    def _result(self, reply: dict, what: str) -> str:
        result = reply.get("result")
        if not isinstance(result, (int, float)) or -1000 < result < 0:
            raise CommandRejected(f"La cámara ha rechazado la orden {what} (respuesta {result}).")
        try:  # resultado final de la orden, como hace la web
            final = self._json(self.p["paths"]["wait"])
        except OSError as e:
            self.traffic.write("!!", f"wait.cgi: {e}")
            return ""
        self.traffic.write("<<", json.dumps(final)[:500], "wait.cgi")
        code = final.get("result")
        # como la web oficial: un resultado negativo es un fallo (−1019 = «ya existe», informativo)
        if isinstance(code, (int, float)) and code < 0 and code != -1019:
            raise CommandRejected(f"La cámara ha rechazado la orden {what} (código {int(code)}): "
                                  f"no está disponible con la configuración actual.")
        error = str(final.get("error", ""))
        return f"(respuesta de la cámara: {error})" if error else ""

    def flag(self, name: str) -> bool:
        return self._raw(name) is True

    # ------------------------------------------------------------ time code
    def _tc_seconds(self) -> int | None:
        h, m, s = (self._raw(n) for n in self.p["status"]["timecode"][:3])
        return h * 3600 + m * 60 + s if all(type(x) is int for x in (h, m, s)) else None

    def timecode_info(self) -> dict | None:
        if not self._tc_cmd or self._tc_seconds() is None:
            return None
        spec = self.p["timecode_set"]
        settings = {s.name: s for s in self.settings()}
        mode, free = settings.get(spec["mode_var"]), settings.get(spec["free_run_var"])
        label = next((text for text, v in mode.options if v == mode.value), "?") if mode else None
        rate = settings.get("ProjectRate")
        rate = self.display("ProjectRate") if rate is None else rate.display()
        number = re.match(r"\s*(\d+(?:[.,]\d+)?)", rate or "")
        return {"mode": label, "free_run": bool(free.value) if free else None,
                "ready": label in (None, spec["mode_label"]) and (free is None or bool(free.value)),
                "rate": rate, "fps": round(float(number.group(1).replace(",", "."))) if number else None,
                "drop": bool(self._raw("TCCountModeIsDrop_Effective"))}

    def prepare_timecode(self, value: tuple[int, int, int, int]):
        info = self.timecode_info()
        if not info:
            raise NotSupported("time code: la cámara no ofrece la orden")
        if self._recording():
            raise CommandRejected("No se cambia el time code mientras graba.")
        spec = self.p["timecode_set"]
        if not info["ready"]:  # en Regen o Jam sync, o en Rec run, el valor no se mantendría
            for setting in self.settings():
                if setting.name == spec["mode_var"]:
                    preset = next(v for text, v in setting.options if text == spec["mode_label"])
                    if setting.value != preset:
                        self.set_setting(setting.name, preset)
                elif setting.name == spec["free_run_var"] and not setting.value:
                    self.set_setting(setting.name, True)
        h, m, s, f = value
        if info["fps"]:
            f = min(f, info["fps"] - 1)
        body = {"command": self._tc_cmd, "set": dict(zip(spec["vars"], (h, m, s, f)))}

        def fire():
            self.traffic.write(">>", f"{self.p['paths']['call']} {json.dumps(body)}", "time code")
            reply = self._json(self.p["paths"]["call"], body)
            self.traffic.write("<<", json.dumps(reply)[:500])
            self._result(reply, "time code")

        return fire

    def timecode_offset(self, expected) -> float | None:
        """La cámara solo informa de horas, minutos y segundos: se espera al cambio de segundo para
        compararlo con el reloj con una precisión de unas décimas de segundo o mejor."""
        time.sleep(0.4)  # que la cámara ya haya aplicado el valor
        self._refresh()
        last = self._tc_seconds()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            before = time.monotonic()
            self._refresh()
            now, after = self._tc_seconds(), time.monotonic()
            if now is not None and last is not None and now != last:
                self._publish()
                diff = now - expected((before + after) / 2)
                return (diff + 43200) % 86400 - 43200
            time.sleep(0.02)
        return None

    # ------------------------------------------------------------ todas las funciones
    def settings(self) -> list[Setting]:
        found = arri_meta.build_settings(dict(self.vars), self._meta, self.p["sensitive"])
        # variables internas de la pantalla de la cámara: no son ajustes
        return [s for s in found if not re.search(self.p["hidden"], s.name)]

    def display(self, name: str) -> str | None:
        """Valor de una variable como lo pinta la cámara (para las filas de solo lectura de su menú)."""
        if name.startswith("@"):
            return self._composite(name)
        entry = self.vars.get(name)
        if not entry or re.search("password|passwd", name, re.I):
            return None
        value, kind = entry.get("value"), entry.get("type")
        if kind == "string":
            return value if isinstance(value, str) else None
        if kind == "bool":
            return "On" if value else "Off"
        if kind == "enumint" and self._meta:
            type_name = self._meta.types.get(name, "")
            table = self._meta.tables.get(type_name) or []
            return self._meta.label(type_name, table[value]) if type(value) is int and 0 <= value < len(table) else None
        number = _number(value)
        if number is None:
            return None
        return f"{number:.2f}".rstrip("0").rstrip(".") if isinstance(number, float) else str(number)

    def _composite(self, name: str) -> str | None:
        """Textos de Lens Info que la web arma con varias variables (contrastados con una ALEXA 35 con un
        Supreme Prime 85 montado: «/i lens», «85.0mm», «∞», «T 1.4» + «5/10», «-» en lo que no tiene)."""
        def text(var: str) -> str:
            v = self._raw(var)
            return v.strip() if isinstance(v, str) else ""

        mounted = bool(text("LensName") or text("LensSerialNumberString") or text("LDAActiveSerialNo"))
        if name == "@LensType":
            parts = [p for p in (text(v) for v in ("LDAActiveVendor", "LDAActiveModel", "LDAActiveScaleClass")) if p]
            return "  ".join(parts) if parts else ("/i lens" if mounted else None)
        if not mounted:
            return None
        if name == "@Extender":
            return text("LDSConverterDescrShort") or "-"
        if name == "@Diopter":  # con filtro o dioptría pone su nombre, que solo la cámara sabe formatear
            return "-" if not text("DiopterFilename") and not _number(self._raw("FrontDiopterPowerValue")) else None
        if name == "@FocalLength":
            zoom = _number(self._raw("LDSZoomValue"))
            return f"{zoom / 1000:.1f}mm" if zoom else "-"
        if name == "@Focus":
            return "∞" if _number(self._raw("LDSFocusValueFeet")) == -1 else None  # el resto, solo en la cámara
        if name == "@Iris":
            full, sub = self.display("LDSIrisFullStops"), _number(self._raw("LDSIrisSubStops"))
            if not full or full == "Invalid":
                return "-"
            return f"{full} {sub}/10" if sub else full
        return None

    def info(self) -> list[tuple[str, list[tuple[str, str]]]]:
        """Datos de solo lectura tal como los declara la cámara (solo los que tienen valor)."""
        def text(name: str) -> str:
            v = self._raw(name)
            return v.strip() if isinstance(v, str) else ""

        def section(title: str, fields: tuple[tuple[str, str], ...]):
            rows = [(label, text(var)) for label, var in fields if text(var)]
            return (title, rows) if rows else None

        out = [section("Cámara", (("ID de cámara", "CameraID"), ("Gestión de color", "CcmIdentifier"))),
               section("Imagen", (("Look activo", "LookActive_Name"), ("Líneas de encuadre", "FramelineName"),
                                  ("Objetivo", "LensName"), ("N.º de serie del objetivo", "LensSerialNumberString"))),
               section("Metadatos", tuple((label, "Metadata" + name) for label, name in (
                   ("Producción", "Production"), ("Director", "Director"), ("Director de fotografía", "Cinematographer"),
                   ("Operador", "Operator"), ("Compañía", "Company"), ("Localización", "Location"),
                   ("Escena", "Scene"), ("Toma", "Take"))))]
        for letter in "AB":
            out.append(section(f"Tarjeta {letter}", (
                ("Modelo", f"Card{letter}ModelInfo"), ("N.º de serie", f"Card{letter}SerialNumber"),
                ("Firmware", f"Card{letter}FirmwareVersion"))))
        spec = self.p["status"]["clip_table"]
        for letter in "AB":
            table = self._raw(spec[letter.lower()][0])
            col = self._name_col(table)
            names = [(f"{i}", r[col]) for i, r in enumerate(table, 1)
                     if isinstance(r, list) and len(r) > col and isinstance(r[col], str)] \
                if isinstance(table, list) else []
            if names:
                out.append((f"Clips de la tarjeta {letter} ({len(names)})", names[::-1]))
        return [s for s in out if s]

    def set_setting(self, name: str, value: Any) -> None:
        setting = next((s for s in self.settings() if s.name == name), None)
        if not setting:
            raise NotSupported(f"{name}: la cámara no permite cambiarlo")
        if setting.kind == "enum":
            ok = any(v == value for _, v in setting.options)
        elif setting.kind == "bool":
            ok = isinstance(value, bool)
        elif setting.kind == "str":
            ok = isinstance(value, str)
        else:
            ok = _number(value) is not None and not (
                (setting.min is not None and value < setting.min) or (setting.max is not None and value > setting.max))
            ok = ok and (setting.kind != "int" or float(value).is_integer())
            if ok and setting.kind == "int":
                value = int(value)
        if not ok:
            raise CommandRejected(f"{setting.label}: valor no admitido ({value}).")
        self._send({name: value}, setting.label)

    def actions(self) -> dict[str, str]:
        return {name: self.p["actions"][name]["label"] for name in self._actions}

    def playback_actions(self) -> list[tuple[str, str]]:
        """Órdenes de reproducción que ofrece esta cámara, en orden de uso; se ejecutan con run_action."""
        pb = self.p.get("playback", {})
        return [(name, label) for name, label in pb.get("actions", {}).items() if pb["commands"][name] in self._play]

    def playback_status(self) -> dict | None:
        """Clip y progreso mientras la cámara está en reproducción (variables que ella misma publica)."""
        pb = self.p.get("playback")
        if not pb or self._token("MajorState", "MajorState") != "PLAYBACK":
            return None
        index, percent, speed = (self._raw(n) for n in ("PlaybackClipIndex", "PlaybackPositionPercent", "PlaybackSpeed"))
        medium = self._raw("PlaybackMediumActive")
        card = {1: "a", 2: "b"}.get(medium) if type(medium) is int else None
        if type(index) is not int or index < 0 or not card:
            return None
        spec = self.p["status"]["clip_table"]
        table = self._raw(spec[card][0])
        row = table[index] if isinstance(table, list) and index < len(table) else None
        col = self._name_col(table)
        name = row[col] if isinstance(row, list) and len(row) > col else None
        names = [r[col] if isinstance(r, list) and len(r) > col else None
                 for r in table] if isinstance(table, list) else []
        return {"index": index + 1, "total": len(table) if isinstance(table, list) else None,
                "name": name if isinstance(name, str) else None,
                "percent": percent if type(percent) is int else 0, "playing": bool(speed),
                "clips": tuple(n if isinstance(n, str) else "—" for n in names)}

    def _send_play(self, key: str, sets: dict, label: str) -> None:
        body = {"command": self._play[key], "set": sets}
        self.traffic.write(">>", f"{self.p['paths']['call']} {json.dumps(body)}", label)
        reply = self._json(self.p["paths"]["call"], body)
        self.traffic.write("<<", json.dumps(reply)[:500])
        if not isinstance(reply.get("result"), (int, float)) or -1000 < reply["result"] < 0:
            raise CommandRejected(f"La cámara ha rechazado «{label}» (respuesta {reply.get('result')}).")
        final = self._json(self.p["paths"]["wait"])
        self.traffic.write("<<", json.dumps(final)[:500], "wait.cgi")
        if isinstance(final.get("result"), (int, float)) and -1000 < final["result"] < 0:
            raise CommandRejected(f"La cámara ha rechazado «{label}»: {final.get('error', final['result'])}")

    def _goto_clip(self, number: int) -> None:
        """Salta al clip n.º `number` (1 = el primero) con las órdenes anterior/siguiente, comprobando cada paso."""
        label = f"Ir al clip {number}"
        now = self.playback_status()
        if not now:
            raise CommandRejected(f"{label}: abre antes la reproducción.")
        if not 1 <= number <= (now["total"] or 0):
            raise CommandRejected(f"{label}: la tarjeta tiene {now['total']} clips.")
        total = now["total"]
        current = now["index"]
        for _ in range(2 * total + 2):
            if current == number:
                break
            self._send_play("Next" if number > current else "Prev", {}, label)
            deadline = time.monotonic() + 3.0
            changed = False
            while time.monotonic() < deadline:  # esperar a que la cámara informe del cambio
                time.sleep(0.2)
                self._refresh()
                now = self.playback_status()
                if now and now["index"] != current:
                    current, changed = now["index"], True
                    break
            if not changed:
                break
        self._publish()
        if current != number:
            raise CommandRejected(f"{label}: la cámara se quedó en el clip {current}.")
        self._emit(notice=f"{label}: hecho")

    def _playback(self, name: str) -> None:
        pb = self.p["playback"]
        key = pb["commands"][name]
        label = pb["actions"][name]
        if self._recording():
            raise CommandRejected(f"{label}: la cámara está grabando.")
        if key == "Prepare":
            if self._token("MajorState", "MajorState") != "STBY":
                raise CommandRejected(f"{label}: la cámara debe estar en espera (STBY).")
            card = "B" if self._raw(pb["card_b_selected"]) else "A"
            medium = pb["medium_table"].index(f"CARD_{card}")
            version = self._raw(pb["version_var"].replace("{X}", card))
            sets = {pb["medium_var"]: medium, pb["version_var"].replace("{X}", card): version}
        else:
            sets = {}
        self._send_play(key, sets, label)
        if key == "End":  # la web también deja el modo de pantalla normal
            if "PlayBackExit" in self._actions:
                self._call(self._actions["PlayBackExit"], self.p["actions"]["PlayBackExit"]["label"])
            elif pb.get("gui_var") and self._raw(pb["gui_var"]) not in (None, pb["gui_normal"]):
                time.sleep(0.5)  # la Mini LF no tiene «salir»: la web escribe GuiMode = NORMAL al acabar
                self._send({pb["gui_var"]: pb["gui_normal"]}, "pantalla normal")
        self._refresh()
        self._publish()
        self._emit(notice=f"{label}: orden enviada")

    def run_action(self, name: str) -> None:
        if name.startswith("PlayGoto:") and name[9:].isdigit() and self._play.get("Next") and self._play.get("Prev"):
            if self._recording():
                raise CommandRejected("Ir al clip: la cámara está grabando.")
            return self._goto_clip(int(name[9:]))
        if name in self.p.get("playback", {}).get("actions", {}):
            if self.p["playback"]["commands"][name] not in self._play:
                raise NotSupported(f"{name}: la cámara no ofrece esta orden")
            return self._playback(name)
        if name not in self._actions:
            raise NotSupported(f"{name}: la cámara no ofrece esta orden")
        label = self.p["actions"][name]["label"]
        detail = self._call(self._actions[name], label)
        self._emit(notice=f"{label}: orden enviada {detail}".strip())
