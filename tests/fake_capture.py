"""``VideoCapture`` simulado para probar la detección de controles."""

from __future__ import annotations

from collections.abc import Callable


class FakeCapture:
    """Simula un driver.

    - ``values``: valor actual de cada propiedad (``get``).
    - ``supported``: propiedades que aceptan cambios; las demás ignoran
      ``set`` aunque devuelvan ``True`` (como hacen muchos drivers reales).
    - ``ranges``: rango que el driver aplica al valor recibido.
    - ``blocked_by``: propiedad manual -> (propiedad auto, valor que bloquea).
    - ``transform``: cómo convierte el driver el valor escrito en el leído.
    - ``reject_out_of_range``: si es ``True``, un valor fuera de ``ranges`` se
      rechaza (``set`` devuelve ``False`` y no cambia nada) en vez de recortarse.
    """

    def __init__(
        self,
        values: dict[int, float],
        supported: set[int],
        ranges: dict[int, tuple[float, float]] | None = None,
        blocked_by: dict[int, tuple[int, float]] | None = None,
        transform: dict[int, Callable[[float], float]] | None = None,
        opened: bool = True,
        reject_out_of_range: bool = False,
    ) -> None:
        self.values = dict(values)
        self.supported = supported
        self.ranges = ranges or {}
        self.blocked_by = blocked_by or {}
        self.transform = transform or {}
        self.opened = opened
        self.reject_out_of_range = reject_out_of_range
        self.released = False
        self.set_calls: list[tuple[int, float]] = []

    def get(self, prop_id: int) -> float:
        return self.values.get(prop_id, -1.0)

    def set(self, prop_id: int, value: float) -> bool:
        self.set_calls.append((prop_id, value))
        if prop_id not in self.supported:
            return True  # el driver "miente": dice que sí pero no cambia nada
        blocker = self.blocked_by.get(prop_id)
        if blocker is not None and self.values.get(blocker[0]) == blocker[1]:
            return True
        if prop_id in self.ranges:
            low, high = self.ranges[prop_id]
            if self.reject_out_of_range and not low <= value <= high:
                return False
            value = max(low, min(high, value))
        if prop_id in self.transform:
            value = self.transform[prop_id](value)
        self.values[prop_id] = value
        return True

    def isOpened(self) -> bool:  # noqa: N802 - nombre de la API de OpenCV
        return self.opened

    def release(self) -> None:
        self.released = True
