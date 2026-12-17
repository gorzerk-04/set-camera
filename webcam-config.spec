# PyInstaller: pyinstaller --noconfirm webcam-config.spec
# Resultado: dist/webcam-config/webcam-config(.exe)

a = Analysis(
    ["app/main.py"],
    pathex=["."],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    # Módulos de Qt que la app no usa: reducen mucho el tamaño.
    excludes=[
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebEngineQuick",
        "PySide6.QtPdf",
        "PySide6.QtPdfWidgets",
        "PySide6.Qt3DCore",
        "PySide6.QtQuick",
        "PySide6.QtQml",
        "PySide6.QtMultimedia",
        "tkinter",
        "pytest",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="webcam-config",
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="webcam-config", upx=False)
