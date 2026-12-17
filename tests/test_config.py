"""Tests de guardado y carga de la configuración."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import (
    CameraSettings,
    ConfigError,
    camera_key,
    is_valid_fourcc,
    load_all,
    load_camera_settings,
    save_camera_settings,
)


def test_save_and_load_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    settings = CameraSettings(1280, 720, 30.0, {"brightness": 140.0, "auto_exposure": False})
    save_camera_settings(camera_key("DirectShow", 0), settings, path)
    assert load_camera_settings("DirectShow:0", path) == settings


def test_save_keeps_other_cameras(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    save_camera_settings("DirectShow:0", CameraSettings(640, 480, 30.0, {"gain": 1.0}), path)
    save_camera_settings("DirectShow:1", CameraSettings(1920, 1080, 15.0), path)
    save_camera_settings("DirectShow:0", CameraSettings(800, 600, 25.0), path)
    data = load_all(path)
    assert set(data) == {"DirectShow:0", "DirectShow:1"}
    assert data["DirectShow:0"].width == 800
    assert data["DirectShow:1"].fps == 15.0


def test_missing_file_returns_none(tmp_path: Path) -> None:
    assert load_camera_settings("DirectShow:0", tmp_path / "no-existe.json") is None
    assert load_all(tmp_path / "no-existe.json") == {}


def test_corrupt_file_raises_config_error(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{esto no es json", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_camera_settings("DirectShow:0", path)
    with pytest.raises(ConfigError):
        save_camera_settings("DirectShow:0", CameraSettings(), path)
    assert path.read_text(encoding="utf-8") == "{esto no es json"  # no se pisa


def test_invalid_values_are_ignored(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "V4L2:0": {
                    "width": "grande",
                    "height": -5,
                    "fps": 30,
                    "controls": {"brightness": 10, "zoom": "x", "autofocus": True},
                },
                "V4L2:1": "basura",
            }
        ),
        encoding="utf-8",
    )
    data = load_all(path)
    assert set(data) == {"V4L2:0"}
    assert data["V4L2:0"] == CameraSettings(
        None, None, 30.0, {"brightness": 10.0, "autofocus": True}
    )


def test_file_is_utf8_json(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "config.json"
    save_camera_settings("Cámara:0", CameraSettings(640, 480, 30.0), path)
    assert json.loads(path.read_text(encoding="utf-8"))["Cámara:0"]["width"] == 640


def test_fourcc_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    settings = CameraSettings(1280, 720, 30.0, {"brightness": 0.0}, "MJPG")
    save_camera_settings("DirectShow:0", settings, path)
    assert load_camera_settings("DirectShow:0", path) == settings
    assert json.loads(path.read_text(encoding="utf-8"))["DirectShow:0"]["fourcc"] == "MJPG"


def test_old_json_without_fourcc_still_loads(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"DirectShow:0": {"width": 640, "height": 480, "fps": 30, "controls": {}}}),
        encoding="utf-8",
    )
    settings = load_camera_settings("DirectShow:0", path)
    assert settings == CameraSettings(640, 480, 30.0, {}, None)


@pytest.mark.parametrize("bad", ["MJPEG", "MJP", "", 1196444237, None, "MJ\x01G", "ñjpg", ["M"]])
def test_invalid_fourcc_in_json_is_ignored(tmp_path: Path, bad: object) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"V4L2:0": {"width": 640, "fourcc": bad}}), encoding="utf-8")
    assert load_all(path)["V4L2:0"].fourcc is None


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ("MJPG", True),
        ("YUY2", True),
        ("H264", True),
        ("mjpg", True),
        ("MJPEG", False),
        ("MJ\x01G", False),
        ("ñjpg", False),
        (None, False),
        (1234, False),
    ],
)
def test_is_valid_fourcc(value: object, valid: bool) -> None:
    assert is_valid_fourcc(value) is valid


def test_settings_reject_invalid_fourcc() -> None:
    with pytest.raises(ValueError):
        CameraSettings(640, 480, 30.0, {}, "MJPEG")
