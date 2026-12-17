"""Persistencia en JSON de la configuración de cada cámara.

Formato del archivo::

    {
      "DirectShow:0": {
        "width": 1280, "height": 720, "fps": 30.0, "fourcc": "MJPG",
        "controls": {"brightness": 128.0, "auto_exposure": true}
      }
    }
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path("webcam_config.json")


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


def load_all(path: Path = DEFAULT_CONFIG_PATH) -> dict[str, CameraSettings]:
    """Carga la configuración de todas las cámaras (entradas inválidas se omiten)."""
    result: dict[str, CameraSettings] = {}
    for key, value in _read_raw(path).items():
        try:
            result[key] = CameraSettings.from_dict(value)
        except ConfigError:
            continue
    return result


def load_camera_settings(key: str, path: Path = DEFAULT_CONFIG_PATH) -> CameraSettings | None:
    """Configuración guardada de una cámara, o ``None`` si no hay."""
    return load_all(path).get(key)


def save_camera_settings(
    key: str, settings: CameraSettings, path: Path = DEFAULT_CONFIG_PATH
) -> None:
    """Guarda la configuración de una cámara sin tocar las de las demás.

    Escribe en un archivo temporal y lo renombra para no dejar el JSON a
    medias si algo falla.
    """
    data = _read_raw(path)
    data[key] = settings.to_dict()
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
        os.replace(temp_name, path)
    except OSError as exc:
        raise ConfigError(f"No se pudo guardar {path}: {exc}") from exc
