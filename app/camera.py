"""Captura de video y control de la cámara.

Toda llamada a ``cv2.VideoCapture`` se hace dentro de ``CameraWorker`` (un
``QThread``); la UI solo le envía órdenes por una cola y recibe frames y
valores por señales, así el hilo de la interfaz nunca se bloquea.

La parte "pura" (límites de rango, detección de controles, lectura de
``v4l2-ctl``) no depende de Qt para poder probarla con un ``VideoCapture``
simulado.
"""

from __future__ import annotations

import math
import platform
import queue
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import cv2
import numpy as np
from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QImage

from app.config import CameraSettings

ControlValue = float | bool


class CaptureLike(Protocol):
    """Subconjunto de ``cv2.VideoCapture`` que usa la detección de controles."""

    def get(self, prop_id: int) -> float: ...

    def set(self, prop_id: int, value: float) -> bool: ...


class OpenableCapture(CaptureLike, Protocol):
    """Subconjunto de ``cv2.VideoCapture`` que usa la búsqueda de cámaras."""

    def isOpened(self) -> bool: ...  # noqa: N802 - nombre de la API de OpenCV

    def release(self) -> None: ...


# --------------------------------------------------------------------------
# Backends
# --------------------------------------------------------------------------


def available_backends(system: str | None = None) -> list[tuple[str, int]]:
    """Backends de captura recomendados para el sistema operativo."""
    system = system or platform.system()
    if system == "Windows":
        return [("DirectShow", cv2.CAP_DSHOW), ("Media Foundation", cv2.CAP_MSMF)]
    if system == "Linux":
        return [("V4L2", cv2.CAP_V4L2)]
    if system == "Darwin":
        return [("AVFoundation", cv2.CAP_AVFOUNDATION)]
    return [("Automático", cv2.CAP_ANY)]


def list_cameras(
    backend: int,
    max_index: int = 10,
    factory: Callable[[int, int], OpenableCapture] | None = None,
) -> list[int]:
    """Prueba los índices ``0..max_index-1`` y devuelve los que abren."""
    factory = factory or cv2.VideoCapture
    found: list[int] = []
    for index in range(max_index):
        cap: OpenableCapture | None = None
        try:
            cap = factory(index, backend)
            if cap.isOpened():
                found.append(index)
        except cv2.error:
            pass
        finally:
            if cap is not None:
                cap.release()
    return found


# --------------------------------------------------------------------------
# Especificación de controles
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ControlSpec:
    """Control de cámara que la app intenta detectar."""

    name: str
    label: str
    prop_id: int
    minimum: int = 0
    maximum: int = 255
    step: int = 1
    kind: str = "slider"  # "slider" o "toggle"
    # Pares (valor_activado, valor_desactivado) a probar en los modos auto.
    toggle_values: tuple[tuple[float, float], ...] = ((1.0, 0.0),)
    # Modo automático que debe apagarse para que el control manual responda.
    requires_manual: str | None = None
    # Nombres del control en ``v4l2-ctl --list-ctrls`` (Linux).
    v4l2_names: tuple[str, ...] = ()
    # Límites amplios entre los que se busca el rango real con ``find_range``
    # (``None`` = usar ``minimum``/``maximum``).
    search: tuple[int, int] | None = None


def default_specs(system: str | None = None) -> list[ControlSpec]:
    """Controles a detectar, con rangos por defecto según el sistema.

    OpenCV no informa los rangos reales. En Linux se usan los de ``v4l2-ctl``
    si existe; si no, ``detect_controls`` los busca probando ``set`` entre
    los límites ``search``. ``minimum``/``maximum`` (ampliados con el valor
    leído al abrir) solo se usan si esa búsqueda no es fiable.
    """
    system = system or platform.system()
    if system == "Linux":
        exposure = (1, 5000)
        exposure_search = (1, 10000)
        focus = (0, 1023)
        zoom = (0, 500)
        auto_exposure_values = ((3.0, 1.0), (0.75, 0.25))
    else:
        # DirectShow/MSMF usan exposición en log2 segundos (-13 = 1/8192 s).
        exposure = (-13, 0)
        exposure_search = (-13, 0)
        focus = (0, 255)
        zoom = (100, 500)
        auto_exposure_values = ((1.0, 0.0), (0.75, 0.25), (3.0, 1.0))
    return [
        ControlSpec(
            "auto_exposure",
            "Autoexposición",
            cv2.CAP_PROP_AUTO_EXPOSURE,
            kind="toggle",
            toggle_values=auto_exposure_values,
        ),
        ControlSpec("autofocus", "Autoenfoque", cv2.CAP_PROP_AUTOFOCUS, kind="toggle"),
        ControlSpec(
            "auto_wb", "Balance de blancos automático", cv2.CAP_PROP_AUTO_WB, kind="toggle"
        ),
        ControlSpec(
            "brightness",
            "Brillo",
            cv2.CAP_PROP_BRIGHTNESS,
            -64,
            255,
            v4l2_names=("brightness",),
            search=(-255, 255),
        ),
        ControlSpec(
            "contrast",
            "Contraste",
            cv2.CAP_PROP_CONTRAST,
            0,
            255,
            v4l2_names=("contrast",),
            search=(0, 511),
        ),
        ControlSpec(
            "saturation",
            "Saturación",
            cv2.CAP_PROP_SATURATION,
            0,
            255,
            v4l2_names=("saturation",),
            search=(0, 511),
        ),
        ControlSpec(
            "sharpness",
            "Nitidez",
            cv2.CAP_PROP_SHARPNESS,
            0,
            255,
            v4l2_names=("sharpness",),
            search=(0, 255),
        ),
        ControlSpec(
            "gain", "Ganancia", cv2.CAP_PROP_GAIN, 0, 255, v4l2_names=("gain",), search=(0, 511)
        ),
        ControlSpec(
            "exposure",
            "Exposición",
            cv2.CAP_PROP_EXPOSURE,
            *exposure,
            requires_manual="auto_exposure",
            v4l2_names=("exposure_time_absolute", "exposure_absolute"),
            search=exposure_search,
        ),
        ControlSpec(
            "focus",
            "Enfoque",
            cv2.CAP_PROP_FOCUS,
            *focus,
            requires_manual="autofocus",
            v4l2_names=("focus_absolute",),
            search=(0, 1023),
        ),
        ControlSpec(
            "zoom",
            "Zoom",
            cv2.CAP_PROP_ZOOM,
            *zoom,
            v4l2_names=("zoom_absolute",),
            search=(0, 1000),
        ),
        ControlSpec(
            "wb_temperature",
            "Balance de blancos (K)",
            cv2.CAP_PROP_WB_TEMPERATURE,
            2000,
            6500,
            requires_manual="auto_wb",
            v4l2_names=("white_balance_temperature",),
            search=(1000, 10000),
        ),
    ]


@dataclass
class DetectedControl:
    """Control que respondió a la prueba ``set``/``get``."""

    spec: ControlSpec
    minimum: int = 0
    maximum: int = 0
    step: int = 1
    range_source: str = "por defecto"
    # Solo para modos automáticos: valor a escribir y valor que devuelve get().
    on_value: float = 1.0
    off_value: float = 0.0
    on_read: float = 1.0
    off_read: float = 0.0
    # False en modos automáticos que se pueden escribir pero cuyo get() no
    # informa el estado (p. ej. autoexposición con DirectShow devuelve -1).
    readable: bool = True

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def label(self) -> str:
        return self.spec.label

    @property
    def is_toggle(self) -> bool:
        return self.spec.kind == "toggle"

    def is_on(self, read_value: float) -> bool:
        """Interpreta un valor leído con ``get`` como activado/desactivado."""
        return abs(read_value - self.on_read) <= abs(read_value - self.off_read)


# --------------------------------------------------------------------------
# Lógica de rangos y detección
# --------------------------------------------------------------------------


def clamp(value: float, minimum: float, maximum: float) -> float:
    """Limita ``value`` al intervalo ``[minimum, maximum]``."""
    if minimum > maximum:
        minimum, maximum = maximum, minimum
    return max(minimum, min(maximum, value))


def clamp_to_range(value: float, minimum: int, maximum: int, step: int = 1) -> int:
    """Limita ``value`` al rango y lo ajusta a la rejilla ``minimum + k*step``."""
    if minimum > maximum:
        minimum, maximum = maximum, minimum
    step = max(1, int(step))
    if math.isnan(value):
        return minimum
    limited = clamp(value, minimum, maximum)
    snapped = minimum + round((limited - minimum) / step) * step
    if snapped > maximum:
        snapped -= step
    return int(snapped)


def values_differ(a: float | None, b: float | None, tolerance: float = 1e-3) -> bool:
    """``True`` si dos lecturas de ``get`` son distintas."""
    if a is None or b is None:
        return False
    return abs(a - b) > tolerance


def safe_get(cap: CaptureLike, prop_id: int) -> float | None:
    """``cap.get`` que nunca lanza excepciones ni devuelve NaN."""
    try:
        value = float(cap.get(prop_id))
    except (cv2.error, TypeError, ValueError):
        return None
    return None if math.isnan(value) else value


def safe_set(cap: CaptureLike, prop_id: int, value: float) -> bool:
    """``cap.set`` que nunca lanza excepciones."""
    try:
        return bool(cap.set(prop_id, float(value)))
    except (cv2.error, TypeError, ValueError):
        return False


def probe_slider(cap: CaptureLike, prop_id: int, minimum: int, maximum: int, step: int) -> bool:
    """Comprueba si el control responde: lo cambia, lo relee y lo restaura.

    ``cap.set`` puede devolver ``True`` aunque el driver ignore el valor, por
    eso solo cuenta como soportado si ``cap.get`` devuelve algo distinto.
    """
    original = safe_get(cap, prop_id)
    if original is None:
        return False
    # Primero cambios pequeños (±step): muchos drivers tienen rangos reales
    # mucho más cortos que el rango por defecto y rechazan saltos grandes.
    step = max(1, int(step))
    deltas = (step, max(step, (maximum - minimum) // 10))
    candidates: list[int] = []
    for delta in deltas:
        for sign in (1, -1):
            candidate = clamp_to_range(original + sign * delta, minimum, maximum, step)
            if values_differ(candidate, original) and candidate not in candidates:
                candidates.append(candidate)
    supported = False
    for candidate in candidates:
        safe_set(cap, prop_id, candidate)
        if values_differ(safe_get(cap, prop_id), original):
            supported = True
            break
    safe_set(cap, prop_id, original)
    return supported


# Tope defensivo de pruebas por extremo en ``find_range`` (la bisección sobre
# la rejilla necesita ~log2(pasos), unas 14 para 10000 valores).
MAX_RANGE_PROBES = 64


def find_range(
    cap: CaptureLike, prop_id: int, low: int, high: int, step: int = 1
) -> tuple[int, int] | None:
    """Busca el rango que el driver acepta de verdad dentro de ``[low, high]``.

    Para cada extremo escribe primero el límite de búsqueda: si ``get`` lo
    confirma, ese es el límite; si ``get`` devuelve otro valor distinto del
    original, el driver recortó y el límite es lo leído. Si no (``set``
    rechazado o ignorado), hace bisección sobre los índices de la rejilla de
    ``step`` entre un valor válido y el extremo; un valor cuenta como
    aceptado si ``set`` devuelve ``True`` y ``get`` lo confirma.

    El mínimo se busca desde el valor original; el máximo, sobre la rejilla
    que parte del mínimo encontrado (la misma que usa ``clamp_to_range``),
    para que el deslizador pueda llegar al máximo. Siempre restaura el valor
    original. Devuelve ``None`` si el resultado no es fiable.
    """
    original = safe_get(cap, prop_id)
    if original is None:
        return None
    step = max(1, int(step))
    start = round(original)

    def accepts(value: int) -> bool:
        return safe_set(cap, prop_id, value) and not values_differ(safe_get(cap, prop_id), value)

    def limit_towards(extreme: int, origin: int, good_k: int) -> int | None:
        """Último valor aceptado hacia ``extreme``; ``origin + good_k*step`` es válido."""
        if safe_set(cap, prop_id, extreme):
            actual = safe_get(cap, prop_id)
            if actual is not None and not values_differ(actual, extreme):
                return extreme
            if actual is not None and values_differ(actual, original):
                return round(actual)  # el driver recortó el valor
        direction = 1 if extreme >= origin else -1
        bad_k = direction * math.ceil(abs(extreme - origin) / step)
        for _ in range(MAX_RANGE_PROBES):
            if abs(bad_k - good_k) <= 1:
                return origin + good_k * step
            mid_k = (good_k + bad_k) // 2  # siempre estrictamente entre los dos
            if accepts(origin + mid_k * step):
                good_k = mid_k
            else:
                bad_k = mid_k
        return None

    minimum = limit_towards(low, start, 0)
    maximum = None
    if minimum is not None:
        maximum = limit_towards(high, minimum, (start - minimum) // step)
    safe_set(cap, prop_id, original)
    if minimum is None or maximum is None:
        return None
    if minimum >= maximum or not minimum <= original <= maximum:
        return None
    return minimum, maximum


def probe_toggle(
    cap: CaptureLike, prop_id: int, pairs: Iterable[tuple[float, float]]
) -> tuple[float, float, float, float] | None:
    """Prueba pares (activado, desactivado) de un modo automático.

    Devuelve ``(on_value, off_value, on_read, off_read)`` del par elegido, o
    ``None``. Se prefiere un par cuyas lecturas coincidan con lo escrito (así
    un driver V4L2, donde 1 = manual, no deja la casilla invertida); si
    ninguno coincide, vale el primero cuyo cambio se confirme con ``get``.
    Restaura el estado original.
    """
    original = safe_get(cap, prop_id)
    if original is None:
        return None
    exact: tuple[float, float, float, float] | None = None
    changed: tuple[float, float, float, float] | None = None
    for on_value, off_value in pairs:
        safe_set(cap, prop_id, off_value)
        off_read = safe_get(cap, prop_id)
        safe_set(cap, prop_id, on_value)
        on_read = safe_get(cap, prop_id)
        if off_read is None or on_read is None or not values_differ(off_read, on_read):
            continue
        result = (on_value, off_value, on_read, off_read)
        changed = changed or result
        if not values_differ(on_read, on_value) and not values_differ(off_read, off_value):
            exact = result
            break
    chosen = exact or changed
    if chosen is None:
        safe_set(cap, prop_id, original)
        return None
    on_value, off_value, on_read, off_read = chosen
    originally_on = abs(original - on_read) <= abs(original - off_read)
    safe_set(cap, prop_id, on_value if originally_on else off_value)
    return chosen


def detect_controls(
    cap: CaptureLike,
    specs: Iterable[ControlSpec],
    ranges: dict[str, tuple[int, int, int]] | None = None,
) -> list[DetectedControl]:
    """Detecta qué controles responden y con qué rango.

    ``ranges`` (p. ej. de ``v4l2-ctl``) sustituye los rangos por defecto.

    Un modo automático cuyo ``get`` no confirma el cambio se añade igualmente
    como control de solo escritura (``readable=False``) si se detectó un
    control manual que depende de él. Al terminar se escribe su valor
    "activado": probar el control manual suele pasar el driver a manual, y se
    asume que la cámara arrancó en automático.
    """
    specs = list(specs)
    ranges = ranges or {}
    detected: dict[str, DetectedControl] = {}

    for spec in specs:
        if spec.kind != "toggle":
            continue
        result = probe_toggle(cap, spec.prop_id, spec.toggle_values)
        if result is not None:
            on_value, off_value, on_read, off_read = result
            detected[spec.name] = DetectedControl(
                spec,
                on_value=on_value,
                off_value=off_value,
                on_read=on_read,
                off_read=off_read,
            )

    for spec in specs:
        if spec.kind == "toggle":
            continue
        if spec.name in ranges:
            minimum, maximum, step = ranges[spec.name]
            source = "v4l2-ctl"
        else:
            minimum, maximum, step = spec.minimum, spec.maximum, spec.step
            source = "por defecto"
        current = safe_get(cap, spec.prop_id)
        if current is not None and source == "por defecto":
            minimum = min(minimum, math.floor(current))
            maximum = max(maximum, math.ceil(current))

        supported = probe_slider(cap, spec.prop_id, minimum, maximum, step)
        dependency = detected.get(spec.requires_manual or "")
        previous: float | None = None
        if not supported and dependency is not None:
            # Algunos drivers ignoran el valor manual mientras el modo auto
            # está activo: se apaga, se prueba y al final se deja como estaba.
            previous = safe_get(cap, dependency.spec.prop_id)
            safe_set(cap, dependency.spec.prop_id, dependency.off_value)
            supported = probe_slider(cap, spec.prop_id, minimum, maximum, step)
        if supported and source == "por defecto":
            search_low, search_high = spec.search or (spec.minimum, spec.maximum)
            if current is not None:
                search_low = min(search_low, math.floor(current))
                search_high = max(search_high, math.ceil(current))
            found = find_range(cap, spec.prop_id, search_low, search_high, step)
            if found is not None:
                minimum, maximum = found
                source = "detectado"
        if dependency is not None and previous is not None and dependency.is_on(previous):
            safe_set(cap, dependency.spec.prop_id, dependency.on_value)
        if supported:
            detected[spec.name] = DetectedControl(spec, minimum, maximum, step, source)

    for spec in specs:
        if spec.kind != "toggle" or spec.name in detected or not spec.toggle_values:
            continue
        if any(control.spec.requires_manual == spec.name for control in detected.values()):
            on_value, off_value = spec.toggle_values[0]
            detected[spec.name] = DetectedControl(
                spec,
                on_value=on_value,
                off_value=off_value,
                on_read=on_value,
                off_read=off_value,
                readable=False,
            )
            safe_set(cap, spec.prop_id, on_value)

    return [detected[spec.name] for spec in specs if spec.name in detected]


# --------------------------------------------------------------------------
# Linux: rangos reales con v4l2-ctl
# --------------------------------------------------------------------------

_V4L2_LINE = re.compile(
    r"^\s*(?P<name>\w+)\s+0x[0-9a-fA-F]+\s+\((?P<type>\w+)\)\s*:\s*(?P<rest>.*)$"
)
_V4L2_FIELD = re.compile(r"(\w+)=(-?\d+)")


def parse_v4l2_ctrls(text: str) -> dict[str, dict[str, int | str]]:
    """Convierte la salida de ``v4l2-ctl --list-ctrls`` en un diccionario."""
    controls: dict[str, dict[str, int | str]] = {}
    for line in text.splitlines():
        match = _V4L2_LINE.match(line)
        if not match:
            continue
        info: dict[str, int | str] = {"type": match["type"]}
        for key, value in _V4L2_FIELD.findall(match["rest"]):
            info[key] = int(value)
        controls[match["name"]] = info
    return controls


def ranges_from_v4l2(
    controls: dict[str, dict[str, int | str]], specs: Iterable[ControlSpec]
) -> dict[str, tuple[int, int, int]]:
    """Asocia los controles de ``v4l2-ctl`` a los nombres de la app."""
    ranges: dict[str, tuple[int, int, int]] = {}
    for spec in specs:
        for v4l2_name in spec.v4l2_names:
            info = controls.get(v4l2_name)
            if info and info.get("type") == "int" and "min" in info and "max" in info:
                step = info.get("step", 1)
                ranges[spec.name] = (
                    int(info["min"]),
                    int(info["max"]),
                    max(1, int(step)),
                )
                break
    return ranges


def query_v4l2_ranges(index: int, specs: Iterable[ControlSpec]) -> dict[str, tuple[int, int, int]]:
    """Ejecuta ``v4l2-ctl`` si está instalado; si no, devuelve ``{}``."""
    executable = shutil.which("v4l2-ctl")
    if executable is None:
        return {}
    try:
        result = subprocess.run(
            [executable, "-d", f"/dev/video{index}", "--list-ctrls"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    return ranges_from_v4l2(parse_v4l2_ctrls(result.stdout), specs)


# --------------------------------------------------------------------------
# Hilo de captura
# --------------------------------------------------------------------------


@dataclass
class CameraInfo:
    """Datos de la cámara recién abierta que se envían a la UI."""

    index: int
    backend: int
    controls: list[DetectedControl]
    width: int
    height: int
    fps: float
    defaults: dict[str, ControlValue] = field(default_factory=dict)
    fourcc: str = ""  # códec que usa el driver ("" si no lo informa)


def decode_fourcc(value: float | None) -> str:
    """Convierte el valor de ``CAP_PROP_FOURCC`` en sus 4 caracteres.

    Devuelve ``""`` si el driver no lo informa (``None``, NaN, infinito, 0 o
    negativo, como -1) y sustituye por ``?`` los bytes no imprimibles.
    """
    if value is None or not math.isfinite(value) or value <= 0:
        return ""
    code = int(value) & 0xFFFFFFFF
    chars = []
    for shift in (0, 8, 16, 24):
        byte = (code >> shift) & 0xFF
        chars.append(chr(byte) if 32 <= byte < 127 else "?")
    return "".join(chars)


class FrozenFrameDetector:
    """Detecta si la cámara repite siempre las mismas imágenes.

    Compara una huella barata de un submuestreo del frame. Devuelve ``True``
    cuando durante más de ``timeout`` segundos solo han llegado
    ``max_distinct`` imágenes distintas o menos: una imagen fija, o (como
    DirectShow tras desenchufar) dos imágenes negras que se alternan.
    """

    def __init__(self, timeout: float = 3.0, max_distinct: int = 2) -> None:
        self.timeout = timeout
        self.max_distinct = max(1, max_distinct)
        self._seen: set[int] = set()
        self._since = 0.0

    def update(self, frame: np.ndarray, now: float) -> bool:
        """Registra un frame leído en el instante ``now``; ``True`` si está congelado."""
        sample = np.ascontiguousarray(frame[::8, ::8])
        # La forma entra en la huella: tras un cambio de formato, dos frames
        # negros de distinto tamaño no deben contar como "el mismo".
        digest = hash((sample.shape, sample.tobytes()))
        if digest not in self._seen:
            if len(self._seen) >= self.max_distinct or not self._seen:
                # Imagen nueva: empieza una ventana nueva desde este frame.
                self._seen = {digest}
                self._since = now
                return False
            self._seen.add(digest)
        return now - self._since > self.timeout


class SlowReadDetector:
    """Detecta lecturas lentas sostenidas (``read()`` agotando su timeout).

    Devuelve ``True`` cuando todas las lecturas de los últimos ``timeout``
    segundos tardaron más de ``threshold`` segundos cada una.
    """

    def __init__(self, threshold: float = 0.8, timeout: float = 3.0) -> None:
        self.threshold = threshold
        self.timeout = timeout
        self._since: float | None = None

    def update(self, duration: float, now: float) -> bool:
        """Registra una lectura que tardó ``duration`` y terminó en ``now``."""
        if duration <= self.threshold:
            self._since = None
            return False
        if self._since is None:
            self._since = now - duration  # cuando empezó la primera lectura lenta
        return now - self._since > self.timeout


def camera_lost(cap: CaptureLike, last_good: dict[int, float]) -> bool:
    """Comprueba si la cámara se perdió, según sus controles deslizantes.

    ``last_good`` asocia cada propiedad legible con su último valor válido.
    Al desenchufar, DirectShow devuelve -1 en todos los ``get`` y ``False``
    en los ``set``. Como -1 puede ser un valor legítimo de un control, la
    cámara solo se da por perdida si TODOS dan -1 (o nada) y además falla un
    ``set`` con el último valor válido (que no cambia nada si sigue conectada).
    """
    if not last_good:
        return False
    for prop_id in last_good:
        value = safe_get(cap, prop_id)
        if value is not None and values_differ(value, -1.0):
            return False
    return any(not safe_set(cap, prop_id, value) for prop_id, value in last_good.items())


def frame_to_qimage(frame: np.ndarray) -> QImage:
    """Convierte un frame BGR, BGRA o gris de OpenCV en un ``QImage`` propio."""
    if frame.ndim == 3 and frame.shape[2] == 1:
        frame = frame[:, :, 0]
    if frame.ndim == 2:
        gray = np.ascontiguousarray(frame)
        height, width = gray.shape
        image = QImage(gray.data, width, height, gray.strides[0], QImage.Format.Format_Grayscale8)
        return image.copy()
    code = cv2.COLOR_BGRA2RGB if frame.shape[2] == 4 else cv2.COLOR_BGR2RGB
    rgb = cv2.cvtColor(frame, code)
    height, width, _ = rgb.shape
    image = QImage(rgb.data, width, height, rgb.strides[0], QImage.Format.Format_RGB888)
    return image.copy()


class CameraWorker(QThread):
    """Abre la cámara, lee frames y aplica las órdenes de la UI."""

    frame_ready = Signal(QImage)
    fps_updated = Signal(float)
    opened = Signal(object)  # CameraInfo
    values_updated = Signal(dict)  # nombre -> valor leído con get()
    format_applied = Signal(int, int, float, str)  # ancho, alto, fps, FOURCC
    photo_saved = Signal(str)
    message = Signal(str)  # aviso informativo
    frozen = Signal(bool)  # True si llegan frames idénticos durante FROZEN_SECONDS
    # Orden lenta en curso ("format", "apply", "reset" o "driver"); "" al terminar.
    busy = Signal(str)
    error = Signal(str)  # error recuperable (la cámara sigue abierta)
    disconnected = Signal(str)  # la cámara se perdió o no abrió

    MAX_FAILED_SECONDS = 2.0
    FROZEN_SECONDS = 3.0
    SLOW_READ_SECONDS = 0.8
    SLOW_READ_TIMEOUT = 3.0
    LOST_TEXT = "La cámara se desconectó (dejó de responder a los controles)."
    VALUES_INTERVAL = 1.0

    def __init__(self, index: int, backend: int, specs: list[ControlSpec]) -> None:
        super().__init__()
        self.index = index
        self.backend = backend
        self._specs = specs
        self._commands: queue.SimpleQueue[tuple[str, tuple[Any, ...]]] = queue.SimpleQueue()
        self._running = True
        self._cap: cv2.VideoCapture | None = None
        self._controls: dict[str, DetectedControl] = {}
        self._defaults: dict[str, ControlValue] = {}
        self._last_frame: np.ndarray | None = None
        self._failing_since: float | None = None
        self._slow_reads = SlowReadDetector(self.SLOW_READ_SECONDS, self.SLOW_READ_TIMEOUT)
        # Último valor válido de cada deslizador legible (prop_id -> valor).
        self._last_good: dict[int, float] = {}
        # Estado conocido de los modos automáticos de solo escritura.
        self._write_only_on: dict[str, bool] = {}
        # Activo mientras la UI no haya pintado el último frame emitido.
        self._frame_pending = threading.Event()

    # ---- API pública (se llama desde el hilo de la UI) -------------------

    def stop(self) -> None:
        """Pide al hilo que termine; no espera."""
        self._running = False

    def frame_consumed(self) -> None:
        """La UI ya pintó el último frame: se puede emitir el siguiente."""
        self._frame_pending.clear()

    def set_control(self, name: str, value: ControlValue) -> None:
        self._commands.put(("control", (name, value)))

    def set_format(self, width: int, height: int, fps: float, fourcc: str | None = None) -> None:
        """Pide un formato; ``fourcc`` (p. ej. "MJPG") o ``None`` para no tocar el códec."""
        self._commands.put(("format", (width, height, fps, fourcc)))

    def reset_defaults(self) -> None:
        self._commands.put(("reset", ()))

    def apply_settings(self, settings: CameraSettings) -> None:
        self._commands.put(("apply", (settings,)))

    def open_driver_settings(self) -> None:
        self._commands.put(("driver", ()))

    def capture_photo(self, folder: Path) -> None:
        self._commands.put(("photo", (folder,)))

    # ---- Hilo de captura -------------------------------------------------

    def run(self) -> None:
        try:
            self._run()
        except Exception as exc:  # noqa: BLE001 - nada debe cerrar la app
            self.disconnected.emit(f"Error inesperado en la captura: {exc}")
        finally:
            if self._cap is not None:
                self._cap.release()
                self._cap = None

    def _run(self) -> None:
        cap = cv2.VideoCapture(self.index, self.backend)
        self._cap = cap
        if not cap.isOpened():
            self.disconnected.emit(f"No se pudo abrir la cámara {self.index}.")
            return
        cap.read()  # algunos drivers no informan controles antes del primer frame

        ranges: dict[str, tuple[int, int, int]] = {}
        if self.backend == cv2.CAP_V4L2:
            ranges = query_v4l2_ranges(self.index, self._specs)
        controls = detect_controls(cap, self._specs, ranges)
        self._controls = {control.name: control for control in controls}
        self._write_only_on = {c.name: True for c in controls if not c.readable}
        self._defaults = self._read_values()
        width, height, fps = self._read_format()
        self.opened.emit(
            CameraInfo(
                self.index,
                self.backend,
                controls,
                width,
                height,
                fps,
                dict(self._defaults),
                self._read_fourcc(),
            )
        )
        raw = self._read_raw_values()
        self._remember_good(raw)
        self.values_updated.emit(raw)

        frames = 0
        fps_start = time.monotonic()
        last_values = fps_start
        self._failing_since = None
        frozen_detector = FrozenFrameDetector(self.FROZEN_SECONDS)
        self._slow_reads = SlowReadDetector(self.SLOW_READ_SECONDS, self.SLOW_READ_TIMEOUT)
        is_frozen = False

        while self._running:
            self._process_commands()
            read_start = time.monotonic()
            ok, frame = cap.read()
            now = time.monotonic()
            if self._slow_reads.update(now - read_start, now):
                # Una exposición larga también hace lentas las lecturas: si hay
                # deslizadores legibles, solo cuenta si los controles confirman
                # la pérdida. Sin ellos, las lecturas lentas bastan.
                if not self._last_good or camera_lost(cap, self._last_good):
                    self.disconnected.emit(
                        "La cámara se desconectó (cada lectura tarda más de "
                        f"{self.SLOW_READ_SECONDS:g} s desde hace {self.SLOW_READ_TIMEOUT:g} s)."
                    )
                    return
                self._slow_reads = SlowReadDetector(self.SLOW_READ_SECONDS, self.SLOW_READ_TIMEOUT)
            if not ok or frame is None or frame.size == 0:
                self._failing_since = self._failing_since or now
                if now - self._failing_since > self.MAX_FAILED_SECONDS:
                    self.disconnected.emit("La cámara dejó de enviar imagen (¿se desconectó?).")
                    return
                self.msleep(50)
                continue
            self._failing_since = None
            self._last_frame = frame
            if frozen_detector.update(frame, now) != is_frozen:
                is_frozen = not is_frozen
                self.frozen.emit(is_frozen)
            # Contrapresión: si la UI aún no pintó el anterior, se descarta.
            if not self._frame_pending.is_set():
                self._frame_pending.set()
                self.frame_ready.emit(frame_to_qimage(frame))

            frames += 1
            if now - fps_start >= 1.0:
                self.fps_updated.emit(frames / (now - fps_start))
                frames = 0
                fps_start = now
            if now - last_values >= self.VALUES_INTERVAL:
                # Comprobación de salud: con la cámara perdida, read() puede
                # seguir dando ok con imágenes negras, pero los controles no.
                if camera_lost(cap, self._last_good):
                    self.disconnected.emit(self.LOST_TEXT)
                    return
                raw = self._read_raw_values()
                self._remember_good(raw)
                self.values_updated.emit(raw)
                last_values = now

    # ---- Órdenes ----------------------------------------------------------

    def _process_commands(self) -> None:
        """Ejecuta las órdenes pendientes; agrupa los movimientos de slider."""
        pending: dict[str, ControlValue] = {}
        while True:
            try:
                command, args = self._commands.get_nowait()
            except queue.Empty:
                break
            if command == "control":
                name, value = args
                pending.pop(name, None)
                pending[name] = value
                continue
            # Pueden tardar (DirectShow reinicia el flujo) o bloquear el hilo
            # mientras el panel del driver está abierto.
            slow = command in ("format", "apply", "reset", "driver")
            if slow:
                self.busy.emit(command)
            try:
                self._flush_controls(pending)
                self._execute(command, args)
            except Exception as exc:  # noqa: BLE001 - nada debe cerrar la app
                self.error.emit(f"Error al ejecutar la orden «{command}»: {exc}")
            finally:
                if slow:
                    self.busy.emit("")
                    # Tras una orden lenta, las primeras lecturas pueden tardar.
                    self._failing_since = None
                    self._slow_reads = SlowReadDetector(
                        self.SLOW_READ_SECONDS, self.SLOW_READ_TIMEOUT
                    )
        try:
            self._flush_controls(pending)
        except Exception as exc:  # noqa: BLE001 - nada debe cerrar la app
            self.error.emit(f"Error al aplicar los controles: {exc}")

    def _flush_controls(self, pending: dict[str, ControlValue]) -> None:
        if not pending:
            return
        try:
            for name, value in pending.items():
                self._set_control(name, value, report=True)
        finally:
            pending.clear()
        self.values_updated.emit(self._read_raw_values())

    def _execute(self, command: str, args: tuple[Any, ...]) -> None:
        if command == "format":
            warning = self._apply_format(*args)
            if warning:
                self.message.emit(warning)
            self._failing_since = None  # DirectShow tarda al cambiar de formato
        elif command == "reset":
            skipped = self._apply_values(self._defaults)
            self.message.emit(
                "Valores restablecidos a los leídos al abrir la cámara." + _skipped_text(skipped)
            )
        elif command == "apply":
            settings: CameraSettings = args[0]
            warning = ""
            if settings.width and settings.height and not self._format_matches(settings):
                warning = self._apply_format(
                    settings.width, settings.height, settings.fps or 0.0, settings.fourcc
                )
            skipped = self._apply_values(settings.controls)
            self._failing_since = None
            # El aviso de formato o códec rechazado no se pierde en el mensaje final.
            text = "Configuración cargada y aplicada."
            if warning:
                text += f" {warning}"
            self.message.emit(text + _skipped_text(skipped))
        elif command == "driver":
            self._open_driver_panel()
        elif command == "photo":
            self._save_photo(args[0])

    def _format_matches(self, settings: CameraSettings) -> bool:
        """``True`` si el formato guardado ya es el actual (evita reiniciar el driver)."""
        width, height, fps = self._read_format()
        if (width, height) != (settings.width, settings.height):
            return False
        if settings.fourcc and settings.fourcc != self._read_fourcc():
            return False
        return not settings.fps or not values_differ(fps, settings.fps, tolerance=0.5)

    def _set_control(self, name: str, value: ControlValue, report: bool) -> bool:
        """Escribe un control; devuelve ``True`` si la cámara aplicó el valor."""
        control = self._controls.get(name)
        if control is None or self._cap is None:
            if report:
                self.error.emit(f"El control «{name}» no está disponible en esta cámara.")
            return False
        prop_id = control.spec.prop_id
        if control.is_toggle:
            target = control.on_value if value else control.off_value
        else:
            dependency = self._controls.get(control.spec.requires_manual or "")
            if dependency is not None and not dependency.readable:
                if self._write_only_on.get(dependency.name, False) and safe_set(
                    self._cap, dependency.spec.prop_id, dependency.off_value
                ):
                    self._write_only_on[dependency.name] = False
            elif dependency is not None:
                current = safe_get(self._cap, dependency.spec.prop_id)
                if current is not None and dependency.is_on(current):
                    safe_set(self._cap, dependency.spec.prop_id, dependency.off_value)
            target = clamp_to_range(float(value), control.minimum, control.maximum, control.step)
        accepted = safe_set(self._cap, prop_id, target)
        if not control.readable:
            # Sin lectura posible: vale como aplicado si el driver aceptó el set.
            if accepted:
                self._write_only_on[name] = bool(value)
            elif report:
                self.error.emit(f"El driver rechazó el valor de «{control.label}».")
            return accepted
        actual = safe_get(self._cap, prop_id)
        if control.is_toggle:
            applied = actual is not None and control.is_on(actual) == bool(value)
        else:
            applied = actual is not None and not values_differ(actual, target)
        if report:
            if not accepted:
                self.error.emit(f"El driver rechazó el valor de «{control.label}».")
            elif not control.is_toggle and values_differ(actual, target):
                self.message.emit(
                    f"{control.label}: pedido {target}, la cámara aplicó {format_value(actual)}."
                )
        return accepted and applied

    def _apply_values(self, values: dict[str, ControlValue]) -> int:
        """Aplica primero los controles manuales y al final los modos auto.

        Devuelve cuántos valores se omitieron (control inexistente) o la
        cámara no aplicó.
        """
        known = {n: v for n, v in values.items() if n in self._controls}
        skipped = len(values) - len(known)
        toggles = {n: v for n, v in known.items() if self._controls[n].is_toggle}
        for name, value in known.items():
            if name not in toggles and not self._set_control(name, value, report=False):
                skipped += 1
        for name, value in toggles.items():
            if not self._set_control(name, bool(value), report=False):
                skipped += 1
        self.values_updated.emit(self._read_raw_values())
        return skipped

    def _apply_format(self, width: int, height: int, fps: float, fourcc: str | None = None) -> str:
        """Aplica el formato; devuelve el aviso si la cámara no aceptó algo ("" si todo)."""
        if self._cap is None:
            return ""
        if fourcc:
            # DirectShow exige fijar el códec ANTES del tamaño y los FPS.
            safe_set(self._cap, cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
        safe_set(self._cap, cv2.CAP_PROP_FRAME_WIDTH, width)
        safe_set(self._cap, cv2.CAP_PROP_FRAME_HEIGHT, height)
        if fps > 0:
            safe_set(self._cap, cv2.CAP_PROP_FPS, fps)
        actual_width, actual_height, actual_fps = self._read_format()
        actual_fourcc = self._read_fourcc()
        self.format_applied.emit(actual_width, actual_height, actual_fps, actual_fourcc)
        warnings: list[str] = []
        if (actual_width, actual_height) != (width, height):
            warnings.append(
                f"Se pidió {width}x{height}; la cámara aceptó {actual_width}x{actual_height}."
            )
        if fourcc and actual_fourcc != fourcc:
            warnings.append(
                f"Se pidió el códec {fourcc}; la cámara usa {actual_fourcc or 'uno desconocido'}."
            )
        return " ".join(warnings)

    def _open_driver_panel(self) -> None:
        if self._cap is None:
            return
        if platform.system() != "Windows":
            self.error.emit("El panel del driver solo está disponible en Windows.")
        elif not safe_set(self._cap, cv2.CAP_PROP_SETTINGS, 1):
            self.error.emit(
                "El backend actual no abrió el panel del driver (prueba con DirectShow)."
            )

    def _save_photo(self, folder: Path) -> None:
        if self._last_frame is None:
            self.error.emit("Todavía no hay ningún frame para guardar.")
            return
        try:
            folder.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
            path = folder / f"foto_{stamp}.png"
            ok, encoded = cv2.imencode(".png", self._last_frame)
            if not ok:
                raise OSError("no se pudo codificar la imagen")
            path.write_bytes(encoded.tobytes())
        except OSError as exc:
            self.error.emit(
                f"No se pudo guardar la foto en {folder}: {exc}. "
                "Elige otra carpeta con «Cambiar carpeta…»."
            )
            return
        self.photo_saved.emit(str(path.resolve()))

    # ---- Lecturas ---------------------------------------------------------

    def _read_format(self) -> tuple[int, int, float]:
        if self._cap is None:
            return 0, 0, 0.0
        width = safe_get(self._cap, cv2.CAP_PROP_FRAME_WIDTH) or 0.0
        height = safe_get(self._cap, cv2.CAP_PROP_FRAME_HEIGHT) or 0.0
        fps = safe_get(self._cap, cv2.CAP_PROP_FPS) or 0.0
        return int(width), int(height), float(fps)

    def _read_fourcc(self) -> str:
        if self._cap is None:
            return ""
        return decode_fourcc(safe_get(self._cap, cv2.CAP_PROP_FOURCC))

    def _read_raw_values(self) -> dict[str, float]:
        if self._cap is None:
            return {}
        values: dict[str, float] = {}
        for name, control in self._controls.items():
            if not control.readable:
                # get() no significa nada: se envía el último estado escrito.
                on = self._write_only_on.get(name, True)
                values[name] = control.on_read if on else control.off_read
                continue
            value = safe_get(self._cap, control.spec.prop_id)
            if value is not None:
                values[name] = value
        return values

    def _remember_good(self, raw: dict[str, float]) -> None:
        """Guarda los valores de los deslizadores legibles tras una comprobación sana.

        Un -1 exacto se descarta (puede ser una pérdida parcial) salvo que el
        control ya valiera -1 al abrir la cámara.
        """
        for name, value in raw.items():
            control = self._controls[name]
            if not control.readable or control.is_toggle:
                continue
            if value == -1.0 and self._defaults.get(name) != -1.0:
                continue
            self._last_good[control.spec.prop_id] = value

    def _read_values(self) -> dict[str, ControlValue]:
        """Valores actuales; los modos auto como ``bool``."""
        values: dict[str, ControlValue] = {}
        for name, raw in self._read_raw_values().items():
            control = self._controls[name]
            values[name] = control.is_on(raw) if control.is_toggle else raw
        return values


class CameraScanner(QThread):
    """Busca cámaras en segundo plano para no congelar la UI."""

    found = Signal(list)

    def __init__(self, backend: int, max_index: int = 10) -> None:
        super().__init__()
        self.backend = backend
        self.max_index = max_index

    def run(self) -> None:
        try:
            self.found.emit(list_cameras(self.backend, self.max_index))
        except Exception:  # noqa: BLE001 - nada debe cerrar la app
            self.found.emit([])


class CameraProbe(QThread):
    """Comprueba en segundo plano si una cámara abre y entrega un frame."""

    result = Signal(bool)

    def __init__(self, index: int, backend: int) -> None:
        super().__init__()
        self.index = index
        self.backend = backend

    def run(self) -> None:
        ok = False
        cap: cv2.VideoCapture | None = None
        try:
            cap = cv2.VideoCapture(self.index, self.backend)
            ok = bool(cap.isOpened() and cap.read()[0])
        except Exception:  # noqa: BLE001 - nada debe cerrar la app
            ok = False
        finally:
            if cap is not None:
                cap.release()
        self.result.emit(ok)


def _skipped_text(skipped: int) -> str:
    """Sufijo del mensaje con los controles omitidos o rechazados."""
    if skipped == 0:
        return ""
    return f" {skipped} control(es) omitido(s) o rechazado(s) por la cámara."


def format_value(value: float | None) -> str:
    """Formatea un valor leído con ``get`` para mostrarlo."""
    if value is None:
        return "—"
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.2f}"
