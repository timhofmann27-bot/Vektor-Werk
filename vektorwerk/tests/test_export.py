"""Tests für Export und Druckdateien (Server und PC-Paket)."""

from __future__ import annotations

import io
import json
import re
import zipfile
import zlib
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import pdfvec
from app.engine import Options, vectorize
from app.export import convert, png_dpi
from app.main import app

# Produkt-SVG wie es die Oberfläche für einen Sticker auf Klarfolie mit Weißdruck erzeugt:
# 111 × 111 mm Datenformat, 105 × 105 mm Endformat, Weiß vor den Farben, Schnittlinie zuletzt.
STICKER = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" width="111.00mm" height="111.00mm" viewBox="0 0 111 111" data-trim="3 3 105 105">
<g id="White" inkscape:groupmode="layer" inkscape:label="RDG_WHITE" data-color="#FFFFFF" data-role="white" data-spot="RDG_WHITE" fill="#FFFFFF" fill-rule="evenodd"><path d="M20 20H90V90H20Z"/></g>
<g id="farbe-1" data-color="#E63946" data-role="color" fill="#E63946" fill-rule="evenodd"><path d="M20 20H90V90H20Z"/></g>
<g id="CutContour" inkscape:groupmode="layer" inkscape:label="{cut}" data-color="#FF00FF" data-role="cut" data-spot="{cut}" fill="none" stroke="#FF00FF" stroke-width="0.1"><path d="M3 3H108V108H3Z"/></g>
</svg>"""


def sticker(cut: str = "CutContour") -> str:
    return STICKER.replace("{cut}", cut)


def content(pdf: bytes) -> str:
    m = re.search(rb"stream\n(.*?)\nendstream", pdf, re.S)
    assert m
    return zlib.decompress(m.group(1)).decode("ascii")


def boxes(pdf: bytes) -> dict[str, list[float]]:
    return {k: [float(v) * 25.4 / 72 for v in re.search(rf"/{k} \[([^\]]+)\]".encode(), pdf).group(1).split()]
            for k in ("MediaBox", "TrimBox")}


def test_spot_names_and_boxes():
    pdf = pdfvec.svg_to_pdf(sticker("cutkontur"))
    assert re.findall(rb"/Separation /(\w+)", pdf) == [b"RDG_WHITE", b"cutkontur"]
    b = boxes(pdf)
    assert [round(v, 2) for v in b["MediaBox"]] == [0, 0, 111, 111]
    assert [round(v, 2) for v in b["TrimBox"]] == [3, 3, 108, 108]


def test_white_after_colors():
    """Weiß muss nach den (nicht überdruckenden) Farbflächen kommen, sonst spart der RIP es aus."""
    c = content(pdfvec.svg_to_pdf(sticker()))
    assert c.index(" rg") < c.index(" cs 1 scn") < c.index(" CS 1 SCN")


def test_matrix_precision():
    """0,283 statt 0,28346 machte das Druckbild 0,2 mm zu klein."""
    c = content(pdfvec.svg_to_pdf(sticker()))
    assert c.startswith("q 2.834646 0 0 -2.834646")


def test_eps_has_separations():
    eps = pdfvec.svg_to_eps(sticker("cutkontur"))
    assert eps.startswith(b"%!PS-Adobe-3.0 EPSF-3.0")
    assert b"%%CMYKCustomColor: 0 1 0 0 (cutkontur)" in eps
    assert b"[/Separation (RDG_WHITE) cvn /DeviceCMYK" in eps
    assert eps.index(b"setrgbcolor") < eps.index(b"(RDG_WHITE) cvn /DeviceCMYK")
    body, mime = convert(sticker(), "eps", 11.1)
    assert mime == "application/postscript" and b"/Separation" in body


def test_png_dpi():
    body, _ = convert(sticker(), "png", 11.1)
    assert png_dpi(body) == 300
    with Image.open(io.BytesIO(body)) as im:
        assert im.size == (1311, 1311)


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_png_dpi_capped_for_huge_print():
    body, _ = convert(sticker(), "png", 150.0)  # 150 cm wären 17717 px -> auf 12000 begrenzt
    with Image.open(io.BytesIO(body)) as im:
        assert max(im.size) == 12000
    assert png_dpi(body) == round(12000 / (150 / 2.54))


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def test_export_large_svg(client):
    """Starlette begrenzt Textfelder auf 1 MB – große Motive brachen mit 400 ab."""
    big = sticker().replace("</svg>", "<!--" + "x" * 2_000_000 + "--></svg>")
    r = client.post("/api/export", data={"svg": big, "fmt": "pdf", "name": "gross", "width_cm": "11.1"})
    assert r.status_code == 200, r.text
    assert r.content.startswith(b"%PDF")


def test_export_unicode_name(client):
    r = client.post("/api/export", data={"svg": sticker(), "fmt": "pdf", "name": "Yıldız Döner", "width_cm": "11.1"})
    assert r.status_code == 200, r.text
    cd = r.headers["content-disposition"]
    assert 'filename="Yildiz Doner.pdf"' in cd and "filename*=UTF-8''Y%C4%B1ld%C4%B1z%20D%C3%B6ner.pdf" in cd


def test_export_png_header(client):
    r = client.post("/api/export", data={"svg": sticker(), "fmt": "png", "name": "a", "width_cm": "11.1"})
    assert r.status_code == 200 and r.headers["x-vektorwerk-dpi"] == "300"


def test_zip_films_only_textile(client):
    items = [{"name": "Shirt", "svg": sticker(), "width_cm": 11.1, "textil": True},
             {"name": "Sticker", "svg": sticker(), "width_cm": 11.1, "textil": False}]
    r = client.post("/api/zip", data={"items": json.dumps(items), "formats": json.dumps(["pdf", "films"])})
    assert r.status_code == 200, r.text
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "Shirt/Shirt_Filme.pdf" in names and "Sticker/Sticker_Filme.pdf" not in names


def test_zip_limit(client):
    items = [{"name": f"m{i}", "svg": sticker(), "width_cm": 11.1} for i in range(51)]
    r = client.post("/api/zip", data={"items": json.dumps(items), "formats": json.dumps(["svg"])})
    assert r.status_code == 413


def _png_with_margin() -> bytes:
    """Rotes Quadrat 100 px mittig in 400 px weißem Bild."""
    a = np.full((400, 400, 3), 255, np.uint8)
    a[150:250, 150:250] = (220, 30, 40)
    buf = io.BytesIO()
    Image.fromarray(a).save(buf, "PNG")
    return buf.getvalue()


def test_print_width_is_motif_width():
    """Die Druckbreite gilt für das Motiv, nicht für das ganze Bild samt Rand."""
    r = vectorize(_png_with_margin(), Options(preset="siebdruck", width_cm=10.0, background="outside"))
    assert 0.2 < r.motif_frac < 0.3
    svg_w = float(re.search(r'width="([\d.]+)cm"', r.svg).group(1))
    assert abs(svg_w * r.motif_frac - 10.0) < 0.05


def test_project_meta_order(client):
    doc = {"name": "Test", "files": [], "order": {"kunde": " Bäckerei Müller ", "auftrag": "A-4711", "menge": "50"}}
    meta = client.put("/api/projects/auftrag-test", content=json.dumps(doc)).json()
    assert meta["kunde"] == "Bäckerei Müller" and meta["auftrag"] == "A-4711" and "menge" not in meta
    listed = next(p for p in client.get("/api/projects").json() if p["id"] == "auftrag-test")
    assert listed["kunde"] == "Bäckerei Müller"
    assert "kunde" not in client.put("/api/projects/ohne-auftrag", content=json.dumps({"name": "X", "files": [], "order": "kaputt"})).json()


def _films_svg():
    return json.loads((Path(__file__).parent / "fixtures" / "ui_compose.json").read_text())["svg"]


def test_films_paper_mirror_bar():
    from pypdf import PdfReader
    from app.export import films_pdf
    pdf = films_pdf(_films_svg(), "t", 10, "a4", True, True)
    r = PdfReader(io.BytesIO(pdf))
    assert {(round(float(p.mediabox.width)), round(float(p.mediabox.height))) for p in r.pages} == {(595, 842)}
    t = r.pages[1].extract_text()
    assert "gespiegelt" in t and "A4" in t and "Kontrollmaß" in t
    # 25 cm passt nicht auf A4, aber auf A3; ohne Papierwahl wie bisher (Seite = Motiv + Rand)
    assert len(PdfReader(io.BytesIO(films_pdf(_films_svg(), "t", 25, "a3"))).pages) == len(r.pages)
    auto = PdfReader(io.BytesIO(films_pdf(_films_svg(), "t", 20, None, False, False))).pages[1]
    assert round(float(auto.mediabox.width) / 72 * 25.4) == 250


def test_films_too_big_is_422(client):
    r = client.post("/api/export", data={"svg": _films_svg(), "fmt": "films", "name": "t", "width_cm": "25",
                                         "film": json.dumps({"paper": "a4"})})
    assert r.status_code == 422 and "passt mit Passkreuzen nicht auf A4" in r.json()["detail"]
    r = client.post("/api/export", data={"svg": _films_svg(), "fmt": "films", "name": "t", "width_cm": "25", "film": "{kaputt"})
    assert r.status_code == 400


def test_rasterize_pdf_cropped_to_content():
    import cairosvg
    from app.rasterize import to_png
    # A4-Seite mit kleinem Rechteck 40 × 20 mm → zugeschnitten, längste Seite ≥ 2000 px, Seitenverhältnis 2:1
    a4 = ('<svg xmlns="http://www.w3.org/2000/svg" width="210mm" height="297mm" viewBox="0 0 210 297">'
          '<rect x="30" y="200" width="40" height="20" fill="#C8102E"/></svg>')
    png, kind = to_png(cairosvg.svg2pdf(bytestring=a4.encode()), 10)
    im = Image.open(io.BytesIO(png))
    assert kind == "pdf" and im.mode == "RGBA" and max(im.size) >= 2000
    assert im.size[0] / im.size[1] == pytest.approx(2, rel=0.05)  # plus schmaler Rand um den Inhalt


def test_rasterize_heic_svg_and_errors(client):
    from app.rasterize import RasterError, to_png
    heic = (Path(__file__).parents[2] / "packaging" / "smoke.heic").read_bytes()
    png, kind = to_png(heic)
    assert kind == "heic" and Image.open(io.BytesIO(png)).size == (64, 64)
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 5"><rect width="10" height="5"/>' \
          b'<image href="file:///etc/passwd" width="1" height="1"/></svg>'
    png, kind = to_png(svg, 10)
    assert kind == "svg" and Image.open(io.BytesIO(png)).size == (2000, 1000)
    with pytest.raises(RasterError, match="EPS"):
        to_png(b"%!PS-Adobe-3.0 EPSF-3.0\n")
    r = client.post("/api/rasterize", files={"file": ("x.png", b"\x89PNG\r\n\x1a\nxxxx", "image/png")})
    assert r.status_code == 415
    r = client.post("/api/rasterize", files={"file": ("x.heic", heic, "image/heic")})
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"


def _dxf_polys(data: bytes) -> list[tuple[str, list[tuple[float, float]]]]:
    t = data.decode("ascii").split("\r\n")
    out, i = [], 0
    while i < len(t) - 1:
        if t[i] == "0" and t[i + 1] == "POLYLINE":
            layer, pts = t[i + 3], []
            i += 2
            while not (t[i] == "0" and t[i + 1] == "SEQEND"):
                if t[i] == "0" and t[i + 1] == "VERTEX":
                    pts.append((float(t[i + 5]), float(t[i + 7])))
                i += 2
            out.append((layer, pts))
        i += 2
    return out


def test_plotter_zip_layers_frame_marks(client):
    svg = _films_svg()
    r = client.post("/api/export", data={"svg": svg, "fmt": "plotter", "name": "logo", "width_cm": "20",
                                         "plot": json.dumps({"mirror": True})})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = z.namelist()
    assert "LIESMICH.txt" in names and len([n for n in names if n.endswith(".dxf")]) == 4
    assert len([n for n in names if n.endswith(".svg")]) == 4
    frames, marks = set(), set()
    for n in names:
        if n.endswith(".dxf"):
            polys = _dxf_polys(z.read(n))
            assert {p[0] for p in polys} == {"Schnitt", "Passermarken", "Entgitterrahmen"}
            frames.add(tuple(next(p[1] for p in polys if p[0] == "Entgitterrahmen")))
            marks.add(tuple(tuple(p[1]) for p in polys if p[0] == "Passermarken"))
    assert len(frames) == 1 and len(marks) == 1  # in allen Farben an derselben Stelle
    assert "Flock ab etwa 1,5 mm" in z.read("LIESMICH.txt").decode()
    r = client.post("/api/export", data={"svg": svg, "fmt": "plotter", "name": "logo", "width_cm": "20",
                                         "plot": json.dumps({"frame": False, "marks": False})})
    polys = _dxf_polys(zipfile.ZipFile(io.BytesIO(r.content)).read(names[1] if names[1].endswith(".dxf") else names[0]))
    assert {p[0] for p in polys} == {"Schnitt"}


def test_cut_dxf_matches_end_format():
    from app import product as P
    from app.export import svg_to_dxf
    fix = json.loads((Path(__file__).parent / "fixtures" / "ui_compose.json").read_text())
    case = fix["cases"][0]["product"]
    c = P.compose(fix["svg"], case)
    polys = _dxf_polys(svg_to_dxf(c.cut_svg, c.width_cm))
    assert {p[0] for p in polys} == {c.cut_name}
    xs = [x for _, pts in polys for x, _ in pts]
    ys = [y for _, pts in polys for _, y in pts]
    assert max(xs) - min(xs) == pytest.approx(c.end_mm[0], abs=0.2)
    assert max(ys) - min(ys) == pytest.approx(c.end_mm[1], abs=0.2)
