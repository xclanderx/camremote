"""REC / STOP simultáneo en varias cámaras.

Cada cámara se prepara en su propio hilo (leer el estado, abrir la conexión) sin mandar nada;
cuando todas están listas, la barrera las suelta a la vez y cada una envía solo la orden.
"""
from __future__ import annotations

import threading
import time

GATE_TIMEOUT = 2.5  # s: una cámara que no responde no puede retener a las demás


class SyncRun:
    """Una pulsación de REC ALL o STOP ALL."""

    def __init__(self, start: bool, names: dict[str, str], timeout: float = GATE_TIMEOUT):
        self.start = start
        self.names = names  # {id de cámara: rótulo}
        self.created = time.monotonic()
        self.results: dict[str, tuple[str | None, float | None]] = {}  # id -> (error, instante del envío)
        self._deadline = self.created + timeout
        self._arrived = 0
        self._cond = threading.Condition()

    def arrive(self) -> None:
        """Espera a que todas estén preparadas (o a que venza el plazo común)."""
        with self._cond:
            self._arrived += 1
            self._cond.notify_all()
            self._cond.wait_for(lambda: self._arrived >= len(self.names),
                                max(0.0, self._deadline - time.monotonic()))

    retries_stop = True  # STOP que no se confirma: segundo intento

    def prepare(self, driver):
        """Todo lo lento, sin ordenar nada; devuelve el disparo."""
        return driver.prepare_record(self.start)

    def fallback(self, driver, error: Exception):
        """Si la preparación falla, se intenta por el camino normal, a la vez que las demás."""
        return lambda: driver.record(self.start)

    def report(self, cid: str, error: str | None, sent: float | None) -> None:
        with self._cond:
            self.results[cid] = (error, sent)

    @property
    def done(self) -> bool:
        return len(self.results) >= len(self.names)

    def spread_ms(self) -> int:
        """Diferencia entre el primer y el último envío."""
        sent = [t for _, t in self.results.values() if t is not None]
        return round((max(sent) - min(sent)) * 1000) if sent else 0

    def failures(self) -> list[str]:
        out = []
        for cid, name in self.names.items():
            if cid not in self.results:
                out.append(f"{name}: sin respuesta")
            elif error := self.results[cid][0]:
                out.append(f"{name}: {error}")
        return out


class TimecodeRun(SyncRun):
    """Pone el mismo time code en varias cámaras: todas lo reciben en el mismo instante."""

    retries_stop = False
    LEAD = 1.5  # s de margen para que todas se preparen

    def __init__(self, names: dict[str, str], manual: tuple[int, int, int, int] | None = None,
                 drop_frame: bool = False):
        super().__init__(False, names, timeout=self.LEAD + 1.5)
        self.offsets: dict[str, float | None] = {}  # id -> segundos de diferencia con lo enviado
        wall = time.time()
        if manual:
            at = wall + self.LEAD
            self.value = manual
        else:  # hora de este equipo: al empezar un segundo, con el cuadro 00
            at = float(int(wall + self.LEAD) + 1)
            t = time.localtime(at)
            frames = 2 if drop_frame and t.tm_sec == 0 and t.tm_min % 10 else 0  # 00 y 01 no existen en drop frame
            self.value = (t.tm_hour, t.tm_min, t.tm_sec, frames)
        self.fire_at = time.monotonic() + (at - wall)

    def text(self) -> str:
        return "{:02d}:{:02d}:{:02d}:{:02d}".format(*self.value)

    def expected(self, instant: float) -> float:
        """Segundos del día que debería marcar una cámara en `instant` (reloj monotónico)."""
        h, m, s, _ = self.value
        return h * 3600 + m * 60 + s + (instant - self.fire_at)

    def arrive(self) -> None:
        super().arrive()
        time.sleep(max(0.0, self.fire_at - time.monotonic()))

    def prepare(self, driver):
        fire = driver.prepare_timecode(self.value)

        def send():
            fire()
            cid = driver.config.id
            return lambda: self.offsets.__setitem__(cid, driver.timecode_offset(self.expected))

        return send

    def fallback(self, driver, error: Exception):
        def fail():
            raise error

        return fail
