"""pywebview launcher of the chains web UI: uvicorn in a thread + a native window (no white flash).

    app_window.py [--mode live|sandbox] [--server-only] [--port N] [--keep-sandbox]

--mode live (default): the real settings.json + the chains mod runtime; sandbox: a copy + mocks (demo / tests).
--port N (default 8765). Single instance: when the port is held by OUR server (GET /api/state answers with meta) the
window opens against it (--server-only: exit 0); when something else holds it - a free port is picked.
Frozen (vless2socks.exe --webui): `import app_window; app_window.run()`.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Optional

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

HOST, PORT = "127.0.0.1", 8765
BG = "#111318"
TITLE = "Цепочки"


def _wait_port(port: int, timeout: float = 15.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection((HOST, port), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def port_taken(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((HOST, port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def ours(port: int, timeout: float = 2.0) -> Optional[dict]:
    """The meta of OUR server on `port` (GET /api/state), None - not ours / nothing there."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # HTTP_PROXY must not apply
        with opener.open(f"http://{HOST}:{port}/api/mod", timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
        if isinstance(d, dict) and "up" in d and "mode" in d:
            return d
    except Exception:
        pass
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://{HOST}:{port}/api/state", timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
        meta = d.get("meta") if isinstance(d, dict) else None
        return meta if isinstance(meta, dict) else None
    except Exception:
        return None


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind((HOST, 0))
    port = s.getsockname()[1]
    s.close()
    return port


def pick_port(port: int) -> tuple[int, bool]:
    """(port, already_running): our server on `port` -> (port, True); taken by something else -> a free one."""
    if not port_taken(port):
        return port, False
    if ours(port) is not None:
        return port, True
    for p in range(port + 1, port + 20):
        if not port_taken(p):
            return p, False
    return free_port(), False


def open_window(port: int, on_closed=None) -> None:
    os.environ["WEBVIEW2_DEFAULT_BACKGROUND_COLOR"] = "FF111318"   # before the WebView2 is created
    import webview
    win = webview.create_window(TITLE, f"http://{HOST}:{port}/", width=1300, height=820, hidden=True,
                                background_color=BG)
    win.events.loaded += lambda: win.show()
    webview.start()
    if on_closed:
        on_closed()


def _ensure_streams() -> None:
    """pythonw (the Tk button's dev launch) has sys.stdout / sys.stderr = None: uvicorn's log config calls
    .isatty() on them and the process dies silently. Point them at <project>/logs/webui.log (devnull on failure)."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        logs = Path(__file__).resolve().parents[2] / "logs"
        logs.mkdir(exist_ok=True)
        stream = open(logs / "webui.log", "a", encoding="utf-8", buffering=1)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


MUTEX_NAME = "Local\\vless2socks-webui-chains"
_mutex = None            # held for the life of the window process


def _single_window() -> bool:
    """True - this process is the only web window of the tab. Two starts at the same moment (14.11.2026: the
    mod's own start + its SHOW) both saw a free port, the loser opened its window against the winner's server and
    was left without one when the winner closed. A named mutex settles it before any port is touched."""
    global _mutex
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.CreateMutexW.restype = ctypes.c_void_p
        h = k32.CreateMutexW(None, False, MUTEX_NAME)
        if not h:
            return True
        if k32.GetLastError() == 183:          # ERROR_ALREADY_EXISTS: another window process holds it
            k32.CloseHandle(ctypes.c_void_p(h))
            return False
        _mutex = h
        return True
    except Exception:
        return True


def _focus_existing() -> None:
    """Bring the running web window up (best effort; Windows may only flash it in the taskbar)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        u32 = ctypes.windll.user32
        hwnd = u32.FindWindowW(None, TITLE)
        if hwnd:
            u32.ShowWindow(hwnd, 9)              # SW_RESTORE
            u32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def run(mode: str = "live", port: int = PORT, server_only: bool = False, keep_sandbox: bool = False) -> int:
    _ensure_streams()
    if not server_only and not _single_window():
        _focus_existing()
        return 0
    port, running = pick_port(int(port))
    if running:
        if server_only:
            print(f"already running on {HOST}:{port}")
            return 0
        open_window(port)
        return 0
    import server
    import uvicorn
    server.configure(mode, keep=keep_sandbox)
    if server_only:
        print(f"chains web UI ({mode}) on http://{HOST}:{port}/")
        uvicorn.run(server.app, host=HOST, port=port, log_level="warning")
        return 0
    srv = uvicorn.Server(uvicorn.Config(server.app, host=HOST, port=port, log_level="warning"))
    threading.Thread(target=srv.run, name="uvicorn", daemon=True).start()
    end = time.time() + 15.0
    while not srv.started and time.time() < end:     # OUR server, not "something answers on the port"
        if not any(t.name == "uvicorn" and t.is_alive() for t in threading.enumerate()):
            break                                    # bind failed: the thread is gone
        time.sleep(0.05)
    if not srv.started:
        print(f"server did not start on {HOST}:{port}", file=sys.stderr)
        return 1
    open_window(port)
    srv.should_exit = True
    return 0


def parse(argv: list[str]) -> dict:
    import argparse
    ap = argparse.ArgumentParser(prog="app_window.py")
    ap.add_argument("--mode", choices=("live", "sandbox"), default="live")
    ap.add_argument("--server-only", action="store_true")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--keep-sandbox", action="store_true")
    a, _unknown = ap.parse_known_args(argv)
    return {"mode": a.mode, "port": a.port, "server_only": a.server_only, "keep_sandbox": a.keep_sandbox}


def main(argv: list[str]) -> int:
    return run(**parse(argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
