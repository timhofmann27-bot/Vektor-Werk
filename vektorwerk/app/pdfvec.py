"""Vektor-PDF mit echten Sonderfarben (Separation) für Druckereien.

cairosvg kennt keine Sonderfarben: Schnittlinie und Weißdruck kämen nur als RGB an. Druckerei-Software (RIP)
erkennt sie aber am Namen der Separation-Farbe, z. B. „CutContour“ oder „White“. Dieser kleine Schreiber
versteht genau das SVG, das Vektorwerk für Sticker/Aufnäher/Buttons erzeugt: Ebenen (<g>) mit <path d>,
Farbe als Fläche (evenodd), Schnittlinie als Kontur. Alles andere -> Unsupported (dann übernimmt cairosvg).
"""

from __future__ import annotations

import re
import zlib
import xml.etree.ElementTree as ET

SVG_NS = "{http://www.w3.org/2000/svg}"
PT_PER_MM = 72 / 25.4
_TOK = re.compile(r"[A-Za-z]|-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_MM = re.compile(r"^\s*([\d.]+)\s*mm\s*$")


class Unsupported(ValueError):
    pass


def parse_path(d: str) -> list[tuple[str, tuple[float, ...]]]:
    """SVG-Pfad -> absolute Segmente M/L/C/Z (H/V werden zu L)."""
    t = _TOK.findall(d)
    out: list[tuple[str, tuple[float, ...]]] = []
    i, cmd, x, y, sx, sy = 0, "M", 0.0, 0.0, 0.0, 0.0

    def num() -> float:
        nonlocal i
        v = float(t[i])
        i += 1
        return v

    try:
        while i < len(t):
            if t[i][0].isalpha():
                cmd = t[i]
                i += 1
            rel, c = cmd.islower(), cmd.upper()
            if c == "Z":
                out.append(("Z", ()))
                x, y = sx, sy
                if i < len(t) and not t[i][0].isalpha():
                    raise Unsupported("Zahl nach Z")
                continue
            if c == "M":
                nx, ny = num(), num()
                if rel:
                    nx, ny = nx + x, ny + y
                x, y, sx, sy = nx, ny, nx, ny
                out.append(("M", (x, y)))
                cmd = "l" if rel else "L"
            elif c == "L":
                nx, ny = num(), num()
                if rel:
                    nx, ny = nx + x, ny + y
                x, y = nx, ny
                out.append(("L", (x, y)))
            elif c == "H":
                nx = num()
                x = nx + x if rel else nx
                out.append(("L", (x, y)))
            elif c == "V":
                ny = num()
                y = ny + y if rel else ny
                out.append(("L", (x, y)))
            elif c == "C":
                v = [num() for _ in range(6)]
                if rel:
                    v = [v[k] + (x if k % 2 == 0 else y) for k in range(6)]
                x, y = v[4], v[5]
                out.append(("C", tuple(v)))
            else:
                raise Unsupported(f"Pfadbefehl {cmd}")
    except IndexError as e:
        raise Unsupported("Pfad unvollständig") from e
    return out


def _f(v: float, nd: int = 3) -> str:
    s = f"{v:.{nd}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _m(v: float) -> str:
    """Matrixwerte genauer: 0,283 statt 0,28346 wäre schon 0,2 mm Fehler auf 111 mm."""
    return _f(v, 6)


def _pdf_name(s: str) -> str:
    return "/" + "".join(c if (c.isascii() and c.isalnum()) or c in "-_.+" else "".join(f"#{b:02X}" for b in c.encode("utf-8"))
                         for c in (s or "Spot"))


def _rgb(hexc: str) -> tuple[float, float, float]:
    h = (hexc or "#000000").lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", h):
        raise Unsupported(f"Farbe {hexc}")
    return tuple(int(h[k:k + 2], 16) / 255 for k in (0, 2, 4))  # type: ignore[return-value]


def _ops(segs) -> str:
    out = []
    for op, v in segs:
        if op == "M":
            out.append(f"{_f(v[0])} {_f(v[1])} m")
        elif op == "L":
            out.append(f"{_f(v[0])} {_f(v[1])} l")
        elif op == "C":
            out.append(" ".join(_f(n) for n in v) + " c")
        else:
            out.append("h")
    return "\n".join(out)


def has_spot(svg: str) -> bool:
    """Produkt-SVG (Sticker & Co.): Sonderfarben oder Endformat (TrimBox) -> eigener Schreiber."""
    return 'data-role="cut"' in svg or 'data-role="white"' in svg or "data-trim=" in svg


class _Layer:
    __slots__ = ("role", "spot", "alt", "rgb", "rule", "paths", "sw")

    def __init__(self, role, spot, alt, rgb, rule, paths, sw):
        self.role, self.spot, self.alt, self.rgb, self.rule, self.paths, self.sw = role, spot, alt, rgb, rule, paths, sw


def _read(svg: str):
    """SVG -> (Wurzel, viewBox, Breite in pt, Maßstab, Ebenen in Druckreihenfolge).

    Reihenfolge: Farbflächen wie im SVG, danach Weißdruck, zuletzt die Schnittlinie. Weiß und Schnitt sind
    überdruckend; stünde Weiß zuerst, würden die nicht überdruckenden Farbflächen es im RIP aussparen
    (Knockout) und die Weiß-Separation bliebe unter dem Motiv leer.
    """
    root = ET.fromstring(svg.encode("utf-8"))
    vb = [float(v) for v in (root.get("viewBox") or "").replace(",", " ").split()]
    if len(vb) != 4 or vb[2] <= 0 or vb[3] <= 0:
        raise Unsupported("viewBox fehlt")
    m = _MM.match(root.get("width") or "")
    w_pt = float(m.group(1)) * PT_PER_MM if m else vb[2] * PT_PER_MM
    s = w_pt / vb[2]
    colors: list[_Layer] = []
    whites: list[_Layer] = []
    cuts: list[_Layer] = []
    for el in root:
        if not isinstance(el.tag, str):
            continue
        tag = el.tag.replace(SVG_NS, "")
        if tag in ("title", "desc", "metadata", "defs"):
            continue
        if tag != "g":
            raise Unsupported(f"Element {tag}")
        if el.get("transform") or el.get("opacity") or el.get("style"):
            raise Unsupported("Transformation/Stil")
        role = el.get("data-role") or ""
        paths = []
        for ch in el.iter():
            if ch is el:
                continue
            ct = ch.tag.replace(SVG_NS, "") if isinstance(ch.tag, str) else ""
            if ct != "path":
                raise Unsupported(f"Element {ct}")
            if ch.get("transform") or ch.get("style"):
                raise Unsupported("Transformation im Pfad")
            if ch.get("d"):
                paths.append(parse_path(ch.get("d")))
        if not paths:
            continue
        rule = "evenodd" if (el.get("fill-rule") or "evenodd") == "evenodd" else "nonzero"
        if role == "cut":
            cuts.append(_Layer("cut", el.get("data-spot") or "CutContour", (0, 1, 0, 0), None, rule, paths,
                               float(el.get("stroke-width") or 0.25 / s)))
        elif role == "white":
            # Ersatzfarbe nur zur Anzeige
            whites.append(_Layer("white", el.get("data-spot") or "White", (0.25, 0, 0, 0), None, rule, paths, 0))
        else:
            fill = el.get("fill") or el.get("data-color")
            if not fill or fill == "none":
                raise Unsupported("Ebene ohne Füllung")
            colors.append(_Layer(role, None, None, _rgb(fill), rule, paths, 0))
    return root, vb, w_pt, s, colors + whites + cuts


def svg_to_pdf(svg: str, title: str = "Vektorwerk") -> bytes:
    root, vb, w_pt, s, layers = _read(svg)
    h_pt = vb[3] * s

    spots: dict[str, tuple[str, tuple[float, ...]]] = {}  # Ressourcenname -> (Spot-Name, CMYK-Ersatzfarbe)
    body = [f"q {_m(s)} 0 0 {_m(-s)} {_m(-vb[0] * s)} {_m(h_pt + vb[1] * s)} cm"]
    for ly in layers:
        rule = "f*" if ly.rule == "evenodd" else "f"
        if ly.role == "cut":
            key = f"CS{len(spots)}"
            spots[key] = (ly.spot, ly.alt)
            body.append(f"q /GSop gs /{key} CS 1 SCN {_f(ly.sw)} w 1 j 1 J")
            body.extend(_ops(p) + "\nS" for p in ly.paths)
            body.append("Q")
        elif ly.role == "white":
            key = f"CS{len(spots)}"
            spots[key] = (ly.spot, ly.alt)
            body.append(f"q /GSop gs /{key} cs 1 scn")
            body.extend(_ops(p) + f"\n{rule}" for p in ly.paths)
            body.append("Q")
        else:
            r, g, b = ly.rgb
            body.append(f"{_f(r)} {_f(g)} {_f(b)} rg")
            body.extend(_ops(p) + f"\n{rule}" for p in ly.paths)
    body.append("Q")
    content = zlib.compress("\n".join(body).encode("ascii"), 6)

    # Endformat (TrimBox) aus data-trim in viewBox-Einheiten
    trim = None
    if root.get("data-trim"):
        tx, ty, tw, th = (float(v) for v in root.get("data-trim").replace(",", " ").split())
        trim = [(tx - vb[0]) * s, (vb[1] + vb[3] - ty - th) * s, (tx - vb[0] + tw) * s, (vb[1] + vb[3] - ty) * s]

    objs: list[bytes] = []

    def add(b: str | bytes) -> int:
        objs.append(b.encode("latin-1") if isinstance(b, str) else b)
        return len(objs)

    def box(b) -> str:
        return "[" + " ".join(_f(v) for v in b) + "]"

    media = [0, 0, w_pt, h_pt]
    cs_res = []
    for key, (name, alt) in spots.items():
        fn = add(f"<< /FunctionType 2 /Domain [0 1] /C0 [0 0 0 0] /C1 [{' '.join(_f(v) for v in alt)}] /N 1 >>")
        cs_res.append(f"/{key} [/Separation {_pdf_name(name)} /DeviceCMYK {fn} 0 R]")
    gs = add("<< /Type /ExtGState /OP true /op true /OPM 1 >>")
    stream = add(f"<< /Length {len(content)} /Filter /FlateDecode >>\nstream\n".encode("latin-1") + content + b"\nendstream")
    page = len(objs) + 1
    pages_id = page + 1
    add(f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox {box(media)} /BleedBox {box(media)} "
        f"/TrimBox {box(trim or media)} /Contents {stream} 0 R "
        f"/Resources << /ColorSpace << {' '.join(cs_res)} >> /ExtGState << /GSop {gs} 0 R >> >> >>")
    add(f"<< /Type /Pages /Kids [{page} 0 R] /Count 1 >>")
    safe_title = re.sub(r"[()\\\r\n]", "_", title)[:120].encode("latin-1", "replace").decode("latin-1")
    info = add(f"<< /Producer (Vektorwerk) /Title ({safe_title}) >>")
    catalog = add(f"<< /Type /Catalog /Pages {pages_id} 0 R >>")

    out = bytearray(b"%PDF-1.6\n%\xe2\xe3\xcf\xd3\n")
    offs = []
    for n, b in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{n} 0 obj\n".encode() + b + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offs).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _ps_str(s: str) -> str:
    t = (s or "Spot").encode("latin-1", "replace").decode("latin-1")
    return "(" + t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"


def _ps_ops(segs) -> str:
    out = []
    for op, v in segs:
        if op == "M":
            out.append(f"{_f(v[0])} {_f(v[1])} moveto")
        elif op == "L":
            out.append(f"{_f(v[0])} {_f(v[1])} lineto")
        elif op == "C":
            out.append(" ".join(_f(n) for n in v) + " curveto")
        else:
            out.append("closepath")
    return "\n".join(out)


def svg_to_eps(svg: str, title: str = "Vektorwerk") -> bytes:
    """Dasselbe wie svg_to_pdf, aber als EPS (PostScript Level 2) mit Separation-Farbräumen und Überdrucken."""
    root, vb, w_pt, s, layers = _read(svg)
    h_pt = vb[3] * s
    spots = []
    for ly in layers:
        if ly.spot and (ly.spot, ly.alt) not in spots:
            spots.append((ly.spot, ly.alt))
    safe_title = re.sub(r"[\r\n]", " ", title)[:120].encode("latin-1", "replace").decode("latin-1")
    head = ["%!PS-Adobe-3.0 EPSF-3.0",
            f"%%BoundingBox: 0 0 {int(-(-w_pt // 1))} {int(-(-h_pt // 1))}",
            f"%%HiResBoundingBox: 0 0 {_f(w_pt)} {_f(h_pt)}",
            "%%Creator: Vektorwerk", f"%%Title: {safe_title}", "%%LanguageLevel: 2"]
    if spots:
        head.append("%%DocumentCustomColors: " + " ".join(_ps_str(n) for n, _ in spots))
        head.extend(f"%%CMYKCustomColor: {' '.join(_f(v) for v in alt)} {_ps_str(n)}" for n, alt in spots)
    head.append("%%EndComments")
    body = ["save", f"[{_m(s)} 0 0 {_m(-s)} {_m(-vb[0] * s)} {_m(h_pt + vb[1] * s)}] concat"]
    for ly in layers:
        fill = "eofill" if ly.rule == "evenodd" else "fill"
        if ly.spot:
            c, m, y, k = ly.alt
            tint = f"{{ dup {_f(c)} mul exch dup {_f(m)} mul exch dup {_f(y)} mul exch {_f(k)} mul }}"
            body.append(f"gsave [/Separation {_ps_str(ly.spot)} cvn /DeviceCMYK {tint}] setcolorspace 1 setcolor true setoverprint")
            if ly.role == "cut":
                body.append(f"{_f(ly.sw)} setlinewidth 1 setlinejoin 1 setlinecap")
                body.extend(f"newpath\n{_ps_ops(p)}\nstroke" for p in ly.paths)
            else:
                body.extend(f"newpath\n{_ps_ops(p)}\n{fill}" for p in ly.paths)
            body.append("grestore")
        else:
            r, g, b = ly.rgb
            body.append(f"{_f(r)} {_f(g)} {_f(b)} setrgbcolor")
            body.extend(f"newpath\n{_ps_ops(p)}\n{fill}" for p in ly.paths)
    body += ["restore", "showpage", "%%EOF", ""]
    return "\n".join(head + [b for b in body if b]).encode("latin-1")
