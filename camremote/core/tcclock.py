"""Reloj de time code de una cámara, para mostrar todas a la vez.

Cada lectura llega en un momento distinto: enseñar el último dato recibido haría ver segundos
diferentes aunque las cámaras marquen lo mismo. Aquí se acota la diferencia entre el time code de la
cámara y el reloj de este equipo, y se calcula lo que marca en cualquier instante. Solo se calcula
mientras el time code avanza como un reloj; si salta o se detiene, no se inventa nada.
"""
from __future__ import annotations

DAY = 86400
SLACK = 0.35  # s de desajuste que se achacan a la red o a la deriva; más es un salto
FROZEN = 1.15  # s con el mismo segundo: el time code no está corriendo


class TimecodeClock:
    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self._bounds: tuple[float, float] | None = None  # time code - reloj monotónico
        self._second: int | None = None
        self._since = 0.0
        self._running = False

    def observe(self, second: int, before: float, after: float) -> None:
        """`second` (segundos del día) leído de la cámara en algún momento entre `before` y `after`."""
        lo, hi = second - after, second + 1 - before
        running = self._running
        if second != self._second:
            running = self._second is not None
            self._since = after
        elif before - self._since > FROZEN:
            running = False
        if self._bounds:
            old_lo, old_hi = self._bounds
            turn = DAY * round((old_lo - lo) / DAY)  # paso por medianoche
            lo, hi = lo + turn, hi + turn
            low, high = max(lo, old_lo), min(hi, old_hi)
            if low < high:
                lo, hi = low, high
            elif low - high > SLACK:
                running = False  # han cambiado el time code
            elif lo >= old_hi:
                hi = min(hi, lo + 0.1)
            else:
                lo = max(lo, hi - 0.1)
        self._bounds, self._second, self._running = (lo, hi), second, running

    @property
    def offset(self) -> float | None:
        """Time code menos reloj monotónico; None mientras no se sepa."""
        bounds = self._bounds
        return (bounds[0] + bounds[1]) / 2 if bounds and self._running else None

    def seconds(self, instant: float) -> float | None:
        """Segundos del día que marca la cámara en `instant` (monotónico); None si no se sabe."""
        offset = self.offset
        return None if offset is None else (instant + offset) % DAY

    def text(self, instant: float) -> str | None:
        value = self.seconds(instant)
        return None if value is None else _format(value)


def _format(value: float) -> str:
    s = int(value)
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


def aligned_texts(clocks: dict, instant: float) -> dict:
    """Texto de cada reloj. Los que difieren menos de lo que la medida distingue se muestran iguales."""
    known = sorted(((c.offset % DAY, key) for key, c in clocks.items() if c.offset is not None),
                   key=lambda item: item[0])
    groups: list[list] = []
    for offset, key in known:
        if groups and offset - groups[-1][0][0] <= SLACK:
            groups[-1].append((offset, key))
        else:
            groups.append([(offset, key)])
    out = {}
    for group in groups:
        text = _format((instant + sum(o for o, _ in group) / len(group)) % DAY)
        out.update({key: text for _, key in group})
    return out
