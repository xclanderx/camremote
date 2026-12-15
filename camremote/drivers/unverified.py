"""Driver para marcas cuyo protocolo todavía no se ha verificado (RED, Canon, Pixboom).

No envía NINGUNA orden: solo comprueba que el equipo responde por TCP en alguno de
los puertos de prueba del modelo (`probe_ports` en el catálogo) y lo indica
como «Alcanzable (protocolo sin verificar)». Todos los parámetros quedan sin mapear,
así que la interfaz los muestra atenuados y no deja pulsar REC.
Cuando haya especificación o capturas reales, se crea un driver propio y se cambia
el campo `driver` de esos modelos en data/cameras.json.
"""
from __future__ import annotations

import socket

from ..core.driver import CameraDriver
from ..core.params import Param
from ..core.traffic import TrafficLog


class UnverifiedDriver(CameraDriver):
    driver_id = "unverified"
    TIMEOUT = 3.0
    connected_status = "Alcanzable (protocolo sin verificar)"

    def __init__(self, config, model, emit):
        super().__init__(config, model, emit)
        self.ports = list(model.options.get("probe_ports") or (80, 443))
        self.traffic = TrafficLog(config.name, "unverified")
        self.open_port: int | None = None

    def target(self) -> str:
        return f"{self.config.host}:{self.open_port or self.ports[0]}"

    def _probe(self) -> int | None:
        for port in self.ports:
            try:
                with socket.create_connection((self.config.host, port), self.TIMEOUT):
                    self.traffic.write("<<", f"puerto {port} abierto")
                    return port
            except OSError as e:
                self.traffic.write("!!", f"puerto {port}: {type(e).__name__}: {e}")
        return None

    def connect(self) -> None:
        self.open_port = self._probe()
        if self.open_port is None:
            raise TimeoutError(f"timed out: {self.config.host} no responde en los puertos {self.ports}")

    def poll(self) -> None:
        if self._probe() is None:
            raise TimeoutError(f"timed out: {self.config.host} dejó de responder")

    def unsupported(self) -> set[Param]:
        return set(Param)

    def set_param(self, param, value) -> None:
        from ..core.driver import NotSupported
        raise NotSupported(f"{self.model.name}: protocolo sin verificar")

    def record(self, start: bool) -> None:
        from ..core.driver import NotSupported
        raise NotSupported(f"{self.model.name}: protocolo sin verificar")
