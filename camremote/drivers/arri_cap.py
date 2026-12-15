"""Driver ARRI CAP (Camera Access Protocol) sobre TCP.

El driver es genérico: cabecera, códigos de comando e IDs de variable salen de
protocols/arri_cap.json. Lo que esté a null no se envía nunca (NotSupported),
para no mandar bytes inventados a una cámara en rodaje.
"""
from __future__ import annotations

import socket
import struct
import threading
from typing import Any

from ..core.codec import FrameCodec, decode_value, encode_value
from ..core.driver import CameraDriver, NotSupported
from ..core.params import Param
from ..core.traffic import TrafficLog
from .protocols import load_protocol


class ArriCapDriver(CameraDriver):
    driver_id = "arri_cap"

    def __init__(self, config, model, emit, protocol: dict | None = None):
        super().__init__(config, model, emit)
        self.p = protocol or load_protocol("arri_cap")
        self.codec = FrameCodec(self.p["framing"])
        self.cmds: dict = self.p["commands"]
        self.types: dict = self.p["message_types"]
        self.vars: dict = self.p["variables"]
        self.var_by_id = {v["id"]: (Param(k), v) for k, v in self.vars.items() if v.get("id") is not None}
        self.sock: socket.socket | None = None
        self._msg_id = 0
        self._send_lock = threading.Lock()
        self._reader: threading.Thread | None = None
        self.traffic = TrafficLog(config.name, "arri_cap")

    # ---------- helpers ----------
    def _need(self, table: dict, key: str, what: str):
        v = table.get(key)
        if v is None:
            raise NotSupported(f"{what} '{key}' sin verificar en arri_cap.json")
        return v

    def unsupported(self) -> set[Param]:
        missing = {Param(k) for k, v in self.vars.items() if v.get("id") is None}
        if self.cmds.get("set_variable") is None:
            missing |= {p for p in Param if p in (Param.FPS, Param.SHUTTER, Param.EI, Param.WB, Param.TINT, Param.ND)}
        if self.cmds.get("rec_start") is None or self.cmds.get("rec_stop") is None:
            missing.add(Param.REC)
        return missing

    def _send(self, command_key: str, payload: bytes = b"") -> None:
        cmd = self._need(self.cmds, command_key, "Comando")
        mtype = self._need(self.types, "command", "Tipo de mensaje")
        with self._send_lock:
            self._msg_id = (self._msg_id + 1) & 0xFFFF
            frame = self.codec.pack(payload, type=mtype, msg_id=self._msg_id, command=cmd)
            # El login lleva la contraseña: nunca se escribe en el registro.
            self.traffic.write(">>", "[oculto]" if command_key == "client_login" else frame, command_key)
            assert self.sock is not None
            self.sock.sendall(frame)

    def _var_payload(self, param: Param, value: Any = None, with_value: bool = True) -> bytes:
        spec = self.vars.get(param.value) or {}
        vid = spec.get("id")
        if vid is None:
            raise NotSupported(f"variable '{param.value}' sin verificar en arri_cap.json")
        out = encode_value(self.p["variable_id_type"], vid)
        if with_value:
            if "enum" in spec:
                if str(value) not in spec["enum"]:
                    raise NotSupported(f"valor {value} no está en el enum de '{param.value}'")
                value = spec["enum"][str(value)]
            out += encode_value(spec["type"], value)
        return out

    def _recv_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            assert self.sock is not None
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("La cámara cerró la conexión")
            buf += chunk
        return buf

    # ---------- ciclo de vida ----------
    def target(self) -> str:
        return f"{self.config.host}:{self.p.get('port', 7777)}"

    def connect(self) -> None:
        port = int(self.p.get("port", 7777))
        self.traffic.write("--", f"conectando a {self.target()}")
        try:
            self.sock = socket.create_connection((self.config.host, port), timeout=5)
        except OSError as e:
            self.traffic.write("!!", f"{type(e).__name__}: {e}")
            raise
        self.sock.settimeout(None)
        self.traffic.write("--", f"conectado a {self.config.host}:{port}")
        if self.p.get("auth", {}).get("method") == "password_string" and self.cmds.get("client_login") is not None:
            self._send("client_login", encode_value("string", self.config.password))
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        # Suscripción a cambios de variables, si está mapeada
        ids = [v["id"] for v in self.vars.values() if v.get("id") is not None]
        if ids and self.cmds.get("request_variables") is not None:
            t = self.p["variable_id_type"]
            self._send("request_variables", b"".join(encode_value(t, i) for i in ids))

    def disconnect(self) -> None:
        if self.sock:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def poll(self) -> None:
        if self._reader and not self._reader.is_alive():
            raise ConnectionError("Conexión perdida")
        if self.cmds.get("keep_alive") is not None:
            self._send("keep_alive")

    def _read_loop(self) -> None:
        try:
            while self.sock:
                head = self._recv_exact(self.codec.header_size)
                h = self.codec.unpack_header(head)
                payload = self._recv_exact(self.codec.payload_len(h))
                self.traffic.write("<<", head + payload, f"cmd={h.get('command')}")
                self._handle(h, payload)
        except (OSError, ConnectionError, struct.error):
            pass

    def _handle(self, h: dict, payload: bytes) -> None:
        """Respuestas/eventos con formato [var_id][valor]... se decodifican en bucle."""
        values: dict[Param, Any] = {}
        off, idt = 0, self.p["variable_id_type"]
        try:
            while off < len(payload):
                vid, off = decode_value(idt, payload, off)
                if vid not in self.var_by_id:
                    break
                param, spec = self.var_by_id[vid]
                val, off = decode_value(spec["type"], payload, off)
                if "enum" in spec:
                    val = {v: k for k, v in spec["enum"].items()}.get(val, val)
                values[param] = val
        except (struct.error, IndexError, UnicodeDecodeError):
            pass
        if values:
            self._emit(values=values)

    # ---------- órdenes ----------
    def set_param(self, param: Param, value: Any) -> None:
        self._send("set_variable", self._var_payload(param, value))
        if self.cmds.get("get_variable") is not None:
            self._send("get_variable", self._var_payload(param, with_value=False))

    def record(self, start: bool) -> None:
        self._send("rec_start" if start else "rec_stop")
