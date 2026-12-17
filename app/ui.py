"""Ventana principal: vista previa, selección de cámara/formato y controles."""

from __future__ import annotations

import platform
import time
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Slot
from PySide6.QtGui import QCloseEvent, QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app.camera import (
    CameraInfo,
    CameraProbe,
    CameraScanner,
    CameraWorker,
    DetectedControl,
    available_backends,
    default_specs,
    format_value,
)
from app.config import (
    AppPaths,
    CameraSettings,
    ConfigError,
    camera_key,
    is_valid_fourcc,
    load_app_settings,
    load_camera_settings,
    save_app_settings,
    save_camera_settings,
)
from app.style import (
    GROUP_TITLES,
    STYLESHEET,
    WINDOW_TITLE,
    CheckerStrip,
    status_style,
)

RESOLUTIONS: list[tuple[int, int]] = [
    (320, 240),
    (640, 480),
    (800, 600),
    (1024, 768),
    (1280, 720),
    (1280, 1024),
    (1600, 1200),
    (1920, 1080),
    (2560, 1440),
    (3840, 2160),
]
FPS_OPTIONS: list[int] = [5, 10, 15, 20, 24, 25, 30, 60]
# Códecs del combo: (texto, FOURCC); None = no tocar el códec del driver.
CODEC_OPTIONS: list[tuple[str, str | None]] = [
    ("Predeterminado", None),
    ("MJPG", "MJPG"),
    ("YUY2", "YUY2"),
]
# Ancho máximo (px) de la ruta de capturas mostrada; se elide por el centro.
CAPTURE_LABEL_WIDTH = 380
# Tiempo tras mover un control durante el que no se resincroniza con get().
USER_EDIT_GRACE = 1.5
# Espera máxima total por los hilos al cerrar la ventana.
CLOSE_TIMEOUT_MS = 5000
# Espera máxima a que un hilo retirado termine antes de escanear/abrir igualmente.
RETIRE_TIMEOUT_MS = 3000
# Vigilancia de frames: segundos sin imagen antes de avisar (más si el worker
# está aplicando un formato o una configuración, que puede tardar).
WATCHDOG_INTERVAL_MS = 500
FRAME_TIMEOUT = 3.0
BUSY_FRAME_TIMEOUT = 15.0
# Gracia extra tras una orden lenta: el primer read() tras un cambio de
# formato en DirectShow puede tardar.
AFTER_BUSY_GRACE = 3.0
NO_FRAMES_TEXT = "No llegan imágenes de la cámara."
# Reconexión automática: el sondeo empieza cada 2 s y se espacia (4, 8… hasta
# 30 s) si la cámara se vuelve a perder poco después de reconectar.
RECONNECT_INTERVAL_MS = 2000
MAX_RECONNECT_INTERVAL_MS = 30000
# Tras este tiempo abierta y sana, una nueva pérdida vuelve a empezar en 2 s.
HEALTHY_RESET_SECONDS = 30.0
# Comprobaciones seguidas del watchdog por encima del límite antes de reconectar.
WATCHDOG_STRIKES = 2
RECONNECT_TEXT = "‼ Cámara desconectada. Esperando a que se vuelva a conectar…"


def reconnect_delay_ms(losses: int) -> int:
    """Intervalo de sondeo tras ``losses`` pérdidas seguidas (2, 4, 8… hasta 30 s)."""
    exponent = min(max(0, losses - 1), 10)
    return min(RECONNECT_INTERVAL_MS * 2**exponent, MAX_RECONNECT_INTERVAL_MS)


def merge_good_values(
    previous: dict[str, float],
    values: dict[str, float],
    controls: dict[str, DetectedControl],
    defaults: dict[str, float | bool],
) -> dict[str, float]:
    """Actualiza los últimos valores válidos con una lectura nueva.

    Un deslizador legible que lee exactamente -1 conserva su valor anterior
    (puede ser una pérdida parcial de la cámara), salvo que ya valiera -1 al
    abrirla.
    """
    merged = dict(previous)
    for name, value in values.items():
        control = controls.get(name)
        lost_reading = (
            control is not None
            and control.readable
            and not control.is_toggle
            and value == -1.0
            and defaults.get(name) != -1.0
        )
        if not lost_reading:
            merged[name] = value
    return merged


def frames_stalled(
    now: float, last_frame_at: float, busy_command: str, busy_changed_at: float
) -> bool:
    """Decide si el watchdog debe avisar de que no llegan frames.

    - Con el panel del driver abierto (``busy_command == "driver"``) nunca
      avisa: puede bloquear el hilo de captura todo lo que el usuario quiera.
    - Con otra orden lenta en curso, avisa tras ``BUSY_FRAME_TIMEOUT``.
    - Sin órdenes, avisa tras ``FRAME_TIMEOUT``, con ``AFTER_BUSY_GRACE``
      extra desde que terminó la última orden lenta.
    """
    if busy_command == "driver":
        return False
    if busy_command:
        return now - max(last_frame_at, busy_changed_at) > BUSY_FRAME_TIMEOUT
    return now - max(last_frame_at, busy_changed_at + AFTER_BUSY_GRACE) > FRAME_TIMEOUT


class MainWindow(QMainWindow):
    """Ventana de la aplicación."""

    def __init__(self, config_path: Path | None = None, paths: AppPaths | None = None) -> None:
        """Crea la ventana.

        ``paths`` fija dónde se guardan configuración, ajustes y fotos (por
        defecto, las rutas estándar del sistema). Si solo se da ``config_path``
        (pruebas), todas las rutas se colocan en su carpeta.
        """
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.setStyleSheet(STYLESHEET)
        self.resize(1200, 720)

        if paths is None:
            if config_path is not None:
                paths = AppPaths.in_folder(config_path.parent, config_path.name)
            else:
                paths = AppPaths.default()
        self._paths = paths
        self._config_path = paths.config_path
        app_settings, settings_warning = load_app_settings(paths.settings_path)
        self._app_settings = app_settings
        saved_dir = app_settings.capture_dir
        self._capture_dir = Path(saved_dir) if saved_dir else paths.default_capture_dir
        self._backends = available_backends()
        self._specs = default_specs()
        self._worker: CameraWorker | None = None
        self._scanner: CameraScanner | None = None
        # Hilos de cámara detenidos que aún no emitieron ``finished``: se
        # conserva la referencia para que Qt no los destruya en marcha.
        self._retired: list[CameraWorker] = []
        # Acción pendiente hasta que terminen los hilos retirados.
        self._pending_open: int | None = None
        self._pending_scan = False
        self._pending_timer = QTimer(self)
        self._pending_timer.setSingleShot(True)
        self._pending_timer.setInterval(RETIRE_TIMEOUT_MS)
        self._pending_timer.timeout.connect(self._run_pending)
        self._closing = False
        # Vigilancia de frames (read() bloqueado al desconectar la cámara).
        self._last_frame_at = 0.0
        self._busy_command = ""
        self._busy_changed_at = 0.0
        self._stalled = False
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(WATCHDOG_INTERVAL_MS)
        self._watchdog.timeout.connect(self._check_frames)
        self._watchdog.start()
        self._info: CameraInfo | None = None
        self._controls: dict[str, DetectedControl] = {}
        self._sliders: dict[str, QSlider] = {}
        self._checks: dict[str, QCheckBox] = {}
        self._value_labels: dict[str, QLabel] = {}
        self._last_edit: dict[str, float] = {}
        self._last_values: dict[str, float] = {}
        self._accepted_format: tuple[int, int, float] = (0, 0, 0.0)
        self._accepted_fourcc = ""
        # Reconexión automática tras perder la cámara.
        self._good_values: dict[str, float] = {}  # últimos valores válidos (no -1)
        self._reconnecting = False
        self._reconnect_index: int | None = None  # índice a sondear; None = no sondear
        self._restore_settings: CameraSettings | None = None
        self._announce_reconnected = False
        self._probe: CameraProbe | None = None
        self._losses = 0  # pérdidas seguidas, para espaciar los sondeos
        self._opened_at = 0.0
        self._stall_strikes = 0
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setSingleShot(True)
        self._reconnect_timer.setInterval(RECONNECT_INTERVAL_MS)
        self._reconnect_timer.timeout.connect(self._try_reconnect)

        self._build_ui()
        self._set_camera_widgets_enabled(False)
        if settings_warning:
            self._show_status(settings_warning, error=True)
        QTimer.singleShot(0, self._scan_cameras)

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("central")
        layout = QHBoxLayout(central)
        self.setCentralWidget(central)

        # Vista previa
        left = QVBoxLayout()
        left.setSpacing(6)
        left.addWidget(CheckerStrip(8))
        self._preview = QLabel("Buscando cámaras…")
        self._preview.setObjectName("preview")
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setMinimumSize(480, 360)
        self._preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._preview.setWordWrap(True)
        left.addWidget(self._preview, 1)
        left.addWidget(CheckerStrip(8))
        info_row = QHBoxLayout()
        self._fps_label = QLabel("FPS reales: —")
        self._fps_label.setObjectName("fps")
        info_row.addWidget(self._fps_label)
        info_row.addStretch(1)
        left.addLayout(info_row)
        self._status = QLabel("")
        self._status.setObjectName("status")
        self._status.setWordWrap(True)
        left.addWidget(self._status)
        layout.addLayout(left, 3)

        # Panel lateral
        panel = QWidget()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)

        camera_box = QGroupBox(GROUP_TITLES["camera"])
        camera_form = QFormLayout(camera_box)
        self._backend_combo = QComboBox()
        for name, _ in self._backends:
            self._backend_combo.addItem(name)
        self._backend_combo.activated.connect(self._scan_cameras)
        camera_form.addRow("Backend:", self._backend_combo)
        self._camera_combo = QComboBox()
        self._camera_combo.activated.connect(self._open_selected_camera)
        camera_form.addRow("Cámara:", self._camera_combo)
        self._scan_button = QPushButton("Buscar cámaras")
        self._scan_button.clicked.connect(self._scan_cameras)
        camera_form.addRow(self._scan_button)
        panel_layout.addWidget(camera_box)

        format_box = QGroupBox(GROUP_TITLES["format"])
        format_form = QFormLayout(format_box)
        self._resolution_combo = QComboBox()
        for width, height in RESOLUTIONS:
            self._resolution_combo.addItem(f"{width}x{height}", (width, height))
        self._resolution_combo.setCurrentIndex(RESOLUTIONS.index((640, 480)))
        format_form.addRow("Resolución:", self._resolution_combo)
        self._fps_combo = QComboBox()
        for fps in FPS_OPTIONS:
            self._fps_combo.addItem(str(fps), fps)
        self._fps_combo.setCurrentIndex(FPS_OPTIONS.index(30))
        format_form.addRow("FPS:", self._fps_combo)
        self._codec_combo = QComboBox()
        for text, fourcc in CODEC_OPTIONS:
            self._codec_combo.addItem(text, fourcc)
        self._codec_combo.setToolTip(
            "MJPG suele permitir más FPS en resoluciones altas; «Predeterminado» no toca el códec."
        )
        format_form.addRow("Códec:", self._codec_combo)
        self._format_button = QPushButton("Aplicar formato")
        self._format_button.clicked.connect(self._apply_format)
        format_form.addRow(self._format_button)
        self._format_label = QLabel("Aceptado: —")
        format_form.addRow(self._format_label)
        panel_layout.addWidget(format_box)

        self._controls_box = QGroupBox(GROUP_TITLES["controls"])
        self._controls_grid = QGridLayout(self._controls_box)
        self._controls_grid.setColumnStretch(1, 1)
        panel_layout.addWidget(self._controls_box)

        actions_box = QGroupBox(GROUP_TITLES["actions"])
        actions = QVBoxLayout(actions_box)
        self._driver_button = QPushButton("Abrir panel del driver")
        self._driver_button.clicked.connect(self._open_driver_panel)
        self._driver_button.setVisible(platform.system() == "Windows")
        self._reset_button = QPushButton("Restablecer valores por defecto")
        self._reset_button.clicked.connect(self._reset_defaults)
        self._photo_button = QPushButton("Capturar foto")
        self._photo_button.clicked.connect(self._capture_photo)
        self._save_button = QPushButton("Guardar configuración")
        self._save_button.clicked.connect(self._save_config)
        self._load_button = QPushButton("Cargar configuración")
        self._load_button.clicked.connect(self._load_config)
        for button in (self._save_button, self._load_button):
            button.setToolTip(f"Archivo: {self._config_path}")
        for button in (
            self._driver_button,
            self._reset_button,
            self._photo_button,
            self._save_button,
            self._load_button,
        ):
            actions.addWidget(button)

        # Carpeta de capturas: ruta actual, cambiarla y abrirla.
        actions.addWidget(QLabel("Carpeta de capturas:"))
        self._capture_label = QLabel()
        self._capture_label.setMaximumWidth(CAPTURE_LABEL_WIDTH)
        actions.addWidget(self._capture_label)
        folder_row = QHBoxLayout()
        change_button = QPushButton("Cambiar carpeta…")
        change_button.clicked.connect(self._choose_capture_dir)
        open_button = QPushButton("Abrir carpeta")
        open_button.clicked.connect(self._open_capture_dir)
        folder_row.addWidget(change_button)
        folder_row.addWidget(open_button)
        actions.addLayout(folder_row)
        config_folder_button = QPushButton("Abrir carpeta de configuración")
        config_folder_button.setObjectName("small")
        config_folder_button.setToolTip(str(self._config_path.parent))
        config_folder_button.clicked.connect(self._open_config_dir)
        actions.addWidget(config_folder_button)
        self._show_capture_dir()
        panel_layout.addWidget(actions_box)
        panel_layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(panel)
        scroll.setMinimumWidth(500)
        layout.addWidget(scroll, 2)

    def _set_camera_widgets_enabled(self, enabled: bool) -> None:
        for widget in (
            self._format_button,
            self._resolution_combo,
            self._fps_combo,
            self._codec_combo,
            self._controls_box,
            self._driver_button,
            self._reset_button,
            self._photo_button,
            self._save_button,
            self._load_button,
        ):
            widget.setEnabled(enabled)

    def _show_status(self, text: str, error: bool = False) -> None:
        self._status.setStyleSheet(status_style(error))
        self._status.setText(text)

    def _current_backend(self) -> tuple[str, int]:
        return self._backends[max(0, self._backend_combo.currentIndex())]

    # ------------------------------------------------------- Ciclo de vida

    @Slot()
    def _scan_cameras(self) -> None:
        if self._closing or (self._scanner is not None and self._scanner.isRunning()):
            return
        self._cancel_reconnect()
        self._retire_worker()
        self._clear_controls()
        self._camera_combo.clear()
        self._set_scan_widgets_enabled(False)
        self._preview.setPixmap(QPixmap())
        self._preview.setText("Buscando cámaras…")
        self._pending_open = None
        self._losses = 0
        if self._camera_busy():
            # El escaneo abre índices: se espera a que se libere la cámara.
            self._pending_scan = True
            self._show_status("Cerrando la cámara anterior…")
            self._pending_timer.start()  # cada petición espera sus 3 s completos
            return
        self._start_scan()

    def _start_scan(self) -> None:
        self._pending_scan = False
        self._show_status("Probando índices 0–9…")
        self._scanner = CameraScanner(self._current_backend()[1])
        self._scanner.found.connect(self._on_cameras_found)
        self._scanner.start()

    def _set_scan_widgets_enabled(self, enabled: bool) -> None:
        for widget in (self._backend_combo, self._camera_combo, self._scan_button):
            widget.setEnabled(enabled)

    @Slot(list)
    def _on_cameras_found(self, indices: list[int]) -> None:
        if self._closing:
            return
        self._set_scan_widgets_enabled(True)
        for index in indices:
            self._camera_combo.addItem(f"Cámara {index}", index)
        if not indices:
            self._preview.setText("No se encontró ninguna cámara.")
            self._show_status(
                "No se encontraron cámaras. Conecta una y pulsa «Buscar cámaras».", error=True
            )
            return
        self._open_selected_camera()

    @Slot()
    def _open_selected_camera(self) -> None:
        index = self._camera_combo.currentData()
        if index is None or self._closing:
            return
        self._cancel_reconnect()
        self._losses = 0
        self._retire_worker()
        self._clear_controls()
        self._preview.setPixmap(QPixmap())
        if self._camera_busy():
            # Se abre al terminar el hilo anterior; solo cuenta la última petición.
            self._pending_open = int(index)
            self._preview.setText(f"Cerrando la cámara anterior para abrir la {index}…")
            self._show_status("Cerrando la cámara anterior…")
            self._pending_timer.start()  # cada petición espera sus 3 s completos
            return
        self._start_worker(int(index))

    def _start_worker(self, index: int) -> None:
        self._pending_open = None
        self._preview.setText(f"Abriendo cámara {index} y detectando controles…")
        self._show_status("Abriendo cámara…")
        worker = CameraWorker(index, self._current_backend()[1], self._specs)
        worker.frame_ready.connect(self._on_frame)
        worker.fps_updated.connect(self._on_fps)
        worker.opened.connect(self._on_opened)
        worker.values_updated.connect(self._on_values)
        worker.format_applied.connect(self._on_format_applied)
        worker.photo_saved.connect(self._on_photo_saved)
        worker.message.connect(self._on_message)
        worker.error.connect(self._on_error)
        worker.disconnected.connect(self._on_disconnected)
        worker.frozen.connect(self._on_frozen)
        worker.busy.connect(self._on_busy)
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        worker.start()

    def _retire_worker(self) -> None:
        """Pide al hilo actual que pare sin esperarlo; se libera en ``finished``."""
        worker = self._worker
        self._worker = None
        self._info = None
        self._set_camera_widgets_enabled(False)
        self._fps_label.setText("FPS reales: —")
        self._busy_command = ""
        self._busy_changed_at = 0.0
        self._stalled = False
        self._stall_strikes = 0
        if worker is None:
            return
        worker.stop()
        if not worker.isFinished():
            self._retired.append(worker)

    @Slot()
    def _on_worker_finished(self) -> None:
        if self._closing:
            # closeEvent espera a estos hilos. Además, en Windows terminate()
            # emite finished desde el hilo de la UI (conexión directa): un
            # wait() aquí sobre el hilo que se está terminando se bloquearía.
            return
        worker = self.sender()
        if worker is self._worker:
            # Terminó solo (p. ej. error al abrir): ya no hay cámara activa.
            self._worker = None
            self._info = None
            self._set_camera_widgets_enabled(False)
        if worker in self._retired:
            # ``finished`` se emite justo antes de que el hilo acabe: esta
            # espera es inmediata y evita destruir el QThread en marcha.
            worker.wait()
            self._retired.remove(worker)
        if not self._camera_busy():
            self._run_pending()

    @Slot()
    def _on_probe_finished(self) -> None:
        if self._closing:
            return
        probe = self.sender()
        if isinstance(probe, QThread):
            probe.wait()  # finished ya se emitió: vuelve enseguida
        if not self._camera_busy():
            self._run_pending()

    def _camera_busy(self) -> bool:
        """``True`` si algún hilo puede tener aún el dispositivo abierto."""
        probe_running = self._probe is not None and self._probe.isRunning()
        return bool(self._retired) or probe_running

    @Slot()
    def _run_pending(self) -> None:
        """Ejecuta el escaneo o la apertura pendiente.

        Se llama cuando terminan los hilos retirados y el sondeo de
        reconexión o, si alguno sigue bloqueado en el driver, al agotarse
        ``RETIRE_TIMEOUT_MS``; ese hilo sigue referenciado hasta que termine.
        """
        self._pending_timer.stop()
        if self._closing:
            return
        if self._pending_scan:
            self._start_scan()
        elif self._pending_open is not None:
            self._start_worker(self._pending_open)

    @Slot()
    def _check_frames(self) -> None:
        if self._info is None or self._stalled:
            return
        if not frames_stalled(
            time.monotonic(), self._last_frame_at, self._busy_command, self._busy_changed_at
        ):
            self._stall_strikes = 0
            return
        # Reconectar es destructivo: se exigen varias comprobaciones seguidas
        # para no retirar un worker sano por un bloqueo puntual de la UI.
        self._stall_strikes += 1
        if self._stall_strikes >= WATCHDOG_STRIKES:
            # read() bloqueado: el hilo queda en _retired y se intenta reconectar.
            self._stalled = True
            self._start_reconnect(NO_FRAMES_TEXT)

    # ------------------------------------------------- Reconexión automática

    def _start_reconnect(self, reason: str) -> None:
        """Retira la cámara perdida y empieza a sondear su índice.

        El intervalo crece con cada pérdida seguida (``reconnect_delay_ms``) y
        vuelve a 2 s si la cámara estuvo abierta y sana ``HEALTHY_RESET_SECONDS``.
        """
        worker = self._worker
        if worker is None:
            return
        if self._info is not None:
            if time.monotonic() - self._opened_at > HEALTHY_RESET_SECONDS:
                self._losses = 0
            self._losses += 1
        self._reconnect_timer.setInterval(reconnect_delay_ms(self._losses))
        if self._restore_settings is None and self._info is not None:
            # Estado justo antes de la pérdida, como lo guarda «Guardar configuración».
            controls: dict[str, float | bool] = {}
            for name, value in self._good_values.items():
                control = self._controls.get(name)
                if control is not None:
                    controls[name] = control.is_on(value) if control.is_toggle else value
            width, height, fps = self._accepted_format
            self._restore_settings = CameraSettings(
                width or None, height or None, fps or None, controls, self._restorable_fourcc()
            )
        self._reconnecting = True
        self._reconnect_index = worker.index
        self._retire_worker()
        self._preview.setPixmap(QPixmap())
        self._preview.setText(RECONNECT_TEXT)
        self._show_status(f"{reason} {RECONNECT_TEXT}", error=True)
        self._reconnect_timer.start()

    def _cancel_reconnect(self) -> None:
        self._reconnecting = False
        self._reconnect_index = None
        self._restore_settings = None
        self._announce_reconnected = False
        self._reconnect_timer.stop()

    @Slot()
    def _try_reconnect(self) -> None:
        if self._reconnect_index is None or self._closing:
            return
        if self._probe is not None and self._probe.isRunning():
            self._reconnect_timer.start()  # el sondeo anterior sigue en marcha
            return
        self._probe = CameraProbe(self._reconnect_index, self._current_backend()[1])
        self._probe.result.connect(self._on_probe_result)
        self._probe.finished.connect(self._on_probe_finished)
        self._probe.start()

    @Slot(bool)
    def _on_probe_result(self, ok: bool) -> None:
        if self.sender() is not self._probe or self._reconnect_index is None or self._closing:
            return
        if not ok:
            self._reconnect_timer.start()
            return
        index = self._reconnect_index
        self._reconnect_index = None
        # Se abre cuando el sondeo libere el dispositivo (finished). Un hilo
        # viejo colgado en read() no frena la reconexión: tope de 3 s.
        self._pending_open = index
        self._pending_timer.start()

    def _is_current(self) -> bool:
        """Descarta señales que lleguen de un hilo de cámara ya detenido."""
        sender = self.sender()
        return sender is not None and sender is self._worker

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - API de Qt
        self._closing = True
        self._pending_open = None
        self._pending_scan = False
        self._pending_timer.stop()
        self._watchdog.stop()
        self._cancel_reconnect()
        self._retire_worker()
        threads: list[QThread] = list(self._retired)
        for extra in (self._scanner, self._probe):
            if extra is not None:
                threads.append(extra)
        deadline = time.monotonic() + CLOSE_TIMEOUT_MS / 1000
        for thread in threads:
            remaining = max(0, int((deadline - time.monotonic()) * 1000))
            if not thread.wait(remaining):
                # Último recurso: un driver colgado no debe abortar el proceso.
                thread.terminate()
                thread.wait()
        self._retired.clear()
        event.accept()

    # ---------------------------------------------------- Señales del hilo

    @Slot(QImage)
    def _on_frame(self, image: QImage) -> None:
        if not self._is_current():
            return
        self._last_frame_at = time.monotonic()
        if self._stalled:
            self._stalled = False
            self._show_status("La cámara vuelve a enviar imágenes.")
        try:
            pixmap = QPixmap.fromImage(image).scaled(
                self._preview.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._preview.setPixmap(pixmap)
        finally:
            # Siempre se libera el flag: si no, el worker dejaría de emitir.
            self._worker.frame_consumed()

    @Slot(float)
    def _on_fps(self, fps: float) -> None:
        if self._is_current():
            self._fps_label.setText(f"FPS reales: {fps:.1f}")

    @Slot(object)
    def _on_opened(self, info: CameraInfo) -> None:
        if not self._is_current():
            return
        self._info = info
        self._last_frame_at = time.monotonic()
        self._opened_at = self._last_frame_at
        self._build_controls(info.controls)
        self._show_format(info.width, info.height, info.fps, info.fourcc)
        self._select_resolution(info.width, info.height)
        self._set_camera_widgets_enabled(True)
        names = ", ".join(c.label for c in info.controls) or "ninguno"
        self._show_status(f"Cámara {info.index} abierta. Controles detectados: {names}.")
        if self._reconnecting:
            settings = self._restore_settings
            self._cancel_reconnect()
            self._show_status("Cámara reconectada.")
            if settings is not None and self._worker is not None:
                if settings.width and settings.height:
                    self._select_resolution(settings.width, settings.height)
                self._announce_reconnected = True
                self._worker.apply_settings(settings)

    @Slot(dict)
    def _on_values(self, values: dict[str, float]) -> None:
        if not self._is_current():
            return
        self._last_values = values
        defaults = self._info.defaults if self._info is not None else {}
        self._good_values = merge_good_values(self._good_values, values, self._controls, defaults)
        now = time.monotonic()
        for name, value in values.items():
            control = self._controls.get(name)
            label = self._value_labels.get(name)
            if control is None or label is None:
                continue
            editing = now - self._last_edit.get(name, 0.0) < USER_EDIT_GRACE
            if control.is_toggle:
                state = control.is_on(value)
                if control.readable:
                    label.setText(f"real: {'sí' if state else 'no'} ({format_value(value)})")
                else:
                    label.setText("real: sin lectura")
                check = self._checks[name]
                if not editing and check.isChecked() != state:
                    check.blockSignals(True)
                    check.setChecked(state)
                    check.blockSignals(False)
            else:
                label.setText(f"real: {format_value(value)}")
                slider = self._sliders[name]
                in_range = control.minimum <= value <= control.maximum
                if not editing and not slider.isSliderDown() and in_range:
                    slider.blockSignals(True)
                    slider.setValue(round(value))
                    slider.blockSignals(False)
                    slider.setToolTip(str(slider.value()))

    @Slot(int, int, float, str)
    def _on_format_applied(self, width: int, height: int, fps: float, fourcc: str) -> None:
        if self._is_current():
            self._show_format(width, height, fps, fourcc)

    def _show_format(self, width: int, height: int, fps: float, fourcc: str = "") -> None:
        """Guarda y muestra el formato (y el códec real) que aceptó la cámara."""
        self._accepted_format = (width, height, fps)
        self._accepted_fourcc = fourcc
        # El combo refleja el códec real: si se pidió MJPG y la cámara usa
        # YUY2, pasa a YUY2 (la etiqueta y el estado ya avisan).
        codec_index = self._codec_combo.findData(fourcc) if fourcc else -1
        self._codec_combo.blockSignals(True)
        self._codec_combo.setCurrentIndex(max(0, codec_index))
        self._codec_combo.blockSignals(False)
        fps_text = f"{fps:.1f} fps" if fps > 0 else "fps no informados"
        codec_text = fourcc or "no informado"
        self._format_label.setText(f"Aceptado: {width}x{height} @ {fps_text} · códec {codec_text}")

    def _restorable_fourcc(self) -> str | None:
        """Códec real para guardar o restaurar; ``None`` si no se conoce bien."""
        fourcc = self._accepted_fourcc
        return fourcc if is_valid_fourcc(fourcc) and "?" not in fourcc else None

    @Slot(str)
    def _on_photo_saved(self, path: str) -> None:
        if self._is_current():
            self._show_status(f"Foto guardada: {path}")

    @Slot(str)
    def _on_message(self, text: str) -> None:
        if self._is_current():
            if self._announce_reconnected:
                self._announce_reconnected = False
                text = f"Cámara reconectada. {text}"
            self._show_status(text)

    @Slot(str)
    def _on_error(self, text: str) -> None:
        if self._is_current():
            self._show_status(text, error=True)

    @Slot(bool)
    def _on_frozen(self, frozen: bool) -> None:
        if not self._is_current():
            return
        if frozen:
            self._show_status("La cámara no envía imágenes nuevas (¿se desconectó?)", error=True)
        else:
            self._show_status("La cámara vuelve a enviar imágenes.")

    @Slot(str)
    def _on_busy(self, command: str) -> None:
        if self._is_current():
            self._busy_command = command
            self._busy_changed_at = time.monotonic()

    @Slot(str)
    def _on_disconnected(self, text: str) -> None:
        if not self._is_current():
            return
        if self._info is not None or self._reconnecting:
            # Estaba abierta (o se estaba reconectando): reintentar sola.
            self._start_reconnect(text)
            return
        # No llegó a abrirse. El hilo sigue en run() (libera la cámara): se
        # retira sin soltarlo.
        self._retire_worker()
        self._preview.setPixmap(QPixmap())
        self._preview.setText("‼ Cámara no disponible")
        self._show_status(text, error=True)

    # ------------------------------------------------------------ Controles

    def _clear_controls(self) -> None:
        while self._controls_grid.count():
            item = self._controls_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._controls.clear()
        self._sliders.clear()
        self._checks.clear()
        self._value_labels.clear()
        self._last_values = {}
        self._good_values = {}
        self._last_edit.clear()

    def _build_controls(self, controls: list[DetectedControl]) -> None:
        self._clear_controls()
        if not controls:
            self._controls_grid.addWidget(
                QLabel("La cámara no respondió a ningún control."), 0, 0, 1, 3
            )
            return
        for row, control in enumerate(controls):
            self._controls[control.name] = control
            value_label = QLabel("real: —")
            value_label.setMinimumWidth(110)
            self._value_labels[control.name] = value_label
            if control.is_toggle:
                text = control.label
                if not control.readable:
                    text += " (el driver no confirma el estado)"
                    value_label.setText("real: sin lectura")
                check = QCheckBox(text)
                # Los modos de solo escritura quedan activados tras la detección.
                check.setChecked(not control.readable)
                check.toggled.connect(
                    lambda state, name=control.name: self._on_control_changed(name, state)
                )
                self._checks[control.name] = check
                self._controls_grid.addWidget(check, row, 0, 1, 2)
            else:
                label = QLabel(control.label)
                label.setToolTip(
                    f"Rango {control.minimum}…{control.maximum} ({control.range_source})"
                )
                slider = QSlider(Qt.Orientation.Horizontal)
                slider.setRange(control.minimum, control.maximum)
                slider.setSingleStep(control.step)
                slider.setPageStep(max(control.step, (control.maximum - control.minimum) // 10))
                slider.valueChanged.connect(
                    lambda value, name=control.name: self._on_control_changed(name, value)
                )
                self._sliders[control.name] = slider
                self._controls_grid.addWidget(label, row, 0)
                self._controls_grid.addWidget(slider, row, 1)
            self._controls_grid.addWidget(value_label, row, 2)

    def _on_control_changed(self, name: str, value: float | bool) -> None:
        if self._worker is None:
            return
        self._last_edit[name] = time.monotonic()
        slider = self._sliders.get(name)
        if slider is not None:
            slider.setToolTip(str(value))
            # El worker apaga el modo auto de solo escritura: se refleja aquí.
            dependency = self._controls[name].spec.requires_manual or ""
            check = self._checks.get(dependency)
            if check is not None and not self._controls[dependency].readable:
                # Evita que un values_updated ya encolado la vuelva a marcar.
                self._last_edit[dependency] = time.monotonic()
                check.blockSignals(True)
                check.setChecked(False)
                check.blockSignals(False)
        self._worker.set_control(name, value)

    def _select_resolution(self, width: int, height: int) -> None:
        if (width, height) in RESOLUTIONS:
            self._resolution_combo.setCurrentIndex(RESOLUTIONS.index((width, height)))

    # --------------------------------------------------------------- Botones

    @Slot()
    def _apply_format(self) -> None:
        if self._worker is None:
            return
        width, height = self._resolution_combo.currentData()
        fps = float(self._fps_combo.currentData())
        fourcc: str | None = self._codec_combo.currentData()
        codec_text = f" ({fourcc})" if fourcc else ""
        self._show_status(f"Pidiendo {width}x{height} @ {fps:g} fps{codec_text}…")
        self._worker.set_format(width, height, fps, fourcc)

    @Slot()
    def _open_driver_panel(self) -> None:
        if self._worker is not None:
            self._worker.open_driver_settings()

    @Slot()
    def _reset_defaults(self) -> None:
        if self._worker is not None:
            self._last_edit.clear()
            self._worker.reset_defaults()

    @Slot()
    def _capture_photo(self) -> None:
        if self._worker is not None:
            self._worker.capture_photo(self._capture_dir)

    def _show_capture_dir(self) -> None:
        """Muestra la carpeta de capturas, elidida por el centro si es larga."""
        full = str(self._capture_dir)
        metrics = self._capture_label.fontMetrics()
        self._capture_label.setText(
            metrics.elidedText(full, Qt.TextElideMode.ElideMiddle, CAPTURE_LABEL_WIDTH)
        )
        self._capture_label.setToolTip(full)

    @Slot()
    def _choose_capture_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Carpeta de capturas", str(self._capture_dir)
        )
        if not folder:
            return
        self._capture_dir = Path(folder)
        self._app_settings.capture_dir = str(self._capture_dir)
        self._show_capture_dir()
        try:
            save_app_settings(self._app_settings, self._paths.settings_path)
        except ConfigError as exc:
            self._show_status(f"La carpeta se usará en esta sesión, pero {exc}", error=True)
            return
        self._show_status(f"Las fotos se guardarán en {self._capture_dir}")

    @Slot()
    def _open_capture_dir(self) -> None:
        self._open_folder(self._capture_dir, "de capturas")

    @Slot()
    def _open_config_dir(self) -> None:
        self._open_folder(self._config_path.parent, "de configuración")

    def _open_folder(self, folder: Path, description: str) -> None:
        """Crea la carpeta si no existe y la abre en el explorador del sistema."""
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            hint = " Elige otra con «Cambiar carpeta…»." if description == "de capturas" else ""
            self._show_status(
                f"No se pudo crear la carpeta {description} {folder}: {exc}.{hint}", error=True
            )
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            self._show_status(f"No se pudo abrir la carpeta {folder}.", error=True)

    def _config_key(self) -> str | None:
        if self._info is None:
            return None
        return camera_key(self._current_backend()[0], self._info.index)

    @Slot()
    def _save_config(self) -> None:
        key = self._config_key()
        if key is None:
            return
        controls: dict[str, float | bool] = {}
        for name, value in self._last_values.items():
            control = self._controls.get(name)
            if control is not None:
                controls[name] = control.is_on(value) if control.is_toggle else value
        width, height, fps = self._accepted_format
        settings = CameraSettings(
            width or None, height or None, fps or None, controls, self._restorable_fourcc()
        )
        try:
            save_camera_settings(key, settings, self._config_path, self._paths.legacy_config_path)
        except ConfigError as exc:
            self._show_status(str(exc), error=True)
            return
        self._show_status(f"Configuración de «{key}» guardada en {self._config_path.resolve()}")

    @Slot()
    def _load_config(self) -> None:
        key = self._config_key()
        if key is None or self._worker is None:
            return
        try:
            settings = load_camera_settings(key, self._config_path, self._paths.legacy_config_path)
        except ConfigError as exc:
            self._show_status(str(exc), error=True)
            return
        if settings is None:
            self._show_status(f"No hay configuración guardada para «{key}».", error=True)
            return
        if settings.width and settings.height:
            self._select_resolution(settings.width, settings.height)
        codec_index = self._codec_combo.findData(settings.fourcc)
        if settings.fourcc and codec_index >= 0:
            self._codec_combo.setCurrentIndex(codec_index)
        self._last_edit.clear()
        self._worker.apply_settings(settings)
