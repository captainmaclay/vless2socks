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


# ── diagnostics + recovery of the native window (14.11.2026, "чёрный экран в цепочке") ──
# The mod starts the window with stdout / stderr = DEVNULL, so print() and pywebview's own logger never reached a
# file: logs/webui.log stayed empty. A dark window with a live title bar is what the form shows when the WebView2
# browser process is gone (reproduced: kill msedgewebview2 -> 98% of the client area = BG, forever, pywebview has
# no ProcessFailed handler). It is recreated below; a dead renderer is reloaded (else "This page is having a
# problem"). CalculateNativeWinOcclusion off: a WebView2 created in a hidden window (hidden=True) may never bring up
# its surface (WebView2Feedback #1077, #1094). V2S_WEBUI_DEVTOOLS=<port>: CDP on that port for a live look.
OCCLUSION_FEATURE = "CalculateNativeWinOcclusion"
MAX_RECREATE = 3
_log = None


def _logger():
    global _log
    if _log is None:
        import logging
        _log = logging.getLogger("webui")
        _log.setLevel(logging.INFO)
        try:
            d = (APP_DIR if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2]) / "logs"
            d.mkdir(exist_ok=True)
            h = logging.FileHandler(d / "webui.log", encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s %(process)d %(name)s %(levelname)s %(message)s"))
            for name in ("webui", "pywebview"):
                logging.getLogger(name).addHandler(h)
        except OSError:
            pass
    return _log


def browser_args(current: str) -> str:
    """WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS with the occlusion feature off; WebView2 merges it with pywebview's
    own --disable-features=ElasticOverscroll (checked on the browser command line)."""
    if OCCLUSION_FEATURE in current:
        return current
    if "--disable-features=" in current:
        return current.replace("--disable-features=", f"--disable-features={OCCLUSION_FEATURE},", 1)
    return (current + f" --disable-features={OCCLUSION_FEATURE}").strip()


_JS_DIAG = r"""(() => { if (window.__v2sDiag) return; window.__v2sDiag = 1;
  const q = [];
  const flush = () => { try { const api = window.pywebview && window.pywebview.api;
    if (api && api.log) while (q.length) api.log(q.shift()); } catch (e) {} };
  const send = m => { q.push(String(m).slice(0, 2000)); flush(); };
  addEventListener('pywebviewready', flush);
  addEventListener('error', e => send('js error: ' + (e.message || e) + ' @ ' + (e.filename || '') + ':' + (e.lineno || '')));
  addEventListener('unhandledrejection', e => send('js unhandled rejection: ' + ((e.reason && (e.reason.stack || e.reason.message)) || e.reason)));
  document.addEventListener('visibilitychange', () => send('visibility ' + document.visibilityState));
})();"""


class _JsLog:
    """js_api of the window: page errors -> webui.log (capped, an error loop must not fill the disk)."""
    left = 300

    def log(self, msg):
        if _JsLog.left > 0:
            _JsLog.left -= 1
            _logger().warning("page: %s", str(msg)[:2000])


def _on_process_failed(win, state, args) -> None:
    """GUI thread. BrowserProcessExited: the control is dead (dark form) - a new WebView2 in the same form;
    RenderProcessExited / Unresponsive: reload."""
    kind = str(getattr(args, "ProcessFailedKind", "?"))
    extra = {k: str(getattr(args, k, "")) for k in ("Reason", "ExitCode", "ProcessDescription")}
    _logger().warning("WebView2 process failed: %s %s", kind, extra)
    try:
        if kind == "BrowserProcessExited":
            if state["recreated"] >= MAX_RECREATE:
                _logger().error("WebView2 browser process exited %d times, not recreating", state["recreated"])
                return
            state["recreated"] += 1
            from System import Action
            win.native.BeginInvoke(Action(lambda: _recreate(win)))
        elif kind in ("RenderProcessExited", "RenderProcessUnresponsive"):
            win.native.webview.CoreWebView2.Reload()
    except Exception as e:
        _logger().error("WebView2 recovery failed: %r", e)


def _recreate(win) -> None:
    """GUI thread: drop the dead control, a new pywebview EdgeChrome in the same form (navigates to the window url;
    its NavigationCompleted fires `loaded`, which hooks it again)."""
    try:
        from webview.platforms import edgechromium, winforms
        form = win.native
        old = form.webview
        form.Controls.Remove(old)
        try:
            old.Dispose()
        except Exception:
            pass
        form.browser = edgechromium.EdgeChrome(form, win, winforms.cache_dir)
        form.webview = form.browser.webview
        _logger().warning("WebView2 recreated")
    except Exception as e:
        _logger().error("WebView2 recreate failed: %r", e)


def _hook(win, state) -> None:
    """GUI thread, after each `loaded`: ProcessFailed + the page diagnostics on a WebView2 not hooked yet."""
    wv = getattr(win.native, "webview", None)
    if wv is None or state.get("wv") is wv:
        return
    state["wv"] = wv
    core = wv.CoreWebView2
    core.ProcessFailed += lambda _s, a: _on_process_failed(win, state, a)
    core.AddScriptToExecuteOnDocumentCreatedAsync(_JS_DIAG)      # the next documents (reload, recreate)
    core.ExecuteScriptAsync(_JS_DIAG)                            # the current one


def _root_check(win) -> None:
    """3 s after a load an empty #root = the SPA did not mount (frontend), not the native surface."""
    time.sleep(3.0)
    try:
        n = win.evaluate_js("(document.getElementById('root') || {childElementCount: -1}).childElementCount")
        if n == 0 or n == -1:
            _logger().warning("page loaded but #root is empty (%s): the frontend did not mount", n)
    except Exception as e:
        _logger().warning("root check failed: %r", e)


def open_window(port: int, on_closed=None) -> None:
    os.environ["WEBVIEW2_DEFAULT_BACKGROUND_COLOR"] = "FF111318"   # before the WebView2 is created
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = browser_args(
        os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", ""))
    log = _logger()
    import webview
    devtools = os.environ.get("V2S_WEBUI_DEVTOOLS", "")
    if devtools.isdigit():
        webview.settings["REMOTE_DEBUGGING_PORT"] = int(devtools)
    win = webview.create_window(TITLE, f"http://{HOST}:{port}/", width=1300, height=820, hidden=True,
                                background_color=BG, js_api=_JsLog())
    state = {"shown": False, "recreated": 0, "wv": None}

    def on_loaded():
        if not state["shown"]:                 # once: show() also activates - a reload must not steal the focus
            state["shown"] = True
            win.show()
        try:
            from System import Action
            win.native.Invoke(Action(lambda: _hook(win, state)))
        except Exception as e:                 # not WinForms / WebView2 (other platforms): no native hooks
            log.info("native hooks unavailable: %r", e)
        threading.Thread(target=_root_check, args=(win,), name="root-check", daemon=True).start()

    win.events.loaded += on_loaded
    for name in ("shown", "minimized", "restored", "closed"):
        ev = getattr(win.events, name)
        ev += lambda *_a, _n=name: log.info("window %s", _n)
    log.info("window open: port %s, browser args %r", port, os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"])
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


def _focus_existing() -> bool:
    """Bring the running web window up (best effort; Windows may only flash it in the taskbar). False - no window,
    or it is hidden: still loading (it shows itself on `loaded`) or closing (WebView2 already disposed). A hidden
    form must not be restored from outside: it would show the bare dark form, no page in it."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        u32 = ctypes.windll.user32
        hwnd = u32.FindWindowW(None, TITLE)
        if hwnd and u32.IsWindowVisible(hwnd):
            u32.ShowWindow(hwnd, 9)              # SW_RESTORE
            u32.SetForegroundWindow(hwnd)
            return True
        _logger().info("single instance: the other window is %s", "hidden" if hwnd else "not found")
    except Exception:
        return True
    return False


def _wait_single_window(timeout: float = 8.0) -> bool:
    """The other window process is closing: its mutex goes with it (and its server port), then start normally."""
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(0.25)
        if _single_window():
            return True
    return False


def run(mode: str = "live", port: int = PORT, server_only: bool = False, keep_sandbox: bool = False) -> int:
    _ensure_streams()
    if not server_only and not _single_window():
        if _focus_existing() or not _wait_single_window():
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
