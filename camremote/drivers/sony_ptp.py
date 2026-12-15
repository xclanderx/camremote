"""Driver Sony Cinema Line (FX3) por PTP-IP. Python puro; los códigos salen de `protocols/sony_ptp.json`.

La cámara tiene que estar emparejada: en su menú de control remoto, «Emparejamiento», y aceptar
a «CamRemote» la primera vez.
"""
from __future__ import annotations

import os
import struct
import time
from typing import Any

from ..core.driver import CameraDriver, CommandRejected, NotSupported
from ..core.params import Param
from ..core.traffic import TrafficLog
from .protocols import load_protocol
from .ptpip import PairingNeeded, PtpError, PtpIp
from .sony_dpd import Prop, parse
from .sony_live import SonyLiveView

_PACK = {1: "b", 2: "B", 3: "h", 4: "H", 5: "i", 6: "I", 7: "q", 8: "Q"}
PAIRING_HELP = ("La cámara no reconoce este equipo. En la FX3: menú de red > control remoto > Emparejamiento, "
                "deja esa pantalla abierta y acepta a «CamRemote».")


def _tidy(x: float) -> float | int:
    return int(x) if float(x).is_integer() else x


class SonyPtpDriver(CameraDriver):
    driver_id = "sony_ptp"
    TIMEOUT = 8.0

    def __init__(self, config, model, emit, protocol: dict | None = None):
        super().__init__(config, model, emit)
        self.p = protocol or load_protocol("sony_ptp")
        self.traffic = TrafficLog(config.name, "sony_ptp")
        self.ptp: PtpIp | None = None
        self.props: dict[int, Prop] = {}

    # ------------------------------------------------------------ conexión
    def connect(self) -> None:
        self.disconnect()
        self.traffic.write("--", f"conectar {self.config.host}:{self.p['port']}")
        ptp = PtpIp(self.config.host, bytes.fromhex(self.p["guid"]), self.p["device_name"], self.p["port"],
                    self.TIMEOUT)
        try:
            ptp.open()
            c = self.p["connect"]
            ptp.request(c["op"], 1, 0, 0)
            ptp.request(c["op"], 2, 0, 0)
            ptp.request(c["info_op"], *c["info_params"])
            ptp.request(c["op"], 3, 0, 0)
            self.ptp = ptp
            self._refresh()
        except PairingNeeded:
            ptp.close()
            raise ConnectionError(PAIRING_HELP) from None
        except (PtpError, struct.error) as e:
            ptp.close()
            self.ptp = None
            raise ConnectionError(str(e)) from e
        if not self.props:
            self.disconnect()
            raise ConnectionError("La cámara no envía sus ajustes.")

    def disconnect(self) -> None:
        if self.ptp:
            self.ptp.close()
        self.ptp, self.props = None, {}

    def poll(self) -> None:
        if not self.ptp:
            raise ConnectionError("Sin conexión con la cámara.")
        try:
            self.ptp.drain_events()
            self._refresh()
        except (PtpError, struct.error) as e:
            raise ConnectionError(f"Se perdió la conexión con la cámara: {e}") from e

    # ------------------------------------------------------------ lectura
    def _prop(self, name: str) -> Prop | None:
        return self.props.get(self.p["props"][name])

    def _current(self, name: str, default: Any = None) -> Any:
        prop = self._prop(name)
        return default if prop is None else prop.current

    def _refresh(self) -> None:
        assert self.ptp
        self.props = parse(self.ptp.request(self.p["ops"]["read_all"]))
        self._publish()

    def _recording(self) -> bool:
        return self._current("recording") == self.p["record"]["recording"]

    def _ei_name(self) -> str:
        """En Cine EI manda el EI; en ISO flexible, el ISO."""
        ei = self._prop("ei")
        return "ei" if ei and ei.state == 1 else "iso"

    def _choices(self, name: str) -> list:
        prop = self._prop(name)
        values = (prop.values or []) if prop else []
        if name == "shutter_angle":
            return sorted(_tidy(v / self.p["values"]["angle_scale"]) for v in values)
        return sorted(v for v in values if v < 1_000_000)  # por encima van «auto» y los modos especiales

    def unsupported(self) -> set[Param]:
        return {Param.TINT, Param.ND, Param.TIMECODE, Param.CLIP, Param.BATTERY, Param.TEMP}

    def _frame_rate(self) -> int | None:
        """Solo las frecuencias comprobadas: dos propiedades llevan este código y tienen que coincidir."""
        code = self._current("frame_rate")
        if code != self._current("frame_rate_copy"):
            return None
        return self.p["values"]["frame_rates"].get(str(code))

    def _minutes_left(self) -> int | None:
        """Tiempo de la primera ranura con tarjeta y espacio; None sin tarjeta."""
        ok = self.p["values"]["slot_ok"]
        seconds = [self._current(f"slot{n}_seconds", 0) for n in (1, 2) if self._current(f"slot{n}_status") == ok]
        return next((s for s in seconds if s), 0) // 60 if seconds else None

    def _publish(self) -> None:
        values: dict[Param, Any] = {Param.REC: self._recording(), Param.FPS: self._frame_rate(),
                                    Param.MEDIA: self._minutes_left()}
        options: dict[Param, list] = {}
        name = self._ei_name()
        ei = self._current(name)
        values[Param.EI] = "Auto" if ei == self.p["values"]["iso_auto"] else ei
        options[Param.EI] = self._choices(name)

        angle, speed = self._prop("shutter_angle"), self._current("shutter_speed", 0)
        if angle and angle.state == 1:
            values[Param.SHUTTER] = _tidy(angle.current / self.p["values"]["angle_scale"])
            options[Param.SHUTTER] = self._choices("shutter_angle")
        elif speed not in (0, 0xFFFFFFFF) and speed & 0xFFFF:
            values[Param.SHUTTER] = f"{speed >> 16}/{speed & 0xFFFF}"  # modo velocidad: solo lectura
        else:
            values[Param.SHUTTER] = None

        kelvin = self._prop("kelvin")
        manual = self._current("wb_mode") == self.p["values"]["wb_mode_kelvin"]
        values[Param.WB] = kelvin.current if kelvin and manual else None
        if kelvin and kelvin.range:
            options[Param.WB] = [kelvin.range[0], kelvin.range[1]]
        self._emit(values=values, options=options)

    def info(self) -> list[tuple[str, list[tuple[str, str]]]]:
        if not self.ptp:
            return []
        rows = [("Modelo", self.ptp.camera_name)]
        if software := self._current("software"):
            rows.append(("Versión", str(software)))
        battery = self._current("battery_percent")
        if battery is not None and 0 <= battery <= 100:
            rows.append(("Batería", f"{battery} %"))
        return [("Cámara", rows)]

    def live_view(self) -> SonyLiveView | None:
        url = self._current("live_url")
        return SonyLiveView(url, os.environ.get("CAMREMOTE_SOURCE_IP") or None) if url else None

    # ------------------------------------------------------------ órdenes
    def _wait_for(self, check) -> bool:
        deadline = time.monotonic() + self.p["timing"]["confirm_seconds"]
        while True:
            self._refresh()
            if check():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.15)

    def _write(self, name: str, value: int, what: str) -> None:
        prop = self._prop(name)
        if not self.ptp or not prop or not prop.settable:
            raise CommandRejected(f"{what}: la cámara no permite cambiarlo ahora.")
        data = struct.pack("<" + _PACK[prop.kind], value)
        self.traffic.write(">>", f"{prop.code:04x} = {value}")
        try:
            self.ptp.request(self.p["ops"]["set_value"], prop.code, data_out=data)
            if not self._wait_for(lambda: self._current(name) == value):
                raise CommandRejected(f"La cámara no ha aplicado {what}.")
        except PtpError as e:
            raise CommandRejected(f"{what}: {e}") from None

    def set_param(self, param: Param, value: Any) -> None:
        if param == Param.FPS:
            raise NotSupported("fps: en esta cámara la app solo lo lee; cámbialo en la propia cámara")
        if param not in (Param.EI, Param.SHUTTER, Param.WB):
            raise NotSupported(f"{param.value}: no está disponible para esta cámara")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise CommandRejected(f"{param.value}: valor no numérico ({value}).") from None
        what = f"{param.value}={value}"
        if param == Param.WB:
            return self._set_kelvin(number, what)
        name = self._ei_name() if param == Param.EI else "shutter_angle"
        pick = next((v for v in self._choices(name) if abs(v - number) < 0.01), None)
        if pick is None:
            raise CommandRejected(f"{what} no está disponible ahora en la cámara.")
        scale = self.p["values"]["angle_scale"] if name == "shutter_angle" else 1
        self._write(name, round(pick * scale), what)

    def _set_kelvin(self, number: float, what: str) -> None:
        kelvin = self._prop("kelvin")
        if not kelvin or not kelvin.range:
            raise CommandRejected(f"{what}: la cámara no permite cambiarlo ahora.")
        low, high, step = kelvin.range
        if not low <= number <= high:
            raise CommandRejected(f"{what} fuera del rango de la cámara ({low}–{high}).")
        value = low + round((number - low) / step) * step
        mode = self.p["values"]["wb_mode_kelvin"]
        if self._current("wb_mode") != mode:  # primero el modo «temperatura de color»
            self._write("wb_mode", mode, what)
        self._write("kelvin", value, what)

    def record(self, start: bool) -> None:
        if confirm := self.prepare_record(start)():
            confirm()

    def prepare_record(self, start: bool):
        if not self.ptp:
            raise CommandRejected("Sin conexión con la cámara.")
        self._refresh()
        if self._recording() is start:
            return lambda: None
        rec = self.p["record"]

        def fire():
            what = "REC" if start else "STOP"
            self.traffic.write(">>", what)
            try:
                self.ptp.request(self.p["ops"]["button"], rec["button"],
                                 data_out=struct.pack("<H", rec["start" if start else "stop"]))
            except PtpError as e:
                raise CommandRejected(f"{what}: {e}") from None
            return lambda: self._confirm_record(start)

        return fire

    def _confirm_record(self, start: bool) -> None:
        if not self._wait_for(lambda: self._recording() is start):
            raise CommandRejected("La cámara no ha empezado a grabar. Comprueba que tenga tarjeta."
                                  if start else "La cámara no ha parado la grabación.")
