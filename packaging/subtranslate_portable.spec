# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller single-file standalone portable EXE spec for subtranslate."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"
STATIC = SRC / "subtranslate" / "static"
ICON = ROOT / "packaging" / "subtranslate.ico"

wv_datas, wv_bins, wv_hidden = collect_all("webview")
pn_datas, pn_bins, pn_hidden = collect_all("pythonnet")
cl_datas, cl_bins, cl_hidden = collect_all("clr_loader")

hidden = [
    *wv_hidden,
    *pn_hidden,
    *cl_hidden,
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "tkinter",
    "tkinter.filedialog",
]

excludes = [
    "pytest",
    "unittest",
    "torch",
    "numpy",
    "scipy",
    "matplotlib",
    "cv2",
    "faster_whisper",
]

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(SRC)],
    binaries=[*wv_bins, *pn_bins, *cl_bins],
    datas=[(str(STATIC), "subtranslate/static"), *wv_datas, *pn_datas, *cl_datas],
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="subtranslate-portable",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,
    icon=str(ICON) if ICON.exists() else None,
)
