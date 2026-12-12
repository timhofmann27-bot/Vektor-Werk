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
# Kundendateien: PDF (pdfium) und HEIC (libheif) als PNG
curl -sf -F "file=@$T/out.pdf" -F width_cm=5 "$URL/api/rasterize" -o "$T/r_pdf.png"
curl -sf -F "file=@packaging/smoke.heic" "$URL/api/rasterize" -o "$T/r_heic.png"
head -c 8 "$T/r_pdf.png" | grep -q 'PNG'
head -c 8 "$T/r_heic.png" | grep -q 'PNG'
curl -sf "$URL/" -o "$T/index.html"
grep -q "Vektorwerk" "$T/index.html"
# MCP über stdio: Windows hat dafür Vektorwerk-MCP.exe (mit Konsole), sonst dasselbe Programm mit --mcp
case "$BIN" in *.exe) MCP=("$(dirname "$BIN")/Vektorwerk-MCP.exe") ;; *) MCP=("$BIN" --mcp) ;; esac
: > "$T/mcp.out"
# stdin offen lassen, bis die Werkzeugliste da ist – bei sofortigem EOF beendet sich der Server sonst manchmal vorher
{ printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"1"}}}' \
    '{"jsonrpc":"2.0","method":"notifications/initialized"}' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
  for _ in $(seq 180); do grep -q '"name":"sticker"' "$T/mcp.out" && break; sleep 0.5; done
} | timeout 120 "${MCP[@]}" >> "$T/mcp.out" 2> "$T/mcp.err" || echo "MCP-Programm beendet mit $?"
if ! grep -q '"name":"sticker"' "$T/mcp.out"; then
  echo "MCP-Ausgabe:"; head -c 2000 "$T/mcp.out"; echo; echo "MCP-Fehler:"; tail -40 "$T/mcp.err"; exit 1
fi
echo "MCP OK"
echo "Smoke-Test OK"
