"""Sticker, Aufnäher und Buttons: Druckdatei mit Schnittlinie aus einem vektorisierten Motiv.

Python-Fassung der Produkt-Logik aus static/index.html (compose, contourPaths, formatInfo …),
damit der MCP-Server und Skripte dieselben Dateien erzeugen wie die Oberfläche.
Änderungen an der Oberfläche müssen hier nachgezogen werden; tests/test_product.py vergleicht beides.
"""

from __future__ import annotations

import io
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import cairosvg
import cv2
import numpy as np
from PIL import Image

PRODUCTS = {"textil": "T-Shirt & Textil", "sticker": "Sticker", "patch": "Aufnäher", "button": "Button"}
BUTTON_CUT = {25: 33, 32: 43, 38: 47, 56: 67, 59: 70}  # sichtbarer Ø → Druck-/Schnitt-Ø in mm
SHAPES = {"contour": "Kontur", "circle": "Kreis", "oval": "Oval", "rect": "Rechteck", "rounded": "Abgerundet"}
CUT_COLOR = "#FF00FF"
KAPPA = 0.5522847498

# Gleiche Werte wie PRINT_PROFILES in index.html (ein Test prüft das).
PRINT_PROFILES = [
    {"id": "wmd", "name": "WIRmachenDRUCK", "cut": None, "cutContour": "cutkontur", "white": None, "bleed": 3, "gap": 3, "minMm": 20},
    {"id": "cut", "name": "Mit Schnittlinie (CutContour)", "cut": "CutContour", "white": "White", "bleed": 2, "gap": 3},
    {"id": "roland", "name": "Roland VersaWorks", "cut": "CutContour", "white": "RDG_WHITE", "bleed": 2, "gap": 3},
    {"id": "thru", "name": "Thru-cut (Einzelsticker)", "cut": "Thru-cut", "white": "White", "bleed": 2, "gap": 3},
    {"id": "kiss", "name": "Kiss-Cut (Stickerbogen)", "cut": "KissCut", "white": "White", "bleed": 2, "gap": 3},
    {"id": "stanz", "name": "Stanzkontur", "cut": "Stanzkontur", "white": "Weiss", "bleed": 3, "gap": 3},
]
PROFILE_NOTES = {
    "wmd": "4/0-farbig (CMYK), 3 mm Beschnitt, mindestens 20 × 20 mm. Feste Formen: keine Schnittlinie in der Datei, "
           "die Druckerei schneidet selbst. Freie Form (Kontur): Schnittlinie „cutkontur“. Weiß ist auf transparenter Folie nicht druckbar.",
    "cut": "Schnittlinie „CutContour“ und Weißdruck „White“ als Sonderfarben – üblich bei Digitaldruck mit Plotter.",
    "roland": "Sonderfarben-Namen für Roland-Drucker: „CutContour“ und „RDG_WHITE“.",
    "thru": "Durchschnitt durch Folie und Trägerpapier, Sonderfarbe „Thru-cut“.",
    "kiss": "Nur die Folie wird angeschnitten, die Sticker bleiben auf dem Bogen. Sonderfarbe „KissCut“.",
    "stanz": "Deutsche Bezeichnungen „Stanzkontur“ und „Weiss“, z. B. für Stanzbetriebe.",
}


def profile_by_id(pid: str | None) -> dict | None:
    return next((p for p in PRINT_PROFILES if p["id"] == pid), None)


# ---------------------------------------------------------------- Zahlen und Text wie in JS
def n2(v: float) -> str:
    """Wie (Math.round(v * 100) / 100).toString()."""
    x = math.floor(v * 100 + 0.5) / 100
    if x == 0:
        return "0"
    s = repr(x)
    return s[:-2] if s.endswith(".0") else s


def fmt(v: float) -> str:
    """Wie (Math.round(n * 10) / 10).toLocaleString('de')."""
    x = math.floor(v * 10 + 0.5) / 10
    neg, x = x < 0, abs(x)
    tenths = int(round(x * 10))
    whole, frac = divmod(tenths, 10)
    s = f"{whole:,}".replace(",", ".") + (f",{frac}" if frac else "")
    return "-" + s if neg and s != "0" else s


def esc(s) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


# ---------------------------------------------------------------- Farbmathe (wie index.html)
def hex_to_rgb(h: str) -> list[int]:
    h = h.lstrip("#")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)]


def lab(h: str) -> list[float]:
    def f(c):
        c /= 255
        return ((c + 0.055) / 1.055) ** 2.4 if c > 0.04045 else c / 12.92
    R, G, B = (f(c) for c in hex_to_rgb(h))
    x = (R * 0.4124 + G * 0.3576 + B * 0.1805) / 0.95047
    y = R * 0.2126 + G * 0.7152 + B * 0.0722
    z = (R * 0.0193 + G * 0.1192 + B * 0.9505) / 1.08883

    def t(v):
        return v ** (1 / 3) if v > 0.008856 else 7.787 * v + 16 / 116
    x, y, z = t(x), t(y), t(z)
    return [116 * y - 16, 500 * (x - y), 200 * (y - z)]


def de00(a, b) -> float:
    """CIEDE2000."""
    L1, a1, b1 = a
    L2, a2, b2 = b
    rad = math.pi / 180
    C1, C2 = math.hypot(a1, b1), math.hypot(a2, b2)
    Cm = (C1 + C2) / 2
    G = 0.5 * (1 - math.sqrt(Cm ** 7 / (Cm ** 7 + 25 ** 7)))
    a1p, a2p = a1 * (1 + G), a2 * (1 + G)
    C1p, C2p = math.hypot(a1p, b1), math.hypot(a2p, b2)

    def hh(x, y):
        v = math.atan2(y, x) / rad
        return v + 360 if v < 0 else v
    h1, h2 = hh(a1p, b1), hh(a2p, b2)
    dL, dC = L2 - L1, C2p - C1p
    dh = 0 if C1p * C2p == 0 else h2 - h1
    if dh > 180:
        dh -= 360
    elif dh < -180:
        dh += 360
    dH = 2 * math.sqrt(C1p * C2p) * math.sin(dh * rad / 2)
    Lm, Cmp = (L1 + L2) / 2, (C1p + C2p) / 2
    hm = h1 + h2
    if C1p * C2p != 0:
        hm = (h1 + h2 + (360 if h1 + h2 < 360 else -360)) / 2 if abs(h1 - h2) > 180 else (h1 + h2) / 2
    T = (1 - 0.17 * math.cos((hm - 30) * rad) + 0.24 * math.cos(2 * hm * rad)
         + 0.32 * math.cos((3 * hm + 6) * rad) - 0.2 * math.cos((4 * hm - 63) * rad))
    Sl = 1 + 0.015 * (Lm - 50) ** 2 / math.sqrt(20 + (Lm - 50) ** 2)
    Sc, Sh = 1 + 0.045 * Cmp, 1 + 0.015 * Cmp * T
    Rt = -2 * math.sqrt(Cmp ** 7 / (Cmp ** 7 + 25 ** 7)) * math.sin(60 * math.exp(-(((hm - 275) / 25) ** 2)) * rad)
    return math.sqrt((dL / Sl) ** 2 + (dC / Sc) ** 2 + (dH / Sh) ** 2 + Rt * (dC / Sc) * (dH / Sh))


def lab_to_hex(L, a, b) -> str:
    fy = (L + 16) / 116
    fx, fz = fy + a / 500, fy - b / 200

    def inv(t):
        return t ** 3 if t ** 3 > 0.008856 else (t - 16 / 116) / 7.787
    x, y, z = inv(fx) * 0.95047, inv(fy), inv(fz) * 1.08883
    lin = [x * 3.2406 - y * 1.5372 - z * 0.4986, -x * 0.9689 + y * 1.8758 + z * 0.0415, x * 0.0557 - y * 0.2040 + z * 1.0570]

    def gam(c):
        c = max(0.0, min(1.0, c))
        return math.floor(255 * (1.055 * c ** (1 / 2.4) - 0.055 if c > 0.0031308 else 12.92 * c) + 0.5)
    return "#" + "".join(f"{gam(c):02X}" for c in lin)


CMYK_W, CMYK_K = 95, 12
_CUSPS = sorted(({"L": L, "C": math.hypot(a, b), "h": (math.atan2(b, a) * 180 / math.pi + 360) % 360}
                 for L, a, b in [(55, -37, -50), (24, 22, -46), (48, 74, -3), (47, 68, 48), (89, -5, 93), (50, -65, 27)]),
                key=lambda c: c["h"])


def cmyk_check(hexc: str) -> dict:
    """Liegt die Farbe im Druckfarbraum (Näherung FOGRA39)? Sonst: ΔE zur nächsten druckbaren Farbe."""
    hexc = (hexc or "#000000").upper()
    L, a, b = lab(hexc)
    C, h = math.hypot(a, b), (math.atan2(b, a) * 180 / math.pi + 360) % 360
    n = len(_CUSPS)
    i = next((k for k, c in enumerate(_CUSPS) if c["h"] > h), 0)
    c1, c0 = _CUSPS[i], _CUSPS[(i - 1 + n) % n]
    span = (c1["h"] - c0["h"] + 360) % 360 or 360
    t = ((h - c0["h"] + 360) % 360) / span
    Lc, Cc = c0["L"] + (c1["L"] - c0["L"]) * t, c0["C"] + (c1["C"] - c0["C"]) * t

    def cmax(Lx):
        return 1.12 * (Cc * (CMYK_W - Lx) / (CMYK_W - Lc) if Lx >= Lc else Cc * (Lx - CMYK_K) / (Lc - CMYK_K))
    if C > cmax(min(CMYK_W, max(CMYK_K, L))) + 0.5:
        best, bd = None, 1e9
        for Lx in range(CMYK_K, CMYK_W + 1):
            k = min(1, cmax(Lx) / C)
            P = [Lx, a * k, b * k]
            d = de00([L, a, b], P)
            if d < bd:
                bd, best = d, P
        return {"ok": bd <= 6, "dE": bd, "proofHex": lab_to_hex(*best)}
    return {"ok": True, "dE": 0, "proofHex": hexc}


# ---------------------------------------------------------------- Motiv-SVG
@dataclass
class Group:
    hex: str
    pi: int
    role: str
    paths: list[str]
    attrs: dict = field(default_factory=dict)


_SVG_NS = "http://www.w3.org/2000/svg"
_INK = "http://www.inkscape.org/namespaces/inkscape"


def parse_groups(svg: str) -> tuple[list[float], list[Group]]:
    """viewBox und Farbebenen (g[data-color]) eines Engine-SVGs."""
    root = ET.fromstring(svg.encode() if isinstance(svg, str) else svg)
    vb = [float(v) for v in re.split(r"[\s,]+", root.get("viewBox", "").strip())]
    groups = []
    for g in root.iter(f"{{{_SVG_NS}}}g"):
        if g.get("data-color") is None:
            continue
        paths = [p.get("d") for p in g.iter(f"{{{_SVG_NS}}}path") if p.get("d")]
        groups.append(Group(g.get("data-color").upper(), int(g.get("data-pi") or 0), g.get("data-role") or "color", paths))
    return vb, groups


def edited_groups(groups: list[Group], edits: dict | None = None) -> list[Group]:
    """Wie editedSvg(): ausgeblendete Ebenen entfernen, Farben ersetzen, Ebenen neu benennen.
    edits: {pi: {"hidden": bool, "hex": "#RRGGBB", "pantone": str}}"""
    edits = edits or {}
    out, n = [], 0
    for g in groups:
        e = edits.get(g.pi) or {}
        if e.get("hidden"):
            continue
        ub = g.role == "underbase"
        if not ub:
            n += 1
        hexc = (e.get("hex") or g.hex).upper()
        attrs = {"id": "unterleger" if ub else f"farbe-{n}",
                 "label": "Unterleger Weiß" if ub else f"Farbe {n} {e.get('pantone') or hexc}"}
        if e.get("pantone"):
            attrs["pantone"] = e["pantone"]
        out.append(Group(hexc, g.pi, g.role, g.paths, attrs))
    return out


def _group_xml(g: Group) -> str:
    a = g.attrs
    extra = f' data-pantone="{esc(a["pantone"])}"' if "pantone" in a else ""
    return (f'<g id="{esc(a.get("id", ""))}" inkscape:groupmode="layer" inkscape:label="{esc(a.get("label", ""))}" '
            f'data-color="{g.hex}" data-pi="{g.pi}" data-role="{g.role}" fill="{g.hex}" fill-rule="evenodd"{extra}>'
            + "".join(f'<path d="{d}"/>' for d in g.paths) + "</g>")


# ---------------------------------------------------------------- Rastern und Abstandsfelder
def raster_art(groups: list[Group], box: dict, k: float) -> tuple[np.ndarray, int, int]:
    """Motivflächen mit Kantenglättung rastern; 1 wo Alpha > 110 (wie rasterArt im Canvas)."""
    W, H = math.ceil(box["w"] * k) + 2, math.ceil(box["h"] * k) + 2
    body = "".join(f'<path d="{p}"/>' for g in groups for p in g.paths)
    svg = (f'<svg xmlns="{_SVG_NS}" width="{W}" height="{H}" viewBox="0 0 {W} {H}">'
           f'<g fill="#000" fill-rule="evenodd" transform="matrix({k!r} 0 0 {k!r} {-box["x"] * k!r} {-box["y"] * k!r})">'
           f'{body}</g></svg>')
    png = cairosvg.svg2png(bytestring=svg.encode(), output_width=W, output_height=H)
    a = np.asarray(Image.open(io.BytesIO(png)).convert("RGBA"))[:, :, 3]
    m = np.zeros((H, W), np.uint8)
    hh, ww = min(H, a.shape[0]), min(W, a.shape[1])
    m[:hh, :ww] = a[:hh, :ww] > 110
    return m, W, H


def edt(feat: np.ndarray, val: int = 1) -> np.ndarray:
    """Euklidischer Abstand jedes Pixels zum nächsten Pixel mit feat == val."""
    src = (feat != val).astype(np.uint8)
    if not src.any():
        return np.zeros(feat.shape, np.float32)
    if src.all():
        return np.full(feat.shape, 1e10, np.float32)
    return cv2.distanceTransform(src, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)


# Kanten einer Zelle: 0 = L, 1 = R, 2 = T, 3 = B; Verbindungen wie in isoLoops()
_LINKS = {1: [(0, 3)], 2: [(3, 1)], 3: [(0, 1)], 4: [(1, 2)], 6: [(3, 2)], 7: [(0, 2)], 8: [(2, 0)], 9: [(2, 3)],
          11: [(2, 1)], 12: [(1, 0)], 13: [(1, 3)], 14: [(3, 0)]}


def iso_loops(F: np.ndarray, t: float) -> list[list[tuple[float, float]]]:
    """Isolinie F = t (innen: F < t) als geschlossene Polygone (Marching Squares, wie isoLoops)."""
    H, W = F.shape
    ins = (F < t).astype(np.uint8)
    code = (ins[:-1, :-1] * 8) | (ins[:-1, 1:] * 4) | (ins[1:, 1:] * 2) | ins[1:, :-1]
    nxt = np.full(W * H * 2, -1, np.int64)
    Ff = F.ravel().astype(np.float64)
    js, is_ = np.nonzero((code != 0) & (code != 15))
    for j, i in zip(js.tolist(), is_.tolist()):
        c = int(code[j, i])
        e = ((j * W + i) * 2 + 1, (j * W + i + 1) * 2 + 1, (j * W + i) * 2, ((j + 1) * W + i) * 2)  # L R T B
        if c in (5, 10):
            mid = (Ff[j * W + i] + Ff[j * W + i + 1] + Ff[(j + 1) * W + i + 1] + Ff[(j + 1) * W + i]) / 4 < t
            if c == 5:
                pairs = [(0, 2), (1, 3)] if mid else [(0, 3), (1, 2)]
            else:
                pairs = [(2, 1), (3, 0)] if mid else [(2, 0), (3, 1)]
        else:
            pairs = _LINKS[c]
        for a, b in pairs:
            nxt[e[a]] = e[b]

    def pt(eid):
        cell = eid >> 1
        i, j = cell % W, cell // W
        if eid & 1:
            a, b = Ff[j * W + i], Ff[(j + 1) * W + i]
            return (i, j + (t - a) / (b - a))
        a, b = Ff[j * W + i], Ff[j * W + i + 1]
        return (i + (t - a) / (b - a), j)

    loops = []
    for s in np.nonzero(nxt >= 0)[0].tolist():
        if nxt[s] < 0:
            continue
        loop, e = [], s
        while e >= 0 and nxt[e] >= 0:
            loop.append(pt(e))
            n = int(nxt[e])
            nxt[e] = -1
            e = n
        if len(loop) > 8:
            loops.append(loop)
    return loops


def rdp(pts: list, eps: float) -> list:
    if len(pts) < 4:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    st = [(0, len(pts) - 1)]
    while st:
        a, b = st.pop()
        ax, ay = pts[a]
        bx, by = pts[b]
        dx, dy = bx - ax, by - ay
        ln = math.hypot(dx, dy) or 1e-9
        m, md = -1, eps
        for i in range(a + 1, b):
            d = abs((pts[i][0] - ax) * dy - (pts[i][1] - ay) * dx) / ln
            if d > md:
                md, m = d, i
        if m > 0:
            keep[m] = True
            st += [(a, m), (m, b)]
    return [p for p, k in zip(pts, keep) if k]


def smooth_path(pts: list) -> str:
    """Geschlossener, glatter Pfad durch die Punkte (Catmull-Rom → kubische Béziers)."""
    n = len(pts)
    if n < 3:
        return ""
    d = [f"M{n2(pts[0][0])} {n2(pts[0][1])}"]
    for i in range(n):
        p0, p1, p2, p3 = pts[(i - 1) % n], pts[i], pts[(i + 1) % n], pts[(i + 2) % n]
        d.append(f"C{n2(p1[0] + (p2[0] - p0[0]) / 6)} {n2(p1[1] + (p2[1] - p0[1]) / 6)} "
                 f"{n2(p2[0] - (p3[0] - p1[0]) / 6)} {n2(p2[1] - (p3[1] - p1[1]) / 6)} {n2(p2[0])} {n2(p2[1])}")
    return "".join(d) + "Z"


def ellipse_path(cx, cy, rx, ry) -> str:
    kx, ky = rx * KAPPA, ry * KAPPA
    return (f"M{n2(cx + rx)} {n2(cy)}C{n2(cx + rx)} {n2(cy + ky)} {n2(cx + kx)} {n2(cy + ry)} {n2(cx)} {n2(cy + ry)}"
            f"C{n2(cx - kx)} {n2(cy + ry)} {n2(cx - rx)} {n2(cy + ky)} {n2(cx - rx)} {n2(cy)}"
            f"C{n2(cx - rx)} {n2(cy - ky)} {n2(cx - kx)} {n2(cy - ry)} {n2(cx)} {n2(cy - ry)}"
            f"C{n2(cx + kx)} {n2(cy - ry)} {n2(cx + rx)} {n2(cy - ky)} {n2(cx + rx)} {n2(cy)}Z")


def round_rect_path(x, y, w, h, r) -> str:
    r = max(0, min(r, w / 2, h / 2))
    k = r * (1 - KAPPA)
    if r < 1e-6:
        return f"M{n2(x)} {n2(y)}L{n2(x + w)} {n2(y)}L{n2(x + w)} {n2(y + h)}L{n2(x)} {n2(y + h)}Z"
    return (f"M{n2(x + r)} {n2(y)}L{n2(x + w - r)} {n2(y)}C{n2(x + w - k)} {n2(y)} {n2(x + w)} {n2(y + k)} {n2(x + w)} {n2(y + r)}"
            f"L{n2(x + w)} {n2(y + h - r)}C{n2(x + w)} {n2(y + h - k)} {n2(x + w - k)} {n2(y + h)} {n2(x + w - r)} {n2(y + h)}"
            f"L{n2(x + r)} {n2(y + h)}C{n2(x + k)} {n2(y + h)} {n2(x)} {n2(y + h - k)} {n2(x)} {n2(y + h - r)}"
            f"L{n2(x)} {n2(y + r)}C{n2(x)} {n2(y + k)} {n2(x + k)} {n2(y)} {n2(x + r)} {n2(y)}Z")


_PB = re.compile(r"[MLCZ]|-?\d*\.?\d+(?:e[-+]?\d+)?", re.I)
_CMDS = set("MLCZmlcz")


def path_box(d: str) -> list[float]:
    """Begrenzungsrahmen [x, y, Breite, Höhe] entlang der echten Kurve (M, L, C, Z)."""
    tk = _PB.findall(d or "")
    a = b = 1e9
    c = e = -1e9
    cmd, i, px, py = "M", 0, 0.0, 0.0
    while i < len(tk):
        if tk[i] in _CMDS:
            cmd = tk[i].upper()
            i += 1
            if cmd == "Z":
                continue
        if cmd == "C":
            x1, y1, x2, y2, x, y = (float(v) for v in tk[i:i + 6])
            i += 6
            for kk in range(1, 17):
                t = kk / 16
                s = 1 - t
                w0, w1, w2, w3 = s * s * s, 3 * s * s * t, 3 * s * t * t, t * t * t
                qx, qy = w0 * px + w1 * x1 + w2 * x2 + w3 * x, w0 * py + w1 * y1 + w2 * y2 + w3 * y
                a, c, b, e = min(a, qx), max(c, qx), min(b, qy), max(e, qy)
            px, py = x, y
        elif cmd in ("M", "L"):
            px, py = float(tk[i]), float(tk[i + 1])
            i += 2
            a, c, b, e = min(a, px), max(c, px), min(b, py), max(e, py)
        else:
            i += 1
    return [a, b, c - a, e - b]


def narrow_spots(R: np.ndarray, pxmm: float, dIn: np.ndarray) -> int:
    """Wie narrowSpots(): Stellen der Konturform schmaler als 2 mm (Öffnung mit 1 mm Radius), je ab 0,3 mm²."""
    E = ((R == 1) & (dIn >= pxmm)).astype(np.uint8)
    thin = ((R == 1) & (edt(E, 1) > pxmm)).astype(np.uint8)
    if not thin.any():
        return 0
    n, _, stats, _ = cv2.connectedComponentsWithStats(thin, connectivity=8)
    return int((stats[1:, cv2.CC_STAT_AREA] >= 0.3 * pxmm * pxmm).sum())


def contour_paths(groups: list[Group], bb: dict, p: dict, u: float) -> dict:
    """Kontur-Form: Schnittlinie im Abstand p.gap um das Motiv (Löcher gefüllt, Engstellen geschlossen)."""
    gap = p["gap"]
    extra = p.get("bleed", 0) if p["type"] == "sticker" else 0
    close = max(2, gap * 0.8 + 1.5)
    pad = (gap + extra + close + 3) * u
    box = {"x": bb["x"] - pad, "y": bb["y"] - pad, "w": bb["w"] + 2 * pad, "h": bb["h"] + 2 * pad}
    k = 900 / max(box["w"], box["h"])
    m, W, H = raster_art(groups, box, k)
    gp, cp = gap * u * k, close * u * k
    dA = edt(m, 1)                                         # Abstand zum Motiv
    C = (dA <= gp + cp).astype(np.uint8)
    dC = edt(C, 0)                                         # Abstand nach außen
    R = (((C == 1) & (dC >= cp)) | (m == 1)).astype(np.uint8)
    # Löcher füllen: alles, was vom Rand aus nicht erreichbar ist, gehört zur Form (4er-Nachbarschaft)
    _, lbl = cv2.connectedComponents((R == 0).astype(np.uint8), connectivity=4)
    border = set(np.unique(np.concatenate([lbl[0], lbl[-1], lbl[:, 0], lbl[:, -1]])).tolist())
    outside = np.isin(lbl, list(border)) & (R == 0)
    R = (~outside).astype(np.uint8)
    dOut, dIn = edt(R, 1), edt(R, 0)
    S = np.where(R == 1, 0.5 - dIn, dOut - 0.5).astype(np.float32)

    def to_u(loop):
        return rdp([(box["x"] + (x + 0.5) / k, box["y"] + (y + 0.5) / k) for x, y in loop], 0.35 / k)

    def loops(t):
        return iso_loops(S, t)

    def path(ls):
        return "".join(smooth_path(to_u(lp)) for lp in ls)
    cut_loops = loops(0)
    res = {"cut": path(cut_loops), "outer": None, "inner": None, "mid": None, "loops": len(cut_loops),
           "narrow": narrow_spots(R, u * k, dIn)}
    if p["type"] == "sticker" and p.get("bleed", 0) > 0:
        res["outer"] = path(loops(p["bleed"] * u * k))
    if p["type"] == "patch" and p.get("border", 0) > 0:
        res["inner"] = path(loops(-p["border"] * u * k))
        res["mid"] = path(loops(-p["border"] / 2 * u * k))
    return res


# ---------------------------------------------------------------- Produkt-Einstellungen
_UNSET = object()


def contour_name(p: dict):
    """Schnittlinien-Name für die freie Form; Sticker aus 1.2.0 mit WIRmachenDRUCK-Profil kennen das Feld nicht."""
    if "cutContour" in p:
        return p["cutContour"]
    return "cutkontur" if p.get("profile") == "wmd" else _UNSET


def cut_key(p: dict) -> str:
    return "cutContour" if p.get("shape") == "contour" and contour_name(p) is not _UNSET else "cutName"


def cut_name(p: dict) -> str | None:
    """Projekte ohne Profil: wie bisher „CutContour“."""
    if p.get("type") != "sticker" or not p.get("profile"):
        return "CutContour"
    return (contour_name(p) if cut_key(p) == "cutContour" else p.get("cutName")) or None


def white_name(p: dict) -> str | None:
    return (p.get("whiteName") or None) if p.get("type") == "sticker" and p.get("profile") else None


def use_white(p: dict) -> bool:
    return p.get("type") == "sticker" and bool(p.get("transparent")) and bool(white_name(p)) and p.get("white") is not False


def product_defaults(type_: str, bg: str = "#FFFFFF", art: list[str] | None = None, profile: str = "wmd") -> dict:
    """Wie productDefaults(): Startwerte für Sticker, Aufnäher und Buttons. Maße in mm."""
    bg = bg.upper() if bg and re.fullmatch(r"#[0-9a-fA-F]{6}", bg) else "#FFFFFF"
    dark = lab(bg)[0] < 50
    contrast = next((h for h in (art or []) if de00(lab(h), lab(bg)) > 25), "#FFFFFF" if dark else "#1B1B1D")
    if type_ == "sticker":
        pr = profile_by_id(profile) or PRINT_PROFILES[0]
        d = {"type": type_, "shape": "contour", "gap": pr["gap"], "bleed": pr["bleed"], "bg": bg, "transparent": False,
             "w": 80, "h": 80, "lock": "w", "radius": 4, "profile": pr["id"], "cutName": pr["cut"],
             "whiteName": pr["white"], "white": True}
        if "cutContour" in pr:
            d["cutContour"] = pr["cutContour"]
        return d
    if type_ == "patch":
        return {"type": type_, "shape": "contour", "gap": 2, "border": 2.5, "borderColor": contrast, "bg": bg,
                "w": 80, "h": 80, "lock": "w", "radius": 4}
    if type_ == "button":
        return {"type": type_, "d": 38, "cut": BUTTON_CUT[38], "bg": bg}
    return {"type": "textil"}


def substrate(p: dict) -> str | None:
    """Untergrund, auf dem gedruckt wird; Klarfolie hat keinen."""
    if p.get("type") == "sticker" and p.get("transparent"):
        return None
    return p.get("bg")


def auto_knockout(groups: list[Group], p: dict) -> list[int]:
    """Wie autoKnockout(): Farben, die dem Untergrund gleichen (ΔE < 12), werden nicht gedruckt – nie alle."""
    sub = substrate(p)
    if not sub:
        return []
    color = [g for g in groups if g.role == "color"]
    s = lab(sub)
    hits = [g.pi for g in color if de00(lab(g.hex), s) < 12]
    return [] if hits and len(hits) == len(color) else hits


# ---------------------------------------------------------------- Zusammensetzen
@dataclass
class Composed:
    svg: str            # Druckdatei (Farben, Hintergrund, ggf. Weiß und Schnittlinie als Sonderfarben)
    cut_svg: str        # nur die Schnittlinie
    u: float            # SVG-Einheiten pro mm
    vb: list[float]     # Datenformat (viewBox)
    cb: list[float]     # Endformat (Schnittlinie)
    end_mm: list[float]
    data_mm: list[float]
    motif_mm: list[float]
    width_cm: float     # Breite des Datenformats
    warn: str | None
    fixed: bool
    has_cut: bool
    cut_name: str | None
    white_name: str | None
    clear_white: list[str]
    clear_light: list[str]
    cut_loops: int = 1  # getrennte Schnittlinien (Kontur); mehr als eine heißt: der Sticker zerfällt
    narrow: int = 0     # Engstellen unter 2 mm (Kontur)


def compose(svg: str, p: dict, width_cm: float = 10.0, edits: dict | None = None) -> Composed | None:
    """Druckdatei und reine Schnittlinie für Sticker, Aufnäher und Buttons (wie compose() in der Oberfläche).

    svg: Ergebnis der Engine; p: Produkt (siehe product_defaults); width_cm: nur für alte Produkte ohne p.w.
    """
    if not p or p.get("type") in (None, "textil"):
        return None
    (vx, vy, vw, vh), groups = parse_groups(svg)
    groups = edited_groups(groups, edits)
    if not groups:
        return None
    # Motiv grob rastern, um Ausdehnung und Mittelpunkt zu finden
    k0 = 700 / max(vw, vh)
    r0, _, _ = raster_art(groups, {"x": vx, "y": vy, "w": vw, "h": vh}, k0)
    ys, xs = np.nonzero(r0)
    if not len(xs):
        return None
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
    bb = {"x": vx + x0 / k0, "y": vy + y0 / k0, "w": (x1 - x0 + 1) / k0, "h": (y1 - y0 + 1) / k0}
    cx, cy = bb["x"] + bb["w"] / 2, bb["y"] + bb["h"] / 2
    px = vx + (xs + 0.5) / k0 - cx
    py = vy + (ys + 0.5) / k0 - cy
    rmax = math.sqrt(float((px * px + py * py).max())) + 0.7 / k0

    typ = p["type"]
    shape = p.get("shape") or "circle"
    fixed = typ != "button" and (p.get("w") or 0) > 0
    W = p["w"] if fixed else 0
    H = (p["w"] if shape == "circle" else (p.get("h") or p["w"])) if fixed else 0
    m = p.get("gap", 0) if shape == "contour" else p.get("gap", 0) + (p.get("border", 0) if typ == "patch" else 0)
    warn = None

    def room(ln):
        nonlocal warn
        r = ln - 2 * m
        if r >= 1:
            return r
        warn = "Abstand bzw. Rand ist zu groß für dieses Format"
        return 1

    # Einheiten pro mm
    if typ == "button":
        u = rmax / (0.45 * p["d"])  # Motiv füllt 90 % der Fläche
    elif not fixed:
        u = bb["w"] / (width_cm * 10)
    elif shape == "contour":
        u = bb["h"] / room(H) if p.get("lock") == "h" else bb["w"] / room(W)
    elif shape == "circle":
        u = rmax / (room(W) / 2)
    elif shape == "oval":
        A, B, pd = room(W) / 2, room(H) / 2, 0.7 / k0
        u = math.sqrt(float((((np.abs(px) + pd) / A) ** 2 + ((np.abs(py) + pd) / B) ** 2).max()))
    else:
        u = max(bb["w"] / room(W), bb["h"] / room(H))

    outer = inner = None
    loops, narrow = 1, 0
    if typ == "button":
        cut = ellipse_path(cx, cy, p["cut"] / 2 * u, p["cut"] / 2 * u)
    elif shape == "contour":
        r = contour_paths(groups, bb, p, u)
        # bis zu zwei Korrekturdurchläufe, damit die Schnittbreite (bzw. -höhe) dem eingegebenen Wert entspricht
        for _ in range(2 if fixed else 0):
            lock_h = p.get("lock") == "h"
            target, side, motif = (H, 3, bb["h"]) if lock_h else (W, 2, bb["w"])
            got = path_box(r["cut"])[side] / u
            extra = got - motif / u
            if abs(got - target) <= 0.05 or target - extra <= 1:
                break
            u = motif / (target - extra)
            r = contour_paths(groups, bb, p, u)
        cut, outer, inner, loops, narrow = r["cut"], r["outer"], r["inner"], r["loops"], r["narrow"]
    elif fixed:
        R = (p["radius"] if p.get("radius") is not None else 4) if shape == "rounded" else 0

        def mk(lv):
            if shape in ("circle", "oval"):
                return ellipse_path(cx, cy, (W / 2 + lv) * u, (H / 2 + lv) * u)
            return round_rect_path(cx - (W / 2 + lv) * u, cy - (H / 2 + lv) * u, (W + 2 * lv) * u, (H + 2 * lv) * u,
                                   max(0, R + lv) * u if R > 0 else 0)
        cut = mk(0)
        if typ == "sticker" and p.get("bleed", 0) > 0:
            outer = mk(p["bleed"])
        if typ == "patch" and p.get("border", 0) > 0:
            inner = mk(-p["border"])
    else:
        g = p.get("gap", 0) * u

        def mk(lv):
            o = g + lv * u
            if shape == "circle":
                return ellipse_path(cx, cy, rmax + o, rmax + o)
            if shape == "oval":
                return ellipse_path(cx, cy, bb["w"] / 2 * math.sqrt(2) + o, bb["h"] / 2 * math.sqrt(2) + o)
            rc = (p.get("gap", 0) + 3) * u + lv * u if shape == "rounded" else 0
            return round_rect_path(bb["x"] - o, bb["y"] - o, bb["w"] + 2 * o, bb["h"] + 2 * o, rc)
        cut = mk(0)
        if typ == "sticker" and p.get("bleed", 0) > 0:
            outer = mk(p["bleed"])
        if typ == "patch" and p.get("border", 0) > 0:
            inner = mk(-p["border"])

    # Rahmen der Datei = äußerste Form
    cb, vb = path_box(cut), path_box(outer or cut)
    end_mm, data_mm = [cb[2] / u, cb[3] / u], [vb[2] / u, vb[3] / u]
    sw = 0.1 * u  # Schnittlinie 0,1 mm

    def grp(gid, label, hexc, role, d, extra=""):
        return (f'<g id="{gid}" inkscape:groupmode="layer" inkscape:label="{label}" data-color="{hexc}" '
                f'data-role="{role}" {extra}><path d="{d}"/></g>')
    bg_hex = (p.get("bg") or "#FFFFFF").upper()
    parts = []
    if typ == "sticker" and not p.get("transparent"):
        parts.append(grp("hintergrund", f"Hintergrund {bg_hex}", bg_hex, "bg", outer or cut, f'fill="{bg_hex}" fill-rule="evenodd"'))
    if typ == "patch":
        parts.append(grp("stoff", f"Stoff {bg_hex}", bg_hex, "bg", cut, f'fill="{bg_hex}" fill-rule="evenodd"'))
    if typ == "button":
        parts.append(grp("hintergrund", f"Hintergrund {bg_hex}", bg_hex, "bg", cut, f'fill="{bg_hex}" fill-rule="evenodd"'))
    # Weißdruck: alle Motivflächen als eigene Sonderfarbe (Klarfolie)
    wn = white_name(p) if use_white(p) else None
    if wn:
        white_d = "".join(f'<path d="{d}"/>' for g in groups for d in g.paths)
        parts.append(f'<g id="White" inkscape:groupmode="layer" inkscape:label="{esc(wn)}" data-color="#FFFFFF" '
                     f'data-role="white" data-spot="{esc(wn)}" fill="#FFFFFF" fill-rule="evenodd">{white_d}</g>')
    parts.extend(_group_xml(g) for g in groups)
    # Klarfolie ohne Weißdruck: weiße Flächen bleiben durchsichtig, helle Farben scheinen durch
    clear_white, clear_light = [], []
    if typ == "sticker" and p.get("transparent") and not wn:
        for g in groups:
            L = lab(g.hex)[0]
            if L > 92:
                clear_white.append(g.hex)
            elif L > 75:
                clear_light.append(g.hex)
    if typ == "patch" and inner:
        bc = (p.get("borderColor") or "#1B1B1D").upper()
        parts.append(grp("rand", f"Rand {bc}", bc, "border", cut + inner, f'fill="{bc}" fill-rule="evenodd"'))
    cn = cut_name(p)
    cut_g = grp("CutContour", esc(cn or "CutContour"), CUT_COLOR, "cut", cut,
                f'data-spot="{esc(cn or "CutContour")}" fill="none" stroke="{CUT_COLOR}" stroke-width="{n2(sw)}"')
    info = f"Endformat {fmt(end_mm[0])} x {fmt(end_mm[1])} mm, Datenformat {fmt(data_mm[0])} x {fmt(data_mm[1])} mm"
    head = (f'<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="{_SVG_NS}" xmlns:inkscape="{_INK}" '
            f'width="{vb[2] / u:.2f}mm" height="{vb[3] / u:.2f}mm" viewBox="{" ".join(n2(v) for v in vb)}" '
            f'data-trim="{" ".join(n2(v) for v in cb)}">\n<!-- Erstellt mit Vektorwerk: {PRODUCTS[typ]}, {info} -->\n')
    out = head + "\n".join(parts) + ("\n" + cut_g if cn else "") + "\n</svg>"
    cut_svg = head + cut_g + "\n</svg>"
    return Composed(out, cut_svg, u, vb, cb, end_mm, data_mm, [bb["w"] / u, bb["h"] / u], vb[2] / u / 10, warn,
                    fixed, bool(cn), cn, wn, clear_white, clear_light, loops, narrow)


# ---------------------------------------------------------------- Prüfliste
def format_info(c: Composed, p: dict, check: dict | None = None, colors: list[str] | None = None,
                hidden: list[int] | None = None) -> dict:
    """Wie formatInfo(): Endformat, Datenformat und Prüfpunkte.

    check: Druck-Check der Engine (Result.check); colors: gedruckte Farben (für die CMYK-Prüfung)."""
    rows, checks = [], []

    def ok(text):
        checks.append({"ok": True, "text": text})

    def bad(text):
        checks.append({"ok": False, "text": text})

    def mm(v):
        return f"{fmt(v[0])} × {fmt(v[1])} mm"
    hid = set(hidden or [])
    iss = sum(i.get("thin", 0) + i.get("gaps", 0) for i in (check or {}).get("issues", []) if i.get("pi") not in hid)
    if p["type"] == "button":
        rows += [["Endformat", "sichtbare Fläche des Buttons", f"Ø {fmt(p['d'])} mm"],
                 ["Datenformat", "Druckvorlage inkl. Umschlag", f"Ø {fmt(p['cut'])} mm"]]
        ok(f"Button Ø {fmt(p['d'])} mm, Druckvorlage Ø {fmt(p['cut'])} mm")
    else:
        rnd = p.get("shape") == "circle"
        end = f"Ø {fmt(c.end_mm[0])} mm" if rnd else mm(c.end_mm)
        bleed = p["type"] == "sticker" and p.get("bleed", 0) > 0
        data = f"Ø {fmt(c.data_mm[0])} mm" if rnd else mm(c.data_mm)
        rows.append(["Endformat", "fertige Größe nach dem Schnitt", end])
        rows.append(["Datenformat", f"Dateigröße mit {fmt(p['bleed'])} mm Beschnitt" if bleed else "Dateigröße, ohne Beschnitt", data])
        rows.append(["Motiv", f"{fmt(p['gap'])} mm Abstand zum Rand" if p["type"] == "patch" else
                     f"{fmt(p['gap'])} mm Abstand zur Schnittlinie" if p.get("shape") == "contour" else
                     f"mit {fmt(p['gap'])} mm Sicherheitsabstand eingepasst", mm(c.motif_mm)])
        ok(f"Endformat {end}")
        if p["type"] == "sticker":
            if p.get("bleed", 0) >= 1:
                ok(f"Beschnitt {fmt(p['bleed'])} mm rundum" + (" (bleibt auf Klarfolie leer)" if p.get("transparent") else ""))
            elif p.get("transparent"):
                bad("Kein Beschnitt – die meisten Druckereien verlangen das Datenformat auch bei Klarfolie (meist 2–3 mm)")
            else:
                bad("Zu wenig Beschnitt – am Rand können weiße Blitzer entstehen (empfohlen 2 mm)")
            if p.get("gap", 0) >= 1.5:
                ok(f"{'Abstand' if p.get('shape') == 'contour' else 'Sicherheitsabstand'} {fmt(p['gap'])} mm")
            else:
                bad("Sicherheitsabstand unter 1,5 mm – das Motiv könnte angeschnitten werden")
            if min(c.end_mm) < 20:
                bad("Sehr klein (unter 2 cm) – feine Details gehen verloren")
        elif min(c.end_mm) < 30:
            bad("Aufnäher unter 3 cm werden selten sauber gestickt")
        if c.warn:
            bad(c.warn)
        if p.get("shape") == "contour":
            what = "Aufnäher" if p["type"] == "patch" else "Sticker"
            if c.cut_loops > 1:
                bad(f"{what} zerfällt in {c.cut_loops} Teile – Abstand vergrößern, damit eine zusammenhängende Form entsteht")
            else:
                ok("Konturschnitt: eine zusammenhängende Form")
            if c.narrow:
                bad(f"{c.narrow} Engstelle{'n' if c.narrow > 1 else ''} unter 2 mm – dort kann der {what} "
                    "beim Schneiden oder Abziehen reißen")
    if iss:
        bad(f"{iss} Problemstelle{'n' if iss > 1 else ''} im Druck-Check")
    else:
        ok("Druck-Check: alles druckbar")
    out = [h for h in (colors or []) if not cmyk_check(h)["ok"]]
    if out:
        bad(f"{len(out)} Farbe{'n werden' if len(out) > 1 else ' wird'} im Druck (CMYK) stumpfer als am Bildschirm")
    else:
        ok("Farben liegen im Druckfarbraum (CMYK)")
    if p["type"] == "sticker" and p.get("profile"):
        pr = profile_by_id(p["profile"])
        rows.append(["Druckerei", f"Schnittlinie „{c.cut_name}“" if c.has_cut else "ohne Schnittlinie in der Datei",
                     pr["name"] if pr else "Eigene Werte"])
        if pr and pr.get("minMm") and min(c.end_mm) < pr["minMm"] - 0.05:
            bad(f"{pr['name']} druckt Sticker erst ab {fmt(pr['minMm'])} × {fmt(pr['minMm'])} mm")
        if pr and p.get("bleed", 0) < pr["bleed"]:
            bad(f"{pr['name']} verlangt {fmt(pr['bleed'])} mm Beschnitt")
    if c.has_cut:
        ok(f"Schnittlinie „{c.cut_name}“ als Sonderfarbe im PDF")
    else:
        ok("Keine Schnittlinie in der Datei – die Druckerei legt die Kontur an")
    if p["type"] == "sticker" and p.get("transparent"):
        if c.white_name:
            ok(f"Weißdruck „{c.white_name}“ unter dem Motiv")
        elif white_name(p):
            bad("Ohne Weißdruck scheinen die Farben auf Klarfolie durch")
        else:
            if c.clear_white:
                n = len(c.clear_white)
                bad(f"Weiß ist auf Klarfolie nicht druckbar – {n} weiße Fläche{'n bleiben' if n > 1 else ' bleibt'} durchsichtig")
            if c.clear_light:
                n = len(c.clear_light)
                bad(f"{n} helle Farbe{'n scheinen' if n > 1 else ' scheint'} auf Klarfolie durch (lasierend)")
    return {"rows": rows, "checks": checks, "warns": [k["text"] for k in checks if not k["ok"]]}
