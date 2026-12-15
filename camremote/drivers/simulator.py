"""Cámara simulada: permite usar y probar toda la app sin cámara real."""
from __future__ import annotations

import random
import time
from typing import Any

from ..core.driver import CameraDriver
from ..core.params import Param


class SimulatorDriver(CameraDriver):
    driver_id = "simulator"

    def __init__(self, config, model, emit):
        super().__init__(config, model, emit)
        o = model.options

        def pick(key: str, preferred: Any) -> Any:
            values = o.get(key)  # no todos los modelos tienen su lista de valores
            if not values:
                return None
            return preferred if preferred in values else values[0]

        self.v: dict[Param, Any] = {
            Param.FPS: pick("fps", 24),
            Param.SHUTTER: pick("shutter", 180),
            Param.EI: 800,
            Param.WB: 5600,
            Param.TINT: 0,
            Param.ND: o["nd"][0] if o.get("nd") else None,
            Param.REC: False,
            Param.CLIP: "A001C001",
            Param.MEDIA: 214,
            Param.BATTERY: round(random.uniform(14.2, 16.4), 1),
            Param.TEMP: 38.0,
        }
        self._clip = 1
        self._rec_since = 0.0
        self._tc_base = time.time()

    def connect(self) -> None:
        time.sleep(0.3)
        self._emit(values=dict(self.v))

    def poll(self) -> None:
        fps = float(self.v[Param.FPS] or 24)
        secs = time.time() - self._tc_base
        frames = int((secs % 1) * round(fps))
        t = time.localtime(self._tc_base + secs)
        self.v[Param.TIMECODE] = f"{t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d}:{frames:02d}"
        self.v[Param.TEMP] = round(38 + random.uniform(-0.4, 0.6) + (4 if self.v[Param.REC] else 0), 1)
        self.v[Param.BATTERY] = round(max(11.0, self.v[Param.BATTERY] - 0.002), 2)
        if self.v[Param.REC] and time.time() - self._rec_since > 60:
            self.v[Param.MEDIA] = max(0, self.v[Param.MEDIA] - 1)
            self._rec_since = time.time()
        self._emit(values=dict(self.v))

    def set_param(self, param: Param, value: Any) -> None:
        time.sleep(0.05)
        self.v[param] = value
        self._emit(values={param: value})

    def record(self, start: bool) -> None:
        if start and not self.v[Param.REC]:
            self._rec_since = time.time()
        if not start and self.v[Param.REC]:
            self._clip += 1
            self.v[Param.CLIP] = f"A001C{self._clip:03d}"
        self.v[Param.REC] = start
        self._emit(values={Param.REC: start, Param.CLIP: self.v[Param.CLIP]})
