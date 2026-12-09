#!/usr/bin/env bash
# Baut das Linux-AppImage: PyInstaller (Ordner) -> AppDir -> appimagetool.
# Braucht uv und libcairo2. Ergebnis: dist/Vektorwerk-<Version>-x86_64.AppImage
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD
VER=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' vektorwerk/app/__init__.py)
WORK=$ROOT/build/appimage
OUT=$ROOT/dist
rm -rf "$WORK" && mkdir -p "$WORK" "$OUT"

(cd vektorwerk && uv run --with pyinstaller pyinstaller --noconfirm --clean --log-level WARN \
  --distpath "$WORK/dist" --workpath "$WORK/pyi" "$ROOT/packaging/vektorwerk.spec")

APPDIR=$WORK/Vektorwerk.AppDir
mkdir -p "$APPDIR/usr/lib"
cp -a "$WORK/dist/Vektorwerk" "$APPDIR/usr/lib/vektorwerk"
cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/lib/vektorwerk/Vektorwerk" "$@"
EOF
chmod +x "$APPDIR/AppRun"
cp docs/logo.png "$APPDIR/vektorwerk.png"
cat > "$APPDIR/vektorwerk.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Vektorwerk
Comment=Bilder rein, druckfertige Vektoren raus
Exec=Vektorwerk
Icon=vektorwerk
Categories=Graphics;
Terminal=false
EOF

TOOL=${APPIMAGETOOL:-$HOME/.cache/vektorwerk/appimagetool-x86_64.AppImage}
if [ ! -x "$TOOL" ]; then
  mkdir -p "$(dirname "$TOOL")"
  curl -fsSL -o "$TOOL" https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
  chmod +x "$TOOL"
fi
ARCH=x86_64 "$TOOL" --appimage-extract-and-run --no-appstream "$APPDIR" "$OUT/Vektorwerk-$VER-x86_64.AppImage"
echo "Fertig: $OUT/Vektorwerk-$VER-x86_64.AppImage"
