"""Webcam Config: vista previa en vivo y ajuste de parámetros de una webcam."""

import os

# Deben definirse antes de importar cv2 en cualquier módulo del paquete.
# Silencia los avisos de OpenCV al probar índices de cámara inexistentes.
os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
# Acelera la apertura de cámaras con Media Foundation en Windows.
os.environ.setdefault("OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS", "0")
