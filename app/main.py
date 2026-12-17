"""Punto de entrada: ``python -m app.main``."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from app.ui import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    # Sin organización: la carpeta de datos queda en %APPDATA%/webcam-config
    # (y no en %APPDATA%/<org>/<app>).
    app.setOrganizationName("")
    app.setApplicationName("webcam-config")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
