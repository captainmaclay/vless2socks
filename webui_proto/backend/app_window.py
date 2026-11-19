"""pywebview launcher of the chains web UI: uvicorn in a thread + a native window (no white flash).

    app_window.py [--mode live|sandbox] [--server-only] [--port N] [--keep-sandbox] [--app chains|main|profiles]
                  [--route <route>]

--mode live (default): the real settings.json + the chains mod runtime; sandbox: a copy + mocks (demo / tests).
--port N (default 8765). Single instance: when the port is held by OUR server (GET /api/state answers with meta) the
window opens against it (--server-only: exit 0); when something else holds it - a free port is picked.
--app: chains - the chains window ("/"); main - the main window shell ("/main#/..."); profiles (15.11.2026, "меню
профилей в отдельном окне") - the Пульт профилей alone, a compact window on "/profiles" (APP_SIZES). Each app has its
own title + single-instance mutex (a second start of the same app brings its window up); all share ONE server: the
second window attaches to ours on the port (pick_port / ours), else starts it (server.app = the chains API + every
/api/main/* router, the profiles page uses /api/main/mods/profiles/*). 16.11.2026: an attached window watches that
server and takes it over (own server, page reloaded) when the window process that owned it goes (server_watch).
16.11.2026 "крестик сворачивает в трей": the X of every window (main / profiles / chains) HIDES it - the process and
the server it owns keep running (the Пульт профилей window, SSE and the mods' pushes do not lose the server). A
second start (tray "Показать окно", a mod's SHOW, --route) brings the hidden window back through the named event
"Local\\vless2socks-webui-<app>-show"; the host's "Выход" (gui._exit -> host_web.launch.quit_webui) sets
"...-<app>-quit" and the window process really exits. Windows shutdown / logoff closes it as before.
Frozen (vless2socks.exe --webui): `import app_window; app_window.run()`.

--route (--app main, 15.11.2026 "the new UI opens by default"): the section to show, the hash route without "#/"
("mods/profiles", "mods/apps/discord", "mods/chains/chain-8", "overview"). The main window already open (its mutex
is held): POST /api/main/navigate {route} to the running server (every open shell goes there, SSE "navigate"), the
window is brought up, this process exits. Otherwise the new window starts on /main#/<route>.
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
TITLE = "vless2socks — Цепочки"
#: --app: window title, start path. chains (16.11.2026, "поп-аут в отдельном окне цепочек"): the Цепочки view alone -
#: the ⧉ button of #/mods/chains (POST /api/window/chains -> host_web.launch.open_chains_webui) and the chains mod
#: open it; "?view=chains&popout=1" - frontend main.tsx renders only the chains page (App) there.
APPS = {"chains": ("vless2socks — Цепочки", "/?view=chains&popout=1"),
        "main": ("vless2socks", "/main#/overview"),
        "profiles": ("Пульт профилей - vless2socks", "/profiles")}
#: the apps whose window size / position is remembered (GEOMETRY_FILE, saved when the window hides / closes)
GEOMETRY_APPS = ("chains",)
#: --app -> (width, height, min_width, min_height) of the window; not listed - DEFAULT_SIZE
APP_SIZES = {"profiles": (600, 940, 420, 520)}
DEFAULT_SIZE = (1300, 820, 200, 100)      # min = the pywebview default
START_PATH = "/"
SIZE = DEFAULT_SIZE
APP = "chains"


def window_size(app: str) -> tuple:
    """(width, height, min_width, min_height) of the window of `app`."""
    return APP_SIZES.get(app, DEFAULT_SIZE)


# ── remembered size / position (GEOMETRY_APPS; pure helpers + a JSON file next to logs/) ──
def geometry_file() -> Path:
    base = APP_DIR if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2]
    return base / "runtime" / "webui_windows.json"


def clean_geometry(raw, min_w: int = 200, min_h: int = 100) -> Optional[dict]:
    """{"x", "y", "width", "height"} (ints, size >= min, |coords| < 30000) or None."""
    try:
        g = {k: int(raw[k]) for k in ("x", "y", "width", "height")}
    except (KeyError, TypeError, ValueError):
        return None
    if g["width"] < min_w or g["height"] < min_h or g["width"] > 20000 or g["height"] > 20000:
        return None
    if abs(g["x"]) >= 30000 or abs(g["y"]) >= 30000:
        return None
    return g


def load_geometry(app: str, path: Optional[Path] = None, visible=None) -> Optional[dict]:
    """The saved geometry of `app` (GEOMETRY_APPS only) when it is still on a monitor (`visible(g)`), else None."""
    if app not in GEOMETRY_APPS or os.environ.get(INSTANCE_ENV) or os.environ.get(OFFSCREEN_ENV):
        return None
    try:
        data = json.loads((path or geometry_file()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    g = clean_geometry(data.get(app) if isinstance(data, dict) else None)
    if g is None:
        return None
    return g if (visible or _on_monitor)(g) else None


def save_geometry(app: str, geom, path: Optional[Path] = None) -> bool:
    """Remember the window geometry of `app` (GEOMETRY_APPS; not for test windows). True - written."""
    g = clean_geometry(geom)
    if app not in GEOMETRY_APPS or g is None or os.environ.get(INSTANCE_ENV) or os.environ.get(OFFSCREEN_ENV):
        return False
    path = path or geometry_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        data = {}
    if data.get(app) == g:
        return True
    data[app] = g
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return True
    except OSError:
        return False


def _on_monitor(g: dict) -> bool:
    """The title bar strip of the window lies on some monitor (MonitorFromRect, MONITOR_DEFAULTTONULL)."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT(g["x"] + 40, g["y"], g["x"] + max(41, g["width"] - 40), g["y"] + 30)
        u32 = ctypes.windll.user32
        u32.MonitorFromRect.restype = ctypes.c_void_p
        return bool(u32.MonitorFromRect(ctypes.byref(r), 0))
    except Exception:                                   # noqa: BLE001
        return True


def _form_geometry(win) -> Optional[dict]:
    """GUI thread: the normal-state bounds of the form (RestoreBounds when minimized / maximized)."""
    try:
        from webview.platforms.winforms import WinForms
        f = win.native
        b = f.Bounds if f.WindowState == WinForms.FormWindowState.Normal else f.RestoreBounds
        return {"x": b.X, "y": b.Y, "width": b.Width, "height": b.Height}
    except Exception:                                   # noqa: BLE001
        return None


# ── --route (pure helpers: tests/test_webui_route.py) ──
#: tabs of the shell (frontend/src/main/store.ts TabKey; main_ui/app.py SHELL_TABS)
ROUTE_TABS = ("overview", "proxies", "mods", "settings", "backup", "wsl", "localization", "update")


def normalize_route(route: Optional[str]) -> str:
    """"#/mods/apps/" | "/main#/mods/apps" | "mods/apps" -> "mods/apps" (segments decoded); "" - no route / bad tab."""
    from urllib.parse import unquote
    r = str(route or "").strip()
    if "#" in r:
        r = r.split("#", 1)[1]
    parts = [unquote(p).strip() for p in r.split("/") if p.strip()]
    if not parts or parts[0] not in ROUTE_TABS:
        return ""
    return "/".join(parts)


def start_path(app: str, route: str = "") -> str:
    """The page the new window opens: APPS[app] start path, or /main#/<route> (each segment URL-encoded, as
    store.ts go() writes the hash)."""
    from urllib.parse import quote
    r = normalize_route(route) if app == "main" else ""
    if not r:
        return APPS[app][1]
    return "/main#/" + "/".join(quote(p, safe="") for p in r.split("/"))


def second_start_action(app: str, route: str, server_only: bool) -> str:
    """What a start does when the window of `app` is already open (its mutex held): "navigate" - pass the route to
    the running server, then bring the window up; "focus" - only bring it up (no route / not main);
    "serve" - --server-only does not care about windows."""
    if server_only:
        return "serve"
    return "navigate" if app == "main" and normalize_route(route) else "focus"


def _post_json(url: str, body: dict, timeout: float = 2.0) -> Optional[dict]:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # HTTP_PROXY must not apply
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json"})
        with opener.open(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def find_server(port: int, span: int = 20) -> Optional[int]:
    """The port of OUR running server: `port` or the next ones pick_port() would have moved to."""
    for p in range(port, port + span):
        if port_taken(p) and ours(p) is not None:
            return p
    return None


def forward_route(port: int, route: str, wait: float = 6.0, post=None, sleep=time.sleep,
                  clock=time.monotonic) -> int:
    """POST /api/main/navigate {route} to our server on `port`; -> the number of shells that got it (-1 - the
    server did not answer). 0 shells: the window may still be loading (it shows itself on `loaded` and only then
    opens its SSE stream) - retried for `wait` s."""
    post = post or _post_json
    url = f"http://{HOST}:{port}/api/main/navigate"
    end = clock() + wait
    while True:
        d = post(url, {"route": normalize_route(route)})
        n = int(d.get("shells") or 0) if d else -1
        if n > 0 or d is None or clock() >= end:
            return n
        sleep(0.3)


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
    try:
        state["hwnd"] = int(win.native.Handle.ToInt64())     # GUI thread: the blank-surface check captures it
    except Exception:                                        # noqa: BLE001
        pass
    if state.get("tray") and not win.native.Visible:   # recreated while hidden to tray: keep it idle (CPU)
        web_visible(wv, False)
    core = wv.CoreWebView2
    core.ProcessFailed += lambda _s, a: _on_process_failed(win, state, a)
    core.AddScriptToExecuteOnDocumentCreatedAsync(_JS_DIAG)      # the next documents (reload, recreate)
    core.ExecuteScriptAsync(_JS_DIAG)                            # the current one


# ── 16.11.2026 "иногда при открытии пульт профилей черный экран": the window must not depend on another process ──
# Every app_window process after the first one ATTACHED to the server living in the FIRST window process (pick_port
# / ours): the owner closed or killed (the host restarts windows) -> the attached window kept its last picture, any
# reload got "can't reach this page", a window that started while the owner was going away showed the error page,
# a second window started at the same moment lost the bind race and never opened. Now: an attached window watches
# the port and TAKES OVER (its own server on the same port, a free one when a stranger holds it) and reloads; a lost
# bind race attaches; the window is shown when the page has content (not on a bare `loaded`: a dark window until
# React, the lazy chunk and the first API answer); the page is checked after the load (error page / empty #root ->
# reload; text in the DOM but a blank native surface -> the WebView2 is nudged, then recreated); single instance
# finds OUR form, not the Tk console's hidden root that has the same title ("Пульт профилей - vless2socks").
# 16.11.2026 11:58 "снова пустые окна при старте": main + Пульт профилей restored from minimized showed only the dark
# background for good - server fine (200 in ms), page loaded ("page ok" at load, DOM with text, visibility visible),
# renderer idle: a stale compositor surface; a 1 px resize of the form painted it again. Now surface_watch checks
# every shown window (and right after restore / show from tray) and repairs a blank one: resize -> nudge -> reload ->
# recreate, with a backoff, for every episode; page reloads are not given up after 3 (reload_delay backoff).
_RUN: dict = {"mode": "live", "keep": False, "server": None, "configured": False}
AUTO_RELOADS = 3              # page reloads per window without a good page in between (an error loop must stop)
BLANK_RATIO = 0.99995         # share of the client area in the native background colour = nothing painted at all
BLANK_TEXT = 20               # ... while the DOM has at least this much visible text ("Загрузка..." is not a page)
SHOW_WAIT = 2.5               # s after `loaded` the hidden window waits for the page content before it is shown
WATCH_INTERVAL = 5.0          # 19.11.2026 (CPU): was 2 s. s between the liveness checks of the server an attached window uses
RELOAD_BACKOFF_MAX = 60.0     # s: the longest pause between reloads once AUTO_RELOADS quick ones did not help
SURFACE_INTERVAL = 20.0       # s between the blank-surface checks of a shown window (surface_watch); 19.11.2026 (CPU):
                              # was 3 s - a full-window capture + pixel count; restore / show kick it at once anyway
SURFACE_AFTER_SHOW = 1.0      # s after restore / show from tray the surface is checked (not the next interval)


def reload_delay(n: int) -> float:
    """Pause before the n-th (1-based) reload in a row without a good page: the first AUTO_RELOADS at once, then
    5, 10, 20, 40, 60, 60... s - a server that is not there yet (host restart, takeover) is waited for, not given
    up on (the window must never stay on an error page / empty page for good)."""
    if n <= AUTO_RELOADS:
        return 0.0
    return min(RELOAD_BACKOFF_MAX, 5.0 * 2 ** (n - AUTO_RELOADS - 1))


def blank_action(step: int, recreated: int) -> str:
    """The recovery of a blank surface (the DOM has text, the window shows only the background colour), step 0, 1..
    of one episode: "resize" - the WebView2 bounds changed by 1 px and back (Chromium allocates a new surface: this
    is what brought the 16.11.2026 11:58 blank Пульт профилей back), "nudge" - controller hidden + shown, then
    resize, "reload" - the page navigated again, "recreate" - a new WebView2 (at most MAX_RECREATE per window);
    after that only "resize" (cheap, invisible) on the backoff of blank_delay."""
    if step <= 0:
        return "resize"
    if step == 1:
        return "nudge"
    if step == 2:
        return "reload"
    if step == 3 and recreated < MAX_RECREATE:
        return "recreate"
    return "resize"


def blank_delay(step: int) -> float:
    """Seconds to look again after recovery step `step` (0-based) did not help: quick for resize / nudge, the
    reload and recreate get time to load, then 10, 20, 30 s."""
    return (1.0, 1.5, 5.0, 6.0)[step] if 0 <= step < 4 else min(30.0, 10.0 * (step - 3))


def port_alive(port: int, timeout: float = 0.6) -> bool:
    """Something accepts connections on `port` (the cheap liveness check of the watchdog: no HTTP, no server load)."""
    try:
        with socket.create_connection((HOST, port), timeout=timeout):
            return True
    except OSError:
        return False


def _start_server(port: int):
    """Our uvicorn on `port` in a daemon thread; None - it did not start (the bind lost to another process)."""
    import server
    import uvicorn
    if not _RUN["configured"]:
        server.configure(_RUN["mode"], keep=_RUN["keep"])
        _RUN["configured"] = True
    srv = uvicorn.Server(uvicorn.Config(server.app, host=HOST, port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, name="uvicorn", daemon=True)
    t.start()
    end = time.time() + 15.0
    while not srv.started and time.time() < end:     # OUR server, not "something answers on the port"
        if not t.is_alive():
            break                                    # bind failed: the thread is gone
        time.sleep(0.05)
    if not srv.started:
        return None
    _RUN["server"] = srv
    return srv


def takeover(port: int, start=None, taken=None, is_ours=None, alive=None) -> tuple:
    """The server the window used is gone: (port, own) of the server to use now. The port is free -> our own server
    on it (own=True); another window won the race for it -> its server (own=False); a stranger holds the port -> our
    own server on the next free one. (None, False) - nothing to use yet (the next check retries)."""
    start = start or _start_server
    taken = taken or port_taken
    is_ours = is_ours or ours
    alive = alive or port_alive
    if not taken(port):
        if start(port) is not None:
            return port, True
        if alive(port) and is_ours(port) is not None:
            return port, False
        return None, False
    if is_ours(port) is not None:
        return port, False
    for p in range(port + 1, port + 20):
        if not taken(p):
            return (p, True) if start(p) is not None else (None, False)
    return None, False


def server_watch(port: int, stop, on_switch, interval: float = WATCH_INTERVAL, misses_needed: int = 2,
                 alive=None, take=None) -> None:
    """An attached window: every `interval` s - is the server on `port` alive? `misses_needed` misses in a row ->
    take over (takeover) and on_switch(new_port, own). Ends on `stop` (threading.Event) or once the window owns the
    server it uses."""
    alive = alive or port_alive
    take = take or takeover
    misses = 0
    while not stop.wait(interval):
        if alive(port):
            misses = 0
            continue
        misses += 1
        if misses < misses_needed:
            continue
        new, own = take(port)
        if new is None:
            continue
        misses = 0
        port = new
        try:
            on_switch(new, own)
        except Exception as e:                       # noqa: BLE001 - the watchdog must survive a closing window
            _logger().warning("server switch: reload failed: %r", e)
        if own:
            return


def page_url(href: Optional[str], port: int, start: str) -> str:
    """The page to (re)load on `port`: the current one (path, query and hash route kept) when it is our page, else
    the start page (the error page "chrome-error://chromewebdata/", nothing loaded yet)."""
    from urllib.parse import urlsplit, urlunsplit
    try:
        u = urlsplit(str(href or ""))
        if u.scheme == "http" and u.hostname == HOST:
            return urlunsplit(("http", f"{HOST}:{port}", u.path or "/", u.query, u.fragment))
    except ValueError:
        pass
    return f"http://{HOST}:{port}{start}"


def page_ready(root, text_len) -> bool:
    """The page shows something: #root mounted with visible text, or the browser's own page (no #root: -1)."""
    try:
        return int(root) == -1 or (int(root) > 0 and int(text_len) > 0)
    except (TypeError, ValueError):
        return False


def page_verdict(url, root, text_len, ratio) -> str:
    """After a load: "error" - the browser's error page (the server was not there); "empty" - #root did not mount;
    "blank" - the DOM has text but the native surface shows only the background colour (nothing painted);
    "loading" - mounted, no text yet (a lazy chunk / the first API answer); "ok"; "unknown" - the page did not
    answer (closing / busy: nothing to do)."""
    if isinstance(url, str) and url.startswith("chrome-error:"):
        return "error"
    if root is None:
        return "unknown"
    try:
        root, text_len = int(root), int(text_len or 0)
    except (TypeError, ValueError):
        return "unknown"
    if root <= 0:
        return "empty"
    if text_len <= 0:
        return "loading"
    if text_len >= BLANK_TEXT and ratio is not None and ratio >= BLANK_RATIO:
        return "blank"
    return "ok"


def bg_ratio(raw: bytes, bg: str = BG) -> Optional[float]:
    """Share of the BGRA pixels of a capture whose colour is `bg` ("#rrggbb", alpha ignored); None - no capture."""
    n = len(raw) // 4
    if n <= 0:
        return None
    import array
    a = array.array("I")
    a.frombytes(bytes(raw[: n * 4]))
    if sys.byteorder != "little":
        a.byteswap()
    h = bg.lstrip("#")
    want = int(h[4:6], 16) | (int(h[2:4], 16) << 8) | (int(h[0:2], 16) << 16)
    return (a.count(want) + a.count(want | 0xFF000000)) / n      # alpha 0 or 255 in a GDI capture


CAPTURE_MARGIN = 4      # px cut off each edge: pywebview extends the 1 px DWM frame into the client area


def crop(raw: bytes, w: int, h: int, m: int) -> bytes:
    """The BGRA capture `w` x `h` without an `m` px border (b"" when nothing is left)."""
    if w <= 2 * m or h <= 2 * m:
        return b""
    return b"".join(raw[(y * w + m) * 4:(y * w + w - m) * 4] for y in range(m, h - m))


def _client_capture(hwnd: int) -> Optional[bytes]:
    """The client area of the form as BGRA bytes (PrintWindow PW_CLIENTONLY | PW_RENDERFULLCONTENT: the WebView2
    surface as DWM composes it, also under other windows) without its edges (crop); None - minimized, hidden or
    no capture."""
    if sys.platform != "win32" or not hwnd:
        return None
    import ctypes
    import ctypes.wintypes as W
    u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
    h_wnd = ctypes.c_void_p(hwnd)
    if u32.IsIconic(h_wnd) or not u32.IsWindowVisible(h_wnd):
        return None
    r = W.RECT()
    u32.GetClientRect(h_wnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        return None

    class BIH(ctypes.Structure):
        _fields_ = [("biSize", W.DWORD), ("biWidth", W.LONG), ("biHeight", W.LONG), ("biPlanes", W.WORD),
                    ("biBitCount", W.WORD), ("biCompression", W.DWORD), ("biSizeImage", W.DWORD),
                    ("biXPelsPerMeter", W.LONG), ("biYPelsPerMeter", W.LONG), ("biClrUsed", W.DWORD),
                    ("biClrImportant", W.DWORD)]
    u32.GetDC.restype = ctypes.c_void_p
    g32.CreateCompatibleDC.restype = ctypes.c_void_p
    g32.CreateCompatibleBitmap.restype = ctypes.c_void_p
    hdc = u32.GetDC(h_wnd)
    mdc = g32.CreateCompatibleDC(ctypes.c_void_p(hdc))
    bmp = g32.CreateCompatibleBitmap(ctypes.c_void_p(hdc), w, h)
    try:
        g32.SelectObject(ctypes.c_void_p(mdc), ctypes.c_void_p(bmp))
        if not u32.PrintWindow(h_wnd, ctypes.c_void_p(mdc), 3):
            return None
        bi = BIH(ctypes.sizeof(BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        if not g32.GetDIBits(ctypes.c_void_p(mdc), ctypes.c_void_p(bmp), 0, h, buf, ctypes.byref(bi), 0):
            return None
        return crop(buf.raw, w, h, CAPTURE_MARGIN)
    finally:
        g32.DeleteObject(ctypes.c_void_p(bmp))
        g32.DeleteDC(ctypes.c_void_p(mdc))
        u32.ReleaseDC(h_wnd, ctypes.c_void_p(hdc))


_PAGE_JS = ("JSON.stringify({u: location.href, r: (document.getElementById('root') || {childElementCount: -1})"
            ".childElementCount, t: ((document.body && document.body.innerText) || '').trim().length})")


def _page_state(win) -> tuple:
    """(url, #root children | -1 no #root, visible text length); (None, None, 0) - the page did not answer."""
    try:
        d = json.loads(win.evaluate_js(_PAGE_JS) or "{}")
        return d.get("u"), d.get("r"), d.get("t") or 0
    except Exception:                                # noqa: BLE001 - closing / not loaded
        return None, None, 0


def _nudge(win) -> None:
    """GUI thread: the WebView2 control hidden and shown again (its controller IsVisible false -> true): Chromium
    brings its surface up again."""
    wv = win.native.webview
    wv.Visible = False
    wv.Visible = True


def _navigate(win, url: str) -> None:
    """Load `url` even when it is the page already shown: pywebview's load_url sets WebView2.Source, and the same
    Source is a no-op - no navigation, and pywebview's `loaded` stays cleared (evaluate_js then fails for good;
    seen in the sandbox: the takeover reload of /profiles did nothing). CoreWebView2.Navigate always navigates."""
    try:
        from System import Action
        win.native.Invoke(Action(lambda: win.native.webview.CoreWebView2.Navigate(url)))
    except Exception:                                # noqa: BLE001 - not WinForms / WebView2: the pywebview way
        win.load_url(url)


def _reload(win, state, why: str) -> bool:
    """Worker thread: navigate the page again; after AUTO_RELOADS quick tries with a growing pause (reload_delay) -
    never given up (a page that never came must not leave the window empty for good). False - skipped: the window
    closes or another load came while waiting (it has its own check)."""
    state["reloads"] += 1
    n, gen = state["reloads"], state.get("gen")
    d = reload_delay(n)
    if d:
        _logger().warning("page %s: reload %d in %.0f s (the server / page is not there yet)", why, n, d)
        end = time.time() + d
        while time.time() < end:
            if state.get("quit") or state.get("closed") or state.get("gen") != gen:
                return False
            time.sleep(0.25)
    if state.get("quit") or state.get("closed"):
        return False
    url = page_url(state.get("href"), state["port"], START_PATH)
    _logger().warning("page %s: reload %d -> %s", why, n, url)
    _navigate(win, url)
    return True


def _resize_kick(win) -> None:
    """Worker thread: the WebView2 control 1 px lower and back (Dock Fill off / on): the controller bounds change,
    Chromium allocates a new compositor surface and the renderer paints into it. A stale surface after restore
    from minimized / tray stays blank otherwise (the page is visible and idle - no new frame comes by itself)."""
    from System import Action

    def shrink():
        from webview.platforms.winforms import WinForms
        wv = win.native.webview
        wv.Dock = getattr(WinForms.DockStyle, "None")
        wv.Height = max(1, wv.Height - 1)

    def fill():
        from webview.platforms.winforms import WinForms
        win.native.webview.Dock = WinForms.DockStyle.Fill

    try:
        win.native.Invoke(Action(shrink))
        time.sleep(0.3)
    finally:
        win.native.Invoke(Action(fill))


def _blank_step(win, state, step: int) -> str:
    """Worker thread: recovery step `step` of a blank surface (blank_action); returns the action done."""
    from System import Action
    act = blank_action(step, state["recreated"])
    log = _logger()
    if act == "resize":
        _resize_kick(win)
        log.warning("blank window: WebView2 resized by 1 px and back (step %d)", step + 1)
    elif act == "nudge":
        win.native.Invoke(Action(lambda: _nudge(win)))
        _resize_kick(win)
        log.warning("blank window: WebView2 hidden + shown and resized (step %d)", step + 1)
    elif act == "reload":
        url = page_url(state.get("href"), state["port"], START_PATH)
        log.warning("blank window: page reloaded (step %d) -> %s", step + 1, url)
        _navigate(win, url)
    else:
        state["recreated"] += 1
        log.warning("blank window: recreating the WebView2 (step %d)", step + 1)
        win.native.BeginInvoke(Action(lambda: _recreate(win)))
    return act


def surface_watch(state, stop, capture, page, fix, log=None, interval: float = SURFACE_INTERVAL) -> None:
    """Thread of every window: while it is shown, every `interval` s (and SURFACE_AFTER_SHOW s after a restore /
    show from tray: state["kick"] is set) - is the client area all background while the DOM has text (blank)? Then
    fix(step) with a growing pause (blank_delay) until the window paints again. 16.11.2026 11:58: the main window
    and the Пульт профилей were restored from minimized blank for good - the page was loaded, visible and idle, the
    load-time check had passed long before; a 1 px resize brought the picture back.
    capture() -> background ratio | None (minimized / hidden); page() -> (url, #root, text); fix(step) -> action."""
    log = log or _logger()
    kick = state.setdefault("kick", threading.Event())
    step, wait = 0, interval
    while not stop.is_set():
        if kick.wait(wait):
            kick.clear()
            if stop.wait(SURFACE_AFTER_SHOW):
                return
        if stop.is_set() or state.get("quit"):
            return
        wait = interval
        if not state.get("ok_logged"):              # still loading: the load check (_check_page) owns it
            continue
        try:
            ratio = capture()
        except Exception as e:                       # noqa: BLE001 - diagnostics must never take the window down
            log.info("surface check: capture failed: %r", e)
            continue
        if ratio is None or ratio < BLANK_RATIO:
            if step:
                log.info("blank window: painted again after %d recovery step(s)", step)
                step = 0
            continue
        url, root, text = page()
        if page_verdict(url, root, text, ratio) != "blank":
            continue                                 # error / empty pages: the load check reloads them
        if step == 0:
            log.warning("page has content (#root %s, text %s) but the window is blank (background %.5f)",
                        root, text, ratio)
        try:
            fix(step)
        except Exception as e:                       # noqa: BLE001
            log.error("blank window recovery failed: %r", e)
        wait = blank_delay(step)
        step += 1


def _check_page(win, state, gen=None) -> None:
    """3 s after a load (thread): did the page mount and paint? Error page / empty #root -> reload (the watchdog may
    have switched the server); text in the DOM but a blank surface -> nudge, then recreate the WebView2."""
    time.sleep(3.0)
    if gen is not None and gen != state.get("gen"):
        return                                       # a newer load has its own check
    url, root, text = _page_state(win)
    if url and str(url).startswith("http"):
        state["href"] = url
    ratio = None
    try:
        ratio = bg_ratio(_client_capture(state.get("hwnd") or 0) or b"")
    except Exception as e:                           # noqa: BLE001 - diagnostics must never take the window down
        _logger().info("capture failed: %r", e)
    v = page_verdict(url, root, text, ratio)
    log = _logger()
    if v == "ok":
        if not state.get("ok_logged"):
            state["ok_logged"] = True
            log.info("page ok: %s, #root %s, text %s, background %s", url, root, text,
                     "?" if ratio is None else f"{ratio:.3f}")
        state["reloads"] = state["nudges"] = 0
        return
    if v == "unknown":
        log.info("page check: no answer from the page (%s)", url)
        return
    if v == "loading":
        state["waits"] = state.get("waits", 0) + 1
        if state["waits"] <= 3:                      # look again; a page that never gets text is reloaded
            threading.Thread(target=_check_page, args=(win, state, gen), name="page-check", daemon=True).start()
            return
        state["waits"] = 0
        log.warning("page mounted but shows no text for 12 s (%s)", url)
        _reload(win, state, "without text")
        return
    state["waits"] = 0
    if v in ("error", "empty"):
        log.warning("page loaded but %s (%s, #root %s)", "it is the error page" if v == "error"
                    else "#root is empty: the frontend did not mount", url, root)
        _reload(win, state, v)
        return
    # the DOM has text, the surface is blank: the page itself is fine - the surface watch recovers it (resize,
    # nudge, reload, recreate with a backoff) from now on, also on every later restore / show from tray
    state["ok_logged"] = True
    state["reloads"] = 0
    log.warning("page loaded (%s, #root %s, text %s) but the window is blank (background %.5f): surface recovery",
                url, root, text, ratio)
    state.setdefault("kick", threading.Event()).set()


def _show_when_ready(win, state) -> None:
    """Thread after the first `loaded`: the hidden form is shown once the page has content (or after SHOW_WAIT s),
    not on the bare `loaded` - before React mounted, the lazy chunk and the first API answer came (a dark window)."""
    end = time.time() + SHOW_WAIT
    while time.time() < end:
        _u, root, text = _page_state(win)
        if page_ready(root, text):
            break
        time.sleep(0.1)
    win.show()


def open_window(port: int, on_closed=None) -> None:
    os.environ["WEBVIEW2_DEFAULT_BACKGROUND_COLOR"] = "FF111318"   # before the WebView2 is created
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = browser_args(
        os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", ""))
    log = _logger()
    import webview
    devtools = os.environ.get("V2S_WEBUI_DEVTOOLS", "")
    if devtools.isdigit():
        webview.settings["REMOTE_DEBUGGING_PORT"] = int(devtools)
    w, h, min_w, min_h = SIZE
    pos = {"x": -12000, "y": -12000, "focus": False} if os.environ.get(OFFSCREEN_ENV) else {}
    geom = load_geometry(APP)
    if geom:                                   # GEOMETRY_APPS: the size / position the user left it at
        w, h = max(geom["width"], min_w), max(geom["height"], min_h)
        pos = {"x": geom["x"], "y": geom["y"]}
    win = webview.create_window(TITLE, f"http://{HOST}:{port}{START_PATH}", width=w, height=h,
                                min_size=(min_w, min_h), hidden=True, background_color=BG, js_api=_JsLog(), **pos)
    state = {"shown": False, "recreated": 0, "wv": None, "reloads": 0, "nudges": 0, "port": port, "href": None,
             "hwnd": 0, "quit": False}

    def on_before_show():                      # GUI thread, the form exists: X -> hide to tray
        try:
            win.native.FormClosing += lambda _s, a: _on_form_closing(win, state, a)
        except Exception as e:                 # not WinForms: X closes as before
            log.info("close-to-tray unavailable: %r", e)
        try:                                   # hidden to tray -> WebView2 controller IsVisible False (CPU)
            win.native.VisibleChanged += lambda _s, _a: _on_visible_changed(win, state)
        except Exception as e:                 # noqa: BLE001
            log.info("WebView2 visibility hook unavailable: %r", e)

    win.events.before_show += on_before_show

    def on_loaded():
        if not state["shown"]:                 # once: show() also activates - a reload must not steal the focus
            state["shown"] = True
            threading.Thread(target=_show_when_ready, args=(win, state), name="show", daemon=True).start()
        try:
            from System import Action
            win.native.Invoke(Action(lambda: _hook(win, state)))
        except Exception as e:                 # not WinForms / WebView2 (other platforms): no native hooks
            log.info("native hooks unavailable: %r", e)
        state["gen"] = state.get("gen", 0) + 1
        threading.Thread(target=_check_page, args=(win, state, state["gen"]), name="page-check",
                         daemon=True).start()

    win.events.loaded += on_loaded
    for name in ("shown", "minimized", "restored", "closed"):
        ev = getattr(win.events, name)
        ev += lambda *_a, _n=name: log.info("window %s", _n)
    stop = threading.Event()
    state["kick"] = threading.Event()
    win.events.closed += lambda *_a: (state.update(closed=True), stop.set())
    win.events.restored += lambda *_a: state["kick"].set()      # restored blank: look at it right away
    win.events.shown += lambda *_a: state["kick"].set()
    threading.Thread(target=_tray_events, args=(win, state, stop), name="tray-events", daemon=True).start()
    threading.Thread(target=surface_watch, name="surface-watch", daemon=True, args=(
        state, stop, lambda: bg_ratio(_client_capture(state.get("hwnd") or 0) or b""), lambda: _page_state(win),
        lambda step: _blank_step(win, state, step))).start()
    own = _RUN.get("server") is not None
    if not own:                                # attached to the server of another window process: watch it

        def on_switch(new, mine):
            old, state["port"], state["reloads"] = state["port"], new, 0
            log.warning("server on port %s gone: %s on port %s, reloading", old,
                        "own server started" if mine else "another window's server", new)
            _navigate(win, page_url(state.get("href"), new, START_PATH))

        threading.Thread(target=server_watch, args=(port, stop, on_switch), name="server-watch",
                         daemon=True).start()
    log.info("window open: app %s, %s, port %s (%s), browser args %r", APP, START_PATH, port,
             "own server" if own else "attached to another window's server",
             os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"])
    webview.start()
    stop.set()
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
    """Bring the running web window up (best effort; Windows may only flash it in the taskbar). A hidden form is
    not restored from outside (it could show the bare dark form, no page in it): its show event is set and the
    window process shows it only if its page was loaded (hidden to tray by X). False - no window and no show event
    (the other process is closing: its events are already gone)."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        u32 = ctypes.windll.user32
        hwnd = _find_form(TITLE)
        if hwnd and u32.IsWindowVisible(hwnd):
            u32.ShowWindow(hwnd, 9)              # SW_RESTORE
            u32.SetForegroundWindow(hwnd)
            return True
        # hidden to tray (X) or still loading: the window process decides (it shows only a loaded page)
        if signal_event(event_name(APP, "show", os.environ.get(INSTANCE_ENV, ""))):
            _logger().info("single instance: the other window is %s, show event sent",
                           "hidden" if hwnd else "not found")
            return True
        _logger().info("single instance: the other window is %s", "hidden" if hwnd else "not found")
    except Exception:
        return True
    return False


FORM_CLASS = "WindowsForms10."      # the pywebview form; the Tk console of the profiles mod has the same title


def pick_form(cands: list) -> int:
    """[(hwnd, class name, visible)] of the top-level windows titled TITLE -> our pywebview form (a visible one
    first); 0 - none. The hidden "TkTopLevel" root of mods/profiles/profiles_console.py is titled "Пульт профилей -
    vless2socks" too: FindWindowW returned it -> "the other window is hidden" -> the second start gave up silently
    and the open window was never brought up."""
    forms = [c for c in cands if str(c[1]).startswith(FORM_CLASS)]
    forms.sort(key=lambda c: not c[2])
    return int(forms[0][0]) if forms else 0


def _find_form(title: str) -> int:
    import ctypes
    import ctypes.wintypes as W
    u32 = ctypes.windll.user32
    cands = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, W.HWND, W.LPARAM)
    def cb(h, _l):
        n = u32.GetWindowTextLengthW(h)
        if n == len(title):
            b = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(h, b, n + 1)
            if b.value == title:
                c = ctypes.create_unicode_buffer(256)
                u32.GetClassNameW(h, c, 256)
                cands.append((h, c.value, bool(u32.IsWindowVisible(h))))
        return True

    u32.EnumWindows(cb, 0)
    return pick_form(cands)


def _wait_single_window(timeout: float = 8.0) -> bool:
    """The other window process is closing: its mutex goes with it (and its server port), then start normally."""
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(0.25)
        if _single_window():
            return True
    return False


# ── 16.11.2026 "крестик сворачивает в трей, а не закрывает": X hides, a named event shows, another one quits ──
EVENT_PREFIX = "Local\\vless2socks-webui-"
TRAY_EVENTS = ("show", "quit")
#: tests / sandbox checks: a suffix of the mutex, the events and the title (a test window never meets the user's one)
INSTANCE_ENV = "V2S_WEBUI_INSTANCE"
#: tests / sandbox checks: the window off the visible screen and never activated (no focus stolen from the user)
OFFSCREEN_ENV = "V2S_WEBUI_OFFSCREEN"


def event_name(app: str, kind: str, tag: str = "") -> str:
    """The named event of the window of `app`: "show" (a second start brings the hidden window back) | "quit" (the
    host's "Выход": the window process exits). Host side: host_web/launch.py quit_webui (the same names)."""
    if kind not in TRAY_EVENTS:
        raise ValueError(f"kind must be one of {TRAY_EVENTS}, not {kind!r}")
    return f"{EVENT_PREFIX}{app}{'-' + tag if tag else ''}-{kind}"


def close_action(reason, quitting: bool) -> str:
    """FormClosing of the window: "hide" - the user closed it (X, Alt+F4, the taskbar / Task Manager "Close
    window": CloseReason.UserClosing) and no "Выход" is in progress; "close" - the host's quit (win.destroy after
    the quit event), Windows shutdown / logoff, Application.Exit - the window really closes."""
    return "hide" if str(reason) in ("UserClosing", "3") and not quitting else "close"


def show_request_action(state: dict) -> str:
    """The show event came: "show" - the page was loaded once (state["shown"]) and no quit is in progress;
    "ignore" - still loading (it shows itself when the page has content) or closing (no bare dark form)."""
    return "show" if state.get("shown") and not state.get("quit") else "ignore"


def signal_event(name: str, k32=None, u32=None) -> bool:
    """Set the named event `name` if a window process created it. False - no such event (no window process / not
    Windows). AllowSetForegroundWindow(ASFW_ANY) first: the window process may then take the foreground (this
    process has the right - the user's click started it)."""
    if k32 is None:
        if sys.platform != "win32":
            return False
        import ctypes
        k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
        k32.OpenEventW.restype = ctypes.c_void_p
        k32.SetEvent.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k32.OpenEventW(0x0002, False, name)         # EVENT_MODIFY_STATE
    if not h:
        return False
    try:
        if u32 is not None:
            try:
                u32.AllowSetForegroundWindow(0xFFFFFFFF)    # ASFW_ANY
            except Exception:                        # noqa: BLE001
                pass
        return bool(k32.SetEvent(h))
    finally:
        k32.CloseHandle(h)


# ── 19.11.2026 (CPU): the main window hidden to tray took ~2.3% CPU + 6 MB/s I/O for good - Form.Hide() does not
# reach the WebView2 controller (WinForms calls a child's OnVisibleChanged only when the child is still Visible, and a
# child of a hidden form is not), so CoreWebView2Controller.IsVisible stayed True: the page never got
# visibilityState 'hidden', its timers / rendering kept running (CalculateNativeWinOcclusion is off in browser_args,
# occlusion does not save it either). Now the X hides the WebView2 control BEFORE the form (its OnVisibleChanged ->
# controller IsVisible = False; set on a child of an already hidden form it is a no-op - the controller is then set
# directly) and every show shows it again with the form (IsVisible = True in the same GUI message as Show(), before
# the first paint: no white / stale frame). Minimized windows are not touched (the form stays Visible).
def _controller(wv):
    """The CoreWebView2Controller of a WinForms WebView2 (private field _coreWebView2Controller, SDK 1.0.3856);
    None - not created yet / another SDK layout."""
    try:
        from System.Reflection import BindingFlags
        f = wv.GetType().GetField("_coreWebView2Controller", BindingFlags.Instance | BindingFlags.NonPublic)
        return f.GetValue(wv) if f is not None else None
    except Exception:                                # noqa: BLE001
        return None


def web_visible(wv, visible: bool, controller=None) -> bool:
    """GUI thread: the WebView2 control (`wv`) hidden / shown -> its CoreWebView2Controller.IsVisible follows
    (Microsoft.Web.WebView2.WinForms WebView2.OnVisibleChanged: IsVisible = Visible). True - something was changed.
    Hide BEFORE the form hides (on a hidden form the Visible set does not reach the controller - then it is set
    directly). Show before the form is shown: the own Visible state is set, the controller follows on the form's
    Show() (OnParentVisibleChanged); with the form shown the controller is made visible directly if it is not."""
    if wv is None:
        return False
    controller = controller or _controller
    changed = False
    if visible:
        if not wv.Visible:                           # reads False while the form is hidden: a harmless set then
            wv.Visible = True
            changed = True
        parent = getattr(wv, "Parent", None)
        if parent is None or parent.Visible:
            c = controller(wv)
            if c is not None and not c.IsVisible:
                c.IsVisible = True
                changed = True
        return changed
    if wv.Visible:
        wv.Visible = False
        changed = True
    c = controller(wv)
    if c is not None and c.IsVisible:
        c.IsVisible = False
        changed = True
    return changed


def _on_visible_changed(win, state) -> None:
    """GUI thread, the form's VisibleChanged: every show path (_bring_up, pywebview show() - the first show and the
    fallback of the show event, an outside ShowWindow) shows the WebView2 control hidden by the X to tray again.
    Hiding is only _on_form_closing's: pywebview's hidden start (Show + Hide of the form before the page loads) must
    not hide the control - the first load runs with the controller visible, as before."""
    try:
        if not win.native.Visible:
            return
        state["tray"] = False
        if web_visible(getattr(win.native, "webview", None), True):
            _logger().info("WebView2 shown again with the window")
            if state.get("kick"):
                state["kick"].set()                  # shown again: the surface watch looks right away
    except Exception as e:                           # noqa: BLE001 - must never take the window down
        _logger().warning("WebView2 visibility: %r", e)


def _bring_up(win) -> None:
    """GUI thread: the hidden-to-tray (or minimized) form shown, restored and in front."""
    import ctypes
    from webview.platforms.winforms import WinForms
    f = win.native
    web_visible(getattr(f, "webview", None), True)   # controller IsVisible True on this Show() (no white frame)
    f.Show()
    if f.WindowState == WinForms.FormWindowState.Minimized:
        f.WindowState = WinForms.FormWindowState.Normal
    if not os.environ.get(OFFSCREEN_ENV):
        f.Activate()
        ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(int(f.Handle.ToInt64())))


def _on_form_closing(win, state, args) -> None:
    """GUI thread, the form's FormClosing (after pywebview's own handler): the user's X hides the window."""
    if APP in GEOMETRY_APPS:
        save_geometry(APP, _form_geometry(win))
    if close_action(getattr(args, "CloseReason", ""), bool(state.get("quit"))) != "hide":
        _logger().info("window closing (%s)", getattr(args, "CloseReason", "?"))
        return
    args.Cancel = True
    state["tray"] = True
    web_visible(getattr(win.native, "webview", None), False)   # BEFORE Hide: controller IsVisible False, page idle
    win.native.Hide()
    _logger().info("window hidden to tray")


def _tray_events(win, state, stop) -> None:
    """Thread: waits on the window's show / quit events (created here, auto-reset) until the window is closed."""
    if sys.platform != "win32":
        return
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.CreateEventW.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.WaitForMultipleObjects.restype = ctypes.c_uint32
    tag = os.environ.get(INSTANCE_ENV, "")
    hs = [k32.CreateEventW(None, False, False, event_name(APP, k, tag)) for k in TRAY_EVENTS]
    if not all(hs):
        _logger().warning("tray events: CreateEvent failed (%s)", k32.GetLastError())
        for h in hs:
            if h:
                k32.CloseHandle(ctypes.c_void_p(h))
        return
    arr = (ctypes.c_void_p * 2)(*hs)

    def close_all():
        while hs:
            k32.CloseHandle(ctypes.c_void_p(hs.pop()))

    try:
        while not stop.is_set():
            r = k32.WaitForMultipleObjects(2, arr, False, 2000)   # 19.11.2026: stop checked every 2 s (was 0.5)
            if r == 0:
                if show_request_action(state) == "show":
                    _logger().info("window shown from tray (show event)")
                    try:
                        from System import Action
                        win.native.Invoke(Action(lambda: _bring_up(win)))
                    except Exception as e:           # noqa: BLE001
                        _logger().warning("show from tray failed: %r", e)
                        win.show()
                    if state.get("kick"):
                        state["kick"].set()          # shown from tray blank: the surface watch looks right away
                else:
                    _logger().info("show event ignored: the page was not loaded yet / closing")
            elif r == 1:
                state["quit"] = True
                _logger().info("quit event: the window exits")
                close_all()            # a second start from now on waits for the mutex, it does not signal us
                try:
                    win.destroy()
                except Exception as e:               # noqa: BLE001 - pywebview not ready: close the form itself
                    _logger().warning("quit: destroy failed (%r), closing the form", e)
                    from System import Action
                    win.native.BeginInvoke(Action(win.native.Close))
                return
    finally:
        close_all()


def set_app(app: str = "chains") -> None:
    """--app chains (the chains window, "/") | main (the main window shell, "/main") | profiles (the Пульт профилей,
    "/profiles"): title, start page, window size and the single-instance mutex are per app; all windows share one
    server (a later one attaches to it)."""
    global TITLE, START_PATH, MUTEX_NAME, SIZE, APP
    if app not in APPS:
        raise ValueError(f"app must be one of {', '.join(APPS)}, not {app!r}")
    APP = app
    TITLE, START_PATH = APPS[app]
    SIZE = window_size(app)
    MUTEX_NAME = "Local\\vless2socks-webui-" + app
    tag = os.environ.get(INSTANCE_ENV, "")
    if tag:                                      # a test window: its own mutex / events / title
        MUTEX_NAME += "-" + tag
        TITLE += f" [{tag}]"


def _navigate_existing(port: int, route: str) -> bool:
    """The main window is open: hand it the route. True - a shell got it (the caller brings the window up)."""
    srv = find_server(int(port))
    if srv is None:
        _logger().info("route %r: the running window's server not found near port %s", route, port)
        return False
    n = forward_route(srv, route)
    _logger().info("route %r -> server %s: %s shell(s)", route, srv, n)
    return n > 0


def run(mode: str = "live", port: int = PORT, server_only: bool = False, keep_sandbox: bool = False,
        app: str = "chains", route: str = "") -> int:
    global START_PATH
    set_app(app)
    _ensure_streams()
    if route and not normalize_route(route):
        print(f"--route: unknown route {route!r} (tabs: {', '.join(ROUTE_TABS)}), the default page opens",
              file=sys.stderr)
    START_PATH = start_path(app, route)
    if not server_only and not _single_window():
        if second_start_action(app, route, server_only) == "navigate":
            if _navigate_existing(port, route):
                _focus_existing()
                return 0
        if _focus_existing():
            return 0
        if not _wait_single_window():
            _logger().info("single instance: the other window process still runs, nothing to show")
            return 0
    _RUN.update(mode=mode, keep=keep_sandbox, server=None)
    port, running = pick_port(int(port))
    if running:
        if server_only:
            print(f"already running on {HOST}:{port}")
            return 0
        open_window(port)
        return 0
    if server_only:
        import server
        import uvicorn
        server.configure(mode, keep=keep_sandbox)
        print(f"chains web UI ({mode}) on http://{HOST}:{port}/")
        uvicorn.run(server.app, host=HOST, port=port, log_level="warning")
        return 0
    srv = _start_server(port)
    if srv is None:
        # two windows started at the same moment and both saw the port free: the other one bound it first - use
        # its server (the watchdog takes over when that window goes)
        if port_alive(port) and ours(port) is not None:
            _logger().info("server: port %s was bound by another window at the same moment, attaching", port)
            open_window(port)
            return 0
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
    ap.add_argument("--app", choices=tuple(APPS), default="chains")
    ap.add_argument("--route", default="", help='hash route of the main window without "#/", e.g. mods/profiles')
    a, _unknown = ap.parse_known_args(argv)
    return {"mode": a.mode, "port": a.port, "server_only": a.server_only, "keep_sandbox": a.keep_sandbox,
            "app": a.app, "route": a.route}


def main(argv: list[str]) -> int:
    return run(**parse(argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
