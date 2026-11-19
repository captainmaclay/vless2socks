#!/usr/bin/env python3
"""Mod "apps" (Приложения): the window of the TUN for applications and its Watcher (apps_model.py, app_tun.py).

A process of its own (MODS_CONTRACT.md), like the Пульт профилей: its own AppUserModelID (own taskbar button), the
vless2socks icon, a tray icon (Показать / Watcher / Открыть vless2socks / Закрыть); the cross hides the window to
the tray; `--background` (the host starts "service" mods so) - no window, tray and Watcher only.
Single instance by the control port 10197 (V2S_MOD_PORT_APPS), one connection = one thread:
PING SHOW VERSION QUIT REFRESH, EVENT <name> <json> (backup_restored), FOCUS <app_sys> (show the window and light up
the application; the host sends it after open_mod from its Overview).

The window: the Watcher toggle (pressed / released), the TUN state, the rights (scheduler task: install once through
UAC, reinstall, remove), the instances with their programs (apps) and the subgroups by proxy type with the chosen
proxies (apps_picker.py). After every change: apps_model.save (settings.json "apps"), REFRESH to the host (its
Overview redraws), Watcher.wake(). A 2 s watch of settings.json picks up outside changes (restore of a backup).

Chains (MODS_CONTRACT.md, "Mod apps: a chain inside an application"): every application row has "⛓ Цепочка" - the
mini editor of the application's chain under the row (chain_strip.ChainStrip, compact): the first chain of its
chain subgroup, or a draft (bridge1 = the app's VLESS group). The exit picked with the right ( + ) creates the chain
(chains_model.new_chain, owner = the app) and puts the chain subgroup FIRST in the app's fallback order; both keys
("chains", "apps") are saved and chains_model.notify("apps") tells the host and the mod "chains". "Расширенно…" opens
the mod "chains" and sends it FOCUS <chain id>. Names and globes come from "chains" and its state.json, re-read by
the watch thread every few seconds and on REFRESH.
Globes (globe_check, decision of the user 08.11.2026): a click on a globe checks now - the wheel while it runs, then
green, or red for 2 s: a proxy of a subgroup - generate_204 through its local port (chain_runtime.probe); a chain of
a chain subgroup and the total globe of the mini editor - through the chain port; hop 1 of the mini editor - through
the port of its node; hop k - the mod "chains" is asked (CHECK <chain id> <k>: the probe ports are its own).
The picture of a created chain is the one of its card in the mod "chains": the watch thread asks it VIEWS (a view per
chain, chain_strip.view_to_dict) and the mini editor draws that view; the mod not running / old, or the chain just
changed here (until a VIEWS asked after the change comes) - our own chain_strip.view_of. "Выбрать ▾" / "Другая ▾"
opens apps_chain_chooser: every assembled chain as its picture, the choice goes to use_chain.

Rule: the Tk thread never waits for the host, the TUN or schtasks - that work runs in threads, results come back
through _ui (a queue the Tk thread empties).

    pythonw mods/apps/main.py [--background]   (or: vless2socks.exe --mod apps [--background])
"""

from __future__ import annotations

import copy
import json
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
    MOD_DIR = HERE / "mods" / "apps"
else:
    MOD_DIR = Path(__file__).resolve().parent
    HERE = MOD_DIR.parent.parent
for _p in (str(HERE), str(MOD_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import apps_model  # noqa: E402
import app_list_page  # noqa: E402
import app_paths  # noqa: E402
import mod_update  # noqa: E402
import apps_host  # noqa: E402
import apps_picker  # noqa: E402
import apps_chain_chooser  # noqa: E402
import apps_watcher  # noqa: E402
import globe_check  # noqa: E402
import settings_manager  # noqa: E402
from apps_texts import t  # noqa: E402
try:
    import chains_model  # noqa: E402
except ImportError:                              # an older build without the mod "chains"
    chains_model = None
from vless2socks.ipc_server import env_port, mod_port_var, request_show_running_instance  # noqa: E402

MOD_ID = "apps"
APP_ID = "vless2socks.AppsConsole"              # its own taskbar group
CONSOLE_PORT = env_port(mod_port_var(MOD_ID), 10197)
CONTROL_MAX = 64 * 1024
CONTROL_READ_S = 2.0
UI_TICK_MS = 50
UI_IDLE_AFTER = 20                              # empty ticks in a row before the slow tick
UI_IDLE_TICK_MS = 200                           # the Tk thread looks for work this often when idle
WATCH_S = 2.0                                   # mtime poll of settings.json, TUN state
NODES_EVERY = 2                                 # NODE_LIST every this many watch ticks
TASK_EVERY = 30                                 # task_state (runs schtasks) every this many watch ticks
#: CPU (19.11.2026): with neither the Tk window shown nor the web view asking (WEB) for this long, the watch thread
#: only follows settings.json; NODE_LIST / chains / VIEWS / schtasks / the header wait until somebody looks again
WEB_ACTIVE_S = 30.0
GEOMETRY_KEY = "apps_console_geometry"
DEFAULT_WH = (560, 720)
FOCUS_MS = 4000                                 # how long FOCUS lights up an application
CHIPS_PER_LINE = 3
CHAINS_EVERY = 3                                # "chains" + its state.json every this many watch ticks (6 s)
CHAINS_MOD_ID = "chains"
CHAINS_FOCUS_TRIES = 30                         # FOCUS after open_mod: a mod just started needs a moment for its port
CHAINS_FOCUS_PAUSE_S = 0.3
CHAINS_CHECK_S = 20.0                           # CHECK <chain id> <k> to the mod "chains" (it waits for a probe)
CHAINS_VIEWS_S = 2.0                            # VIEWS to the mod "chains" (the pictures of its cards)
GLOBE_FONT = ("Segoe UI Emoji", 7)              # the small globes of the proxies / chains in the subgroups

C = {"bg": "#1e1e2e", "surface": "#181825", "card": "#252538", "control": "#313244", "hover": "#45475a",
     "text": "#cdd6f4", "subtext": "#a6adc8", "muted": "#6c7086", "red": "#f38ba8", "green": "#a6e3a1",
     "yellow": "#f9e2af", "blue": "#89b4fa", "peach": "#fab387", "teal": "#94e2d5", "purple": "#cba6f7"}
WATCHER_ON_BG = "#2b4536"                       # the pressed Watcher button

SCALE = 1.0
LOG: list = []


def px(v):
    if isinstance(v, tuple):
        return tuple(px(x) for x in v)
    return int(round(v * SCALE))


def log(msg: str) -> None:
    LOG.append(f"{time.strftime('%H:%M:%S')} {msg}")
    del LOG[:-200]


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


def chains_picker_module():
    """mods/chains/chains_picker (its SetPicker - the dialog of favorites, shared with the mod "chains"); the folder
    of the mod "chains" goes at the END of sys.path (never shadows a module of this mod)."""
    d = str(HERE / "mods" / CHAINS_MOD_ID)
    if d not in sys.path:
        sys.path.append(d)
    import chains_picker
    return chains_picker


def pick_set_dialog(parent, type_: str, **kw) -> Optional[dict]:
    """chains_picker.SetPicker(parent, type_, nodes=, apps_data=, colors=, title=, set_=, types=[..],
    reserve_check=fn(sid) -> reason or "", scale=).show() -> {"name", "proxies", "types"} | None."""
    return chains_picker_module().SetPicker(parent, type_, **kw).show()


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


def _dump(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def nodes_key(nodes: Optional[list]) -> str:
    """What of NODE_LIST the window shows (a change -> the globes and the chain mini editors updated in place)."""
    if nodes is None:
        return "-"
    return json.dumps([[n.get("sid"), n.get("name"), n.get("port"), bool(n.get("running")),
                        bool(n.get("transitioning")), n.get("proto"), n.get("chain_bridge")] for n in nodes],
                      ensure_ascii=False)


def nodes_shape(nodes: Optional[list]) -> str:
    """What of NODE_LIST needs a full redraw: the set of proxies, their names, ports and protos. A node starting /
    stopping / restarting (running, transitioning - e.g. NODE_RESTART of a chain exit node) or getting a chain bridge
    only updates in place: a full redraw rebuilt the chain mini editors and their boxes blinked (live 08.11.2026)."""
    if nodes is None:
        return "-"
    return json.dumps([[n.get("sid"), n.get("name"), n.get("port"), n.get("proto")] for n in nodes],
                      ensure_ascii=False)


def task_status_text(state: str) -> tuple[str, str]:
    """(text, colour key) of the rights line."""
    return {"ok": (t("task_ok"), "green"), "mihomo_old": (t("task_mihomo_old"), "yellow"),
            "outdated": (t("task_outdated"), "yellow"),
            "missing": (t("task_missing"), "yellow")}.get(state, (t("task_unknown"), "muted"))


def tun_lines(snap: dict, watcher_on: bool) -> tuple[str, str, str]:
    """(TUN line, its colour key, details line) from a Watcher snapshot."""
    state = snap.get("tun") or "stopped"
    apps = snap.get("apps") or []
    if state == "running":
        return t("tun_running"), "green", t("tun_apps", apps=", ".join(apps)) if apps else ""
    if state == "starting":
        return t("tun_starting"), "yellow", t("tun_apps", apps=", ".join(apps)) if apps else ""
    if not watcher_on:
        reason = t("tun_watcher_off")
    elif snap.get("result") == "paused":
        reason = t("tun_paused")
    elif snap.get("net_wait"):
        reason = t("tun_net_wait", error=snap.get("error") or "")
    elif snap.get("error"):
        reason = t("tun_error", error=snap["error"], sec=snap.get("retry_in", 0))
    elif snap.get("result") == "host_down":
        reason = t("tun_host_down")
    elif snap.get("result") == "empty":
        reason = t("tun_no_rules")
    else:
        reason = snap.get("msg") or ""
    return t("tun_stopped"), ("yellow" if snap.get("net_wait") else "red" if snap.get("error") else "muted"), reason


# ── window ──
class AppsConsole:
    def __init__(self, background: bool = False, host=None, watcher=None) -> None:
        import tkinter as tk
        self.tk = tk
        self._quitting = False
        self.background = background
        self._jobs: "queue.SimpleQueue" = queue.SimpleQueue()
        self.host = host or apps_host.HostAPI()
        # the TUN manager is chosen in a thread (task_state runs schtasks): no TUN start before it is set
        self.watcher = watcher or apps_watcher.Watcher(None, self.host, on_change=self._watcher_changed, log=log)
        self.task = "unknown"                    # ok | mihomo_old | outdated | missing | unknown | busy
        self.nodes: Optional[list] = None
        self.port_free: Optional[Callable[[int], bool]] = None   # chains_model.allocate_port(is_free=...)
        moved = self.migrate_service_chains()     # a service chain in a subgroup -> its copy (09.11.2026)
        self.data = apps_model.load()
        self._data_json = _dump(self.data)
        self._nodes_key = "-"
        self.highlight: Optional[str] = None
        self.pending_sub: dict[str, str] = {}    # app sys -> type chosen in "+ подгруппа", waiting for "Выбрать…"
        # chains: settings.json "chains" and its state.json (globes, ping, IP), the open mini editors, the drafts
        self.chains: dict = self._load_chains()
        self._chains_json = _dump(self.chains)
        self.chain_state: dict = {}
        self._state_json = _dump({})
        # the pictures of the chains as the mod "chains" draws them (VIEWS): {chain id: view dict + service / owner /
        # users / auto}; a chain changed here is "stale" until a VIEWS asked AFTER the change answers
        self.chain_views: dict[str, dict] = {}
        self._views_json = _dump({})
        self._views_req = 0                         # number of the last VIEWS asked
        self._views_stale: dict[str, int] = {}     # chain id -> _views_req when it was changed here
        self.views_request: Optional[Callable[[str], Optional[str]]] = None   # tests: line -> reply (None - silent)
        self.chain_chooser = apps_chain_chooser.pick_chain                     # tests put a fake here
        self.chain_open: set[str] = set()         # app sys with the mini editor shown
        self.chain_drafts: dict[str, list] = {}    # app sys -> hops of a chain not created yet
        self.chain_strips: dict[str, Any] = {}
        self.chain_dots: dict[str, list] = {}      # chain id -> its globes in the chain subgroup rows
        self.globes: dict[tuple, list] = {}       # check key -> its GlobeCanvas shown now (proxy / chain globes)
        self.checks: dict[tuple, tuple] = {}      # check key -> (manual check state, idle color when it was shown)
        self.probe: Optional[Callable[[int], bool]] = None   # tests put a fake here (default chain_runtime.probe)
        self._nodes_shape = "-"
        self.hop_picker = apps_picker.pick_hop     # tests put a fake here
        # favorites (chains "sets", 09.11.2026): the step of the wizard, the set dialog (chains_picker.SetPicker),
        # the question before a reserve stops running nodes - tests put fakes here
        self.set_chooser = apps_chain_chooser.pick_set_choice
        self.set_picker: Optional[Callable[..., Optional[dict]]] = None
        self.confirm: Optional[Callable[[str], bool]] = None
        self.widgets: dict[str, Any] = {}
        # the page "Приложения цепочки" (app_list_page, 13.11.2026): on the whole window, paths found in threads
        self.page: Optional[app_list_page.AppListPage] = None
        self.page_cid = ""
        self.page_host: Optional[app_list_page.PageHost] = None
        self.paths = app_paths.PathResolver(lambda key, found: self._ui(lambda: self._page_path(key, found)))
        self.reveal = app_list_page.reveal          # tests put a fake here
        self._tray = None
        self._start_server()                     # first: a taken port (second start) fails before any window
        _set_app_id()
        _set_dpi_aware()
        self.root = tk.Tk()
        self._tk_shown = not background          # watch thread: draws / asks the host only while somebody looks
        self._web_seen = 0.0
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
        self.root.minsize(px(420), px(300))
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
        self._start_tray()
        self._start_workers()
        self._take_jobs()
        self.render()
        self.update_header()
        if moved:
            self.status(self.migrated_text(moved))

    # ── threads -> Tk ──
    def _ui(self, fn: Callable[[], Any]) -> None:
        self._jobs.put(fn)

    def _take_jobs(self) -> None:
        # CPU (19.11.2026): 20 wake-ups a second only while work comes; idle for a second -> 5 a second
        try:
            first = self._jobs.get_nowait()
        except queue.Empty:
            first = None
        self._idle_ticks = 0 if first is not None else getattr(self, "_idle_ticks", 0) + 1
        delay = UI_TICK_MS if self._idle_ticks < UI_IDLE_AFTER else UI_IDLE_TICK_MS
        try:
            self._jobs_after = self.root.after(delay, self._take_jobs)
            if first is not None:
                self.root.after(0, self._job(first))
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

    def _bg(self, fn: Callable[[], Any], name: str = "apps-bg") -> None:
        threading.Thread(target=lambda: _quiet(fn), daemon=True, name=name).start()

    def _watcher_changed(self) -> None:
        self._ui(self.update_header)

    def _start_workers(self) -> None:
        lock = _INSTANCE                         # the control port is ours: the instance lock (main(); tests: None)
        if lock is not None:
            try:
                lock.take()
            except Exception as e:
                log(f"instance lock: {type(e).__name__}: {e}")

        def start_up():
            # 17.11.2026: the TUN / app watcher only after the previous copy is gone (after QUIT it frees the port
            # at once and stops its TUN later) - two copies never drive the TUN at the same time
            if lock is not None and lock.previous is not None:
                lock.wait_previous()
                if self._quitting:
                    return
            state = self._check_task()
            tun = apps_watcher.make_tun(lambda: state)
            if self.watcher.tun is None:
                self.watcher.tun = tun
            self.watcher.start()

        def watch():
            stamp = _mtime(settings_file())
            tick = 0
            was_active = True
            while not self._quitting:
                try:
                    now = _mtime(settings_file())
                    active = self._looked_at()
                    if active and not was_active:
                        tick = 0                     # somebody looks again: everything at once, the task too
                        self._recheck_task()
                    was_active = active
                    if now != stamp:
                        stamp = now
                        self.reload(outside=True)
                        self.reload_chains()
                        if active:
                            self.fetch_views()
                    elif not active:
                        pass                         # nobody looks: no NODE_LIST / VIEWS / schtasks / redraws
                    elif tick % CHAINS_EVERY == 0:
                        self.reload_chains()
                        self.fetch_views()
                    if active and tick % NODES_EVERY == 0:
                        self.fetch_nodes()
                    if active and tick and tick % TASK_EVERY == 0:
                        self._recheck_task()
                    if tick % max(1, int(mod_update.CHECK_EVERY_S / WATCH_S)) == 0:
                        stale = mod_update.is_stale(CODE_STAMP, code_stamp)
                        self._ui(lambda: self.update_notice.set(stale))
                    if active:
                        self._ui(self.update_header)
                except Exception as e:
                    log(f"watch: {e}")
                tick += 1
                time.sleep(WATCH_S)
        threading.Thread(target=lambda: _quiet(start_up), daemon=True, name="apps-start-up").start()
        threading.Thread(target=watch, daemon=True, name="apps-watch").start()

    def _looked_at(self) -> bool:
        """The Tk window is shown or the web view asked within WEB_ACTIVE_S (any thread)."""
        return bool(getattr(self, "_tk_shown", True)) or (
            time.monotonic() - float(getattr(self, "_web_seen", 0.0)) < WEB_ACTIVE_S)

    def _check_task(self) -> str:
        from vless2socks import app_tun
        try:
            state = app_tun.task_state()
        except Exception as e:
            log(f"task_state: {e}")
            state = "missing"
        self.task = state
        self._ui(self.update_header)
        return state

    def _recheck_task(self) -> None:
        """The task removed or gone stale outside this window (a new mihomo -> "mihomo_old"): the rights block shows
        it. The TUN manager stays: changing it here would stop a working TUN and could bring up UAC with nobody
        asking."""
        from vless2socks import app_tun
        was = self.task
        if was in ("busy", "unknown"):
            return
        try:
            state = app_tun.task_state()
        except Exception as e:
            log(f"task_state: {e}")
            return
        if state != was and self.task == was:
            self.task = state
            self._ui(self.update_header)

    # ── data ──
    def reload(self, outside: bool = False) -> None:
        """Any thread: re-read settings.json "apps"; a change is drawn on the Tk thread. A service chain put into a
        chain subgroup (an old version, by hand) is replaced by its copy first (migrate_service_chains)."""
        moved = self.migrate_service_chains()
        if moved:
            self.reload_chains()
        data = apps_model.load()
        text = _dump(data)
        if text == self._data_json:
            if moved:
                self._ui(lambda: self.status(self.migrated_text(moved)))
            return

        def apply():
            self.data = data
            self._data_json = text
            self.render()
            self.update_header()
            if outside:
                self.status(t("changed_outside"))
            if moved:
                self.status(self.migrated_text(moved))
        self._ui(apply)
        self.watcher.wake()

    # ── service On-Bridge chains are used only as copies (decision of the user 09.11.2026) ──
    def make_clone(self, chains: dict, cid: str, sys_name: str, app_name: str = "", nodes=None) -> Optional[dict]:
        """A new copy of the service chain `cid` for the application (chains_model.clone_chain, owner = the app) with
        its own port; None - not made (the reason is logged). `chains` is changed, not saved."""
        nodes = list(self.nodes or []) if nodes is None else nodes
        src = chains_model.find(chains, cid) or {}
        node = str(src.get("node") or "")
        what = chains_model.hop_title(chains_model.hop("proxy", node), nodes) if node and nodes else \
            str(src.get("name") or cid).replace("On-Bridge · ", "")
        # "Discord · wg-NL-FREE-257": the original is named by the "⧉ копия ..." of the picture
        name = f"{app_name} · {what}" if app_name else ""
        try:
            clone = chains_model.clone_chain(chains, cid, nodes, owner=sys_name, name=name)
        except Exception as e:
            log(f"chains: copy of {cid}: {type(e).__name__}: {e}")
            return None
        try:
            chains_model.allocate_port(chains, clone["id"], node_ports=nodes, is_free=self.port_free)
        except Exception as e:                       # the mod "chains" gives it when it starts the chain
            log(f"chain port: {e}")
        return clone

    def clone_for(self, chains: dict, cid: str, sys_name: str, app_name: str = "") -> tuple:
        """(the copy of the service chain `cid` of this application, made now): the existing one, else a new one."""
        have = chains_model.clone_of(chains, cid, owner=sys_name)
        if have is not None:
            return have, False
        return self.make_clone(chains, cid, sys_name, app_name), True

    def migrate_service_chains(self) -> list:
        """Any thread: a service On-Bridge chain in the chain subgroup of an application (the version before
        09.11.2026 put it there directly) is replaced by the app's copy - the existing one or a new one - at the
        same place. On FRESH data of both keys ("chains" saved first: the copy exists before "apps" names it);
        idempotent - a second run finds nothing. [(original name, copy name, app name)] of what was replaced."""
        if chains_model is None:
            return []
        try:
            chains = chains_model.load()
            apps = apps_model.load()
        except Exception as e:
            log(f"chains: migrate: {type(e).__name__}: {e}")
            return []
        moved, made = [], False
        for inst in apps.get("instances") or []:
            for app in inst.get("apps") or []:
                for sub in app.get("subs") or []:
                    if sub.get("proto") != apps_model.CHAIN:
                        continue
                    ids = []
                    for x in sub.get("proxies") or []:
                        src = chains_model.find(chains, x)
                        if src is not None and chains_model.is_service(src):
                            clone, new = self.clone_for(chains, x, app["sys"], app.get("name") or "")
                            if clone is not None:
                                made = made or new
                                moved.append((src.get("name") or x, clone.get("name") or clone["id"],
                                              app.get("name") or app["sys"]))
                                x = clone["id"]
                        if x not in ids:
                            ids.append(x)
                    sub["proxies"] = ids
        if not moved:
            return []
        try:
            if made:
                chains_model.save(chains)
            apps_model.save(apps)
        except Exception as e:
            log(f"chains: migrate save: {type(e).__name__}: {e}")
            return []
        log("chains: " + "; ".join(f"{o} -> {c} ({a})" for o, c, a in moved))
        self._bg(lambda: chains_model.notify("apps"), "apps-chains-notify")
        return moved

    @staticmethod
    def migrated_text(moved: list) -> str:
        return "; ".join(t("chain_migrated", orig=o, name=c, app=a) for o, c, a in moved)

    def fetch_nodes(self) -> None:
        """Any thread but Tk: NODE_LIST; a change in what the window shows is drawn."""
        nodes = self.host.node_list()
        key = nodes_key(nodes)
        shape = nodes_shape(nodes)

        def apply():
            self.nodes = nodes if nodes is not None else self.nodes
            changed = key != self._nodes_key
            reshaped = shape != self._nodes_shape
            self._nodes_key, self._nodes_shape = key, shape
            if reshaped:
                self.render()
            elif changed:                        # running / transitioning / chain bridge: in place (no blinking)
                self.update_proxy_globes()
                self.update_chain_views()
            self.update_header()
        self._ui(apply)

    def refresh_once(self) -> None:
        def work():
            self.reload()
            self.reload_chains()
            self.fetch_nodes()
            self.fetch_views()
        self._bg(work, "apps-refresh")

    @staticmethod
    def _load_chains() -> dict:
        if chains_model is None:
            return {"chains": []}
        try:
            return chains_model.load()
        except Exception as e:
            log(f"chains: {e}")
            return {"chains": []}

    def reload_chains(self) -> None:
        """Any thread but Tk: re-read "chains" (names are shared with the mod "chains") and its state.json (globes,
        ping, exit IP). A new name / hop -> redraw; only a new state -> the mini editors and dots are updated."""
        if chains_model is None:
            return
        moved = self.migrate_service_chains()
        if moved:
            self.reload()                            # the app's subgroup names the copy now
        chains = self._load_chains()
        try:
            state = chains_model.load_state()
        except Exception:
            state = {}
        ctext, stext = _dump(chains), _dump(state)
        if ctext == self._chains_json and stext == self._state_json:
            return

        def apply():
            changed = ctext != self._chains_json
            if changed:
                self._mark_stale(self._changed_ids(self.chains, chains))
            self.chains, self._chains_json = chains, ctext
            self.chain_state, self._state_json = state, stext
            if changed:
                self.render()
            else:
                self.update_chain_views()
        self._ui(apply)

    # ── the pictures of the chains from the mod "chains" (VIEWS) ──
    def _views_send(self, line: str) -> Optional[str]:
        """One request to the mod "chains" (its control port); None - not installed / not running."""
        if self.views_request is not None:
            return self.views_request(line)
        import mod_host
        m = mod_host.find(CHAINS_MOD_ID)
        if m is None:
            return None
        return mod_host.request_control(m, line, timeout=CHAINS_VIEWS_S)

    @staticmethod
    def parse_views(reply: Optional[str]) -> dict:
        """{chain id: view dict} of a VIEWS answer; {} - no answer, an old mod ("UNKNOWN") or an error."""
        try:
            d = json.loads(reply or "")
        except ValueError:
            return {}
        if not isinstance(d, dict) or d.get("ok") is not True or not isinstance(d.get("views"), list):
            return {}
        out: dict[str, dict] = {}
        for v in d["views"]:
            if isinstance(v, dict) and isinstance(v.get("id"), str) and v["id"]:
                out[v["id"]] = v
        return out

    def fetch_views(self) -> None:
        """Any thread but Tk: VIEWS to the mod "chains"; a change is drawn in place (update_chain_views)."""
        if chains_model is None:
            return
        self._views_req += 1
        req = self._views_req
        try:
            views = self.parse_views(self._views_send("VIEWS"))
        except Exception as e:
            log(f"chains VIEWS: {type(e).__name__}: {e}")
            views = {}
        text = _dump(views)

        def apply():
            fresh = [cid for cid, mark in self._views_stale.items() if mark < req]
            for cid in fresh:                        # asked after the change here: the mod "chains" knows it
                del self._views_stale[cid]
            if text == self._views_json and not fresh:
                return
            self.chain_views, self._views_json = views, text
            self.update_chain_views()
        self._ui(apply)

    def _mark_stale(self, cids) -> None:
        """Chains changed here: their picture is our own view_of until a VIEWS asked after now answers."""
        for cid in cids:
            if cid:
                self._views_stale[cid] = self._views_req

    @staticmethod
    def _changed_ids(old: dict, new: dict) -> list:
        before = {c.get("id"): _dump(c) for c in (old or {}).get("chains") or [] if isinstance(c, dict)}
        after = {c.get("id"): _dump(c) for c in (new or {}).get("chains") or [] if isinstance(c, dict)}
        return [cid for cid in set(before) | set(after) if before.get(cid) != after.get(cid)]

    def mod_view(self, chain: Optional[dict]):
        """The ChainView of `chain` the mod "chains" sent, if it is about the chain as we have it now (not stale, the
        same name and hops); else None."""
        import chain_strip
        if not chain:
            return None
        cid = str(chain.get("id") or "")
        d = self.chain_views.get(cid)
        if d is None:
            return None
        # changed here and not asked since: still the mod's picture when it is about the same chain (same name and
        # hops, checked below) - our own view_of would show the old state.json (live 09.11.2026: "остановлена"
        # while the mod chains said "работает" right after an unrelated edit of the apps)
        view = chain_strip.view_from_dict(d)
        if view is None:
            return None
        refs = [str(h.get("ref") or "") for h in chain.get("hops") or []]
        if [h.ref for h in view.hops] != refs or (chain.get("name") and view.name != chain["name"]):
            return None
        return view

    def view_for_chain(self, chain: dict):
        """The picture of a created chain: the mod's view, else our own view_of (settings.json + state.json)."""
        import chain_strip
        view = self.mod_view(chain)
        if view is not None:
            return view
        return chain_strip.view_of(chain, self.chain_state, self.nodes or [], self.data, data=self.chains)

    def commit(self) -> None:
        """After every change: store, tell the host (REFRESH), wake the Watcher, redraw."""
        self.data = apps_model.save(self.data)
        self._data_json = _dump(self.data)
        self._bg(self.host.refresh, "apps-host-refresh")
        self.watcher.wake()
        self.render()
        self.update_header()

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

    def _button(self, parent, text, accent, command, font=9, pad=6, bg=None):
        tk = self.tk
        rest = bg or C["control"]
        b = tk.Label(parent, text=text, bg=rest, fg=accent, cursor="hand2", font=("Segoe UI", font, "bold"),
                     padx=px(pad), pady=px(2))
        b.bind("<Button-1>", lambda e: command())
        b.bind("<Enter>", lambda e: b.configure(bg=C["hover"]))
        b.bind("<Leave>", lambda e: b.configure(bg=getattr(b, "rest_bg", rest)))
        return b

    def _build_chrome(self) -> None:
        tk = self.tk
        from tooltip import Tooltip
        head = tk.Frame(self.root, bg=C["surface"])
        head.pack(fill=tk.X)
        line1 = tk.Frame(head, bg=C["surface"])
        line1.pack(fill=tk.X)
        tk.Label(line1, text=t("head"), bg=C["surface"], fg=C["text"], font=("Segoe UI", 11, "bold")).pack(
            side=tk.LEFT, padx=px((10, 4)), pady=px((8, 2)))
        self.lbl_link = tk.Label(line1, text="●", bg=C["surface"], fg=C["muted"], font=("Segoe UI", 9))
        self.lbl_link.pack(side=tk.LEFT, pady=px((8, 2)))
        self.btn_main = self._button(line1, t("go_main"), C["blue"], self.go_main, font=9, pad=8)
        self.btn_main.pack(side=tk.RIGHT, padx=px((4, 10)), pady=px((8, 2)))

        line2 = tk.Frame(head, bg=C["surface"])
        line2.pack(fill=tk.X, pady=px((4, 2)))
        # the Watcher: a toggle that looks pressed (sunken) when on, raised when off
        self.btn_watcher = tk.Label(line2, text="", font=("Segoe UI", 10, "bold"), bd=px(2), padx=px(12), pady=px(3),
                                    cursor="hand2")
        self.btn_watcher.pack(side=tk.LEFT, padx=px((10, 8)))
        self.btn_watcher.bind("<Button-1>", lambda e: self.toggle_watcher())
        self.watcher_tip = Tooltip(self.btn_watcher, lambda: t("watcher_tip"))
        tun_box = tk.Frame(line2, bg=C["surface"])
        tun_box.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.lbl_tun = tk.Label(tun_box, text="", bg=C["surface"], fg=C["muted"], font=("Segoe UI", 10, "bold"),
                                anchor="w")
        self.lbl_tun.pack(fill=tk.X)
        self.lbl_tun_info = tk.Label(tun_box, text="", bg=C["surface"], fg=C["subtext"], font=("Segoe UI", 8),
                                     anchor="w", justify=tk.LEFT, wraplength=px(380))
        self.lbl_tun_info.pack(fill=tk.X)

        rights = tk.Frame(head, bg=C["surface"])
        rights.pack(fill=tk.X, pady=px((4, 8)))
        tk.Label(rights, text=t("rights"), bg=C["surface"], fg=C["subtext"], font=("Segoe UI", 9, "bold")).pack(
            side=tk.LEFT, padx=px((10, 4)))
        self.task_btns = tk.Frame(rights, bg=C["surface"])
        self.task_btns.pack(side=tk.RIGHT, padx=px((4, 10)))
        self.lbl_task = tk.Label(rights, text="", bg=C["surface"], fg=C["muted"], font=("Segoe UI", 8), anchor="w",
                                 justify=tk.LEFT, wraplength=px(250))
        self.lbl_task.pack(side=tk.LEFT, fill=tk.X, expand=True)
        # the text takes what the buttons leave (wraps only in a narrow window)
        self.lbl_task.bind("<Configure>", lambda e: self.lbl_task.configure(wraplength=max(px(120), e.width - px(4))))
        self.lbl_tun_info.bind("<Configure>", lambda e: self.lbl_tun_info.configure(
            wraplength=max(px(160), e.width - px(4))))
        self.btn_task_install = self._button(self.task_btns, t("task_install"), C["peach"], self.install_task, font=8)
        self.btn_task_reinstall = self._button(self.task_btns, t("task_reinstall"), C["subtext"], self.install_task, font=8)
        self.btn_task_remove = self._button(self.task_btns, t("task_remove"), C["red"], self.remove_task, font=8)

        # status line: shown only while it has a text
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

    def status(self, text: str) -> None:
        self.lbl_status.configure(text=text)
        if self.page is not None:                     # the window shows the page: its own status line
            self.page.set_status(text)
            return
        if text:
            self.lbl_status.pack(fill=self.tk.X, padx=px(10), pady=px((4, 0)), before=self.body)
        else:
            self.lbl_status.pack_forget()

    # ── header ──
    def update_header(self) -> None:
        on = bool(self.data.get("watcher"))
        b = self.btn_watcher
        if on:
            b.configure(text=t("watcher_on"), relief=self.tk.SUNKEN, bg=WATCHER_ON_BG, fg=C["green"])
        else:
            b.configure(text=t("watcher_off"), relief=self.tk.RAISED, bg=C["control"], fg=C["muted"])
        snap = self.watcher.snapshot() if hasattr(self.watcher, "snapshot") else {}
        line, color, info = tun_lines(snap, on)
        self.lbl_tun.configure(text=line, fg=C[color])
        self.lbl_tun_info.configure(text=info, fg=C["red"] if snap.get("error") and on and not snap.get("net_wait") else C["subtext"])
        host_up = snap.get("host") if snap.get("host") is not None else (self.nodes is not None)
        self.lbl_link.configure(fg=C["green"] if host_up else C["muted"])
        text, tcolor = task_status_text(self.task)
        self.lbl_task.configure(text=text, fg=C[tcolor])
        for btn in (self.btn_task_install, self.btn_task_reinstall, self.btn_task_remove):
            btn.pack_forget()
        if self.task == "missing":
            self.btn_task_install.pack(side=self.tk.LEFT, padx=px(2))
        elif self.task in ("ok", "mihomo_old", "outdated"):
            self.btn_task_reinstall.configure(fg=C["subtext"] if self.task == "ok" else C["peach"])
            self.btn_task_reinstall.pack(side=self.tk.LEFT, padx=px(2))
            self.btn_task_remove.pack(side=self.tk.LEFT, padx=px(2))

    def toggle_watcher(self, ask: Optional[Callable[[], bool]] = None) -> None:
        on = not self.data.get("watcher")
        if on and self.task in ("missing", "outdated"):      # not "mihomo_old": that task works, nothing to ask
            if ask is None:
                from tkinter import messagebox
                ask = lambda: messagebox.askyesno(t("err_title"), t("ask_install"), parent=self.root)
            if ask():
                self.install_task()
        self.data["watcher"] = on
        self.commit()

    def set_watcher(self, on: bool) -> None:
        if bool(self.data.get("watcher")) != on:
            self.toggle_watcher(ask=lambda: False)

    # ── rights (scheduler task, UAC once) ──
    def install_task(self, work: Optional[Callable[[], None]] = None) -> None:
        self._task_job(work, removing=False)

    def remove_task(self, ask: Optional[Callable[[], bool]] = None, work: Optional[Callable[[], None]] = None) -> None:
        if ask is None:
            from tkinter import messagebox
            ask = lambda: messagebox.askyesno(t("err_title"), t("ask_remove_task"), parent=self.root)
        if ask():
            self._task_job(work, removing=True)

    def _task_job(self, work: Optional[Callable[[], None]], removing: bool) -> None:
        if self.task == "busy":
            return
        from vless2socks import app_tun
        work = work or (app_tun.uninstall_task if removing else app_tun.install_task)
        self.task = "busy"
        self.update_header()

        def run():
            # A running TUN holds mihomo.exe: the Watcher stops it and starts nothing while the setup works. The new
            # manager goes in before resume(): a step between them would start the old one (UAC with nobody asking).
            try:
                try:
                    if self.watcher.pause():
                        work()
                        msg = t("task_removed" if removing else "task_installed")
                    else:
                        msg = t("task_failed", error=t("task_tun_up"))
                except Exception as e:
                    msg = t("task_failed", error=str(e) or type(e).__name__)
                log(msg)
                state = self._check_task()
                self._ui(lambda: self.status(msg))
                self.watcher.set_tun(apps_watcher.make_tun(lambda: state))
            finally:
                self.watcher.resume()
        self._bg(run, "apps-task")

    # ── list ──
    def render(self) -> None:
        tk = self.tk
        try:
            y = self.canvas.yview()[0]
        except tk.TclError:
            y = 0.0
        for c in self.list.winfo_children():
            c.destroy()
        self.widgets = {}
        self.chain_strips = {}
        self.chain_dots = {}
        self.globes = {}
        self._dups = apps_model.duplicate_exes(self.data)
        if not self.data["instances"]:
            tk.Label(self.list, text=t("empty"), bg=C["bg"], fg=C["muted"], font=("Segoe UI", 9), justify=tk.LEFT,
                     wraplength=px(420)).pack(anchor="w", padx=px(12), pady=px((12, 4)))
        for inst in self.data["instances"]:
            self._instance_card(inst)
        add = self._button(self.list, t("add_instance"), C["green"], self.add_instance, font=10, pad=10)
        add.pack(anchor="w", padx=px(10), pady=px((10, 14)))
        self.widgets["add_instance"] = add
        self.list.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self.canvas.yview_moveto(y)
        self._page_refresh()

    def _name_label(self, parent, text, bg, font, on_rename):
        lbl = self.tk.Label(parent, text=text, bg=bg, fg=C["text"], font=font, cursor="xterm")
        lbl.bind("<Double-Button-1>", lambda e: self.start_rename(lbl, text, on_rename))
        return lbl

    def _instance_card(self, inst: dict) -> None:
        tk = self.tk
        iid = inst["id"]
        card = tk.Frame(self.list, bg=C["card"], highlightthickness=1, highlightbackground=C["control"])
        card.pack(fill=tk.X, padx=px((8, 6)), pady=px((8, 0)))
        self.widgets[f"inst:{iid}"] = card
        row = tk.Frame(card, bg=C["card"])
        row.pack(fill=tk.X, padx=px(8), pady=px((6, 2)))
        name = self._name_label(row, inst["name"], C["card"], ("Segoe UI", 11, "bold"),
                                lambda v: self.rename_instance(iid, v))
        name.pack(side=tk.LEFT)
        self.widgets[f"inst_name:{iid}"] = name
        b_del = self._button(row, t("delete"), C["red"], lambda: self.delete_instance(iid), font=9, pad=6)
        b_del.pack(side=tk.RIGHT, padx=px((4, 0)))
        b_add = self._button(row, t("add_program"), C["blue"], lambda: self.add_program_menu(iid, b_add), font=9)
        b_add.pack(side=tk.RIGHT)
        self.widgets[f"inst_add:{iid}"] = b_add
        self.widgets[f"inst_del:{iid}"] = b_del
        var = tk.BooleanVar(master=self.root, value=inst["auto"])
        cb = tk.Checkbutton(card, text=t("auto"), variable=var, command=lambda: self.set_auto(iid, var.get()),
                            bg=C["card"], fg=C["subtext"], activebackground=C["card"], activeforeground=C["text"],
                            selectcolor=C["control"], font=("Segoe UI", 9), bd=0, highlightthickness=0)
        cb.var = var
        cb.pack(anchor="w", padx=px(6))
        self.widgets[f"inst_auto:{iid}"] = cb
        if not inst["apps"]:
            tk.Label(card, text=t("no_apps"), bg=C["card"], fg=C["muted"], font=("Segoe UI", 9)).pack(
                anchor="w", padx=px(12), pady=px((2, 8)))
        for app in inst["apps"]:
            self._app_block(card, inst, app)
        tk.Frame(card, bg=C["card"], height=px(6)).pack(fill=tk.X)

    def _chip(self, parent, text, bg=None, fg=None, font=8):
        return self.tk.Label(parent, text=f" {text} ", bg=bg or C["control"], fg=fg or C["muted"],
                             font=("Segoe UI", font))

    def _app_block(self, card, inst: dict, app: dict) -> None:
        tk = self.tk
        sys_name = app["sys"]
        lit = self.highlight == sys_name
        box = tk.Frame(card, bg=C["surface"], highlightthickness=px(2) if lit else 0,
                       highlightbackground=C["peach"])
        box.pack(fill=tk.X, padx=px((14, 8)), pady=px((6, 0)))
        self.widgets[f"app:{sys_name}"] = box
        row = tk.Frame(box, bg=C["surface"])
        row.pack(fill=tk.X, padx=px(6), pady=px((5, 2)))
        name = self._name_label(row, app["name"], C["surface"], ("Segoe UI", 10, "bold"),
                                lambda v: self.rename_app(sys_name, v))
        name.pack(side=tk.LEFT)
        self.widgets[f"app_name:{sys_name}"] = name
        chip = self._chip(row, sys_name)
        chip.pack(side=tk.LEFT, padx=px((6, 0)))
        self.widgets[f"app_sys:{sys_name}"] = chip
        from tooltip import Tooltip
        Tooltip(chip, lambda: t("sys_tip"))
        tk.Label(row, text=app["exe"], bg=C["surface"], fg=C["subtext"], font=("Segoe UI", 9)).pack(
            side=tk.LEFT, padx=px((6, 0)))
        b_del = self._button(row, t("delete"), C["red"], lambda: self.delete_app(sys_name), font=8, pad=5)
        b_del.pack(side=tk.RIGHT, padx=px((3, 0)))
        b_tr = self._button(row, t("traffic"), C["teal"], lambda: self.traffic(sys_name), font=8, pad=5)
        b_tr.pack(side=tk.RIGHT)
        Tooltip(b_tr, lambda: t("traffic_tip"))
        opened = sys_name in self.chain_open
        b_ch = self._button(row, t("chain_btn"), C["peach"], lambda: self.toggle_chain(sys_name), font=8, pad=5,
                            bg=C["hover"] if opened else None)
        b_ch.rest_bg = C["hover"] if opened else C["control"]
        b_ch.configure(relief=tk.SUNKEN if opened else tk.FLAT, bd=1 if opened else 0)
        b_ch.pack(side=tk.RIGHT, padx=px((0, 3)))
        Tooltip(b_ch, lambda: t("chain_btn_tip"))
        self.widgets[f"app_chain:{sys_name}"] = b_ch
        self.widgets[f"app_traffic:{sys_name}"] = b_tr
        self.widgets[f"app_del:{sys_name}"] = b_del
        others = [s for s in self._dups.get(app["exe"].lower(), []) if s != sys_name]
        if others:
            warn = tk.Label(box, text=t("dup_exe", exe=app["exe"], others=", ".join(others)), bg=C["surface"],
                            fg=C["yellow"], font=("Segoe UI", 8), anchor="w", justify=tk.LEFT, wraplength=px(440))
            warn.pack(fill=tk.X, padx=px(8))
            self.widgets[f"app_dup:{sys_name}"] = warn
        if sys_name in self.chain_open:
            self._chain_editor(box, app)
        for i, sub in enumerate(app["subs"]):
            self._sub_row(box, app, sub, i)
        self._add_sub_row(box, app)

    def _sub_row(self, box, app: dict, sub: dict, index: int) -> None:
        tk = self.tk
        sys_name, proto = app["sys"], sub["proto"]
        key = apps_model.sub_sys(app, proto)
        sr = tk.Frame(box, bg=C["surface"])
        sr.pack(fill=tk.X, padx=px((14, 6)), pady=px((3, 0)))
        self.widgets[f"sub:{key}"] = sr
        line = tk.Frame(sr, bg=C["surface"])
        line.pack(fill=tk.X)
        chip = self._chip(line, key)
        chip.pack(side=tk.LEFT)
        self.widgets[f"sub_sys:{key}"] = chip
        chain = proto == apps_model.CHAIN
        shown = f"{apps_model.CHAIN_ICON} {apps_model.proto_title(proto)}" if chain else apps_model.proto_title(proto)
        tk.Label(line, text=shown, bg=C["surface"], fg=C["peach"] if chain else C["purple"],
                 font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=px((6, 0)))
        b_rm = self._button(line, t("remove_sub"), C["red"], lambda: self.remove_sub(sys_name, proto), font=8, pad=4)
        b_rm.pack(side=tk.RIGHT, padx=px((2, 0)))
        b_down = self._button(line, t("down"), C["subtext"], lambda: self.move_sub(sys_name, proto, 1), font=8, pad=4)
        b_down.pack(side=tk.RIGHT, padx=px((2, 0)))
        b_up = self._button(line, t("up"), C["subtext"], lambda: self.move_sub(sys_name, proto, -1), font=8, pad=4)
        b_up.pack(side=tk.RIGHT, padx=px((2, 0)))
        grip = tk.Label(line, text="≡", bg=C["surface"], fg=C["subtext"], font=("Segoe UI", 11),
                        cursor="sb_v_double_arrow")
        grip.pack(side=tk.RIGHT, padx=px((4, 2)))
        grip.bind("<ButtonRelease-1>", lambda e: self.grip_release(sys_name, proto, e.y_root))
        from tooltip import Tooltip
        Tooltip(grip, lambda: t("sub_grip_tip"))
        self.widgets[f"sub_grip:{key}"] = grip
        if chain:                                    # chains are edited in the mini editor
            b_pick = self._button(line, t("chain_edit"), C["blue"], lambda: self.toggle_chain(sys_name, True), font=8)
        else:
            b_pick = self._button(line, t("choose"), C["blue"], lambda: self.open_picker(sys_name, proto), font=8)
        b_pick.pack(side=tk.RIGHT, padx=px((2, 2)))
        self.widgets[f"sub_pick:{key}"] = b_pick
        self.widgets[f"sub_up:{key}"] = b_up
        self.widgets[f"sub_down:{key}"] = b_down
        self.widgets[f"sub_rm:{key}"] = b_rm
        chips = tk.Frame(sr, bg=C["surface"])
        chips.pack(fill=tk.X, padx=px((4, 0)), pady=px((2, 2)))
        if not sub["proxies"]:
            tk.Label(chips, text=t("no_proxies"), bg=C["surface"], fg=C["muted"], font=("Segoe UI", 8)).pack(anchor="w")
        if chain:
            for n, cid in enumerate(sub["proxies"]):
                self._chain_chip(chips, key, n, cid)
            return
        for n, sid in enumerate(sub["proxies"]):
            node = apps_host.by_sid(self.nodes, sid)
            pc = tk.Frame(chips, bg=C["control"])
            pc.grid(row=n // CHIPS_PER_LINE, column=n % CHIPS_PER_LINE, sticky="w", padx=px((0, 4)), pady=px((0, 2)))
            tk.Label(pc, text=f"{n + 1}", bg=C["control"], fg=C["muted"], font=("Segoe UI", 7)).pack(
                side=tk.LEFT, padx=px((4, 0)))
            g = self._globe(pc, ("proxy", sid), self._proxy_dot(sid), lambda s=sid: self.probe_node(s), C["control"])
            g.pack(side=tk.LEFT, padx=px((2, 0)))
            tk.Label(pc, text=apps_host.shown_name(node, sid), bg=C["control"], fg=C["text"],
                     font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=px((1, 5)))
            self.widgets[f"proxy:{key}:{sid}"] = pc
            self.widgets[f"proxy_globe:{key}:{sid}"] = g

    def _proxy_dot(self, sid: str) -> str:
        """The idle color of a proxy globe: green - its node runs, gray - stopped, red - the host has no such proxy."""
        node = apps_host.by_sid(self.nodes, sid)
        if self.nodes is not None and node is None:
            return C["red"]
        return C["green"] if node and node.get("running") else C["muted"]

    def update_proxy_globes(self) -> None:
        for key in [k for k in self.globes if k[0] == "proxy"]:
            self.set_globe_idle(key, self._proxy_dot(key[1]))

    # ── manual checks (a click on a globe) ──
    def _globe(self, parent, key: tuple, idle: str, check: Callable[[], Any], bg: str):
        g = globe_check.GlobeCanvas(parent, bg=bg, fg=idle, font=GLOBE_FONT, spin_color=C["blue"], pad=0,
                                    on_click=lambda: self.run_globe(key, check))
        g.idle = idle
        self.globes.setdefault(key, []).append(g)
        self._paint_globe(g, key)
        from tooltip import Tooltip
        Tooltip(g.widget, lambda: t("globe_tip"))
        return g

    def _paint_globe(self, g, key: tuple) -> None:
        st = self.checks.get(key)
        if st is not None and st[0] == "ok" and st[1] != g.idle:      # a newer automatic state wins over green
            self.checks.pop(key, None)
            st = None
        try:
            if st is None:
                g.spinner.stop()
                g.config(fg=g.idle)
            else:
                g.show(st[0], C, g.idle)
        except self.tk.TclError:
            pass

    def set_globe_idle(self, key: tuple, idle: str) -> None:
        for g in self.globes.get(key, []):
            g.idle = idle
            self._paint_globe(g, key)

    def run_globe(self, key: tuple, check: Callable[[], Any], thread=None) -> bool:
        """A click on a proxy / chain globe: `check()` in a thread, the wheel, then green or red for 2 s."""
        def show(state: str) -> None:
            if state == "idle":
                self.checks.pop(key, None)
            else:
                shown = self.globes.get(key) or []
                self.checks[key] = (state, shown[0].idle if shown else "")
            for g in self.globes.get(key, []):
                self._paint_globe(g, key)
        return globe_check.run_check(self.root, check, show, key=("apps",) + key, thread=thread)

    def _probe(self, port) -> bool:
        try:
            port = int(port or 0)
        except (TypeError, ValueError):
            return False
        if not port:
            return False
        if self.probe is not None:
            return bool(self.probe(port))
        from vless2socks import chain_runtime
        ok, _ms = chain_runtime.probe(port)
        return bool(ok)

    def probe_node(self, sid: str) -> bool:
        """generate_204 through the local port of the proxy (its node must run)."""
        node = apps_host.by_sid(self.nodes, sid)
        return bool(node) and self._probe(apps_host.node_port(node))

    def probe_chain(self, cid: str) -> bool:
        chain = chains_model.find(self.chains, cid) if chains_model is not None else None
        return bool(chain) and self._probe((chain or {}).get("port"))

    def _chains_check(self, cid: str, index: int) -> bool:
        """CHECK <chain id> <index> to the mod "chains" (the probe ports of a chain are its own); not running - False."""
        import mod_host
        m = mod_host.find(CHAINS_MOD_ID)
        if m is None:
            return False
        reply = mod_host.request_control(m, f"CHECK {cid} {int(index)}", timeout=CHAINS_CHECK_S)
        try:
            return bool(json.loads(reply or "").get("ok"))
        except (ValueError, AttributeError):
            return False

    def hop1_ports(self, chain: Optional[dict], hops: list) -> list:
        ports: list = []
        st = self.chain_state.get(chain["id"]) if chain and isinstance(self.chain_state, dict) else None
        if isinstance(st, dict) and st.get("via") and st.get("running", True):
            ports.append(int(st["via"]))
        for _sid, port, up in chains_model.hop1_candidates({"hops": hops}, self.nodes or [], self.data) or []:
            if up and port and int(port) not in ports:
                ports.append(int(port))
        return ports

    def chain_globe_check(self, sys_name: str, index: int, thread=None) -> bool:
        """A click on a globe of the mini editor: -1 the chain port, 0 the node of hop 1, k - the mod "chains"."""
        _, app = apps_model.find_app(self.data, sys_name)
        if app is None or chains_model is None:
            return False
        chain = self.app_chain(app)
        hops = list(chain["hops"]) if chain is not None else list(self.draft_hops(app))

        def check() -> bool:
            if index < 0:
                return chain is not None and self.probe_chain(chain["id"])
            if index == 0:
                return any(self._probe(p) for p in self.hop1_ports(chain, hops))
            return chain is not None and self._chains_check(chain["id"], index)
        key = ("chain_hop", sys_name, index)

        def show(state: str) -> None:
            if state == "idle":
                self.checks.pop(key, None)
            else:
                self.checks[key] = (state, "")
            strip = self.chain_strips.get(sys_name)
            if strip is not None:
                try:
                    strip.show_check(index, state)
                except self.tk.TclError:
                    pass
        return globe_check.run_check(self.root, check, show, key=("apps",) + key, thread=thread)

    def _chain_chip(self, chips, key: str, n: int, cid: str) -> None:
        """One chain of a chain subgroup: its place, the globe of the last check, its user name (from "chains")."""
        tk = self.tk
        known = chains_model is not None and chains_model.find(self.chains, cid) is not None
        pc = tk.Frame(chips, bg=C["control"])
        pc.grid(row=n // CHIPS_PER_LINE, column=n % CHIPS_PER_LINE, sticky="w", padx=px((0, 4)), pady=px((0, 2)))
        tk.Label(pc, text=f"{n + 1}", bg=C["control"], fg=C["muted"], font=("Segoe UI", 7)).pack(
            side=tk.LEFT, padx=px((4, 0)))
        dot = self._globe(pc, ("chain", cid), self._chain_dot(cid, known), lambda: self.probe_chain(cid), C["control"])
        dot.pack(side=tk.LEFT, padx=px((2, 0)))
        dot.chain_known = known
        name = apps_model.chain_name(self.chains, cid) if known else f"{cid} ({t('chain_missing')})"
        lbl = tk.Label(pc, text=name, bg=C["control"], fg=C["text"] if known else C["muted"],
                       font=("Segoe UI", 8), cursor="hand2")
        lbl.pack(side=tk.LEFT, padx=px((2, 5)))
        app_sys = key.rsplit(".", 1)[0]
        lbl.bind("<Button-1>", lambda e: self.toggle_chain(app_sys, True))
        from tooltip import Tooltip
        Tooltip(lbl, lambda: t("chain_id_tip", id=cid))
        self.chain_dots.setdefault(cid, []).append(dot)
        self.widgets[f"chain_item:{key}:{cid}"] = pc

    def _chain_dot(self, cid: str, known: bool = True) -> str:
        if not known:
            return C["red"]
        chain = chains_model.find(self.chains, cid) if chains_model is not None else None
        view = self.mod_view(chain)
        if view is not None:
            return C["green"] if view.ok is True else C["muted"]
        st = self.chain_state.get(cid) if isinstance(self.chain_state, dict) else None
        return C["green"] if isinstance(st, dict) and st.get("ok") is True else C["muted"]

    def _add_sub_row(self, box, app: dict) -> None:
        tk = self.tk
        sys_name = app["sys"]
        have = {s["proto"] for s in app["subs"]}
        # a chain subgroup comes from the mini editor (⛓ Цепочка): the menu item "⛓ Цепочка…" opens it
        free = [(pid, title) for pid, title, _ in apps_model.PROTOS if pid not in have and pid != apps_model.CHAIN]
        row = tk.Frame(box, bg=C["surface"])
        row.pack(fill=tk.X, padx=px((14, 6)), pady=px((4, 6)))
        self.widgets[f"add_sub_row:{sys_name}"] = row
        can_chain = chains_model is not None and apps_model.CHAIN not in have
        if not free and not can_chain:
            return
        mb = tk.Menubutton(row, text=t("add_sub"), bg=C["control"], fg=C["green"], activebackground=C["hover"],
                           activeforeground=C["green"], relief=tk.FLAT, font=("Segoe UI", 8, "bold"),
                           padx=px(6), pady=px(2), cursor="hand2", direction="below")
        menu = tk.Menu(mb, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"])
        for pid, title in free:
            menu.add_command(label=title, command=lambda p=pid: self.choose_type(sys_name, p))
        if can_chain:                                # the chain: the mini editor (a new or an existing chain)
            menu.add_command(label=t("add_sub_chain"), command=lambda: self.toggle_chain(sys_name, True))
        mb.configure(menu=menu)
        mb.pack(side=tk.LEFT)
        self.widgets[f"add_sub:{sys_name}"] = mb
        proto = self.pending_sub.get(sys_name)
        if proto and proto not in have:
            tk.Label(row, text=t("sub_type", proto=apps_model.proto_title(proto)), bg=C["surface"], fg=C["purple"],
                     font=("Segoe UI", 8, "bold")).pack(side=tk.LEFT, padx=px((8, 4)))
            b = self._button(row, t("choose"), C["blue"], lambda: self.open_picker(sys_name, proto), font=8)
            b.pack(side=tk.LEFT)
            self.widgets[f"pending_pick:{sys_name}"] = b
            x = self._button(row, t("remove_sub"), C["muted"], lambda: self.cancel_type(sys_name), font=8, pad=4)
            x.pack(side=tk.LEFT, padx=px((3, 0)))

    # ── inline rename ──
    def start_rename(self, lbl, value: str, on_done: Callable[[str], None]) -> None:
        tk = self.tk
        e = tk.Entry(lbl.master, bg=C["control"], fg=C["text"], insertbackground=C["text"], relief=tk.FLAT,
                     font=lbl.cget("font"), width=max(10, len(value) + 2))
        e.insert(0, value)
        e.select_range(0, tk.END)
        e.pack(side=tk.LEFT, before=lbl)
        lbl.pack_forget()
        done = {"v": False}

        def finish(save: bool):
            if done["v"]:
                return
            done["v"] = True
            text = e.get()
            if save and " ".join(text.split()) and text != value:
                on_done(text)
            else:
                self.render()
        e.bind("<Return>", lambda ev: finish(True))
        e.bind("<FocusOut>", lambda ev: finish(True))
        e.bind("<Escape>", lambda ev: finish(False))
        e.focus_set()
        self.editor = e

    def rename_instance(self, iid: str, name: str) -> None:
        inst = apps_model.instance(self.data, iid)
        if inst is not None:
            inst["name"] = apps_model.clean_name(name, inst["name"])
            self.commit()

    def rename_app(self, sys_name: str, name: str) -> None:
        _, app = apps_model.find_app(self.data, sys_name)
        if app is not None:
            app["name"] = apps_model.clean_name(name, app["name"])
            self.commit()

    # ── editing ──
    def add_instance(self) -> dict:
        inst = apps_model.add_instance(self.data)
        self.commit()
        return inst

    def set_auto(self, iid: str, on: bool) -> None:
        inst = apps_model.instance(self.data, iid)
        if inst is not None and inst["auto"] != bool(on):
            inst["auto"] = bool(on)
            self.commit()

    # ── the page "Приложения цепочки" (app_list_page, 13.11.2026) ──
    def open_chain_apps(self, cid: str) -> Optional[app_list_page.AppListPage]:
        """"+ App.exe" of a chain: the programs going through it, on the whole window; "‹ Приложения" - back."""
        chain = chains_model.find(self.chains, cid) if chains_model is not None else None
        if chain is None:
            self.status(t("chain_error", error=t("chain_missing")))
            return None
        if self.page is not None:
            self.close_chain_apps()
        import apps_texts
        page = app_list_page.AppListPage(
            self.root, colors=C, title="", subtitle="", back_text=t("capps_back"), on_back=self.close_chain_apps,
            on_add=lambda anchor: self.chain_apps_add_menu(cid, anchor),
            on_detach=lambda key: self.chain_apps_detach(cid, key), on_reveal=self.reveal_path,
            text=app_list_page.texts(apps_texts.settings_language()), scale=SCALE)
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
        """"Обновить сейчас": after the question the helper restarts the mod (the TUN comes up again)."""
        background = self.root.state() == "withdrawn"
        ok = mod_update.ask_and_restart(MOD_ID, self.root, t("update_btn"), t("update_ask"), background,
                                        ask=ask, spawn=spawn)
        if ok is not None:
            self.status(t("update_started") if ok else t("update_failed"))
        return ok

    def _page_subtitle(self, cid: str, n: int) -> str:
        chain = chains_model.find(self.chains, cid) if chains_model is not None else None
        return t("capps_sub", name=(chain or {}).get("name") or cid, port=(chain or {}).get("port") or "—", n=n)

    def _page_refresh(self, force: bool = False) -> None:
        """The open page follows the data: new / removed / renamed programs (the paths it knows stay)."""
        page = self.page
        if page is None:
            return
        rows = app_list_page.rows_of(self.data, self.page_cid)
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
        self._bg(lambda: self.reveal(path), "apps-reveal")

    def chain_apps_add_menu(self, cid: str, anchor) -> None:
        tk = self.tk
        menu = tk.Menu(self.root, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"])
        menu.add_command(label=t("add_program_file"), command=lambda: self.chain_apps_add_file(cid))
        menu.add_command(label=t("add_program_name"), command=lambda: self.chain_apps_add_typed(cid))
        try:
            menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())
        finally:
            menu.grab_release()

    def chain_apps_add_file(self, cid: str) -> None:
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.root, title=t("add_program_file"),
                                          filetypes=[(t("exe_filter"), "*.exe"), ("*", "*.*")])
        if path:
            self.attach_to_chain(cid, path)

    def chain_apps_add_typed(self, cid: str) -> None:
        from tkinter import simpledialog
        text = simpledialog.askstring(t("err_title"), t("ask_program"), parent=self.root)
        if text and text.strip():
            self.attach_to_chain(cid, text)

    def attach_to_chain(self, cid: str, exe: str) -> Optional[dict]:
        """The program goes through `cid`: a known one (same .exe) gets the chain first, else a new application in
        the instance of the chain's owner (apps_model.attach_chain)."""
        chain = chains_model.find(self.chains, cid) if chains_model is not None else None
        if chain is None or chains_model.is_service(chain):
            self.status(t("chain_error", error=t("chain_missing")))
            return None
        owner_inst, _ = apps_model.find_app(self.data, str(chain.get("owner") or ""))
        try:
            app, _created = apps_model.attach_chain(self.data, cid, exe, iid=(owner_inst or {}).get("id", ""))
        except ValueError as e:
            log(f"attach to chain: {e}")
            return None
        self.paths.forget(app["sys"])
        self.commit()
        self.notify_chains()                      # the mod "chains" keeps the chains used by applications up
        self.status(t("capps_attached", app=app["name"], name=chain.get("name") or cid))
        return app

    def chain_apps_detach(self, cid: str, sys_name: str, ask: Optional[Callable[[], bool]] = None) -> bool:
        _, app = apps_model.find_app(self.data, sys_name)
        chain = chains_model.find(self.chains, cid) if chains_model is not None else None
        name = (chain or {}).get("name") or cid
        if app is None or not self._ask(ask, t("capps_ask_detach", app=app["name"], name=name)):
            return False
        if not apps_model.detach_chain(app, cid):
            return False
        self.commit()
        self.notify_chains()
        self.status(t("capps_detached", app=app["name"], name=name))
        return True

    def add_program_menu(self, iid: str, anchor) -> None:
        tk = self.tk
        menu = tk.Menu(self.root, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"])
        menu.add_command(label=t("add_program_file"), command=lambda: self.add_program_file(iid))
        menu.add_command(label=t("add_program_name"), command=lambda: self.add_program_typed(iid))
        try:
            menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())
        finally:
            menu.grab_release()

    def add_program_file(self, iid: str) -> None:
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.root, title=t("add_program_file"),
                                          filetypes=[(t("exe_filter"), "*.exe"), ("*", "*.*")])
        if path:
            self.add_program(iid, path)

    def add_program_typed(self, iid: str) -> None:
        from tkinter import simpledialog
        text = simpledialog.askstring(t("err_title"), t("ask_program"), parent=self.root)
        if text and text.strip():
            self.add_program(iid, text)

    def add_program(self, iid: str, exe: str, name: str = "") -> Optional[dict]:
        try:
            app = apps_model.add_app(self.data, iid, exe, name)
        except (KeyError, ValueError) as e:
            log(f"add program: {e}")
            return None
        self.commit()
        return app

    def _ask(self, ask: Optional[Callable[[], bool]], text: str) -> bool:
        if ask is None:
            from tkinter import messagebox
            return messagebox.askyesno(t("err_title"), text, parent=self.root)
        return ask()

    def delete_instance(self, iid: str, ask: Optional[Callable[[], bool]] = None) -> None:
        inst = apps_model.instance(self.data, iid)
        if inst and self._ask(ask, t("ask_delete_instance", name=inst["name"])):
            apps_model.remove_instance(self.data, iid)
            self.commit()

    def delete_app(self, sys_name: str, ask: Optional[Callable[[], bool]] = None) -> None:
        _, app = apps_model.find_app(self.data, sys_name)
        if app and self._ask(ask, t("ask_delete_app", name=app["name"], exe=app["exe"])):
            apps_model.remove_app(self.data, sys_name)
            self.pending_sub.pop(sys_name, None)
            self.chain_open.discard(sys_name)
            self.chain_drafts.pop(sys_name, None)
            self.commit()

    def remove_sub(self, sys_name: str, proto: str, ask: Optional[Callable[[], bool]] = None) -> None:
        _, app = apps_model.find_app(self.data, sys_name)
        if not app:
            return
        sub = next((s for s in app["subs"] if s["proto"] == proto), None)
        if sub is None:
            return
        if sub["proxies"] and not self._ask(ask, t("ask_delete_sub", proto=apps_model.proto_title(proto),
                                                   name=app["name"])):
            return
        apps_model.remove_sub(app, proto)
        self.commit()

    def move_sub(self, sys_name: str, proto: str, delta: int) -> None:
        _, app = apps_model.find_app(self.data, sys_name)
        if not app:
            return
        index = next((i for i, s in enumerate(app["subs"]) if s["proto"] == proto), -1)
        if apps_model.move(app["subs"], index, delta):
            self.commit()

    def grip_release(self, sys_name: str, proto: str, y_root: int) -> None:
        """The ≡ of a subgroup let go at screen height y_root: the subgroup takes that place among the subgroups of
        its application (the order of the fallback), as a chosen proxy does in the picker."""
        _, app = apps_model.find_app(self.data, sys_name)
        if not app:
            return
        order = [s["proto"] for s in app["subs"]]
        rows = {p: self.widgets.get(f"sub:{apps_model.sub_sys(app, p)}") for p in order}
        below = [p for p, row in rows.items() if p != proto and row is not None
                 and row.winfo_rooty() + row.winfo_height() / 2 >= y_root]
        new = apps_picker.dropped(order, proto, below[0] if below else None)
        if new != order:
            by_proto = {s["proto"]: s for s in app["subs"]}
            app["subs"] = [by_proto[p] for p in new]
            self.commit()

    def choose_type(self, sys_name: str, proto: str) -> None:
        """"+ подгруппа" -> a type: the "Выбрать…" button appears next to it."""
        self.pending_sub[sys_name] = proto
        self.render()

    def cancel_type(self, sys_name: str) -> None:
        self.pending_sub.pop(sys_name, None)
        self.render()

    def open_picker(self, sys_name: str, proto: str, pick: Optional[Callable[..., Optional[list]]] = None) -> None:
        _, app = apps_model.find_app(self.data, sys_name)
        if not app:
            return
        sub = next((s for s in app["subs"] if s["proto"] == proto), None)
        current = list(sub["proxies"]) if sub else []
        pick = pick or apps_picker.pick
        result = pick(self.root, proto, self.nodes or [], current, colors=C,
                      title_suffix=f"{app['name']} ({apps_model.sub_sys(app, proto)})", scale=SCALE)
        if result is None:
            return
        self.pending_sub.pop(sys_name, None)
        if sub is None and not result:
            self.render()
            return
        _, app = apps_model.find_app(self.data, sys_name)       # a reload may have run while the dialog was open
        if app is None:
            return
        apps_model.set_proxies(app, proto, result)
        self.commit()

    # ── chain of an application: the mini editor ──
    def app_chain(self, app: dict) -> Optional[dict]:
        """The chain the mini editor shows: the first chain of the app's chain subgroup that "chains" still has."""
        if chains_model is None:
            return None
        for cid in apps_model.chain_ids(app):
            chain = chains_model.find(self.chains, cid)
            if chain is not None:
                return chain
        return None

    def draft_hops(self, app: dict) -> list:
        """Hops of the chain not created yet: by default bridge1 = the app's VLESS group, else none."""
        sys_name = app["sys"]
        if sys_name not in self.chain_drafts:
            has_vless = any(s["proto"] == "vless" for s in app["subs"])
            self.chain_drafts[sys_name] = [{"kind": "group", "ref": f"{sys_name}.vless"}] if has_vless else []
        return self.chain_drafts[sys_name]

    def chain_view(self, app: dict):
        import chain_strip
        nodes = self.nodes or []
        chain = self.app_chain(app)
        if chain is not None:
            return self.view_for_chain(chain)
        hops = self.draft_hops(app)
        views = [chain_strip.HopView(role=f"bridge{i + 1}", title=chains_model.hop_title(h, nodes, self.data),
                                     proto=chain_strip.proto_title(chains_model.hop_proto(h, nodes, self.data)),
                                     ok=None) for i, h in enumerate(hops)]
        return chain_strip.ChainView(id="", name=t("chain_new"), hops=views, ok=None,
                                     can_left=tuple(chains_model.can_add({"hops": hops}, "left", nodes, self.data)),
                                     can_right=tuple(chains_model.can_add({"hops": hops}, "right", nodes, self.data)))

    def toggle_chain(self, sys_name: str, open_: Optional[bool] = None) -> None:
        """"⛓ Цепочка": show / hide the mini editor under the application."""
        if chains_model is None:
            self.status(t("chain_no_model", error="chains_model"))
            return
        want = (sys_name not in self.chain_open) if open_ is None else bool(open_)
        if want:
            self.chain_open.add(sys_name)
        else:
            self.chain_open.discard(sys_name)
        self.render()

    def _chain_editor(self, box, app: dict) -> None:
        tk = self.tk
        import chain_strip
        from tooltip import Tooltip
        sys_name = app["sys"]
        chain = self.app_chain(app)
        frame = tk.Frame(box, bg=C["card"], highlightthickness=1, highlightbackground=C["hover"])
        frame.pack(fill=tk.X, padx=px((14, 6)), pady=px((3, 3)))
        strip = chain_strip.ChainStrip(
            frame, self.chain_view(app), compact=True,
            on_add_left=lambda: self.chain_add(sys_name, "left"),
            on_add_right=lambda: self.chain_add(sys_name, "right"),
            on_hop_click=lambda i: self.chain_replace(sys_name, i),
            on_hop_menu=lambda i, e: self.chain_hop_menu(sys_name, i, e),
            on_rename=(lambda v: self.rename_chain(sys_name, v)) if chain is not None else None,
            on_nested_click=lambda cid: self.open_chains_mod(sys_name, chain_id=cid),
            on_globe_click=lambda i: self.chain_globe_check(sys_name, i),
            colors=C, scale=SCALE, bg=C["card"])
        strip.pack(fill=tk.X)
        for key, st in self.checks.items():              # a check still running / red survives a redraw
            if key[0] == "chain_hop" and key[1] == sys_name:
                strip.show_check(key[2], st[0])
        b_hide = self._button(strip.head_extra, t("chain_hide"), C["subtext"], lambda: self.toggle_chain(sys_name, False),
                              font=8, pad=5)
        b_hide.pack(side=tk.RIGHT)
        b_adv = self._button(strip.head_extra, t("chain_advanced"), C["blue"], lambda: self.open_chains_mod(sys_name),
                             font=8, pad=5)
        b_adv.pack(side=tk.RIGHT, padx=px((0, 3)))
        Tooltip(b_adv, lambda: t("chain_advanced_tip"))
        choices = self.chain_choices(sys_name)
        # an assembled chain of the mod "chains" (any, also of other apps): the window with their pictures
        b_choose = self._button(strip.head_extra, t("chain_choose" if chain is None else "chain_choose_other"),
                                C["peach"], lambda: self.choose_chain(sys_name), font=8, pad=5)
        b_choose.pack(side=tk.RIGHT, padx=px((0, 3)))
        Tooltip(b_choose, lambda: t("chain_choose_tip"))
        self.widgets[f"chain_choose:{sys_name}"] = b_choose
        # "⚡ Цепочка из избранного…": the fastest VLESS -> the fastest reserved WireGuard / AmneziaWG (09.11.2026)
        b_fav = self._button(strip.head_extra, t("fav_wizard"), C["yellow"], lambda: self.favorites_chain(sys_name),
                             font=8, pad=5)
        b_fav.pack(side=tk.RIGHT, padx=px((0, 3)))
        Tooltip(b_fav, lambda: t("fav_wizard_tip"))
        self.widgets[f"chain_fav:{sys_name}"] = b_fav
        if chain is not None:
            # "+ App.exe": the page of the programs going through this chain (13.11.2026)
            cid = chain["id"]
            # on the right of the "Итог:" line: the head of the editor is full and a narrow window cuts its left end
            n_apps = len(apps_model.apps_of_chain(self.data, cid))
            b_apps = self._button(strip.total, t("capps_btn") + (f" · {n_apps}" if n_apps else ""), C["green"],
                                  lambda: self.open_chain_apps(cid), font=8, pad=5)
            b_apps.pack(side=tk.RIGHT, before=strip.lbl_total_head)  # packed first: never squeezed by the total
            Tooltip(b_apps, lambda: t("capps_btn_tip", n=len(apps_model.apps_of_chain(self.data, cid))))
            self.widgets[f"chain_apps:{sys_name}"] = b_apps
        if chain is None:
            hint = t("chain_draft_hint") if self.draft_hops(app) else t("chain_draft_no_bridge")
            if choices:
                hint += ". " + t("chain_draft_or_choose")
            lbl = tk.Label(frame, text=hint, bg=C["card"], fg=C["subtext"], font=("Segoe UI", 8), anchor="w",
                           justify=tk.LEFT, wraplength=px(440))
            lbl.pack(fill=tk.X, padx=px(8), pady=px((0, 4)))
            # wrap by the real width of the editor (a narrow window must not cut the hint on the right)
            lbl.bind("<Configure>", lambda e, w=lbl: w.configure(wraplength=max(px(120), e.width - px(4))))
            self.widgets[f"chain_hint:{sys_name}"] = lbl
        self.chain_strips[sys_name] = strip
        self.widgets[f"chain_editor:{sys_name}"] = frame
        self.widgets[f"chain_strip:{sys_name}"] = strip
        self.widgets[f"chain_adv:{sys_name}"] = b_adv
        self.widgets[f"chain_hide:{sys_name}"] = b_hide

    def update_chain_views(self) -> None:
        """A new state.json: the globes, ping and IP of the open mini editors and the dots of the chain subgroups."""
        for sys_name, strip in list(self.chain_strips.items()):
            _, app = apps_model.find_app(self.data, sys_name)
            if app is None:
                continue
            try:
                strip.update_view(self.chain_view(app))
            except self.tk.TclError:
                pass
        for cid, dots in self.chain_dots.items():
            if dots:
                self.set_globe_idle(("chain", cid), self._chain_dot(cid, getattr(dots[0], "chain_known", True)))

    def _group_items(self, own: str) -> list:
        """Groups of the applications for hop 1: [("discord1.vless", "Приложение1 › Discord · VLESS")], the own app
        first."""
        own_items, other = [], []
        for inst in self.data["instances"]:
            for app in inst["apps"]:
                for sub in apps_model.proxy_subs(app):
                    item = (apps_model.sub_sys(app, sub["proto"]),
                            f"{inst['name']} › {app['name']} · {apps_model.proto_title(sub['proto'])}")
                    (own_items if app["sys"] == own else other).append(item)
        return own_items + other

    def _pick_hop(self, app: dict, hops: list, index: int, replace: bool, role: str,
                  pick: Optional[Callable[..., Optional[dict]]] = None) -> Optional[dict]:
        """The hop picker for place `index` (replace: the hop there; else a new one inserted there). Hops that cannot
        take the place are grayed with the reason (chains_model.hop_problem)."""
        nodes = self.nodes or []
        base = list(hops) if replace else list(hops[:index]) + [{"kind": "proxy", "ref": ""}] + list(hops[index:])
        problem = lambda h: chains_model.hop_problem(base, index, h, nodes, self.data)
        pick = pick or self.hop_picker
        current = hops[index] if replace and 0 <= index < len(hops) else None
        result = pick(self.root, nodes, problem, current,
                      groups_items=self._group_items(app["sys"]) if index == 0 else [],
                      protos=chains_model.CHAIN_PROTOS if index > 0 else (),
                      title=t("hop_pick_role", role=role, app=app["name"]), colors=C, scale=SCALE)
        if not result:
            return None
        why = problem(result)
        if why:
            self.status(t("chain_error", error=why))
            return None
        return {"kind": result["kind"], "ref": result["ref"]}

    def _edit_chain(self, cid: str, change: Callable[[dict, dict], Any]) -> Any:
        """Change one chain of a FRESH "chains" (the mod "chains" may have changed it) and store it."""
        chains = chains_model.load()
        chain = chains_model.find(chains, cid)
        if chain is None:
            self.status(t("chain_error", error=t("chain_missing")))
            return None
        if chains_model.is_service(chain):          # the On-Bridge of a node: changed from the Overview / mod chains
            self.status(t("chain_error", error=chains_model.SERVICE_LOCKED))
            return False
        result = change(chains, chain)
        if result is False:
            return False
        self._mark_stale([cid])                     # our own picture until the mod "chains" knows the change
        self.commit_chains(chains)
        return result

    def commit_chains(self, chains: dict) -> None:
        if self.nodes:
            chains_model.refresh(chains, self.nodes, self.data)        # auto names + exit-node mode
        self.chains = chains_model.save(chains)
        self._chains_json = _dump(self.chains)
        self.notify_chains()
        self.watcher.wake()
        self.render()

    def notify_chains(self) -> None:
        """Host REFRESH + REFRESH to the mod "chains" (chains_model.notify), in a thread."""
        self._bg(lambda: chains_model.notify("apps"), "apps-chains-notify")

    def chain_add(self, sys_name: str, side: str, pick: Optional[Callable[..., Optional[dict]]] = None):
        """( + ) on the left (a new bridge1) / right (a new exit). On a draft the exit creates the chain; a draft
        without bridge1 asks for bridge1 first."""
        _, app = apps_model.find_app(self.data, sys_name)
        if app is None or chains_model is None:
            return None
        nodes = self.nodes or []
        chain = self.app_chain(app)
        hops = list(chain["hops"]) if chain is not None else list(self.draft_hops(app))
        if chain is None and side == "right" and not hops:
            first = self._pick_hop(app, [], 0, False, "bridge1", pick)
            if first is None:
                return None
            hops = [first]
            self.chain_drafts[sys_name] = list(hops)
        ok, why = chains_model.can_add({"hops": hops}, side, nodes, self.data)
        if not ok:
            self.status(why)
            self.render()
            return None
        index = 0 if side == "left" else len(hops)
        role = "bridge1" if side == "left" else "выход"
        new = self._pick_hop(app, hops, index, False, role, pick)
        if new is None:
            self.render()
            return None
        if chain is not None:
            return self._edit_chain(chain["id"], lambda data, c: chains_model.insert_hop(c, index, new))
        hops.insert(index, new)
        if side == "right":
            return self.create_chain(sys_name, hops)
        self.chain_drafts[sys_name] = hops
        self.render()
        return hops

    def create_chain(self, sys_name: str, hops: list) -> Optional[dict]:
        """A new chain for the application: owner = the app, auto name "<app>.<proto of the exit>", a port; the
        chain subgroup goes FIRST in the app's fallback order with this chain first in it. Both keys are saved."""
        _, app = apps_model.find_app(self.data, sys_name)
        if app is None:
            return None
        nodes = self.nodes or []
        chains = chains_model.load()
        chain = chains_model.new_chain(chains, hops, owner=sys_name, nodes=nodes, apps_data=self.data,
                                       app_name=app["name"])
        try:
            chains_model.allocate_port(chains, chain["id"], node_ports=nodes, is_free=self.port_free)
        except Exception as e:                       # the mod "chains" gives it when it starts the chain
            log(f"chain port: {e}")
        self.chains = chains_model.save(chains)
        self._chains_json = _dump(self.chains)
        self._put_chain_first(app, chain["id"])
        self.chain_drafts.pop(sys_name, None)
        self.chain_open.add(sys_name)
        self.commit()
        self.notify_chains()
        self.status(t("chain_created", name=chain["name"], app=app["name"]))
        return chain

    @staticmethod
    def _put_chain_first(app: dict, cid: str) -> None:
        """The chain subgroup goes FIRST in the app's fallback order, with `cid` first in it."""
        apps_model.put_chain_first(app, cid)

    def chain_choices(self, sys_name: str) -> list:
        """Existing chains of "chains" for the mini editor menu "Выбрать цепочку": [(id, label, current)], label =
        "<name> - <hop titles joined by →> · :<port>"; current - the chain the mini editor shows now."""
        if chains_model is None:
            return []
        _, app = apps_model.find_app(self.data, sys_name)
        if app is None:
            return []
        shown = self.app_chain(app)
        nodes = self.nodes or []
        out = []
        for chain in (self.chains or {}).get("chains") or []:
            if chains_model.is_service(chain):        # the On-Bridge of a node (changed from the Overview only)
                continue
            hops = " → ".join(chains_model.hop_title(h, nodes, self.data) for h in chain.get("hops") or [])
            label = chain.get("name") or chain["id"]
            if hops:
                label += f" - {hops}"
            if chain.get("port"):
                label += f" · :{chain['port']}"
            out.append((chain["id"], label, shown is not None and shown["id"] == chain["id"]))
        return out

    def chooser_items(self, sys_name: str = "") -> list:
        """The assembled chains for apps_chain_chooser, in data order: id, name, the picture (the mod's view or
        view_of), the owner and the users as "Приложение1 › Discord", "problem" - why this application may not take
        it ("" - may). Service On-Bridge chains (any node, decision of the user 09.11.2026) are shown marked: the
        application never takes one itself - choosing it gives the app its COPY ("clone" - the name of the copy the
        app already has, "" - a new one will be made; use_chain)."""
        if chains_model is None:
            return []
        nodes = self.nodes or []
        out = []
        for chain in (self.chains or {}).get("chains") or []:
            if not isinstance(chain, dict):
                continue
            service = chains_model.is_service(chain)
            cid = chain["id"]
            d = self.chain_views.get(cid) or {}
            owner = str(chain.get("owner") or "")
            inst, app = apps_model.find_app(self.data, owner) if owner else (None, None)
            owner_label = f"{inst['name']} › {app['name']}" if app is not None and inst is not None else owner
            if isinstance(d.get("users"), list) and cid not in self._views_stale:
                users = [str(u) for u in d["users"]]
            else:
                users = chains_model.users(self.data, cid)
            hops = " ".join(chains_model.hop_title(h, nodes, self.data) for h in chain.get("hops") or [])
            problem = chains_model.app_chain_problem(self.chains, self.data, cid, sys_name, nodes) if service else ""
            clone = chains_model.clone_of(self.chains, cid, owner=sys_name) if service and sys_name else None
            out.append({"id": cid, "name": chain.get("name") or cid, "view": self.view_for_chain(chain),
                        "owner": owner_label, "users": users, "search": hops, "service": service,
                        "problem": problem, "clone": (clone.get("name") or clone["id"]) if clone else ""})
        return out

    def choose_chain(self, sys_name: str, pick: Optional[Callable[..., Optional[str]]] = None) -> Optional[dict]:
        """"Выбрать ▾" / "Другая ▾": the window of the assembled chains; the chosen one -> use_chain."""
        _, app = apps_model.find_app(self.data, sys_name)
        if app is None or chains_model is None:
            return None
        shown = self.app_chain(app)
        current = shown["id"] if shown is not None else ""
        pick = pick or self.chain_chooser
        cid = pick(self.root, self.chooser_items(sys_name), current, title=t("chooser_title", app=app["name"]),
                   colors=C, scale=SCALE)
        if not cid or cid == current:
            return None
        return self.use_chain(sys_name, cid)

    def use_chain(self, sys_name: str, cid: str) -> Optional[dict]:
        """"Выбрать цепочку": an EXISTING chain (made in the mod "chains" or for another application) becomes the
        app's chain - its chain subgroup goes first with this chain first; the chain itself is not changed (the
        same object in both mods). A service On-Bridge chain is never put there itself (09.11.2026): the app's copy
        of it is - the existing one (chains_model.clone_of) or a new one (clone_chain, owner = the app), made on
        FRESH "chains"."""
        _, app = apps_model.find_app(self.data, sys_name)
        if app is None or chains_model is None:
            return None
        chains = chains_model.load()
        chain = chains_model.find(chains, cid)
        if chain is None:
            self.status(t("chain_error", error=t("chain_missing")))
            return None
        done = ""
        if chains_model.is_service(chain):
            orig = chain.get("name") or cid
            clone, made = self.clone_for(chains, cid, sys_name, app["name"])
            if clone is None:
                self.status(t("chain_error", error=t("chain_missing")))
                return None
            if made:
                chains = chains_model.save(chains)
            cid = clone["id"]
            chain = chains_model.find(chains, cid) or clone
            done = t("chain_cloned" if made else "chain_clone_used", orig=orig, name=chain.get("name") or cid,
                     app=app["name"])
        self.chains = chains
        self._chains_json = _dump(chains)
        self._put_chain_first(app, cid)
        sub = next((s for s in app["subs"] if s["proto"] == apps_model.CHAIN), None)
        if sub is not None:                          # never an original service chain in the subgroup
            sub["proxies"] = [x for x in sub["proxies"]
                              if not chains_model.is_service(chains_model.find(chains, x))]
        self.chain_drafts.pop(sys_name, None)
        self.chain_open.add(sys_name)
        self.commit()
        self.notify_chains()                         # the mod "chains" keeps the chains used by applications up
        self.status(done or t("chain_used", name=chain.get("name") or cid, app=app["name"]))
        return chain

    def chain_replace(self, sys_name: str, index: int, pick: Optional[Callable[..., Optional[dict]]] = None):
        """A click on a hop box: the picker for that place."""
        _, app = apps_model.find_app(self.data, sys_name)
        if app is None or chains_model is None:
            return None
        chain = self.app_chain(app)
        hops = list(chain["hops"]) if chain is not None else list(self.draft_hops(app))
        if not 0 <= index < len(hops):
            return None
        role = chains_model.role(index, len(hops)) if chain is not None else f"bridge{index + 1}"
        new = self._pick_hop(app, hops, index, True, role, pick)
        if new is None:
            return None
        if chain is not None:
            return self._edit_chain(chain["id"], lambda data, c: self._replace_hop(c, index, new))
        hops[index] = new
        self.chain_drafts[sys_name] = hops
        self.render()
        return hops

    @staticmethod
    def _replace_hop(chain: dict, index: int, new: dict) -> None:
        """chains_model.replace_hop; a hop "via the node's own socket" stays so with the new proxy."""
        socket = chains_model.hop_socket(chain["hops"][index]) if 0 <= index < len(chain["hops"]) else False
        chains_model.replace_hop(chain, index, new)
        if socket and new.get("kind") == "proxy" and not chains_model.hop_socket(chain["hops"][index]):
            chains_model.set_hop_socket(chain, index, True)

    def chain_remove_hop(self, sys_name: str, index: int) -> bool:
        _, app = apps_model.find_app(self.data, sys_name)
        if app is None or chains_model is None:
            return False
        chain = self.app_chain(app)
        if chain is None:
            hops = self.draft_hops(app)
            if 0 <= index < len(hops):
                del hops[index]
                self.render()
                return True
            return False

        def change(data, c):
            if not chains_model.remove_hop(c, index):
                self.status(t("chain_last_hop"))
                return False
            return True
        return bool(self._edit_chain(chain["id"], change))

    def chain_move_hop(self, sys_name: str, index: int, delta: int) -> bool:
        _, app = apps_model.find_app(self.data, sys_name)
        chain = self.app_chain(app) if app is not None else None
        if chain is None:
            return False
        return bool(self._edit_chain(chain["id"], lambda data, c: chains_model.move_hop(c, index, delta) or False))

    def chain_hop_menu(self, sys_name: str, index: int, event=None) -> Any:
        """Right click on a hop box: replace, move left / right, remove."""
        tk = self.tk
        _, app = apps_model.find_app(self.data, sys_name)
        if app is None:
            return None
        chain = self.app_chain(app)
        count = len(chain["hops"]) if chain is not None else len(self.draft_hops(app))
        menu = tk.Menu(self.root, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"])
        menu.add_command(label=t("chain_menu_replace"), command=lambda: self.chain_replace(sys_name, index))
        if chain is not None:
            menu.add_command(label=t("chain_menu_left"), command=lambda: self.chain_move_hop(sys_name, index, -1),
                             state=tk.NORMAL if index > 0 else tk.DISABLED)
            menu.add_command(label=t("chain_menu_right"), command=lambda: self.chain_move_hop(sys_name, index, 1),
                             state=tk.NORMAL if index < count - 1 else tk.DISABLED)
        if chain is not None and 0 <= index < count:
            menu.add_separator()
            self._hop_favorites_items(menu, sys_name, chain, index)
        menu.add_separator()
        menu.add_command(label=t("chain_menu_remove"), command=lambda: self.chain_remove_hop(sys_name, index),
                         state=tk.NORMAL if (chain is None or count > 1) else tk.DISABLED)
        if event is not None:
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
        return menu

    # ── favorites in the mini editor: the same items as the hop menu of the mod "chains" (09.11.2026) ──
    def _shown_chain(self, sys_name: str) -> Optional[dict]:
        _, app = apps_model.find_app(self.data, sys_name)
        if app is None or chains_model is None:
            return None
        return self.app_chain(app)

    def _new_set_types(self, hop_: dict) -> list:
        """The types of "＋ Новое избранное <type>…" for the hop: a reserved hop - WireGuard + AmneziaWG, another
        proxy hop - its type ([] - unknown)."""
        if chains_model.hop_reserve(hop_):
            return list(chains_model.RESERVE_PROTOS)
        type_ = chains_model.hop_type(hop_, self.nodes or [], self.data)
        return [type_] if type_ else []

    @staticmethod
    def _types_title(types) -> str:
        return " + ".join(chains_model.proto_title(x) for x in types)

    def _hop_favorites_items(self, menu, sys_name: str, chain: dict, index: int) -> None:
        """"Избранное ▸" (the sets that fit the hop with their counts, "Без избранного (свой пул)", "＋ Новое
        избранное <type>…"), "⚡ Самый быстрый (по пингу)", "🛡 Резерв". No "🔌 через сокет" here (open question)."""
        tk = self.tk
        nodes = self.nodes or []
        h = chain["hops"][index]
        proxy = h.get("kind") == "proxy"
        service = chains_model.is_service(chain)
        type_ = chains_model.hop_type(h, nodes, self.data)
        sets_menu = tk.Menu(menu, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                            disabledforeground=C["muted"])
        self.hop_set_var = tk.StringVar(master=self.root, value=str(h.get("set") or ""))
        sets_menu.add_radiobutton(label=t("set_own"), value="", variable=self.hop_set_var,
                                  command=lambda: self.chain_bind_set(sys_name, index, ""))
        want = chains_model.hop_set_types(h, nodes, self.data)
        for st in chains_model.sets_for(self.chains, type_, hop_=h, nodes=nodes):
            n = len(chains_model.set_members(self.chains, st["id"], nodes, types=want))
            sets_menu.add_radiobutton(label=t("fav_count", name=st["name"], n=n), value=st["id"],
                                      variable=self.hop_set_var,
                                      command=lambda x=st["id"]: self.chain_bind_set(sys_name, index, x))
        sets_menu.add_separator()
        types = self._new_set_types(h)
        sets_menu.add_command(label=t("fav_new", type=self._types_title(types) or "?"),
                              command=lambda: self.chain_new_set(sys_name, index),
                              state=tk.NORMAL if types else tk.DISABLED)
        cur = chains_model.find_set(self.chains, h.get("set") or "")
        sets_ok = (proxy and not service and index != chains_model.node_index(chain)
                   and not chains_model.hop_socket(h))
        menu.add_cascade(label=t("menu_sets", name=cur["name"]) if cur else t("menu_sets_none"), menu=sets_menu,
                         state=tk.NORMAL if sets_ok else tk.DISABLED)
        self.hop_fast_var = tk.BooleanVar(master=self.root, value=h.get("fast") is True)
        menu.add_checkbutton(label=t("menu_fast"), variable=self.hop_fast_var, onvalue=True, offvalue=False,
                             command=lambda: self.chain_toggle_fast(sys_name, index, bool(self.hop_fast_var.get())),
                             state=tk.NORMAL if proxy and not (service and index) else tk.DISABLED)
        self.hop_reserve_var = tk.BooleanVar(master=self.root, value=chains_model.hop_reserve(h))
        menu.add_checkbutton(label=t("menu_reserve"), variable=self.hop_reserve_var, onvalue=True, offvalue=False,
                             command=lambda: self.chain_toggle_reserve(sys_name, index,
                                                                       bool(self.hop_reserve_var.get())),
                             state=tk.NORMAL if proxy and index >= 1 and not service else tk.DISABLED)
        self.widgets[f"chain_sets_menu:{sys_name}"] = sets_menu

    def _edit_hop(self, sys_name: str, index: int, change: Callable[[dict, dict], Any], error_key: str) -> bool:
        """_edit_chain of the chain the mini editor shows; a ValueError / IndexError of `change` -> the status line
        (t(error_key)), nothing stored."""
        chain = self._shown_chain(sys_name)
        if chain is None:
            return False

        def guarded(data, c):
            try:
                return change(data, c) is not False
            except (ValueError, IndexError, KeyError) as e:
                self.status(t(error_key, error=str(e).strip("'\"")))
                return False
        return bool(self._edit_chain(chain["id"], guarded))

    def chain_bind_set(self, sys_name: str, index: int, set_id: str) -> bool:
        """"Избранное ▸": the hop takes its auto-pick range from the set ("" - its own pool)."""
        out: dict = {}

        def change(data, c):
            out["n"] = len(chains_model.bind_set(data, c, index, set_id, self.nodes or []).get("pool") or [])
        if not self._edit_hop(sys_name, index, change, "set_error"):
            return False
        st = chains_model.find_set(self.chains, set_id) if set_id else None
        self.status(t("set_bound", name=st["name"], n=out.get("n", 0)) if st else t("set_unbound"))
        return True

    def chain_new_set(self, sys_name: str, index: int, pick: Optional[Callable[..., Optional[dict]]] = None
                      ) -> Optional[dict]:
        """"＋ Новое избранное <type>…": the set dialog (a reserved hop: WireGuard + AmneziaWG, grayed what cannot
        be reserved); the new set is bound to the hop at once."""
        chain = self._shown_chain(sys_name)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return None
        h = chain["hops"][index]
        types = self._new_set_types(h)
        if not types:
            return None
        nodes = self.nodes or []
        cid = chain["id"]
        check = ((lambda sid: chains_model.reserve_problem(sid, nodes, self.data, self.chains, cid))
                 if chains_model.hop_reserve(h) else None)
        res = self._pick_favorites(types[0], types, t("fav_set_title_new", type=self._types_title(types)), check,
                                   pick)
        if not res:
            return None
        out: dict = {}

        def change(data, c):
            kinds = [x for x in res.get("types") or types if x in types] or list(types)
            st = chains_model.new_set(data, res.get("name") or "", kinds[0], res.get("proxies") or [], types=kinds)
            out["id"] = st["id"]
            try:
                chains_model.bind_set(data, c, index, st["id"], nodes)
            except (ValueError, IndexError) as e:   # the set stays; the hop keeps its pool
                out["error"] = str(e)
        if not self._edit_hop(sys_name, index, change, "set_error"):
            return None
        st = chains_model.find_set(self.chains, out["id"])
        if st is None:
            return None
        if out.get("error"):
            self.status(t("set_error", error=out["error"]))
        else:
            self.status(t("set_saved", name=st["name"], n=len(st.get("proxies") or [])))
        return st

    def chain_toggle_fast(self, sys_name: str, index: int, on: bool) -> bool:
        """"⚡ Самый быстрый (по пингу)" of the hop."""
        if not self._edit_hop(sys_name, index, lambda data, c: chains_model.set_hop_fast(c, index, bool(on)),
                              "chain_error"):
            return False
        self.status(t("fast_on" if on else "fast_off"))
        return True

    def _confirm_stop(self, stops: list, confirm: Optional[Callable[[str], bool]] = None) -> bool:
        """The running nodes a reserve would stop: asked first (none - no question)."""
        if not stops:
            return True
        text = t("fav_stop_ask", nodes="\n".join(t("fav_stop_line", name=x.get("name") or x.get("sid"),
                                                    port=x.get("port") or "?") for x in stops))
        confirm = confirm or self.confirm
        if confirm is not None:
            return bool(confirm(text))
        from tkinter import messagebox
        return bool(messagebox.askyesno(t("fav_stop_title"), text, parent=self.root))

    def chain_toggle_reserve(self, sys_name: str, index: int, on: bool,
                             confirm: Optional[Callable[[str], bool]] = None) -> bool:
        """"🛡 Резерв" of hop 2..N: on - the running nodes of its pool that would be stopped are asked first."""
        chain = self._shown_chain(sys_name)
        if chain is None or not 0 <= index < len(chain["hops"]):
            return False
        if on and not self._confirm_stop(chains_model.nodes_to_stop(chain, index, self.nodes or []), confirm):
            self.render()
            return False
        if not self._edit_hop(sys_name, index,
                              lambda data, c: chains_model.set_hop_reserve(c, index, bool(on), self.nodes or []),
                              "chain_error"):
            return False
        self.status(t("reserve_on" if on else "reserve_off"))
        return True

    # ── "⚡ Цепочка из избранного…" (decision of the user 09.11.2026) ──
    def _pick_favorites(self, type_: str, types: list, title: str, check: Optional[Callable[[str], str]] = None,
                        pick: Optional[Callable[..., Optional[dict]]] = None,
                        set_: Optional[dict] = None) -> Optional[dict]:
        """The set dialog of the mod "chains" (chains_picker.SetPicker): {"name", "proxies", "types"} | None."""
        pick = pick or self.set_picker or pick_set_dialog
        kw = dict(nodes=self.nodes or [], apps_data=self.data, colors=C, title=title, set_=set_, types=list(types),
                  scale=SCALE)
        if check is not None:
            kw["reserve_check"] = check
        return pick(self.root, type_, **kw)

    def _wizard_step(self, data: dict, type_: str, types: list, hop_: Optional[dict], title: str, head: str,
                     check: Optional[Callable[[str], str]], choose, pick) -> Optional[dict]:
        """One step: the fitting sets with their counts, or a new one (SetPicker; cancelled - back to the list).
        {"id": set id} | {"new": result of the dialog, "types": [..]} | None (cancelled)."""
        nodes = self.nodes or []
        sets = (chains_model.sets_for(data, type_) if hop_ is None
                else chains_model.sets_for(data, type_, hop_=hop_, nodes=nodes))
        items = [{"id": st["id"], "name": st["name"],
                  "n": len(chains_model.set_members(data, st["id"], nodes, types=types))} for st in sets]
        label = t("fav_new", type=self._types_title(types))
        choose = choose or self.set_chooser
        while True:
            sid = choose(self.root, items, head=head, new_label=label, title=title, colors=C, scale=SCALE)
            if not sid:
                return None
            if sid != apps_chain_chooser.NEW_SET:
                return {"id": sid} if chains_model.find_set(data, sid) is not None else None
            res = self._pick_favorites(type_, types, t("fav_set_title_new", type=self._types_title(types)), check,
                                       pick)
            if res:
                return {"new": res, "types": list(res.get("types") or types)}

    @staticmethod
    def _wizard_set(data: dict, spec: dict, types: list) -> str:
        """The set id of a step on `data`: the chosen one, or the new one created now (ValueError - why not)."""
        if "id" in spec:
            if chains_model.find_set(data, spec["id"]) is None:
                raise ValueError(t("chain_missing"))
            return spec["id"]
        kinds = [x for x in spec.get("types") or types if x in types] or list(types)
        res = spec["new"]
        return chains_model.new_set(data, res.get("name") or "", kinds[0], res.get("proxies") or [],
                                    types=kinds)["id"]

    @staticmethod
    def _free_chain_name(data: dict, base: str) -> str:
        taken = {c.get("name", "") for c in (data or {}).get("chains", [])}
        limit = getattr(chains_model, "MAX_NAME_LEN", 40)
        base = " ".join(str(base).split())[:limit]
        if base not in taken:
            return base
        n = 2
        while True:
            tail = f" {n}"
            name = base[:limit - len(tail)].rstrip() + tail
            if name not in taken:
                return name
            n += 1

    def favorites_chain(self, sys_name: str, choose=None, pick=None,
                        confirm: Optional[Callable[[str], bool]] = None) -> Optional[dict]:
        """"⚡ Цепочка из избранного…": step 1 - favorites for bridge1 (VLESS), step 2 - favorites for the exit
        (WireGuard + AmneziaWG, reserved); the running nodes the reserve stops are asked; then a new chain
        [bridge1 of the VLESS set, fast; the exit of the WG / AWG set, fast + reserve], owner = the app, name "<App> ·
        избранное" (a free one), stored merged over FRESH "chains", first in the app's chain subgroup (as use_chain).
        `choose` / `pick` / `confirm` - the step dialog, the set dialog, the question (tests)."""
        _, app = apps_model.find_app(self.data, sys_name)
        if app is None or chains_model is None:
            return None
        nodes = self.nodes or []
        snap = chains_model.load()
        exit_types = list(chains_model.RESERVE_PROTOS)
        first = self._wizard_step(snap, "vless", ["vless"], None, t("fav_step1_title", app=app["name"]),
                                  t("fav_step1_head"), None, choose, pick)
        if first is None:
            return None
        second = self._wizard_step(
            snap, exit_types[0], exit_types, {"kind": "proxy", "ref": "-", "reserve": True},
            t("fav_step2_title", app=app["name"]), t("fav_step2_head"),
            lambda sid: chains_model.reserve_problem(sid, nodes, self.data, snap, ""), choose, pick)
        if second is None:
            return None
        base = chains_model.load()                  # FRESH: what another writer stored during the dialogs stays
        mine = copy.deepcopy(base)
        try:
            vsid = self._wizard_set(mine, first, ["vless"])
            wsid = self._wizard_set(mine, second, exit_types)
            vpool = chains_model.set_members(mine, vsid, nodes, types=["vless"])
            if not vpool:
                raise ValueError(t("fav_empty_vless", name=chains_model.find_set(mine, vsid)["name"]))
            wpool = [x for x in chains_model.set_members(mine, wsid, nodes, types=exit_types)
                     if not chains_model.reserve_problem(x, nodes, self.data, mine, "")]
            if not wpool:
                raise ValueError(t("fav_empty_exit", name=chains_model.find_set(mine, wsid)["name"]))
            name = self._free_chain_name(mine, t("fav_chain_name", app=app["name"]))
            chain = chains_model.new_chain(mine, [chains_model.hop("proxy", vpool[0]),
                                                  chains_model.hop("proxy", wpool[0])],
                                           name=name, owner=sys_name, nodes=nodes, apps_data=self.data,
                                           app_name=app["name"])
            chains_model.bind_set(mine, chain, 0, vsid, nodes)
            chains_model.set_hop_fast(chain, 0, True)
            chains_model.set_hop_reserve(chain, 1, True, nodes)
            chains_model.bind_set(mine, chain, 1, wsid, nodes)
            chains_model.set_hop_fast(chain, 1, True)
        except (ValueError, IndexError, KeyError) as e:
            self.status(t("chain_error", error=str(e).strip("'\"")))
            return None
        if not self._confirm_stop(chains_model.nodes_to_stop(chain, 1, nodes), confirm):
            return None
        try:
            chains_model.allocate_port(mine, chain["id"], node_ports=nodes, is_free=self.port_free)
        except Exception as e:                      # the mod "chains" gives it when it starts the chain
            log(f"chain port: {e}")
        if nodes:
            chains_model.refresh(mine, nodes, self.data)
        stored = chains_model.save_merged(base, mine, prefer="mine")
        cid = chain["id"]
        self.chains = stored
        self._chains_json = _dump(stored)
        self._put_chain_first(app, cid)
        self.chain_drafts.pop(sys_name, None)
        self.chain_open.add(sys_name)
        self._mark_stale([cid])
        self.commit()
        self.notify_chains()
        made = chains_model.find(stored, cid) or chain
        self.status(t("fav_created", name=made.get("name") or cid, app=app["name"]))
        return made

    def rename_chain(self, sys_name: str, name: str) -> Optional[str]:
        """Double click on the name in the mini editor: the user name lives in "chains" (shared with the mod)."""
        _, app = apps_model.find_app(self.data, sys_name)
        chain = self.app_chain(app) if app is not None else None
        if chain is None:
            return None

        def change(data, c):
            try:
                return chains_model.rename(data, c["id"], name)
            except (KeyError, ValueError):
                return False
        return self._edit_chain(chain["id"], change) or None

    def open_chains_mod(self, sys_name: str = "", chain_id: str = "") -> None:
        """"Расширенно…": the mod "chains" (mod_host.open_mod), then FOCUS on this chain - in a thread, the Tk thread
        never waits for a mod. `chain_id` - another chain (the mini line of a chain inside the chain)."""
        _, app = apps_model.find_app(self.data, sys_name) if sys_name and not chain_id else (None, None)
        chain = self.app_chain(app) if app is not None else None
        cid = chain_id or (chain["id"] if chain is not None else "")
        tries, pause = CHAINS_FOCUS_TRIES, CHAINS_FOCUS_PAUSE_S

        def work():
            import mod_host
            m = mod_host.find(CHAINS_MOD_ID)
            if m is None:
                self._ui(lambda: self.status(t("chain_mod_missing")))
                return
            log(f"chains: {mod_host.open_mod(m)}")
            if cid:
                for _ in range(tries):
                    if mod_host.send_control(m, f"FOCUS {cid}") is not None:
                        break
                    time.sleep(pause)
                else:
                    log(f"chains: FOCUS {cid}: no answer")
        self._bg(work, "apps-chains-open")

    # ── traffic report ──
    def traffic(self, sys_name: str, show: Optional[Callable[[str, str], Any]] = None) -> None:
        _, app = apps_model.find_app(self.data, sys_name)
        if not app:
            return
        ports_of = apps_model.node_ports(self.nodes or [])
        chain_port = apps_model.chain_ports(self.chains)
        ports: list[int] = []
        for sub in app["subs"]:
            known = chain_port if sub["proto"] == apps_model.CHAIN else ports_of
            for sid in sub["proxies"]:
                if sid in known and known[sid] not in ports:
                    ports.append(known[sid])
        title = t("traffic_title", name=app["name"])
        if show is None:
            from tkinter import messagebox
            show = lambda ttl, text: messagebox.showinfo(ttl, text, parent=self.root)
        if not ports:
            show(title, t("traffic_none"))
            return
        tun = self.watcher.tun
        name = f"app-{sys_name}" if len(ports) > 1 else ""

        def work():
            rep = tun.traffic_report(ports[0], name=name)
            text = t("traffic_text", tcp=rep.tcp, udp=rep.udp, other=rep.other,
                     recent="\n".join(rep.recent) or t("traffic_empty"))
            self._ui(lambda: show(title, text))
        if tun is None:
            show(title, t("traffic_empty"))
            return
        self._bg(work, "apps-traffic")

    # ── focus from the host ──
    def focus_app(self, sys_name: str) -> None:
        self.show()
        self.highlight = sys_name
        self.render()
        box = self.widgets.get(f"app:{sys_name}")
        if box is not None:
            self.list.update_idletasks()
            total = max(1, self.list.winfo_height())
            y = box.winfo_y() + box.master.winfo_y()
            self.canvas.yview_moveto(max(0.0, (y - px(10)) / total))

        def clear():
            if self.highlight == sys_name:
                self.highlight = None
                self.render()
        self.root.after(FOCUS_MS, clear)

    # ── window / tray ──
    def go_main(self) -> None:
        self._bg(show_main_gui, "apps-main")

    def hide_to_tray(self) -> None:
        if self._tray is None:
            self.root.iconify()
            return
        self._tk_shown = False
        self.root.withdraw()

    def show_default(self) -> None:
        """SHOW / tray "Показать" (15.11.2026, SPEC main 15): with settings.json "webui_default" (no key = on)
        the web view of the main window on "mods/apps", else - or when it cannot start - the Tk window.
        The Tk window itself: SHOW_TK / tray "Старый вид (Tk)" / the web "Открыть окно мода (Tk)"."""
        try:
            from host_web import launch as web_launch
            if web_launch.wants_web():
                ok, _msg = web_launch.open_main_webui(None, web_launch.mod_route("apps"))
                if ok:
                    return
        except Exception:                                # noqa: BLE001 - never lose the window over the web view
            pass
        self.show()

    def show(self) -> None:
        if not getattr(self, "_tk_shown", True):
            self._tk_shown = True
            self.refresh_once()                      # the watch thread skipped NODE_LIST / chains while hidden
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
        """_quitting first (PING -> QUITTING), then the control port closed at once - not after the watcher (the
        TUN) stopped: a new host / ensure_running sees the mod as gone and starts a new copy instead of trusting
        "OK" from this dying one (17.11.2026, the same race as chains). Idempotent."""
        self._quitting = True
        try:
            self._srv.close()
        except (AttributeError, OSError):
            pass

    def quit(self) -> None:
        self._begin_quit()
        try:
            self.watcher.stop()
        except Exception:
            pass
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
                                 name="apps-control").start()
        threading.Thread(target=serve, daemon=True, name="apps-ipc").start()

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

    def control_reply(self, line: str) -> str:
        """One line of the control port -> the answer; Tk work goes through _ui."""
        verb, _, rest = line.strip().partition(" ")
        verb = verb.upper()
        if verb == "PING":                           # a copy that is closing is not alive (17.11.2026)
            return "QUITTING" if self._quitting else "OK"
        if verb == "VERSION":
            return CODE_STAMP
        if verb == "SHOW":                           # the default view: the web section or the Tk window
            self._ui(self.show_default)
            return "OK"
        if verb == "SHOW_TK":                        # always the Tk window (the old view)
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
            sys_name = rest.strip()
            self._ui(lambda: self.focus_app(sys_name) if sys_name else self.show())
            return "OK"
        if verb == "EVENT":
            name, _, body = rest.strip().partition(" ")
            try:
                data = json.loads(body) if body.strip() else {}
            except ValueError:
                data = {}
            self.on_event(name, data if isinstance(data, dict) else {})
            return "OK"
        if verb == "WEB":                             # the web view of the main window (apps_web.py)
            import apps_web
            refresh = getattr(self, "refresh_once", None)
            if not AppsConsole._looked_at(self) and callable(refresh):
                self._web_seen = time.monotonic()
                refresh()                             # nobody looked for a while: nodes / chains are fresh again
            self._web_seen = time.monotonic()
            return apps_web.reply(self, rest, LOG, stale=lambda: mod_update.is_stale(CODE_STAMP, code_stamp))
        return "UNKNOWN"

    def on_event(self, name: str, data: dict) -> None:
        if name == "backup_restored":                 # settings.json was replaced under us
            self.refresh_once()
            self._ui(lambda: self.status(t("backup_restored")))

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
            pystray.MenuItem("🖥 Старый вид (Tk)", later(self.show)),
            pystray.MenuItem(t("tray_watcher"), later(lambda: self.toggle_watcher()),
                             checked=lambda item: bool(self.data.get("watcher"))),
            pystray.MenuItem(t("tray_main"), later(self.go_main)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(t("tray_quit"), later(self.quit)),
        )
        self._tray = pystray.Icon("vless2socks-apps", icon=image, title=t("tray_title"), menu=menu)
        threading.Thread(target=self._tray.run, daemon=True, name="apps-tray").start()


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


def _set_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        pass


_INSTANCE = None        # mod_host.InstanceLock of this copy (main(); tests: None)


def main(argv: Optional[list] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    background = "--background" in args
    if send_console("PING" if background else "SHOW") == "OK":
        return 0
    import atexit
    import mod_host
    global _INSTANCE
    _INSTANCE = mod_host.InstanceLock(MOD_ID, log=log)   # taken once the control port is ours (_start_workers)
    atexit.register(_INSTANCE.release)
    try:
        app = AppsConsole(background=background)
    except OSError:                                  # port taken by a window starting right now
        if not background:
            send_console("SHOW")
        return 0
    app.root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
