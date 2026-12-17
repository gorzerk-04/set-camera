"""Tests de límites de rango y detección de controles (sin cámara real)."""

from __future__ import annotations

import math
import time

import cv2
import numpy as np
import pytest
from fake_capture import FakeCapture

from app import camera
from app.camera import (
    MAX_RANGE_PROBES,
    CameraWorker,
    ControlSpec,
    DetectedControl,
    FrozenFrameDetector,
    SlowReadDetector,
    camera_lost,
    clamp,
    clamp_to_range,
    decode_fourcc,
    default_specs,
    detect_controls,
    find_range,
    frame_to_qimage,
    list_cameras,
    parse_v4l2_ctrls,
    probe_slider,
    probe_toggle,
    ranges_from_v4l2,
)
from app.config import CameraSettings

BRIGHTNESS = cv2.CAP_PROP_BRIGHTNESS
CONTRAST = cv2.CAP_PROP_CONTRAST
EXPOSURE = cv2.CAP_PROP_EXPOSURE
AUTO_EXPOSURE = cv2.CAP_PROP_AUTO_EXPOSURE
FOCUS = cv2.CAP_PROP_FOCUS
SHARPNESS = cv2.CAP_PROP_SHARPNESS


def specs_by_name(*names: str) -> list[ControlSpec]:
    return [spec for spec in default_specs("Windows") if spec.name in names]


# ------------------------------------------------------------------ rangos


@pytest.mark.parametrize(
    ("value", "minimum", "maximum", "expected"),
    [(5, 0, 10, 5), (-3, 0, 10, 0), (99, 0, 10, 10), (5, 10, 0, 5), (-1.5, -2, 2, -1.5)],
)
def test_clamp(value: float, minimum: float, maximum: float, expected: float) -> None:
    assert clamp(value, minimum, maximum) == expected


@pytest.mark.parametrize(
    ("value", "minimum", "maximum", "step", "expected"),
    [
        (128.4, 0, 255, 1, 128),
        (300, 0, 255, 1, 255),
        (-100, -64, 64, 1, -64),
        (17, 0, 250, 5, 15),
        (249, 0, 250, 5, 250),
        (252, 0, 253, 5, 250),  # 255 se sale del rango: baja un paso
        (3, 0, 10, 0, 3),  # paso inválido se trata como 1
        (math.nan, 0, 10, 1, 0),
    ],
)
def test_clamp_to_range(value: float, minimum: int, maximum: int, step: int, expected: int) -> None:
    assert clamp_to_range(value, minimum, maximum, step) == expected


# -------------------------------------------------------------- detección


def test_probe_slider_detects_supported_and_restores() -> None:
    cap = FakeCapture({BRIGHTNESS: 128.0}, supported={BRIGHTNESS})
    assert probe_slider(cap, BRIGHTNESS, 0, 255, 1) is True
    assert cap.get(BRIGHTNESS) == 128.0


def test_probe_slider_rejects_driver_that_lies() -> None:
    cap = FakeCapture({CONTRAST: 32.0}, supported=set())
    assert probe_slider(cap, CONTRAST, 0, 255, 1) is False
    assert cap.set_calls, "debe haber intentado escribir"


def test_probe_slider_at_maximum_tries_downwards() -> None:
    cap = FakeCapture({BRIGHTNESS: 255.0}, supported={BRIGHTNESS}, ranges={BRIGHTNESS: (0, 255)})
    assert probe_slider(cap, BRIGHTNESS, 0, 255, 1) is True
    assert cap.get(BRIGHTNESS) == 255.0


def test_probe_slider_detects_short_range_that_rejects_big_jumps() -> None:
    # Como la nitidez de la TE-9072: rango real corto (1..7) que rechaza lo que
    # se sale. Se prueba primero ±step (2 se acepta); el salto grande (±25,
    # candidatos 26 y 0) se rechazaría entero.
    cap = FakeCapture(
        {SHARPNESS: 1.0},
        supported={SHARPNESS},
        ranges={SHARPNESS: (1, 7)},
        reject_out_of_range=True,
    )
    assert probe_slider(cap, SHARPNESS, 0, 255, 1) is True
    assert cap.get(SHARPNESS) == 1.0


def test_detect_controls_finds_short_range_sharpness() -> None:
    cap = FakeCapture(
        {SHARPNESS: 4.0},
        supported={SHARPNESS},
        ranges={SHARPNESS: (1, 7)},
        reject_out_of_range=True,
    )
    assert [c.name for c in detect_controls(cap, specs_by_name("sharpness"))] == ["sharpness"]
    assert cap.get(SHARPNESS) == 4.0


def test_probe_toggle_finds_working_pair() -> None:
    # Driver estilo V4L2: 3 = auto, 1 = manual; ignora 0/1 "booleanos".
    cap = FakeCapture(
        {AUTO_EXPOSURE: 3.0},
        supported={AUTO_EXPOSURE},
        transform={AUTO_EXPOSURE: lambda v: v if v in (1.0, 3.0) else 3.0},
    )
    result = probe_toggle(cap, AUTO_EXPOSURE, [(1.0, 0.0), (3.0, 1.0)])
    assert result == (3.0, 1.0, 3.0, 1.0)
    assert cap.get(AUTO_EXPOSURE) == 3.0  # restaurado a activado


def test_probe_toggle_unsupported_returns_none() -> None:
    cap = FakeCapture({AUTO_EXPOSURE: 1.0}, supported=set())
    assert probe_toggle(cap, AUTO_EXPOSURE, [(1.0, 0.0)]) is None


def test_detect_controls_only_returns_responding_controls() -> None:
    cap = FakeCapture(
        {BRIGHTNESS: 0.0, CONTRAST: 32.0, FOCUS: 10.0},
        supported={BRIGHTNESS},
    )
    detected = detect_controls(cap, specs_by_name("brightness", "contrast", "focus"))
    assert [control.name for control in detected] == ["brightness"]
    assert detected[0].range_source == "detectado"
    assert cap.values == {BRIGHTNESS: 0.0, CONTRAST: 32.0, FOCUS: 10.0}


def test_detect_controls_disables_auto_mode_to_probe_manual_control() -> None:
    cap = FakeCapture(
        {AUTO_EXPOSURE: 1.0, EXPOSURE: -6.0},
        supported={AUTO_EXPOSURE, EXPOSURE},
        blocked_by={EXPOSURE: (AUTO_EXPOSURE, 1.0)},
    )
    detected = detect_controls(cap, specs_by_name("auto_exposure", "exposure"))
    names = {control.name: control for control in detected}
    assert set(names) == {"auto_exposure", "exposure"}
    assert names["auto_exposure"].is_toggle
    assert names["auto_exposure"].is_on(cap.get(AUTO_EXPOSURE))
    assert cap.get(AUTO_EXPOSURE) == 1.0  # modo auto restaurado
    assert cap.get(EXPOSURE) == -6.0


def test_detect_controls_widens_search_to_current_value() -> None:
    # Driver sin límites: el rango es el de búsqueda, ampliado con el valor actual.
    cap = FakeCapture({BRIGHTNESS: 400.0}, supported={BRIGHTNESS})
    (control,) = detect_controls(cap, specs_by_name("brightness"))
    assert (control.minimum, control.maximum) == (-255, 400)
    assert control.range_source == "detectado"
    assert cap.get(BRIGHTNESS) == 400.0


def test_detect_controls_falls_back_to_widened_default_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(camera, "find_range", lambda *args: None)  # búsqueda no fiable
    cap = FakeCapture({BRIGHTNESS: 400.0}, supported={BRIGHTNESS})
    (control,) = detect_controls(cap, specs_by_name("brightness"))
    assert (control.minimum, control.maximum) == (-64, 400)
    assert control.range_source == "por defecto"


def test_detect_controls_uses_external_ranges() -> None:
    cap = FakeCapture({BRIGHTNESS: 0.0}, supported={BRIGHTNESS})
    (control,) = detect_controls(
        cap, specs_by_name("brightness"), ranges={"brightness": (-64, 64, 1)}
    )
    assert (control.minimum, control.maximum, control.step) == (-64, 64, 1)
    assert control.range_source == "v4l2-ctl"


def test_detect_controls_with_get_errors_does_not_raise() -> None:
    class BrokenCapture(FakeCapture):
        def get(self, prop_id: int) -> float:
            raise cv2.error("driver roto")

    cap = BrokenCapture({}, supported=set())
    assert detect_controls(cap, default_specs("Windows")) == []


# ------------------------------------------------------------- v4l2 / scan

V4L2_OUTPUT = "\n".join(
    [
        "User Controls",
        "",
        "    brightness 0x00980900 (int)    : min=-64 max=64 step=1 default=0 value=0",
        "      contrast 0x00980901 (int)    : min=0 max=95 step=1 default=32 value=32",
        "  white_balance_automatic 0x0098090c (bool)   : default=1 value=1",
        "  white_balance_temperature 0x0098091a (int)    : min=2800 max=6500 step=10"
        " default=4600 value=4600 flags=inactive",
        "",
        "Camera Controls",
        "",
        "  auto_exposure 0x009a0901 (menu)   : min=0 max=3 default=3 value=3",
        "  exposure_time_absolute 0x009a0902 (int)    : min=1 max=5000 step=1"
        " default=157 value=157 flags=inactive",
    ]
)


def test_parse_v4l2_ctrls() -> None:
    controls = parse_v4l2_ctrls(V4L2_OUTPUT)
    assert controls["brightness"] == {
        "type": "int",
        "min": -64,
        "max": 64,
        "step": 1,
        "default": 0,
        "value": 0,
    }
    assert controls["auto_exposure"]["type"] == "menu"


def test_ranges_from_v4l2_maps_names() -> None:
    ranges = ranges_from_v4l2(parse_v4l2_ctrls(V4L2_OUTPUT), default_specs("Linux"))
    assert ranges == {
        "brightness": (-64, 64, 1),
        "contrast": (0, 95, 1),
        "exposure": (1, 5000, 1),
        "wb_temperature": (2800, 6500, 10),
    }


def test_list_cameras_probes_indices_and_releases() -> None:
    created: list[FakeCapture] = []

    def factory(index: int, backend: int) -> FakeCapture:
        cap = FakeCapture({}, set(), opened=index in (0, 2))
        created.append(cap)
        return cap

    assert list_cameras(cv2.CAP_DSHOW, max_index=5, factory=factory) == [0, 2]
    assert len(created) == 5
    assert all(cap.released for cap in created)


# ---------------------------------------------------------- frame_to_qimage


@pytest.mark.parametrize(
    ("shape", "pixel"),
    [
        ((4, 6), (10, 20, 30)),  # gris: el valor se repite en los 3 canales
        ((4, 6, 1), (10, 20, 30)),
        ((4, 6, 3), (10, 20, 30)),
        ((4, 6, 4), (10, 20, 30)),
    ],
)
def test_frame_to_qimage_channels(shape: tuple[int, ...], pixel: tuple[int, int, int]) -> None:
    frame = np.zeros(shape, dtype=np.uint8)
    blue, green, red = pixel
    if len(shape) == 2 or shape[2] == 1:
        frame[...] = 77
        expected = (77, 77, 77)
    else:
        frame[..., 0], frame[..., 1], frame[..., 2] = blue, green, red
        if shape[2] == 4:
            frame[..., 3] = 255
        expected = (red, green, blue)
    image = frame_to_qimage(frame)
    assert (image.width(), image.height()) == (6, 4)
    color = image.pixelColor(5, 3)
    assert (color.red(), color.green(), color.blue()) == expected


# ------------------------------------------------- aplicar valores guardados


def test_apply_values_counts_only_real_rejections() -> None:
    specs = specs_by_name("brightness", "contrast", "auto_exposure")
    cap = FakeCapture(
        {BRIGHTNESS: 10.0, CONTRAST: 10.0, AUTO_EXPOSURE: 1.0},
        supported={BRIGHTNESS, AUTO_EXPOSURE},
    )
    worker = CameraWorker(0, cv2.CAP_DSHOW, specs)
    worker._cap = cap
    worker._controls = {control.name: control for control in detect_controls(cap, specs)}
    # Contraste se registra como detectado aunque el driver lo ignore.
    worker._controls["contrast"] = DetectedControl(specs_by_name("contrast")[0], 0, 255)
    skipped = worker._apply_values(
        {
            "brightness": 128.4,  # no entero: se redondea a 128 y se aplica bien
            "contrast": 50.0,  # el driver lo ignora: cuenta como rechazado
            "auto_exposure": False,
            "zoom": 3.0,  # no existe en esta cámara: cuenta como omitido
        }
    )
    assert cap.get(BRIGHTNESS) == 128.0
    assert skipped == 2


# ------------------------------------------- modo automático de solo escritura


class WriteOnlyAutoCapture(FakeCapture):
    """Como la TE-9072 con DirectShow.

    ``get(AUTO_EXPOSURE)`` siempre devuelve -1, pero ``set`` sí cambia el
    modo. Con el modo auto (1) la exposición manual está bloqueada; si
    ``manual_on_exposure`` es ``True``, escribir la exposición pasa el driver
    a manual (como hace DirectShow).
    """

    def __init__(self, manual_on_exposure: bool) -> None:
        super().__init__(
            {AUTO_EXPOSURE: 1.0, EXPOSURE: -6.0},
            supported={AUTO_EXPOSURE, EXPOSURE},
            blocked_by={EXPOSURE: (AUTO_EXPOSURE, 1.0)},
        )
        self.manual_on_exposure = manual_on_exposure

    def get(self, prop_id: int) -> float:
        return -1.0 if prop_id == AUTO_EXPOSURE else super().get(prop_id)

    def set(self, prop_id: int, value: float) -> bool:
        if prop_id == EXPOSURE and self.manual_on_exposure:
            self.values[AUTO_EXPOSURE] = 0.0
        return super().set(prop_id, value)


def test_detect_controls_adds_write_only_auto_mode_and_leaves_it_on() -> None:
    cap = WriteOnlyAutoCapture(manual_on_exposure=True)
    detected = {c.name: c for c in detect_controls(cap, specs_by_name("auto_exposure", "exposure"))}
    assert set(detected) == {"auto_exposure", "exposure"}
    auto = detected["auto_exposure"]
    assert auto.readable is False
    assert detected["exposure"].readable is True
    assert (auto.on_value, auto.off_value) == (1.0, 0.0)
    last_auto_set = [value for prop, value in cap.set_calls if prop == AUTO_EXPOSURE][-1]
    assert last_auto_set == auto.on_value
    assert cap.values[AUTO_EXPOSURE] == 1.0  # la cámara queda en automático
    assert cap.get(EXPOSURE) == -6.0


def test_write_only_toggle_needs_a_detected_manual_control() -> None:
    cap = WriteOnlyAutoCapture(manual_on_exposure=True)
    assert detect_controls(cap, specs_by_name("auto_exposure")) == []


def test_set_control_turns_off_write_only_auto_mode() -> None:
    specs = specs_by_name("auto_exposure", "exposure")
    cap = WriteOnlyAutoCapture(manual_on_exposure=True)
    controls = detect_controls(cap, specs)
    cap.manual_on_exposure = False  # ahora solo funciona si se apaga el modo auto
    worker = CameraWorker(0, cv2.CAP_DSHOW, specs)
    worker._cap = cap
    worker._controls = {control.name: control for control in controls}
    worker._write_only_on = {"auto_exposure": True}
    cap.set_calls.clear()

    assert worker._set_control("exposure", -8.0, report=False) is True
    assert cap.set_calls[0] == (AUTO_EXPOSURE, 0.0)
    assert cap.get(EXPOSURE) == -8.0
    assert worker._write_only_on["auto_exposure"] is False
    assert worker._read_raw_values()["auto_exposure"] == 0.0  # estado conocido

    assert worker._set_control("auto_exposure", True, report=False) is True
    assert cap.values[AUTO_EXPOSURE] == 1.0
    assert worker._read_values()["auto_exposure"] is True


# ------------------------------------------------------- imagen congelada


def test_frozen_detector_needs_identical_frames_for_timeout() -> None:
    detector = FrozenFrameDetector(timeout=3.0)
    still = np.full((48, 64, 3), 40, dtype=np.uint8)
    assert detector.update(still, 0.0) is False
    assert detector.update(still.copy(), 2.9) is False
    assert detector.update(still.copy(), 3.1) is True


def numbered_frame(number: int) -> np.ndarray:
    """Frame negro distinto para cada ``number`` (el cambio cae en el submuestreo)."""
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    frame[8, 8] = number
    return frame


def test_frozen_detector_resets_when_frames_change() -> None:
    detector = FrozenFrameDetector(timeout=3.0)
    detector.update(numbered_frame(0), 0.0)
    assert detector.update(numbered_frame(0), 5.0) is True
    # Un segundo frame distinto aún encaja en "2 imágenes alternas"…
    assert detector.update(numbered_frame(1), 5.1) is True
    # …un tercero ya es imagen en movimiento: se limpia el aviso.
    assert detector.update(numbered_frame(2), 5.2) is False
    assert detector.update(numbered_frame(2), 7.0) is False
    assert detector.update(numbered_frame(2), 8.3) is True


def test_frozen_detector_detects_two_alternating_frames() -> None:
    # Como DirectShow tras desenchufar: dos imágenes negras alternas, 1 por segundo.
    detector = FrozenFrameDetector(timeout=3.0)
    results = [detector.update(numbered_frame(t % 2), float(t)) for t in range(6)]
    assert results == [False, False, False, False, True, True]


def test_frozen_detector_live_video_never_frozen() -> None:
    detector = FrozenFrameDetector(timeout=3.0)
    assert not any(detector.update(numbered_frame(i % 200), i * 0.05) for i in range(200))


def test_frozen_detector_format_change_is_not_frozen() -> None:
    # Con una sola imagen admitida se comprueba que la forma entra en la huella.
    detector = FrozenFrameDetector(timeout=3.0, max_distinct=1)
    # Negros y con el mismo número de bytes, pero de distinto tamaño.
    small = np.zeros((48, 64, 3), dtype=np.uint8)
    rotated = np.zeros((64, 48, 3), dtype=np.uint8)
    detector.update(small, 0.0)
    assert detector.update(small, 2.9) is False
    assert detector.update(rotated, 3.5) is False
    assert detector.update(np.zeros((96, 128, 3), dtype=np.uint8), 4.0) is False
    assert detector.update(np.zeros((96, 128, 3), dtype=np.uint8), 6.0) is False


def test_set_control_write_only_rejected_keeps_known_state() -> None:
    class RejectingCapture(WriteOnlyAutoCapture):
        def set(self, prop_id: int, value: float) -> bool:
            if prop_id == AUTO_EXPOSURE:
                self.set_calls.append((prop_id, value))
                return False
            return super().set(prop_id, value)

    specs = specs_by_name("auto_exposure", "exposure")
    cap = RejectingCapture(manual_on_exposure=True)
    worker = CameraWorker(0, cv2.CAP_DSHOW, specs)
    worker._cap = cap
    worker._controls = {
        "auto_exposure": DetectedControl(specs[0], readable=False),
        "exposure": DetectedControl(specs[1], -13, 0),
    }
    worker._write_only_on = {"auto_exposure": True}
    assert worker._set_control("auto_exposure", False, report=False) is False
    assert worker._write_only_on["auto_exposure"] is True
    assert worker._read_values()["auto_exposure"] is True


# ------------------------------------------------------ rango real (set)


def test_find_range_with_driver_that_rejects_out_of_range() -> None:
    cap = FakeCapture(
        {CONTRAST: 32.0}, supported={CONTRAST}, ranges={CONTRAST: (0, 95)}, reject_out_of_range=True
    )
    assert find_range(cap, CONTRAST, 0, 511) == (0, 95)
    assert cap.get(CONTRAST) == 32.0


def test_find_range_with_negative_range_rejecting() -> None:
    cap = FakeCapture(
        {BRIGHTNESS: 0.0},
        supported={BRIGHTNESS},
        ranges={BRIGHTNESS: (-64, 64)},
        reject_out_of_range=True,
    )
    assert find_range(cap, BRIGHTNESS, -255, 255) == (-64, 64)
    assert cap.get(BRIGHTNESS) == 0.0


def test_find_range_with_driver_that_clamps() -> None:
    cap = FakeCapture({CONTRAST: 32.0}, supported={CONTRAST}, ranges={CONTRAST: (0, 95)})
    assert find_range(cap, CONTRAST, 0, 511) == (0, 95)
    assert cap.get(CONTRAST) == 32.0


def test_find_range_with_driver_that_changes_nothing() -> None:
    cap = FakeCapture({CONTRAST: 32.0}, supported=set())
    assert find_range(cap, CONTRAST, 0, 511) is None
    assert cap.get(CONTRAST) == 32.0
    assert detect_controls(cap, specs_by_name("contrast")) == []


@pytest.mark.parametrize("reject", [True, False])
def test_detect_controls_finds_real_ranges(reject: bool) -> None:
    real = {CONTRAST: (0, 95), SHARPNESS: (1, 7), FOCUS: (0, 1023)}
    original = {CONTRAST: 32.0, SHARPNESS: 4.0, FOCUS: 300.0}
    cap = FakeCapture(dict(original), supported=set(real), ranges=real, reject_out_of_range=reject)
    specs = specs_by_name("contrast", "sharpness", "focus")
    detected = {c.name: c for c in detect_controls(cap, specs)}
    assert (detected["contrast"].minimum, detected["contrast"].maximum) == (0, 95)
    assert (detected["sharpness"].minimum, detected["sharpness"].maximum) == (1, 7)
    assert (detected["focus"].minimum, detected["focus"].maximum) == (0, 1023)
    assert {c.range_source for c in detected.values()} == {"detectado"}
    assert cap.values == original


def test_detect_controls_respects_external_ranges_without_searching() -> None:
    cap = FakeCapture(
        {CONTRAST: 32.0}, supported={CONTRAST}, ranges={CONTRAST: (0, 95)}, reject_out_of_range=True
    )
    (control,) = detect_controls(cap, specs_by_name("contrast"), ranges={"contrast": (0, 100, 1)})
    assert (control.minimum, control.maximum, control.range_source) == (0, 100, "v4l2-ctl")


def test_range_search_runs_before_write_only_auto_mode_is_reenabled() -> None:
    cap = WriteOnlyAutoCapture(manual_on_exposure=True)
    cap.ranges = {EXPOSURE: (-11, -2)}
    cap.reject_out_of_range = True
    detected = {c.name: c for c in detect_controls(cap, specs_by_name("auto_exposure", "exposure"))}
    assert (detected["exposure"].minimum, detected["exposure"].maximum) == (-11, -2)
    assert cap.set_calls[-1] == (AUTO_EXPOSURE, 1.0)  # lo último es reactivar el auto
    assert cap.get(EXPOSURE) == -6.0


def max_range_sets(low: int, high: int, step: int) -> int:
    """Cota de ``set`` de ``find_range``: extremo + bisección por lado, y restaurar."""
    per_side = 1 + 2 * math.ceil(math.log2(max(2, (high - low) // step + 1)))
    return 2 * per_side + 1


@pytest.mark.parametrize("step", [2, 3, 5])
@pytest.mark.parametrize(("high", "real_high"), [(5, 3), (11, 10), (100, 37), (1000, 999)])
def test_find_range_with_step_terminates_with_correct_limit(
    step: int, high: int, real_high: int
) -> None:
    cap = FakeCapture(
        {CONTRAST: 0.0},
        supported={CONTRAST},
        ranges={CONTRAST: (0, real_high)},
        reject_out_of_range=True,
    )
    result = find_range(cap, CONTRAST, 0, high, step)
    # El máximo es el último punto de la rejilla del mínimo (0) dentro del rango real.
    expected_high = (real_high // step) * step
    if expected_high == 0:
        assert result is None
    else:
        assert result == (0, expected_high)
    assert len(cap.set_calls) <= max_range_sets(0, high, step)
    assert cap.get(CONTRAST) == 0.0


def test_find_range_with_step_upper_on_grid_of_minimum() -> None:
    # Original 7 (fuera de la rejilla 0, 3, 6…): el máximo usa la rejilla del mínimo.
    cap = FakeCapture(
        {CONTRAST: 7.0}, supported={CONTRAST}, ranges={CONTRAST: (1, 20)}, reject_out_of_range=True
    )
    minimum, maximum = find_range(cap, CONTRAST, 0, 100, 3) or (None, None)
    assert minimum == 1
    assert maximum == 19
    assert clamp_to_range(maximum, minimum, maximum, 3) == maximum
    assert cap.get(CONTRAST) == 7.0


@pytest.mark.parametrize("original", [0.0, 95.0])
def test_find_range_original_at_an_extreme(original: float) -> None:
    cap = FakeCapture(
        {CONTRAST: original},
        supported={CONTRAST},
        ranges={CONTRAST: (0, 95)},
        reject_out_of_range=True,
    )
    assert find_range(cap, CONTRAST, 0, 511) == (0, 95)
    assert cap.get(CONTRAST) == original


def test_find_range_clamp_to_original_value() -> None:
    # Original en el máximo real: al pedir 255 el driver recorta a 7 == original.
    cap = FakeCapture({SHARPNESS: 7.0}, supported={SHARPNESS}, ranges={SHARPNESS: (1, 7)})
    assert find_range(cap, SHARPNESS, 0, 255) == (1, 7)
    assert cap.get(SHARPNESS) == 7.0
    assert len(cap.set_calls) <= max_range_sets(0, 255, 1)


def test_find_range_with_non_integer_value() -> None:
    cap = FakeCapture(
        {CONTRAST: 32.5},
        supported={CONTRAST},
        ranges={CONTRAST: (0, 95)},
        reject_out_of_range=True,
    )
    assert find_range(cap, CONTRAST, 0, 511) == (0, 95)
    assert cap.get(CONTRAST) == 32.5


def test_find_range_bounded_set_calls_for_wide_search() -> None:
    cap = FakeCapture(
        {cv2.CAP_PROP_WB_TEMPERATURE: 4600.0},
        supported={cv2.CAP_PROP_WB_TEMPERATURE},
        ranges={cv2.CAP_PROP_WB_TEMPERATURE: (2800, 6500)},
        reject_out_of_range=True,
    )
    assert find_range(cap, cv2.CAP_PROP_WB_TEMPERATURE, 1000, 10000) == (2800, 6500)
    assert len(cap.set_calls) <= max_range_sets(1000, 10000, 1)
    assert len(cap.set_calls) <= 2 * MAX_RANGE_PROBES + 3


# ------------------------------------------------------ salud de la cámara


class LosableCapture(FakeCapture):
    """FakeCapture que puede "desenchufarse": get da -1 y set devuelve False."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.lost = False
        self.reads = 0
        self.lose_after_reads: int | None = None

    def get(self, prop_id: int) -> float:
        return -1.0 if self.lost else super().get(prop_id)

    def set(self, prop_id: int, value: float) -> bool:
        if self.lost:
            self.set_calls.append((prop_id, value))
            return False
        return super().set(prop_id, value)

    def read(self) -> tuple[bool, np.ndarray]:
        self.reads += 1
        if self.lose_after_reads is not None and self.reads > self.lose_after_reads:
            self.lost = True
        return True, numbered_frame(self.reads % 2 if self.lost else self.reads % 250)


def test_camera_lost_when_all_controls_read_minus_one_and_set_fails() -> None:
    cap = LosableCapture({BRIGHTNESS: 0.0, CONTRAST: 32.0}, supported={BRIGHTNESS, CONTRAST})
    last_good = {BRIGHTNESS: 0.0, CONTRAST: 32.0}
    assert camera_lost(cap, last_good) is False
    cap.lost = True
    assert camera_lost(cap, last_good) is True


def test_camera_not_lost_with_one_legit_minus_one() -> None:
    cap = FakeCapture({BRIGHTNESS: -1.0, CONTRAST: 32.0}, supported={BRIGHTNESS, CONTRAST})
    assert camera_lost(cap, {BRIGHTNESS: -1.0, CONTRAST: 32.0}) is False
    assert cap.set_calls == []  # no hace falta escribir nada


def test_camera_not_lost_if_all_minus_one_but_set_works() -> None:
    cap = FakeCapture({BRIGHTNESS: -1.0, CONTRAST: -1.0}, supported={BRIGHTNESS, CONTRAST})
    assert camera_lost(cap, {BRIGHTNESS: -1.0, CONTRAST: -1.0}) is False
    assert cap.values == {BRIGHTNESS: -1.0, CONTRAST: -1.0}  # escribió el mismo valor


def test_camera_lost_needs_readable_sliders() -> None:
    cap = LosableCapture({}, supported=set())
    cap.lost = True
    assert camera_lost(cap, {}) is False


def test_slow_reads_sustained_mean_lost() -> None:
    detector = SlowReadDetector(threshold=0.8, timeout=3.0)
    # Lecturas de 1 s seguidas, como DirectShow tras desenchufar.
    results = [detector.update(1.0, float(t)) for t in range(1, 6)]
    assert results == [False, False, False, True, True]


def test_slow_reads_occasional_are_ignored() -> None:
    detector = SlowReadDetector(threshold=0.8, timeout=3.0)
    now = 0.0
    for i in range(100):
        duration = 1.0 if i % 3 == 0 else 0.08  # una lenta de cada tres
        now += duration
        assert detector.update(duration, now) is False


def test_worker_emits_disconnected_when_controls_are_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cap = LosableCapture(
        {BRIGHTNESS: 0.0, CONTRAST: 32.0},
        supported={BRIGHTNESS, CONTRAST},
        ranges={BRIGHTNESS: (-64, 64), CONTRAST: (0, 95)},
        reject_out_of_range=True,
    )
    cap.lose_after_reads = 20
    monkeypatch.setattr(camera.cv2, "VideoCapture", lambda index, backend: cap)
    worker = CameraWorker(0, cv2.CAP_DSHOW, specs_by_name("brightness", "contrast"))
    worker.VALUES_INTERVAL = 0.0  # comprobación de salud en cada vuelta
    disconnected: list[str] = []
    values: list[dict[str, float]] = []
    worker.disconnected.connect(disconnected.append)
    worker.values_updated.connect(values.append)
    worker.run()  # en este hilo: termina sola al detectar la pérdida
    assert disconnected == [CameraWorker.LOST_TEXT]
    assert cap.released
    assert cap.reads <= 22
    assert all(v != -1.0 for batch in values for v in batch.values())


def test_frozen_detector_two_images_switching_every_second() -> None:
    # Caso del log real a ~16 fps: la imagen cambia entre A y B cada segundo.
    detector = FrozenFrameDetector(timeout=3.0)
    results = []
    for tick in range(96):
        when = tick / 16
        results.append((when, detector.update(numbered_frame(int(when) % 2), when)))
    assert not any(frozen for when, frozen in results if when <= 3.0)
    assert all(frozen for when, frozen in results if when > 3.1)


class SlowCapture(LosableCapture):
    """Lecturas lentas (como una exposición larga); se detiene sola tras N lecturas."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.worker: CameraWorker | None = None
        self.stop_after = 40

    def read(self) -> tuple[bool, np.ndarray]:
        time.sleep(0.01)
        if self.worker is not None and self.reads >= self.stop_after:
            self.worker.stop()
        return super().read()


def run_slow_worker(
    monkeypatch: pytest.MonkeyPatch, cap: SlowCapture, specs: list[ControlSpec]
) -> list[str]:
    monkeypatch.setattr(camera.cv2, "VideoCapture", lambda index, backend: cap)
    worker = CameraWorker(0, cv2.CAP_DSHOW, specs)
    worker.SLOW_READ_SECONDS = 0.005  # cada lectura (10 ms) cuenta como lenta
    worker.SLOW_READ_TIMEOUT = 0.05
    cap.worker = worker
    disconnected: list[str] = []
    worker.disconnected.connect(disconnected.append)
    worker.run()
    return disconnected


def test_slow_reads_with_healthy_controls_do_not_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cap = SlowCapture(
        {BRIGHTNESS: 0.0, CONTRAST: 32.0},
        supported={BRIGHTNESS, CONTRAST},
        ranges={BRIGHTNESS: (-64, 64), CONTRAST: (0, 95)},
        reject_out_of_range=True,
    )
    assert run_slow_worker(monkeypatch, cap, specs_by_name("brightness", "contrast")) == []
    assert cap.reads >= cap.stop_after  # terminó por stop(), no por desconexión


def test_slow_reads_without_readable_sliders_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cap = SlowCapture({}, supported=set())  # ningún control detectado
    disconnected = run_slow_worker(monkeypatch, cap, specs_by_name("brightness", "contrast"))
    assert len(disconnected) == 1
    assert "lectura tarda" in disconnected[0]
    assert cap.reads < cap.stop_after


# ------------------------------------------------------------ FOURCC / MJPG

FOURCC = cv2.CAP_PROP_FOURCC
WIDTH, HEIGHT = cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (float(cv2.VideoWriter_fourcc(*"MJPG")), "MJPG"),
        (float(cv2.VideoWriter_fourcc(*"YUY2")), "YUY2"),
        (0.0, ""),
        (-1.0, ""),
        (None, ""),
        (math.nan, ""),
        (math.inf, ""),
        (-math.inf, ""),
        (float(0x01020304), "????"),
        (float(ord("M") | ord("J") << 8 | 0x7F << 16 | ord("G") << 24), "MJ?G"),
    ],
)
def test_decode_fourcc(value: float | None, expected: str) -> None:
    assert decode_fourcc(value) == expected


def format_worker(cap: FakeCapture) -> CameraWorker:
    worker = CameraWorker(0, cv2.CAP_DSHOW, [])
    worker._cap = cap
    return worker


def test_apply_format_sets_fourcc_before_size() -> None:
    yuy2 = float(cv2.VideoWriter_fourcc(*"YUY2"))
    cap = FakeCapture(
        {WIDTH: 640.0, HEIGHT: 480.0, cv2.CAP_PROP_FPS: 30.0, FOURCC: yuy2},
        supported={WIDTH, HEIGHT, FOURCC},
    )
    worker = format_worker(cap)
    applied: list[tuple[int, int, float, str]] = []
    worker.format_applied.connect(lambda *args: applied.append(args))
    worker._apply_format(1280, 720, 0.0, "MJPG")
    props = [prop for prop, _ in cap.set_calls]
    assert props[:3] == [FOURCC, WIDTH, HEIGHT]  # el códec va primero (DirectShow)
    assert applied == [(1280, 720, 30.0, "MJPG")]


def test_apply_format_without_codec_does_not_touch_fourcc() -> None:
    cap = FakeCapture({WIDTH: 640.0, HEIGHT: 480.0}, supported={WIDTH, HEIGHT})
    format_worker(cap)._apply_format(1280, 720, 30.0, None)
    assert FOURCC not in [prop for prop, _ in cap.set_calls]


def collect_messages(worker: CameraWorker) -> list[str]:
    messages: list[str] = []
    worker.message.connect(messages.append)
    return messages


def test_format_command_warns_if_codec_rejected() -> None:
    yuy2 = float(cv2.VideoWriter_fourcc(*"YUY2"))
    cap = FakeCapture({WIDTH: 1280.0, HEIGHT: 720.0, FOURCC: yuy2}, supported={WIDTH, HEIGHT})
    worker = format_worker(cap)
    messages = collect_messages(worker)
    worker._execute("format", (1280, 720, 0.0, "MJPG"))
    assert messages == ["Se pidió el códec MJPG; la cámara usa YUY2."]


def test_format_warning_mentions_size_and_codec() -> None:
    yuy2 = float(cv2.VideoWriter_fourcc(*"YUY2"))
    cap = FakeCapture({WIDTH: 640.0, HEIGHT: 480.0, FOURCC: yuy2}, supported=set())
    worker = format_worker(cap)
    messages = collect_messages(worker)
    worker._execute("format", (1280, 720, 0.0, "MJPG"))
    assert messages == [
        "Se pidió 1280x720; la cámara aceptó 640x480. Se pidió el códec MJPG; la cámara usa YUY2."
    ]


def test_apply_message_keeps_codec_warning() -> None:
    yuy2 = float(cv2.VideoWriter_fourcc(*"YUY2"))
    cap = FakeCapture(
        {WIDTH: 640.0, HEIGHT: 480.0, cv2.CAP_PROP_FPS: 30.0, FOURCC: yuy2},
        supported={WIDTH, HEIGHT},
    )
    worker = format_worker(cap)
    messages = collect_messages(worker)
    worker._execute("apply", (CameraSettings(1280, 720, 30.0, {}, "MJPG"),))
    assert messages == [
        "Configuración cargada y aplicada. Se pidió el códec MJPG; la cámara usa YUY2."
    ]


def test_apply_message_without_warnings() -> None:
    cap = FakeCapture({WIDTH: 640.0, HEIGHT: 480.0, cv2.CAP_PROP_FPS: 30.0}, {WIDTH, HEIGHT})
    worker = format_worker(cap)
    messages = collect_messages(worker)
    worker._execute("apply", (CameraSettings(1280, 720, 30.0, {}, None),))
    assert messages == ["Configuración cargada y aplicada."]


def test_format_matches_considers_codec() -> None:
    yuy2 = float(cv2.VideoWriter_fourcc(*"YUY2"))
    cap = FakeCapture({WIDTH: 1280.0, HEIGHT: 720.0, cv2.CAP_PROP_FPS: 30.0, FOURCC: yuy2}, set())
    worker = format_worker(cap)
    assert worker._format_matches(CameraSettings(1280, 720, 30.0, {}, None)) is True
    assert worker._format_matches(CameraSettings(1280, 720, 30.0, {}, "YUY2")) is True
    assert worker._format_matches(CameraSettings(1280, 720, 30.0, {}, "MJPG")) is False
