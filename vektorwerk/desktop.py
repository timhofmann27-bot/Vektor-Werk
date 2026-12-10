"""Start der PC-Pakete (AppImage für Linux, Vektorwerk.exe für Windows).

Startet den Server im Hintergrund, öffnet den Browser und beendet sich von selbst, wenn keine Vektorwerk-Seite
mehr offen ist (die Seite sendet alle 20 s einen Herzschlag an /api/ping).
Ein zweiter Start öffnet nur ein neues Browserfenster zur schon laufenden Instanz.

Optionen: --no-browser (kein Browser, kein automatisches Beenden – für Tests), --port N,
          --mcp (MCP-Server über stdio für Claude & Co.; unter Windows dafür Vektorwerk-MCP.exe nehmen)
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

DEFAULT_PORT = 8765
IDLE_EXIT = 120       # s ohne Herzschlag, nachdem die Seite einmal offen war
NEVER_OPENED = 600    # s, falls die Seite nie geöffnet wurde


def _data_dir() -> str:
    if sys.platform == "win32":
        return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Vektorwerk")
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "vektorwerk")


def _running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/info", timeout=1.5) as r:
            return json.load(r).get("platform") == "desktop"
    except Exception:
        return False


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _setup_cairo() -> None:
    """Windows: die mitgelieferten Cairo-DLLs (Ordner „cairo“ im Paket) für cairocffi auffindbar machen."""
    base = getattr(sys, "_MEIPASS", None)
    if sys.platform != "win32" or not base:
        return
    d = os.path.join(base, "cairo")
    if os.path.isdir(d):
        os.environ["CAIROCFFI_DLL_DIRECTORIES"] = d
        os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
        os.add_dll_directory(d)


def main() -> None:
    args = sys.argv[1:]
    exe = os.path.basename(sys.executable).lower() if getattr(sys, "frozen", False) else ""
    if "--mcp" in args or "mcp" in exe:
        # stdout gehört dem MCP-Protokoll: hier nichts ausgeben
        _setup_cairo()
        from app.mcp_server import main as mcp_main

        mcp_main()
        return
    no_browser = "--no-browser" in args
    port = DEFAULT_PORT
    if "--port" in args:
        port = int(args[args.index("--port") + 1])

    if _running(port):  # läuft schon: nur Browser öffnen
        if not no_browser:
            webbrowser.open(f"http://127.0.0.1:{port}/")
        return
    if not _port_free(port):
        port = _free_port()

    os.environ.setdefault("VEKTORWERK_PROJECTS", os.path.join(_data_dir(), "projekte"))
    os.environ["VEKTORWERK_PLATFORM"] = "desktop"
    _setup_cairo()

    import uvicorn

    from app.main import LAST_PING, app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", log_config=None))
    url = f"http://127.0.0.1:{port}/"

    def watch() -> None:
        while not server.started and not server.should_exit:
            time.sleep(0.2)
        if no_browser:
            print(f"Vektorwerk läuft auf {url}", flush=True)
            return
        webbrowser.open(url)
        start = time.time()
        while not server.should_exit:
            time.sleep(5)
            seen = LAST_PING["n"] > 0
            if (seen and time.time() - LAST_PING["t"] > IDLE_EXIT) or (not seen and time.time() - start > NEVER_OPENED):
                server.should_exit = True

    threading.Thread(target=watch, daemon=True).start()
    server.run()


if __name__ == "__main__":
    main()
