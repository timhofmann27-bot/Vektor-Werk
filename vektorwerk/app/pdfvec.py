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


def _f(v: float) -> str:
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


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


def svg_to_pdf(svg: str, title: str = "Vektorwerk") -> bytes:
    root = ET.fromstring(svg.encode("utf-8"))
    vb = [float(v) for v in (root.get("viewBox") or "").replace(",", " ").split()]
    if len(vb) != 4 or vb[2] <= 0 or vb[3] <= 0:
        raise Unsupported("viewBox fehlt")
    m = _MM.match(root.get("width") or "")
    w_pt = float(m.group(1)) * PT_PER_MM if m else vb[2] * PT_PER_MM
    s = w_pt / vb[2]
    h_pt = vb[3] * s

    spots: dict[str, tuple[str, tuple[float, ...]]] = {}  # Ressourcenname -> (Spot-Name, CMYK-Ersatzfarbe)
    body = [f"q {_f(s)} 0 0 {_f(-s)} {_f(-vb[0] * s)} {_f(h_pt + vb[1] * s)} cm"]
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
        rule = "f*" if (el.get("fill-rule") or "evenodd") == "evenodd" else "f"
        if role == "cut":
            key = f"CS{len(spots)}"
            spots[key] = (el.get("data-spot") or "CutContour", (0, 1, 0, 0))
            sw = float(el.get("stroke-width") or 0.25 / s)
            body.append(f"q /GSop gs /{key} CS 1 SCN {_f(sw)} w 1 j 1 J")
            body.extend(_ops(p) + "\nS" for p in paths)
            body.append("Q")
        elif role == "white":
            key = f"CS{len(spots)}"
            spots[key] = (el.get("data-spot") or "White", (0.25, 0, 0, 0))  # Ersatzfarbe nur zur Anzeige
            body.append(f"q /GSop gs /{key} cs 1 scn")
            body.extend(_ops(p) + f"\n{rule}" for p in paths)
            body.append("Q")
        else:
            fill = el.get("fill") or el.get("data-color")
            if not fill or fill == "none":
                raise Unsupported("Ebene ohne Füllung")
            r, g, b = _rgb(fill)
            body.append(f"{_f(r)} {_f(g)} {_f(b)} rg")
            body.extend(_ops(p) + f"\n{rule}" for p in paths)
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
