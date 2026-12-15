"""Transporte PTP-IP (CIPA DC-005 / ISO 15740): saludo, operaciones y datos. Python puro."""
from __future__ import annotations

import socket
import struct

PORT = 15740
_INIT_COMMAND, _INIT_COMMAND_ACK, _INIT_EVENT, _INIT_EVENT_ACK, _INIT_FAIL = 1, 2, 3, 4, 5
_REQUEST, _RESPONSE, _START_DATA, _DATA, _END_DATA, _PING, _PONG = 6, 7, 9, 10, 12, 13, 14
OK = 0x2001
OPEN_SESSION, CLOSE_SESSION, GET_DEVICE_INFO = 0x1002, 0x1003, 0x1001


class PtpError(Exception):
    pass


class PairingNeeded(PtpError):
    """La cámara no conoce este equipo: hay que emparejarlo desde su menú."""


class PtpIp:
    LIMIT = 8_000_000  # ningún paquete ni bloque de datos de control pasa de esto

    def __init__(self, host: str, guid: bytes, name: str = "CamRemote", port: int = PORT, timeout: float = 8.0):
        self.host, self.guid, self.name, self.port, self.timeout = host, guid, name, port, timeout
        self.cmd: socket.socket | None = None
        self.event: socket.socket | None = None
        self.camera_name = ""
        self._tid = 0

    def open(self) -> None:
        self.close()
        self.cmd = socket.create_connection((self.host, self.port), self.timeout)
        hello = self.guid + (self.name + "\0").encode("utf-16-le") + struct.pack("<I", 0x00010000)
        self._send(self.cmd, _INIT_COMMAND, hello)
        kind, body = self._recv(self.cmd)
        if kind == _INIT_FAIL:
            raise PairingNeeded("La cámara no reconoce este equipo.")
        if kind != _INIT_COMMAND_ACK:
            raise PtpError(f"Respuesta inesperada al saludo ({kind}).")
        number = body[:4]
        self.camera_name = body[20:-4].decode("utf-16-le", "replace").strip("\0")
        self.event = socket.create_connection((self.host, self.port), self.timeout)
        self._send(self.event, _INIT_EVENT, number)
        if self._recv(self.event)[0] != _INIT_EVENT_ACK:
            raise PtpError("La cámara no abre el canal de eventos.")
        self._tid = 0
        self.request(OPEN_SESSION, 1, tid=0)

    def close(self) -> None:
        for sock in (self.cmd, self.event):
            if sock:
                try:
                    sock.close()
                except OSError:
                    pass
        self.cmd = self.event = None

    def drain_events(self) -> None:
        """Vacía el canal de eventos y contesta a las comprobaciones de la cámara."""
        if not self.event:
            return
        self.event.setblocking(False)
        try:
            while head := self.event.recv(4096, socket.MSG_PEEK):
                if len(head) < 8 or len(head) < struct.unpack_from("<I", head)[0]:
                    return
                self.event.setblocking(True)
                kind, _ = self._recv(self.event)
                if kind == _PING:
                    self._send(self.event, _PONG, b"")
                self.event.setblocking(False)
            raise ConnectionError("La cámara cerró la conexión.")
        except BlockingIOError:
            pass
        finally:
            self.event.settimeout(self.timeout)

    def request(self, opcode: int, *params: int, data_out: bytes | None = None, tid: int | None = None) -> bytes:
        """Ejecuta una operación; devuelve los datos recibidos. Lanza PtpError si la cámara la rechaza."""
        if not self.cmd:
            raise ConnectionError("Sin conexión PTP-IP.")
        if tid is None:
            self._tid += 1
            tid = self._tid
        phase = 2 if data_out is not None else 1
        self._send(self.cmd, _REQUEST, struct.pack("<IHI", phase, opcode, tid) + struct.pack(f"<{len(params)}I", *params))
        if data_out is not None:
            self._send(self.cmd, _START_DATA, struct.pack("<IQ", tid, len(data_out)))
            self._send(self.cmd, _END_DATA, struct.pack("<I", tid) + data_out)
        data = bytearray()
        while True:
            kind, body = self._recv(self.cmd)
            if kind in (_DATA, _END_DATA):
                data += body[4:]
                if len(data) > self.LIMIT:
                    raise PtpError("La cámara envía demasiados datos.")
            elif kind == _RESPONSE:
                code = struct.unpack_from("<H", body)[0]
                if code != OK:
                    raise PtpError(f"La cámara rechaza la operación {opcode:04x} (código {code:04x}).")
                return bytes(data)
            elif kind != _START_DATA:
                raise PtpError(f"Paquete inesperado ({kind}).")

    def _send(self, sock: socket.socket, kind: int, payload: bytes) -> None:
        sock.sendall(struct.pack("<II", 8 + len(payload), kind) + payload)

    def _recv(self, sock: socket.socket) -> tuple[int, bytes]:
        def exact(n: int) -> bytes:
            out = bytearray()
            while len(out) < n:
                chunk = sock.recv(n - len(out))
                if not chunk:
                    raise ConnectionError("La cámara cerró la conexión.")
                out += chunk
            return bytes(out)

        length, kind = struct.unpack("<II", exact(8))
        if not 8 <= length <= self.LIMIT:
            raise PtpError("Paquete con un tamaño no válido.")
        return kind, exact(length - 8)
