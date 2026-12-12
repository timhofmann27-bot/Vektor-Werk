"""Kundendateien in ein Pixelbild verwandeln: PDF (auch Illustrator .ai mit PDF-Inhalt), SVG und HEIC.

Die Vektorisierung arbeitet auf Pixeln. Die Oberfläche schickt PDF und HEIC hierher (/api/rasterize),
SVG rendert sie selbst; der MCP-Server nutzt ensure_raster() für alle drei.
"""

from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageOps

MAX_SIDE = 6000      # Pixel, längste Seite
MIN_SIDE = 2000      # kleine Logos auf großen Seiten werden mindestens so groß gerendert
HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}


class RasterError(ValueError):
    """Datei lässt sich nicht als Bild öffnen (Meldung für den Nutzer)."""


def sniff(data: bytes) -> str | None:
    """'pdf', 'svg', 'heic', 'eps' oder None (normales Bild)."""
    head = data[:4096]
    if head.startswith(b"%PDF") or b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith(b"%!PS") or head.startswith(b"\xc5\xd0\xd3\xc6"):
        return "eps"
    if len(data) > 12 and data[4:8] == b"ftyp" and data[8:12] in HEIC_BRANDS:
        return "heic"
    txt = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if txt.startswith((b"<?xml", b"<svg", b"<!--", b"<!doctype svg")) and b"<svg" in txt:
        return "svg"
    return None


def target_px(width_cm: float) -> int:
    """Längste Seite: 300 dpi der Druckbreite, mindestens MIN_SIDE, höchstens 5000."""
    return int(max(MIN_SIDE, min(5000, width_cm / 2.54 * 300)))


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def pdf_to_png(data: bytes, width_cm: float = 28.0) -> bytes:
    """Erste Seite, auf den Inhalt zugeschnitten, transparent; längste Seite ≈ 300 dpi der Druckbreite."""
    import pypdfium2 as pdfium

    try:
        doc = pdfium.PdfDocument(data)
    except Exception as e:
        raise RasterError("PDF lässt sich nicht öffnen (beschädigt oder mit Passwort geschützt).") from e
    try:
        if len(doc) < 1:
            raise RasterError("Das PDF hat keine Seite.")
        page = doc[0]
        pw, ph = page.get_size()
        # 1. grob rendern, um den Inhalt zu finden (alles, was nicht durchsichtig ist)
        k0 = min(2.0, 1500 / max(pw, ph))
        a = np.asarray(page.render(scale=k0, fill_color=(255, 255, 255, 0), may_draw_forms=True)
                       .to_pil().convert("RGBA"))[:, :, 3]
        ys, xs = np.nonzero(a > 8)
        if not len(xs):
            raise RasterError("Die erste PDF-Seite ist leer.")
        pad = 2
        x0, x1 = max(0, xs.min() - pad) / k0, min(a.shape[1], xs.max() + 1 + pad) / k0
        y0, y1 = max(0, ys.min() - pad) / k0, min(a.shape[0], ys.max() + 1 + pad) / k0
        # 2. nur den Inhalt in voller Auflösung (crop = Abstand links, unten, rechts, oben in PDF-Punkten)
        side = max(x1 - x0, y1 - y0)
        k = min(target_px(width_cm), MAX_SIDE) / side
        img = page.render(scale=k, fill_color=(255, 255, 255, 0), may_draw_forms=True,
                          crop=(x0, ph - y1, pw - x1, y0)).to_pil().convert("RGBA")
        return _png(img)
    finally:
        doc.close()


def heic_to_png(data: bytes) -> bytes:
    import pillow_heif

    pillow_heif.register_heif_opener()
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
        img.load()
    except Exception as e:
        raise RasterError("HEIC-Foto lässt sich nicht öffnen.") from e
    if max(img.size) > MAX_SIDE:
        img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    return _png(img if img.mode in ("RGB", "RGBA") else img.convert("RGBA"))


def svg_to_png(data: bytes, width_cm: float = 28.0) -> bytes:
    """SVG mit cairosvg rendern, längste Seite ≈ 300 dpi der Druckbreite.

    unsafe=False (Standard): cairosvg lädt nur eingebettete data:-Bilder, keine Dateien oder Adressen."""
    import cairosvg

    try:
        probe = Image.open(io.BytesIO(cairosvg.svg2png(bytestring=data, unsafe=False, output_width=400)))
    except Exception as e:
        raise RasterError("SVG lässt sich nicht lesen.") from e
    w, h = probe.size
    t = target_px(width_cm)
    kw = {"output_width": t} if w >= h else {"output_height": t}
    return cairosvg.svg2png(bytestring=data, unsafe=False, **kw)


def to_png(data: bytes, width_cm: float = 28.0) -> tuple[bytes, str]:
    """Kundendatei → (PNG, erkannter Typ). RasterError mit verständlicher Meldung."""
    kind = sniff(data)
    if kind == "pdf":
        return pdf_to_png(data, width_cm), kind
    if kind == "heic":
        return heic_to_png(data), kind
    if kind == "svg":
        return svg_to_png(data, width_cm), kind
    if kind == "eps":
        raise RasterError("EPS und alte Illustrator-Dateien gehen nicht – bitte als PDF, SVG oder PNG speichern.")
    raise RasterError("Kein PDF, SVG oder HEIC.")


def ensure_raster(data: bytes, width_cm: float = 28.0) -> bytes:
    """Für den MCP-Server: normale Bilder unverändert, PDF/SVG/HEIC als PNG."""
    return data if sniff(data) is None else to_png(data, width_cm)[0]
