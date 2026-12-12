"""Export: Formate, Siebdruck-Filme (mehrseitiges PDF) und ZIP-Pakete."""

from __future__ import annotations

import io
import re
import warnings
import zipfile
import xml.etree.ElementTree as ET
from datetime import date
from xml.sax.saxutils import escape

import cairosvg
from PIL import Image, PngImagePlugin
from pypdf import PdfReader, PdfWriter

from . import pdfvec

SVG_NS = "http://www.w3.org/2000/svg"

MARGIN = 25.0  # mm Rand um das Motiv
MARK_GAP = 9.0  # mm Abstand Passkreuz <-> Motiv
MARK_R = 4.0  # mm Radius Passkreuz
FOOT = 12.0  # mm Platz für die Fußzeile
FONT = 'font-family="DejaVu Sans, Arial, sans-serif"'


def _parse(svg: str):
    root = ET.fromstring(svg.encode("utf-8"))
    vb = [float(v) for v in root.get("viewBox", "0 0 100 100").replace(",", " ").split()]
    groups = [g for g in root.iter(f"{{{SVG_NS}}}g") if g.get("data-color") and g.get("data-role") != "cut"]
    return vb, groups


# Schnittlinie (Sticker/Aufnäher/Button) ist eine Ebene mit data-role="cut", Weißdruck eine mit data-role="white":
# im PDF werden beide echte Sonderfarben (Separation, Name aus data-spot), im PNG fehlen sie,
# in den Filmen fehlt die Schnittlinie, Weiß bekommt einen eigenen Film.
_CUT = re.compile(r'<g\b[^>]*data-role="(?:cut|white)"[^>]*>.*?</g>', re.S)


def strip_cut(svg: str) -> str:
    return _CUT.sub("", svg)


def to_pdf(svg: str, name: str = "motiv") -> bytes:
    if pdfvec.has_spot(svg):
        try:
            return pdfvec.svg_to_pdf(svg, name)
        except (pdfvec.Unsupported, ET.ParseError, ValueError):
            pass
    return cairosvg.svg2pdf(bytestring=svg.encode("utf-8"))


def to_eps(svg: str, name: str = "motiv") -> bytes:
    """EPS; bei Produkten mit Schnittlinie/Weißdruck mit echten Sonderfarben (cairosvg kennt keine)."""
    if pdfvec.has_spot(svg):
        try:
            return pdfvec.svg_to_eps(svg, name)
        except (pdfvec.Unsupported, ET.ParseError, ValueError):
            pass
    return cairosvg.svg2eps(bytestring=svg.encode("utf-8"))


PNG_DPI = 300
PNG_MAX_PX = 12000
_VB = re.compile(r'viewBox="\s*[-\d.eE]+[\s,]+[-\d.eE]+[\s,]+([\d.eE]+)[\s,]+([\d.eE]+)')


def to_png(svg: str, width_cm: float) -> bytes:
    """PNG in Druckbreite mit 300 dpi (bei sehr großen Motiven weniger), transparent, mit dpi-Angabe (pHYs)
    und sRGB-Kennung – sonst öffnen Photoshop und DTF-Software es mit 72/96 dpi in falscher Größe."""
    clean = strip_cut(svg)
    m = _VB.search(clean)
    aspect = float(m.group(2)) / float(m.group(1)) if m and float(m.group(1)) > 0 else 1.0
    pw = width_cm / 2.54 * PNG_DPI
    k = min(1.0, PNG_MAX_PX / max(pw, pw * aspect))
    out_w = max(1, int(round(pw * k)))
    raw = cairosvg.svg2png(bytestring=clean.encode("utf-8"), output_width=out_w)
    dpi = out_w / (width_cm / 2.54)
    info = PngImagePlugin.PngInfo()
    info.add(b"sRGB", b"\x00")
    buf = io.BytesIO()
    with warnings.catch_warnings():  # eigenes PNG bis 12000 × 12000 px, keine „Dekompressionsbombe“
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(raw)) as im:
            im.save(buf, "PNG", dpi=(dpi, dpi), pnginfo=info, compress_level=6)
    return buf.getvalue()


def png_dpi(body: bytes) -> int:
    """dpi aus dem pHYs-Block eines PNG (0, wenn keiner da ist)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(body)) as im:
            d = im.info.get("dpi")
    return int(round(d[0])) if d else 0


def _paths(g) -> str:
    return "".join(f'<path d="{escape(p.get("d"))}"/>' for p in g.iter(f"{{{SVG_NS}}}path") if p.get("d"))


def _marks(ox: float, oy: float, w: float, h: float) -> str:
    """Passkreuze mittig an allen vier Seiten + Eckmarken (alles in mm)."""
    cx, cy = ox + w / 2, oy + h / 2
    r = MARK_R
    out = ['<g fill="none" stroke="#000" stroke-width="0.25">']
    for x, y in [(cx, oy - MARK_GAP), (cx, oy + h + MARK_GAP), (ox - MARK_GAP, cy), (ox + w + MARK_GAP, cy)]:
        out.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{r * 0.6:.2f}"/>'
                   f'<path d="M{x - r:.2f} {y:.2f}H{x + r:.2f}M{x:.2f} {y - r:.2f}V{y + r:.2f}"/>')
    L = 6.0
    for x, y, sx, sy in [(ox, oy, -1, -1), (ox + w, oy, 1, -1), (ox, oy + h, -1, 1), (ox + w, oy + h, 1, 1)]:
        out.append(f'<path d="M{x + sx * 3:.2f} {y:.2f}h{sx * L:.2f}M{x:.2f} {y + sy * 3:.2f}v{sy * L:.2f}"/>')
    out.append("</g>")
    return "".join(out)


# Filme auf festem Papier: Hochformat-Maße in mm; Querformat wird genommen, wenn es nur so passt
PAPERS = {"a4": (210.0, 297.0, "A4"), "a3": (297.0, 420.0, "A3"), "a3plus": (329.0, 483.0, "A3+")}
FILM_M = 16.0   # mm Rand um das Motiv auf festem Papier (Passkreuze brauchen 13 mm)
BAR_W = 100.0   # mm Kontrollbalken


class FilmError(ValueError):
    """Motiv passt nicht auf das gewählte Papier."""


def film_layout(w: float, h: float, extra_h: float, paper: str | None, bar: bool = False):
    """Seitengröße und Lage des Motivs: (Seite B, Seite H, x, y, Rand) oder None, wenn es nicht passt.

    Unterhalb des Motivs liegen extra_h mm für Legende/Kontrollbalken, darunter die Fußzeile."""
    if not paper or paper == "auto":
        m = MARGIN
        pw = max(w + 2 * m, BAR_W + 20 if bar else 0)
        return pw, h + 2 * m + extra_h + FOOT, (pw - w) / 2, m, m
    PW, PH, _ = PAPERS[paper]
    m = FILM_M
    need_w, need_h = max(w + 2 * m, BAR_W + 20 if bar else 0), h + 2 * m + extra_h + FOOT
    for pw, ph in ((PW, PH), (PH, PW)):
        if need_w <= pw + 1e-6 and need_h <= ph + 1e-6:
            return pw, ph, (pw - w) / 2, (ph - FOOT - (h + 2 * m + extra_h)) / 2 + m, m
    return None


def film_fits(w: float, h: float, paper: str | None, bar: bool = True) -> bool:
    return film_layout(w, h, _bar_extra(paper) if bar else 0, paper, bar) is not None


def _bar_extra(paper: str | None) -> float:
    return 0.0 if not paper or paper == "auto" else 27.0 - FILM_M  # Balken liegt 17–26 mm unter dem Motiv


def _bar(cx: float, y: float) -> str:
    """10-cm-Kontrollmaß: nach dem Ausdruck nachmessen, ob der Drucker nicht skaliert hat."""
    x0 = cx - BAR_W / 2
    ticks = "".join(f"M{x0 + i * 10:.2f} {y + 3 - (3.5 if i % 5 == 0 else 2):.2f}V{y + 3:.2f}" for i in range(11))
    return (f'<g stroke="#000" fill="none"><path d="M{x0:.2f} {y + 3:.2f}H{x0 + BAR_W:.2f}" stroke-width="0.35"/>'
            f'<path d="{ticks}" stroke-width="0.25"/></g>'
            f'<text x="{cx:.2f}" y="{y + 8:.2f}" {FONT} font-size="2.6" text-anchor="middle">'
            f"10 cm Kontrollmaß – nach dem Ausdruck nachmessen (Druck ohne Skalierung)</text>")


def _page(inner: str, vb, w: float, h: float, footer: str, extra=None, extra_h: float = 0,
          paper: str | None = None, mirror: bool = False, bar: bool = False) -> str:
    lay = film_layout(w, h, extra_h, paper, bar)
    if lay is None:
        raise FilmError("passt nicht")
    pw, ph, ox, oy, m = lay
    art = (f'<svg x="{ox:.2f}" y="{oy:.2f}" width="{w:.2f}" height="{h:.2f}" '
           f'viewBox="{" ".join(f"{v:g}" for v in vb)}" preserveAspectRatio="none">{inner}</svg>{_marks(ox, oy, w, h)}')
    if mirror:  # schichtseitig: Motiv und Marken spiegeln, Schrift bleibt lesbar
        art = f'<g transform="matrix(-1 0 0 1 {2 * ox + w:.2f} 0)">{art}</g>'
    fx = MARGIN if not paper or paper == "auto" else 10.0
    return (
        f'<svg xmlns="{SVG_NS}" width="{pw:.2f}mm" height="{ph:.2f}mm" viewBox="0 0 {pw:.2f} {ph:.2f}">'
        f'<rect width="100%" height="100%" fill="#fff"/>{art}'
        f"{extra(ox, oy) if extra else ''}{_bar(ox + w / 2, oy + h + 17) if bar else ''}"
        f'<text x="{fx}" y="{ph - FOOT / 2:.2f}" {FONT} font-size="3.4" fill="#000">{footer}</text>'
        f"</svg>"
    )


def _labels(groups) -> list[tuple[str, str]]:
    out, n = [], 0
    for g in groups:
        hexc = (g.get("data-color") or "#000000").upper()
        pms = g.get("data-pantone") or ""
        role = g.get("data-role")
        if role == "underbase":
            out.append(("Unterleger Weiß", hexc))
        elif role == "white":
            out.append((f"Weißdruck ({g.get('data-spot') or 'White'})", hexc))
        elif role in ("bg", "border"):
            out.append(((g.get("{http://www.inkscape.org/namespaces/inkscape}label") or "Hintergrund").split(" #")[0], hexc))
        else:
            n += 1
            out.append((f"Farbe {n}", f"{pms} ({hexc})" if pms else hexc))
    return out


def films_pdf(svg: str, name: str, width_cm: float, paper: str | None = None, mirror: bool = False,
              bar: bool = True) -> bytes:
    """Seite 1: farbige Übersicht mit Farbliste in Druckreihenfolge. Danach ein schwarzer Film pro Ebene.

    paper: None/"auto" (Seite so groß wie nötig), "a4", "a3", "a3plus"; mirror: Filme seitenverkehrt;
    bar: 10-cm-Kontrollmaß auf jedem Film."""
    vb, groups = _parse(svg)
    if not groups:
        raise ValueError("Keine Farbebenen im SVG.")
    if paper and paper != "auto" and paper not in PAPERS:
        raise ValueError("Unbekanntes Papierformat.")
    w = width_cm * 10.0
    h = w * vb[3] / vb[2]
    size = f"{w / 10:.1f} × {h / 10:.1f} cm".replace(".", ",")
    bx = _bar_extra(paper) if bar else 0
    if film_layout(w, h, bx, paper, bar) is None:
        pw, ph, label = PAPERS[paper]
        raise FilmError(f"Das Motiv ({size}) passt mit Passkreuzen nicht auf {label} "
                        f"({pw / 10:g} × {ph / 10:g} cm, auch nicht quer)".replace(".", ",")
                        + " – kleiner drucken oder größeres Papier wählen.")
    today = date.today().strftime("%d.%m.%Y")
    title = escape(name)
    labels = _labels(groups)
    n = len(groups)
    tail = (f" · {PAPERS[paper][2]}" if paper in PAPERS else "") + (" · gespiegelt" if mirror else "")

    # Übersicht: farbig, mit Legende (auf festem Papier notfalls verkleinert)
    inner = "".join(f'<g fill="{escape(g.get("data-color"))}" fill-rule="evenodd">{_paths(g)}</g>' for g in groups)
    row_h = 6.5
    leg_h = n * row_h + 4
    ow, oh, note = w, h, ""
    if film_layout(w, h, leg_h, paper) is None:
        PW, PH, _ = PAPERS[paper]
        k = max(min((pw - 2 * FILM_M) / w, (ph - FOOT - 2 * FILM_M - leg_h) / h) for pw, ph in ((PW, PH), (PH, PW)))
        ow, oh, note = w * k, h * k, f" · verkleinert {k * 100:.0f} %"

    def legend(ox, oy):
        m = film_layout(ow, oh, leg_h, paper)[4]
        out = [f'<text x="{ox:.2f}" y="{oy + oh + m - 4:.2f}" {FONT} font-size="3.6" font-weight="bold">Druckreihenfolge</text>']
        for i, ((lab, val), g) in enumerate(zip(labels, groups)):
            y = oy + oh + m + 2 + i * row_h
            out.append(f'<rect x="{ox:.2f}" y="{y:.2f}" width="4.5" height="4.5" '
                       f'fill="{escape(g.get("data-color"))}" stroke="#000" stroke-width="0.2"/>'
                       f'<text x="{ox + 7:.2f}" y="{y + 3.6:.2f}" {FONT} font-size="3.4">'
                       f"{i + 1}. {escape(lab)} – {escape(val)}</text>")
        return "".join(out)
    pages = [_page(inner, vb, ow, oh, f"{title} · Übersicht · {n} Filme · {size}{note} · {today}",
                   legend, leg_h, paper)]

    for i, ((lab, val), g) in enumerate(zip(labels, groups), 1):
        inner = f'<g fill="#000" fill-rule="evenodd">{_paths(g)}</g>'
        pages.append(_page(inner, vb, w, h,
                           f"{title} · Film {i}/{n} · {escape(lab)} · {escape(val)} · {size}{tail} · {today}",
                           None, bx, paper, mirror, bar))

    writer = PdfWriter()
    for p in pages:
        for page in PdfReader(io.BytesIO(cairosvg.svg2pdf(bytestring=p.encode("utf-8")))).pages:
            writer.add_page(page)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- Freigabe-PDF (A4) für Kunden
A4_W, A4_H, PM = 210.0, 297.0, 15.0
CUT_STROKE = "#E6007E"


def _wrap(text: str, size: float, width_mm: float) -> list[str]:
    """Grober Zeilenumbruch: DejaVu Sans ist im Mittel ~0,55 × Schriftgröße breit."""
    per = max(8, int(width_mm / (size * 0.55)))
    out: list[str] = []
    for para in str(text).splitlines() or [""]:
        line = ""
        for word in para.split():
            if line and len(line) + 1 + len(word) > per:
                out.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        out.append(line)
    return out


def _t(x: float, y: float, s: str, size: float = 3.4, bold: bool = False, color: str = "#000", anchor: str = "start") -> str:
    weight = ' font-weight="bold"' if bold else ""
    return (f'<text x="{x:.2f}" y="{y:.2f}" {FONT} font-size="{size}" fill="{color}" text-anchor="{anchor}"'
            f"{weight}>{escape(str(s))}</text>")


def _motif(svg: str):
    """Ebenen fürs Vorschaubild: Farbflächen und Schnittlinie (gestrichelt). Weißdruck liegt darunter und fehlt hier."""
    root = ET.fromstring(svg.encode("utf-8"))
    vb = [float(v) for v in root.get("viewBox", "0 0 100 100").replace(",", " ").split()]
    fills, cuts = [], []
    for g in root.iter(f"{{{SVG_NS}}}g"):
        if not g.get("data-color"):
            continue
        role = g.get("data-role")
        if role == "white":
            continue
        (cuts if role == "cut" else fills).append((g.get("fill") or g.get("data-color"), _paths(g)))
    return vb, fills, cuts


def proof_pdf(svg: str, meta: dict, name: str) -> bytes:
    vb, fills, cuts = _motif(svg)
    today = date.today().strftime("%d.%m.%Y")
    o = [f'<rect width="{A4_W}" height="{A4_H}" fill="#fff"/>',
         _t(PM, 22, "Druckfreigabe", 7.5, True),
         _t(A4_W - PM, 22, meta.get("date") or today, 3.6, color="#555", anchor="end"),
         f'<path d="M{PM} 26.5H{A4_W - PM}" stroke="#000" stroke-width="0.35"/>',
         _t(PM, 33.5, meta.get("title") or name, 4.6, True)]
    sub = meta.get("subtitle")
    if sub:
        o.append(_t(PM, 39, sub, 3.4, color="#555"))

    # Vorschau
    bx, by, bw, bh = PM, 43.0, A4_W - 2 * PM, 92.0
    o.append(f'<rect x="{bx}" y="{by}" width="{bw}" height="{bh}" rx="2" fill="#F4F4F2" stroke="#DDD" stroke-width="0.3"/>')
    pad = 8.0
    k = min((bw - 2 * pad) / vb[2], (bh - 2 * pad) / vb[3])
    w, h = vb[2] * k, vb[3] * k
    x0, y0 = bx + (bw - w) / 2, by + (bh - h) / 2
    back = meta.get("backdrop")
    if back:
        o.append(f'<rect x="{x0:.2f}" y="{y0:.2f}" width="{w:.2f}" height="{h:.2f}" fill="{escape(back)}"/>')
    inner = "".join(f'<g fill="{escape(c)}" fill-rule="evenodd">{p}</g>' for c, p in fills)
    sw, dash = 0.35 / k, 1.6 / k
    inner += "".join(f'<g fill="none" stroke="{CUT_STROKE}" stroke-width="{sw:.4f}" stroke-dasharray="{dash:.3f} {dash * 0.6:.3f}">{p}</g>'
                     for _, p in cuts)
    o.append(f'<svg x="{x0:.2f}" y="{y0:.2f}" width="{w:.2f}" height="{h:.2f}" viewBox="{" ".join(f"{v:g}" for v in vb)}" '
             f'preserveAspectRatio="none">{inner}</svg>')
    if cuts:
        o.append(_t(bx + bw - 3, by + bh - 3, "- - - Schnittkante", 2.8, color=CUT_STROKE, anchor="end"))

    # Daten (links) und Kunde/Farben (rechts)
    y = by + bh + 9
    o.append(_t(PM, y, "Daten", 3.8, True))
    ry = y + 6
    for label, value in (meta.get("rows") or [])[:14]:
        o.append(_t(PM, ry, label, 3.2, color="#555"))
        lines = _wrap(value, 3.3, 52)[:3]
        for i, ln in enumerate(lines):
            o.append(_t(PM + 34, ry + i * 4.2, ln, 3.3, True))
        ry += 5.6 + (len(lines) - 1) * 4.2
    cx = 112.0
    o.append(_t(cx, y, "Auftrag", 3.8, True))
    cy = y + 6
    for label, key in (("Kunde", "kunde"), ("Auftrag", "auftrag"), ("Stückzahl", "menge")):
        o.append(_t(cx, cy, label, 3.2, color="#555"))
        val = str(meta.get(key) or "").strip()
        if val:
            o.append(_t(cx + 22, cy, _wrap(val, 3.3, 60)[0], 3.3, True))
        else:
            o.append(f'<path d="M{cx + 22} {cy + 0.8}H{A4_W - PM}" stroke="#BBB" stroke-width="0.25"/>')
        cy += 6.2
    colors = (meta.get("colors") or [])[:12]
    if colors:
        cy += 3
        o.append(_t(cx, cy, "Farben", 3.8, True))
        cy += 6
        for i, c in enumerate(colors):
            col, row = i % 2, i // 2
            xx, yy = cx + col * 42, cy + row * 6
            o.append(f'<rect x="{xx}" y="{yy - 3.4}" width="4.2" height="4.2" rx="0.6" fill="{escape(c.get("hex", "#000"))}" stroke="#999" stroke-width="0.2"/>')
            o.append(_t(xx + 6, yy, str(c.get("name") or c.get("hex"))[:22], 3.0))
        cy += ((len(colors) + 1) // 2) * 6
    y = max(ry, cy) + 4
    note = str(meta.get("notiz") or "").strip()
    if note:
        o.append(_t(PM, y, "Hinweis", 3.8, True))
        for i, ln in enumerate(_wrap(note, 3.3, A4_W - 2 * PM)[:4]):
            o.append(_t(PM, y + 6 + i * 4.4, ln, 3.3))
        y += 8 + min(4, len(_wrap(note, 3.3, A4_W - 2 * PM))) * 4.4

    # Freigabe
    fy = max(y + 2, 236.0)
    o.append(f'<path d="M{PM} {fy}H{A4_W - PM}" stroke="#000" stroke-width="0.35"/>')
    info = ("Bitte prüfen Sie Motiv, Schreibweise, Farben und Maße. Farben am Bildschirm können vom Druck abweichen. "
            "Mit Ihrer Unterschrift geben Sie den Druck in dieser Form frei.")
    for i, ln in enumerate(_wrap(info, 3.1, A4_W - 2 * PM)):
        o.append(_t(PM, fy + 6 + i * 4.2, ln, 3.1, color="#333"))
    cyb = fy + 20
    for i, lab in enumerate(("Freigegeben", "Freigegeben mit Änderungen", "Nicht freigegeben")):
        xx = PM + i * 60
        o.append(f'<rect x="{xx}" y="{cyb - 3.6}" width="4.2" height="4.2" fill="none" stroke="#000" stroke-width="0.3"/>')
        o.append(_t(xx + 6.5, cyb, lab, 3.3))
    ly = cyb + 18
    o.append(f'<path d="M{PM} {ly}H{PM + 60}M{PM + 75} {ly}H{A4_W - PM}" stroke="#000" stroke-width="0.3"/>')
    o.append(_t(PM, ly + 4.5, "Datum", 2.9, color="#555"))
    o.append(_t(PM + 75, ly + 4.5, "Unterschrift", 2.9, color="#555"))
    o.append(_t(A4_W - PM, A4_H - 8, "Erstellt mit Vektorwerk", 2.6, color="#999", anchor="end"))

    page = (f'<svg xmlns="{SVG_NS}" width="{A4_W}mm" height="{A4_H}mm" viewBox="0 0 {A4_W} {A4_H}">'
            + "".join(o) + "</svg>")
    return cairosvg.svg2pdf(bytestring=page.encode("utf-8"))


def film_opts(raw) -> dict:
    """Filmoptionen aus dem Formular ({"paper": "a4", "mirror": true, "bar": true}); Unbekanntes wird ignoriert."""
    o = raw if isinstance(raw, dict) else {}
    paper = o.get("paper") if o.get("paper") in PAPERS else None
    return {"paper": paper, "mirror": o.get("mirror") is True, "bar": o.get("bar") is not False}


def convert(svg: str, fmt: str, width_cm: float, name: str = "motiv", film: dict | None = None) -> tuple[bytes, str]:
    raw = svg.encode("utf-8")
    if fmt == "svg":
        return raw, "image/svg+xml"
    if fmt == "pdf":
        return to_pdf(svg, name), "application/pdf"
    if fmt == "eps":
        return to_eps(svg, name), "application/postscript"
    if fmt == "png":
        return to_png(svg, width_cm), "image/png"
    if fmt == "films":
        return films_pdf(svg, name, width_cm, **film_opts(film)), "application/pdf"
    raise ValueError("Unbekanntes Format.")


SUFFIX = {"svg": ".svg", "pdf": ".pdf", "eps": ".eps", "png": ".png", "films": "_Filme.pdf"}
PROOF_SUFFIX = "_Freigabe.pdf"
_SAFE = re.compile(r"[^\w.\- ]+")


def safe_name(name: str) -> str:
    return _SAFE.sub("_", name).strip() or "motiv"


def build_zip(items: list[dict], formats: list[str], film: dict | None = None) -> bytes:
    buf = io.BytesIO()
    used: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for it in items:
            base = safe_name(str(it.get("name", "motiv")))
            folder, k = base, 2
            while folder in used:
                folder, k = f"{base}_{k}", k + 1
            used.add(folder)
            for fmt in formats:
                if fmt == "films" and it.get("textil") is False:  # Filme nur für Shirt-Motive
                    continue
                body, _ = convert(it["svg"], fmt, float(it.get("width_cm", 28)), base, film)
                z.writestr(f"{folder}/{base}{SUFFIX[fmt]}", body)
            cut = it.get("cut_svg")
            if isinstance(cut, str) and cut.strip():  # nur Schnittlinie, für Schneideplotter
                z.writestr(f"{folder}/{base}_Schnittlinie.svg", cut.encode("utf-8"))
                z.writestr(f"{folder}/{base}_Schnittlinie.pdf", convert(cut, "pdf", float(it.get("width_cm", 28)), base)[0])
    return buf.getvalue()
