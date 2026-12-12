"""Vektorwerk – lokaler Webserver.

Start:  uv run uvicorn app.main:app --port 8765
"""

from __future__ import annotations

import base64
import io
import os
import secrets
import json
import re
import time
import unicodedata
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import __version__
from .engine import PRESETS, WORK as _WORK, Options, vectorize
from .rasterize import RasterError, to_png
from .export import PROOF_SUFFIX, SUFFIX, FilmError, build_zip, convert, film_opts, plot_opts, png_dpi, proof_pdf, safe_name

STATIC = Path(__file__).parent / "static"
PROJECTS = Path(os.environ.get("VEKTORWERK_PROJECTS") or Path(__file__).resolve().parent.parent / "projekte")
MAX_PROJECT = 300 * 1024 * 1024
MAX_UPLOAD = 40 * 1024 * 1024
MAX_SVG = 60 * 1024 * 1024

# MCP-Server für Claude & Co. unter /mcp – nur aktiv mit VEKTORWERK_MCP_TOKEN (Zugang per Bearer-Token).
# Ausgaben gibt es als Download-Link unter /mcp-dateien/…, 24 Stunden gültig. Basis der Links: VEKTORWERK_PUBLIC_URL.
_MCP_TOKEN = os.environ.get("VEKTORWERK_MCP_TOKEN", "").strip()
_mcp_app = _mcp = None
if _MCP_TOKEN:
    if len(_MCP_TOKEN) < 24:
        raise SystemExit("VEKTORWERK_MCP_TOKEN ist zu kurz (mindestens 24 Zeichen).")
    from .mcp_server import http_app

    _mcp_app, _mcp = http_app(_MCP_TOKEN, os.environ.get("VEKTORWERK_PUBLIC_URL", ""))


@asynccontextmanager
async def _lifespan(_app):
    if _mcp is None:
        yield
        return
    async with _mcp.session_manager.run():
        yield


app = FastAPI(title="Vektorwerk", lifespan=_lifespan)

# Optionaler Passwortschutz zum Teilen (z. B. per Tailscale Funnel):
# VEKTORWERK_PASSWORD gesetzt -> Browser fragt nach Benutzer/Passwort (Benutzername egal).
_PASSWORD = os.environ.get("VEKTORWERK_PASSWORD", "")
# VEKTORWERK_PER_VISITOR=1 -> jeder Browser bekommt per Cookie einen eigenen Projektordner
# (für öffentliche Server, damit niemand fremde Projekte sieht).
_PER_VISITOR = os.environ.get("VEKTORWERK_PER_VISITOR", "") not in ("", "0", "false")
_VISITOR_COOKIE = "vw_id"
_VISITOR_RE = re.compile(r"^[A-Za-z0-9_-]{22,64}$")
_VISITOR_QUOTA = int(os.environ.get("VEKTORWERK_VISITOR_QUOTA_MB", "500")) * 1024 * 1024


@app.middleware("http")
async def _auth(request: Request, call_next):
    # /mcp prüft sein eigenes Token, Download-Links sind zufällig und kurzlebig
    if _PASSWORD and not (_mcp_app and request.url.path.startswith(("/mcp", "/mcp-dateien/"))):
        ok = False
        h = request.headers.get("authorization", "")
        if h.lower().startswith("basic "):
            try:
                pw = base64.b64decode(h[6:]).decode("utf-8", "replace").partition(":")[2]
                ok = secrets.compare_digest(pw.encode(), _PASSWORD.encode())
            except Exception:
                ok = False
        if not ok:
            return Response("Passwort erforderlich.", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="Vektorwerk", charset="UTF-8"'})
    if not _PER_VISITOR:
        return await call_next(request)
    vid = request.cookies.get(_VISITOR_COOKIE, "")
    new = not _VISITOR_RE.fullmatch(vid)
    if new:
        vid = secrets.token_urlsafe(24)
    request.state.visitor = vid
    response = await call_next(request)
    if new:
        response.set_cookie(_VISITOR_COOKIE, vid, max_age=400 * 86400, httponly=True,
                            secure=request.url.scheme == "https" or
                            request.headers.get("x-forwarded-proto") == "https",
                            samesite="lax")
    return response


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


# Plattform: "server" (Browser/Server), "desktop" (PC-Paket, setzt desktop.py)
_PLATFORM = os.environ.get("VEKTORWERK_PLATFORM", "server")
LAST_PING = {"t": time.time(), "n": 0}  # Herzschlag der offenen Seite (nur PC-Paket: beendet sich ohne)


@app.get("/api/info")
def info() -> dict:
    return {"version": __version__, "platform": _PLATFORM}


@app.post("/api/ping")
def ping() -> dict:
    LAST_PING["t"] = time.time()
    LAST_PING["n"] += 1
    return {"ok": True}


@app.get("/api/presets")
def presets() -> dict:
    return PRESETS


def _json_list(raw: str | None, kind, name: str, max_len: int = 64):
    if not raw:
        return None
    try:
        val = json.loads(raw)
        assert isinstance(val, list) and len(val) <= max_len
        return [kind(v) for v in val]
    except Exception as e:
        raise HTTPException(400, f"Ungültiger Parameter „{name}“.") from e


@app.post("/api/rasterize")
def api_rasterize(file: UploadFile = File(...), width_cm: float = Form(28.0)) -> Response:
    """Kundendatei (PDF/AI, SVG, HEIC) → PNG; danach geht sie wie ein normales Bild weiter."""
    data = file.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Datei zu groß (max. 40 MB).")
    try:
        with _WORK:  # pdfium ist nicht threadsicher
            png, _ = to_png(data, max(1.0, min(float(width_cm), 200.0)))
    except RasterError as e:
        raise HTTPException(415, str(e)) from e
    except Exception as e:
        raise HTTPException(500, f"Datei konnte nicht gelesen werden: {e}") from e
    return Response(png, media_type="image/png")


@app.post("/api/vectorize")
def api_vectorize(
    file: UploadFile = File(...),
    preset: str = Form("siebdruck"),
    colors: int = Form(0),
    smoothing: float | None = Form(None),
    speckle: int | None = Form(None),
    background: str = Form("outside"),
    width_cm: float = Form(28.0),
    palette: str | None = Form(None),
    merge: str | None = Form(None),
    hidden: str | None = Form(None),
    underbase: bool = Form(False),
    choke_mm: float = Form(0.3),
    paint: UploadFile | None = File(None),
    min_line_mm: float | None = Form(None),
    fix_thin: bool = Form(False),
) -> JSONResponse:
    data = file.file.read(MAX_UPLOAD + 1)
    paint_png = paint.file.read(MAX_UPLOAD + 1) if paint is not None else None
    if paint_png is not None and len(paint_png) > MAX_UPLOAD:
        raise HTTPException(413, "Pinsel-Daten zu groß.")
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Datei zu groß (max. 40 MB).")
    if preset not in PRESETS:
        raise HTTPException(400, "Unbekanntes Preset.")
    if background not in ("outside", "all", "keep"):
        raise HTTPException(400, "Unbekannter Hintergrund-Modus.")
    opts = Options(
        preset=preset,
        colors=max(0, min(int(colors), 32)),
        smoothing=None if smoothing is None else max(0.0, min(float(smoothing), 6.0)),
        speckle=None if speckle is None else max(1, min(int(speckle), 60)),
        background=background,
        width_cm=max(1.0, min(float(width_cm), 200.0)),
        palette=_json_list(palette, str, "palette"),
        merge=_json_list(merge, int, "merge"),
        hidden=_json_list(hidden, int, "hidden") or [],
        underbase=bool(underbase),
        choke_mm=max(0.0, min(float(choke_mm), 3.0)),
        paint=paint_png or None,
        min_line_mm=None if min_line_mm is None else max(0.05, min(float(min_line_mm), 5.0)),
        fix_thin=bool(fix_thin),
    )
    try:
        # vtracer/OpenCV parallel in mehreren Threads -> Absturz (Segfault) beobachtet; lokal reicht seriell
        with _WORK:
            r = vectorize(data, opts)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # z. B. kein gültiges Bild
        raise HTTPException(422, f"Bild konnte nicht verarbeitet werden: {e}") from e
    return JSONResponse({
        "svg": r.svg,
        "width": r.width,
        "height": r.height,
        "background": r.background,
        "warnings": r.warnings,
        "palette": r.palette,
        "check": r.check,
        "motif_frac": r.motif_frac,
        "motif_hfrac": r.motif_hfrac,
        "check_png": ("data:image/png;base64," + base64.b64encode(r.check_png).decode()) if r.check_png else None,
        "layers": [
            {"hex": l.hex, "share": float(l.share), "paths": len(l.paths), "nodes": l.nodes,
             "is_bg": l.is_bg, "pi": l.pi, "role": l.role}
            for l in r.layers
        ],
    })


MAX_ZIP_ITEMS = 50


_TRANSLIT = str.maketrans({"ı": "i", "ł": "l", "Ł": "L", "ß": "ss", "đ": "d", "Đ": "D", "ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "œ": "oe"})


def _disposition(fname: str) -> str:
    """Content-Disposition, die auch Namen wie „Yıldız Döner“ übersteht: Header sind nur Latin-1,
    daher ASCII-Ersatz in filename und der echte Name als filename* (RFC 5987)."""
    ascii_name = unicodedata.normalize("NFKD", fname.translate(_TRANSLIT)).encode("ascii", "ignore").decode("ascii")
    ascii_name = re.sub(r'["\\\r\n]', "_", ascii_name).strip() or "datei"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(fname, safe='')}"


async def _form(request: Request) -> dict[str, str]:
    """Formular selbst lesen: Starlette begrenzt Textfelder sonst auf 1 MB, große Motive brächen ab."""
    try:
        form = await request.form(max_files=0, max_fields=20, max_part_size=MAX_SVG * 2)
    except Exception as e:
        raise HTTPException(413 if "size" in str(e).lower() else 400, "Anfrage zu groß oder ungültig.") from e
    out = {}
    for k, v in form.items():
        if not isinstance(v, str):
            raise HTTPException(400, "Unerwartete Datei in der Anfrage.")
        out[k] = v
    return out


def _film_arg(raw: str) -> dict:
    try:
        return film_opts(json.loads(raw or "{}"))
    except Exception as e:
        raise HTTPException(400, "Ungültige Filmoptionen.") from e


def _plot_arg(raw: str) -> dict:
    try:
        return plot_opts(json.loads(raw or "{}"))
    except Exception as e:
        raise HTTPException(400, "Ungültige Plotteroptionen.") from e


def _export_sync(svg: str, fmt: str, base: str, width_cm: float, meta: str, film: dict | None = None,
                 plot: dict | None = None) -> Response:
    if fmt == "proof":  # Freigabe-PDF für Kunden: Daten und Farben berechnet die Oberfläche
        try:
            m = json.loads(meta or "{}")
            assert isinstance(m, dict) and len(meta) < 100_000
        except Exception as e:
            raise HTTPException(400, "Ungültige Angaben für die Freigabe.") from e
        try:
            with _WORK:
                body = proof_pdf(svg, m, base)
        except Exception as e:
            raise HTTPException(500, f"Export fehlgeschlagen: {e}") from e
        return Response(body, media_type="application/pdf", headers={"Content-Disposition": _disposition(base + PROOF_SUFFIX)})
    try:
        with _WORK:
            body, mime = convert(svg, fmt, max(1.0, min(width_cm, 200.0)), base, film, plot)
    except FilmError as e:
        raise HTTPException(422, str(e)) from e
    except Exception as e:
        raise HTTPException(500, f"Export fehlgeschlagen: {e}") from e
    headers = {"Content-Disposition": _disposition(base + SUFFIX[fmt])}
    if fmt == "png":
        headers["X-Vektorwerk-Dpi"] = str(png_dpi(body))
    return Response(body, media_type=mime, headers=headers)


@app.post("/api/export")
async def api_export(request: Request) -> Response:
    f = await _form(request)
    svg, fmt = f.get("svg"), f.get("fmt", "")
    if not svg:
        raise HTTPException(400, "SVG fehlt.")
    if len(svg) > MAX_SVG:
        raise HTTPException(413, "SVG zu groß.")
    if fmt not in SUFFIX and fmt != "proof":
        raise HTTPException(400, "Unbekanntes Format.")
    try:
        width = float(f.get("width_cm") or 28.0)
    except ValueError as e:
        raise HTTPException(400, "Ungültige Breite.") from e
    return await run_in_threadpool(_export_sync, svg, fmt, safe_name(f.get("name") or "motiv"), width, f.get("meta", ""),
                                   _film_arg(f.get("film", "")), _plot_arg(f.get("plot", "")))


def _zip_sync(its: list, fmts: list, film: dict | None = None, plot: dict | None = None) -> Response:
    try:
        with _WORK:
            body = build_zip(its, fmts, film, plot)
    except FilmError as e:
        raise HTTPException(422, str(e)) from e
    except Exception as e:
        raise HTTPException(500, f"ZIP fehlgeschlagen: {e}") from e
    return Response(body, media_type="application/zip", headers={"Content-Disposition": _disposition("Vektorwerk-Motive.zip")})


@app.post("/api/zip")
async def api_zip(request: Request) -> Response:
    f = await _form(request)
    items, formats = f.get("items", ""), f.get("formats", "")
    if len(items) > MAX_SVG * 2:
        raise HTTPException(413, "Zu viele Daten.")
    try:
        its = json.loads(items)
        fmts = [x for x in json.loads(formats) if x in SUFFIX and x != "dxf"]
        assert isinstance(its, list) and its and fmts
        for it in its:
            assert isinstance(it, dict) and isinstance(it.get("svg"), str)
    except Exception as e:
        raise HTTPException(400, "Ungültige Anfrage.") from e
    if len(its) > MAX_ZIP_ITEMS:
        raise HTTPException(413, f"Höchstens {MAX_ZIP_ITEMS} Motive pro ZIP.")
    return await run_in_threadpool(_zip_sync, its, fmts, _film_arg(f.get("film", "")), _plot_arg(f.get("plot", "")))


# ---------------------------------------------------------------- Projekte
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")


def _pdir(request: Request) -> Path:
    vid = getattr(request.state, "visitor", None)
    return PROJECTS / "besucher" / vid if vid else PROJECTS


def _pfile(base: Path, pid: str, meta: bool = False) -> Path:
    if not _ID.fullmatch(pid):
        raise HTTPException(400, "Ungültige Projekt-ID.")
    return base / (f"{pid}.meta.json" if meta else f"{pid}.json")


@app.get("/api/projects")
def list_projects(request: Request) -> list:
    base = _pdir(request)
    if not base.exists():
        return []
    out = []
    for m in base.glob("*.meta.json"):
        try:
            out.append(json.loads(m.read_text("utf-8")))
        except Exception:
            continue
    return sorted(out, key=lambda x: -x.get("updated", 0))


@app.get("/api/projects/{pid}")
def get_project(pid: str, request: Request) -> FileResponse:
    f = _pfile(_pdir(request), pid)
    if not f.exists():
        raise HTTPException(404, "Projekt nicht gefunden.")
    return FileResponse(f, media_type="application/json")


def _store_project(base: Path, pid: str, body: bytes) -> dict:
    f = _pfile(base, pid)
    if len(body) > MAX_PROJECT:
        raise HTTPException(413, "Projekt zu groß.")
    if _PER_VISITOR and base.exists():
        used = sum(x.stat().st_size for x in base.glob("*.json") if x != f)
        if used + len(body) > _VISITOR_QUOTA:
            raise HTTPException(507, "Speicherplatz für Projekte voll – alte Projekte löschen.")
    try:
        doc = json.loads(body)
        assert isinstance(doc, dict) and isinstance(doc.get("files"), list)
    except Exception as e:
        raise HTTPException(400, "Ungültige Projektdaten.") from e
    base.mkdir(parents=True, exist_ok=True)
    meta = {"id": pid, "name": str(doc.get("name") or pid)[:120], "updated": time.time(),
            "files": len(doc["files"]), "autosave": pid == "autosave",
            "thumb": next((x.get("thumb") for x in doc["files"] if isinstance(x, dict) and x.get("thumb")), None)}
    order = doc.get("order") if isinstance(doc.get("order"), dict) else {}
    for k in ("kunde", "auftrag"):  # Auftragsdaten für Liste und Suche
        if isinstance(order.get(k), str) and order[k].strip():
            meta[k] = order[k].strip()[:80]
    tmp = f.with_suffix(".tmp")
    tmp.write_bytes(body)
    tmp.replace(f)
    _pfile(base, pid, True).write_text(json.dumps(meta), "utf-8")
    return meta


@app.put("/api/projects/{pid}")
async def save_project(pid: str, request: Request) -> dict:
    return _store_project(_pdir(request), pid, await request.body())


# Sicherung: alle Projekte als ZIP (je Projekt eine .vektorwerk-Datei = das Projekt-JSON)
@app.get("/api/projects-backup")
def backup_projects(request: Request) -> Response:
    base = _pdir(request)
    buf = io.BytesIO()
    used: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(base.glob("*.json")) if base.exists() else []:
            if f.name.endswith(".meta.json") or f.stem == "autosave":
                continue
            try:
                name = str(json.loads(_pfile(base, f.stem, True).read_text("utf-8")).get("name") or f.stem)
            except Exception:
                name = f.stem
            n, k = safe_name(name), 2
            while n in used:
                n, k = f"{safe_name(name)}_{k}", k + 1
            used.add(n)
            z.write(f, f"{n}.vektorwerk")
    stamp = time.strftime("%Y-%m-%d")
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": _disposition(f"Vektorwerk-Sicherung-{stamp}.zip")})


def _new_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:50] or "projekt"
    return f"{slug}-{secrets.token_hex(3)}"


@app.post("/api/projects-restore")
async def restore_projects(request: Request, file: UploadFile = File(...)) -> dict:
    data = await file.read(MAX_PROJECT * 2 + 1)
    if len(data) > MAX_PROJECT * 2:
        raise HTTPException(413, "Sicherung zu groß.")
    docs: list[bytes] = []
    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for info in z.infolist()[:500]:
                    if info.is_dir() or info.filename.endswith(".meta.json") or info.file_size > MAX_PROJECT:
                        continue
                    if info.filename.lower().endswith((".vektorwerk", ".json")):
                        docs.append(z.read(info))
        except zipfile.BadZipFile as e:
            raise HTTPException(400, "Die ZIP-Datei ist beschädigt.") from e
    else:
        docs.append(data)
    base = _pdir(request)
    names = []
    for body in docs:
        try:
            name = str(json.loads(body).get("name") or "Projekt")
        except Exception:
            continue
        try:
            names.append(_store_project(base, _new_id(name), body)["name"])
        except HTTPException:
            continue
    if not names:
        raise HTTPException(400, "Keine Vektorwerk-Projekte in der Datei gefunden.")
    return {"restored": len(names), "names": names}


@app.delete("/api/projects/{pid}")
def delete_project(pid: str, request: Request) -> dict:
    base = _pdir(request)
    for f in (_pfile(base, pid), _pfile(base, pid, True)):
        f.unlink(missing_ok=True)
    return {"ok": True}


@app.get("/mcp-dateien/{tok}/{name}")
def mcp_file(tok: str, name: str) -> FileResponse:
    from .mcp_server import served_file

    p = served_file(tok, name) if _mcp_app else None
    if p is None:
        raise HTTPException(404, "Link abgelaufen oder unbekannt.")
    return FileResponse(p, headers={"Content-Disposition": _disposition(name), "Cache-Control": "private, no-store"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
if _mcp_app:
    app.mount("/", _mcp_app)  # bedient nur /mcp; alles andere beantworten die Routen oben
