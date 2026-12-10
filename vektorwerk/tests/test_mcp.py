"""MCP-Server: Werkzeuge über den In-Memory-Client, HTTP-Zugang mit Token, Download-Links, URL-Prüfung."""

import asyncio
import base64
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import unquote

import pytest
from mcp import Client
from starlette.applications import Starlette
from starlette.testclient import TestClient

from app import mcp_server as M

LOGO = Path(__file__).resolve().parents[2] / "docs" / "logo.png"
TOKEN = "t" * 32


@pytest.fixture
def remote(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "FILES_DIR", tmp_path / "mcp")
    monkeypatch.setattr(M.MODE, "remote", True)
    monkeypatch.setattr(M.MODE, "public_url", "https://example.test")
    yield tmp_path / "mcp"


def _call(name: str, args: dict) -> tuple[bool, dict | str]:
    async def run():
        async with Client(M.build_server()) as c:
            r = await c.call_tool(name, args)
            if r.is_error:
                return True, r.content[0].text
            return False, r.structured_content or json.loads(r.content[0].text)
    return asyncio.run(run())


def test_sticker_wmd_lokal(tmp_path):
    err, d = _call("sticker", {"bild": str(LOGO), "form": "rect", "breite_mm": 105, "hoehe_mm": 105,
                               "druckerei": "wmd", "ausgabe_ordner": str(tmp_path)})
    assert not err, d
    assert d["endformat_mm"] == [105.0, 105.0] and d["datenformat_mm"] == [111.0, 111.0]
    assert d["schnittlinie"] is None
    pdf = Path(next(f["pfad"] for f in d["dateien"] if f["datei"].endswith("mm.pdf"))).read_bytes()
    assert pdf.startswith(b"%PDF") and b"/Separation" not in pdf

    err, d = _call("sticker", {"bild": str(LOGO), "breite_mm": 80, "ausgabe_ordner": str(tmp_path), "kunde": "Test"})
    assert not err, d
    assert d["schnittlinie"] == "cutkontur" and d["endformat_mm"][0] == pytest.approx(80, abs=0.1)
    names = [f["datei"] for f in d["dateien"]]
    assert any(n.endswith("_Freigabe.pdf") for n in names) and any(n.endswith("_Schnittlinie.svg") for n in names)
    pdf = Path(next(f["pfad"] for f in d["dateien"] if f["datei"].endswith("mm.pdf"))).read_bytes()
    assert b"/Separation /cutkontur" in pdf


def test_fehler_verstaendlich(tmp_path):
    err, msg = _call("sticker", {"bild": str(tmp_path / "gibtsnicht.png")})
    assert err and "Datei nicht gefunden" in msg
    err, msg = _call("sticker", {"bild": str(LOGO), "druckerei": "xyz"})
    assert err and "Unbekannte Druckerei" in msg


def test_server_links(remote):
    b64 = base64.b64encode(LOGO.read_bytes()).decode()
    err, d = _call("button", {"bild_base64": b64, "dateiname": "Yıldız Döner.png", "durchmesser_mm": 38})
    assert not err, d
    link = d["dateien"][0]["link"]
    assert link.startswith("https://example.test/mcp-dateien/")
    tok, name = link.split("/")[-2:]
    p = M.served_file(tok, unquote(name))
    assert p is not None and p.read_bytes().startswith(b"%PDF")
    assert M.served_file(tok, "../../etc/passwd") is None and M.served_file("kurz", unquote(name)) is None
    # nach 24 Stunden ungültig und beim nächsten Aufruf gelöscht
    old = time.time() - M.FILES_TTL - 60
    os.utime(p.parent, (old, old))
    assert M.served_file(tok, unquote(name)) is None
    M.cleanup_files()
    assert not p.parent.exists()
    # lokale Pfade gibt es auf dem Server nicht
    err, msg = _call("sticker", {"bild": str(LOGO)})
    assert err and "bild_base64" in msg


@pytest.mark.parametrize("url", ["http://example.com/a.png", "https://127.0.0.1/a.png", "https://localhost/a.png",
                                 "https://[::1]/a.png", "https://10.0.0.1/a.png", "https://169.254.169.254/latest",
                                 "file:///etc/passwd", "https://user:pw@example.com/a.png"])
def test_url_nur_oeffentlich(url):
    with pytest.raises(M.Fehler):
        M.fetch_url(url)


def test_http_nur_mit_token(remote):
    app_, srv = M.http_app(TOKEN, "https://example.test")

    @asynccontextmanager
    async def lifespan(_):
        async with srv.session_manager.run():
            yield
    st = Starlette(lifespan=lifespan)
    st.mount("/", app_)
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
    hdr = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    with TestClient(st) as c:
        assert c.post("/mcp", json=init, headers=hdr).status_code == 401
        assert c.post("/mcp", json=init, headers={**hdr, "Authorization": "Bearer falsch"}).status_code == 401
        r = c.post("/mcp", json=init, headers={**hdr, "Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 200, r.text
        assert r.json()["result"]["serverInfo"]["name"] == "vektorwerk"
