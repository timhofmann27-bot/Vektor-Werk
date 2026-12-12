"""app/product.py muss dasselbe liefern wie compose()/formatInfo() in der Oberfläche.

Die Vergleichswerte in fixtures/ui_compose.json stammen aus der Oberfläche (tests/ui_compose_fixture.js).
"""

import json
import re
from pathlib import Path

import pytest

from app import product as P
from app.export import convert

HERE = Path(__file__).parent
FIX = json.loads((HERE / "fixtures" / "ui_compose.json").read_text())
INDEX = (HERE.parent / "app" / "static" / "index.html").read_text()


def _js_profiles() -> list[dict]:
    src = re.search(r"const PRINT_PROFILES = \[(.*?)\n\];", INDEX, re.S).group(1)
    src = re.sub(r"note: '[^']*'", "", src)
    src = re.sub(r"(\w+):", r'"\1":', src).replace("'", '"')
    src = re.sub(r",\s*([}\]])", r"\1", re.sub(r",\s*,", ",", src))
    return json.loads("[" + src.strip().rstrip(",") + "]")


def test_profile_wie_oberflaeche():
    assert _js_profiles() == P.PRINT_PROFILES


@pytest.mark.parametrize("case", FIX["cases"], ids=lambda c: f"{c['product']['type']}-{c['product'].get('shape')}-{c['product'].get('profile')}")
def test_compose_wie_oberflaeche(case):
    p = case["product"]
    c = P.compose(FIX["svg"], p, FIX["width_cm"])
    # Kontur: Chrome und Cairo glätten Kanten minimal anders (≈ 1 Rasterpunkt der Kontur)
    tol = 0.3 if p.get("shape") == "contour" and p["type"] != "button" else 0.02
    for got, want in zip(c.end_mm + c.data_mm + c.motif_mm, case["endMm"] + case["dataMm"] + case["motifMm"]):
        assert got == pytest.approx(want, abs=tol)
    assert c.cut_name == case["cutName"]
    assert c.white_name == case["whiteName"]
    assert c.has_cut == case["hasCut"]
    info = P.format_info(c, p)
    ui = [w for w in case["warns"] if "Druck-Check" not in w and "CMYK" not in w]
    assert info["warns"] == ui
    assert [r[0] for r in info["rows"]] == [r[0] for r in case["rows"]]


@pytest.mark.parametrize("case", FIX["shapes"], ids=lambda c: c["name"])
def test_konturschnitt_pruefung_wie_oberflaeche(case):
    """Zwei getrennte Kreise zerfallen in 2 Teile; die Hantel hat ohne Abstand einen 1,2-mm-Steg (Engstelle)."""
    p = case["product"]
    c = P.compose(case["svg"], p)
    assert (c.cut_loops, c.narrow) == (case["cutParts"], case["narrow"])
    ui = [w for w in case["warns"] if "Druck-Check" not in w and "CMYK" not in w]
    assert P.format_info(c, p)["warns"] == ui


def test_konturschnitt_erwartung():
    got = {c["name"]: (c["cutParts"], c["narrow"]) for c in FIX["shapes"]}
    assert got == {"zwei": (2, 0), "hantel": (1, 1), "hantel3": (1, 0)}


def _case(type_, **kw):
    return next(c for c in FIX["cases"] if c["product"]["type"] == type_ and all(c["product"].get(k) == v for k, v in kw.items()))


def test_wmd_pdf():
    k = P.compose(FIX["svg"], _case("sticker", profile="wmd", shape="contour", lock="w")["product"])
    pdf = convert(k.svg, "pdf", k.width_cm, "t")[0]
    assert b"/Separation /cutkontur" in pdf
    r = P.compose(FIX["svg"], _case("sticker", profile="wmd", shape="rect")["product"])
    pdf = convert(r.svg, "pdf", r.width_cm, "t")[0]
    assert b"/Separation" not in pdf
    mb = [float(v) for v in re.search(rb"/MediaBox \[([^\]]+)\]", pdf).group(1).split()]
    assert (mb[2] - mb[0]) / 72 * 25.4 == pytest.approx(111, abs=0.05)


def test_weissdruck_klarfolie():
    p = dict(_case("sticker", profile="roland")["product"])
    c = P.compose(FIX["svg"], p)
    assert c.white_name == "RDG_WHITE"
    pdf = convert(c.svg, "pdf", c.width_cm, "t")[0]
    assert b"/Separation /RDG_WHITE" in pdf and b"/Separation /CutContour" in pdf


def test_zahlen_wie_js():
    # Math.round rundet .5 nach oben, auch bei negativen Zahlen (-12,5 -> -12)
    assert P.n2(2.0) == "2" and P.n2(-0.001) == "0" and P.n2(-0.125) == "-0.12" and P.n2(0.125) == "0.13"
    assert P.fmt(105) == "105" and P.fmt(85.04) == "85" and P.fmt(1234.56) == "1.234,6"
    assert P.cmyk_check("#00FF00")["ok"] is False and P.cmyk_check("#C8102E")["ok"] is True
