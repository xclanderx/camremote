"""Transporte del control web de las cámaras Sony (lo que usa su página rmt.html):
WebSocket en /linear con mensajes MessagePack [tipo, id, método, parámetros].

Python puro y sin dependencias (sirve igual en móvil).
"""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import struct
import time
from typing import Any

MAX_MESSAGE = 8_000_000
_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class SavonaError(Exception):
    """La cámara ha contestado con un error a una petición (la conexión sigue bien)."""

    def __init__(self, error: Any):
        super().__init__(str(error))
        self.error = error

    @property
    def code(self) -> int | None:
        e = self.error
        return e[0] if isinstance(e, (list, tuple)) and e and isinstance(e[0], int) else None


class HandshakeError(ConnectionError):
    def __init__(self, status: int, headers: dict[str, str]):
        super().__init__(f"La cámara no abre el canal de control (HTTP {status}).")
        self.status, self.headers = status, headers


# ------------------------------------------------------------------ MessagePack
def pack(obj: Any) -> bytes:
    if obj is None:
        return b"\xc0"
    if obj is True:
        return b"\xc3"
    if obj is False:
        return b"\xc2"
    if isinstance(obj, int):
        if 0 <= obj < 128 or -32 <= obj < 0:
            return struct.pack("b", obj)
        for code, fmt, lo, hi in ((0xcc, ">B", 0, 0xff), (0xcd, ">H", 0, 0xffff), (0xce, ">I", 0, 0xffffffff),
                                  (0xcf, ">Q", 0, 2**64 - 1), (0xd0, ">b", -128, 0), (0xd1, ">h", -32768, 0),
                                  (0xd2, ">i", -2**31, 0), (0xd3, ">q", -2**63, 0)):
            if lo <= obj <= hi:
                return bytes([code]) + struct.pack(fmt, obj)
        raise ValueError("entero demasiado grande")
    if isinstance(obj, float):
        return b"\xcb" + struct.pack(">d", obj)
    if isinstance(obj, str):
        raw = obj.encode("utf-8")
        n = len(raw)
        # sin str8 (0xd9): la librería de la cámara no lo genera
        head = bytes([0xa0 | n]) if n < 32 else (b"\xda" + struct.pack(">H", n) if n < 65536
                                                 else b"\xdb" + struct.pack(">I", n))
        return head + raw
    if isinstance(obj, (list, tuple)):
        return _head(len(obj), 0x90, 0xdc) + b"".join(pack(x) for x in obj)
    if isinstance(obj, dict):
        return _head(len(obj), 0x80, 0xde) + b"".join(pack(k) + pack(v) for k, v in obj.items())
    raise TypeError(f"no se puede codificar {type(obj).__name__}")


def _head(n: int, fix: int, code16: int) -> bytes:
    if n < 16:
        return bytes([fix | n])
    if n < 65536:
        return bytes([code16]) + struct.pack(">H", n)
    return bytes([code16 + 1]) + struct.pack(">I", n)


class Incomplete(Exception):
    pass


def unpack(data: bytes, pos: int = 0, depth: int = 0) -> tuple[Any, int]:
    """(objeto, posición siguiente). Lanza Incomplete si faltan bytes."""
    if depth > 64:
        raise ValueError("mensaje demasiado anidado")

    def take(n: int) -> bytes:
        nonlocal pos
        if pos + n > len(data):
            raise Incomplete
        pos += n
        return data[pos - n:pos]

    def number(fmt: str):
        return struct.unpack(fmt, take(struct.calcsize(fmt)))[0]

    def text(n: int) -> str:
        return take(n).decode("utf-8", "replace")

    def array(n: int):
        nonlocal pos
        out = []
        for _ in range(n):
            item, pos = unpack(data, pos, depth + 1)
            out.append(item)
        return out

    def mapping(n: int):
        nonlocal pos
        out = {}
        for _ in range(n):
            key, pos = unpack(data, pos, depth + 1)
            val, pos = unpack(data, pos, depth + 1)
            out[key if isinstance(key, (str, int)) else str(key)] = val
        return out

    c = take(1)[0]
    if c < 0x80:
        value = c
    elif c < 0x90:
        value = mapping(c & 0x0f)
    elif c < 0xa0:
        value = array(c & 0x0f)
    elif c < 0xc0:
        value = text(c & 0x1f)
    elif c >= 0xe0:
        value = c - 256
    elif c in (0xc0, 0xc2, 0xc3):
        value = {0xc0: None, 0xc2: False, 0xc3: True}[c]
    elif c in (0xc4, 0xc5, 0xc6):
        value = take(number({0xc4: ">B", 0xc5: ">H", 0xc6: ">I"}[c]))
    elif c in (0xca, 0xcb, 0xcc, 0xcd, 0xce, 0xcf, 0xd0, 0xd1, 0xd2, 0xd3):
        value = number({0xca: ">f", 0xcb: ">d", 0xcc: ">B", 0xcd: ">H", 0xce: ">I", 0xcf: ">Q",
                        0xd0: ">b", 0xd1: ">h", 0xd2: ">i", 0xd3: ">q"}[c])
    elif c in (0xd9, 0xda, 0xdb):
        value = text(number({0xd9: ">B", 0xda: ">H", 0xdb: ">I"}[c]))
    elif c in (0xdc, 0xdd):
        value = array(number(">H" if c == 0xdc else ">I"))
    elif c in (0xde, 0xdf):
        value = mapping(number(">H" if c == 0xde else ">I"))
    else:
        raise ValueError(f"MessagePack: tipo 0x{c:02x} no admitido")
    return value, pos


# ------------------------------------------------------------------ WebSocket
def frame(opcode: int, payload: bytes, mask: bool = True) -> bytes:
    n = len(payload)
    bit = 0x80 if mask else 0
    head = bytes([0x80 | opcode]) + (bytes([bit | n]) if n < 126 else
                                     bytes([bit | 126]) + struct.pack(">H", n) if n < 65536 else
                                     bytes([bit | 127]) + struct.pack(">Q", n))
    if not mask:
        return head + payload
    key = os.urandom(4)
    return head + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()


class WebSocket:
    def __init__(self, host: str, port: int, path: str, timeout: float, headers: dict[str, str] | None = None):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.buf = b""
        self._parts = b""
        try:
            self._handshake(host, port, path, timeout, headers or {})
        except BaseException:
            self.sock.close()
            raise

    def _handshake(self, host, port, path, timeout, headers):
        key = base64.b64encode(os.urandom(16)).decode()
        name = host if port == 80 else f"{host}:{port}"
        lines = [f"GET {path} HTTP/1.1", f"Host: {name}", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13", f"Origin: http://{name}"]
        lines += [f"{k}: {v}" for k, v in headers.items()]
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        deadline = time.monotonic() + timeout
        while b"\r\n\r\n" not in self.buf:
            if len(self.buf) > 65536:
                raise ConnectionError("Respuesta no válida al abrir el canal de control.")
            self._fill(deadline)
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        status_line, *rest = head.decode("latin-1").split("\r\n")
        got = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in rest)}
        parts = status_line.split()
        status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        if status != 101:
            raise HandshakeError(status, got)
        if got.get("sec-websocket-accept") != accept_key(key):
            raise ConnectionError("La cámara ha respondido mal al abrir el canal de control.")

    def _fill(self, deadline: float) -> None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("timed out")
        self.sock.settimeout(left)
        chunk = self.sock.recv(65536)
        if not chunk:
            raise ConnectionError("La cámara ha cerrado la conexión.")
        self.buf += chunk

    def send(self, payload: bytes, opcode: int = 2) -> None:
        self.sock.settimeout(5)
        self.sock.sendall(frame(opcode, payload))

    def receive(self, deadline: float) -> bytes:
        """Siguiente mensaje de datos completo (responde a los ping por el camino)."""
        while True:
            parsed = self._parse()
            if parsed is None:
                self._fill(deadline)
                continue
            fin, opcode, payload = parsed
            if opcode == 8:
                raise ConnectionError("La cámara ha cerrado el canal de control.")
            if opcode == 9:
                self.send(payload, 10)
            elif opcode in (0, 1, 2):
                self._parts += payload
                if len(self._parts) > MAX_MESSAGE:
                    raise ConnectionError("Mensaje de la cámara demasiado grande.")
                if fin:
                    message, self._parts = self._parts, b""
                    return message

    def _parse(self):
        b = self.buf
        if len(b) < 2:
            return None
        n, pos = b[1] & 0x7f, 2
        if n >= 126:
            size = 2 if n == 126 else 8
            if len(b) < pos + size:
                return None
            n, pos = int.from_bytes(b[pos:pos + size], "big"), pos + size
        if n > MAX_MESSAGE:
            raise ConnectionError("Mensaje de la cámara demasiado grande.")
        key = None
        if b[1] & 0x80:
            if len(b) < pos + 4:
                return None
            key, pos = b[pos:pos + 4], pos + 4
        if len(b) < pos + n:
            return None
        payload = b[pos:pos + n]
        if key:
            payload = bytes(x ^ key[i % 4] for i, x in enumerate(payload))
        self.buf = b[pos + n:]
        return bool(b[0] & 0x80), b[0] & 0x0f, payload

    def close(self) -> None:
        try:
            self.send(struct.pack(">H", 1000), 8)
        except OSError:
            pass
        self.sock.close()


# ------------------------------------------------------------------ peticiones
class Client:
    def __init__(self, ws: WebSocket):
        self.ws = ws
        self._id = 0
        self._stream = b""
        self.events: list[tuple[str, list]] = []  # avisos de procesos de la cámara (inicio, fin, error)

    def _read(self, deadline: float) -> list:
        """Lee un trozo y devuelve los mensajes completos; guarda los avisos de procesos."""
        self._stream += self.ws.receive(deadline)
        messages = []
        while self._stream:
            try:
                message, used = unpack(self._stream)
            except Incomplete:
                break
            except ValueError as e:
                raise ConnectionError(f"Mensaje no entendido de la cámara: {e}") from e
            self._stream = self._stream[used:]
            if (isinstance(message, list) and len(message) == 3 and message[0] == 2
                    and str(message[1]).startswith("Notify.Process.") and isinstance(message[2], list)):
                self.events = [*self.events[-19:], (message[1].rsplit(".", 1)[1], message[2])]
            messages.append(message)
        return messages

    def wait_process(self, number: int, timeout: float) -> tuple[str, list] | None:
        """Resultado («Completed», «ErrorOccurred», «Aborted») del proceso, o None si no llega."""
        deadline = time.monotonic() + timeout
        while True:
            for kind, params in self.events:
                if kind != "Started" and len(params) > 1 and params[1] == number:
                    return kind, params[2:]
            if time.monotonic() >= deadline:
                return None
            try:
                self._read(deadline)
            except TimeoutError:
                return None

    def request(self, method: str, params: list, timeout: float = 5.0) -> Any:
        self._id += 1
        self.ws.send(pack([0, self._id, method, params]))
        deadline = time.monotonic() + timeout
        while True:
            for message in self._read(deadline):
                # [1, id, error, resultado]; el estado no se toma de los avisos: se sondea
                if isinstance(message, list) and len(message) == 4 and message[:2] == [1, self._id]:
                    if message[2] is not None:
                        raise SavonaError(message[2])
                    return message[3]

    def close(self) -> None:
        self.ws.close()
