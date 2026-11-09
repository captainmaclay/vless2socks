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
    MOD_DIR = HERE / "mods" / "chains"
else:
    MOD_DIR = Path(__file__).resolve().parent
    HERE = MOD_DIR.parent.parent
for _p in (str(HERE), str(MOD_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import chain_strip  # noqa: E402
import globe_check  # noqa: E402
import chains_model  # noqa: E402
import chains_host  # noqa: E402
import chains_picker  # noqa: E402
import chains_watcher  # noqa: E402
import settings_manager  # noqa: E402
from chains_texts import t  # noqa: E402
from vless2socks.ipc_server import env_port, mod_port_var, request_show_running_instance  # noqa: E402

CHROME_WAIT_S = 25.0                               # "◎ Chrome" of a stopped chain: wait for it to come up

MOD_ID = "chains"
APP_ID = "vless2socks.ChainsConsole"            # its own taskbar group
CONSOLE_PORT = env_port(mod_port_var(MOD_ID), 10196)
CONTROL_MAX = 64 * 1024
CONTROL_READ_S = 2.0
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


def owner_label(apps_data: Optional[dict], owner: str) -> str:
    """"Приложение1 › Discord" of the application a chain was made for; its service name when it is gone."""
    if not owner:
        return ""
    for inst in (apps_data or {}).get("instances", []) if isinstance(apps_data, dict) else []:
        for app in inst.get("apps", []) or []:
            if app.get("sys") == owner:
                return f"{inst.get('name', '')} › {app.get('name') or owner}"
    return owner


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
        self.checks: dict[tuple, str] = {}       # (chain id, index) -> the manual check state shown now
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
        self._ui(self.update_states)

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
                except Exception as e:
                    log(f"watch: {e}")
                tick += 1
                time.sleep(WATCH_S)
        self.watcher.start()
        threading.Thread(target=watch, daemon=True, name="chains-watch").start()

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
        """After every change: store, tell the host and the mod apps (REFRESH), wake the Watcher, redraw."""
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
        self.canvas.yview_scroll(int(-e.delta / 120), "units")

    def status(self, text: str) -> None:
        self.lbl_status.configure(text=text)
        if text:
            self.lbl_status.pack(fill=self.tk.X, padx=px(12), pady=px((4, 0)), before=self.body)
        else:
            self.lbl_status.pack_forget()

    # ── list ──
    def view(self, chain: dict, state: Optional[dict] = None) -> chain_strip.ChainView:
        return chain_strip.view_of(chain, self.state() if state is None else state, self.nodes or [], self.apps,
                                   data=self.data)

    def render(self) -> None:
        tk = self.tk
        try:
            y = self.canvas.yview()[0]
        except tk.TclError:
            y = 0.0
        for c in self.list.winfo_children():
            c.destroy()
        self.widgets = {}
        self.strips = {}
        state = self.state()
        if not self.data["chains"]:
            tk.Label(self.list, text=t("empty"), bg=C["bg"], fg=C["muted"], font=("Segoe UI", 9), justify=tk.LEFT,
                     wraplength=px(520)).pack(anchor="w", padx=px(14), pady=px((14, 4)))
        for chain in self.data["chains"]:
            self._card(chain, state)
        tk.Frame(self.list, bg=C["bg"], height=px(10)).pack(fill=tk.X)
        self.list.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self.canvas.yview_moveto(y)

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
            on_globe_click=lambda i: self.globe_check(cid, i))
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
        who = owner_label(self.apps, chain.get("owner", ""))
        if who:
            lbl = tk.Label(strip.head, text=t("owner", who=who), bg=C["card"], fg=C["subtext"], font=("Segoe UI", 9),
                           anchor="w")
            lbl.pack(side=tk.LEFT, padx=px((14, 6)), fill=tk.X, expand=True)    # a narrow window cuts its end
            Tooltip(lbl, t("owner", who=who))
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
        chk = self._button(bar, t("check"), C["teal"], lambda: self.check(cid), font=9, pad=6,
                           tip=lambda: t("check_tip"))
        chk.pack(side=tk.LEFT, padx=px(2))
        self.widgets[f"check:{cid}"] = chk
        cp = self._button(bar, t("copy"), C["purple"], lambda: self.copy_chain(cid), font=9, pad=6,
                          tip=lambda: t("copy_tip"))
        cp.pack(side=tk.LEFT, padx=px(2))
        self.widgets[f"copy:{cid}"] = cp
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
        for cid, strip in list(self.strips.items()):
            chain = self.chain(cid)
            if chain is None:
                continue
            try:
                strip.update_view(self.view(chain, state))
            except self.tk.TclError:
                continue
            self._paint_run(cid)

    # ── editing ──
    def _pick(self, pick, hops: list, index: int, mode: str, title: str, current: Optional[dict] = None,
              **kw):
        pick = pick or chains_picker.pick
        return pick(self.root, hops, index, mode, self.nodes or [], self.apps, colors=C, title=title, scale=SCALE,
                    current=current, **kw)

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
            chains_model.set_onbridge_pool(self.data, chain["node"], pref=hop.get("ref", ""),
                                           exclude=chain["hops"][0].get("pool_exclude") or [])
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
        if not chains_model.remove_hop(chain, index):
            self.status(t("last_hop"))
            return False
        self.commit()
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
        if service:
            menu.add_command(label=t("service_locked"), state=tk.DISABLED)
            menu.add_separator()
        h = chain["hops"][index]
        if not h.get("id"):                           # the hop service id is given on the first menu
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
        menu.add_radiobutton(label=t("menu_mode_proxy"), value=KIND_PROXY, variable=self.mode_var,
                             command=lambda: self.single_proxy(cid, index),
                             state=tk.NORMAL if modes_ok else tk.DISABLED)
        menu.add_radiobutton(label=t("menu_mode_sets"), value=KIND_SETS, variable=self.mode_var,
                             command=lambda: self.choose_sets(cid, index),
                             state=tk.NORMAL if modes_ok else tk.DISABLED)
        if socket:                                    # a set is of its types; via the socket - the own mixed pool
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
                                                        t("menu_reserve"): t("reserve_tip")})
        if popup and event is not None:
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
        return menu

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
                  colors=C, title=title, scale=SCALE, on_new=on_new)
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
        chains_model.remove_set(self.data, set_id)
        self.commit()
        self.status(t("set_deleted", name=st["name"]))
        return True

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
        res = pick(self.root, chain, index, self.nodes or [], self.apps, colors=C, scale=SCALE, data=self.data)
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
        bridges = [n for n in self.nodes or [] if n.get("bridge") is True and str(n.get("sid") or "") != own]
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
        chains_model.set_onbridge_pool(self.data, own, pref=pref if pref in pool else "", exclude=exclude)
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
        data_json, apps_json, nodes = self._data_json, self._apps_json, self.nodes
        if threading.current_thread() is self._tk_thread:
            data_json, apps_json = _dump(self.data), _dump(self.apps)
        try:
            data = json.loads(data_json)
        except (TypeError, ValueError):
            data = {"chains": []}
        try:
            apps = json.loads(apps_json)
        except (TypeError, ValueError):
            apps = None
        return data if isinstance(data, dict) else {"chains": []}, apps, list(nodes or []), self.state()

    def view_dict(self, chain: dict, data: dict, apps, nodes: list, state: dict) -> dict:
        """The view of the card of `chain` as JSON-safe dict (VIEW / VIEWS): chain_strip.view_to_dict + service,
        owner, users, auto. No secrets: names, refs, ports, check results only."""
        d = chain_strip.view_to_dict(chain_strip.view_of(chain, state, nodes, apps, data=data))
        d["service"] = chains_model.is_service(chain)
        d["owner"] = str(chain.get("owner") or "")
        d["users"] = chains_model.users(apps, str(chain.get("id") or ""))
        d["auto"] = bool(chain.get("auto"))
        return d

    def control_reply(self, line: str) -> str:
        """One line of the control port -> the answer; Tk work goes through _ui."""
        verb, _, rest = line.strip().partition(" ")
        verb = verb.upper()
        rest = rest.strip()
        if verb == "PING":
            return "OK"
        if verb == "VERSION":
            return CODE_STAMP
        if verb == "SHOW":
            self._ui(self.show)
            return "OK"
        if verb == "QUIT":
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
        if verb == "STATE":
            return json.dumps(self.state(), ensure_ascii=False)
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
                data, apps, nodes, state = self._view_snapshot()
                chains = [c for c in data.get("chains") or [] if isinstance(c, dict)]
                if verb == "VIEWS":
                    views = [self.view_dict(c, data, apps, nodes, state) for c in chains]
                    return json.dumps({"ok": True, "views": views}, ensure_ascii=False)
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

    def quit(self) -> None:
        self._quitting = True
        stopper = threading.Thread(target=lambda: _quiet(self.watcher.stop), daemon=True, name="chains-quit")
        stopper.start()
        stopper.join(8.0)                              # every chain process of this mod goes down with it
        try:
            self._srv.close()
        except (AttributeError, OSError):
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
            pystray.MenuItem(t("tray_show"), later(self.show), default=True),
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
    try:
        app = ChainsConsole(background=background)
    except OSError:                                  # port taken by a window starting right now
        if not background:
            send_console("SHOW")
        return 0
    app.root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
