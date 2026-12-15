"""Driver HTTP para cámaras de cine Sony, dirigido por protocols/sony_http.json.

Sondea el estado periódicamente y envía órdenes como peticiones HTTP con
autenticación digest. Rutas a null = no verificadas = no se envían.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from ..core.driver import AuthError, CameraDriver, NotSupported
from ..core.params import Param
from ..core.traffic import TrafficLog
from .protocols import load_protocol


def _dig(data: Any, dotted: str) -> Any:
    for part in dotted.split("."):
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit():
            data = data[int(part)] if int(part) < len(data) else None
        else:
            return None
    return data


class SonyHttpDriver(CameraDriver):
    driver_id = "sony_http"
    TIMEOUT = 3

    def target(self) -> str:
        return f"{self.config.host}:{self.p.get('port', 80)}"

    def __init__(self, config, model, emit, protocol: dict | None = None):
        super().__init__(config, model, emit)
        self.p = protocol or load_protocol("sony_http")
        self.base = f"{self.p.get('scheme', 'http')}://{config.host}:{self.p.get('port', 80)}"
        self.traffic = TrafficLog(config.name, "sony_http")
        self.opener = self._make_opener()

    @property
    def user(self) -> str:
        return self.config.user or self.p.get("auth", {}).get("user", "admin")

    def _make_opener(self):
        auth = self.p.get("auth", {})
        mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        mgr.add_password(None, self.base, self.user, self.config.password)
        handlers = []
        if auth.get("method") == "digest":
            handlers.append(urllib.request.HTTPDigestAuthHandler(mgr))
        elif auth.get("method") == "basic":
            handlers.append(urllib.request.HTTPBasicAuthHandler(mgr))
        return urllib.request.build_opener(*handlers)

    def _request(self, spec: dict | None, what: str, value: Any = None) -> bytes:
        if not spec or not spec.get("path"):
            raise NotSupported(f"{what} sin verificar en sony_http.json")
        path = spec["path"].replace("{value}", urllib.parse.quote(str(value), safe=""))
        body = spec.get("body")
        data = body.replace("{value}", json.dumps(value)).encode() if body else None
        req = urllib.request.Request(self.base + path, data=data, method=spec.get("method", "GET"))
        if data:
            req.add_header("Content-Type", "application/json")
        self.traffic.write(">>", f"{req.method} {path} {body or ''}".strip(), what)
        with self.opener.open(req, timeout=self.TIMEOUT) as r:
            resp = r.read()
        self.traffic.write("<<", resp[:2000].decode("utf-8", "replace"), f"HTTP {r.status}")
        return resp

    def unsupported(self) -> set[Param]:
        fields = self.p["status"]["fields"]
        missing = {Param(k) for k, v in fields.items() if not v}
        missing |= {Param(k) for k, v in self.p["set"].items() if not v.get("path")}
        if not self.p["rec_start"].get("path"):
            missing.add(Param.REC)
        return missing

    def connect(self) -> None:
        if self.p["status"].get("path"):
            self.poll()
        else:  # al menos comprobar que la cámara responde por HTTP
            req = urllib.request.Request(self.base + "/", method="GET")
            self.traffic.write("--", f"conectando a {self.base}")
            try:
                try:
                    resp = self.opener.open(req, timeout=self.TIMEOUT)
                except urllib.error.HTTPError as e:
                    resp = e  # 401/404 = hay servidor
                with resp:
                    self.traffic.write("<<", f"HTTP {resp.code} Server: {resp.headers.get('Server', '?')}")
                    if resp.code == 401:
                        raise AuthError(f"La cámara ha rechazado el usuario «{self.user}» o la contraseña. Edita la "
                                        "cámara y escribe los de su control web." if self.config.password else
                                        "La cámara pide usuario y contraseña. Edita la cámara y escribe los de su "
                                        "control web.")
            except OSError as e:
                self.traffic.write("!!", f"{type(e).__name__}: {e}")
                raise
            # Un servidor web no demuestra que sea la cámara: no decir "Conectada".
            self.connected_status = "Web accesible (sin verificar)"

    def poll(self) -> None:
        st = self.p["status"]
        if not st.get("path"):
            return
        raw = self._request(st, "status")
        data = json.loads(raw) if st.get("format") == "json" else dict(
            line.split("=", 1) for line in raw.decode().splitlines() if "=" in line)
        values = {}
        for key, dotted in st["fields"].items():
            if dotted:
                v = _dig(data, dotted) if st.get("format") == "json" else data.get(dotted)
                if v is not None:
                    if key == "rec":
                        v = str(v) in st.get("rec_true_values", [])
                    values[Param(key)] = v
        if values:
            self._emit(values=values)

    def set_param(self, param: Param, value: Any) -> None:
        self._request(self.p["set"].get(param.value), f"set {param.value}", value)
        self._emit(values={param: value})

    def record(self, start: bool) -> None:
        self._request(self.p["rec_start" if start else "rec_stop"], "rec")
