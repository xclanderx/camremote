"""Cliente WebSocket mínimo (RFC 6455) en Python puro: sin dependencias, funciona igual en todas las plataformas.

Solo lo necesario para hablar con cámaras: texto, ping/pong y cierre. Sin extensiones ni fragmentación saliente.
"""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import struct

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class WebSocketError(OSError):
    pass


class WebSocket:
    def __init__(self, host: str, port: int, path: str, *, timeout: float = 5.0,
                 source_ip: str | None = None, headers: dict[str, str] | None = None):
        self.sock = socket.create_connection((host, port), timeout=timeout,
                                             source_address=(source_ip, 0) if source_ip else None)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        extra = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
        request = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n{extra}\r\n")
        self.sock.sendall(request.encode())
        head = self._read_until(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0].decode("latin-1")
        if " 101 " not in status:
            self.sock.close()
            raise WebSocketError(f"El servidor no aceptó el WebSocket: {status}")
        expected = base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()
        if f"sec-websocket-accept: {expected}".lower() not in head.decode("latin-1").lower():
            self.sock.close()
            raise WebSocketError("Respuesta de WebSocket no válida (clave de aceptación incorrecta).")
        self.closed = False

    def _read_until(self, marker: bytes) -> bytes:
        data = b""
        while marker not in data:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WebSocketError("Conexión cerrada durante el saludo.")
            data += chunk
            if len(data) > 65536:
                raise WebSocketError("Cabecera de WebSocket demasiado grande.")
        return data.split(marker, 1)[0]

    def _recv_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise WebSocketError("Conexión cerrada por la cámara.")
            buf += chunk
        return buf

    def send(self, text: str, opcode: int = 0x1) -> None:
        payload = text.encode() if isinstance(text, str) else text
        header = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack("!H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack("!Q", n)
        mask = os.urandom(4)
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + body)

    def recv(self, timeout: float | None = None) -> str | None:
        """Siguiente mensaje de texto, o None si no llegó nada en `timeout`. Atiende ping y cierre."""
        if timeout is not None:
            self.sock.settimeout(timeout)
        message = b""
        while True:
            try:
                first = self._recv_exact(2)
            except socket.timeout:
                return None
            fin, opcode = first[0] & 0x80, first[0] & 0x0F
            n = first[1] & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._recv_exact(8))[0]
            if first[1] & 0x80:  # el servidor no enmascara, pero por si acaso
                mask = self._recv_exact(4)
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(self._recv_exact(n)))
            else:
                data = self._recv_exact(n)
            if opcode == 0x9:  # ping -> pong
                self.send(data, 0xA)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x8:
                self.closed = True
                raise WebSocketError("La cámara cerró el WebSocket.")
            message += data
            if fin:
                return message.decode("utf-8", "replace")

    def close(self) -> None:
        if not self.closed:
            try:
                self.send(b"", 0x8)
            except OSError:
                pass
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass
