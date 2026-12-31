# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir spec building subtranslate.exe (GUI) + subtranslate-cli.exe (CLI) in one shared runtime."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"
STATIC = SRC / "subtranslate" / "static"
ICON = ROOT / "packaging" / "subtranslate.ico"

wv_datas, wv_bins, wv_hidden = collect_all("webview")
pn_datas, pn_bins, pn_hidden = collect_all("pythonnet")
cl_datas, cl_bins, cl_hidden = collect_all("clr_loader")

extra_datas = [(str(STATIC), "subtranslate/static"), *wv_datas, *pn_datas, *cl_datas]
extra_bins = [*wv_bins, *pn_bins, *cl_bins]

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

a_gui = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(SRC)],
    binaries=extra_bins,
    datas=extra_datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

a_cli = Analysis(
    [str(ROOT / "packaging" / "cli_launcher.py")],
    pathex=[str(SRC)],
    binaries=extra_bins,
    datas=extra_datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

MERGE((a_gui, "subtranslate", "subtranslate"), (a_cli, "subtranslate-cli", "subtranslate-cli"))

pyz_gui = PYZ(a_gui.pure)
exe_gui = EXE(
    pyz_gui,
    a_gui.scripts,
    [],
    exclude_binaries=True,
    name="subtranslate",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ICON) if ICON.exists() else None,
)

pyz_cli = PYZ(a_cli.pure)
exe_cli = EXE(
    pyz_cli,
    a_cli.scripts,
    [],
    exclude_binaries=True,
    name="subtranslate-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    icon=str(ICON) if ICON.exists() else None,
)

coll = COLLECT(
    exe_gui,
    a_gui.binaries,
    a_gui.datas,
    exe_cli,
    a_cli.binaries,
    a_cli.datas,
    strip=False,
    upx=False,
    name="subtranslate",
)
