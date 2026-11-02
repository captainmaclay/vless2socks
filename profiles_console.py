#!/usr/bin/env python3
"""Пульт профилей - a separate window for the SystemProfiles (SYSTEM_PROFILE_SPEC.md 20).

A process of its own, so that it has its own taskbar button (explicit AppUserModelID: it never stacks with
the main vless2socks window) and its own tray icon; the window icon is the vless2socks icon (v2s.ico).
Each profile: CLI / GUI / WSL-CLI (its shortcuts {L}_CLI / {L}_GUI / {L}_WSL_CLI) and Chrome (chrome_launch.py:
the port the profile is pinned to now, IP check with the toast). The cross hides the window to the tray;
"⌂ vless2socks" brings the main window up (or starts it).

Data: GET_SYSTEM_PROFILES from the running GUI (IPC 10199: node state, IP); without the GUI - system_profiles.json
only (no live state). Single instance: a second start sends SHOW to the console's own port 10198.

    pythonw profiles_console.py            (or: gui.py --profiles-console / vless2socks.exe --profiles-console)
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import system_profiles  # noqa: E402
import chrome_launch  # noqa: E402
import settings_manager  # noqa: E402
import ordering  # noqa: E402
import service_names  # noqa: E402
from vless2socks.ipc_server import DEFAULT_IPC_PORT, request_show_running_instance, send_ipc_request  # noqa: E402

APP_ID = "vless2socks.ProfilesConsole"          # its own taskbar group (the main window has none of its own)
CONSOLE_PORT = 10198                            # single instance + SHOW for the console
SIZE_KEY = "profiles_console_size"              # settings.json, travels in .hbak backups like every setting
GEOMETRY_KEY = "profiles_console_geometry"
REFRESH_MS = 3000
DEFAULT_WH = (410, 768)      # logical px: size M at the "working proportion" (user's screenshot, 02.11.2026)

# Compact vertical layouts (user's choice "several sizes"); each is a width and what a card shows
SIZES: dict[str, dict[str, Any]] = {
    "mini":     {"label": "S", "width": 330, "lines": 1, "font": 9,  "btn_font": 8, "btn_pad": 4, "texts": False},
    "compact":  {"label": "M", "width": 410, "lines": 2, "font": 10, "btn_font": 9, "btn_pad": 6, "texts": True},
    "standard": {"label": "L", "width": 500, "lines": 3, "font": 11, "btn_font": 9, "btn_pad": 9, "texts": True},
}
DEFAULT_SIZE = "compact"

C = {"bg": "#1e1e2e", "surface": "#181825", "card": "#252538", "control": "#313244", "hover": "#45475a",
     "text": "#cdd6f4", "subtext": "#a6adc8", "muted": "#6c7086", "red": "#f38ba8", "green": "#a6e3a1",
     "yellow": "#f9e2af", "blue": "#89b4fa", "peach": "#fab387", "teal": "#94e2d5", "purple": "#cba6f7"}

SCALE = 1.0          # screen scale (dpi / 96), set when the window is made: sizes here are logical (96 dpi)


def px(v):
    """Logical pixels -> screen pixels (a number or a (before, after) pair of paddings)."""
    if isinstance(v, tuple):
        return tuple(px(x) for x in v)
    return int(round(v * SCALE))


# component -> (button text, short text, accent)
COMPONENTS = (("cli", "CLI", "CLI", C["blue"]), ("gui", "GUI", "GUI", C["purple"]),
              ("wslcli", "WSL-CLI", "WSL", C["teal"]), ("chrome", "◎ Chrome", "◎", C["peach"]))


# ── data (no Tk: tested in tests/test_profiles_console.py) ──
def fetch_rows(ipc: Callable[[str], Optional[str]] = None, load: Callable[[], dict] = None) -> tuple[list, bool, str]:
    """(rows, live, error): rows for the cards; live - the data came from the running GUI (node state known)."""
    ipc = ipc or (lambda cmd: send_ipc_request(cmd, port=DEFAULT_IPC_PORT, timeout=4))
    load = load or system_profiles.load
    raw, live, error = None, False, ""
    try:
        reply = ipc("GET_SYSTEM_PROFILES")
        if reply:
            data = json.loads(reply)
            if data.get("ok"):
                raw, live, error = data.get("profiles") or [], True, data.get("error") or ""
    except (ValueError, OSError):
        raw = None
    if raw is None:
        try:
            raw = system_profiles.ordered(load())
        except Exception as e:                                # unreadable file: show why, no cards
            return [], False, str(e)
    return [row_of(p, live) for p in raw], live, error


def row_of(p: dict, live: bool) -> dict:
    node = p.get("node") if live else None
    cli, gui = system_profiles.installed(p)
    if node is None:
        dot = C["red"] if p.get("pinned_port") is None or live else C["muted"]
    elif node.get("running") and node.get("healthy"):
        dot = C["green"]
    elif node.get("running"):
        dot = C["yellow"]
    else:
        dot = C["red"]
    return {
        "id": int(p["id"]), "logical": int(p.get("logical") or p["id"]),
        "sid": service_names.profile_sid(p),                      # Profile-N, never changes (SPEC 21)
        "user_name": (p.get("name") or "").strip(),
        "name": service_names.shown_name(p.get("name") or "", service_names.profile_sid(p)),
        "node_sid": (node or {}).get("sid", "") or p.get("pinned_sid", ""),
        "dnd_pos": p.get("dnd_pos"),
        "email": system_profiles.shown_email(p),
        "port": p.get("pinned_port"),
        "node": (node or {}).get("name", ""),
        "ip": (node or {}).get("ip", "") or p.get("manual_ip", ""),
        "country": (node or {}).get("country", ""),
        "dot": dot,
        "installed": {"cli": cli, "gui": gui, "wslcli": system_profiles.installed_wslcli(p),
                      "chrome": p.get("pinned_port") is not None},
    }


def sorted_rows(rows: list, default: bool) -> list:
    """Cards in the order shown (SPEC 22): by {L} when ⇅ is on, else the drag order (shared with the GUI)."""
    return sorted(rows, key=lambda r: ordering.sort_key(r.get("dnd_pos"), r["logical"], default, r["id"]))


def _default_ipc(cmd: str) -> Optional[str]:
    return send_ipc_request(cmd, port=DEFAULT_IPC_PORT, timeout=6)


def _gui_reply(ipc, cmd: str) -> Optional[dict]:
    """The GUI's JSON reply, or None when it is not running (then the console writes the file itself)."""
    try:
        reply = ipc(cmd)
    except OSError:
        return None
    if not reply:
        return None
    try:
        return json.loads(reply)
    except ValueError:
        return {"ok": False, "error": reply}


def _edit_file(change: Callable[[dict], Any], load=None, save=None) -> None:
    load = load or system_profiles.load
    save = save or system_profiles.save
    data = load()
    change(data)
    save(data)


def set_name(pid: int, name: str, ipc=None, load=None, save=None) -> str:
    """The user's name of a profile (the service name Profile-N stays). Through the GUI (it owns
    system_profiles.json); without the GUI - in the file. Returns '' or the error."""
    name = (name or "").strip()
    data = _gui_reply(ipc or _default_ipc, f"SP_SET_NAME {int(pid)} {urllib.parse.quote(name)}".rstrip())
    if data is None:
        try:
            _edit_file(lambda d: system_profiles.set_name(d, pid, name), load, save)
        except Exception as e:
            return str(e)
        return ""
    return "" if data.get("ok") else str(data.get("error") or "ошибка")


def set_order(ids: list, ipc=None, load=None, save=None) -> str:
    """Drag-and-drop order of the cards: ids top to bottom -> "dnd_pos" (system_profiles.json)."""
    ids = [int(i) for i in ids]
    data = _gui_reply(ipc or _default_ipc, "SP_SET_ORDER " + ",".join(map(str, ids)))
    if data is None:
        try:
            _edit_file(lambda d: system_profiles.set_positions(d, {p: i for i, p in enumerate(ids)}), load, save)
        except Exception as e:
            return str(e)
        return ""
    return "" if data.get("ok") else str(data.get("error") or "ошибка")


def service_lines(row: dict) -> list:
    """What the "…" button shows (and copies on click): service name, user's name, pinned node."""
    lines = [("Служебное название", row["sid"]), ("Имя", row["user_name"] or "- (показывается служебное)")]
    if row.get("port") is not None:
        lines.append(("Закреплённый узел", f"{row.get('node_sid') or 'без служебного названия'} :{row['port']}"))
    return lines


_GEO_RE = r"^(\d+)x(\d+)([+-]-?\d+[+-]-?\d+)?$"


def to_logical(geometry: str, scale: float) -> str:
    """Tk geometry "WxH+X+Y" in screen px -> the size in logical px (position stays): what is saved."""
    import re
    m = re.match(_GEO_RE, geometry or "")
    if not m:
        return ""
    w, h = round(int(m.group(1)) / scale), round(int(m.group(2)) / scale)
    return f"{w}x{h}{m.group(3) or ''}"


def to_screen(saved: str, scale: float, size: str = DEFAULT_SIZE) -> str:
    """Saved geometry (logical size) -> screen px; nothing saved -> the default for the size (M 410x768)."""
    import re
    m = re.match(_GEO_RE, saved if isinstance(saved, str) else "")
    if not m:
        w, h = SIZES.get(size, SIZES[DEFAULT_SIZE])["width"], DEFAULT_WH[1]
        return f"{round(w * scale)}x{round(h * scale)}"
    return f"{round(int(m.group(1)) * scale)}x{round(int(m.group(2)) * scale)}{m.group(3) or ''}"


def open_component(row: dict, kind: str) -> str:
    """CLI / GUI / WSL-CLI: start its shortcut (same chain as from the Desktop: IP check, toast, block)."""
    lnk = system_profiles.find_shortcut(kind, row["logical"])
    name = system_profiles.shortcut_name(kind, row["logical"])
    if lnk is None:
        raise FileNotFoundError(f"Ярлык {name} не найден (Рабочий стол, C:\\MyFiles\\Proxy\\ink, proxys\\ink)")
    os.startfile(str(lnk))
    return name


def open_chrome(pid: int) -> str:
    """Chrome of the port the profile is pinned to NOW (read from system_profiles.json), IP check first."""
    port = chrome_launch.port_of_profile(pid)
    chrome_launch.ensure_instance(port)
    return chrome_launch.launch(port, pid, label=f"Chrome Profile-{pid}")


def main_gui_command() -> list:
    """How to start the main vless2socks window when it is not running."""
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


def console_command() -> list:
    """How the main GUI starts the console (frozen exe: the same exe with --profiles-console)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--profiles-console"]
    pyw = HERE / ".venv" / "Scripts" / "pythonw.exe"
    exe = str(pyw) if pyw.exists() else sys.executable.replace("python.exe", "pythonw.exe")
    return [exe, str(HERE / "profiles_console.py")]


def send_console(cmd: str, timeout: float = 1.0) -> Optional[str]:
    try:
        with socket.create_connection(("127.0.0.1", CONSOLE_PORT), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(f"{cmd}\n".encode())
            return s.recv(64).decode(errors="replace").strip()
    except OSError:
        return None


def code_stamp() -> str:
    """Modification time of this file: a console started from older code answers an older stamp."""
    try:
        return str(int(Path(__file__).stat().st_mtime))
    except OSError:
        return "0"


CODE_STAMP = code_stamp()          # of the code this process loaded


def open_console(popen=subprocess.Popen, wait=None) -> str:
    """Main GUI's "Профили" tab / tray / start: bring the console up, start it if it is not running.
    A console running older code (no VERSION answer, or an older stamp) is closed and started anew, so an
    update of profiles_console.py reaches the screen without closing it by hand."""
    import time
    wait = wait or time.sleep
    running = send_console("PING") == "OK"
    if running:
        if send_console("VERSION") == code_stamp():
            send_console("SHOW")
            return "shown"
        if send_console("QUIT") != "OK":             # pre-QUIT console: cannot be asked to close
            send_console("SHOW")
            return "shown (old version - close it from its tray: Закрыть пульт)"
        for _ in range(30):                           # until its port is free
            wait(0.1)
            if send_console("PING", timeout=0.3) != "OK":
                break
        popen(console_command(), cwd=str(HERE), close_fds=True)
        return "restarted (newer code)"
    popen(console_command(), cwd=str(HERE), close_fds=True)
    return "started"


def icon_path() -> Optional[str]:
    for base in (HERE, Path(getattr(sys, "_MEIPASS", HERE)), Path(sys.executable).parent):
        p = base / "v2s.ico"
        if p.exists():
            return str(p)
    return None


# ── window ──
class ProfilesConsole:
    def __init__(self) -> None:
        import tkinter as tk
        self.tk = tk
        self._quitting = False
        self._start_server()                         # first: a taken port (second console) fails before any window
        _set_app_id()
        _set_dpi_aware()                             # sharp window and a full-size taskbar icon at 150-200 %
        self.root = tk.Tk()
        global SCALE
        SCALE = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self.root.title("Пульт профилей - vless2socks")
        ico = icon_path()
        if ico:
            try:
                self.root.iconbitmap(default=ico)
            except tk.TclError:
                pass
        self.root.configure(bg=C["bg"])
        self.root.minsize(px(300), px(220))
        self.size = settings_manager.get_setting(SIZE_KEY, DEFAULT_SIZE)
        if self.size not in SIZES:
            self.size = DEFAULT_SIZE
        self.rows: list = []
        self.cards: dict = {}
        self.sort_default = ordering.is_default(settings_manager.get_setting)
        self._drag: Optional[dict] = None
        self._editing: Optional[int] = None         # profile id whose name is being edited
        self.editor = None
        self.live = False
        self.error = ""
        self._sig = None
        self._tray = None
        self._build_chrome()
        # saved in logical px (the size looks the same at 100-200 %); default M 410x768
        self.root.geometry(to_screen(settings_manager.get_setting(GEOMETRY_KEY, ""), SCALE, self.size))
        if ico:
            self.root.update_idletasks()
            set_window_icons(self.root, ico)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.root.bind("<Configure>", self._on_configure, add="+")
        self._start_tray()
        self.refresh()

    # header in two lines (one did not fit at L): title + link state; S/M/L, ⇅, back to the main window
    def _build_chrome(self) -> None:
        tk = self.tk
        from tooltip import Tooltip
        head = tk.Frame(self.root, bg=C["surface"])
        head.pack(fill=tk.X)
        line1 = tk.Frame(head, bg=C["surface"])
        line1.pack(fill=tk.X)
        self.lbl_title = tk.Label(line1, text="🧩 Пульт профилей", bg=C["surface"], fg=C["text"],
                                  font=("Segoe UI", 11, "bold"))
        self.lbl_title.pack(side=tk.LEFT, padx=px((10, 4)), pady=px((8, 2)))
        self.lbl_link = tk.Label(line1, text="●", bg=C["surface"], fg=C["muted"], font=("Segoe UI", 9))
        self.lbl_link.pack(side=tk.LEFT, pady=px((8, 2)))
        line2 = tk.Frame(head, bg=C["surface"])
        line2.pack(fill=tk.X)
        self.head_lines = (line1, line2)
        self.size_btns = {}
        sizes = tk.Frame(line2, bg=C["surface"])
        sizes.pack(side=tk.LEFT, padx=px((8, 4)), pady=px((2, 6)))
        for key, spec in SIZES.items():
            b = self._button(sizes, spec["label"], C["subtext"], lambda k=key: self.set_size(k), font=9, pad=7)
            b.pack(side=tk.LEFT, padx=px(1))
            self.size_btns[key] = b
        # ⇅ "sort by default": lit - by {L}, off - the drag-and-drop order; shared with the GUI (SPEC 22)
        self.btn_sort = self._button(line2, "⇅", C["subtext"], self.toggle_sort_default, font=10, pad=8)
        self.btn_sort.pack(side=tk.LEFT, padx=px(4), pady=px((2, 6)))
        self.sort_tip = Tooltip(self.btn_sort, self.sort_tip_text)
        self.btn_main = self._button(line2, "⌂ vless2socks", C["blue"], self.go_main, font=9, pad=8)
        self.btn_main.pack(side=tk.RIGHT, padx=px((4, 10)), pady=px((2, 6)))
        self._mark_size()
        self._mark_sort()
        self.lbl_status = tk.Label(self.root, text="", bg=C["bg"], fg=C["muted"], font=("Segoe UI", 8), anchor="w")
        self.lbl_status.pack(fill=tk.X, padx=px(10), pady=px((4, 0)))

        body = tk.Frame(self.root, bg=C["bg"])
        body.pack(fill=tk.BOTH, expand=True)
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

    def _button(self, parent, text, accent, command, font=9, pad=6, enabled=True):
        """Calm button: dark body, accent text (style of the main window, 02.11.2026)."""
        tk = self.tk
        b = tk.Label(parent, text=text, bg=C["control"], fg=accent if enabled else C["muted"], cursor="hand2" if enabled else "",
                     font=("Segoe UI", font, "bold"), padx=px(pad), pady=px(2))
        b.is_button = True                            # a press on it is a click, never a card drag
        if enabled:
            b.bind("<Button-1>", lambda e: command())
            b.bind("<Enter>", lambda e: b.configure(bg=C["hover"]))
            b.bind("<Leave>", lambda e: b.configure(bg=getattr(b, "rest_bg", C["control"])))
        return b

    # ⇅ sort toggle (settings.json "sort_default", the same as the GUI's)
    def sort_tip_text(self) -> str:
        if self.sort_default:
            return "Сортировка: по номеру ({L}). Нажмите - вернуть ваш порядок drag and drop"
        return "Сортировка: ваш порядок drag and drop. Нажмите - отсортировать по номеру ({L})"

    def _mark_sort(self) -> None:
        on = self.sort_default
        self.btn_sort.rest_bg = C["hover"] if on else C["control"]
        self.btn_sort.configure(bg=self.btn_sort.rest_bg, fg=C["blue"] if on else C["muted"])

    def toggle_sort_default(self, notify=None) -> None:
        self.sort_default = not self.sort_default
        settings_manager.set_setting(ordering.SORT_DEFAULT_KEY, self.sort_default)
        self._mark_sort()
        self._sig = None
        self.render()
        self._tell_gui(notify)

    def _tell_gui(self, notify=None) -> None:
        """REFRESH: the GUI redraws its Overview (order, ⇅) now, not at its next refresh."""
        notify = notify or (lambda: send_ipc_request("REFRESH", port=DEFAULT_IPC_PORT, timeout=2))
        threading.Thread(target=lambda: _quiet(notify), daemon=True).start()

    def _mark_size(self) -> None:
        for key, b in self.size_btns.items():
            b.configure(fg=C["text"] if key == self.size else C["muted"],
                        bg=C["hover"] if key == self.size else C["control"])

    def set_size(self, key: str) -> None:
        if key not in SIZES or key == self.size:
            return
        self.size = key
        settings_manager.set_setting(SIZE_KEY, key)
        self._mark_size()
        h = max(self.root.winfo_height(), px(220))
        self.root.geometry(f"{px(SIZES[key]['width'])}x{h}")
        settings_manager.set_setting(GEOMETRY_KEY, to_logical(f"{px(SIZES[key]['width'])}x{h}", SCALE))
        self._sig = None
        self.render()

    def _on_wheel(self, e) -> None:
        self.canvas.yview_scroll(int(-e.delta / 120), "units")

    def _on_configure(self, e) -> None:
        if e.widget is not self.root or self.root.state() != "normal":
            return
        if getattr(self, "_geo_job", None):
            self.root.after_cancel(self._geo_job)
        self._geo_job = self.root.after(800, lambda: settings_manager.set_setting(
            GEOMETRY_KEY, to_logical(self.root.geometry(), SCALE)))       # logical px (SCALE-independent)

    # data
    def refresh(self) -> None:
        def work():
            rows, live, err = fetch_rows()
            try:
                self.root.after(0, lambda: self._apply(rows, live, err))
            except RuntimeError:
                pass
        threading.Thread(target=work, daemon=True, name="console-refresh").start()
        self.root.after(REFRESH_MS, self.refresh)

    def _apply(self, rows, live, err) -> None:
        default = ordering.is_default(settings_manager.get_setting)   # the GUI may have switched ⇅
        if default != self.sort_default:
            self.sort_default = default
            self._mark_sort()
        rows = sorted_rows(rows, self.sort_default)
        changed = rows != self.rows
        self.rows, self.live, self.error = rows, live, err
        if changed and self._tray is not None:
            try:
                self._tray.update_menu()               # the "Профили" submenu follows the cards
            except Exception:
                pass
        self.lbl_link.configure(fg=C["green"] if live else C["muted"])
        self.lbl_status.configure(text=(f"vless2socks: {'подключено' if live else 'не запущен - состояние узлов неизвестно'}"
                                        + (f" · {err}" if err else "")))
        self.render()

    # cards
    def render(self) -> None:
        if self._drag is not None or self._editing is not None:
            return                                     # a redraw would drop the dragged card / the editor
        self.rows = sorted_rows(self.rows, self.sort_default)
        sig = (self.size, self.sort_default, json.dumps(self.rows, sort_keys=True))
        if sig == self._sig:
            return
        self._sig = sig
        for w in self.list.winfo_children():
            w.destroy()
        spec = SIZES[self.size]
        if not self.rows:
            self.tk.Label(self.list, text="Нет профилей" if not self.error else self.error, bg=C["bg"], fg=C["muted"],
                          font=("Segoe UI", 10)).pack(pady=px(20))
        self.cards = {}
        for row in self.rows:
            self._card(row, spec)

    def _card(self, row: dict, spec: dict) -> None:
        tk = self.tk
        f = spec["font"]
        card = tk.Frame(self.list, bg=C["card"])
        card.pack(fill=tk.X, padx=px(8), pady=px((6, 0)))
        card.pid = row["id"]
        self.cards[row["id"]] = card
        top = tk.Frame(card, bg=C["card"])
        top.pack(fill=tk.X, padx=px(8), pady=px((6, 2 if spec["lines"] > 1 else 6)))
        tk.Label(top, text="●", bg=C["card"], fg=row["dot"], font=("Segoe UI", f)).pack(side=tk.LEFT)
        tk.Label(top, text=f"{{{row['logical']}}}", bg=C["card"], fg=C["subtext"], font=("Consolas", f)).pack(side=tk.LEFT, padx=px((4, 6)))
        name = tk.Label(top, text=row["name"], bg=C["card"], fg=C["text"], font=("Segoe UI", f, "bold"))
        name.pack(side=tk.LEFT)
        card.name_label = name
        # the user's name: double click or ✎ (the service name Profile-N never changes, SPEC 21)
        name.bind("<Double-Button-1>", lambda e, r=row: self.start_rename(r["id"]))
        edit = self._button(top, "✎", C["subtext"], lambda r=row: self.start_rename(r["id"]), font=f - 2, pad=3)
        edit.rest_bg = C["card"]
        edit.configure(bg=C["card"])
        edit.pack(side=tk.LEFT, padx=px((2, 0)))
        card.edit_btn = edit
        more = self._button(top, "…", C["subtext"], lambda r=row: self.show_service_names(r), font=f - 1, pad=5)
        more.pack(side=tk.RIGHT, padx=px((2, 0)))
        card.more_btn = more
        if spec["lines"] == 1:
            self._buttons(top, row, spec, side=tk.RIGHT)
            self._bind_drag_tree(card)
            return
        if row["email"]:
            tk.Label(top, text=row["email"], bg=C["card"], fg=C["peach"], font=("Segoe UI", f - 2)).pack(side=tk.LEFT, padx=px((8, 0)))
        node = f":{row['port']}" if row["port"] is not None else "не закреплён"
        if spec["lines"] >= 3 and row["node"]:
            node = f"SystemProxy: {row['node']} {node}"
            tk.Label(card, text=node, bg=C["card"], fg=C["subtext"], font=("Consolas", f - 2), anchor="w").pack(fill=tk.X, padx=px(10))
            node = ""
        geo = " · ".join(x for x in (node, row["country"], row["ip"]) if x)
        if geo:
            tk.Label(card, text=geo, bg=C["card"], fg=C["yellow"] if row["ip"] else C["muted"],
                     font=("Segoe UI", f - 2, "bold"), anchor="w").pack(fill=tk.X, padx=px(10))
        bar = tk.Frame(card, bg=C["card"])
        bar.pack(fill=tk.X, padx=px(8), pady=px((4, 8)))
        self._buttons(bar, row, spec, side=tk.LEFT)
        self._bind_drag_tree(card)

    # rename: the user's name (shown instead of Profile-N; the service name stays, SPEC 21)
    def start_rename(self, pid: int) -> None:
        card = self.cards.get(pid)
        row = next((r for r in self.rows if r["id"] == pid), None)
        if card is None or row is None or self._editing is not None:
            return
        tk = self.tk
        lbl = card.name_label
        var = tk.StringVar(value=row["user_name"])
        entry = tk.Entry(lbl.master, textvariable=var, bg=C["surface"], fg=C["text"], insertbackground=C["text"],
                         relief="flat", font=lbl.cget("font"), width=max(12, len(row["user_name"]) + 2))
        entry.pack(side=tk.LEFT, before=lbl)
        lbl.pack_forget()
        self._editing = pid
        self.editor = entry
        done = {"v": False}

        def finish(save: bool) -> None:
            if done["v"]:
                return
            done["v"] = True
            value = var.get().strip()
            self._editing = None
            self.editor = None
            try:
                entry.destroy()
            except tk.TclError:
                pass
            if save and value != row["user_name"]:
                self.rename(pid, value)
            else:
                self._sig = None
                self.render()
        entry.bind("<Return>", lambda e: finish(True))
        entry.bind("<KP_Enter>", lambda e: finish(True))
        entry.bind("<Escape>", lambda e: finish(False))
        entry.bind("<FocusOut>", lambda e: finish(True))
        entry.select_range(0, tk.END)
        entry.focus_set()
        self.finish_edit = finish

    def rename(self, pid: int, name: str, setter=None) -> str:
        err = (setter or set_name)(pid, name)
        if err:
            self.lbl_status.configure(text=f"Имя не сохранено: {err}")
        else:
            for r in self.rows:                      # shown at once; the next refresh confirms it
                if r["id"] == pid:
                    r["user_name"] = name
                    r["name"] = service_names.shown_name(name, r["sid"])
        self._sig = None
        self.render()
        return err

    # "…": service names (a click on a line copies it)
    def show_service_names(self, row: dict, popup: bool = True):
        tk = self.tk
        menu = tk.Menu(self.root, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"])
        for label, value in service_lines(row):
            menu.add_command(label=f"{label}: {value}", command=lambda v=value: self.copy(v))
        menu.add_separator()
        menu.add_command(label="Клик по строке - копировать. Связи - по служебному названию.", state="disabled")
        if popup:
            x, y = self.root.winfo_pointerxy()
            try:
                menu.tk_popup(x, y)
            finally:
                menu.grab_release()
        return menu

    def copy(self, text: str) -> None:
        text = str(text).split(" (")[0].split(" :")[0]     # "Proxy-3 :1017" -> the service name itself
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.lbl_status.configure(text=f"Скопировано: {text}")

    # drag and drop of the cards (SPEC 22): press on a card (not a button), 6 px, the card follows the pointer,
    # a line shows where it lands; the drop saves the order (SP_SET_ORDER) and turns ⇅ off
    DRAG_THRESHOLD = 6

    def _bind_drag_tree(self, card) -> None:
        def bind(w):
            w.bind("<ButtonPress-1>", lambda e, c=card: self._drag_press(e, c), add="+")
            w.bind("<B1-Motion>", self._drag_motion, add="+")
            w.bind("<ButtonRelease-1>", self._drag_release, add="+")

        def walk(w):
            for ch in w.winfo_children():
                if getattr(ch, "is_button", False) or isinstance(ch, self.tk.Entry):
                    continue
                bind(ch)
                walk(ch)
        bind(card)
        walk(card)

    def _drag_press(self, e, card) -> None:
        self._drag = None
        if self._editing is not None or len(self.rows) < 2:
            return
        self._drag = {"card": card, "y0": e.y_root, "active": False, "index": None, "line": None}

    def _drag_motion(self, e) -> None:
        d = self._drag
        if d is None:
            return
        if not d["active"]:
            if abs(e.y_root - d["y0"]) < px(self.DRAG_THRESHOLD):
                return
            d["active"] = True
            card = d["card"]
            d["offset"] = d["y0"] - card.winfo_rooty()
            d["h"] = card.winfo_height()
            card.pack_forget()                         # out of the column: it follows the pointer
            card.place(in_=self.list, x=px(8), width=max(1, self.list.winfo_width() - px(16)), height=d["h"])
            card.lift()
            card.configure(highlightthickness=1, highlightbackground=C["blue"])
            self.list.update_idletasks()
            self.root.configure(cursor="fleur")
        y = e.y_root - self.list.winfo_rooty()
        d["card"].place_configure(y=y - d["offset"])
        others = [c for c in self.list.pack_slaves() if hasattr(c, "pid")]
        i = sum(1 for c in others if c.winfo_y() + c.winfo_height() / 2 < y)
        d["index"] = i
        if i < len(others):
            ly = others[i].winfo_y() - px(4)
        elif others:
            ly = others[-1].winfo_y() + others[-1].winfo_height() + px(2)
        else:
            ly = 0
        if d["line"] is None:
            d["line"] = self.tk.Frame(self.list, bg=C["blue"], height=px(3))
        d["line"].place(in_=self.list, x=px(8), y=ly, width=max(1, self.list.winfo_width() - px(16)), height=px(3))
        d["line"].lift()

    def _drag_release(self, _e=None, saver=None) -> None:
        d, self._drag = self._drag, None
        if d is None or not d["active"]:
            return
        self.root.configure(cursor="")
        if d["line"] is not None:
            d["line"].destroy()
        ids = [c.pid for c in self.list.pack_slaves() if hasattr(c, "pid")]
        ids.insert(d["index"] if d["index"] is not None else len(ids), d["card"].pid)
        if ids != [r["id"] for r in self.rows]:
            self.drop_order(ids, saver)
        self._sig = None
        self.render()

    def drop_order(self, ids: list, saver=None) -> str:
        """Save the order shown (ids top to bottom); a drop with ⇅ on turns it off (the user's order now)."""
        err = (saver or set_order)(ids)
        if err:
            self.lbl_status.configure(text=f"Порядок не сохранён: {err}")
            return err
        pos = {pid: float(i) for i, pid in enumerate(ids)}
        for r in self.rows:
            r["dnd_pos"] = pos.get(r["id"], r.get("dnd_pos"))
        if self.sort_default:
            self.sort_default = False
            settings_manager.set_setting(ordering.SORT_DEFAULT_KEY, False)
            self._mark_sort()
        self._tell_gui()
        return ""

    def _buttons(self, parent, row, spec, side) -> None:
        items = COMPONENTS if side == self.tk.LEFT else tuple(reversed(COMPONENTS))
        for kind, text, short, accent in items:
            ok = row["installed"][kind]
            label = text if spec["texts"] else short
            b = self._button(parent, label, accent, lambda k=kind, r=row: self.run(r, k), font=spec["btn_font"],
                             pad=spec["btn_pad"], enabled=ok)
            b.pack(side=side, padx=px(2))

    def run(self, row: dict, kind: str) -> None:
        if kind == "chrome":
            def work():
                try:
                    open_chrome(row["id"])
                except Exception as e:
                    text = str(e)
                    if "проверка IP" not in text:            # a failed IP check is toasted by verify_and_notify
                        chrome_launch.toast_failure(f"Chrome Profile-{row['id']}", text)
            threading.Thread(target=work, daemon=True).start()
            return
        try:
            open_component(row, kind)
        except (OSError, FileNotFoundError) as e:
            from tkinter import messagebox
            messagebox.showwarning("Пульт профилей", str(e), parent=self.root)

    # window / tray
    def go_main(self) -> None:
        threading.Thread(target=show_main_gui, daemon=True).start()

    def hide_to_tray(self) -> None:
        if self._tray is None:              # no tray (pystray missing): the cross minimizes instead
            self.root.iconify()
            return
        self.root.withdraw()

    def show(self) -> None:
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(150, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()
        self._sig = None
        self.render()

    def quit(self) -> None:
        self._quitting = True
        try:
            if self._tray is not None:
                self._tray.stop()
        finally:
            self.root.after(0, self.root.destroy)

    def _start_server(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", CONSOLE_PORT))
        srv.listen(4)
        self._srv = srv

        def serve():
            while not self._quitting:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                with conn:
                    try:
                        cmd = conn.recv(64).decode(errors="replace").strip().upper()
                        if cmd == "VERSION":                 # code stamp this console runs (stale check)
                            conn.sendall(f"{CODE_STAMP}\n".encode())
                            continue
                        if cmd == "SHOW" and getattr(self, "root", None) is not None:
                            self.root.after(0, self.show)
                        if cmd == "QUIT" and getattr(self, "root", None) is not None:
                            self.root.after(0, self.quit)
                        conn.sendall(b"OK\n" if cmd in ("SHOW", "PING", "QUIT") else b"UNKNOWN\n")
                    except OSError:
                        pass
        threading.Thread(target=serve, daemon=True, name="console-ipc").start()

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
            return lambda icon=None, item=None: self.root.after(0, fn)

        def profile_menus():
            items = []
            for row in self.rows:
                sub = [pystray.MenuItem(text, later(lambda r=row, k=kind: self.run(r, k)),
                                        enabled=row["installed"][kind]) for kind, text, _, _ in COMPONENTS]
                items.append(pystray.MenuItem(f"{{{row['logical']}}} {row['name']}", pystray.Menu(*sub)))
            return items

        menu = pystray.Menu(
            pystray.MenuItem("Показать пульт", later(self.show), default=True),
            pystray.MenuItem("⌂ Открыть vless2socks", later(self.go_main)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Профили", pystray.Menu(lambda: profile_menus())),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Закрыть пульт", later(self.quit)),
        )
        self._tray = pystray.Icon("vless2socks-profiles", icon=image, title="Пульт профилей (vless2socks)", menu=menu)
        threading.Thread(target=self._tray.run, daemon=True, name="console-tray").start()


def _quiet(fn) -> None:
    try:
        fn()
    except Exception:
        pass


def _set_dpi_aware() -> None:
    """Per-monitor DPI aware before Tk starts. A DPI-unaware window is bitmap-stretched by Windows (blurry)
    and its taskbar button gets the 32 px icon stretched to 64 px at 200 % - the pixelated icon."""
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
    """WM_SETICON with icons loaded from the .ico at the sizes Windows wants now (big: SM_CXICON - 64 px at
    200 %, the taskbar button; small: SM_CXSMICON - title bar). Tk's iconbitmap gives only 16/32 px."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
        for which, metric, minimum in ((1, 11, 48), (0, 49, 16)):         # ICON_BIG/SM_CXICON, ICON_SMALL/SM_CXSMICON
            size = max(user32.GetSystemMetrics(metric), minimum)
            hicon = user32.LoadImageW(None, ico, 1, size, size, 0x10)     # IMAGE_ICON, LR_LOADFROMFILE
            if hicon:
                user32.SendMessageW(hwnd, 0x80, which, hicon)              # WM_SETICON
    except (AttributeError, OSError):
        pass


def _set_app_id() -> None:
    """Own AppUserModelID before the first window: the taskbar shows the console as its own button,
    never stacked with the main vless2socks window."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        pass


def main() -> int:
    if send_console("SHOW") == "OK":                 # already running: bring it up
        return 0
    try:
        app = ProfilesConsole()
    except OSError:                                  # port taken by a console starting right now
        send_console("SHOW")
        return 0
    app.root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
