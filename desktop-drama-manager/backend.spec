# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the standalone smart-edit backend sidecar."""
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve()
PROJECT = ROOT.parent
WEB_DIR = PROJECT / "frontend" / "drama-dist"

# Conda 的 Python 把 _ctypes/_bz2 的依赖 DLL 放在 base 环境的 Library/bin，
# PyInstaller 不会自动从 venv 外部解析它们。
CONDA_BIN = Path(sys.base_prefix) / "Library" / "bin"
extra_binaries = [
    (str(CONDA_BIN / name), ".")
    for name in ("ffi.dll", "libbz2.dll")
    if (CONDA_BIN / name).is_file()
]

if not (WEB_DIR / "index.html").is_file():
    raise SystemExit(f"缺少独立前端构建产物：{WEB_DIR / 'index.html'}，请先运行 build:standalone")

hiddenimports = [
    "app.standalone.api",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.protocols.websockets.wsproto_impl",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "h11",
    "httptools",
    "websockets",
    "watchfiles",
    "multipart",
    "multipart.multipart",
    "python_multipart",
]

a = Analysis(
    [str(PROJECT / "backend" / "drama_main.py")],
    pathex=[str(PROJECT / "backend")],
    binaries=extra_binaries,
    datas=[(str(WEB_DIR), "web")],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas", "IPython", "jupyter"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="zly-drama-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="zly-drama-backend",
)
