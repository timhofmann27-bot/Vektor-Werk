# PyInstaller-Spezifikation der PC-Pakete (AppImage für Linux, Windows-Ordner mit Vektorwerk.exe).
# Linux:   packaging/build-appimage.sh
# Windows: .github/workflows/desktop.yml (CAIRO_DLLS = Ordner mit libcairo-2.dll und Abhängigkeiten aus MSYS2)
import glob
import os
import subprocess
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", "vektorwerk"))  # noqa: F821 (SPECPATH setzt PyInstaller)
LOGO = os.path.abspath(os.path.join(SPECPATH, "..", "docs", "logo.png"))  # noqa: F821

binaries = []
if sys.platform == "win32":
    cdir = os.environ.get("CAIRO_DLLS") or ""
    dlls = glob.glob(os.path.join(cdir, "*.dll"))
    if not dlls:
        raise SystemExit("CAIRO_DLLS zeigt auf keinen Ordner mit DLLs (MSYS2 mingw64/bin).")
    binaries += [(d, "cairo") for d in dlls]
else:
    # libcairo wird von cairocffi per dlopen geladen – PyInstaller findet sie nicht von selbst
    out = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True).stdout
    libs = [ln.split("=>")[-1].strip() for ln in out.splitlines() if "libcairo.so.2 " in ln and "x86-64" in ln]
    if not libs:
        raise SystemExit("libcairo.so.2 nicht gefunden (Paket libcairo2 installieren).")
    binaries.append((libs[0], "."))

datas = [(os.path.join(ROOT, "app", "static"), os.path.join("app", "static"))]
datas += collect_data_files("cairosvg") + collect_data_files("cairocffi")
# Kundendateien: pdfium (PDF/AI) bringt libpdfium + version.json mit, pillow-heif (HEIC) libheif
datas += collect_data_files("pypdfium2") + collect_data_files("pypdfium2_raw")
binaries += collect_dynamic_libs("pypdfium2_raw") + collect_dynamic_libs("pillow_heif")
for pkg in ("cairosvg", "cairocffi", "fastapi", "pydantic", "uvicorn", "starlette", "python-multipart", "mcp",
            "pypdfium2", "pillow_heif"):
    try:
        datas += copy_metadata(pkg)
    except Exception:
        pass

hiddenimports = ["app", "app.main", "app.engine", "app.export", "app.pdfvec", "app.product", "app.mcp_server", "app.rasterize",
                 "pypdfium2", "pypdfium2_raw", "pypdfium2_cfg", "pillow_heif"]
hiddenimports += collect_submodules("mcp", filter=lambda n: not n.startswith(("mcp.cli", "mcp.os")))
hiddenimports += collect_submodules("uvicorn") + ["multipart", "python_multipart"]

a = Analysis(  # noqa: F821
    [os.path.join(ROOT, "desktop.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "matplotlib", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Vektorwerk",
    console=False,
    icon=LOGO if sys.platform == "win32" else None,
    upx=False,
)
# Zweites Programm mit Konsole für den MCP-Server über stdio (Vektorwerk.exe hat unter Windows keine Konsole)
exe_mcp = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Vektorwerk-MCP",
    console=True,
    icon=LOGO if sys.platform == "win32" else None,
    upx=False,
)
coll = COLLECT(exe, exe_mcp, a.binaries, a.datas, name="Vektorwerk", upx=False)  # noqa: F821
