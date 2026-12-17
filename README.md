# Webcam Config

App de escritorio (Python + PySide6 + OpenCV) que muestra en vivo la imagen de
una webcam y permite ajustar sus parámetros mientras está abierta.

## Funciones

- Busca cámaras probando los índices 0–9 con el backend elegido
  (DirectShow o Media Foundation en Windows, V4L2 en Linux, AVFoundation en macOS).
- Vista previa en vivo con contador de FPS reales (frames recibidos por segundo).
- Detecta los controles que la cámara admite. Para cada uno escribe un valor con `set`
  y confirma con `get` que cambió; solo se muestran los que responden:
  - Deslizadores: brillo, contraste, saturación, nitidez, ganancia, exposición,
    enfoque, zoom y balance de blancos (temperatura).
  - Casillas: autoexposición, autoenfoque y balance de blancos automático.
- Junto a cada control muestra el valor **real** leído con `cap.get()` (se refresca
  cada segundo, así también reflejas los cambios hechos desde el panel del driver).
- Al mover un control manual (exposición, enfoque, temperatura), su modo automático
  se desactiva, porque si no el driver ignora el valor.
- Resolución y FPS a partir de una lista de formatos comunes, con el valor que la
  cámara aceptó de verdad.
- Combo **Códec**:
  - **Predeterminado** no toca el códec del driver; **MJPG** y **YUY2** lo fijan con
    `CAP_PROP_FOURCC`.
  - El códec se fija **antes** del ancho, el alto y los FPS, porque DirectShow lo
    exige en ese orden.
  - Junto a "Aceptado" se muestra el códec real leído con `get(CAP_PROP_FOURCC)`, y
    el combo se ajusta a él. Si la cámara no acepta el códec pedido, se avisa en la
    línea de estado y el combo muestra el que usa de verdad.
- Botones: **Abrir panel del driver** (solo Windows, `CAP_PROP_SETTINGS`; funciona con
  DirectShow), **Restablecer valores por defecto** (los leídos al abrir la cámara),
  **Capturar foto** (PNG en la carpeta de capturas, ver *Dónde se guardan los
  archivos*), **Guardar/Cargar configuración**.
- La configuración de cada cámara se guarda en `webcam_config.json`, con la clave
  `"<backend>:<índice>"`. El campo `"fourcc"` (p. ej. `"MJPG"`) es opcional: los
  archivos antiguos que no lo tienen siguen cargando, y un valor que no sean 4
  caracteres ASCII se ignora. La reconexión automática también restaura el códec.
- Los errores (cámara desconectada, control rechazado, frames vacíos) se muestran en
  la ventana, y la app nunca se cierra por ellos.
- **Detección de la desconexión.** Con DirectShow, al desenchufar la cámara `read()`
  sigue devolviendo imágenes (negras, alternando entre dos, una por segundo), así que
  no basta con mirar los frames. La app da la cámara por perdida si se cumple
  cualquiera de estas condiciones:
  - Comprobación de salud (cada segundo): **todos** los deslizadores legibles devuelven
    -1 en `get` y además falla un `set` con su último valor válido. Ese `set` no
    cambia nada si la cámara sigue conectada. Un solo control a -1 no cuenta, porque
    puede ser un valor legítimo (p. ej. brillo -1).
  - Todas las lecturas tardan más de 0,8 s durante 3 s seguidos. Como una exposición
    larga también alarga las lecturas, si la cámara tiene deslizadores legibles esta
    señal solo cuenta si la comprobación de salud confirma la pérdida. Sin
    deslizadores legibles, basta con las lecturas lentas.
  - `read()` falla durante 2 s.
  - No llega ningún frame durante 3 s, en dos comprobaciones seguidas de la
    vigilancia (cada 0,5 s), para no reconectar por un bloqueo puntual de la
    interfaz. Es el caso de un driver bloqueado en `read()`. Mientras la
    cámara está ocupada con una orden lenta (aplicar formato, cargar configuración o
    restablecer) el límite sube a 15 s, y después de cada una hay 3 s más de gracia.
    Con **Abrir panel del driver** esta vigilancia queda suspendida mientras el panel
    bloquee la captura.

  Si durante más de 3 s solo llegan una o dos imágenes distintas (imagen congelada o
  alternante), solo se muestra un aviso, sin cerrar la cámara: una cámara tapada
  también puede provocarlo.
- **Reconexión automática.** Al perder la cámara, la vista previa muestra
  "⚠ Cámara desconectada. Esperando a que se vuelva a conectar…" y cada 2 s se
  comprueba en segundo plano si el mismo backend e índice vuelven a abrir y entregar
  un frame. Si la cámara se vuelve a perder poco después de reconectar, el intervalo
  se duplica en cada pérdida seguida (2, 4, 8, 16 y como máximo 30 s), y vuelve a 2 s
  cuando una conexión se mantiene sana más de 30 s. Mientras dura un sondeo, abrir
  otra cámara o buscar cámaras espera a que termine, como mucho 3 s. Los valores
  guardados para restaurar descartan las lecturas de -1 de un control (salvo que ya
  valiera -1 al abrir), para no restaurar una pérdida parcial. La conexión vieja de DirectShow no se recupera nunca, así que se abre una
  nueva. Al conseguirlo se restauran el formato aceptado y los valores de los
  controles que había justo antes de la pérdida, igual que con **Cargar
  configuración**, y se muestra "Cámara reconectada.". Los reintentos se detienen si
  pulsas **Buscar cámaras**, eliges otra cámara, cambias de backend o cierras la
  ventana.
  - Limitación: si hay varias cámaras, Windows puede asignar otro índice a la cámara
    reconectada. En ese caso se reabre la que ocupe ahora ese índice, o no se reconecta
    nunca. Usa **Buscar cámaras** y elige la correcta.
- Al cambiar de cámara o pulsar **Buscar cámaras**, la app espera a que el hilo de la
  cámara anterior la libere. Si pasados 3 s sigue colgado (driver bloqueado), el
  escaneo o la apertura siguen igualmente; ese hilo se conserva hasta que termine.
  En ese caso abrir o detectar el mismo índice puede fallar: espera unos segundos y
  vuelve a pulsar **Buscar cámaras**.

## Dónde se guardan los archivos

Las rutas no dependen del directorio desde el que se lanza la app, así que el
ejecutable se puede llevar a otro PC:

| Qué | Ruta por defecto en Windows | Cómo cambiarla |
|-----|-----------------------------|----------------|
| Configuración de cámaras (`webcam_config.json`) | `%APPDATA%\webcam-config\` | No se cambia; botón **Abrir carpeta de configuración** |
| Ajustes de la app (`app_settings.json`) | `%APPDATA%\webcam-config\` | Se escribe solo al cambiar la carpeta de capturas |
| Fotos | `Imágenes\Webcam Config` | Botones **Cambiar carpeta…** y **Abrir carpeta** del grupo Acciones |

- Las rutas salen de `QStandardPaths`: `AppDataLocation` para la configuración y
  `PicturesLocation` para las fotos. En Linux y macOS son las carpetas equivalentes
  del sistema. Si el sistema no informa la carpeta de imágenes, se usa
  `~/Pictures/Webcam Config`.
- Las carpetas solo se crean al guardar algo, no al arrancar.
- La carpeta de capturas elegida se recuerda en `app_settings.json`, sin usar el
  registro. Si ese archivo está dañado, la app avisa y vuelve a la carpeta por
  defecto.
- Si la carpeta de capturas ya no existe (p. ej. un USB que ya no está), al capturar
  se intenta crear. Si no se puede, se muestra el error en la ventana con la
  sugerencia de cambiar la carpeta; la app no se cierra.
- La ruta del archivo de configuración aparece en el tooltip de **Guardar/Cargar
  configuración** y en el mensaje al guardar.
- Compatibilidad con versiones anteriores: si aún no existe la configuración en
  `%APPDATA%\webcam-config\` pero sí `./webcam_config.json` en el directorio de trabajo, se lee
  como respaldo. Al guardar se escribe siempre en `%APPDATA%\webcam-config\`, conservando las cámaras
  del archivo antiguo, que no se borra ni se modifica.

## Requisitos del sistema

- Python 3.11 o superior (probado con 3.14.5 en Windows 11).
- **Windows**: no necesita nada más. Revisa *Configuración → Privacidad y seguridad →
  Cámara* y activa "Permitir que las aplicaciones de escritorio accedan a la cámara".
- **Linux**: tu usuario debe pertenecer al grupo `video`
  (`sudo usermod -aG video $USER`). Para ver los rangos reales de los controles instala
  `v4l-utils`, que trae `v4l2-ctl` (`sudo apt install v4l-utils` o el equivalente en
  tu distribución). Si no está instalado, el rango se descubre probando `set`
  (ver *Rangos de los controles*).
- **macOS**: la primera vez el sistema pide permiso de cámara para la Terminal (o para
  la app empaquetada). Si lo denegaste, actívalo en *Ajustes del Sistema → Privacidad y
  seguridad → Cámara*. AVFoundation expone muy pocos controles a través de OpenCV, así
  que lo normal es que se detecten pocos o ninguno.

## Instalación

```bash
cd webcam-config
python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux / macOS
source .venv/bin/activate

pip install -r requirements.txt
```

## Ejecución

```bash
python -m app.main
```

Al arrancar, la app busca cámaras y abre la primera que encuentra. La detección de
controles tarda unos segundos, y durante ese tiempo la imagen puede cambiar
brevemente porque se prueban los valores.

## Tests y estilo

```bash
pytest          # tests de config.py y de la lógica de rangos/detección (VideoCapture simulado)
ruff format .
ruff check .
```

## Empaquetado

```bash
pyinstaller --noconfirm webcam-config.spec
```

Genera `dist/webcam-config/` con el ejecutable `webcam-config.exe` (o
`webcam-config` en Linux/macOS). Copia la carpeta completa para distribuirlo.
La configuración y las fotos no se guardan junto al ejecutable, sino en
`%APPDATA%\webcam-config\` y en `Imágenes\Webcam Config` (ver *Dónde se guardan los archivos*), así
que el ejecutable funciona igual desde cualquier carpeta o PC. PyInstaller no hace compilación cruzada: genera el ejecutable
para el sistema en el que se ejecuta.

## Rangos de los controles

OpenCV no informa qué controles admite la cámara ni sus rangos. En Linux se usan los
de `v4l2-ctl --list-ctrls` si está instalado, tal cual. En los demás casos (Windows,
macOS, o Linux sin `v4l2-ctl`) el rango real **se descubre probando `set`** al abrir
la cámara, para cada deslizador detectado:

1. Se escribe el límite de búsqueda de cada extremo (tabla de abajo, ampliada con el
   valor actual). Si `get` lo confirma, ese es el límite; si `get` devuelve otro valor,
   el driver lo recortó y el límite es lo leído.
2. Si el driver lo rechaza (`set` devuelve `False`) o lo ignora, se hace una bisección
   sobre la rejilla del paso entre un valor válido y el extremo. Cuenta como aceptado
   el valor para el que `set` devuelve `True` y `get` lo confirma. El mínimo se busca
   desde el valor actual y el máximo sobre la rejilla que parte del mínimo, la misma
   que usa el deslizador, para que pueda llegar al máximo.
3. Al terminar se restaura el valor original. Después se reactivan los modos
   automáticos de solo escritura (ver *Limitaciones conocidas*).

Con paso 1, la búsqueda hace como máximo 2 × (1 + log2 del tamaño del rango de
búsqueda) + 1 llamadas a `set` por control: unas 21 para un rango de búsqueda de
0 … 511 y hasta 31 para el balance de blancos (1000 … 10000). Cada `set` tarda
≈17 ms con DirectShow, así que la búsqueda añade uno o dos segundos a la detección. El tooltip de cada control indica el origen del
rango: `detectado`, `v4l2-ctl` o `por defecto`.

Los rangos **por defecto** son solo el último recurso: se usan si la búsqueda no es
fiable (p. ej. el valor original queda fuera de lo encontrado). En ese caso, si el
valor leído al abrir la cámara queda fuera, el rango se amplía para incluirlo, y si un
valor pedido no es válido, la etiqueta "real" muestra lo que el driver aplicó.

| Control                | Búsqueda      | Por defecto Windows / macOS | Por defecto Linux |
|------------------------|---------------|-----------------------------|-------------------|
| Brillo                 | -255 … 255    | -64 … 255                   | -64 … 255         |
| Contraste              | 0 … 511       | 0 … 255                     | 0 … 255           |
| Saturación             | 0 … 511       | 0 … 255                     | 0 … 255           |
| Nitidez                | 0 … 255       | 0 … 255                     | 0 … 255           |
| Ganancia               | 0 … 511       | 0 … 255                     | 0 … 255           |
| Exposición             | -13 … 0 (Win/macOS, log2 s); 1 … 10000 (Linux) | -13 … 0 | 1 … 5000 (×100 µs) |
| Enfoque                | 0 … 1023      | 0 … 255                     | 0 … 1023          |
| Zoom                   | 0 … 1000      | 100 … 500                   | 0 … 500           |
| Balance de blancos (K) | 1000 … 10000  | 2000 … 6500                 | 2000 … 6500       |

Para los modos automáticos se prueban varios pares (activado, desactivado), porque
cada backend usa valores distintos: `1/0` y `0.75/0.25` en Windows, y `3/1` (modo
"aperture priority"/manual) y `0.75/0.25` en V4L2.

## Estructura

```
app/
  main.py     arranque (python -m app.main)
  camera.py   captura en un QThread, detección de controles, rangos v4l2-ctl
  ui.py       ventana principal
  config.py   guardar/cargar JSON por cámara
tests/        pytest (VideoCapture simulado en tests/fake_capture.py)
webcam-config.spec   configuración de PyInstaller
```

## Limitaciones conocidas

- Códec y FPS con la TE-9072 (medido): DirectShow no acepta MJPG. `set` devuelve
  `True`, pero el códec sigue en YUY2, así que a 1280x720 se queda en unos 2 FPS (a
  640x480, unos 20). Media Foundation da unos 30 FPS a 1280x720, pero con ese backend
  no se detecta ningún control (0 frente a 10 con DirectShow) y el códec se informa
  como "????". Otras webcams sí aceptan MJPG con DirectShow.

- `cap.set()` puede devolver `True` aunque el driver ignore el valor, por eso cada
  control se verifica con `get`.
- Algunos drivers no devuelven en `get` el estado real de los modos automáticos
  (p. ej. la autoexposición con DirectShow devuelve siempre -1). Si además se detectó
  el control manual que depende de ese modo, el modo aparece como casilla de **solo
  escritura**, rotulada "(el driver no confirma el estado)", y su etiqueta muestra
  "real: sin lectura": la app recuerda el último valor que escribió. Si no hay control
  manual que dependa de él, no aparece la casilla.
- Al terminar la detección, la app **vuelve a activar** esos modos automáticos de solo
  escritura, porque probar el control manual (p. ej. la exposición) suele pasar el
  driver a manual y dejar la imagen oscura. Se asume que la webcam arrancó en
  automático; si la tenías en manual, desmarca la casilla o mueve el control manual.
- `CAP_PROP_FPS` informa el valor nominal que acepta el driver, que puede no coincidir
  con los FPS reales; por eso se muestran los dos.
- Con DirectShow, las resoluciones altas pueden quedarse en pocos FPS si la cámara solo
  ofrece MJPG en esos tamaños.
