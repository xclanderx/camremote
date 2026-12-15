"""Registro de drivers. Para añadir una marca/protocolo: crear el driver y
registrarlo aquí; el catálogo (data/cameras.json) referencia su id."""
from __future__ import annotations

from ..core.catalog import CameraConfig, CameraModel
from ..core.driver import CameraDriver
from .arri_cap import ArriCapDriver
from .arri_web import ArriWebDriver
from .pixboom_web import PixboomWebDriver
from .simulator import SimulatorDriver
from .sony_http import SonyHttpDriver
from .sony_ptp import SonyPtpDriver
from .sony_web import SonyWebDriver
from .unverified import UnverifiedDriver

DRIVERS: dict[str, type[CameraDriver]] = {
    d.driver_id: d for d in (ArriWebDriver, SonyWebDriver, ArriCapDriver, SonyHttpDriver, PixboomWebDriver,
                             SonyPtpDriver,
                             UnverifiedDriver, SimulatorDriver)
}


def create_driver(config: CameraConfig, model: CameraModel) -> CameraDriver:
    cls = SimulatorDriver if config.simulate else DRIVERS[model.driver]
    return cls(config, model, emit=lambda **kw: None)
