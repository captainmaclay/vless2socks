#!/usr/bin/env python3
"""Mod "chains" (Цепочки): the window of the proxy chains and its Watcher (chains_model.py, chain_strip.py,
vless2socks/chain_runtime.py; MODS_CONTRACT.md "# Mod chains").

A process of its own (as the mod "apps"): its own AppUserModelID, the vless2socks icon, a tray icon (Показать /
Проверить все / Открыть vless2socks / Закрыть); the cross hides the window to the tray; `--background` (the host
starts "service" mods so) - no window, tray and Watcher only.
Single instance by the control port 10196 (V2S_MOD_PORT_CHAINS), one connection = one thread:
PING SHOW VERSION QUIT REFRESH, EVENT <name> <json> (backup_restored), FOCUS <chain id> (show the window and light
up the chain), NEW <app sys> <proxy sid> (-> {"ok": true, "id": "chain-3"}), START <id> / STOP <id> (-> OK /
ERR <reason>), STATE (-> JSON of the last checks), CHECK <chain id> <index> (-> {"ok": bool}: the manual check of a
hop, index -1 - the whole chain; the mod apps asks it for the globes of its mini editor),
VIEWS (-> {"ok": true, "views": [...]}: the view of every card, chain_strip.view_to_dict + service, owner, users,
auto - the mod apps draws the same picture), VIEW <chain id> (-> {"ok": true, "view": {...}}).

The window: "+ Новая цепочка" (the picker of hop 1 first), "⟳ Проверить все", one card per chain: the strip of
chain_strip.ChainStrip (globe, name - double click renames, hops with their globes, the plus on both sides, the
total line) with the chain's own buttons in its head (for whom, port, start / stop, auto, check, delete). A click
on a hop - replace it (chains_picker), a right click - menu: replace, left, right, remove. A click on a globe - the
manual check of that hop (Watcher.check_hop, in a thread; globe_check: the wheel, green / red 2 s); -1 (the head and
the total globe) - the whole chain.
After every change: chains_model.save ("chains"), chains_model.notify("chains") (host + mod apps REFRESH),
Watcher.wake(). A 2 s watch of settings.json picks up outside changes (the mod apps, a restored backup).

Rule: the Tk thread never waits for the host or a chain process - that work runs in threads, results come back
through _ui (a queue the Tk thread empties).

    pythonw mods/chains/main.py [--background]   (or: vless2socks.exe --mod chains [--background])
"""

from __future__ import annotations

import atexit
import copy
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

if getattr(sys, "frozen", False):
    HERE = Path(sys.executable).resolve().parent
    MOD_DIR = HERE / "mods" / "chains"
else:
    MOD_DIR = Path(__file__).resolve().parent
    HERE = MOD_DIR.parent.parent
for _p in (str(HERE), str(MOD_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import app_list_page  # noqa: E402
import app_paths  # noqa: E402
import mod_update  # noqa: E402
import chain_strip  # noqa: E402
import chains_failover  # noqa: E402
import chains_subs_ui  # noqa: E402
import chains_texts  # noqa: E402
import globe_check  # noqa: E402
import mod_host  # noqa: E402
import chains_model  # noqa: E402
import chains_host  # noqa: E402
import chains_picker  # noqa: E402
import chains_watcher  # noqa: E402
import settings_manager  # noqa: E402
from chains_texts import t  # noqa: E402
from vless2socks.ipc_server import env_port, mod_port_var, request_show_running_instance  # noqa: E402
from vless2socks import ephemeral_guard  # noqa: E402

CHROME_WAIT_S = 25.0                               # "◎ Chrome" of a stopped chain: wait for it to come up

MOD_ID = "chains"
APP_ID = "vless2socks.ChainsConsole"            # its own taskbar group
CONSOLE_PORT = env_port(mod_port_var(MOD_ID), 10196)
CONTROL_MAX = 64 * 1024
CONTROL_READ_S = 2.0
VIEWS_CACHE_MAX_S = 30.0          # the cached VIEWS reply (same revision, nodes and state) is reused this long at most
UI_TICK_MS = 50
WATCH_S = 2.0                                   # mtime poll of settings.json
NODES_EVERY = 2                                 # NODE_LIST every this many watch ticks
GEOMETRY_KEY = "chains_console_geometry"
DEFAULT_WH = (780, 640)
FOCUS_MS = 4000                                 # how long FOCUS lights up a chain
NEW_WAIT_S = 5.0                                # NEW from the control port waits for the Tk thread this long
KIND_PROXY = "proxy"                            # the first choice of a new hop: one proxy (09.11.2026)
KIND_SETS = "sets"                              # ... or several favorites sets

C = dict(chain_strip.C)                         # the project palette (as mods/apps/apps_console.C)

SCALE = 1.0
LOG: list = []


def px(v):
    if isinstance(v, tuple):
        return tuple(px(x) for x in v)
    return int(round(v * SCALE))


LOG_MAX_BYTES = 2 * 1024 * 1024                 # logs/chains.log: rotated at 2 MB, 4 old files kept
LOG_KEEP = 4
_log_lock = threading.Lock()


def log_file() -> Path:
    """logs/chains.log next to settings.json (a test run: its temp folder)."""
    return settings_file().parent / "logs" / "chains.log"


def _rotate(path: Path) -> None:
    for i in range(LOG_KEEP - 1, 0, -1):
        older = path.with_name(f"{path.name}.{i}")
        if older.exists():
            older.replace(path.with_name(f"{path.name}.{i + 1}"))
    path.replace(path.with_name(f"{path.name}.1"))


def log(msg: str) -> None:
    """Memory (the last 200 lines: LOG command) and logs/chains.log (survives restarts; no secrets are logged by
    the callers). A failed write never breaks the caller."""
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    LOG.append(line)
    del LOG[:-200]
    try:
        with _log_lock:
            path = log_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
                _rotate(path)
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d')} {line}\n")
    except Exception:
        pass


def code_stamp(mod_dir: Optional[Path] = None) -> str:
    """Newest mtime of the mod's *.py (same rule as mod_host.code_stamp)."""
    try:
        return str(int(max(f.stat().st_mtime for f in (mod_dir or MOD_DIR).rglob("*.py"))))
    except (OSError, ValueError):
        return "0"


CODE_STAMP = code_stamp()


def send_console(cmd: str, timeout: float = 1.0) -> Optional[str]:
    try:
        with socket.create_connection(("127.0.0.1", CONSOLE_PORT), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(f"{cmd}\n".encode())
            return s.recv(64).decode(errors="replace").strip()
    except OSError:
        return None


def main_gui_command() -> list:
    if getattr(sys, "frozen", False):
        return [sys.executable]
    pyw = HERE / ".venv" / "Scripts" / "pythonw.exe"
    exe = str(pyw) if pyw.exists() else sys.executable.replace("python.exe", "pythonw.exe")
    return [exe, str(HERE / "gui.py")]


def show_main_gui(show=request_show_running_instance, popen=subprocess.Popen) -> str:
    if show():
        return "shown"
    popen(main_gui_command(), cwd=str(HERE), close_fds=True)
    return "started"


# ── "🌐 Новый интерфейс": the web UI of the tab (webui_proto/, MODS_CONTRACT.md "web UI") ──
# Always a SEPARATE process: pywebview and Tk both want the main thread. app_window is single-instance (a second
# start reuses its running server / window), so a second click needs no bookkeeping here.
WEBUI_TAB = "chains"
WEBUI_UI_KEY = "chains_ui"      # settings.json: "web" (default, 14.11.2026) - SHOW opens the web window; "tk" - the Tk one


def webui_default(get=None) -> bool:
    """The web window is the default view of the tab unless settings.json "chains_ui" is "tk"."""
    try:
        raw = (get or settings_manager.get_setting)(WEBUI_UI_KEY, "web")
    except Exception:
        return True
    return str(raw or "web").strip().lower() != "tk"


def webui_dist_dirs(frozen: Optional[bool] = None) -> list:
    """Where the built SPA (index.html) may be: frozen - <exe dir>/webui/dist, sys._MEIPASS/webui/dist."""
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if frozen:
        out = [Path(sys.executable).resolve().parent / "webui" / "dist"]
        if getattr(sys, "_MEIPASS", None):
            out.append(Path(sys._MEIPASS) / "webui" / "dist")
        return out
    return [HERE / "webui_proto" / "frontend" / "dist"]


def webui_command(frozen: Optional[bool] = None, root: Optional[Path] = None) -> tuple:
    """(argv, None) to start the web window, or (None, (text key, path)) when it cannot start.

    frozen - ``<exe> --webui chains``; dev - ``<pythonw of webui_proto/.venv or .venv> webui_proto/backend/
    app_window.py --mode live``."""
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if frozen:
        if not any((d / "index.html").is_file() for d in webui_dist_dirs(True)):
            return None, ("webui_no_dist", str(webui_dist_dirs(True)[0]))
        return [sys.executable, "--webui", WEBUI_TAB], None
    root = HERE if root is None else Path(root)
    script = root / "webui_proto" / "backend" / "app_window.py"
    dist = root / "webui_proto" / "frontend" / "dist"
    candidates = [root / "webui_proto" / ".venv" / "Scripts" / "pythonw.exe",
                  root / ".venv" / "Scripts" / "pythonw.exe"]
    exe = next((p for p in candidates if p.is_file()), None)
    if exe is None:
        return None, ("webui_no_python", str(candidates[0]))
    if not script.is_file():
        return None, ("webui_failed", str(script))
    if not (dist / "index.html").is_file():
        return None, ("webui_no_dist", str(dist))
    return [str(exe), str(script), "--mode", "live"], None


def open_webui(popen=None, frozen: Optional[bool] = None, root: Optional[Path] = None) -> tuple:
    """Start the web window, never wait on it. (started, status text)."""
    cmd, err = webui_command(frozen=frozen, root=root)
    if cmd is None:
        key, path = err
        return False, (t(key, path=path) if key != "webui_failed" else t(key, err=path))
    popen = popen or subprocess.Popen
    flags = 0
    if sys.platform == "win32":
        flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
    cwd = Path(cmd[0]).parent if (frozen if frozen is not None else getattr(sys, "frozen", False)) else \
        (HERE if root is None else Path(root))
    try:
        popen(cmd, cwd=str(cwd), close_fds=True, creationflags=flags,
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        log(f"webui: start failed: {exc}")
        return False, t("webui_failed", err=exc)
    log(f"webui: started {cmd}")
    return True, t("webui_started")


def icon_path() -> Optional[str]:
    for base in (HERE, Path(getattr(sys, "_MEIPASS", HERE)), Path(sys.executable).parent):
        p = base / "v2s.ico"
        if p.exists():
            return str(p)
    return None


def settings_file() -> Path:
    return Path(settings_manager.SETTINGS_FILE)


def _mtime(path: Path) -> Optional[tuple]:
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def load_apps() -> Optional[dict]:
    try:
        import apps_model
        return apps_model.load()
    except Exception as e:
        log(f"apps: {e}")
        return None


def nodes_key(nodes: Optional[list]) -> str:
    """What of NODE_LIST the window shows (a change -> redraw)."""
    if nodes is None:
        return "-"
    return json.dumps([[n.get("sid"), n.get("name"), n.get("port"), bool(n.get("running")), n.get("proto")]
                       for n in nodes], ensure_ascii=False)


OWNER_APPS_SHOWN = 3                            # "для: a.exe, b.exe, c.exe +2" - the rest in the tooltip


def bound_apps(apps_data: Optional[dict], cid: str) -> list:
    """The programs going through chain `cid` (the "+ App.exe · N" page, app_list_page.rows_of): their .exe file
    names without the folder, each once, in the stored order. The chain's stored "owner" (the app it was made
    for) is not shown any more (13.11.2026): it went stale when the app was renamed, removed or re-bound."""
    out, seen = [], set()
    for r in app_list_page.rows_of(apps_data, cid):
        name = (r.exe or r.name or r.key).replace("\\", "/").rsplit("/", 1)[-1].strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return out


def bound_label(apps_data: Optional[dict], cid: str) -> str:
    """"Discord.exe, Telegram.exe +2" for the card head; "" - no program goes through the chain (no label)."""
    names = bound_apps(apps_data, cid)
    text = ", ".join(names[:OWNER_APPS_SHOWN])
    if len(names) > OWNER_APPS_SHOWN:
        text += t("owner_more", n=len(names) - OWNER_APPS_SHOWN)
    return text


DEDUPE_GROUPS_SHOWN = 10                        # the confirm of "Удалить копии AmneziaWG" lists this many groups
DEDUPE_NAMES_SHOWN = 5                          # ... and this many names of the copies of each group
DEDUPE_REFUSED_SHOWN = 3                        # refusals named in the status line


def dedupe_text(plan: list) -> str:
    """The confirm of "Удалить копии AmneziaWG": the totals first, then "- оставить X, удалить N: names" (capped)."""
    lines = []
    for g in plan[:DEDUPE_GROUPS_SHOWN]:
        names = ", ".join(g["drop_names"][:DEDUPE_NAMES_SHOWN])
        if len(g["drop_names"]) > DEDUPE_NAMES_SHOWN:
            names += t("dd_names_more", n=len(g["drop_names"]) - DEDUPE_NAMES_SHOWN)
        lines.append(t("dd_line", keep=g["keep_name"], n=len(g["drop"]), names=names))
    if len(plan) > DEDUPE_GROUPS_SHOWN:
        lines.append(t("dd_more", n=len(plan) - DEDUPE_GROUPS_SHOWN))
    return t("dd_ask", groups=len(plan), n=sum(len(g["drop"]) for g in plan), lines="\n".join(lines))


def new_chain_hops(apps_data: Optional[dict], nodes: Optional[list], app_sys: str, sid: str) -> tuple[list, str]:
    """Hops of NEW <app sys> <proxy sid>: hop 1 = the app's vless group when it has one, else the first running
    VLESS proxy; hop 2 = the proxy. ([], reason) when it cannot be built."""
    _, app, sub = chains_model._group_sub(apps_data, f"{app_sys}.vless")
    if app is None:
        _inst, app = chains_model._app(apps_data, app_sys)
        if app is None:
            return [], "no such app"
    if sub is not None:
        first = chains_model.hop("group", f"{app_sys}.vless")
    else:
        node = next((n for n in nodes or [] if n.get("proto") == "vless" and n.get("running")
                     and n.get("sid") and n.get("sid") != sid), None)
        if node is None:
            return [], "no running VLESS proxy for bridge1"
        first = chains_model.hop("proxy", str(node["sid"]))
    if not sid:
        return [], "no proxy"
    return [first, chains_model.hop("proxy", sid)], ""


# ── window ──
class ChainsConsole:
    def __init__(self, background: bool = False, host=None, watcher=None) -> None:
        import tkinter as tk
        self.tk = tk
        self._quitting = False
        self.background = background
        self._jobs: "queue.SimpleQueue" = queue.SimpleQueue()
        self._states_queued = False              # 18.11.2026: a Watcher redraw is waiting (_watcher_changed)
        self._states_stale = False               # 18.11.2026: redraws skipped while the window was hidden
        self.host = host or chains_host.HostAPI()
        self.watcher = watcher or chains_watcher.Watcher(self.host, on_change=self._watcher_changed, log=log)
        self.data = chains_model.load()
        self._data_json = _dump(self.data)
        self.apps = load_apps()
        self._apps_json = _dump(self.apps)
        self.nodes: Optional[list] = None
        self._nodes_key = "-"
        self.highlight: Optional[str] = None
        self.widgets: dict[str, Any] = {}
        self.strips: dict[str, chain_strip.ChainStrip] = {}
        self.units_panels: dict[str, Any] = {}   # chain id -> chains_subs_ui.UnitsPanel (failover sub-chains)
        self.checks: dict[tuple, str] = {}       # (chain id, index) -> the manual check state shown now
        # cards drawn now: chain id -> what the card shows (_card_facts); render() rebuilds only a card whose facts
        # changed (a full rebuild of ~1100 widgets took ~1.7 s on every change, 10.11.2026)
        self._card_keys: dict[str, str] = {}
        self._card_facts_now: dict[str, dict] = {}
        self._empty_lbl = None
        self._list_tail = None
        # editing hop 1 of a failover unit (_in_unit): {"cid", "uid", "n", "chain", "done", "error"} while the
        # unit's copy of the chain (unit_chain) stands in self.data in place of the chain
        self._unit_ctx: Optional[dict] = None
        self._title_note = ""                    # " · звено 1 сабцепочки N" / "общее звено всех единиц" in titles
        self.select_mode = False                 # "Выбор" in the head: checks on the cards
        self.selected: list[str] = []            # the chain ids checked (in the order of the list)
        self.settings_dialog = None
        # the page "Приложения цепочки" (app_list_page, 13.11.2026): on the whole window, paths found in threads
        self.page: Optional[app_list_page.AppListPage] = None
        self.page_cid = ""
        self.page_host: Optional[app_list_page.PageHost] = None
        self.paths = app_paths.PathResolver(lambda key, found: self._ui(lambda: self._page_path(key, found)))
        self.reveal = app_list_page.reveal          # tests put a fake here
        self._tray = None
        self._big_icons = None
        self._start_server()                     # first: a taken port (second start) fails before any window
        _set_app_id()
        _set_dpi_aware()
        self.root = tk.Tk()
        self._tk_thread = threading.current_thread()
        if background:
            self.root.withdraw()
        global SCALE
        SCALE = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self.root.title(t("title"))
        ico = icon_path()
        if ico:
            try:
                self.root.iconbitmap(default=ico)
            except tk.TclError:
                pass
        self.root.configure(bg=C["bg"])
        self.root.minsize(px(480), px(300))
        self.root.geometry(self._saved_geometry())
        self._build_chrome()
        self.page_host = app_list_page.PageHost(self.root)
        # newer code on disk is never applied by itself (mod_update): the line + "Обновить сейчас"
        self.update_notice = mod_update.UpdateNotice(
            self.root, self.body, C, px, t("update_note"), t("update_btn"), self.update_now,
            button=lambda parent, text, color, cmd: self._button(parent, text, color, cmd, font=9, pad=8))
        self._big_icons = ico if background else None
        if ico and not background:
            self.root.update_idletasks()
            set_window_icons(self.root, ico)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.root.bind("<Configure>", self._on_configure, add="+")
        self.root.bind("<Map>", self._on_map, add="+")    # 18.11.2026: the redraws skipped while hidden
        self._start_tray()
        self._start_workers()
        self._take_jobs()
        self.render()

    # ── threads -> Tk ──
    def _ui(self, fn: Callable[[], Any]) -> None:
        self._jobs.put(fn)

    def _take_jobs(self) -> None:
        try:
            self._jobs_after = self.root.after(UI_TICK_MS, self._take_jobs)
            while True:
                self.root.after(0, self._job(self._jobs.get_nowait()))
        except queue.Empty:
            pass
        except self.tk.TclError:
            pass

    def run_jobs(self) -> None:
        """Run the queued work now (tests)."""
        while True:
            try:
                fn = self._jobs.get_nowait()
            except queue.Empty:
                return
            self._job(fn)()

    @staticmethod
    def _job(fn: Callable[[], Any]) -> Callable[[], None]:
        def run() -> None:
            try:
                fn()
            except Exception as e:
                log(f"ui job: {type(e).__name__}: {e}")
        return run

    def _bg(self, fn: Callable[[], Any], name: str = "chains-bg") -> None:
        threading.Thread(target=lambda: _quiet(fn), daemon=True, name=name).start()

    def _on_tk(self, fn: Callable[[], Any], wait: float = NEW_WAIT_S) -> Any:
        """Run fn on the Tk thread and return its result (from the control thread: waits up to `wait` s)."""
        if threading.current_thread() is self._tk_thread:
            return fn()
        box: dict[str, Any] = {}
        done = threading.Event()

        def job():
            try:
                box["v"] = fn()
            except Exception as e:
                box["e"] = e
            finally:
                done.set()
        self._ui(job)
        if not done.wait(wait):
            raise TimeoutError("the window is busy")
        if "e" in box:
            raise box["e"]
        return box.get("v")

    def _watcher_changed(self) -> None:
        """18.11.2026 (CPU): the Watcher calls this on EVERY probe result it writes (dozens a second with the failover
        units); each one queued a full update_states - ~37% of the GIL time of the mod and most of its Tk thread
        (0.35 core; the label configure / text measuring of a window that is not even shown, py-spy). Now: one
        pending redraw at a time (a change that comes while one waits is drawn by it - it reads the state when it
        runs), and none while the window is withdrawn / iconic: it is drawn once on <Map> (_on_map). What is drawn
        when the window is seen is the same; VIEWS / VIEW (the web window) never read the Tk widgets."""
        if self._states_queued:
            return
        self._states_queued = True
        self._ui(self._states_job)

    def _states_job(self) -> None:
        self._states_queued = False              # first: a change from now on queues a new redraw
        try:
            hidden = self.root.state() in ("withdrawn", "iconic")
        except self.tk.TclError:
            hidden = False
        if hidden:
            self._states_stale = True
            return
        self._states_stale = False
        self.update_states()

    def _on_map(self, event=None) -> None:
        """The window is shown again (deiconify / restored from the taskbar): the states skipped while hidden."""
        if event is not None and getattr(event, "widget", self.root) is not self.root:
            return                               # <Map> of a child widget (the binding of the toplevel)
        if self._states_stale:
            self._states_stale = False
            self.update_states()

    def _start_workers(self) -> None:
        def watch():
            stamp = _mtime(settings_file())
            tick = 0
            while not self._quitting:
                try:
                    now = _mtime(settings_file())
                    if now != stamp:
                        stamp = now
                        self.reload(outside=True)
                    if tick % NODES_EVERY == 0:
                        self.fetch_nodes()
                    if tick % max(1, int(mod_update.CHECK_EVERY_S / WATCH_S)) == 0:
                        stale = mod_update.is_stale(CODE_STAMP, code_stamp)
                        self._ui(lambda: self.update_notice.set(stale))
                except Exception as e:
                    log(f"watch: {e}")
                tick += 1
                time.sleep(WATCH_S)
        self._start_watcher()
        threading.Thread(target=watch, daemon=True, name="chains-watch").start()
        try:                                       # 19.11.2026: the ephemeral port guard (one per machine: this mod)
            ephemeral_guard.start(on_pressure=self._ephemeral_pressure, log=log)
        except Exception as e:
            log(f"ephemeral guard: {e}")

    def _ephemeral_pressure(self, report: dict) -> None:
        """ephemeral_guard (19.11.2026): at critical (90 % of the dynamic ports) restart the greediest chain xray the
        standard way (Watcher.restart_chains); also at warn / act if a single chain xray holds >= RUNAWAY_CULPRIT_PORTS
        (a runaway port storm like chain-30 holding 13k+ rows while overall pct is below 90 %). One chain per call, the
        same chain at most every 15 min; xray-direct :NNNN belongs to gui.py and is only reported."""
        level = str(report.get("level") or "")
        if level not in ("warn", "act", "critical"):
            return
        watcher = getattr(self, "watcher", None)
        if watcher is None:
            return
        now = time.monotonic()
        last = self.__dict__.setdefault("_eph_restart_at", {})
        runaway_min = int(getattr(ephemeral_guard, "RUNAWAY_CULPRIT_PORTS", 3000))
        for c in report.get("culprits") or []:
            role = str(c.get("role") or "")
            if not role.startswith("chain-"):
                continue
            ports = int(c.get("ports") or 0)
            if level != "critical" and ports < runaway_min:
                continue
            cid = role.split(".", 1)[0]               # chain-35.front / chain-35.unit-2 -> chain-35
            if now - last.get(cid, -1e9) < 900:
                continue
            last[cid] = now
            watcher.restart_chains([cid], why=f"reason=ephemeral: {report.get('pct')}% ports ({level}), {role} pid "
                                              f"{c.get('pid')} holds {ports}")
            break

    def _start_watcher(self) -> None:
        """The Watcher (kill_orphans, the chains) starts only after the previous copy of the mod is gone (17.11.2026:
        after QUIT the old copy frees the control port at once but stops its chains for up to ~20 s more - sharing
        the pid / config files of runtime/mods/chains/* and the chain ports with this one). The instance lock
        (mod_host.InstanceLock, set by main(); tests: None) is taken here - the control port is already ours - and
        waited for in a thread: PING / VIEWS answer meanwhile."""
        lock = _INSTANCE
        if lock is None:
            self.watcher.start()
            return
        try:
            lock.take()
        except Exception as e:
            log(f"instance lock: {type(e).__name__}: {e}")
        if lock.previous is None:
            self.watcher.start()
            return

        def after_previous():
            lock.wait_previous()
            if self._quitting:
                return
            self.watcher.start()
        threading.Thread(target=lambda: _quiet(after_previous), daemon=True, name="chains-wait-previous").start()

    # ── data ──
    def reload(self, outside: bool = False) -> None:
        """Any thread: re-read settings.json "chains" and "apps"; a change is drawn on the Tk thread."""
        data = chains_model.load()
        apps = load_apps()
        text, apps_text = _dump(data), _dump(apps)
        if text == self._data_json and apps_text == self._apps_json:
            return

        def apply():
            changed = text != self._data_json
            self.data, self._data_json = data, text
            self.apps, self._apps_json = apps, apps_text
            self._unit_reinstall()               # a unit hop editor is open: its copy stands in the new data
            self.render()
            if outside and changed:
                self.status(t("changed_outside"))
        self._ui(apply)
        self.watcher.wake()

    def fetch_nodes(self) -> None:
        """Any thread but Tk: NODE_LIST; a change in what the window shows is drawn."""
        nodes = self.host.node_list()
        key = nodes_key(nodes)

        def apply():
            self.nodes = nodes if nodes is not None else self.nodes
            changed = key != self._nodes_key
            self._nodes_key = key
            self.lbl_link.configure(fg=C["green"] if nodes is not None else C["muted"])
            if changed:                          # names, notes, globes in place: no rebuild (no blinking boxes)
                self.update_states()
        self._ui(apply)

    def refresh_once(self) -> None:
        def work():
            self.reload()
            self.fetch_nodes()
        self._bg(work, "chains-refresh")

    def commit(self) -> None:
        """After every change: store, tell the host and the mod apps (REFRESH), wake the Watcher, redraw. While hop 1
        of a failover unit is edited (_in_unit) its copy goes back first: hop 1 of the copy -> set_unit_hop."""
        if not self._unit_writeback():
            self.render()
            return
        if self.nodes:
            chains_model.refresh(self.data, self.nodes, self.apps)     # auto names + exit-node mode
        try:                                    # merged: what the Watcher / the mod apps stored meanwhile stays
            base = json.loads(self._data_json)
        except (TypeError, ValueError):
            base = None
        if isinstance(base, dict):
            self.data = chains_model.save_merged(base, self.data, prefer="mine")
        else:
            self.data = chains_model.save(self.data)
        self._data_json = _dump(self.data)
        self._bg(lambda: chains_model.notify(MOD_ID), "chains-notify")
        self.watcher.wake()
        self.render()

    def chain(self, cid: str) -> Optional[dict]:
        return chains_model.find(self.data, cid)

    def node_title(self, sid: str) -> str:
        """The user's name of a node (NODE_LIST), its sid when unknown."""
        return chains_model.hop_title({"kind": "proxy", "ref": str(sid or "")}, self.nodes or [], self.apps)

    def _locked(self, chain: Optional[dict], index: int) -> bool:
        """A service chain (On-Bridge of a node): only its bridge (hop 1) changes here - else the reason."""
        if chain is not None and chains_model.is_service(chain) and index != 0:
            self.status(t("service_locked"))
            return True
        return False

    def state(self) -> dict:
        try:
            return self.watcher.snapshot().get("chains", {})
        except Exception:
            return {}

    # ── chrome ──
    def _saved_geometry(self) -> str:
        raw = str(settings_manager.get_setting(GEOMETRY_KEY, "") or "")
        try:
            size, _, pos = raw.partition("+")
            w, h = (int(v) for v in size.split("x"))
            geo = f"{px(w)}x{px(h)}"
            return geo + ("+" + pos if pos else "")
        except ValueError:
            return f"{px(DEFAULT_WH[0])}x{px(DEFAULT_WH[1])}"

    def _on_configure(self, e) -> None:
        if e.widget is not self.root or self.root.state() != "normal":
            return
        if getattr(self, "_geo_job", None):
            self.root.after_cancel(self._geo_job)

        def save():
            w, h = self.root.winfo_width(), self.root.winfo_height()
            pos = self.root.geometry().partition("+")[2]
            settings_manager.set_setting(GEOMETRY_KEY, f"{round(w / SCALE)}x{round(h / SCALE)}" + (f"+{pos}" if pos else ""))
        self._geo_job = self.root.after(800, save)

    def _button(self, parent, text, accent, command, font=9, pad=6, bg=None, tip=None):
        tk = self.tk
        rest = bg or C["control"]
        b = tk.Label(parent, text=text, bg=rest, fg=accent, cursor="hand2", font=("Segoe UI", font, "bold"),
                     padx=px(pad), pady=px(2))
        b.bind("<Button-1>", lambda e: command())
        b.bind("<Enter>", lambda e: b.configure(bg=C["hover"]))
        b.bind("<Leave>", lambda e: b.configure(bg=rest))
        if tip:
            from tooltip import Tooltip
            Tooltip(b, tip)
        return b

    def _build_chrome(self) -> None:
        tk = self.tk
        head = tk.Frame(self.root, bg=C["surface"])
        head.pack(fill=tk.X)
        tk.Label(head, text=t("head"), bg=C["surface"], fg=C["text"], font=("Segoe UI", 12, "bold")).pack(
            side=tk.LEFT, padx=px((12, 4)), pady=px(8))
        self.lbl_link = tk.Label(head, text="●", bg=C["surface"], fg=C["muted"], font=("Segoe UI", 9))
        self.lbl_link.pack(side=tk.LEFT, pady=px(8))
        self.btn_check_all = self._button(head, t("check_all"), C["teal"], self.check_all, font=9, pad=8,
                                          tip=lambda: t("check_all_tip"))
        self.btn_check_all.pack(side=tk.RIGHT, padx=px((4, 12)), pady=px(8))
        self.btn_new = self._button(head, t("new_chain"), C["green"], self.new_chain, font=9, pad=8)
        self.btn_new.pack(side=tk.RIGHT, padx=px(4), pady=px(8))
        self.btn_sets = self._button(head, t("sets_btn"), C["yellow"], self.manage_sets, font=9, pad=8,
                                     tip=lambda: t("sets_btn_tip"))
        self.btn_sets.pack(side=tk.RIGHT, padx=px(4), pady=px(8))
        self.btn_settings = self._button(head, t("settings_btn"), C["subtext"], self.open_settings, font=10, pad=6,
                                         tip=lambda: t("settings_tip"))
        self.btn_settings.pack(side=tk.RIGHT, padx=px(4), pady=px(8), before=self.btn_sets)
        # "🌐 Новый интерфейс": the web UI of this tab in its own process (step 6 of webui_proto, 14.11.2026)
        self.btn_webui = self._button(head, t("webui_btn"), C["blue"], self.open_webui, font=9, pad=8,
                                      tip=lambda: t("webui_tip"))
        self.btn_webui.pack(side=tk.RIGHT, padx=px(4), pady=px(8), before=self.btn_settings)
        # "Выбор": the checks on the cards and the actions on the selected chains (decision of the user 10.11.2026)
        self.select_var = tk.BooleanVar(master=self.root, value=False)
        self.cb_select = tk.Checkbutton(head, text=t("select_mode"), variable=self.select_var,
                                        command=lambda: self.set_select_mode(bool(self.select_var.get())),
                                        bg=C["surface"], fg=C["subtext"], activebackground=C["surface"],
                                        activeforeground=C["text"], selectcolor=C["control"], font=("Segoe UI", 9),
                                        bd=0, highlightthickness=0)
        self.cb_select.pack(side=tk.LEFT, padx=px((12, 2)), pady=px(8))
        from tooltip import Tooltip
        Tooltip(self.cb_select, lambda: t("select_mode_tip"))
        self.btn_select_sp = self._button(head, t("select_sp"), C["blue"], self.select_system_profile, font=8, pad=5,
                                          tip=lambda: t("select_sp_tip"))
        self.btn_select_std = self._button(head, t("select_std"), C["peach"], self.standard_selected, font=8, pad=5,
                                           tip=lambda: t("select_std_tip", n=chains_subs_ui.standard_units()))
        self.select_head = head

        self.lbl_status = tk.Label(self.root, text="", bg=C["bg"], fg=C["muted"], font=("Segoe UI", 8), anchor="w")
        body = tk.Frame(self.root, bg=C["bg"])
        body.pack(fill=tk.BOTH, expand=True)
        self.body = body
        self.canvas = tk.Canvas(body, bg=C["bg"], highlightthickness=0, bd=0)
        sb = tk.Scrollbar(body, orient=tk.VERTICAL, command=self.canvas.yview, width=10)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.list = tk.Frame(self.canvas, bg=C["bg"])
        self._list_win = self.canvas.create_window(0, 0, window=self.list, anchor="nw")
        self.list.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._list_win, width=e.width))
        self.root.bind_all("<MouseWheel>", self._on_wheel)

    def _on_wheel(self, e) -> None:
        try:
            if e.widget.winfo_toplevel() is not self.root:
                return                                # the picker scrolls itself
        except (AttributeError, self.tk.TclError, KeyError):
            return
        if self.page is not None:                     # the page "Приложения цепочки" is on the window
            self.page.scroll(int(-e.delta / 120))
            return
        self.canvas.yview_scroll(int(-e.delta / 120), "units")

    def open_webui(self) -> None:
        """Header "🌐 Новый интерфейс": start the web window (a separate process), never wait on it."""
        _ok, text = open_webui()
        self.status(text)

    def status(self, text: str) -> None:
        self.lbl_status.configure(text=text)
        if self.page is not None:                     # the window shows the page: its own status line
            self.page.set_status(text)
            return
        if text:
            self.lbl_status.pack(fill=self.tk.X, padx=px(12), pady=px((4, 0)), before=self.body)
        else:
            self.lbl_status.pack_forget()

    # ── list ──
    def view(self, chain: dict, state: Optional[dict] = None) -> chain_strip.ChainView:
        return chain_strip.view_of(chain, self.state() if state is None else state, self.nodes or [], self.apps,
                                   data=self.data)

    def _card_facts(self, chain: dict) -> dict:
        """Everything a card draws apart from the Watcher's state (that one is updated in place: _update_card).
        The views take the other chains in (nested chains, sets), so a change elsewhere that shows here redraws."""
        cid = chain["id"]
        nodes = self.nodes or []
        facts = {"chain": chain, "lang": chains_texts.settings_language(), "std_n": chains_subs_ui.standard_units(),
                 "lit": self.highlight == cid, "select": self.select_mode,
                 "view": chain_strip.view_to_dict(chain_strip.view_of(chain, {}, nodes, self.apps, data=self.data)),
                 "owner": bound_label(self.apps, cid),
                 "apps_n": self._apps_count(cid),
                 "service": self.node_title(chain.get("node", "")) if chains_model.is_service(chain) else None,
                 "add": list(chains_subs_ui.add_state(chain, nodes, self.apps)),
                 "std": list(chains_subs_ui.standard_state(chain, nodes, self.apps))}
        if chains_failover.has_subs(chain):
            facts["subs"] = [chains_subs_ui.unit_rows(chain, None, self.node_title), chains_subs_ui.subs_hint(chain)]
            facts["units"] = [chain_strip.view_to_dict(v) for v in (
                chains_subs_ui.unit_view(chain, u["id"], None, nodes, self.apps, self.data)
                for u in chains_failover.units(chain)) if v is not None]
        return facts

    def _drop_card(self, cid: str) -> None:
        card = self.widgets.get(f"card:{cid}")
        tail = f":{cid}"
        for k in [k for k in self.widgets if k.endswith(tail)]:
            del self.widgets[k]
        self.strips.pop(cid, None)
        self.units_panels.pop(cid, None)
        self._card_keys.pop(cid, None)
        self._card_facts_now.pop(cid, None)
        if card is not None:
            try:
                card.destroy()
            except self.tk.TclError:
                pass

    def _resync_card(self, cid: str, chain: dict) -> None:
        """A card kept as it is: its checks go back to the data (a refused toggle is undone by render())."""
        facts = self._card_facts_now.get(cid) or {}
        for key, value in (("auto", bool(chain.get("auto"))), ("std", bool((facts.get("std") or [False])[0])),
                           ("select", cid in self.selected)):
            w = self.widgets.get(f"{key}:{cid}")
            var = getattr(w, "var", None)
            if var is not None and bool(var.get()) != value:
                var.set(value)

    def render(self) -> None:
        """Draw the list: a card is rebuilt only when what it shows changed (_card_facts); the others stay and get
        the Watcher's state in place. The order of the cards follows the data."""
        tk = self.tk
        try:
            y = self.canvas.yview()[0]
        except tk.TclError:
            y = 0.0
        for k in [k for k in self.widgets if ":" not in k]:    # menus of the last click etc. (as a full rebuild did)
            del self.widgets[k]
        state = self.state()
        chains = [self._shown(c) for c in self.data["chains"]]
        facts = {c["id"]: self._card_facts(c) for c in chains}
        keys = {cid: json.dumps(f, ensure_ascii=False, sort_keys=True, default=str) for cid, f in facts.items()}
        for cid in list(self._card_keys):
            if keys.get(cid) != self._card_keys[cid]:
                self._drop_card(cid)
        for cid in [k[len("card:"):] for k in self.widgets if k.startswith("card:")]:
            if cid not in self._card_keys:                       # a card left by a failed build
                self._drop_card(cid)
        if self._list_tail is None or not self._list_tail.winfo_exists():
            self._list_tail = tk.Frame(self.list, bg=C["bg"], height=px(10))
        if not chains:
            if self._empty_lbl is None or not self._empty_lbl.winfo_exists():
                self._empty_lbl = tk.Label(self.list, text=t("empty"), bg=C["bg"], fg=C["muted"],
                                           font=("Segoe UI", 9), justify=tk.LEFT, wraplength=px(520))
            self._empty_lbl.configure(text=t("empty"))
        elif self._empty_lbl is not None:
            self._empty_lbl.destroy()
            self._empty_lbl = None
        for chain in chains:
            cid = chain["id"]
            if cid in self._card_keys:
                self._resync_card(cid, chain)
                self._update_card(cid, state)
                continue
            self._card(chain, state)                             # failed half way: dropped by the next render
            self._card_keys[cid] = keys[cid]
            self._card_facts_now[cid] = facts[cid]
        self._order_list([self.widgets[f"card:{c['id']}"] for c in chains if f"card:{c['id']}" in self.widgets])
        self.list.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self.canvas.yview_moveto(y)
        self._page_refresh()

    def _order_list(self, cards: list) -> None:
        """Pack the list as [empty text] + cards (data order) + the tail; re-packed only when the order differs."""
        tk = self.tk
        want = ([self._empty_lbl] if self._empty_lbl is not None else []) + cards + [self._list_tail]
        if [str(w) for w in self.list.pack_slaves()] == [str(w) for w in want]:
            return
        for w in self.list.pack_slaves():
            w.pack_forget()
        if self._empty_lbl is not None:
            self._empty_lbl.pack(anchor="w", padx=px(14), pady=px((14, 4)))
        for card in cards:
            card.pack(fill=tk.X, padx=px((10, 8)), pady=px((10, 0)))
        self._list_tail.pack(fill=tk.X)

    def _card(self, chain: dict, state: dict) -> None:
        tk = self.tk
        from tooltip import Tooltip
        cid = chain["id"]
        lit = self.highlight == cid
        card = tk.Frame(self.list, bg=C["card"], highlightthickness=px(2) if lit else 1,
                        highlightbackground=C["peach"] if lit else C["control"])
        card.pack(fill=tk.X, padx=px((10, 8)), pady=px((10, 0)))
        self.widgets[f"card:{cid}"] = card
        strip = chain_strip.ChainStrip(
            card, self.view(chain, state), colors=C, scale=SCALE, bg=C["card"],
            on_add_left=lambda: self.add_hop(cid, "left"), on_add_right=lambda: self.add_hop(cid, "right"),
            on_hop_click=lambda i: self.replace_hop(cid, i), on_hop_menu=lambda i, e: self.hop_menu(cid, i, e),
            on_lock_click=lambda i: self.toggle_lock(cid, i),
            on_rename=lambda name: self.rename(cid, name), on_nested_click=lambda other: self.focus_chain(other),
            on_globe_click=lambda i: self.globe_check(cid, i),
            on_hop_remove=None if chains_model.is_service(chain) else (lambda i: self.ask_remove_hop(cid, i)))
        strip.pack(fill=tk.X, pady=px((4, 4)))
        for (ccid, index), st in self.checks.items():     # a check still running / red survives a rebuild
            if ccid == cid:
                strip.show_check(index, st)
        self.strips[cid] = strip
        self.widgets[f"strip:{cid}"] = strip
        if chains_model.is_service(chain):          # On-Bridge of a node: made and changed from the Overview
            text = t("service", name=self.node_title(chain.get("node", "")))
            lbl = tk.Label(strip.head, text=text, bg=C["card"], fg=C["peach"], font=("Segoe UI", 9), anchor="w")
            lbl.pack(side=tk.LEFT, padx=px((14, 6)), fill=tk.X, expand=True)
            Tooltip(lbl, lambda: t("service_tip"))
            self.widgets[f"service:{cid}"] = lbl
        if chains_model.is_system_tun(chain):       # the main node (System TUN): always first, never deleted
            lbl = tk.Label(strip.head, text=t("system_tun", port=int(chain.get("port") or 0)), bg=C["card"],
                           fg=C["peach"], font=("Segoe UI", 9, "bold"), anchor="w")
            lbl.pack(side=tk.LEFT, padx=px((14, 6)), fill=tk.X, expand=True)
            Tooltip(lbl, lambda: t("system_tun_tip"))
            self.widgets[f"system_tun:{cid}"] = lbl
            # the direct set "Главный узел - прямые": re-probe now (the host does it; also every 30 min / new network)
            rd = self._button(strip.head_extra, t("direct_refresh"), C["peach"], self.refresh_direct, font=9, pad=6,
                              tip=self.direct_tip)
            rd.pack(side=tk.LEFT, padx=px(2))
            self.widgets[f"direct_refresh:{cid}"] = rd
        who = bound_label(self.apps, cid)           # the programs bound to the chain now, not the stored "owner"
        if who:
            lbl = tk.Label(strip.head, text=t("owner", who=who), bg=C["card"], fg=C["subtext"], font=("Segoe UI", 9),
                           anchor="w")
            lbl.pack(side=tk.LEFT, padx=px((14, 6)), fill=tk.X, expand=True)    # a narrow window cuts its end
            Tooltip(lbl, t("owner", who=", ".join(bound_apps(self.apps, cid))))
            self.widgets[f"owner:{cid}"] = lbl
        bar = strip.head_extra
        port = int(chain.get("port") or 0)
        lbl_port = tk.Label(bar, text=t("port", port=port) if port else t("port_none"), bg=C["card"],
                            fg=C["teal"] if port else C["muted"], font=("Segoe UI", 9, "bold"))
        lbl_port.pack(side=tk.LEFT, padx=px((0, 8)))
        Tooltip(lbl_port, (lambda: t("port_tip", port=port, http=chains_model.http_port(port))) if port
                else (lambda: t("port_none_tip")))
        self.widgets[f"port:{cid}"] = lbl_port
        run = self._button(bar, "", C["green"], lambda: self.toggle_run(cid), font=9, pad=7)
        run.pack(side=tk.LEFT, padx=px(2))
        self.widgets[f"run:{cid}"] = run
        Tooltip(run, lambda: t("stop_tip") if self.watcher.is_running(cid) else t("start_tip"))
        # the chain's own Chrome instance (SYSTEM_PROFILE_SPEC.md 19.5): Chrome<Chain N> through the chain port
        chrome = self._button(bar, t("chrome"), C["blue"], lambda: self.open_chrome(cid), font=9, pad=6,
                              tip=lambda: t("chrome_tip", n=cid.split("-")[-1]))
        chrome.pack(side=tk.LEFT, padx=px(2))
        self.widgets[f"chrome:{cid}"] = chrome
        var = tk.BooleanVar(master=self.root, value=bool(chain.get("auto")))
        cb = tk.Checkbutton(bar, text=t("auto"), variable=var, command=lambda: self.set_auto(cid, var.get()),
                            bg=C["card"], fg=C["subtext"], activebackground=C["card"], activeforeground=C["text"],
                            selectcolor=C["control"], font=("Segoe UI", 9), bd=0, highlightthickness=0)
        cb.var = var
        cb.pack(side=tk.LEFT, padx=px((6, 2)))
        Tooltip(cb, lambda: t("auto_tip"))
        self.widgets[f"auto:{cid}"] = cb
        if not chains_model.is_system_tun(chain):    # "Напрямую, мимо TUN" (System TUN addendum 16.11.2026)
            bvar = tk.BooleanVar(master=self.root, value=chains_model.tun_bypass(chain))
            bcb = tk.Checkbutton(bar, text=t("tun_bypass"), variable=bvar,
                                 command=lambda: self.set_tun_bypass(cid, bvar.get()),
                                 bg=C["card"], fg=C["teal"] if bvar.get() else C["subtext"], activebackground=C["card"],
                                 activeforeground=C["text"], selectcolor=C["control"], font=("Segoe UI", 9), bd=0,
                                 highlightthickness=0)
            bcb.var = bvar
            bcb.pack(side=tk.LEFT, padx=px((6, 2)))
            Tooltip(bcb, lambda: t("tun_bypass_tip") if chains_model.system_tun_on() else t("tun_bypass_off_tip"))
            self.widgets[f"tun_bypass:{cid}"] = bcb
        chk = self._button(bar, t("check"), C["teal"], lambda: self.check(cid), font=9, pad=6,
                           tip=lambda: t("check_tip"))
        chk.pack(side=tk.LEFT, padx=px(2))
        self.widgets[f"check:{cid}"] = chk
        cp = self._button(bar, t("copy"), C["purple"], lambda: self.copy_chain(cid), font=9, pad=6,
                          tip=lambda: t("copy_tip"))
        cp.pack(side=tk.LEFT, padx=px(2))
        self.widgets[f"copy:{cid}"] = cp
        if not chains_model.is_service(chain):       # a service On-Bridge chain is made from the Overview only
            # "+ App.exe": the page of the programs going through this chain (13.11.2026)
            n_apps = self._apps_count(cid)
            capps = self._button(bar, t("capps_btn_n", n=n_apps) if n_apps else t("capps_btn"), C["green"],
                                 lambda: self.open_chain_apps(cid), font=9, pad=6,
                                 tip=lambda: t("capps_btn_tip", n=self._apps_count(cid)))
            capps.pack(side=tk.LEFT, padx=px(2))
            self.widgets[f"capps:{cid}"] = capps
        # failover sub-chains (15.8 C): the units under the picture, "＋ Сабцепочка" at the foot of the card
        # (decision of the user 10.11.2026): every sub-chain - a mini strip of its own hops, editable as the big one
        if chains_failover.has_subs(chain):
            panel = chains_subs_ui.UnitsPanel(
                card, C, px, self._button, lambda uid: self.remove_sub(cid, uid),
                unit_view=lambda uid: self.unit_view(cid, uid),
                on_hop_click=lambda uid, i: self.unit_hop_click(cid, uid, i),
                on_hop_menu=lambda uid, i, e: self.unit_hop_menu(cid, uid, i, e),
                main_parent=strip.total, scale=SCALE)
            panel.pack(fill=tk.X, pady=px((0, 2)))
            panel.update(chains_subs_ui.unit_rows(chain, state.get(cid), self.node_title),
                         chains_subs_ui.subs_hint(chain))
            self.units_panels[cid] = panel
            self.widgets[f"units:{cid}"] = panel
        foot = tk.Frame(card, bg=C["card"])
        foot.pack(fill=tk.X, padx=px((14, 6)), pady=px((0, 6)))
        can, text = chains_subs_ui.add_state(chain, self.nodes or [], self.apps)
        sub = self._button(foot, t("sub_add"), C["peach"] if can else C["muted"], lambda: self.add_sub(cid), font=8,
                           pad=5, tip=(lambda: t("sub_add_tip")) if can
                           else (lambda: text))
        sub.pack(side=tk.LEFT)
        self.widgets[f"sub_add:{cid}"] = sub
        # "Стандартная отказоустойчивость (3 цепи)": on - apply_standard, off - clear_standard (asked)
        std_on, std_why = chains_subs_ui.standard_state(chain, self.nodes or [], self.apps)
        n_std = chains_subs_ui.standard_units()
        std_var = tk.BooleanVar(master=self.root, value=std_on)
        std = tk.Checkbutton(foot, text=t("std_toggle", n=n_std), variable=std_var,
                             command=lambda: self.toggle_standard(cid, bool(std_var.get())),
                             bg=C["card"], fg=C["subtext"] if std_on or not std_why else C["muted"],
                             activebackground=C["card"], activeforeground=C["text"], selectcolor=C["control"],
                             font=("Segoe UI", 8), bd=0, highlightthickness=0)
        std.var = std_var
        std.pack(side=tk.LEFT, padx=px((10, 0)))
        Tooltip(std, (lambda: t("std_tip", n=n_std)) if std_on or not std_why
                else (lambda: t("std_no", why=std_why)))
        self.widgets[f"std:{cid}"] = std
        if self.select_mode:                        # "Выбор": the check of the card left of its globe
            sel_var = tk.BooleanVar(master=self.root, value=cid in self.selected)
            sel = tk.Checkbutton(strip.head, variable=sel_var, command=lambda: self.select_chain(cid, sel_var.get()),
                                 bg=C["card"], activebackground=C["card"], selectcolor=C["control"], bd=0,
                                 highlightthickness=0)
            sel.var = sel_var
            sel.pack(side=tk.LEFT, padx=px((0, 4)), before=strip.lbl_globe.widget)
            Tooltip(sel, lambda: t("select_card_tip"))
            self.widgets[f"select:{cid}"] = sel
        rm = self._button(bar, t("delete"), C["red"], lambda: self.delete(cid), font=9, pad=6,
                          tip=lambda: t("delete_tip"))
        rm.pack(side=tk.LEFT, padx=px((2, 0)))
        self.widgets[f"delete:{cid}"] = rm
        self._paint_run(cid)

    def _paint_run(self, cid: str) -> None:
        b = self.widgets.get(f"run:{cid}")
        if b is None:
            return
        up = self.watcher.is_running(cid)
        b.configure(text=t("stop") if up else t("start"), fg=C["red"] if up else C["green"])

    def update_states(self) -> None:
        """The Watcher wrote a check: globes, totals and start / stop are redrawn in place (no rebuild)."""
        state = self.state()
        for cid in list(self.strips):
            self._update_card(cid, state)

    def _update_card(self, cid: str, state: dict) -> None:
        strip = self.strips.get(cid)
        chain = self._shown(self.chain(cid))
        if strip is None or chain is None:
            return
        try:
            strip.update_view(self.view(chain, state))
            panel = self.units_panels.get(cid)
            if panel is not None:
                panel.update(chains_subs_ui.unit_rows(chain, state.get(cid), self.node_title),
                             chains_subs_ui.subs_hint(chain))
        except self.tk.TclError:
            return
        self._paint_run(cid)

    # ── failover sub-chains (SYSTEM_PROFILE_SPEC.md 15.8 C) ──
    def _busy_bridges(self, cid: str) -> set:
        """The bridges the running chains / units of OTHER owners hold now (chains_units.BridgeClaims): a new sub
        never takes one (17.11.2026). The chain's own units are excluded by free_bridge itself."""
        claims = getattr(self.watcher, "bridges", None)
        try:
            if claims is None:
                return set()
            resv = claims.reservations() if hasattr(claims, "reservations") else {}
            return {s for s, (c, _u) in list(claims.snapshot().items()) + list(resv.items()) if c != cid}
        except Exception:
            return set()

    def add_sub(self, cid: str) -> Optional[dict]:
        """"＋ Сабцепочка": a copy of the chain with its own bridge (chains_failover.add_sub; no limit); the
        Watcher starts it on its own ports. The reason in the status line when it is not possible."""
        chain = self.chain(cid)
        if chain is None:
            return None
        try:
            sub = chains_failover.add_sub(chain, self.nodes or [], self.apps, self.data, busy=self._busy_bridges(cid))
        except ValueError as e:
            self.status(t("sub_failed", error=e))
            return None
        self.commit()
        self.status(t("sub_added", bridge=self.node_title(sub.get("ref", ""))))
        return sub

    def remove_sub(self, cid: str, uid: str, ask: Optional[Callable[[str], bool]] = None) -> bool:
        """"✕" on a sub-chain row (asked): the main unit cannot be removed; the last sub gone - a plain chain."""
        chain = self.chain(cid)
        units = chains_failover.units(chain)
        k = next((i for i, u in enumerate(units) if u["id"] == uid), None)
        if chain is None or k is None or units[k]["main"]:
            return False
        if not self._ask(ask, t("ask_remove_sub", n=k, bridge=self.node_title(units[k]["ref"]),
                                name=chain.get("name") or cid)):
            return False
        if not chains_failover.remove_sub(chain, uid):
            return False
        self.commit()
        self.status(t("sub_removed"))
        return True

    # ── the mini strips of the units: their hops editable (decision of the user 10.11.2026) ──
    def unit_view(self, cid: str, uid: str) -> Optional[chain_strip.ChainView]:
        """The mini strip of unit `uid`: unit_chain (hop 1 - the unit's own) with the unit's last probe."""
        chain = self._shown(self.chain(cid))
        if chain is None:
            return None
        return chains_subs_ui.unit_view(chain, uid, self.state().get(cid), self.nodes or [], self.apps, self.data)

    def _shown(self, chain: Optional[dict]) -> Optional[dict]:
        """The chain as stored: while a unit editor is open its copy stands in self.data - the cards show the chain."""
        ctx = self._unit_ctx
        if chain is not None and chain.get("__unit__") and ctx is not None and ctx["cid"] == chain.get("id"):
            return ctx["chain"]
        return chain

    def _unit_n(self, chain: Optional[dict], uid: str) -> int:
        return next((k for k, u in enumerate(chains_failover.units(chain)) if u["id"] == uid), 0)

    def _in_unit(self, cid: str, uid: str, fn: Callable[[], Any]) -> Any:
        """Run an editor of hop 1 (fn: replace_hop / hop_menu / choose_sets / edit_auto ... with index 0) on unit
        `uid`: the unit's copy of the chain (chains_failover.unit_chain - hops[0] is the unit's hop 1; the pool,
        sets and candidates are counted by it) stands in self.data in place of the chain while fn runs; commit()
        writes hop 1 of the copy back with chains_failover.set_unit_hop (ValueError -> the status line); without a
        commit the chain comes back as it was. The main unit - the chain itself."""
        chain = self.chain(cid)
        if chain is None or chains_failover.unit_of(chain, uid) is None:
            return None
        if chains_failover.unit_of(chain, uid)["main"] or self._unit_ctx is not None:
            return fn()
        try:
            probe = chains_subs_ui.unit_chain(chain, uid)
        except (ValueError, KeyError) as e:
            self.status(t("unit_hop_error", error=e))
            return None
        n = self._unit_n(chain, uid)
        ctx = {"cid": cid, "uid": uid, "n": n, "chain": chain, "done": False, "error": ""}
        self._unit_install(ctx, probe)
        self._unit_ctx, note = ctx, self._title_note
        self._title_note = t("unit_hop_note", n=n)
        try:
            got = fn()
            return None if ctx["error"] else got
        finally:
            self._unit_ctx, self._title_note = None, note
            if not ctx["done"]:
                self._unit_restore(ctx)
            if ctx["error"]:
                self.status(ctx["error"])

    def _unit_index(self, cid: str) -> Optional[int]:
        return next((k for k, c in enumerate(self.data.get("chains") or []) if c.get("id") == cid), None)

    def _unit_install(self, ctx: dict, probe: dict) -> None:
        k = self._unit_index(ctx["cid"])
        if k is not None:
            probe = dict(probe)
            probe["__unit__"] = ctx["uid"]           # the copy, never stored (taken out before every save)
            self.data["chains"][k] = probe

    def _unit_restore(self, ctx: dict) -> Optional[dict]:
        """The chain back in place of the unit's copy; returns the copy (None - it is not there any more)."""
        k = self._unit_index(ctx["cid"])
        if k is None or self.data["chains"][k].get("__unit__") != ctx["uid"]:
            return None
        probe = self.data["chains"][k]
        self.data["chains"][k] = ctx["chain"]
        return probe

    def _unit_reinstall(self) -> None:
        """reload() while a unit editor is open: the new data's chain becomes the base, its unit copy stands in."""
        ctx = self._unit_ctx
        if ctx is None or ctx["done"]:
            return
        chain = self.chain(ctx["cid"])
        if chain is None or chain.get("__unit__"):
            return
        try:
            probe = chains_subs_ui.unit_chain(chain, ctx["uid"])
        except (ValueError, KeyError):
            return
        ctx["chain"] = chain
        self._unit_install(ctx, probe)

    def _unit_writeback(self) -> bool:
        """commit() of a unit editor: hop 1 of the unit's copy -> set_unit_hop of the chain. False - refused (the
        reason in the status line, nothing changed)."""
        ctx = self._unit_ctx
        if ctx is None or ctx["done"]:
            return True
        ctx["done"] = True
        probe = self._unit_restore(ctx)
        if probe is None or not probe.get("hops"):
            return True
        hop = copy.deepcopy(probe["hops"][0])
        try:
            chains_subs_ui.set_unit_hop(ctx["chain"], ctx["uid"], hop)
        except (ValueError, KeyError, IndexError) as e:
            ctx["error"] = t("unit_hop_error", error=str(e).strip("'"))
            self.status(ctx["error"])
            return False
        return True

    def unit_hop_click(self, cid: str, uid: str, index: int, pick=None) -> bool:
        """A click on a hop of the mini strip of a sub-chain: hop 1 - the editor of hop 1 of THAT unit (the same
        picker as the big strip, the edit goes to set_unit_hop); hops 2..N - the editor of the shared hop of the
        chain ("общее звено всех единиц" in the title)."""
        if index == 0:
            return bool(self._in_unit(cid, uid, lambda: self.replace_hop(cid, 0, pick=pick)))
        note, self._title_note = self._title_note, t("shared_hop_note")
        try:
            return self.replace_hop(cid, index, pick=pick)
        finally:
            self._title_note = note

    def unit_hop_menu(self, cid: str, uid: str, index: int, event=None, popup: bool = True):
        """The right click menu of a hop of a mini strip: hop 1 - the menu of hop 1 of the unit (every item runs on the
        unit, "◀ / ▶ / ✕" off - the place of the unit's own bridge does not move), hops 2..N - the menu of the shared
        hop. The first line says which hop it is."""
        tk = self.tk
        if index == 0:
            menu = self._in_unit(cid, uid, lambda: self.hop_menu(cid, 0, None, popup=False))
            if menu is None:
                return None
            self._wrap_menu(menu, lambda fn: self._in_unit(cid, uid, fn))
            for label in (t("menu_left"), t("menu_right"), t("menu_remove")):
                k = _menu_find(menu, label)
                if k is not None:
                    menu.entryconfigure(k, state=tk.DISABLED)
            head = t("unit_hop_note", n=self._unit_n(self.chain(cid), uid))
        else:
            menu = self.hop_menu(cid, index, None, popup=False)
            if menu is None:
                return None
            head = t("shared_hop_note")
        menu.insert_command(0, label=head, state=tk.DISABLED)
        menu.insert_separator(1)
        if popup and event is not None:
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
        return menu

    def _wrap_menu(self, menu, around: Callable[[Callable[[], Any]], Any]) -> None:
        """Every command of the menu (and its cascades) runs inside `around` (the unit editor)."""
        end = menu.index("end")
        for k in range(0 if end is None else end + 1):
            kind = menu.type(k)
            if kind == "cascade":
                sub = menu.entrycget(k, "menu")
                if sub:
                    self._wrap_menu(menu.nametowidget(sub), around)
            elif kind in ("command", "radiobutton", "checkbutton"):
                cmd = str(menu.entrycget(k, "command") or "")
                if cmd:
                    menu.entryconfigure(k, command=lambda c=cmd: around(lambda: self.root.tk.call(c)))

    def _note(self, title: str) -> str:
        return f"{title} · {self._title_note}" if self._title_note else title

    # ── "Стандартная отказоустойчивость (3 цепи)" (decision of the user 10.11.2026) ──
    def toggle_standard(self, cid: str, on: bool, ask: Optional[Callable[[str], bool]] = None) -> bool:
        """On: chains_failover.apply_standard (up to STANDARD_UNITS units; ValueError -> the status line). Off:
        "Удалить все сабцепочки?" -> chains_failover.clear_standard."""
        chain = self.chain(cid)
        if chain is None:
            return False
        name = chain.get("name") or cid
        if on:
            why = chains_subs_ui.standard_state(chain, self.nodes or [], self.apps)[1]
            if why:
                self.status(t("std_no", why=why))
                self.render()
                return False
            try:
                made = chains_failover.apply_standard(self.data, chain, self.nodes or [], self.apps,
                                                      busy=self._busy_bridges(cid))
            except ValueError as e:
                self.status(t("std_failed", name=name, error=e))
                self.render()                         # the check goes back
                return False
            self.commit()
            n = max(0, len(chains_failover.units(self.chain(cid) or chain)) - 1) or len(made or [])
            self.status(t("std_on", name=name, n=n))
            return True
        if not self._ask(ask, t("ask_std_off", name=name)):
            self.render()
            return False
        chains_failover.clear_standard(chain)
        self.commit()
        self.status(t("std_off", name=name))
        return True

    # ── "Выбор": several chains at once (decision of the user 10.11.2026) ──
    def set_select_mode(self, on: bool) -> None:
        """On: a check on every card, "Выделить цепочки SystemProfile" and "Включить Стандарт. отказоустойчивость"
        right of "Выбор". Off: the selection is dropped, the buttons and the checks go."""
        tk = self.tk
        self.select_mode = bool(on)
        if bool(self.select_var.get()) != self.select_mode:
            self.select_var.set(self.select_mode)
        if not self.select_mode:
            self.selected = []
            self.btn_select_sp.pack_forget()
            self.btn_select_std.pack_forget()
        else:
            self.btn_select_sp.pack(side=tk.LEFT, padx=px(2), pady=px(8), after=self.cb_select)
            self.btn_select_std.pack(side=tk.LEFT, padx=px(2), pady=px(8), after=self.btn_select_sp)
        self._paint_select()
        self.render()

    def _paint_select(self) -> None:
        self.btn_select_std.configure(fg=C["peach"] if self.selected else C["muted"])

    def select_chain(self, cid: str, on: bool) -> None:
        ids = [c["id"] for c in self.data["chains"]]
        want = set(self.selected) | {cid} if on else set(self.selected) - {cid}
        self.selected = [x for x in ids if x in want]
        self._paint_select()

    def select_system_profile(self) -> list:
        """"Выделить цепочки SystemProfile": chains_model.system_profile_chains are checked (added to the
        selection)."""
        try:
            sp = set(chains_model.system_profile_chains(self.data, self.nodes or [], self.apps))
        except (AttributeError, ValueError, KeyError) as e:
            self.status(str(e))
            return []
        ids = [c["id"] for c in self.data["chains"]]
        want = set(self.selected) | sp
        self.selected = [x for x in ids if x in want]
        self._paint_select()
        self.render()
        self.status(t("select_sp_done", n=len([x for x in ids if x in sp])))
        return list(self.selected)

    def standard_selected(self) -> dict:
        """"Включить Стандарт. отказоустойчивость": apply_standard for every selected chain; the status line - how
        many were turned on, where, and where not and why. {"ok": [id], "skip": [id], "fail": [(id, reason)]}."""
        out: dict = {"ok": [], "skip": [], "fail": []}
        if not self.selected:
            self.status(t("select_none"))
            return out
        names = {}
        for cid in list(self.selected):
            chain = self.chain(cid)
            if chain is None:
                continue
            names[cid] = chain.get("name") or cid
            if chains_subs_ui.standard_state(chain, self.nodes or [], self.apps)[0]:
                out["skip"].append(cid)
                continue
            snapshot = copy.deepcopy(chain)
            try:
                chains_failover.apply_standard(self.data, chain, self.nodes or [], self.apps,
                                               busy=self._busy_bridges(cid))
            except ValueError as e:
                chain.clear()
                chain.update(snapshot)
                out["fail"].append((cid, str(e)))
                continue
            out["ok"].append(cid)
        if out["ok"]:
            self.commit()
        else:
            self.render()
        parts = [t("select_std_done", ok=len(out["ok"]), all=len(names))]
        if out["ok"]:
            parts.append(t("select_std_where", names=", ".join(names[x] for x in out["ok"])))
        if out["skip"]:
            parts.append(t("select_std_skip", names=", ".join(names[x] for x in out["skip"])))
        if out["fail"]:
            parts.append(t("select_std_fail", items="; ".join(f"{names[x]} - {why}" for x, why in out["fail"])))
        self.status(" · ".join(parts))
        return out

    # ── ⚙ the settings of the window ──
    def failover_names(self) -> str:
        try:
            ids = chains_model.failover_sets(self.data)
        except (AttributeError, ValueError, KeyError):
            ids = []
        return self._sets_names(ids)

    def choose_failover_sets(self, choose=None, parent=None) -> Optional[list]:
        """The SetsChooser of the "Bridge отказоустойчивости" sets (the active ones checked)."""
        nodes = self.nodes or []
        try:
            selected = list(chains_model.failover_sets(self.data))
        except (AttributeError, ValueError, KeyError):
            selected = []
        kw = dict(selected=selected, size=lambda sid: chains_model.set_size(self.data, sid, nodes),
                  union=lambda ids: len(chains_model.set_union(self.data, ids, nodes)), colors=C,
                  title=t("fo_sets_title"), scale=SCALE, hint=t("fo_sets_hint"),
                  on_new=lambda kinds: self.create_set(kinds, parent=parent))
        groups = chains_model.sets_by_type(self.data, nodes)
        if choose is None:
            return chains_picker.pick_sets(parent or self.root, groups, **kw)
        return choose(parent or self.root, groups, **kw)

    def save_failover_sets(self, ids: list) -> str:
        """chains_model.set_failover_sets + commit; "" - saved, else the reason (nothing changed)."""
        snapshot = copy.deepcopy(self.data)
        try:
            chains_model.set_failover_sets(self.data, list(ids))
        except ValueError as e:
            self.data = snapshot
            return t("fo_sets_error", error=e)
        self.commit()
        self.status(t("fo_sets_saved", names=self.failover_names()))
        return ""

    def open_settings(self, show: bool = True, choose=None, factory=None):
        """⚙ -> the modal "Настройки цепочек" (chains_picker.ChainsSettings); show=False - only built (tests)."""
        factory = factory or chains_picker.ChainsSettings
        holder: dict = {}
        dlg = factory(self.root, self.failover_names,
                      on_choose=lambda: self.choose_failover_sets(choose, parent=getattr(holder.get("d"), "win", None)),
                      on_save=self.save_failover_sets, colors=C, scale=SCALE,
                      on_dedupe=lambda: self.dedupe_awg(parent=getattr(holder.get("d"), "win", None)))
        holder["d"] = dlg
        self.settings_dialog = dlg
        if show:
            dlg.show()
        return dlg

    # ── copies of one WireGuard / AmneziaWG key (⚙ "Удалить копии AmneziaWG", 11.11.2026) ──
    def dedupe_awg(self, ask: Optional[Callable[[str], bool]] = None, parent=None) -> dict:
        """Proxies sharing one private key (NODE_LIST "key_hash") knock each other off: keep one per key
        (chains_model.key_copies), ask, move every reference of the copies to the keeper ("chains" + "apps"), then
        NODE_DELETE the copies in a thread; the result goes to the status line. Returns {"ok", "text", ...}."""
        plan = chains_model.key_copies(self.nodes or [], self.data, self.apps)
        if not plan:
            self.status(t("dd_none"))
            return {"ok": True, "plan": [], "text": t("dd_none")}
        drop = [sid for g in plan for sid in g["drop"]]
        text = dedupe_text(plan)
        if ask is None:
            from tkinter import messagebox
            if not messagebox.askyesno(t("dd_head"), text, parent=parent or self.root):
                return {"ok": False, "cancelled": True, "text": ""}
        elif not ask(text):
            return {"ok": False, "cancelled": True, "text": ""}
        mapping = chains_model.copies_mapping(plan)
        refs = chains_model.replace_node_refs(self.data, mapping)
        app_refs = self._replace_app_refs(mapping)
        if refs or app_refs:
            self.commit()                        # store + REFRESH to the host and the mod apps
        log(f"dedupe: groups {len(plan)}, delete {len(drop)}, chain refs {refs}, app refs {app_refs}")
        fn = getattr(self.host, "node_delete", None)

        def work():
            res = fn(list(drop)) if callable(fn) else None
            self._ui(lambda: self._dedupe_done(res, len(drop)))
        running = t("dd_running", n=len(drop))
        self.status(running)
        self._bg(work, "chains-dedupe")
        return {"ok": True, "plan": plan, "refs": refs, "app_refs": app_refs, "text": running}

    def _replace_app_refs(self, mapping: dict) -> int:
        """The copies in settings "apps" -> their keepers (fresh from settings.json; stored only on a change)."""
        apps = load_apps()
        if not isinstance(apps, dict):
            return 0
        n = chains_model.replace_app_refs(apps, mapping)
        if n:
            try:
                import apps_model
                self.apps = apps_model.save(apps)
                self._apps_json = _dump(self.apps)
            except Exception as e:
                log(f"dedupe apps: {type(e).__name__}: {e}")
                return 0
        return n

    def _dedupe_done(self, res: Optional[dict], n: int) -> None:
        """Tk thread: the NODE_DELETE reply -> the status line, NODE_LIST again."""
        if res is None or (isinstance(res, dict) and res.get("old")):
            text = t("dd_old_host")
        elif not isinstance(res, dict) or not res.get("ok"):
            text = t("dd_failed", error=str((res or {}).get("error") or "?")[:120])
        else:
            deleted = list(res.get("deleted") or [])
            refused = [r for r in res.get("refused") or [] if isinstance(r, dict)]
            text = t("dd_done", n=len(deleted))
            if refused:
                items = ", ".join(f"{self.node_title(str(r.get('sid') or ''))}: {str(r.get('reason') or '?')[:60]}"
                                  for r in refused[:DEDUPE_REFUSED_SHOWN])
                if len(refused) > DEDUPE_REFUSED_SHOWN:
                    items += t("dd_names_more", n=len(refused) - DEDUPE_REFUSED_SHOWN)
                text += t("dd_refused", n=len(refused), items=items)
        log(f"dedupe: asked {n}, {text}")
        self.status(text)
        self.refresh_once()

    # ── editing ──
    def _pick(self, pick, hops: list, index: int, mode: str, title: str, current: Optional[dict] = None,
              **kw):
        pick = pick or chains_picker.pick
        return pick(self.root, hops, index, mode, self.nodes or [], self.apps, colors=C, title=self._note(title),
                    scale=SCALE, current=current, **kw)

    def new_chain(self, pick: Optional[Callable[..., Optional[dict]]] = None, first=None, choose=None,
                  ask: Optional[Callable[[str], bool]] = None) -> Optional[dict]:
        """"+ Новая цепочка": first "Что поставить в звено?" (one proxy - HopPicker; favorites sets -
        SetsChooser). `first` - "proxy" / "sets" / a callable instead of the modal (an old caller passing only
        `pick` means one proxy); `choose` - instead of chains_picker.pick_sets; `ask` - the reserve question."""
        if first is None and pick is not None:
            first = KIND_PROXY
        kind = self._first_kind(first, t("kind_title_new"))
        if kind is None:
            return None
        if kind == KIND_SETS:
            return self._new_chain_sets(choose, ask)
        hop = self._pick(pick, [], 0, "insert", t("pick_title_new"))
        if hop is None:
            return None
        chain = chains_model.new_chain(self.data, hops=[hop], nodes=self.nodes or [], apps_data=self.apps)
        self.commit()
        self.status(t("created", name=chain["name"]))
        self.focus_chain(chain["id"], show=False)
        return chain

    def rename(self, cid: str, name: str) -> None:
        try:
            chains_model.rename(self.data, cid, name)
        except (KeyError, ValueError):
            self.render()
            return
        self.commit()

    def set_auto(self, cid: str, on: bool) -> None:
        chain = self.chain(cid)
        if chain is not None and bool(chain.get("auto")) != bool(on):
            chain["auto"] = bool(on)
            self.commit()

    def set_tun_bypass(self, cid: str, on: bool) -> bool:
        """"↗ мимо TUN" of a chain (chains_model.set_tun_bypass): the host restarts its nodes with the new binding
        (gui VlessApp._system_tun_tick). False - refused (the main node / no chain)."""
        chain = self.chain(cid)
        if chain is None or chains_model.tun_bypass(chain) == bool(on):
            return False
        try:
            chains_model.set_tun_bypass(self.data, cid, bool(on))
        except (KeyError, ValueError) as e:
            self.status(str(e))
            return False
        self.commit()
        self.status(t("tun_bypass_on" if on else "tun_bypass_off", name=chain.get("name") or cid))
        return True

    def toggle_run(self, cid: str) -> None:
        if self.watcher.is_running(cid):
            self.stop_chain(cid)
        else:
            self.start_chain(cid)

    def start_chain(self, cid: str) -> None:
        self.watcher.manual_start(cid)

    def open_chrome(self, cid: str, launch=None, ensure=None, wait_s: float = CHROME_WAIT_S) -> bool:
        """"◎ Chrome": the chain's own Chrome instance (chrome_launch.launch_chain: user-data-dir Chain<N>, the chain
        port read now, IP check + toast). A stopped chain is started by hand first and waited for (<= wait_s).
        The bat / shortcuts of the instance are made when missing (ensure_chain_instance). In a thread."""
        chain = self.chain(cid)
        if chain is None:
            return False
        import chrome_launch
        launch = launch or chrome_launch.launch_chain
        ensure = ensure or chrome_launch.ensure_chain_instance
        name = chain.get("name") or cid
        if not self.watcher.is_running(cid):
            self.start_chain(cid)
        self.status(t("chrome_opening", name=name))

        def work():
            try:
                ensure(cid)
            except Exception as e:                   # no shortcut is no reason to refuse Chrome
                log(f"chrome instance {cid}: {e}")
            deadline = time.monotonic() + wait_s
            while not self.watcher.is_running(cid) and time.monotonic() < deadline:
                time.sleep(0.5)
            try:
                text = launch(cid)
            except chrome_launch.ChromeLaunchError as e:
                err = str(e)
                if "проверка IP" not in err:            # the IP check toasts by itself
                    chrome_launch.toast_failure(f"Chrome ⛓ {name}", err)
                self._ui(lambda: self.status(t("chrome_failed", error=err)))
                return
            except Exception as e:
                err = str(e) or type(e).__name__
                self._ui(lambda: self.status(t("chrome_failed", error=err)))
                return
            self._ui(lambda: self.status(t("chrome_done", text=text)))
        self._bg(work, "chains-chrome")
        return True

    def stop_chain(self, cid: str) -> None:
        def work():
            self.watcher.manual_stop(cid)
            self._ui(self.update_states)
        self._bg(work, "chains-stop")

    def check(self, cid: str) -> None:
        self.watcher.check(cid)

    def check_all(self) -> None:
        self.watcher.check()

    def globe_check(self, cid: str, index: int, thread=None) -> bool:
        """A click on a globe: the manual check of hop `index` (-1 - the whole chain) in a thread
        (Watcher.check_hop); the wheel while it runs, then green, or red for 2 s. False - it runs already."""
        def show(state: str) -> None:
            if state == "idle":
                self.checks.pop((cid, index), None)
            else:
                self.checks[(cid, index)] = state
            strip = self.strips.get(cid)
            if strip is not None:
                try:
                    strip.show_check(index, state)
                except self.tk.TclError:
                    pass
        return globe_check.run_check(self.root, lambda: self.watcher.check_hop(cid, index), show,
                                     key=("chains", cid, index), thread=thread)

    def _ask(self, ask: Optional[Callable[[str], bool]], text: str) -> bool:
        if ask is None:
            from tkinter import messagebox
            return messagebox.askyesno(t("err_title"), text, parent=self.root)
        return ask(text)

    def delete(self, cid: str, ask: Optional[Callable[[str], bool]] = None) -> bool:
        chain = self.chain(cid)
        if chain is None:
            return False
        if chains_model.is_system_tun(chain):        # the main node: only the option switches it off
            self.status(t("system_tun_locked"))
            return False
        users = chains_model.users(self.apps, cid)
        if chains_model.is_service(chain):
            text = t("ask_delete_service", name=chain["name"], node=self.node_title(chain.get("node", "")))
        elif users:
            text = t("ask_delete_users", name=chain["name"], users="\n".join(f"- {u}" for u in users))
        else:
            text = t("ask_delete", name=chain["name"])
        if not self._ask(ask, text):
            return False
        chains_model.remove_chain(self.data, cid)
        self.commit()
        self._bg(lambda: self.watcher.manual_stop(cid), "chains-stop")
        return True

    def add_hop(self, cid: str, side: str, pick=None, first=None, choose=None,
                ask: Optional[Callable[[str], bool]] = None) -> bool:
        """"( + )" on the left / right: first "Что поставить в звено?" (as new_chain), then one proxy (HopPicker)
        or favorites sets (SetsChooser -> _insert_sets_hop)."""
        chain = self.chain(cid)
        if chain is None:
            return False
        ok, why = chains_model.can_add(chain, side, self.nodes or [], self.apps)
        if not ok:
            self.status(why)
            return False
        hops = list(chain["hops"])
        index = 0 if side == "left" else len(hops)
        role = chains_model.role(index, len(hops) + 1)
        if first is None and pick is not None:
            first = KIND_PROXY
        kind = self._first_kind(first, t("kind_title", role=role))
        if kind is None:
            return False
        if kind == KIND_SETS:
            return self._add_hop_sets(cid, index, role, choose, ask)
        hop = self._pick(pick, hops, index, "insert", t("pick_title_insert", role=role), chain_id=cid)
        if hop is None:
            return False
        chain = self.chain(cid)                       # a reload may have run while the dialog was open
        if chain is None:
            return False
        try:
            chains_model.insert_hop(chain, index, hop)
        except ValueError as e:
            self.status(str(e))
            return False
        self.commit()
        return True

    def replace_hop(self, cid: str, index: int, pick=None) -> bool:
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return False
        if self._locked(chain, index):
            return False
        hops = list(chain["hops"])
        role = chains_model.role(index, len(hops))
        kw = {}
        type_ = chains_model.hop_type(hops[index], self.nodes or [], self.apps)
        socket = chains_model.hop_socket(hops[index])
        if type_ and hops[index].get("kind") == "proxy" and not socket:     # via the socket: any type, no filter
            kw["type_filter"] = type_                 # the hop's type is the first filter (any type may be chosen)
        hop = self._pick(pick, hops, index, "replace", t("pick_title_replace", role=role), current=hops[index],
                         chain_id=cid, **kw)
        if hop is None or (hop.get("kind"), hop.get("ref")) == (hops[index].get("kind"), hops[index].get("ref")):
            return False
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return False
        if chains_model.is_service(chain):          # the bridge chosen by hand becomes the preferred one
            ref = hop.get("ref", "")
            if ref not in chains_model.onbridge_sources(self.data, chain, self.nodes or []) and (
                    self.nodes or chains_model.bridge_source(chain["hops"][0]) == chains_model.BRIDGE_SRC_SETS):
                self.status(t("bridge_error", error=f"{self.node_title(ref)} - не из источника мостов звена"))
                return False
            chains_model.set_onbridge_pool(self.data, chain["node"], pref=ref,
                                           exclude=[s for s in chain["hops"][0].get("pool_exclude") or []
                                                    if s != ref], nodes=self.nodes or [])
        else:
            chains_model.replace_hop(chain, index, hop)
            if socket and chain["hops"][index].get("kind") == "proxy" and not chains_model.hop_socket(
                    chain["hops"][index]):
                chains_model.set_hop_socket(chain, index, True)     # the place stays "via the node's socket"
        self.commit()
        return True

    def move_hop(self, cid: str, index: int, delta: int) -> bool:
        """Swap with the neighbour when both hops may take their new places (chains_model.hop_problem)."""
        chain = self.chain(cid)
        if chain is None or self._locked(chain, -1):
            return False
        before = [dict(h) for h in chain["hops"]]
        if not chains_model.move_hop(chain, index, delta):
            return False
        for k in (index, index + delta):
            why = chains_model.hop_problem(chain["hops"], k, chain["hops"][k], self.nodes or [], self.apps,
                                             chain_id=cid) \
                if self.nodes else ""
            if why:
                chain["hops"] = before
                self.status(why)
                return False
        self.commit()
        return True

    def stop_node(self, port: int) -> None:
        """Hop menu "Остановить узел :port": the node that holds the same WireGuard key (host NODE_STOP)."""
        def work():
            reply = self.host.node_stop(port)
            ok = bool((reply or {}).get("ok"))
            self._ui(lambda: self.status(f"узел :{port} остановлен" if ok
                                         else f"узел :{port}: {(reply or {}).get('error') or 'vless2socks не ответил'}"))
            self.watcher.wake()
        self._bg(work, "chains-node-stop")

    def remove_hop(self, cid: str, index: int) -> bool:
        chain = self.chain(cid)
        if chain is None or self._locked(chain, -1):
            return False
        if self._sole_bridge(chain, index) and chains_failover.has_subs(chain):
            self.status(t("sole_bridge_subs"))      # every unit = its own bridge + the shared exit: nothing to drop
            return False
        if not chains_model.remove_hop(chain, index):
            self.status(t("last_hop"))
            return False
        self.commit()
        return True

    @staticmethod
    def _sole_bridge(chain: dict, index: int) -> bool:
        """Hop 1 of a chain of 2: the only bridge before the exit (removing it leaves the exit alone, 13.11.2026)."""
        return index == 0 and len(chain.get("hops") or []) == 2

    def ask_remove_hop(self, cid: str, index: int, ask: Optional[Callable[[str], bool]] = None) -> bool:
        """"✕" on a hop box (asked, as "✕" of a sub-chain): remove_hop. The sole bridge too - the chain keeps its
        exit alone (bridge1 via its own socket, the node leaves the chain bridge); "( + )" adds a bridge back."""
        chain = self.chain(cid)
        if chain is None or self._locked(chain, -1):
            return False
        hops = chain.get("hops") or []
        if not 0 <= index < len(hops):
            return False
        if len(hops) <= 1:
            self.status(t("last_hop"))
            return False
        if self._sole_bridge(chain, index) and chains_failover.has_subs(chain):
            self.status(t("sole_bridge_subs"))
            return False
        nodes = self.nodes or []
        title = chains_model.hop_title(hops[index], nodes, self.apps)
        name = chain.get("name") or cid
        if self._sole_bridge(chain, index):
            text = t("ask_remove_sole_bridge", title=title, name=name,
                     exit=chains_model.hop_title(hops[1], nodes, self.apps))
        else:
            text = t("ask_remove_hop", role=chains_model.role(index, len(hops)), title=title, name=name)
        if not self._ask(ask, text):
            return False
        if not self.remove_hop(cid, index):
            return False
        self.status(t("hop_removed", title=title))
        return True

    def hop_menu(self, cid: str, index: int, event=None, popup: bool = True):
        """The right click menu of a hop; popup=False - only built (tests)."""
        tk = self.tk
        chain = self.chain(cid)
        if chain is None:
            return None
        n = len(chain["hops"])
        service = chains_model.is_service(chain)      # On-Bridge of a node: only its bridge (hop 1) changes here
        on = tk.DISABLED if service else tk.NORMAL
        menu = tk.Menu(self.root, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                       disabledforeground=C["muted"])
        if service and index:
            menu.add_command(label=t("service_locked"), state=tk.DISABLED)
            menu.add_separator()
        h = chain["hops"][index]
        if not h.get("id") and self._unit_ctx is None:   # the hop service id is given on the first menu (hop 1 of
                                                         # a unit has none: it is the chain's hop 1 that has it)
            chains_model.ensure_hop_id(self.data, chain, index)
            self.commit()
            chain = self.chain(cid) or chain
            h = chain["hops"][index]
        hid = str(h.get("id") or "")
        menu.add_command(label=t("menu_hop_id", id=hid), command=lambda: self.copy_hop_id(hid))
        menu.add_separator()
        # the mode of the hop (decision of the user 09.11.2026): one proxy or several favorites sets
        node_i = chains_model.node_index(chain)             # 0 - no node hop (hop 1 may be auto-picked)
        auto_ok = h.get("kind") == "proxy" and (not node_i or index != node_i)
        socket = chains_model.hop_socket(h)
        cur_sets = chains_model.hop_sets(h)
        modes_ok = auto_ok and not service and not socket
        self.mode_var = tk.StringVar(master=self.root, value=KIND_SETS if cur_sets else KIND_PROXY)
        bridge_hop = service and index == 0
        if bridge_hop:                                # the bridge of a service chain (10.11.2026)
            self._bridge_menu(menu, cid, chain)
        else:
            menu.add_radiobutton(label=t("menu_mode_proxy"), value=KIND_PROXY, variable=self.mode_var,
                                 command=lambda: self.single_proxy(cid, index),
                                 state=tk.NORMAL if modes_ok else tk.DISABLED)
            menu.add_radiobutton(label=t("menu_mode_sets"), value=KIND_SETS, variable=self.mode_var,
                                 command=lambda: self.choose_sets(cid, index),
                                 state=tk.NORMAL if modes_ok else tk.DISABLED)
        if bridge_hop:
            pass
        elif socket:                                    # a set is of its types; via the socket - the own mixed pool
            menu.add_command(label=t("menu_set_socket"), state=tk.DISABLED)
        elif cur_sets:
            menu.add_command(label=self.sets_caption(h), state=tk.DISABLED)
        menu.add_command(label=t("menu_sets_manage"), command=self.manage_sets)
        menu.add_separator()
        menu.add_command(label=t("menu_replace"), command=lambda: self.replace_hop(cid, index),
                         state=tk.DISABLED if service and index else tk.NORMAL)
        menu.add_command(label=t("menu_left"), command=lambda: self.move_hop(cid, index, -1),
                         state=on if index > 0 else tk.DISABLED)
        menu.add_command(label=t("menu_right"), command=lambda: self.move_hop(cid, index, 1),
                         state=on if index < n - 1 else tk.DISABLED)
        proxy = h.get("kind") == "proxy"
        nodes = self.nodes or []
        type_ = chains_model.hop_type(h, nodes, self.apps)
        # 🔌 via the node's own socket (09.11.2026): hops 2..N of an ordinary chain; the node keeps its own route
        self.socket_var = tk.BooleanVar(master=self.root, value=socket)
        socket_ok = proxy and index >= 1 and not service
        menu.add_checkbutton(label=t("menu_socket"), variable=self.socket_var, onvalue=True, offvalue=False,
                             command=lambda: self.toggle_socket(cid, index, bool(self.socket_var.get())),
                             state=tk.NORMAL if socket_ok else tk.DISABLED)
        # ⚡ fastest by ping / 🛡 reserved exit (09.11.2026); reserve and socket exclude each other (the model drops
        # the other flag when one is turned on)
        reserve = chains_model.hop_reserve(h)
        self.fast_var = tk.BooleanVar(master=self.root, value=bool(h.get("fast") is True))
        menu.add_checkbutton(label=t("menu_fast"), variable=self.fast_var, onvalue=True, offvalue=False,
                             command=lambda: self.toggle_fast(cid, index, bool(self.fast_var.get())),
                             state=tk.NORMAL if auto_ok and not (service and index) else tk.DISABLED)
        proto = str((chains_model._node(nodes, str(h.get("ref") or "")) or {}).get("proto") or "")
        self.reserve_var = tk.BooleanVar(master=self.root, value=reserve)
        reserve_ok = proxy and index >= 1 and not service and (
            reserve or not nodes or proto in chains_model.RESERVE_PROTOS)
        menu.add_checkbutton(label=t("menu_reserve"), variable=self.reserve_var, onvalue=True, offvalue=False,
                             command=lambda: self.toggle_reserve(cid, index, bool(self.reserve_var.get())),
                             state=tk.NORMAL if reserve_ok else tk.DISABLED)
        sub = tk.Menu(menu, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                      disabledforeground=C["muted"])
        self.type_var = tk.StringVar(master=self.root, value=type_)
        for tp, title in chains_picker.TYPES:
            why = chains_model.type_problem(chain, index, tp)
            sub.add_radiobutton(label=title if not why or tp == type_ else f"{title} - {why}", value=tp,
                                variable=self.type_var, command=lambda x=tp: self.change_type(cid, index, x),
                                state=tk.NORMAL if not why or tp == type_ else tk.DISABLED)
        if socket:                                    # the pool may mix types: no type of the hop to change
            menu.add_cascade(label=t("menu_type_socket"), menu=sub, state=tk.DISABLED)
        else:
            menu.add_cascade(label=t("menu_type", type=chains_model.proto_title(type_) if type_ else "?"), menu=sub,
                             state=tk.NORMAL if proxy and not (service and index) else tk.DISABLED)
        why_fixed = chains_model.lock_reason(chain, index)
        if h.get("lock"):
            menu.add_command(label=t("menu_unlock"), command=lambda: self.toggle_lock(cid, index))
        else:
            menu.add_command(label=t("menu_lock") if not why_fixed else f"🔒 {why_fixed}",
                             command=lambda: self.toggle_lock(cid, index),
                             state=tk.NORMAL if proxy and not why_fixed else tk.DISABLED)
        menu.add_command(label=t("menu_auto_on") if chains_model.hop_auto(h) else t("menu_auto"),
                         command=lambda: self.edit_auto(cid, index),
                         state=tk.NORMAL if auto_ok else tk.DISABLED)
        for c in chains_model.wg_conflicts(chain, self.nodes or [], self.apps):
            if c["index"] == index and c["running"] and c["port"]:
                menu.add_command(label=f"Остановить узел :{c['port']} (тот же ключ WireGuard)",
                                 command=lambda p=c["port"]: self.stop_node(p))
        menu.add_separator()
        menu.add_command(label=t("menu_remove"), command=lambda: self.remove_hop(cid, index),
                         state=on if n > 1 else tk.DISABLED)
        self.widgets["hop_menu"] = menu
        from tooltip import MenuTips
        self.widgets["hop_menu_tips"] = MenuTips(menu, {t("menu_mode_proxy"): t("mode_proxy_tip"),
                                                        t("menu_mode_sets"): t("mode_sets_tip"),
                                                        t("menu_socket"): t("socket_tip"),
                                                        t("menu_fast"): t("fast_tip"),
                                                        t("menu_reserve"): t("reserve_tip"),
                                                        t("bridge_mode_group"): t("bridge_mode_group_tip"),
                                                        t("bridge_mode_sets"): t("bridge_mode_sets_tip")})
        if popup and event is not None:
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
        return menu

    # ── the bridge of a service chain: the group 🌉 Bridge or favorites sets (decision of the user 10.11.2026) ──
    def _bridge_menu(self, menu, cid: str, chain: dict) -> None:
        """Hop 1 menu of a service chain: the source (radio), the sets (caption, add, remove), exclude / take back
        a bridge, remove the current bridge. A disabled item says why."""
        tk = self.tk
        nodes = self.nodes or []
        first = chain["hops"][0]
        src = chains_model.bridge_source(first)
        self.bridge_src_var = tk.StringVar(master=self.root, value=src)
        menu.add_radiobutton(label=t("bridge_mode_group"), value=chains_model.BRIDGE_SRC_GROUP,
                             variable=self.bridge_src_var, command=lambda: self.bridge_group(cid))
        menu.add_radiobutton(label=t("bridge_mode_sets"), value=chains_model.BRIDGE_SRC_SETS,
                             variable=self.bridge_src_var, command=lambda: self.bridge_sets(cid))
        ids = chains_model.hop_sets(first) if src == chains_model.BRIDGE_SRC_SETS else []
        if ids:
            menu.add_command(label=self.sets_caption(first), state=tk.DISABLED)
        menu.add_command(label=t("bridge_add_sets"), command=lambda: self.add_bridge_sets(cid))
        rm = tk.Menu(menu, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                     disabledforeground=C["muted"])
        for sid in ids:
            name = str((chains_model.find_set(self.data, sid) or {}).get("name") or sid)
            if len(ids) == 1:
                rm.add_command(label=t("bridge_remove_set_last", name=name), state=tk.DISABLED)
            else:
                rm.add_command(label=t("bridge_remove_set_item", name=name,
                                       n=chains_model.set_size(self.data, sid, nodes)),
                               command=lambda x=sid: self.remove_bridge_set(cid, x))
        menu.add_cascade(label=t("bridge_remove_set") if ids else t("bridge_sets_only"), menu=rm,
                         state=tk.NORMAL if ids else tk.DISABLED)
        sources = chains_model.onbridge_sources(self.data, chain, nodes)
        excluded = set(first.get("pool_exclude") or [])
        pool = chains_model.effective_pool(first, nodes, str(chain.get("node") or ""))
        ex = tk.Menu(menu, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                     disabledforeground=C["muted"])
        back = tk.Menu(menu, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                       disabledforeground=C["muted"])
        n_ex = n_back = 0
        for sid in sources:
            name = self.node_title(sid)
            if sid in excluded:
                back.add_command(label=name, command=lambda x=sid: self.exclude_bridge(cid, x, False))
                n_back += 1
            elif len(pool) <= 1 and sid in pool:
                ex.add_command(label=t("bridge_exclude_last", name=name), state=tk.DISABLED)
                n_ex += 1
            else:
                ex.add_command(label=name, command=lambda x=sid: self.exclude_bridge(cid, x, True))
                n_ex += 1
        menu.add_cascade(label=t("bridge_exclude"), menu=ex, state=tk.NORMAL if n_ex else tk.DISABLED)
        menu.add_cascade(label=t("bridge_include"), menu=back, state=tk.NORMAL if n_back else tk.DISABLED)
        ref = str(first.get("ref") or "")
        if len(pool) <= 1 and (ref in pool or not pool):
            menu.add_command(label=t("bridge_drop_last"), state=tk.DISABLED)
        else:
            menu.add_command(label=t("bridge_drop_current", name=self.node_title(ref)),
                             command=lambda: self.drop_bridge(cid))
        self.widgets["bridge_menus"] = (rm, ex, back)

    def _bridge_edit(self, cid: str, fn, done) -> bool:
        """One edit of the bridge of a service chain: ValueError / KeyError -> the status line and the data go back;
        else commit and the status `done(chain)`."""
        chain = self.chain(cid)
        if chain is None or not chains_model.is_service(chain):
            return False
        snapshot = copy.deepcopy(self.data)
        try:
            fn(str(chain.get("node") or ""))
        except (ValueError, KeyError) as e:
            self.data = snapshot
            self.status(t("bridge_error", error=str(e).strip("'")))
            self.render()
            return False
        self.commit()
        chain = self.chain(cid) or chain
        self.status(done(chain))
        return True

    def _bridge_status(self, chain: dict) -> str:
        first = chain["hops"][0]
        n = len(chains_model.effective_pool(first, self.nodes or [], str(chain.get("node") or "")))
        name = self.node_title(chain.get("node", ""))
        if chains_model.bridge_source(first) == chains_model.BRIDGE_SRC_SETS:
            return t("bridge_source_sets", name=name, names=self._sets_names(chains_model.hop_sets(first)), n=n)
        return t("bridge_source_group", name=name, n=n)

    def bridge_group(self, cid: str) -> bool:
        """"🌉 Мосты группы Bridge": hop 1 takes its bridges from the group 🌉 Bridge again."""
        return self._bridge_edit(cid, lambda own: chains_model.set_onbridge_source(
            self.data, own, chains_model.BRIDGE_SRC_GROUP, nodes=self.nodes or []), self._bridge_status)

    def _bridge_choose(self, cid: str, choose, selected: list) -> Optional[list]:
        chain = self.chain(cid)
        if chain is None:
            return None
        return self._choose_sets(choose, chain, 0, selected,
                                 t("sets_pick_title", role=chains_model.role(0, len(chain["hops"]))))

    def bridge_sets(self, cid: str, choose=None) -> bool:
        """"⭐ Мосты из наборов избранного…": SetsChooser with the hop's sets checked -> set_onbridge_source."""
        chain = self.chain(cid)
        if chain is None:
            return False
        first = chain["hops"][0]
        have = []
        if chains_model.bridge_source(first) == chains_model.BRIDGE_SRC_SETS:
            have = chains_model.hop_sets(first)
        ids = self._bridge_choose(cid, choose, have)
        if not ids:
            self.render()                             # the radio mark goes back
            return False
        return self._bridge_edit(cid, lambda own: chains_model.set_onbridge_source(
            self.data, own, chains_model.BRIDGE_SRC_SETS, ids, self.nodes or []), self._bridge_status)

    def add_bridge_sets(self, cid: str, choose=None) -> bool:
        """"＋ Добавить наборы…": the chosen sets join the bridge pool (the hop switches to favorites bridges)."""
        ids = self._bridge_choose(cid, choose, [])
        if not ids:
            return False
        return self._bridge_edit(cid, lambda own: chains_model.add_onbridge_sets(self.data, own, ids,
                                                                                 self.nodes or []),
                                 self._bridge_status)

    def remove_bridge_set(self, cid: str, set_id: str) -> bool:
        """"－ Убрать набор": the last set (an empty pool) is refused with the reason in the status line."""
        return self._bridge_edit(cid, lambda own: chains_model.remove_onbridge_set(self.data, own, set_id,
                                                                                   self.nodes or []),
                                 self._bridge_status)

    def exclude_bridge(self, cid: str, sid: str, on: bool = True) -> bool:
        """"🚫 Исключить мост" / "↩ Вернуть мост" (pool_exclude); the last bridge of the pool stays."""
        def done(chain):
            n = len(chains_model.effective_pool(chain["hops"][0], self.nodes or [], str(chain.get("node") or "")))
            return t("bridge_excluded" if on else "bridge_included", bridge=self.node_title(sid), n=n)
        ok = self._bridge_edit(cid, lambda own: chains_model.exclude_onbridge_bridge(self.data, own, sid, on,
                                                                                      self.nodes or []), done)
        if ok and on:
            self.watcher.check(cid)                   # the current bridge may have left: re-pick now
        return ok

    def drop_bridge(self, cid: str) -> bool:
        """"🗑 Удалить текущий мост": it leaves the pool, the next bridge takes the hop at once and the Watcher checks
        the chain now (a dead next one gives way to the live one with the lowest ping)."""
        got: dict = {}

        def fn(own):
            got["old"], got["new"] = chains_model.drop_current_bridge(self.data, own, self.nodes or [])
        ok = self._bridge_edit(cid, fn, lambda _c: t("bridge_dropped", old=self.node_title(got.get("old", "")),
                                                     new=self.node_title(got.get("new", ""))))
        if ok:
            self.watcher.check(cid)
        return ok

    # ── hop id, type, lock, sets (decision of the user 09.11.2026) ──
    def copy_hop_id(self, hid: str) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(hid)
        except self.tk.TclError:
            pass
        self.status(t("id_copied", id=hid))

    def toggle_socket(self, cid: str, index: int, on: bool) -> bool:
        """"🔌 Через свой сокет узла": the hop's node is used through its own local socket (it keeps its own route
        and key), so auto-pick may take WireGuard, AmneziaWG and other nodes for that place. A bound set (one type)
        is unbound - the hop keeps its last pool as its own."""
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return False
        if bool(chains_model.hop_socket(chain["hops"][index])) == bool(on):
            return False
        dropped = bool(on and chain["hops"][index].get("set"))
        unreserved = bool(on and chains_model.hop_reserve(chain["hops"][index]))
        try:                                          # on: the model drops the type, a set and "reserve" itself
            chains_model.set_hop_socket(chain, index, bool(on))
        except (ValueError, IndexError) as e:
            self.status(t("socket_error", error=str(e)))
            self.render()
            return False
        self.commit()
        text = t("socket_on", n=index + 1) if on else t("socket_off", n=index + 1)
        self.status(text + (t("socket_set_dropped") if dropped else "")
                    + (t("socket_reserve_off") if unreserved else ""))
        return True

    # ── ⚡ fastest, 🛡 reserve (decision of the user 09.11.2026) ──
    def toggle_fast(self, cid: str, index: int, on: bool) -> bool:
        """"⚡ Самый быстрый (по пингу)": the Watcher keeps the working pool proxy with the lowest ping (auto-pick
        on, the current proxy in the pool)."""
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return False
        h = chain["hops"][index]
        if bool(h.get("fast") is True) == bool(on):
            return False
        try:
            chains_model.set_hop_fast(chain, index, bool(on))
        except (ValueError, IndexError) as e:
            self.status(t("fast_error", error=str(e)))
            self.render()
            return False
        self.commit()
        text = t("fast_on", n=index + 1) if on else t("fast_off", n=index + 1)
        self.status(text + (t("fast_locked") if on and h.get("lock") else ""))
        return True

    def reserve_stops(self, cid: str, index: int) -> list:
        """The running nodes turning the reserve of hop `index` on would stop ([{"sid", "name", "port"}]): its pool
        as the reserved hop would hold it, minus the proxies that cannot be reserved (they are not stopped)."""
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return []
        nodes = self.nodes or []
        probe = copy.deepcopy(chain)
        try:
            chains_model.set_hop_reserve(probe, index, True, nodes)
        except (ValueError, IndexError):
            return []
        return [x for x in chains_model.nodes_to_stop(probe, index, nodes)
                if not chains_model.reserve_problem(x["sid"], nodes, self.apps, self.data, cid)]

    def toggle_reserve(self, cid: str, index: int, on: bool, ask: Optional[Callable[[str], bool]] = None) -> bool:
        """"🛡 Резерв (приватная копия WG/AmneziaWG)": the WireGuard / AmneziaWG proxies of the hop's pool are
        reserved by the chain (the host stops their nodes and refuses to start them), the chain runs private
        copies. Turning it on asks first when running nodes would be stopped (reserve_stops); "🔌 через сокет" goes
        off (the model). A refusal of the model (ValueError) - to the status line."""
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return False
        h = chain["hops"][index]
        if bool(chains_model.hop_reserve(h)) == bool(on):
            return False
        socket_was = chains_model.hop_socket(h)
        if on:
            try:                                      # the reason first, on a copy: nothing changes on a refusal
                chains_model.set_hop_reserve(copy.deepcopy(chain), index, True, self.nodes or [])
            except (ValueError, IndexError) as e:
                self.status(t("reserve_error", error=str(e)))
                self.render()
                return False
            stops = self.reserve_stops(cid, index)
            if stops:
                listed = "\n".join(f"- {x['name']}" + (f" :{x['port']}" if x.get("port") else "") for x in stops)
                if not self._ask(ask, t("reserve_ask", n=index + 1, nodes=listed)):
                    self.render()
                    return False
            chain = self.chain(cid)
            if chain is None or not 0 <= index < len(chain["hops"]):
                return False
        try:
            chains_model.set_hop_reserve(chain, index, bool(on), self.nodes or [])
        except (ValueError, IndexError) as e:
            self.status(t("reserve_error", error=str(e)))
            self.render()
            return False
        self.commit()
        if on:
            self.status(t("reserve_on", n=index + 1) + (t("reserve_socket_off") if socket_was else ""))
        else:
            self.status(t("reserve_off", n=index + 1))
        return True

    # ── the page "Приложения цепочки" (app_list_page, 13.11.2026) ──
    def _apps_count(self, cid: str) -> int:
        return len(app_list_page.rows_of(self.apps, cid))

    def open_chain_apps(self, cid: str) -> Optional[app_list_page.AppListPage]:
        """"+ App.exe" of a card: the programs going through the chain, on the whole window; "‹ Цепочки" - back."""
        if self.chain(cid) is None:
            return None
        if self.page is not None:
            self.close_chain_apps()
        page = app_list_page.AppListPage(
            self.root, colors=C, title="", subtitle="", back_text=t("capps_back"), on_back=self.close_chain_apps,
            on_add=lambda anchor: self.chain_apps_add_menu(cid, anchor),
            on_detach=lambda key: self.chain_apps_detach(cid, key), on_reveal=self.reveal_path,
            text=app_list_page.texts(chains_texts.settings_language()), scale=SCALE)
        self.page, self.page_cid = page, cid
        self.page_host.push(page.frame)
        self._page_refresh(force=True)
        return page

    def close_chain_apps(self) -> None:
        if self.page is None:
            return
        self.page, self.page_cid = None, ""
        self.page_host.pop()
        self.update_notice.refresh()

    def update_now(self, ask: Optional[Callable[[], bool]] = None, spawn=None) -> Optional[bool]:
        """"Обновить сейчас": after the question the helper restarts the mod (every chain comes up again)."""
        background = self.root.state() == "withdrawn"
        ok = mod_update.ask_and_restart(MOD_ID, self.root, t("update_btn"), t("update_ask"), background,
                                        ask=ask, spawn=spawn)
        if ok is not None:
            self.status(t("update_started") if ok else t("update_failed"))
        return ok

    def _page_subtitle(self, cid: str, n: int) -> str:
        chain = self.chain(cid) or {}
        return t("capps_sub", name=chain.get("name") or cid, port=chain.get("port") or "—", n=n)

    def _page_refresh(self, force: bool = False) -> None:
        """The open page follows the data (settings "apps" re-read by the watch thread / changed here)."""
        page = self.page
        if page is None:
            return
        if self.chain(self.page_cid) is None:        # the chain was deleted meanwhile: back to the list
            self.close_chain_apps()
            return
        rows = app_list_page.rows_of(self.apps, self.page_cid)
        page.set_subtitle(self._page_subtitle(self.page_cid, len(rows)))
        if page.set_rows(rows) or force:
            for r in page.rows:
                found = self.paths.request(r.key, r.exe, r.stored)      # never waits: the answer comes later
                if found is not None:
                    page.set_path(r.key, found)

    def _page_path(self, key: str, found) -> None:
        if self.page is not None:
            self.page.set_path(key, found)

    def reveal_path(self, path: str) -> None:
        self._bg(lambda: self.reveal(path), "chains-reveal")

    def chain_apps_add_menu(self, cid: str, anchor) -> None:
        tk = self.tk
        menu = tk.Menu(self.root, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"])
        menu.add_command(label=t("capps_file"), command=lambda: self.chain_apps_add_file(cid))
        menu.add_command(label=t("capps_name"), command=lambda: self.chain_apps_add_typed(cid))
        try:
            menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())
        finally:
            menu.grab_release()

    def chain_apps_add_file(self, cid: str) -> None:
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.root, title=t("capps_file"),
                                          filetypes=[("*.exe", "*.exe"), ("*", "*.*")])
        if path:
            self.attach_to_chain(cid, path)

    def chain_apps_add_typed(self, cid: str) -> None:
        from tkinter import simpledialog
        text = simpledialog.askstring(t("capps_btn"), t("capps_name_prompt"), parent=self.root)
        if text and text.strip():
            self.attach_to_chain(cid, text)

    def _edit_apps(self, change: Callable[[dict], Any]) -> Any:
        """Change settings "apps" (fresh from settings.json: the mod "apps" owns them and may have changed them),
        store it, tell the host and the mod "apps" (REFRESH). The result of `change`; None - nothing stored."""
        import apps_model
        apps = load_apps()
        if not isinstance(apps, dict):
            self.status(t("capps_error", error="settings"))
            return None
        try:
            res = change(apps)
        except (KeyError, ValueError) as e:
            self.status(t("capps_error", error=str(e) or type(e).__name__))
            return None
        if res is None or res is False:
            return res
        self.apps = apps_model.save(apps)
        self._apps_json = _dump(self.apps)
        self._bg(lambda: chains_model.notify(chains_model.MOD_ID), "chains-apps-notify")
        self.watcher.wake()
        self.render()
        return res

    def attach_to_chain(self, cid: str, exe: str) -> Optional[dict]:
        """The program goes through `cid` (apps_model.attach_chain: a known .exe gets the chain first, else a new
        application in the instance of the chain's owner)."""
        import apps_model
        chain = self.chain(cid)
        if chain is None:
            return None

        def change(apps):
            owner_inst, _ = apps_model.find_app(apps, str(chain.get("owner") or ""))
            app, _created = apps_model.attach_chain(apps, cid, exe, iid=(owner_inst or {}).get("id", ""))
            return app
        app = self._edit_apps(change)
        if app:
            self.paths.forget(app["sys"])
            self.status(t("capps_attached", app=app["name"], name=chain.get("name") or cid))
        return app or None

    def chain_apps_detach(self, cid: str, sys_name: str, ask: Optional[Callable[[str], bool]] = None) -> bool:
        import apps_model
        chain = self.chain(cid) or {}
        name = chain.get("name") or cid
        _, app = apps_model.find_app(self.apps or apps_model.empty(), sys_name)
        if app is None or not self._ask(ask, t("capps_ask_detach", app=app["name"], name=name)):
            return False

        def change(apps):
            _, a = apps_model.find_app(apps, sys_name)
            return a is not None and apps_model.detach_chain(a, cid)
        if not self._edit_apps(change):
            return False
        self.status(t("capps_detached", app=app["name"], name=name))
        return True

    def copy_chain(self, cid: str) -> Optional[dict]:
        """"⧉ Копия": an ordinary chain with the same hops (chains_model.clone_chain, no owner); of a service
        On-Bridge chain - the bridge with its pool and the node as a hop via its own socket."""
        src = self.chain(cid)
        if src is None:
            return None
        try:
            chain = chains_model.clone_chain(self.data, cid, self.nodes or [], owner="")
        except (KeyError, ValueError) as e:
            self.status(t("copy_error", error=str(e)))
            return None
        self.commit()
        self.status(t("copied", src=src.get("name") or cid, name=chain["name"]))
        self.focus_chain(chain["id"], show=False)
        return chain

    def toggle_lock(self, cid: str, index: int) -> bool:
        """🔒: pin / unpin the hop (auto-pick never changes a pinned hop)."""
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return False
        on = not chain["hops"][index].get("lock")
        why = chains_model.lock_reason(chain, index)
        if on and why:
            self.status(why)
            return False
        try:
            chains_model.set_hop_lock(chain, index, on)
        except (ValueError, IndexError) as e:
            self.status(str(e))
            return False
        self.commit()
        self.status(t("lock_on") if on else t("lock_off"))
        return True

    def change_type(self, cid: str, index: int, type_: str, pick=None) -> bool:
        """"Тип звена": a proxy of the new type takes the place (the picker lists only that type)."""
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return False
        nodes = self.nodes or []
        h = chain["hops"][index]
        if type_ == chains_model.hop_type(h, nodes, self.apps):
            return False
        why = chains_model.type_problem(chain, index, type_)
        if why:
            self.status(why)
            return False
        ref = ""
        if str((chains_model._node(nodes, h.get("ref", "")) or {}).get("proto") or "") != type_:
            role = chains_model.role(index, len(chain["hops"]))
            got = self._pick(pick, list(chain["hops"]), index, "replace",
                             t("type_pick_title", role=role, type=chains_model.proto_title(type_)), only_type=type_,
                             chain_id=cid)
            if not got:
                return False
            ref = got.get("ref", "")
            chain = self.chain(cid)
            if chain is None or not 0 <= index < len(chain["hops"]):
                return False
        try:
            chains_model.set_hop_type(chain, index, type_, ref, nodes)
        except (ValueError, IndexError) as e:
            self.status(str(e))
            return False
        self.commit()
        self.status(t("type_changed", type=chains_model.proto_title(type_)))
        return True

    def bind_set(self, cid: str, index: int, set_id: str) -> bool:
        chain = self.chain(cid)
        if chain is None:
            return False
        try:
            h = chains_model.bind_set(self.data, chain, index, set_id, self.nodes or [])
        except (ValueError, IndexError) as e:
            self.status(t("set_error", error=str(e)))
            return False
        self.commit()
        st = chains_model.find_set(self.data, set_id) if set_id else None
        self.status(t("set_bound", name=st["name"], n=len(h.get("pool") or [])) if st else t("set_unbound"))
        return True

    # ── a hop: one proxy or several favorites sets (decision of the user 09.11.2026) ──
    def _first_kind(self, first, title: str) -> Optional[str]:
        """"Что поставить в звено?": KIND_PROXY / KIND_SETS / None (cancelled); `first` - the answer or a callable
        instead of the modal chains_picker.KindChooser."""
        if first is None:
            return chains_picker.pick_kind(self.root, colors=C, title=title, scale=SCALE)
        return first() if callable(first) else first

    def sets_caption(self, h: dict) -> str:
        """"Наборы: A + B · 50" - the names of the sets of the hop and its pool size (as the hop note "⭐ ... · N";
        the union of the sets when there is no pool yet)."""
        ids = chains_model.hop_sets(h)
        names = [str((chains_model.find_set(self.data, sid) or {}).get("name") or sid) for sid in ids]
        n = len(h.get("pool") or []) or len(chains_model.set_union(self.data, ids, self.nodes or []))
        return t("menu_sets_caption", names=" + ".join(names), n=n)

    def _sets_names(self, ids: list) -> str:
        return " + ".join(str((chains_model.find_set(self.data, sid) or {}).get("name") or sid) for sid in ids)

    def _choose_sets(self, choose, probe: dict, index: int, selected: list, title: str) -> Optional[list]:
        """The modal SetsChooser for place `index` of the chain `probe` (a new hop - a placeholder at its place):
        every set grouped by type, gray ones by sets_problem, sizes, the union size, "＋ Новое избранное"
        (create_set over the chooser). Returns the set ids in order, None - cancelled."""
        nodes = self.nodes or []
        holder: dict = {}

        def factory(*a, **kw):
            holder["w"] = chains_picker.SetsChooser(*a, **kw)
            return holder["w"]

        def on_new(kinds):
            w = holder.get("w")
            return self.create_set(kinds, parent=getattr(w, "win", None))

        def problem(sid):
            return chains_model.sets_problem(probe, index, [sid], self.data, nodes)

        kw = dict(selected=list(selected or []), problem=problem,
                  size=lambda sid: chains_model.set_size(self.data, sid, nodes),
                  union=lambda ids: len(chains_model.set_union(self.data, ids, nodes)),
                  colors=C, title=self._note(title), scale=SCALE, on_new=on_new)
        groups = chains_model.sets_by_type(self.data, nodes)
        if choose is None:
            return chains_picker.pick_sets(self.root, groups, factory=factory, **kw)
        return choose(self.root, groups, **kw)

    def _need_reserve(self, chain: dict, index: int, ids: list) -> bool:
        hops = (chain or {}).get("hops") or []
        if 0 <= index < len(hops) and chains_model.hop_reserve(hops[index]):
            return False
        try:
            return bool(chains_model.sets_need_reserve(chain, index, ids, self.data, self.nodes or []))
        except (ValueError, IndexError):
            return False

    def _ask_sets_reserve(self, chain: dict, index: int, ids: list, ask) -> bool:
        """"Включить резерв?" with the running nodes the reserve would stop (the union of the sets)."""
        nodes = self.nodes or []
        cid = str((chain or {}).get("id") or "")
        pool = chains_model.set_union(self.data, ids, nodes)
        stops = [x for x in chains_model.nodes_to_stop(chain, index, nodes, pool=pool)
                 if not chains_model.reserve_problem(x["sid"], nodes, self.apps, self.data, cid)]
        listed = "\n".join(f"- {x['name']}" + (f" :{x['port']}" if x.get("port") else "") for x in stops)
        body = t("sets_reserve_stops", nodes=listed) if stops else t("sets_reserve_none")
        return self._ask(ask, t("sets_reserve_ask", n=index + 1, nodes=body))

    def _sets_ref(self, hops: list, index: int, ids: list, reserve: bool, cid: str) -> str:
        """The proxy a NEW hop of the sets starts with: the first member of the union that may take the place
        (hop_problem, a node reserved by another chain; a reserved hop - reserve_problem); hop 1 - a running one
        first. "" - none."""
        nodes = self.nodes or []
        base = chains_picker.check_hops(hops, index, "insert")
        found = []
        for sid in chains_model.set_union(self.data, ids, nodes):
            h = {"kind": "proxy", "ref": sid}
            if reserve:
                h["reserve"] = True
            node = chains_model._node(nodes, sid)
            why = chains_model.hop_problem(base, index, h, nodes, self.apps, chain_id=cid) \
                or chains_picker.reserved_problem(node, cid)
            if not why and reserve:
                why = chains_model.reserve_problem(sid, nodes, self.apps, self.data, cid)
            if not why:
                found.append((sid, node))
        if index == 0:
            found.sort(key=lambda x: not (x[1] or {}).get("running"))
        return found[0][0] if found else ""

    def _insert_sets_hop(self, chain: dict, index: int, ids: list, ask) -> Optional[dict]:
        """A new hop of the sets at `index` of `chain` (in self.data): ref = _sets_ref, AmneziaWG on hops 2..N
        (sets_need_reserve) - "Включить резерв?" first (no - None, nothing changed), then insert, reserve,
        bind_sets. ValueError of the model goes up (the caller restores its snapshot)."""
        nodes = self.nodes or []
        cid = str(chain.get("id") or "")
        probe = copy.deepcopy(chain)
        probe["hops"] = chains_picker.check_hops(chain.get("hops") or [], index, "insert")
        need = self._need_reserve(probe, index, ids)
        ref = self._sets_ref(chain.get("hops") or [], index, ids, need, cid)
        if not ref:
            self.status(t("sets_no_ref"))
            return None
        if need:
            probe["hops"][index] = {"kind": "proxy", "ref": ref, "reserve": True}
            if not self._ask_sets_reserve(probe, index, ids, ask):
                return None
        chains_model.insert_hop(chain, index, chains_model.hop("proxy", ref))
        if need:
            chains_model.set_hop_reserve(chain, index, True, nodes)
        return chains_model.bind_sets(self.data, chain, index, ids, nodes)

    def _new_chain_sets(self, choose, ask) -> Optional[dict]:
        probe = {"id": "", "hops": chains_picker.check_hops([], 0, "insert")}
        ids = self._choose_sets(choose, probe, 0, [], t("sets_pick_title", role=chains_model.role(0, 1)))
        if not ids:
            return None
        snapshot = copy.deepcopy(self.data)
        chain = chains_model.new_chain(self.data, hops=[], nodes=self.nodes or [], apps_data=self.apps)
        try:
            h = self._insert_sets_hop(chain, 0, ids, ask)
        except (ValueError, IndexError) as e:
            h = None
            self.status(t("set_error", error=str(e)))
        if h is None:
            self.data = snapshot
            self.render()
            return None
        self.commit()
        chain = self.chain(chain["id"]) or chain
        self.status(t("created", name=chain["name"]) + " · " + t(
            "sets_bound", n=1, names=self._sets_names(ids), m=len(h.get("pool") or [])))
        self.focus_chain(chain["id"], show=False)
        return chain

    def _add_hop_sets(self, cid: str, index: int, role: str, choose, ask) -> bool:
        chain = self.chain(cid)
        if chain is None:
            return False
        probe = copy.deepcopy(chain)
        probe["hops"] = chains_picker.check_hops(chain["hops"], index, "insert")
        ids = self._choose_sets(choose, probe, index, [], t("sets_pick_title", role=role))
        if not ids:
            return False
        chain = self.chain(cid)                       # a reload / a new set may have run while it was open
        if chain is None:
            return False
        index = min(index, len(chain["hops"]))
        snapshot = copy.deepcopy(self.data)
        try:
            h = self._insert_sets_hop(chain, index, ids, ask)
        except (ValueError, IndexError) as e:
            h = None
            self.status(t("set_error", error=str(e)))
        if h is None:
            self.data = snapshot
            self.render()
            return False
        self.commit()
        self.status(t("sets_bound", n=index + 1, names=self._sets_names(ids), m=len(h.get("pool") or [])))
        return True

    def single_proxy(self, cid: str, index: int) -> bool:
        """Hop menu "● Один прокси": the sets are unbound (bind_sets []), the hop keeps its current proxy and its
        last pool as its own."""
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return False
        if not chains_model.hop_sets(chain["hops"][index]):
            return False
        try:
            chains_model.bind_sets(self.data, chain, index, [], self.nodes or [])
        except (ValueError, IndexError) as e:
            self.status(t("set_error", error=str(e)))
            self.render()
            return False
        self.commit()
        self.status(t("sets_unbound", n=index + 1))
        return True

    def choose_sets(self, cid: str, index: int, choose=None, ask: Optional[Callable[[str], bool]] = None) -> bool:
        """Hop menu "⭐ Наборы избранного…": SetsChooser with the hop's sets checked; the result -> bind_sets (the
        reserve question first when AmneziaWG on hops 2..N needs it, as a new hop)."""
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return False
        h = chain["hops"][index]
        if chains_model.is_service(chain):
            self.status(t("service_locked"))
            return False
        if chains_model.hop_socket(h):
            self.status(t("menu_set_socket"))
            return False
        role = chains_model.role(index, len(chain["hops"]))
        ids = self._choose_sets(choose, chain, index, chains_model.hop_sets(h), t("sets_pick_title", role=role))
        if not ids:
            self.render()                             # the radio mark of the menu goes back
            return False
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return False
        need = self._need_reserve(chain, index, ids)
        if need and not self._ask_sets_reserve(chain, index, ids, ask):
            self.render()
            return False
        snapshot = copy.deepcopy(self.data)
        try:
            if need:
                chains_model.set_hop_reserve(chain, index, True, self.nodes or [])
            h = chains_model.bind_sets(self.data, chain, index, ids, self.nodes or [])
        except (ValueError, IndexError) as e:
            self.data = snapshot
            self.status(t("set_error", error=str(e)))
            self.render()
            return False
        self.commit()
        self.status(t("sets_bound", n=index + 1, names=self._sets_names(ids), m=len(h.get("pool") or [])))
        return True

    def _new_set_types(self, h: dict, type_: str = "") -> list:
        """The types of a new favorites set made from the hop menu: a reserved hop - WireGuard + AmneziaWG, else
        the hop's type ([] - unknown)."""
        if chains_model.hop_reserve(h):
            return list(chains_model.RESERVE_PROTOS)
        type_ = type_ or chains_model.hop_type(h, self.nodes or [], self.apps)
        return [type_] if type_ else []

    def _reserve_check(self, cid: str, index: int) -> Optional[Callable[[str], str]]:
        """For a reserved hop: sid -> why it cannot be reserved by this chain (SetPicker grays it), else None."""
        chain = self.chain(cid) if cid else None
        if chain is None or not 0 <= index < len(chain["hops"]) or not chains_model.hop_reserve(chain["hops"][index]):
            return None
        nodes, apps, data = self.nodes or [], self.apps, self.data
        return lambda sid: chains_model.reserve_problem(sid, nodes, apps, data, cid)

    def _pick_set(self, pick, types: list, title: str = "", set_: Optional[dict] = None,
                  reserve_check: Optional[Callable[[str], str]] = None, parent=None) -> Optional[dict]:
        pick = pick or chains_picker.pick_set
        kw: dict = {"types": list(types)}
        if reserve_check is not None:
            kw["reserve_check"] = reserve_check
        if set_ is not None:
            kw["set_"] = set_
        if title:
            kw["title"] = title
        return pick(parent or self.root, types[0], self.nodes or [], self.apps, colors=C, scale=SCALE, **kw)

    def create_set(self, types: list, pick=None, parent=None) -> Optional[dict]:
        """"＋ Новое избранное" of the manager: a set of `types` bound to no hop."""
        types = [x for x in types or [] if x in chains_model.HOP_TYPES]
        if not types:
            return None
        res = self._pick_set(pick, types, parent=parent)
        if not res:
            return None
        kinds = [x for x in res.get("types") or types if x in chains_model.HOP_TYPES] or types
        try:
            st = chains_model.new_set(self.data, res.get("name") or "", kinds[0], res.get("proxies") or [],
                                      types=kinds)
        except ValueError as e:
            self.status(t("set_error", error=str(e)))
            return None
        self.commit()
        st = chains_model.find_set(self.data, st["id"]) or st
        self.status(t("set_saved", name=st["name"], n=len(st["proxies"])))
        return st

    def new_set(self, cid: str, index: int, pick=None) -> Optional[dict]:
        """"＋ Новое избранное <type>…": the favorites dialog (a reserved hop: WireGuard + AmneziaWG, the proxies
        that cannot be reserved gray); the new set is bound to the hop at once."""
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return None
        types = self._new_set_types(chain["hops"][index])
        if not types:
            return None
        res = self._pick_set(pick, types, reserve_check=self._reserve_check(cid, index))
        if not res:
            return None
        kinds = [x for x in res.get("types") or types if x in chains_model.HOP_TYPES] or types
        try:
            st = chains_model.new_set(self.data, res.get("name") or "", kinds[0], res.get("proxies") or [],
                                      types=kinds)
        except ValueError as e:
            self.status(t("set_error", error=str(e)))
            return None
        chain = self.chain(cid)
        if chain is not None and 0 <= index < len(chain["hops"]):
            try:
                chains_model.bind_set(self.data, chain, index, st["id"], self.nodes or [])
            except (ValueError, IndexError) as e:
                self.status(t("set_error", error=str(e)))
        self.commit()
        st = chains_model.find_set(self.data, st["id"]) or st
        self.status(t("set_saved", name=st["name"], n=len(st["proxies"])))
        return st

    def edit_set(self, set_id: str, pick=None, cid: str = "", index: int = -1, parent=None) -> Optional[dict]:
        """"✎ Изменить …": the favorites dialog with its types; from the menu of a reserved hop (cid, index) the
        proxies that cannot be reserved by that chain are gray."""
        st = chains_model.find_set(self.data, set_id)
        if st is None or st.get("builtin"):
            return None
        types = chains_model.set_types(set_id, self.data) or [st.get("type")]
        res = self._pick_set(pick, types, set_=st, reserve_check=self._reserve_check(cid, index), parent=parent,
                             title=t("set_title_edit", name=st["name"], type=chains_picker.types_title(types)))
        if not res:
            return None
        kinds = [x for x in res.get("types") or types if x in chains_model.HOP_TYPES] or None
        try:
            st = chains_model.update_set(self.data, set_id, res.get("name"), res.get("proxies") or [], types=kinds)
        except (KeyError, ValueError):
            return None
        self.commit()
        self.status(t("set_saved", name=st["name"], n=len(st["proxies"])))
        return st

    def delete_set(self, set_id: str, ask: Optional[Callable[[str], bool]] = None) -> bool:
        st = chains_model.find_set(self.data, set_id)
        if st is None or st.get("builtin"):
            return False
        n = len(chains_model.set_users(self.data, set_id))
        if not self._ask(ask, t("set_delete_ask", name=st["name"], n=n)):
            return False
        try:
            chains_model.remove_set(self.data, set_id)
        except ValueError as e:                      # the service set "Главный узел - прямые"
            self.status(str(e))
            return False
        self.commit()
        self.status(t("set_deleted", name=st["name"]))
        return True

    # ── the direct set of the main node ("Главный узел - прямые", 16.11.2026) ──
    def direct_view(self) -> dict:
        """chains_model.direct_set_view of the stored set + the last probe of the host (runtime file) + "probe":
        {"running", "at", "asked", "alive", "error"}."""
        try:
            from vless2socks import direct_probe
            probe = direct_probe.load_state()
        except Exception:
            probe = {}
        view = chains_model.direct_set_view(self.data, self.nodes or [], probe=probe)
        view["probe"] = {k: probe.get(k) for k in ("at", "asked", "alive", "error", "reason")}
        return view

    def direct_tip(self) -> str:
        v = self.direct_view()
        p = v["probe"]
        when = time.strftime("%H:%M", time.localtime(p["at"])) if isinstance(p.get("at"), (int, float)) else "-"
        lines = [t("direct_tip", n=v["total"], manual=v["manual"], when=when,
                   alive=p.get("alive") if p.get("alive") is not None else "-", asked=p.get("asked") or 0)]
        for key in ("problem", "warning"):
            if v.get(key):
                lines.append("⚠ " + v[key])
        if p.get("error"):
            lines.append("⚠ " + str(p["error"]))
        return "\n".join(lines)

    def refresh_direct(self) -> bool:
        """"⟳ прямые": ask the host to probe now which VLESS proxies work directly (direct_probe.request_refresh -
        the host starts the probe at its next tick and rewrites the set; REFRESH brings it here)."""
        try:
            from vless2socks import direct_probe
            ok = direct_probe.request_refresh()
        except Exception:
            ok = False
        self.status(t("direct_asked") if ok else t("direct_failed"))
        return ok

    def set_rows(self) -> list:
        return chains_picker.set_rows(self.data, self.nodes or [])

    def manage_sets(self, show: bool = True, factory=None):
        """"★ Управление избранным…": one window (a second call raises it); its actions are the methods above."""
        old = getattr(self, "sets_manager", None)
        if old is not None:
            try:
                if old.win.winfo_exists():
                    old.refresh()
                    if show:
                        old.show()
                    return old
            except self.tk.TclError:
                pass
        factory = factory or chains_picker.SetsManager
        holder: dict = {}
        mgr = factory(self.root, self.set_rows,
                      on_new=lambda kinds: self.create_set(kinds, parent=holder["m"].win),
                      on_edit=lambda sid: self.edit_set(sid, parent=holder["m"].win),
                      on_delete=lambda sid: self.delete_set(sid), colors=C, scale=SCALE)
        holder["m"] = mgr
        self.sets_manager = mgr
        if show:
            mgr.show()
        return mgr

    def edit_auto(self, cid: str, index: int, pick=None) -> Optional[dict]:
        """"🔄 Автоподбор…": the modal of the hop's auto-pick (the flag and the pool, chains_picker.PoolPicker)."""
        chain = self.chain(cid)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return None
        if self._locked(chain, index):
            return None
        pick = pick or chains_picker.pick_pool
        if chains_model.is_service(chain):
            return self._edit_bridges(chain, pick)
        kw = {"title": self._note(t("pool_title", role=chains_model.role(index, len(chain["hops"]))))}             if self._title_note else {}
        res = pick(self.root, chain, index, self.nodes or [], self.apps, colors=C, scale=SCALE, data=self.data, **kw)
        if not res:
            return None
        chain = self.chain(cid)
        try:
            chains_model.set_hop_auto(chain, index, bool(res.get("auto")), res.get("pool") or [])
        except (ValueError, IndexError) as e:
            self.status(t("auto_error", error=str(e)))
            return None
        self.commit()
        h = chain["hops"][index]
        self.status(t("auto_saved_on", n=len(h.get("pool") or [])) if chains_model.hop_auto(h) else t("auto_saved_off"))
        return h

    def _edit_bridges(self, chain: dict, pick) -> Optional[dict]:
        """The pool of the bridge of a service chain: the dialog lists only the bridges (NODE_LIST "bridge"); the
        bridges taken out of the pool go to "pool_exclude" (a new bridge joins every pool by itself). The auto-pick
        of a service chain is always on."""
        own = str(chain.get("node") or "")
        sources = chains_model.onbridge_sources(self.data, chain, self.nodes or [])
        bridges = [n for n in self.nodes or [] if str(n.get("sid") or "") in sources]
        res = pick(self.root, chain, 0, bridges, self.apps, colors=C, scale=SCALE)
        if not res:
            return None
        chain = self.chain(chain["id"])
        if chain is None:
            return None
        pool = set(res.get("pool") or [])
        first = chain["hops"][0]
        exclude = [str(n["sid"]) for n in bridges if str(n["sid"]) not in pool]
        exclude += [s for s in first.get("pool_exclude") or [] if s not in pool and s not in exclude]
        pref = str(first.get("pref") or "")
        if not [s for s in sources if s not in exclude]:
            self.status(t("bridge_error", error=chains_model.LAST_BRIDGE))
            return None
        chains_model.set_onbridge_pool(self.data, own, pref=pref if pref in pool else "", exclude=exclude,
                                       nodes=self.nodes or [])
        self.commit()
        first = (self.chain(chain["id"]) or chain)["hops"][0]
        n = len(chains_model.effective_pool(first, self.nodes or [], own))
        self.status(t("service_pool_saved", n=n) if res.get("auto", True) else t("service_auto_always", n=n))
        return first

    # ── focus ──
    def focus_chain(self, cid: str, show: bool = True) -> None:
        if show:
            self.show()
        self.highlight = cid
        self.render()
        card = self.widgets.get(f"card:{cid}")
        if card is not None:
            self.list.update_idletasks()
            total = max(1, self.list.winfo_height())
            self.canvas.yview_moveto(max(0.0, (card.winfo_y() - px(10)) / total))

        def clear():
            if self.highlight == cid:
                self.highlight = None
                self.render()
        self.root.after(FOCUS_MS, clear)

    # ── control port ──
    def new_for_app(self, app_sys: str, sid: str) -> dict:
        """NEW <app sys> <proxy sid>: a chain for an application (on the Tk thread)."""
        self.apps = load_apps()
        self._apps_json = _dump(self.apps)
        hops, why = new_chain_hops(self.apps, self.nodes, app_sys, sid)
        if not hops:
            return {"ok": False, "error": why}
        _inst, app = chains_model._app(self.apps, app_sys)
        chain = chains_model.new_chain(self.data, hops=hops, owner=app_sys, nodes=self.nodes or [],
                                       apps_data=self.apps, app_name=(app or {}).get("name", ""))
        self.commit()
        return {"ok": True, "id": chain["id"]}

    def _view_snapshot(self) -> tuple:
        """(data, apps, nodes, state) for VIEW / VIEWS from the control thread: the last committed "chains" and
        "apps" (copies of their JSON - the Tk thread may be changing self.data in place right now) and the
        NODE_LIST list (replaced whole, never changed in place). No Tk round trip: answers while a modal is open.
        On the Tk thread itself (nothing changes under it) - what the window has now."""
        data, apps, nodes, _key = self._parsed_snapshot()
        return data, apps, nodes, self.state()

    def _parsed_snapshot(self) -> tuple:
        """(data, apps, nodes, key) of _view_snapshot without the state. 17.11.2026: off the Tk thread the parsed
        "chains" / "apps" are cached by their committed JSON (the revision: a commit replaces _data_json /
        _apps_json) - a VIEWS poll every second no longer runs json.loads of both under the GIL of 40 probe threads.
        The parsed objects are shared by the callers: read only. key - what VIEWS caches its reply by."""
        data_json, apps_json, nodes = self._data_json, self._apps_json, self.nodes
        on_tk = threading.current_thread() is self._tk_thread
        if on_tk:
            data_json, apps_json = _dump(self.data), _dump(self.apps)
        cached = None if on_tk else getattr(self, "_snap_cache", None)
        if cached is not None and cached[0] == data_json and cached[1] == apps_json:
            data, apps = cached[2], cached[3]
        else:
            try:
                data = json.loads(data_json)
            except (TypeError, ValueError):
                data = {"chains": []}
            try:
                apps = json.loads(apps_json)
            except (TypeError, ValueError):
                apps = None
            data = data if isinstance(data, dict) else {"chains": []}
            if not on_tk:
                self._snap_cache = (data_json, apps_json, data, apps)
        key = None if on_tk else (data_json, apps_json, nodes)      # held: no id() reuse
        return data, apps, list(nodes or []), key

    def _views_reply(self) -> str:
        """The VIEWS line. Cached by (the parsed revision, the NODE_LIST list object, the language, the state) for up to
        VIEWS_CACHE_MAX_S: an idle mod answers the WebUI's poll every second without view_of over all cards."""
        data, apps, nodes, key = self._parsed_snapshot()
        state = self.state()
        try:                                          # + the language: the texts of the views follow it at once
            state_key = json.dumps([chains_texts.settings_language(), state], sort_keys=True, ensure_ascii=False,
                                   default=str)
        except Exception:
            state_key = None
        now = time.monotonic()
        cached = getattr(self, "_views_cache", None)
        if (key is not None and state_key is not None and cached is not None and cached[0][0] == key[0]
                and cached[0][1] == key[1] and cached[0][2] is key[2] and cached[1] == state_key
                and now - cached[2] < VIEWS_CACHE_MAX_S):
            return cached[3]
        chains = [c for c in data.get("chains") or [] if isinstance(c, dict)]
        views = [self.view_dict(c, data, apps, nodes, state) for c in chains]
        reply = json.dumps({"ok": True, "views": views}, ensure_ascii=False)
        if key is not None and state_key is not None:
            self._views_cache = (key, state_key, now, reply)
        return reply

    def view_dict(self, chain: dict, data: dict, apps, nodes: list, state: dict) -> dict:
        """The view of the card of `chain` as JSON-safe dict (VIEW / VIEWS): chain_strip.view_to_dict + service,
        owner, users, auto. No secrets: names, refs, ports, check results only."""
        d = chain_strip.view_to_dict(chain_strip.view_of(chain, state, nodes, apps, data=data))
        d["service"] = chains_model.is_service(chain)
        d["system_tun"] = chains_model.is_system_tun(chain)
        d["tun_bypass"] = chains_model.tun_bypass(chain)
        if d["system_tun"]:
            d["system_tun_label"] = chains_model.system_tun_label(chain)
        d["owner"] = str(chain.get("owner") or "")
        d["users"] = chains_model.users(apps, str(chain.get("id") or ""))
        d["auto"] = bool(chain.get("auto"))
        return d

    def control_reply(self, line: str) -> str:
        """One line of the control port -> the answer; Tk work goes through _ui."""
        verb, _, rest = line.strip().partition(" ")
        verb = verb.upper()
        rest = rest.strip()
        if verb == "PING":                           # a copy that is closing is not alive (17.11.2026: a new host got
            return "QUITTING" if self._quitting else "OK"   # "OK" from it and never started the mod)
        if verb == "VERSION":
            return CODE_STAMP
        if verb == "SHOW":
            self._ui(self.show_default)
            return "OK"
        if verb == "SHOW_TK":                        # the old (Tk) view: the web window's "Старый вид"
            self._ui(self.show)
            return "OK"
        if verb == "QUIT":
            self._begin_quit()                       # the port is free now, before the Tk thread takes the job
            self._ui(self.quit)
            return "OK"
        if verb == "REFRESH":
            self.refresh_once()
            return "OK"
        if verb == "FOCUS":
            cid = rest
            self._ui(lambda: self.focus_chain(cid) if cid else self.show())
            return "OK"
        if verb == "NEW":
            parts = rest.split()
            if len(parts) != 2:
                return json.dumps({"ok": False, "error": "usage: NEW <app sys> <proxy sid>"})
            try:
                return json.dumps(self._on_tk(lambda: self.new_for_app(parts[0], parts[1])), ensure_ascii=False)
            except Exception as e:
                return json.dumps({"ok": False, "error": str(e) or type(e).__name__}, ensure_ascii=False)
        if verb in ("START", "STOP"):
            cid = rest
            if chains_model.find(chains_model.load(), cid) is None:
                return "ERR no such chain"
            if verb == "START":
                self.watcher.manual_start(cid)
            else:
                self.watcher.manual_stop(cid)
            self._ui(self.update_states)
            return "OK"
        if verb == "RESTART":                        # RESTART <cid> [<cid> ...]: their xray starts again (the
            ids = rest.split()                       # speed preset of ⚙ applied now, 19.11.2026)
            if not ids:
                return json.dumps({"ok": False, "error": "usage: RESTART <chain id> [<chain id> ...]"})
            known = {str(c.get("id")) for c in chains_model.load().get("chains") or [] if isinstance(c, dict)}
            queued = self.watcher.restart_chains([c for c in ids if c in known])
            return json.dumps({"ok": True, "queued": queued, "unknown": [c for c in ids if c not in known]},
                              ensure_ascii=False)
        if verb == "STATE":
            return json.dumps(self.state(), ensure_ascii=False)
        if verb == "CLAIMS":                         # exclusive bridges over every chain (check of the rule)
            b = getattr(self.watcher, "bridges", None)
            if b is None:
                return json.dumps({"ok": False})
            runs = {}
            for cid, run in list(getattr(getattr(self.watcher, "units", None), "runs", {}).items()):
                runs[cid] = {u.uid: {"ref": u.ref, "via": u.via} for u in list(run.units.values())}
            return json.dumps({"ok": True, "held": {s: list(v) for s, v in b.snapshot().items()},
                               "reserved": {s: list(v) for s, v in b.reservations().items()}, "units": runs},
                              ensure_ascii=False)
        if verb == "LOG":                            # LOG [n]: the last n lines (default 50) of the mod's log
            try:
                n = max(1, min(200, int(rest or 50)))
            except ValueError:
                n = 50
            return json.dumps({"ok": True, "lines": LOG[-n:], "file": str(log_file())}, ensure_ascii=False)
        if verb == "CHECK":                          # CHECK <chain id> <index>: waits for the probe (this thread)
            parts = rest.split()
            try:
                cid, index = parts[0], int(parts[1])
            except (IndexError, ValueError):
                return json.dumps({"ok": False, "error": "usage: CHECK <chain id> <index>"})
            if chains_model.find(chains_model.load(), cid) is None:
                return json.dumps({"ok": False, "error": "no such chain"})
            try:
                ok = bool(self.watcher.check_hop(cid, index))
            except Exception as e:
                return json.dumps({"ok": False, "error": str(e) or type(e).__name__}, ensure_ascii=False)
            return json.dumps({"ok": ok})
        if verb in ("VIEWS", "VIEW"):                 # the view of the cards (the mod "apps" draws the same)
            if verb == "VIEW" and not rest:
                return json.dumps({"ok": False, "error": "usage: VIEW <chain id>"})
            try:
                if verb == "VIEWS":
                    return self._views_reply()
                data, apps, nodes, state = self._view_snapshot()
                chains = [c for c in data.get("chains") or [] if isinstance(c, dict)]
                chain = chains_model.find({"chains": chains}, rest)
                if chain is None:
                    return json.dumps({"ok": False, "error": "no such chain"})
                return json.dumps({"ok": True, "view": self.view_dict(chain, data, apps, nodes, state)},
                                  ensure_ascii=False)
            except Exception as e:
                return json.dumps({"ok": False, "error": str(e) or type(e).__name__}, ensure_ascii=False)
        if verb == "EVENT":
            name, _, body = rest.partition(" ")
            try:
                data = json.loads(body) if body.strip() else {}
            except ValueError:
                data = {}
            self.on_event(name, data if isinstance(data, dict) else {})
            return "OK"
        return "UNKNOWN"

    def on_event(self, name: str, data: dict) -> None:
        if name == "backup_restored":                 # settings.json was replaced under us
            self.refresh_once()
            self._ui(lambda: self.status(t("backup_restored")))

    # ── window / tray ──
    def go_main(self) -> None:
        self._bg(show_main_gui, "chains-main")

    def hide_to_tray(self) -> None:
        if self._tray is None:
            self.root.iconify()
            return
        self.root.withdraw()

    def show_default(self) -> None:
        """SHOW / tray "Показать": the web window when it is the default view and can start, else the Tk one."""
        if webui_default():
            ok, text = open_webui()
            if ok:
                return
            log(f"webui: {text} - the Tk window instead")
        self.show()

    def show(self) -> None:
        self.root.deiconify()
        self.root.state("normal")
        if self._big_icons:
            self.root.update_idletasks()
            set_window_icons(self.root, self._big_icons)
            self._big_icons = None
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(150, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def _begin_quit(self) -> None:
        """_quitting first (PING -> QUITTING), then the control port closed at once - not after the chains stopped
        (up to 8 s and more under load): a new host / ensure_running sees the mod as gone and starts a new copy
        (17.11.2026: it got "OK" from this dying copy and the service stayed down for minutes). Idempotent."""
        self._quitting = True
        try:
            self._srv.close()
        except (AttributeError, OSError):
            pass

    def quit(self) -> None:
        self._begin_quit()
        log("quit: control port closed, stopping the chains")
        units = getattr(self.watcher, "units", None)     # the unit loops end now, not when stop_all gets the lock
        for run in list((getattr(units, "runs", None) or {}).values()):
            try:
                run.stop.set()
            except Exception:
                pass
        stopper = threading.Thread(target=lambda: _quiet(self.watcher.stop), daemon=True, name="chains-quit")
        stopper.start()
        stopper.join(8.0)                              # every chain process of this mod goes down with it
        if stopper.is_alive():                         # a long step holds the watcher's lock: main() exits hard
            log("quit: the chains are still stopping after 8 s - the process ends anyway (a new copy kills the rest)")
        try:
            if self._tray is not None:
                self._tray.stop()
        finally:
            self.root.after(0, self.root.destroy)

    def _start_server(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", CONSOLE_PORT))
        srv.listen(16)
        self._srv = srv

        def serve():
            while not self._quitting:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                threading.Thread(target=self._serve_connection, args=(conn,), daemon=True,
                                 name="chains-control").start()
        threading.Thread(target=serve, daemon=True, name="chains-ipc").start()

    def _serve_connection(self, conn) -> None:
        with conn:
            try:
                conn.settimeout(CONTROL_READ_S)
                buf = b""
                while b"\n" not in buf and len(buf) < CONTROL_MAX:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                try:
                    reply = self.control_reply(buf.decode("utf-8", errors="replace"))
                except Exception as e:
                    log(f"control: {type(e).__name__}: {e}")
                    reply = "UNKNOWN"
                conn.sendall(f"{reply}\n".encode("utf-8"))
            except OSError:
                pass

    def _start_tray(self) -> None:
        try:
            import pystray
            from PIL import Image
        except ImportError:
            return
        ico = icon_path()
        try:
            image = Image.open(ico) if ico else Image.new("RGBA", (64, 64), (137, 180, 250, 255))
        except OSError:
            image = Image.new("RGBA", (64, 64), (137, 180, 250, 255))

        def later(fn):
            return lambda icon=None, item=None: self._ui(fn)

        menu = pystray.Menu(
            pystray.MenuItem(t("tray_show"), later(self.show_default), default=True),
            pystray.MenuItem(t("tray_show_tk"), later(self.show)),
            pystray.MenuItem(t("tray_check"), later(self.check_all)),
            pystray.MenuItem(t("tray_main"), later(self.go_main)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(t("tray_quit"), later(self.quit)),
        )
        self._tray = pystray.Icon("vless2socks-chains", icon=image, title=t("tray_title"), menu=menu)
        threading.Thread(target=self._tray.run, daemon=True, name="chains-tray").start()


def _quiet(fn) -> None:
    try:
        fn()
    except Exception as e:
        log(f"{getattr(fn, '__name__', 'job')}: {type(e).__name__}: {e}")


def _set_dpi_aware() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def set_window_icons(root, ico: str) -> None:
    """WM_SETICON at the sizes Windows wants now (Tk's iconbitmap gives only 16/32 px)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
        for which, metric, minimum in ((1, 11, 48), (0, 49, 16)):
            size = max(user32.GetSystemMetrics(metric), minimum)
            hicon = user32.LoadImageW(None, ico, 1, size, size, 0x10)
            if hicon:
                user32.SendMessageW(hwnd, 0x80, which, hicon)
    except (AttributeError, OSError):
        pass


def _menu_find(menu, label: str) -> Optional[int]:
    """The index of the menu entry with this label (None - no such entry)."""
    end = menu.index("end")
    for k in range(0 if end is None else end + 1):
        try:
            if menu.type(k) != "separator" and str(menu.entrycget(k, "label")) == label:
                return k
        except Exception:
            continue
    return None


def _set_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        pass


def main(argv: Optional[list] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    background = "--background" in args
    if send_console("PING" if background else "SHOW") == "OK":
        return 0
    global _INSTANCE
    _INSTANCE = mod_host.InstanceLock(MOD_ID, log=log)   # taken once the control port is ours (_start_watcher)
    atexit.register(_INSTANCE.release)
    web = not background and webui_default()
    try:
        app = ChainsConsole(background=background or web)   # web default: the Tk window stays hidden
    except OSError:                                  # port taken by a window starting right now
        if not background:
            send_console("SHOW")
        return 0
    if web:
        app.root.after(0, app.show_default)
    app.root.mainloop()
    _exit_soon(EXIT_GRACE_S, _INSTANCE)
    return 0


EXIT_GRACE_S = 12.0     # after the window closed (QUIT): the process is gone within this, whatever threads remain
_INSTANCE: Optional["mod_host.InstanceLock"] = None   # the instance lock of this copy (main(); tests: None)


def _exit_soon(grace: float, lock=None) -> None:
    """17.11.2026: after QUIT the old copy lived on for minutes - the interpreter shutdown waited for the probe
    executors of the unit loops (daemon threads kept ticking, re-starting xray units next to the new copy and logging
    "cannot schedule new futures after interpreter shutdown"). A daemon timer ends the process for sure; the xray left
    behind are killed by the next copy (kill_orphans, by their pid files) - which starts its Watcher only after
    this process is gone (the instance lock `lock`: released here, right before the forced exit; a normal exit
    releases it in atexit)."""
    def bye():
        time.sleep(grace)
        log(f"exit: still alive {grace:.0f} s after the window closed - forced exit")
        if lock is not None:
            _quiet(lock.release)
        os._exit(0)
    threading.Thread(target=bye, daemon=True, name="chains-exit").start()


if __name__ == "__main__":
    sys.exit(main())
