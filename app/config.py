"""Persistencia en JSON: configuración de cada cámara, ajustes de la app y rutas.

Rutas por defecto (``AppPaths.default``):

- ``webcam_config.json`` y ``app_settings.json`` en la carpeta de datos de la
  app (``QStandardPaths.AppDataLocation``; en Windows ``%APPDATA%\\webcam-config``).
- Fotos en ``<Imágenes>/Webcam Config``.
- Lectura de respaldo: ``./webcam_config.json`` del directorio de trabajo
  (versiones anteriores), solo si aún no existe el de la carpeta de datos.

Formato del archivo::

    {
      "DirectShow:0": {
        "width": 1280, "height": 720, "fps": 30.0, "fourcc": "MJPG",
        "controls": {"brightness": 128.0, "auto_exposure": true}
      }
    }
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PySide6.QtCore import QStandardPaths

CONFIG_FILE_NAME = "webcam_config.json"
APP_SETTINGS_FILE_NAME = "app_settings.json"
CAPTURE_FOLDER_NAME = "Webcam Config"
# Archivo de las versiones anteriores, relativo al directorio de trabajo.
LEGACY_CONFIG_PATH = Path(CONFIG_FILE_NAME)
# Solo para pruebas: si existe, sustituye la carpeta de datos y la de imágenes.
HOME_OVERRIDE_ENV = "WEBCAM_CONFIG_HOME"


class ConfigError(Exception):
    """El archivo de configuración no se puede leer o escribir."""


@dataclass
class CameraSettings:
    """Formato y valores de los controles de una cámara."""

    width: int | None = None
    height: int | None = None
    fps: float | None = None
    controls: dict[str, float | bool] = field(default_factory=dict)
    # Códec FOURCC pedido (p. ej. "MJPG"); None = no tocar el del driver.
    fourcc: str | None = None

    def __post_init__(self) -> None:
        if self.fourcc is not None and not is_valid_fourcc(self.fourcc):
            raise ValueError(f"FOURCC no válido: {self.fourcc!r} (4 caracteres ASCII)")

    def to_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "fourcc": self.fourcc,
            "controls": dict(self.controls),
        }

    @classmethod
    def from_dict(cls, data: Any) -> CameraSettings:
        """Crea la configuración ignorando campos ausentes o de tipo incorrecto."""
        if not isinstance(data, dict):
            raise ConfigError("La configuración de la cámara no es un objeto JSON.")
        controls: dict[str, float | bool] = {}
        raw_controls = data.get("controls", {})
        if isinstance(raw_controls, dict):
            for name, value in raw_controls.items():
                if isinstance(value, bool):
                    controls[str(name)] = value
                elif isinstance(value, int | float):
                    controls[str(name)] = float(value)
        return cls(
            width=_positive_int(data.get("width")),
            height=_positive_int(data.get("height")),
            fps=_positive_float(data.get("fps")),
            controls=controls,
            fourcc=data["fourcc"] if is_valid_fourcc(data.get("fourcc")) else None,
        )


def is_valid_fourcc(value: Any) -> bool:
    """``True`` si ``value`` es un FOURCC: 4 caracteres ASCII imprimibles."""
    return (
        isinstance(value, str) and len(value) == 4 and all(32 <= ord(char) < 127 for char in value)
    )


def _positive_int(value: Any) -> int | None:
    if isinstance(value, int | float) and not isinstance(value, bool) and value > 0:
        return int(value)
    return None


def _positive_float(value: Any) -> float | None:
    if isinstance(value, int | float) and not isinstance(value, bool) and value > 0:
        return float(value)
    return None


def camera_key(backend_name: str, index: int) -> str:
    """Identificador de una cámara dentro del archivo."""
    return f"{backend_name}:{index}"


# --------------------------------------------------------------------------
# Rutas
# --------------------------------------------------------------------------


def resolve_config_dir(app_data_location: str, home: Path | None = None) -> Path:
    """Carpeta de configuración a partir de ``AppDataLocation`` (vacía = no hay)."""
    if app_data_location:
        return Path(app_data_location)
    return (home or Path.home()) / ".webcam-config"


def resolve_capture_dir(pictures_location: str, home: Path | None = None) -> Path:
    """Carpeta de fotos por defecto: ``<Imágenes>/Webcam Config``.

    Si ``PicturesLocation`` está vacía, usa ``~/Pictures/Webcam Config``.
    """
    pictures = Path(pictures_location) if pictures_location else (home or Path.home()) / "Pictures"
    return pictures / CAPTURE_FOLDER_NAME


@dataclass(frozen=True)
class AppPaths:
    """Rutas de los archivos que guarda la app. Nada se crea hasta guardar algo."""

    config_path: Path
    settings_path: Path
    default_capture_dir: Path
    legacy_config_path: Path | None = None

    @classmethod
    def in_folder(cls, folder: Path, config_name: str = CONFIG_FILE_NAME) -> AppPaths:
        """Todas las rutas dentro de ``folder`` (pruebas), sin respaldo antiguo."""
        return cls(
            folder / config_name,
            folder / APP_SETTINGS_FILE_NAME,
            folder / CAPTURE_FOLDER_NAME,
        )

    @classmethod
    def default(cls) -> AppPaths:
        """Rutas estándar del sistema (requiere el nombre de la app ya fijado en Qt).

        La variable de entorno ``WEBCAM_CONFIG_HOME`` (solo para pruebas) las
        redirige todas a esa carpeta.
        """
        override = os.environ.get(HOME_OVERRIDE_ENV)
        if override:
            return cls.in_folder(Path(override))
        location = QStandardPaths.StandardLocation
        app_data = QStandardPaths.writableLocation(location.AppDataLocation)
        pictures = QStandardPaths.writableLocation(location.PicturesLocation)
        config_dir = resolve_config_dir(app_data)
        capture_dir = resolve_capture_dir(pictures)
        return cls(
            config_dir / CONFIG_FILE_NAME,
            config_dir / APP_SETTINGS_FILE_NAME,
            capture_dir,
            LEGACY_CONFIG_PATH,
        )


# --------------------------------------------------------------------------
# Lectura y escritura
# --------------------------------------------------------------------------


def _source(path: Path, fallback: Path | None) -> Path:
    """``path`` si existe; si no, el archivo antiguo ``fallback`` si existe."""
    path = Path(path)
    if not path.exists() and fallback is not None and Path(fallback).exists():
        return Path(fallback)
    return path


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    """Escribe en un temporal y lo renombra para no dejar el JSON a medias.

    Si algo falla, borra el temporal y lanza ``ConfigError``.
    """
    path = Path(path)
    temp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
        os.replace(temp_name, path)
    except (OSError, TypeError, ValueError) as exc:
        if temp_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(temp_name)
        raise ConfigError(f"No se pudo guardar {path}: {exc}") from exc


def _read_raw(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"No se pudo leer {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} no contiene un objeto JSON.")
    return data


def load_all(path: Path, fallback: Path | None = None) -> dict[str, CameraSettings]:
    """Carga la configuración de todas las cámaras (entradas inválidas se omiten).

    Si ``path`` no existe se lee ``fallback`` (archivo de versiones
    anteriores); si tampoco existe, devuelve ``{}``.
    """
    result: dict[str, CameraSettings] = {}
    for key, value in _read_raw(_source(path, fallback)).items():
        try:
            result[key] = CameraSettings.from_dict(value)
        except ConfigError:
            continue
    return result


def load_camera_settings(
    key: str, path: Path, fallback: Path | None = None
) -> CameraSettings | None:
    """Configuración guardada de una cámara, o ``None`` si no hay."""
    return load_all(path, fallback).get(key)


def save_camera_settings(
    key: str, settings: CameraSettings, path: Path, fallback: Path | None = None
) -> None:
    """Guarda la configuración de una cámara sin tocar las de las demás.

    Siempre escribe en ``path`` (de forma atómica). Si ``path`` aún no existe,
    parte de las cámaras de ``fallback`` (archivo antiguo), que no se modifica;
    si el antiguo es ilegible se ignora y se parte de ``{}``. Un ``path``
    existente pero ilegible sigue dando ``ConfigError`` (no se pisa).
    """
    source = _source(path, fallback)
    try:
        data = _read_raw(source)
    except ConfigError:
        if source == Path(path):
            raise
        data = {}
    data[key] = settings.to_dict()
    _write_json_atomic(path, data)


# --------------------------------------------------------------------------
# Ajustes de la app (app_settings.json)
# --------------------------------------------------------------------------


@dataclass
class AppSettings:
    """Ajustes de la app que se recuerdan entre sesiones."""

    capture_dir: str | None = None  # None = carpeta de fotos por defecto

    def to_dict(self) -> dict[str, Any]:
        return {"capture_dir": self.capture_dir}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppSettings:
        """Crea los ajustes ignorando campos ausentes o de tipo incorrecto."""
        capture_dir = data.get("capture_dir")
        return cls(capture_dir if isinstance(capture_dir, str) and capture_dir else None)


def load_app_settings(path: Path) -> tuple[AppSettings, str | None]:
    """Lee los ajustes de la app; nunca falla.

    Devuelve ``(ajustes, aviso)``. Si el archivo no existe, los valores por
    defecto sin aviso; si está dañado, los valores por defecto y un aviso.
    """
    try:
        data = _read_raw(path)
    except ConfigError as exc:
        return AppSettings(), f"{exc} Se usan los ajustes por defecto."
    return AppSettings.from_dict(data), None


def save_app_settings(settings: AppSettings, path: Path) -> None:
    """Guarda los ajustes de la app de forma atómica (``ConfigError`` si falla)."""
    _write_json_atomic(path, settings.to_dict())
