"""Interfaz común de drivers y sesión por cámara (un hilo por cámara).

La UI nunca habla con la red: llama a CameraSession, que encola órdenes y las
ejecuta en su propio hilo. Los cambios de estado llegan por un callback.
"""
from __future__ import annotations

import itertools
import logging
import queue
import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .catalog import CameraConfig, CameraModel
from .params import Param
from .tcclock import TimecodeClock
from .sync import SyncRun

log = logging.getLogger("camremote")


def _friendly(e: Exception) -> str:
    msg = str(e)
    if isinstance(e, ConnectionRefusedError) or "refused" in msg or "10061" in msg:
        return "Conexión rechazada: la cámara responde pero no en ese puerto/protocolo."
    if "timed out" in msg or isinstance(e, TimeoutError):
        return "Sin respuesta de la cámara (tiempo agotado). Revisa IP, cable/Wi-Fi y que esté encendida."
    if "401" in msg:
        return "Usuario o contraseña incorrectos (HTTP 401)."
    return msg


class NotSupported(Exception):
    """El parámetro/comando no está mapeado (o no verificado) en el protocolo."""


class AuthError(Exception):
    """La cámara rechaza las credenciales: no se reintenta solo (podría bloquear el acceso)."""


@dataclass
class Setting:
    """Un ajuste cualquiera declarado por la cámara (pantalla «Todas las funciones»)."""
    name: str
    label: str
    group: str
    kind: str                      # bool | enum | int | float | str
    value: Any = None
    options: list = field(default_factory=list)  # [(etiqueta, valor)] si kind == enum
    min: float | None = None
    max: float | None = None
    sensitive: bool = False        # puede cortar la conexión: pedir confirmación

    def display(self) -> str:
        if self.value is None:
            return "—"
        if self.kind == "bool":
            return "Sí" if self.value else "No"
        if self.kind == "enum":
            return next((l for l, v in self.options if v == self.value), str(self.value))
        return f"{self.value:g}" if isinstance(self.value, float) else str(self.value)


class CommandRejected(Exception):
    """La cámara (o sus límites) no admiten la orden; la conexión sigue bien."""


@dataclass
class CameraState:
    connected: bool = False
    status: str = "Desconectada"
    error: str | None = None
    detail: str | None = None  # error técnico sin traducir (para el diagnóstico)
    values: dict[Param, Any] = field(default_factory=dict)
    unsupported: set[Param] = field(default_factory=set)
    options: dict[Param, list] = field(default_factory=dict)  # valores que declara la cámara
    revision: int = 0  # sube tras cada orden: las vistas de ajustes se redibujan
    notice: str | None = None  # resultado de la última acción


class CameraDriver:
    """Base de todos los drivers. Métodos bloqueantes: se llaman desde el hilo de sesión."""

    driver_id = "base"
    connected_status = "Conectada"

    def target(self) -> str:
        return self.config.host

    def __init__(self, config: CameraConfig, model: CameraModel, emit: Callable[..., None]):
        self.config = config
        self.model = model
        self._emit = emit  # emit(values={...}, status=..., connected=..., error=...)

    def connect(self) -> None: raise NotImplementedError
    def disconnect(self) -> None: pass
    def poll(self) -> None:
        """Se llama periódicamente; los drivers con eventos push pueden no hacer nada."""
    def set_param(self, param: Param, value: Any) -> None: raise NotImplementedError
    def record(self, start: bool) -> None: raise NotImplementedError

    def prepare_record(self, start: bool) -> Callable[[], Any]:
        """Para REC/STOP simultáneo: hace todo lo lento sin ordenar nada y devuelve el disparo.
        El disparo puede devolver a su vez la comprobación, que se ejecuta después."""
        return lambda: self.record(start)

    @property
    def tc_clock(self) -> TimecodeClock:
        """Los drivers que leen el time code por segundos lo alimentan; vacío en los demás."""
        if not hasattr(self, "_tc_clock"):
            self._tc_clock = TimecodeClock()
        return self._tc_clock

    def flag(self, name: str) -> bool:
        """Aviso de sí/no que declara la cámara; False si no existe."""
        return False

    def timecode_info(self) -> dict | None:
        """{mode, ready, fps, drop} si la app puede fijar el time code de esta cámara; si no, None."""
        return None

    def prepare_timecode(self, value: tuple[int, int, int, int]) -> Callable[[], Any]:
        raise NotSupported("esta cámara no admite ajustar el time code desde la app")

    def timecode_offset(self, expected: Callable[[float], float]) -> float | None:
        """Segundos entre lo que marca la cámara y `expected(instante)`; None si no se puede medir."""
        return None

    def interrupted(self) -> bool:
        """Hay un REC/STOP simultáneo esperando: dejar de aguardar confirmaciones."""
        return False

    def unsupported(self) -> set[Param]:
        return set()

    def settings(self) -> list[Setting]:
        """Todos los ajustes que declara la cámara."""
        return []

    def set_setting(self, name: str, value: Any) -> None: raise NotSupported(name)

    def info(self) -> list[tuple[str, list[tuple[str, str]]]]:
        """Datos de solo lectura para la pestaña INFO: [(sección, [(etiqueta, valor)])]."""
        return []

    def actions(self) -> dict[str, str]:
        """{identificador: rótulo} de las órdenes disponibles."""
        return {}

    def run_action(self, name: str) -> None: raise NotSupported(name)

    def live_view(self):
        """Imagen en directo: objeto con start(), stop(), frame, serial, error y key; None si no la hay."""
        return None

    def playback_actions(self) -> list[tuple[str, str]]:
        """[(identificador, rótulo)] de las órdenes de reproducción, si la cámara las ofrece."""
        return []

    def playback_status(self) -> dict | None:
        """Con la cámara en reproducción: {index, total, name, percent, playing}; si no, None."""
        return None


class CameraSession:
    POLL_INTERVAL = 1.0

    def __init__(self, driver: CameraDriver, on_change: Callable[["CameraSession"], None]):
        self.driver = driver
        self.state = CameraState()
        self._on_change = on_change
        self._q: queue.PriorityQueue = queue.PriorityQueue()  # REC/STOP simultáneo adelanta a lo demás
        self._seq = itertools.count()
        self._urgent = 0
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        driver._emit = self._apply
        driver.interrupted = lambda: self._urgent > 0

    @property
    def config(self) -> CameraConfig:
        return self.driver.config

    # ---- API para la UI (no bloquea) ----
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"cam-{self.config.id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._put(("__stop__",), 0)

    def set(self, param: Param, value: Any) -> None:
        self._put(("set", param, value))

    def record(self, start: bool) -> None:
        self._put(("rec", start))

    def set_setting(self, name: str, value: Any) -> None:
        self._put(("var", name, value))

    def action(self, name: str) -> None:
        self._put(("act", name))

    def record_sync(self, run: SyncRun) -> None:
        with self._lock:
            self._urgent += 1
        self._put(("sync", run), 0)

    def apply_changes(self, changes: list, report: Callable[[Any, str | None], None]) -> None:
        """Aplica en orden varios cambios (asistente de igualado) e informa de cada uno."""
        self._put(("batch", list(changes), report))

    # ---- interno ----
    def _put(self, cmd: tuple, priority: int = 1) -> None:
        self._q.put((priority, next(self._seq), cmd))

    def _taken(self) -> None:
        with self._lock:
            self._urgent -= 1

    def _drop_pending(self) -> None:
        """Sin conexión no se guarda nada: un REC ejecutado al reconectar sería peligroso."""
        while True:
            try:
                cmd = self._q.get_nowait()[2]
            except queue.Empty:
                return
            if cmd[0] == "sync":
                self._taken()
                cmd[1].report(self.config.id, "sin conexión; la orden no se ha enviado", None)
            elif cmd[0] == "batch":
                for change in cmd[1]:
                    cmd[2](change, "sin conexión; no se ha enviado")

    def _apply_batch(self, changes: list, report) -> None:
        for i, change in enumerate(changes):
            kind, name = change.key.split(":", 1)
            try:
                if kind == "p":
                    self.driver.set_param(Param(name), change.value)
                else:
                    self.driver.set_setting(name, change.value)
                report(change, None)
            except (NotSupported, CommandRejected) as e:
                report(change, str(e))
            except Exception as e:  # conexión perdida: los que quedan no se envían
                report(change, _friendly(e))
                for rest in changes[i + 1:]:
                    report(rest, "sin conexión; no se ha enviado")
                raise
        self._apply(revision=self.state.revision + 1)

    def _sync_record(self, run: SyncRun) -> None:
        start, sent = run.start, None
        error: str | None = "se perdió la conexión"
        try:
            try:
                fire = run.prepare(self.driver)
            except Exception as e:
                log.warning("[%s] preparación simultánea: %s", self.config.name, e)
                fire = run.fallback(self.driver, e)
            run.arrive()
            sent = time.monotonic()
            try:
                confirm = fire()
                if callable(confirm):
                    confirm()
            except (NotSupported, CommandRejected) as e:
                if start or not run.retries_stop:
                    raise
                log.warning("[%s] STOP sin confirmar, se repite: %s", self.config.name, e)
                self.driver.record(False)  # parar es lo que no puede fallar: segundo intento
            error = None
            self._apply(error=None, revision=self.state.revision + 1)
        except (NotSupported, CommandRejected) as e:
            error = str(e)
            self._apply(error=error)
        except Exception as e:
            error = _friendly(e)
            raise
        finally:
            run.report(self.config.id, error, sent)
    def _apply(self, values: dict | None = None, **kw) -> None:
        with self._lock:
            if values:
                self.state.values.update(values)
            for k, v in kw.items():
                setattr(self.state, k, v)
        self._on_change(self)

    def _run(self) -> None:
        backoff = 1.0
        last_error = None
        while not self._stop.is_set():
            try:
                self._apply(status="Conectando…", error=None)
                self.driver.connect()
                self._apply(connected=True, status=self.driver.connected_status, detail=None,
                            unsupported=self.driver.unsupported())
                log.info("[%s] %s en %s", self.config.name, self.driver.connected_status, self.driver.target())
                last_error = None
                backoff = 1.0
                self._loop()
            except Exception as e:  # red caída, auth, etc. -> reintento
                detail = f"{type(e).__name__} en {self.driver.target()}: {e}"
                if detail != last_error:  # no llenar el registro con cada reintento
                    log.warning("[%s] %s", self.config.name, detail, exc_info=not isinstance(e, (OSError, AuthError)))
                    last_error = detail
                self._drop_pending()
                self._apply(connected=False, status="Sin conexión", detail=detail,
                            error=f"{_friendly(e)} ({self.driver.target()})")
                if isinstance(e, AuthError):
                    self._apply(status="Acceso rechazado")
                    return
            finally:
                try:
                    self.driver.disconnect()
                except Exception:
                    pass
            if self._stop.wait(backoff):
                break
            backoff = min(backoff * 2, 10.0)
        self._apply(connected=False, status="Desconectada")

    def _loop(self) -> None:
        next_poll = 0.0
        while not self._stop.is_set():
            timeout = max(0.0, next_poll - time.monotonic())
            try:
                cmd = self._q.get(timeout=timeout)[2]
            except queue.Empty:
                self.driver.poll()
                # con un ritmo fijo todas las lecturas caerían en el mismo punto del segundo
                next_poll = time.monotonic() + self.POLL_INTERVAL * random.uniform(0.7, 1.1)
                continue
            if cmd[0] == "__stop__":
                return
            if cmd[0] == "sync":
                self._taken()
                self._sync_record(cmd[1])
                continue
            if cmd[0] == "batch":
                self._apply_batch(cmd[1], cmd[2])
                continue
            try:
                if cmd[0] == "set":
                    self.driver.set_param(cmd[1], cmd[2])
                elif cmd[0] == "rec":
                    self.driver.record(cmd[1])
                elif cmd[0] == "var":
                    self.driver.set_setting(cmd[1], cmd[2])
                elif cmd[0] == "act":
                    self.driver.run_action(cmd[1])
                self._apply(error=None, revision=self.state.revision + 1)
            except NotSupported as e:
                self._apply(error=f"No soportado: {e}")
            except CommandRejected as e:
                log.warning("[%s] %s", self.config.name, e)
                self._apply(error=str(e))
