"""Tests de la lógica pura del watchdog de frames (sin ventana ni cámara)."""

from __future__ import annotations

from app.camera import DetectedControl, default_specs
from app.ui import (
    AFTER_BUSY_GRACE,
    BUSY_FRAME_TIMEOUT,
    FRAME_TIMEOUT,
    frames_stalled,
    merge_good_values,
    reconnect_delay_ms,
)


def test_stalls_after_frame_timeout_without_commands() -> None:
    assert frames_stalled(10.0 + FRAME_TIMEOUT - 0.1, 10.0, "", 0.0) is False
    assert frames_stalled(10.0 + FRAME_TIMEOUT + 0.1, 10.0, "", 0.0) is True


def test_slow_command_uses_busy_limit_from_its_start() -> None:
    # Último frame en t=10, la orden empieza en t=12.
    assert frames_stalled(12.0 + FRAME_TIMEOUT + 1, 10.0, "reset", 12.0) is False
    assert frames_stalled(12.0 + BUSY_FRAME_TIMEOUT - 0.1, 10.0, "format", 12.0) is False
    assert frames_stalled(12.0 + BUSY_FRAME_TIMEOUT + 0.1, 10.0, "format", 12.0) is True


def test_driver_panel_never_stalls() -> None:
    assert frames_stalled(10_000.0, 10.0, "driver", 12.0) is False


def test_grace_after_slow_command_ends() -> None:
    # La orden terminó en t=20; el último frame fue en t=10.
    limit = 20.0 + AFTER_BUSY_GRACE + FRAME_TIMEOUT
    assert frames_stalled(limit - 0.1, 10.0, "", 20.0) is False
    assert frames_stalled(limit + 0.1, 10.0, "", 20.0) is True
    # Un frame nuevo posterior manda sobre la gracia.
    assert frames_stalled(limit + 0.1, limit - 1.0, "", 20.0) is False


def ui_controls() -> dict[str, DetectedControl]:
    specs = {spec.name: spec for spec in default_specs("Windows")}
    return {
        "brightness": DetectedControl(specs["brightness"], -64, 64),
        "contrast": DetectedControl(specs["contrast"], 0, 95),
        "auto_exposure": DetectedControl(specs["auto_exposure"], readable=False),
    }


def test_merge_good_values_discards_lost_minus_one_readings() -> None:
    controls = ui_controls()
    defaults: dict[str, float | bool] = {"brightness": 0.0, "contrast": 32.0}
    good = merge_good_values({}, {"brightness": 10.0, "contrast": 40.0}, controls, defaults)
    # Pérdida parcial: solo el contraste lee -1; se conserva su último valor.
    good = merge_good_values(good, {"brightness": 12.0, "contrast": -1.0}, controls, defaults)
    assert good == {"brightness": 12.0, "contrast": 40.0}
    # Pérdida total: no cambia nada.
    lost = {"brightness": -1.0, "contrast": -1.0, "auto_exposure": 1.0}
    assert merge_good_values(good, lost, controls, defaults) == {**good, "auto_exposure": 1.0}


def test_merge_good_values_keeps_minus_one_if_it_was_the_default() -> None:
    controls = ui_controls()
    defaults: dict[str, float | bool] = {"brightness": -1.0, "contrast": 32.0}
    good = merge_good_values({}, {"brightness": -1.0, "contrast": 32.0}, controls, defaults)
    assert good == {"brightness": -1.0, "contrast": 32.0}


def test_reconnect_delay_grows_and_caps() -> None:
    delays = [reconnect_delay_ms(losses) for losses in range(0, 8)]
    assert delays == [2000, 2000, 4000, 8000, 16000, 30000, 30000, 30000]
    assert reconnect_delay_ms(1000) == 30000
