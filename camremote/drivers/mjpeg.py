"""Lector de imagen en directo MJPEG (multipart por HTTP). Guarda solo el último fotograma. Python puro."""
from __future__ import annotations

import http.client
import socket
import threading
import time


class MjpegView:
    RETRY_SECONDS = 1.5
    LIMIT = 4_000_000  # un fotograma no puede pasar de esto

    def __init__(self, host: str, port: int, path: str, source_ip: str | None = None, timeout: float = 6.0,
                 counter: str = ""):
        # `counter`: parámetro que algunas cámaras exigen que crezca en cada petición (la Spark: `reload`)
        self.counter, self._last = counter, 0
        self.host, self.port, self.path = host, port, path
        self.source_ip, self.timeout = source_ip, timeout
        self.frame: bytes | None = None  # último JPEG recibido
        self.serial = 0                  # sube con cada fotograma
        self.error = ""
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    @property
    def key(self) -> tuple:
        return (self.host, self.port, self.path, self.source_ip)

    def start(self) -> None:
        if not self._thread:
            self._thread = threading.Thread(target=self._run, name="live-view", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if sock := self._sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)  # desbloquea la lectura
            except OSError:
                pass

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._read()
                self.error = "La cámara ha cortado la imagen."
            except (OSError, ValueError, http.client.HTTPException) as e:
                self.error = str(e)
            self._stop.wait(self.RETRY_SECONDS)

    def _next_path(self) -> str:
        if not self.counter:
            return self.path
        self._last = max(int(time.time() * 1000), self._last + 1)  # el reloj: crece también entre sesiones
        return f"{self.path}{'&' if '?' in self.path else '?'}{self.counter}={self._last}"

    def _read(self) -> None:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout,
                                          source_address=(self.source_ip, 0) if self.source_ip else None)
        try:
            conn.connect()
            self._sock = conn.sock
            conn.request("GET", self._next_path())
            reply = conn.getresponse()
            if reply.status != 200:
                raise ValueError(f"La cámara no da imagen ahora (HTTP {reply.status}).")
            while not self._stop.is_set():
                length = None
                while True:  # cabeceras de cada parte, hasta la línea vacía que sigue a Content-Length
                    line = reply.readline(1000)
                    if not line:
                        return
                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":", 1)[1])
                    elif line == b"\r\n" and length is not None:
                        break
                if not 0 < length <= self.LIMIT:
                    raise ValueError("Fotograma con un tamaño no válido.")
                data = reply.read(length)
                if len(data) < length:
                    return
                self.frame, self.error = data, ""
                self.serial += 1
        finally:
            self._sock = None
            conn.close()
