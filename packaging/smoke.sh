#!/usr/bin/env bash
# Smoke-Test eines gebauten PC-Pakets (AppImage oder Vektorwerk.exe): startet es ohne Browser und prüft
# Vektorisieren, PDF (eigener Schreiber), PNG und Freigabe-PDF (beide über Cairo) und die Oberfläche.
# Aufruf aus dem Repo-Ordner: packaging/smoke.sh <Programm>
set -euo pipefail
BIN=$1
PORT=${PORT:-8799}
URL="http://127.0.0.1:$PORT"
T=$(mktemp -d)
"$BIN" --no-browser --port "$PORT" > "$T/log" 2>&1 &
P=$!
trap 'kill $P 2>/dev/null || true; cat "$T/log"' EXIT
for _ in $(seq 120); do curl -sf "$URL/api/info" -o "$T/info" && break; sleep 0.5; done
cat "$T/info"; echo
grep -q '"platform":"desktop"' "$T/info"
curl -sf -F "file=@docs/logo.png" "$URL/api/vectorize" -o "$T/v.json"
grep -q '"layers"' "$T/v.json"
curl -sf -F "svg=<packaging/smoke.svg" -F fmt=pdf -F name=smoke "$URL/api/export" -o "$T/out.pdf"
curl -sf -F "svg=<packaging/smoke.svg" -F fmt=png -F width_cm=5 "$URL/api/export" -o "$T/out.png"
curl -sf -F "svg=<packaging/smoke.svg" -F fmt=proof -F 'meta={"title":"Test"}' "$URL/api/export" -o "$T/proof.pdf"
head -c 4 "$T/out.pdf" | grep -q '%PDF'
head -c 4 "$T/proof.pdf" | grep -q '%PDF'
head -c 8 "$T/out.png" | grep -q 'PNG'
curl -sf "$URL/" -o "$T/index.html"
grep -q "Vektorwerk" "$T/index.html"
echo "Smoke-Test OK"
