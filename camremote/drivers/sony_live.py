"""Imagen en directo de las cámaras Sony: un chorro HTTP de bloques «cabecera + JPEG». Python puro.

Cada bloque empieza con dos enteros de 32 bits (dónde está el JPEG y cuánto ocupa); lo que haya
en medio son datos de enfoque que aquí no se usan.
"""
from __future__ import annotations

import http.client
import struct
from urllib.parse import urlsplit

from .mjpeg import MjpegView


class SonyLiveView(MjpegView):
    def __init__(self, url: str, source_ip: str | None = None):
        parts = urlsplit(url)
        super().__init__(parts.hostname or "", parts.port or 80,
                         parts.path + (f"?{parts.query}" if parts.query else ""), source_ip)

    def _read(self) -> None:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout,
                                          source_address=(self.source_ip, 0) if self.source_ip else None)
        try:
            conn.connect()
            self._sock = conn.sock
            conn.request("GET", self.path)
            reply = conn.getresponse()
            if reply.status != 200:
                raise ValueError(f"La cámara no da imagen ahora (HTTP {reply.status}).")
            while not self._stop.is_set():
                head = reply.read(8)
                if len(head) < 8:
                    return
                offset, size = struct.unpack("<II", head)
                if not (8 <= offset <= self.LIMIT and 0 < size <= self.LIMIT):
                    raise ValueError("Fotograma con un tamaño no válido.")
                block = reply.read(offset - 8 + size)
                if len(block) < offset - 8 + size:
                    return
                jpeg = block[offset - 8:]
                end = jpeg.rfind(b"\xff\xd9")  # el resto es relleno
                if jpeg.startswith(b"\xff\xd8") and end > 0:
                    self.frame, self.error = jpeg[:end + 2], ""
                    self.serial += 1
        finally:
            self._sock = None
            conn.close()
