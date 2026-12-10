"""Start the main window web UI from the headless host: a SEPARATE process, never waited on.

frozen - ``<exe> --webui main``; dev - ``<pythonw of webui_proto/.venv or .venv> webui_proto/backend/app_window.py
--app main --mode live``. app_window is single-instance per app (a second start shows the open window).
``--route <r>``: the section to show ("overview", "mods/profiles", "mods/apps/<sys>", "mods/chains/<cid>");
an open window gets it (SSE navigate) and the second process exits.
``open_profiles_webui(app)``: the Пульт профилей (mod "profiles") as its OWN compact window -
``app_window --app profiles`` (frozen ``<exe> --webui profiles``), not the main shell.
``window_app(mod_id)``: the mods that have such a window (WINDOW_APPS).
``open_chains_webui(app)``: the Цепочки view alone in its own window - ``app_window --app chains``
(frozen ``<exe> --webui chains``); the ⧉ button of #/mods/chains calls it via POST /api/window/chains.
``quit_webui()``: the host's "Выход" (gui._exit) sets the named event "Local\\vless2socks-webui-<app>-quit"
of every web window (main, profiles, chains) so each window process exits cleanly.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Optional
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent

TEXTS = {
    "ru": {"btn": "🌐 Открыть окно", "tip": "Открыть веб-интерфейс основного окна",
           "started": "Интерфейс открывается…", "no_dist": "Нет сборки веб-интерфейса: {path}",
           "no_python": "Нет Python для веб-интерфейса: {path}", "failed": "Не удалось открыть интерфейс: {err}"},
    "en": {"btn": "🌐 Open window", "tip": "Open the web UI of the main window",
           "started": "Opening the interface…", "no_dist": "Web UI build is missing: {path}",
           "no_python": "No Python for the web UI: {path}", "failed": "Could not open the interface: {err}"},
}

ROUTE_MAX = 300
APPS = ("main", "profiles", "chains")   # app_window --app <x> this module starts (main.py WEBUI_TABS has them too)
WINDOW_APPS = {"profiles": "profiles"}   # mod id -> the app_window app of its own web window
POPEN = None                         # tests/__init__.py: a recorder - a test run never starts a real web window
QUIT_APPS = ("main", "profiles", "chains")   # every app_window --app (chains: the chains mod starts it)
EVENT_PREFIX = "Local\\vless2socks-webui-"  # app_window.EVENT_PREFIX
SIGNAL = None                        # tests/__init__.py: a recorder - a test run never quits a real web window


def wants_web(get=None) -> bool:
    """Web UI is the only interface (Tk UI removed)."""
    return True


def clean_route(route) -> Optional[str]:
    """A route for --route or None (empty / too long / whitespace or control characters inside)."""
    r = str(route or "").strip().strip("/")
    if not r or len(r) > ROUTE_MAX or any(c.isspace() or ord(c) < 32 for c in r):
        return None
    return r


def mod_route(mod_id: str, focus: str = "") -> str:
    """"mods/<id>" or "mods/<id>/<focus>" (focus = app sys / chain id, URL-quoted: the web decodes it)."""
    r = f"mods/{quote(str(mod_id), safe='')}"
    focus = str(focus or "").strip()
    return f"{r}/{quote(focus, safe='')}" if focus else r


def window_app(mod_id: str) -> Optional[str]:
    """The app_window --app of the mod's own web window ("profiles" -> "profiles"), None - it opens in the shell."""
    return WINDOW_APPS.get(str(mod_id or ""))


def text(key: str, **kw) -> str:
    try:
        import i18n
        lang = i18n.get_current_language()
    except Exception:                                   # noqa: BLE001
        lang = "ru"
    return TEXTS.get(lang, TEXTS["ru"]).get(key, key).format(**kw)


def dist_dirs(frozen: bool) -> list:
    if frozen:
        out = [Path(sys.executable).resolve().parent / "webui" / "dist"]
        if hasattr(sys, "_MEIPASS"):
            out.append(Path(sys._MEIPASS) / "webui" / "dist")
        return out
    return [ROOT / "webui_proto" / "frontend" / "dist"]


def command(frozen: Optional[bool] = None, root: Optional[Path] = None, route: Optional[str] = None,
            app: str = "main") -> tuple:
    """(argv, None) or (None, text) when the web window cannot start. ``app``: "main" (the shell) | "profiles"
    (the Пульт профилей window); ``route`` -> ``--route <route>`` at the end (main only: the shell's hash route)."""
    if app not in APPS:
        raise ValueError(f"app must be one of {', '.join(APPS)}, not {app!r}")
    tail = ["--route", clean_route(route)] if clean_route(route) and app == "main" else []
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if frozen:
        if not any((d / "index.html").is_file() for d in dist_dirs(True)):
            return None, text("no_dist", path=dist_dirs(True)[0])
        return [sys.executable, "--webui", app] + tail, None
    root = ROOT if root is None else Path(root)
    script = root / "webui_proto" / "backend" / "app_window.py"
    dist = root / "webui_proto" / "frontend" / "dist"
    candidates = [root / "webui_proto" / ".venv" / "Scripts" / "pythonw.exe", root / ".venv" / "Scripts" / "pythonw.exe"]
    exe = next((p for p in candidates if p.is_file()), None)
    if exe is None:
        return None, text("no_python", path=candidates[0])
    if not script.is_file():
        return None, text("failed", err=script)
    if not (dist / "index.html").is_file():
        return None, text("no_dist", path=dist)
    return [str(exe), str(script), "--app", app, "--mode", "live"] + tail, None


def open_main_webui(app=None, route: Optional[str] = None, popen=None, frozen: Optional[bool] = None,
                    root: Optional[Path] = None, window: str = "main") -> tuple:
    """Start the web window (on ``route`` when given). (started, status text); the text also goes to
    app.show_toast/_log when present. ``window``: the app_window --app ("main" | "profiles")."""
    cmd, err = command(frozen=frozen, root=root, route=route, app=window)
    ok, msg = False, err
    if cmd is not None:
        flags = 0
        if sys.platform == "win32":
            flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
        is_frozen = getattr(sys, "frozen", False) if frozen is None else frozen
        cwd = Path(cmd[0]).parent if is_frozen else (ROOT if root is None else Path(root))
        try:
            (popen or POPEN or subprocess.Popen)(cmd, cwd=str(cwd), close_fds=True, creationflags=flags,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
            ok, msg = True, text("started")
        except OSError as exc:
            msg = text("failed", err=exc)
    if app is not None:
        for name in ("show_toast", "_log"):
            fn = getattr(app, name, None)
            if callable(fn):
                try:
                    fn(msg)
                except Exception:                       # noqa: BLE001
                    pass
                break
    return ok, msg


def open_profiles_webui(app=None, popen=None, frozen: Optional[bool] = None, root: Optional[Path] = None) -> tuple:
    """The Пульт профилей in its own web window (app_window --app profiles --mode live; frozen <exe> --webui
    profiles). Single instance: a second start brings the open window up. (started, status text)."""
    return open_main_webui(app, None, popen=popen, frozen=frozen, root=root, window="profiles")


def open_chains_webui(app=None, popen=None, frozen: Optional[bool] = None, root: Optional[Path] = None) -> tuple:
    """The Цепочки view in its own web window (app_window --app chains --mode live; frozen <exe> --webui chains).
    Single instance: a second start brings the open window up. (started, status text)."""
    return open_main_webui(app, None, popen=popen, frozen=frozen, root=root, window="chains")


def open_mod_view(app=None, mod_id: str = "", show_tk=None, get=None, opener=None) -> str:
    """Open the mod's web view: its own web window (window_app) or "mods/<id>" in the main shell. Always "web"."""
    win = window_app(mod_id)
    if win is None:
        return open_view(app, mod_route(mod_id), opener=opener)
    if opener is not None:
        opener(app)
    else:
        open_main_webui(app, None, window=win)
    return "web"


def open_view(app=None, route: Optional[str] = None, show_tk=None, get=None, opener=None) -> str:
    """Open the web UI window on ``route`` (tray "Показать окно", IPC SHOW / second start, open_mod). Always "web"."""
    (opener or open_main_webui)(app, route)
    return "web"


def quit_event_name(app: str) -> str:
    """The quit event of the web window of `app` (app_window.event_name(app, "quit"))."""
    return f"{EVENT_PREFIX}{app}-quit"


def _signal(name: str) -> bool:
    """SetEvent on the named event `name` if a web window process created it; False - none (no such window)."""
    if sys.platform != "win32":
        return False
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.OpenEventW.restype = ctypes.c_void_p
    k32.SetEvent.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k32.OpenEventW(0x0002, False, name)              # EVENT_MODIFY_STATE
    if not h:
        return False
    try:
        return bool(k32.SetEvent(h))
    finally:
        k32.CloseHandle(h)


def quit_webui(apps=QUIT_APPS, signal=None) -> list:
    """The host exits: every open web window (hidden to the tray by its X or not) is told to exit. -> the apps
    whose window got the quit event."""
    sig = signal or SIGNAL or _signal
    done = []
    for a in apps:
        try:
            if sig(quit_event_name(a)):
                done.append(a)
        except Exception:                               # noqa: BLE001 - the exit must go on
            pass
    return done
