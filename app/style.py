"""Estilo visual "emo" (paleta roja) de la app: paleta, hoja de estilos (QSS) y franja de cuadros.

Todo se genera en código (sin imágenes ni fuentes externas), así funciona igual con
``python -m app.main`` que con el ejecutable de PyInstaller.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPaintEvent, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

# Paleta roja. Contraste del texto sobre BACKGROUND (#0d0a0b): TEXT 16:1,
# TEXT_MUTED 7.5:1, HOT 5.6:1, INFO 10:1; el error va en ERROR_TEXT sobre
# ERROR_BG, 7.5:1 (todos >= 4.5:1). ACCENT (4.1:1) solo se usa en bordes y
# rellenos, nunca como color de texto.
BACKGROUND = "#0d0a0b"
PANEL = "#171213"
PANEL_ALT = "#201a1b"
GROOVE = "#2e2425"
ACCENT = "#e11d2a"  # acento principal: bordes, rellenos, tiradores
HOT = "#ff3b3b"  # brillo/hover y texto rojo (títulos, contador)
DARK_RED = "#7f1d1d"  # bordes secundarios, fondos, cuadros de la franja
INFO = "#fca5a5"  # texto de estado normal (rojo muy claro)
ERROR_TEXT = "#ffd6d6"  # texto de error, sobre fondo rojo oscuro
ERROR_BG = DARK_RED
TEXT = "#e5e5ea"
TEXT_MUTED = "#a1a1aa"

UI_FONTS = '"Segoe UI", "Arial", sans-serif'
MONO_FONTS = '"Consolas", "Courier New", monospace'

# Títulos decorados de los grupos del panel lateral.
GROUP_TITLES: dict[str, str] = {
    # Solo glifos sin versión emoji en color (✖ ⛓ ⚠ ✝ ☠ ignoran el color en
    # Windows), para que tomen el color del texto.
    "camera": "✕ c á m a r a ✕",
    "format": "☆ f o r m a t o ☆",
    "controls": "♱ c o n t r o l e s ♱",
    "actions": "† a c c i o n e s †",
}
WINDOW_TITLE = "✕ webcam config ✕"

STYLESHEET = f"""
QMainWindow, QWidget#central, QScrollArea, QWidget#panel {{
    background: {BACKGROUND};
}}
QWidget {{
    color: {TEXT};
    font-family: {UI_FONTS};
    font-size: 10pt;
}}
QScrollArea {{
    border: none;
}}
QGroupBox {{
    background: {PANEL};
    border: 1px solid {PANEL_ALT};
    border-left: 3px solid {ACCENT};
    border-radius: 6px;
    margin-top: 16px;
    padding: 10px 8px 8px 8px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 4px;
    color: {HOT};
    font-weight: bold;
}}
QGroupBox:disabled {{
    border-left-color: {GROOVE};
}}
QLabel {{
    background: transparent;
}}
QLabel:disabled, QCheckBox:disabled {{
    color: {TEXT_MUTED};
}}
QLabel#preview {{
    background: #070505;
    color: {TEXT};
    font-size: 15pt;
    border: 2px solid {ACCENT};
    border-radius: 4px;
}}
QLabel#fps {{
    color: {HOT};
    font-family: {MONO_FONTS};
    font-size: 12pt;
    font-weight: bold;
    background: {PANEL};
    border: 1px solid {DARK_RED};
    border-radius: 4px;
    padding: 2px 8px;
}}
QLabel#status {{
    font-weight: bold;
    padding: 3px 6px;
    border-radius: 3px;
}}
QPushButton {{
    background: {PANEL_ALT};
    color: {TEXT};
    border: 1px solid {ACCENT};
    border-radius: 4px;
    padding: 6px 10px;
}}
QPushButton:hover {{
    background: {HOT};
    color: #000000;
}}
QPushButton:pressed {{
    background: {DARK_RED};
    color: {TEXT};
    border-color: {HOT};
}}
QPushButton#small {{
    font-size: 9pt;
    padding: 3px 8px;
    border-color: {DARK_RED};
}}
QPushButton:disabled {{
    background: {PANEL};
    color: {TEXT_MUTED};
    border-color: {GROOVE};
}}
QComboBox {{
    background: {PANEL_ALT};
    color: {TEXT};
    border: 1px solid {DARK_RED};
    border-radius: 4px;
    padding: 4px 8px;
    min-height: 18px;
}}
QComboBox:hover {{
    border-color: {HOT};
}}
QComboBox:disabled {{
    color: {TEXT_MUTED};
    border-color: {GROOVE};
}}
QComboBox QAbstractItemView {{
    background: {PANEL};
    color: {TEXT};
    selection-background-color: {HOT};
    selection-color: #000000;
    border: 1px solid {ACCENT};
}}
QSlider::groove:horizontal {{
    height: 6px;
    background: {GROOVE};
    border-radius: 3px;
}}
QSlider::sub-page:horizontal {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {DARK_RED}, stop:1 {ACCENT});
    border-radius: 3px;
}}
QSlider::handle:horizontal {{
    background: {ACCENT};
    border: 2px solid {BACKGROUND};
    width: 14px;
    height: 14px;
    margin: -6px 0;
    border-radius: 9px;
}}
QSlider::handle:horizontal:hover {{
    background: {HOT};
}}
QSlider::sub-page:horizontal:disabled {{
    background: {GROOVE};
}}
QSlider::handle:horizontal:disabled {{
    background: {TEXT_MUTED};
}}
QCheckBox {{
    spacing: 8px;
}}
QCheckBox::indicator {{
    width: 14px;
    height: 14px;
    border: 2px solid {ACCENT};
    border-radius: 3px;
    background: {BACKGROUND};
}}
QCheckBox::indicator:checked {{
    background: {ACCENT};
    border: 2px solid {HOT};
    image: none;
}}
QCheckBox::indicator:disabled {{
    border-color: {TEXT_MUTED};
}}
QCheckBox::indicator:checked:disabled {{
    background: {TEXT_MUTED};
}}
QToolTip {{
    background: {PANEL_ALT};
    color: {TEXT};
    border: 1px solid {ACCENT};
}}
QScrollBar:vertical {{
    background: {BACKGROUND};
    width: 10px;
}}
QScrollBar::handle:vertical {{
    background: {DARK_RED};
    border-radius: 4px;
    min-height: 24px;
}}
QScrollBar:horizontal {{
    background: {BACKGROUND};
    height: 10px;
}}
QScrollBar::handle:horizontal {{
    background: {DARK_RED};
    border-radius: 4px;
    min-width: 24px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    width: 0;
    height: 0;
}}
QScrollBar::add-page, QScrollBar::sub-page {{
    background: none;
}}
"""


def status_style(error: bool) -> str:
    """Hoja de estilos de la línea de estado.

    Como toda la interfaz es roja, el error se distingue por el fondo: texto
    claro sobre rojo oscuro con borde rojo vivo. La información va en rojo muy
    claro, sin fondo.
    """
    if error:
        return f"color:{ERROR_TEXT}; background:{ERROR_BG}; border-left:4px solid {HOT};"
    return f"color:{INFO}; background:transparent; border-left:4px solid transparent;"


def checker_pixmap(cell: int = 4) -> QPixmap:
    """Tesela de 2x2 cuadros negro y rojo oscuro de ``cell`` píxeles de lado."""
    pixmap = QPixmap(cell * 2, cell * 2)
    pixmap.fill(QColor("#000000"))
    painter = QPainter(pixmap)
    painter.fillRect(0, 0, cell, cell, QColor(DARK_RED))
    painter.fillRect(cell, cell, cell, cell, QColor(DARK_RED))
    painter.end()
    return pixmap


class CheckerStrip(QWidget):
    """Franja fina con patrón de cuadros negro y rojo oscuro (dibujada en código)."""

    def __init__(self, height: int = 8, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._brush = QBrush(checker_pixmap(height // 2))

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - API de Qt
        painter = QPainter(self)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.fillRect(self.rect(), self._brush)
        painter.end()
