"""Tests de guardado y carga de la configuración."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import config
from app.config import (
    HOME_OVERRIDE_ENV,
    AppPaths,
    AppSettings,
    CameraSettings,
    ConfigError,
    camera_key,
    is_valid_fourcc,
    load_all,
    load_app_settings,
    load_camera_settings,
    resolve_capture_dir,
    resolve_config_dir,
    save_app_settings,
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


# ----------------------------------------------------------------- rutas


def test_resolve_config_dir_uses_app_data_location(tmp_path: Path) -> None:
    app_data = tmp_path / "Roaming" / "webcam-config"
    assert resolve_config_dir(str(app_data)) == app_data
    assert resolve_config_dir("", home=tmp_path) == tmp_path / ".webcam-config"


def test_resolve_capture_dir_with_pictures_location(tmp_path: Path) -> None:
    pictures = tmp_path / "Imágenes"
    assert resolve_capture_dir(str(pictures)) == pictures / "Webcam Config"


def test_resolve_capture_dir_falls_back_when_pictures_is_empty(tmp_path: Path) -> None:
    assert resolve_capture_dir("", home=tmp_path) == tmp_path / "Pictures" / "Webcam Config"


def test_app_paths_in_folder_and_nothing_is_created(tmp_path: Path) -> None:
    paths = AppPaths.in_folder(tmp_path / "datos")
    assert paths.config_path == tmp_path / "datos" / "webcam_config.json"
    assert paths.settings_path == tmp_path / "datos" / "app_settings.json"
    assert paths.default_capture_dir == tmp_path / "datos" / "Webcam Config"
    assert paths.legacy_config_path is None
    assert not (tmp_path / "datos").exists()


def test_app_paths_default_honours_test_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(HOME_OVERRIDE_ENV, str(tmp_path))
    assert AppPaths.default() == AppPaths.in_folder(tmp_path)


def test_load_all_missing_path_returns_empty(tmp_path: Path) -> None:
    assert load_all(tmp_path / "no" / "existe.json") == {}
    assert load_all(tmp_path / "no.json", fallback=tmp_path / "tampoco.json") == {}


# ------------------------------------------- respaldo del JSON antiguo


def test_legacy_config_is_read_when_new_one_is_missing(tmp_path: Path) -> None:
    legacy = tmp_path / "cwd" / "webcam_config.json"
    new = tmp_path / "appdata" / "webcam_config.json"
    save_camera_settings("DirectShow:1", CameraSettings(800, 600, 15.0), legacy)
    assert load_camera_settings("DirectShow:1", new, fallback=legacy) == CameraSettings(
        800, 600, 15.0
    )
    assert not new.exists()  # leer no crea nada


def test_save_goes_to_new_path_keeps_legacy_cameras_and_file(tmp_path: Path) -> None:
    legacy = tmp_path / "cwd" / "webcam_config.json"
    new = tmp_path / "appdata" / "webcam_config.json"
    save_camera_settings("DirectShow:1", CameraSettings(800, 600, 15.0), legacy)
    legacy_text = legacy.read_text(encoding="utf-8")
    save_camera_settings("DirectShow:0", CameraSettings(640, 480, 30.0), new, fallback=legacy)
    assert set(load_all(new)) == {"DirectShow:0", "DirectShow:1"}
    assert legacy.read_text(encoding="utf-8") == legacy_text  # el antiguo no se toca


def test_new_config_wins_over_legacy(tmp_path: Path) -> None:
    legacy = tmp_path / "legacy.json"
    new = tmp_path / "new.json"
    save_camera_settings("DirectShow:0", CameraSettings(800, 600, 15.0), legacy)
    save_camera_settings("DirectShow:0", CameraSettings(1280, 720, 30.0), new)
    assert load_camera_settings("DirectShow:0", new, fallback=legacy) == CameraSettings(
        1280, 720, 30.0
    )


# ------------------------------------------------------------ app_settings


def test_app_settings_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "app_settings.json"
    assert load_app_settings(path) == (AppSettings(), None)  # sin archivo: por defecto
    save_app_settings(AppSettings(str(tmp_path / "Fotos")), path)
    assert load_app_settings(path) == (AppSettings(str(tmp_path / "Fotos")), None)
    assert not list(path.parent.glob(".config-*"))  # sin temporales sueltos


@pytest.mark.parametrize("content", [b"{roto", b"[1, 2]", b"\xff\xfe\x00"])
def test_corrupt_app_settings_fall_back_to_defaults_with_warning(
    tmp_path: Path, content: bytes
) -> None:
    path = tmp_path / "app_settings.json"
    path.write_bytes(content)
    settings, warning = load_app_settings(path)
    assert settings == AppSettings()
    assert warning is not None and "por defecto" in warning


def test_app_settings_ignore_wrong_types(tmp_path: Path) -> None:
    path = tmp_path / "app_settings.json"
    path.write_text(json.dumps({"capture_dir": 42}), encoding="utf-8")
    assert load_app_settings(path) == (AppSettings(None), None)


# ------------------------------------------------- escritura atómica / respaldo


def test_failed_replace_removes_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_replace(src: str, dst: object) -> None:
        raise OSError("disco lleno")

    monkeypatch.setattr(config.os, "replace", broken_replace)
    path = tmp_path / "config.json"
    with pytest.raises(ConfigError):
        save_camera_settings("DirectShow:0", CameraSettings(640, 480, 30.0), path)
    assert list(tmp_path.iterdir()) == []  # ni el JSON ni el temporal


def test_failed_dump_removes_temp_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        config._write_json_atomic(tmp_path / "app_settings.json", {"x": object()})
    assert list(tmp_path.iterdir()) == []


def test_save_ignores_unreadable_legacy_file(tmp_path: Path) -> None:
    legacy = tmp_path / "cwd" / "webcam_config.json"
    legacy.parent.mkdir()
    legacy.write_text("{roto", encoding="utf-8")
    new = tmp_path / "appdata" / "webcam_config.json"
    save_camera_settings("DirectShow:0", CameraSettings(640, 480, 30.0), new, fallback=legacy)
    assert load_all(new) == {"DirectShow:0": CameraSettings(640, 480, 30.0)}
    assert legacy.read_text(encoding="utf-8") == "{roto"  # el antiguo no se toca
    # Al cargar sin archivo nuevo, el antiguo ilegible sigue dando error.
    with pytest.raises(ConfigError):
        load_all(tmp_path / "otro.json", fallback=legacy)
