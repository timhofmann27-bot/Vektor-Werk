"""Vektorwerk als MCP-Server: Claude (oder ein anderer MCP-Client) erzeugt Druckdateien direkt.

Lokal (stdio):   uv run python -m app.mcp_server          (Eingabe: Dateipfade, Ausgabe: Ordner)
Server (HTTP):   main.py hängt /mcp ein, wenn VEKTORWERK_MCP_TOKEN gesetzt ist
                 (Eingabe: bild_base64 oder https-Adresse, Ausgabe: Download-Links für 24 Stunden)
"""

from __future__ import annotations

import base64
import binascii
import http.client
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import socket
import ssl
import tempfile
import time
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote, urljoin, urlsplit

import cairosvg
from pydantic import Field

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import __version__
from . import product as P
from .engine import PRESETS, WORK, Options, vectorize
from .rasterize import RasterError, ensure_raster, sniff
from .export import PROOF_SUFFIX, SUFFIX, FilmError, convert, proof_pdf, safe_name

MAX_IN = 20 * 1024 * 1024
FETCH_TIMEOUT = 15
FILES_TTL = 24 * 3600
FILES_DIR = Path(os.environ.get("VEKTORWERK_MCP_FILES") or Path(tempfile.gettempdir()) / "vektorwerk-mcp")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,40}$")


class Fehler(ToolError):
    """Fehler mit verständlicher Meldung für den Nutzer."""


class _Mode:
    remote = False      # Server-Betrieb: keine lokalen Pfade, Ausgabe als Link
    public_url = ""     # z. B. https://example.org (für die Download-Links)


MODE = _Mode()

INSTRUCTIONS = """Vektorwerk macht aus Bildern (PNG, JPG, WebP, HEIC) und Kundendateien (PDF, Illustrator-.ai mit PDF-Inhalt, SVG) druckfertige Vektordateien.
- T-Shirts/Textil: textil_dateien (Siebdruck, Flex/Flock, DTF). breite_cm = Druckbreite des Motivs.
- Sticker: sticker. druckerei wählt Schnittlinie, Beschnitt und Weißdruck passend zur Druckerei (siehe druckereien).
  Kontur-Sticker folgen dem Motiv; Rechteck/Kreis/Oval/Abgerundet haben feste Maße.
- Aufnäher: aufnaeher. Buttons: button.
Jedes Werkzeug liefert eine Prüfliste (ok/Warnung) – Warnungen dem Nutzer nennen.
Mit kunde/auftrag/stueckzahl/notiz entsteht zusätzlich ein Freigabe-PDF für den Kunden."""


# ---------------------------------------------------------------- Eingabe
def _public_ip(ip: str) -> bool:
    a = ipaddress.ip_address(ip.split("%")[0])
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_global and not a.is_multicast


class _PinnedHTTPS(http.client.HTTPSConnection):
    """Verbindet zur vorher geprüften IP (kein Umweg über eine zweite DNS-Antwort), Zertifikat für den Hostnamen."""

    def __init__(self, host: str, ip: str, port: int, **kw):
        super().__init__(host, port, **kw)
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def fetch_url(url: str, hops: int = 3) -> bytes:
    """Bild von einer https-Adresse laden – nur öffentliche Server, höchstens 20 MB und 15 Sekunden."""
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        raise Fehler("Nur https-Adressen sind erlaubt.")
    port = u.port or 443
    try:
        ips = sorted({i[4][0] for i in socket.getaddrinfo(u.hostname, port, type=socket.SOCK_STREAM)})
    except socket.gaierror as e:
        raise Fehler("Adresse nicht gefunden.") from e
    if not ips or not all(_public_ip(ip) for ip in ips):
        raise Fehler("Adresse nicht erlaubt (nur öffentliche Server).")
    deadline = time.monotonic() + FETCH_TIMEOUT
    conn = _PinnedHTTPS(u.hostname, ips[0], port, timeout=FETCH_TIMEOUT, context=ssl.create_default_context())
    try:
        conn.request("GET", (u.path or "/") + (f"?{u.query}" if u.query else ""),
                     headers={"User-Agent": f"Vektorwerk/{__version__}", "Accept": "image/*"})
        r = conn.getresponse()
        if r.status in (301, 302, 303, 307, 308):
            loc = r.getheader("location")
            if not loc or hops <= 0:
                raise Fehler("Zu viele Weiterleitungen.")
            return fetch_url(urljoin(url, loc), hops - 1)
        if r.status != 200:
            raise Fehler(f"Bild konnte nicht geladen werden (HTTP {r.status}).")
        buf = bytearray()
        while chunk := r.read(65536):
            buf += chunk
            if len(buf) > MAX_IN:
                raise Fehler("Bild zu groß (höchstens 20 MB).")
            if time.monotonic() > deadline:
                raise Fehler("Zeitüberschreitung beim Laden des Bildes.")
        return bytes(buf)
    except (OSError, http.client.HTTPException) as e:
        raise Fehler(f"Bild konnte nicht geladen werden: {e}") from e
    finally:
        conn.close()


def _load(bild: str | None, bild_base64: str | None, dateiname: str | None) -> tuple[bytes, str, Path | None]:
    """Bilddaten, Motivname und (lokal) der Pfad des Bildes."""
    src = None
    if bild_base64:
        s = bild_base64.split(",", 1)[1] if bild_base64.startswith("data:") else bild_base64
        if len(s) > MAX_IN * 4 // 3 + 16:
            raise Fehler("Bild zu groß (höchstens 20 MB).")
        try:
            data = base64.b64decode(re.sub(r"\s+", "", s), validate=True)
        except (binascii.Error, ValueError) as e:
            raise Fehler("bild_base64 ist kein gültiges Base64.") from e
        name = dateiname or "motiv"
    elif bild and re.match(r"^[a-z][a-z0-9+.-]*://", bild, re.I):
        data = fetch_url(bild)
        name = dateiname or Path(urlsplit(bild).path).name or "motiv"
    elif bild:
        if MODE.remote:
            raise Fehler("Auf dem Server gibt es keine lokalen Dateien: Bild als bild_base64 (mit dateiname) "
                             "oder als https-Adresse in bild übergeben.")
        src = Path(bild).expanduser()
        if not src.is_file():
            raise Fehler(f"Datei nicht gefunden: {src}")
        if src.stat().st_size > 2 * MAX_IN:
            raise Fehler("Bild zu groß (höchstens 40 MB).")
        data = src.read_bytes()
        name = dateiname or src.name
    else:
        raise Fehler("Bitte bild (Pfad oder https-Adresse) oder bild_base64 angeben.")
    if len(data) > (2 * MAX_IN if src else MAX_IN):
        raise Fehler("Bild zu groß.")
    if sniff(data):  # Kundendateien: PDF (auch .ai), SVG, HEIC → Pixelbild
        try:
            with WORK:
                data = ensure_raster(data)
        except RasterError as e:
            raise Fehler(str(e)) from e
    return data, safe_name(Path(name).stem)[:80] or "motiv", src


# ---------------------------------------------------------------- Ausgabe
def cleanup_files(now: float | None = None) -> None:
    """Server: Download-Ordner nach 24 Stunden löschen."""
    now = now or time.time()
    if not FILES_DIR.is_dir():
        return
    for d in FILES_DIR.iterdir():
        try:
            if d.is_dir() and now - d.stat().st_mtime > FILES_TTL:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def served_file(tok: str, name: str) -> Path | None:
    """Datei hinter einem Download-Link, solange sie gültig ist."""
    if not TOKEN_RE.fullmatch(tok) or "/" in name or "\\" in name or name.startswith("."):
        return None
    p = FILES_DIR / tok / name
    try:
        if p.is_file() and time.time() - p.parent.stat().st_mtime <= FILES_TTL:
            return p
    except OSError:
        pass
    return None


class _Out:
    def __init__(self, ordner: str | None, src: Path | None):
        self.files: list[dict] = []
        if MODE.remote:
            cleanup_files()
            self.tok = secrets.token_urlsafe(18)
            self.dir = FILES_DIR / self.tok
        elif ordner:
            self.dir = Path(ordner).expanduser()
        else:
            self.dir = (src.parent if src else Path.home()) / "Vektorwerk"
        self.dir.mkdir(parents=True, exist_ok=True)

    def put(self, name: str, body: bytes | str, was: str) -> None:
        if isinstance(body, str):
            body = body.encode("utf-8")
        (self.dir / name).write_bytes(body)
        ref = f"{MODE.public_url}/mcp-dateien/{self.tok}/{quote(name)}" if MODE.remote else str(self.dir / name)
        self.files.append({"datei": name, "inhalt": was, ("link" if MODE.remote else "pfad"): ref,
                           "groesse_kb": round(len(body) / 1024, 1)})

    def result(self) -> dict:
        out = {"dateien": self.files}
        if MODE.remote:
            out["gueltig_bis"] = "Die Links gelten 24 Stunden."
        else:
            out["ordner"] = str(self.dir)
        return out


# ---------------------------------------------------------------- Rechnen
_PANTONE: list[tuple[str, str, list[float]]] = []


def nearest_pantone(hexc: str) -> dict | None:
    if not _PANTONE:
        try:
            pms = json.loads((Path(__file__).parent / "static" / "pantone.json").read_text())
        except (OSError, ValueError):
            pms = {}
        _PANTONE.extend((f"PANTONE {k} C", h, P.lab(h)) for k, h in pms.items())
        _PANTONE.append(("PANTONE Black C", "#2D2926", P.lab("#2D2926")))
    lab = P.lab(hexc)
    best = min(_PANTONE, key=lambda t: P.de00(lab, t[2]), default=None)
    return best and {"name": best[0], "hex": best[1], "delta_e": round(P.de00(lab, best[2]), 1)}


def _vectorize(data: bytes, verfahren: str, farben: int, breite_cm: float, hintergrund: str,
               unterleger: bool = False, hidden: list[int] | None = None):
    if verfahren not in PRESETS:
        raise Fehler(f"Unbekanntes Verfahren „{verfahren}“. Möglich: {', '.join(PRESETS)}")
    opts = Options(preset=verfahren, colors=max(0, min(int(farben), 32)), background=hintergrund,
                   width_cm=max(1.0, min(float(breite_cm), 200.0)), underbase=bool(unterleger), hidden=hidden or [])
    if not WORK.acquire(timeout=600):
        raise Fehler("Vektorwerk ist gerade beschäftigt – bitte gleich noch einmal versuchen.")
    try:
        return vectorize(data, opts)
    except ValueError as e:
        raise Fehler(str(e)) from e
    except Exception as e:
        raise Fehler(f"Bild konnte nicht verarbeitet werden: {e}") from e
    finally:
        WORK.release()


def _convert(svg: str, fmt: str, width_cm: float, name: str, film: dict | None = None) -> bytes:
    with WORK:
        try:
            return convert(svg, fmt, width_cm, name, film)[0]
        except FilmError as e:
            raise Fehler(str(e)) from e


def _colors(r, hidden: list[int] | None = None, cmyk: bool = False) -> list[dict]:
    out = []
    for l in r.layers:
        if l.pi in (hidden or []):
            continue
        c = {"hex": l.hex, "rolle": "Unterleger Weiß" if l.role == "underbase" else "Farbe", "anteil_prozent": round(float(l.share), 1)}
        if l.role != "underbase":
            c["pantone"] = nearest_pantone(l.hex)
            if cmyk:
                ck = P.cmyk_check(l.hex)
                c["cmyk_ok"] = ck["ok"]
                if not ck["ok"]:
                    c["im_druck_eher"] = ck["proofHex"]
        out.append(c)
    return out


def _mm_tag(v: float) -> str:
    r = math.floor(v * 10 + 0.5) / 10
    return str(int(r)) if r == int(r) else f"{r:.1f}"


def _hex(v: str | None, what: str) -> str | None:
    if v is None or v == "":
        return None
    if not re.fullmatch(r"#?[0-9a-fA-F]{6}", v):
        raise Fehler(f"{what}: Farbe als Hex-Wert angeben, z. B. #1B1B1D.")
    return ("#" + v.lstrip("#")).upper()


def _proof_meta(kunde, auftrag, stueckzahl, notiz) -> dict | None:
    if not any(v not in (None, "") for v in (kunde, auftrag, stueckzahl, notiz)):
        return None
    return {"kunde": str(kunde or "")[:120], "auftrag": str(auftrag or "")[:120],
            "menge": "" if stueckzahl in (None, "") else str(stueckzahl)[:40], "notiz": str(notiz or "")[:1200]}


def _run_product(typ: str, data: bytes, name: str, src: Path | None, ordner: str | None, verfahren: str, farben: int,
                 hintergrund: str, over: dict, bg: str | None, profile: str, formate: list[str], freigabe: dict | None) -> dict:
    """Sticker, Aufnäher, Button: wie in der Oberfläche vektorisieren, Form berechnen, Dateien schreiben."""
    r = _vectorize(data, verfahren, farben, 10, hintergrund)
    art = [l.hex for l in r.layers if l.role == "color"]
    p = P.product_defaults(typ, bg or r.background or "#FFFFFF", art, profile)
    if bg:
        p["bg"] = bg
    portrait_default = over.pop("auto", False) and over.get("shape") == "contour"
    p.update({k: v for k, v in over.items() if v is not None})
    _, groups = P.parse_groups(r.svg)
    c = P.compose(r.svg, p)
    if c is None:
        raise Fehler("Im Bild wurde kein Motiv gefunden.")
    if portrait_default and c.motif_mm[1] > c.motif_mm[0]:  # Hochformat: Höhe festlegen, sonst wird der Sticker sehr lang
        p["lock"], p["h"] = "h", p["w"]
        c = P.compose(r.svg, p)
    hidden = P.auto_knockout(groups, p)
    # Druck-Check mit der echten Motivbreite, ausgeblendete Flächen (Farbe des Untergrunds) gar nicht erst drucken
    r = _vectorize(data, verfahren, farben, max(1.0, c.motif_mm[0] / 10), hintergrund, hidden=hidden)
    c = P.compose(r.svg, p)
    if c is None:
        raise Fehler("Nach dem Aussparen der Untergrundfarbe bleibt kein Motiv übrig.")
    colors = [l.hex for l in r.layers if l.role == "color" and l.pi not in hidden]
    info = P.format_info(c, p, r.check, colors, hidden)
    size = f"{_mm_tag(p['d'])}mm" if typ == "button" else f"{_mm_tag(c.end_mm[0])}x{_mm_tag(c.end_mm[1])}mm"
    base = safe_name(f"{name}_{P.PRODUCTS[typ]}_{size}")
    out = _Out(ordner, src)
    if "pdf" in formate:
        out.put(base + ".pdf", _convert(c.svg, "pdf", c.width_cm, base), "Druckdatei PDF (Sonderfarben, TrimBox = Endformat)")
    if "svg" in formate:
        out.put(base + ".svg", c.svg, "Druckdatei SVG (Ebenen)")
    if "eps" in formate:
        out.put(base + ".eps", _convert(c.svg, "eps", c.width_cm, base), "Druckdatei EPS")
    if "png" in formate:
        out.put(base + ".png", _convert(c.svg, "png", c.width_cm, base), "PNG 300 dpi")
    if c.has_cut and "schnittlinie" in formate:
        out.put(base + "_Schnittlinie.svg", c.cut_svg, "nur Schnittlinie (Schneideplotter)")
        out.put(base + "_Schnittlinie.pdf", _convert(c.cut_svg, "pdf", c.width_cm, base), "nur Schnittlinie als PDF")
        out.put(base + "_Schnittlinie.dxf", _convert(c.cut_svg, "dxf", c.width_cm, base), "nur Schnittlinie als DXF (Silhouette, Cricut)")
    if "vorschau" in formate:
        prev = c.svg if c.has_cut else c.svg.replace("</svg>", _cut_group(c.cut_svg) + "\n</svg>")
        out.put(base + "_Vorschau.png", cairosvg.svg2png(bytestring=prev.encode(), output_width=900), "Vorschau (nicht zum Drucken)")
    if freigabe:
        rows = [["Produkt", P.PRODUCTS[typ] + ("" if typ == "button" else f" · {P.SHAPES.get(p.get('shape'), '')}")]]
        rows += [[l, v] for l, _, v in info["rows"]]
        if typ == "sticker":
            rows.append(["Material", f"Transparente Folie{' mit Weißdruck' if c.white_name else ''}" if p.get("transparent")
                         else f"bedruckt, Hintergrund {p['bg']}"])
            rows.append(["Beschnitt", f"{P.fmt(p['bleed'])} mm"])
        if typ == "patch":
            rows += [["Rand", f"{P.fmt(p['border'])} mm, {p['borderColor']}"], ["Stoff", p["bg"]]]
        if typ != "button":
            rows.append(["Schnittlinie", f"Sonderfarbe „{c.cut_name}“" if c.has_cut else "legt die Druckerei an"])
        svg = c.svg if c.has_cut else c.svg.replace("</svg>", _cut_group(c.cut_svg) + "\n</svg>")
        title = f"{name} – {P.PRODUCTS[typ]} " + (f"Ø {P.fmt(p['d'])} mm" if typ == "button" else f"{P.fmt(c.end_mm[0])} × {P.fmt(c.end_mm[1])} mm")
        meta = {**freigabe, "title": title, "rows": rows, "colors": [{"hex": h, "name": h} for h in colors],
                "backdrop": "#E9E9E9" if p.get("transparent") else None}
        with WORK:
            out.put(base + PROOF_SUFFIX, proof_pdf(svg, meta, base), "Freigabe-PDF für den Kunden")
    res = out.result()
    res.update({
        "endformat_mm": [round(v, 1) for v in c.end_mm] if typ != "button" else [p["d"], p["d"]],
        "datenformat_mm": [round(v, 1) for v in c.data_mm],
        "motiv_mm": [round(v, 1) for v in c.motif_mm],
        "schnittlinie": c.cut_name if c.has_cut else None,
        "weissdruck": c.white_name,
        "warnungen": info["warns"],
        "pruefung": info["checks"],
        "farben": _colors(r, hidden, cmyk=True),
        "ausgespart": [l.hex for l in r.layers if l.pi in hidden] or None,
        "einstellungen": {k: v for k, v in p.items() if k not in ("type",)},
    })
    if typ == "sticker" and P.profile_by_id(p.get("profile")):
        res["druckerei"] = {"name": P.profile_by_id(p["profile"])["name"], "hinweis": P.PROFILE_NOTES.get(p["profile"])}
    return res


def _cut_group(cut_svg: str) -> str:
    m = re.search(r'<g id="CutContour"[\s\S]*?</g>', cut_svg)
    return m.group(0) if m else ""


# ---------------------------------------------------------------- Werkzeuge
Bild = Annotated[str | None, Field(description="Bild: Dateipfad (nur lokal) oder https-Adresse. PNG, JPG oder WebP.")]
BildB64 = Annotated[str | None, Field(description="Alternativ das Bild als Base64 (auch data:-URL), dann dateiname angeben.")]
Dateiname = Annotated[str | None, Field(description="Name des Motivs bzw. der Bilddatei, bestimmt die Dateinamen.")]
Ordner = Annotated[str | None, Field(description="Nur lokal: Zielordner. Standard: Unterordner „Vektorwerk“ neben dem Bild.")]
Verfahren = Annotated[str, Field(description="Voreinstellung der Vektorisierung, siehe Werkzeug verfahren (siebdruck, plotter, dtf, detail).")]
Farben = Annotated[int, Field(ge=0, le=32, description="Anzahl Farben; 0 = automatisch.")]
Hintergrund = Annotated[Literal["outside", "all", "keep"], Field(
    description="Bildhintergrund: outside = außen entfernen (Standard), all = überall entfernen (auch in Buchstaben), keep = behalten.")]
Kunde = Annotated[str | None, Field(description="Für ein Freigabe-PDF: Kunde.")]
Auftrag = Annotated[str | None, Field(description="Für ein Freigabe-PDF: Auftrag bzw. Auftragsnummer.")]
Stueck = Annotated[int | None, Field(description="Für ein Freigabe-PDF: Stückzahl.")]
Notiz = Annotated[str | None, Field(description="Für ein Freigabe-PDF: Hinweis an den Kunden.")]
Form = Literal["contour", "circle", "oval", "rect", "rounded"]
PRODUKT_FORMATE = Literal["pdf", "svg", "eps", "png", "schnittlinie", "vorschau"]


def build_server() -> MCPServer:
    mcp = MCPServer(name="vektorwerk", title="Vektorwerk", version=__version__, instructions=INSTRUCTIONS)

    @mcp.tool(description="Voreinstellungen der Vektorisierung (Druckverfahren) mit Farbanzahl.")
    def verfahren() -> dict:
        return {k: {"name": v.get("label", k), "max_farben": v.get("max_colors")} for k, v in PRESETS.items()}

    @mcp.tool(description="Druckerei-Profile für Sticker: Namen der Sonderfarben für Schnittlinie und Weißdruck, Beschnitt, Mindestgröße.")
    def druckereien() -> list[dict]:
        return [{"id": p["id"], "name": p["name"], "schnittlinie_feste_formen": p["cut"],
                 "schnittlinie_kontur": p.get("cutContour", p["cut"]), "weissdruck": p["white"],
                 "beschnitt_mm": p["bleed"], "abstand_mm": p["gap"], "mindestgroesse_mm": p.get("minMm"),
                 "hinweis": P.PROFILE_NOTES.get(p["id"])} for p in P.PRINT_PROFILES]

    @mcp.tool(description="Bild in Vektoren umwandeln: SVG mit einer Ebene je Farbe, Farben mit Pantone-Vorschlag, Druck-Check.")
    def vektorisieren(bild: Bild = None, bild_base64: BildB64 = None, dateiname: Dateiname = None,
                      verfahren: Verfahren = "siebdruck", farben: Farben = 0,
                      breite_cm: Annotated[float, Field(gt=0, le=200, description="Druckbreite des Motivs in cm.")] = 28.0,
                      hintergrund: Hintergrund = "outside", unterleger: bool = False, ausgabe_ordner: Ordner = None) -> dict:
        data, name, src = _load(bild, bild_base64, dateiname)
        r = _vectorize(data, verfahren, farben, breite_cm, hintergrund, unterleger)
        out = _Out(ausgabe_ordner, src)
        out.put(f"{name}.svg", r.svg, "Vektordatei SVG")
        res = out.result()
        img_w = breite_cm / (r.motif_frac or 1)
        res.update({"motiv_cm": [round(breite_cm, 2), round(img_w * r.height / r.width * (r.motif_hfrac or 1), 2)],
                    "farben": _colors(r), "hintergrund": r.background, "hinweise": r.warnings,
                    "druck_check": r.check})
        return res

    @mcp.tool(description="Druckdateien für T-Shirts und Textil (Siebdruck, Flex/Flock, DTF): PDF, SVG, EPS, PNG 300 dpi, "
                          "Filme für den Siebdruck. Farben wie die Textilfarbe werden nicht gedruckt.")
    def textil_dateien(bild: Bild = None, bild_base64: BildB64 = None, dateiname: Dateiname = None,
                       verfahren: Verfahren = "siebdruck", farben: Farben = 0,
                       breite_cm: Annotated[float, Field(gt=0, le=200, description="Druckbreite des Motivs in cm (z. B. Brust 10, Rücken 28).")] = 28.0,
                       textilfarbe: Annotated[str, Field(description="Farbe des Textils als Hex, z. B. #FFFFFF oder #1B1B1D.")] = "#FFFFFF",
                       unterleger: Annotated[bool | None, Field(description="Weiß-Unterleger; Standard: bei dunklem Textil an (nicht bei Flex/Flock).")] = None,
                       hintergrund: Hintergrund = "outside",
                       formate: Annotated[list[Literal["pdf", "svg", "eps", "png", "filme", "plotter"]], Field(description="Gewünschte Dateien. plotter = Flex/Flock-Schneidedateien (ZIP: je Folienfarbe SVG und DXF, gespiegelt, mit Entgitterrahmen und Passermarken).")] = ["pdf", "svg", "png"],  # noqa: B006
                       film_papier: Annotated[Literal["auto", "a4", "a3", "a3plus"], Field(description="Filme: Papier. auto = Seite so groß wie das Motiv; a4/a3/a3plus für den eigenen Drucker.")] = "auto",
                       film_gespiegelt: Annotated[bool, Field(description="Filme seitenverkehrt (schichtseitig).")] = False,
                       film_kontrollmass: Annotated[bool, Field(description="10-cm-Kontrollmaß auf jedem Film.")] = True,
                       kunde: Kunde = None, auftrag: Auftrag = None, stueckzahl: Stueck = None, notiz: Notiz = None,
                       ausgabe_ordner: Ordner = None) -> dict:
        data, name, src = _load(bild, bild_base64, dateiname)
        film = {"paper": film_papier, "mirror": film_gespiegelt, "bar": film_kontrollmass}
        shirt = _hex(textilfarbe, "textilfarbe") or "#FFFFFF"
        if unterleger is None:
            unterleger = P.lab(shirt)[0] < 50 and verfahren != "plotter"
        r = _vectorize(data, verfahren, farben, breite_cm, hintergrund, unterleger)
        hidden = P.auto_knockout(P.parse_groups(r.svg)[1], {"type": "textil", "bg": shirt})
        if hidden:
            r = _vectorize(data, verfahren, farben, breite_cm, hintergrund, unterleger, hidden)
        img_cm = breite_cm / (r.motif_frac or 1)
        h_cm = img_cm * r.height / r.width * (r.motif_hfrac or 1)
        base = name
        out = _Out(ausgabe_ordner, src)
        names = {"pdf": "Druckdatei PDF (Ebenen je Farbe)", "svg": "Vektordatei SVG (Ebenen)", "eps": "EPS",
                 "png": "PNG 300 dpi", "filme": "Filme für den Siebdruck (je Farbe eine Seite)",
                 "plotter": "Plotterdateien Flex/Flock (ZIP: je Folienfarbe SVG und DXF, gespiegelt)"}
        for f in formate:
            fmt = "films" if f == "filme" else f
            body = r.svg.encode() if fmt == "svg" else _convert(r.svg, fmt, img_cm, base, film)
            out.put(base + SUFFIX[fmt], body, names[f])
        cols = [l for l in r.layers if l.role in ("color", "underbase")]
        meta = _proof_meta(kunde, auftrag, stueckzahl, notiz)
        if meta:
            pr = PRESETS[verfahren]
            meta.update({"title": f"{name} – Druck {P.fmt(breite_cm)} × {P.fmt(h_cm)} cm", "backdrop": shirt,
                         "rows": [["Produkt", "T-Shirt & Textil"], ["Druckverfahren", pr.get("label", verfahren)],
                                  ["Druckgröße", f"{P.fmt(breite_cm)} × {P.fmt(h_cm)} cm"], ["Textilfarbe", shirt],
                                  ["Farben", str(len(cols))]],
                         "colors": [{"hex": l.hex, "name": "Unterleger Weiß" if l.role == "underbase" else l.hex} for l in cols]})
            with WORK:
                out.put(base + PROOF_SUFFIX, proof_pdf(r.svg, meta, base), "Freigabe-PDF für den Kunden")
        res = out.result()
        res.update({"motiv_cm": [round(breite_cm, 2), round(h_cm, 2)], "textilfarbe": shirt, "unterleger": unterleger,
                    "farben": _colors(r, hidden), "ausgespart": [l.hex for l in r.layers if l.pi in hidden] or None,
                    "hinweise": r.warnings, "druck_check": r.check})
        return res

    @mcp.tool(description="Sticker-Druckdatei mit Schnittlinie, Beschnitt und ggf. Weißdruck – passend zur Druckerei. "
                          "Liefert Endformat, Datenformat und eine Prüfliste.")
    def sticker(bild: Bild = None, bild_base64: BildB64 = None, dateiname: Dateiname = None,
                form: Annotated[Form, Field(description="contour = folgt dem Motiv, circle, oval, rect, rounded (abgerundetes Rechteck).")] = "contour",
                breite_mm: Annotated[float | None, Field(gt=0, le=1000, description="Endformat-Breite in mm (Kreis: Durchmesser).")] = None,
                hoehe_mm: Annotated[float | None, Field(gt=0, le=1000, description="Endformat-Höhe in mm. Bei Kontur nur eins von beiden angeben.")] = None,
                druckerei: Annotated[str, Field(description="Profil-ID, siehe druckereien (wmd, cut, roland, thru, kiss, stanz).")] = "wmd",
                material: Annotated[Literal["weiss", "farbig", "transparent"] | None, Field(
                    description="weiss = weißer Hintergrund, farbig = Hintergrund in hintergrund_farbe, transparent = Klarfolie. "
                                "Standard: Hintergrundfarbe des Bildes.")] = None,
                hintergrund_farbe: Annotated[str | None, Field(description="Hex-Farbe des Sticker-Hintergrunds.")] = None,
                weissdruck: Annotated[bool, Field(description="Klarfolie: Weiß unter das Motiv drucken (wenn die Druckerei es kann).")] = True,
                abstand_mm: Annotated[float | None, Field(ge=0, le=30, description="Abstand Motiv → Schnittlinie; Standard aus dem Profil.")] = None,
                beschnitt_mm: Annotated[float | None, Field(ge=0, le=10, description="Beschnitt; Standard aus dem Profil.")] = None,
                ecken_mm: Annotated[float | None, Field(ge=0, le=100, description="Eckenradius bei rounded.")] = None,
                verfahren: Verfahren = "siebdruck", farben: Farben = 0, hintergrund: Hintergrund = "outside",
                formate: Annotated[list[PRODUKT_FORMATE], Field(description="Gewünschte Dateien.")] = ["pdf", "schnittlinie", "vorschau"],  # noqa: B006
                kunde: Kunde = None, auftrag: Auftrag = None, stueckzahl: Stueck = None, notiz: Notiz = None,
                ausgabe_ordner: Ordner = None) -> dict:
        if not P.profile_by_id(druckerei):
            raise Fehler(f"Unbekannte Druckerei „{druckerei}“. Möglich: {', '.join(p['id'] for p in P.PRINT_PROFILES)}")
        data, name, src = _load(bild, bild_base64, dateiname)
        bg = {"weiss": "#FFFFFF"}.get(material or "") or _hex(hintergrund_farbe, "hintergrund_farbe")
        if material == "farbig" and not bg:
            raise Fehler("Bei material=farbig bitte hintergrund_farbe angeben.")
        pr = P.profile_by_id(druckerei)
        over = {"shape": form, "transparent": material == "transparent", "white": weissdruck,
                "gap": abstand_mm if abstand_mm is not None else pr["gap"],
                "bleed": beschnitt_mm if beschnitt_mm is not None else pr["bleed"], "radius": ecken_mm}
        over.update(_size(form, breite_mm, hoehe_mm))
        return _run_product("sticker", data, name, src, ausgabe_ordner, verfahren, farben, hintergrund, over, bg, druckerei,
                            formate, _proof_meta(kunde, auftrag, stueckzahl, notiz))

    @mcp.tool(description="Aufnäher (Patch): Stoff, gestickter Rand und Schnittkante.")
    def aufnaeher(bild: Bild = None, bild_base64: BildB64 = None, dateiname: Dateiname = None,
                  form: Annotated[Form, Field(description="contour, circle, oval, rect oder rounded.")] = "contour",
                  breite_mm: Annotated[float | None, Field(gt=0, le=1000, description="Breite in mm (Kreis: Durchmesser).")] = None,
                  hoehe_mm: Annotated[float | None, Field(gt=0, le=1000, description="Höhe in mm.")] = None,
                  rand_mm: Annotated[float, Field(ge=0, le=20, description="Breite des Rands.")] = 2.5,
                  randfarbe: Annotated[str | None, Field(description="Hex-Farbe des Rands; Standard: kontrastreiche Motivfarbe.")] = None,
                  stofffarbe: Annotated[str | None, Field(description="Hex-Farbe des Stoffs; Standard: Bildhintergrund.")] = None,
                  abstand_mm: Annotated[float, Field(ge=0, le=30, description="Abstand Motiv → Rand.")] = 2.0,
                  ecken_mm: Annotated[float | None, Field(ge=0, le=100, description="Eckenradius bei rounded.")] = None,
                  verfahren: Verfahren = "siebdruck", farben: Farben = 0, hintergrund: Hintergrund = "outside",
                  formate: Annotated[list[PRODUKT_FORMATE], Field(description="Gewünschte Dateien.")] = ["pdf", "svg", "vorschau"],  # noqa: B006
                  kunde: Kunde = None, auftrag: Auftrag = None, stueckzahl: Stueck = None, notiz: Notiz = None,
                  ausgabe_ordner: Ordner = None) -> dict:
        data, name, src = _load(bild, bild_base64, dateiname)
        over = {"shape": form, "border": rand_mm, "borderColor": _hex(randfarbe, "randfarbe"), "gap": abstand_mm, "radius": ecken_mm}
        over.update(_size(form, breite_mm, hoehe_mm))
        return _run_product("patch", data, name, src, ausgabe_ordner, verfahren, farben, hintergrund, over,
                            _hex(stofffarbe, "stofffarbe"), "wmd", formate, _proof_meta(kunde, auftrag, stueckzahl, notiz))

    @mcp.tool(description="Button-Druckvorlage: sichtbarer Durchmesser plus Umschlag (Schnittkreis).")
    def button(bild: Bild = None, bild_base64: BildB64 = None, dateiname: Dateiname = None,
               durchmesser_mm: Annotated[float, Field(gt=0, le=200, description="Sichtbarer Durchmesser (üblich 25, 32, 38, 56, 59).")] = 38,
               schnitt_mm: Annotated[float | None, Field(gt=0, le=250, description="Durchmesser der Druckvorlage inkl. Umschlag; Standard je nach Größe.")] = None,
               hintergrund_farbe: Annotated[str | None, Field(description="Hex-Farbe des Hintergrunds; Standard: Bildhintergrund.")] = None,
               verfahren: Verfahren = "siebdruck", farben: Farben = 0, hintergrund: Hintergrund = "outside",
               formate: Annotated[list[PRODUKT_FORMATE], Field(description="Gewünschte Dateien.")] = ["pdf", "vorschau"],  # noqa: B006
               kunde: Kunde = None, auftrag: Auftrag = None, stueckzahl: Stueck = None, notiz: Notiz = None,
               ausgabe_ordner: Ordner = None) -> dict:
        data, name, src = _load(bild, bild_base64, dateiname)
        cut = schnitt_mm
        if not cut and float(durchmesser_mm).is_integer():
            cut = P.BUTTON_CUT.get(int(durchmesser_mm))
        if not cut:
            raise Fehler(f"Für Ø {durchmesser_mm} mm bitte schnitt_mm angeben (bekannt: {', '.join(map(str, P.BUTTON_CUT))}).")
        return _run_product("button", data, name, src, ausgabe_ordner, verfahren, farben, hintergrund,
                            {"d": durchmesser_mm, "cut": cut}, _hex(hintergrund_farbe, "hintergrund_farbe"), "wmd", formate,
                            _proof_meta(kunde, auftrag, stueckzahl, notiz))

    return mcp


def _size(form: str, w: float | None, h: float | None) -> dict:
    """Endformat wie in der Oberfläche: Kontur hält eine Seite fest, Kreis nur den Durchmesser."""
    if form == "contour":
        if h and not w:
            return {"w": h, "h": h, "lock": "h"}
        return {"w": w or 80, "h": w or 80, "lock": "w", "auto": not w}
    if form == "circle":
        d = w or h or 50
        return {"w": d, "h": d}
    w = w or (h if h else 80)
    return {"w": w, "h": h or w}


def http_app(token: str, public_url: str = ""):
    """Server-Betrieb: Streamable HTTP unter /mcp, nur mit Bearer-Token. Gibt (ASGI-App, MCPServer) zurück."""
    from mcp.server.transport_security import TransportSecuritySettings

    MODE.remote = True
    MODE.public_url = public_url.rstrip("/")
    mcp = build_server()
    inner = mcp.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
                                    max_request_body_size=40 * 1024 * 1024)
    want = token.encode()

    async def app(scope, receive, send):
        if scope["type"] == "http":
            auth = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not (auth[:7].lower() == b"bearer " and secrets.compare_digest(auth[7:].strip(), want)):
                body = b'{"error":"Zugang nur mit Token (Authorization: Bearer ...)"}'
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
                await send({"type": "http.response.body", "body": body})
                return
            if not MODE.public_url:  # Basis der Download-Links aus der Anfrage (hinter dem Proxy: X-Forwarded-*)
                h = dict(scope.get("headers") or [])
                host = (h.get(b"x-forwarded-host") or h.get(b"host") or b"").decode("latin-1")
                proto = (h.get(b"x-forwarded-proto") or scope.get("scheme", "http").encode()).decode("latin-1")
                if host:
                    MODE.public_url = f"{proto}://{host}"
        await inner(scope, receive, send)

    return app, mcp


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
