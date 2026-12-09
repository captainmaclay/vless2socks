#!/usr/bin/env python3
"""Пульт профилей - a separate window for the SystemProfiles (SYSTEM_PROFILE_SPEC.md 20).

A process of its own, so that it has its own taskbar button (explicit AppUserModelID: it never stacks with
the main vless2socks window) and its own tray icon; the window icon is the vless2socks icon (v2s.ico).
Each profile: CLI / GUI / WSL-CLI (its shortcuts {L}_CLI / {L}_GUI / {L}_WSL_CLI) and Chrome (chrome_launch.py:
the port the profile is pinned to now, IP check with the toast). The cross hides the window to the tray;
"⌂ vless2socks" brings the main window up (or starts it).

Data (MODS_STAGE4_PLAN.md stage 4): the mod owns system_profiles.json (store.py: load -> change -> save, a 2 s
mtime watch picks up outside writes); node state comes from the host's NODE_LIST (host_api.py, IPC 10199) -
without the host the cards show no live state. Single instance: a second start sends SHOW to the console's own
port 10198 (a second `--background` start does nothing).

Control port 10198, one connection = one thread (long work never blocks PING): PING SHOW VERSION QUIT REFRESH,
ACTION <json> (card / node actions -> dialogs.py), IPC <line> (commands the host relays from scripts ->
store.handle_ipc), EVENT <name> <json> (backup_restored, services_restarted).
Pushes to the host: MOD_CARDS (cards.py) and MOD_NODE_TAGS (node_tags.py; never on a store error).

Mod "profiles" (MODS_CONTRACT.md): lives in mods/profiles/, started by the host through mod_host.

    pythonw mods/profiles/main.py [--background]   (or: vless2socks.exe --mod profiles [--background])
"""

from __future__ import annotations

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

# HERE = the app root (APP_DIR: .venv, v2s.ico, gui.py and the host modules below), not the mod folder;
# MOD_DIR = mods/profiles (this mod's code; its *.py mtimes are the VERSION stamp, as in mod_host.code_stamp)
if getattr(sys, "frozen", False):
    HERE = Path(sys.executable).resolve().parent
    MOD_DIR = HERE / "mods" / "profiles"
else:
    MOD_DIR = Path(__file__).resolve().parent
    HERE = MOD_DIR.parent.parent
for _p in (str(HERE), str(MOD_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import system_profiles  # noqa: E402
import chrome_launch  # noqa: E402
import settings_manager  # noqa: E402
import ordering  # noqa: E402
import service_names  # noqa: E402
import wsl_gui_update  # noqa: E402
import profile_delete  # noqa: E402
import host_api  # noqa: E402
import store as store_mod  # noqa: E402
import texts  # noqa: E402
from vless2socks.ipc_server import DEFAULT_IPC_PORT, env_port, mod_port_var, request_show_running_instance, send_ipc_request  # noqa: E402

HOST = host_api.HostAPI()                       # the host's IPC (10199 Full / 10299 Lite; tests pass fakes)
HOST_NAME = host_api.HOST_NAME                  # "vless2socks" or "vless2socksLite"
WATCH_S = 2.0                                   # mtime poll of system_profiles.json (outside writes)

APP_ID = f"{HOST_NAME}.ProfilesConsole"         # its own taskbar group (isolated per host brand)
CONSOLE_PORT = env_port(mod_port_var("profiles"), DEFAULT_IPC_PORT - 1)   # 10198 Full / 10298 Lite
CONTROL_MAX = 4 * 1024 * 1024                   # longest control line read (ACTION / WEB / IPC backup <json>)
CONTROL_READ_S = 2.0                            # a client has this long to send its line
CONTROL_SEND_S = 35.0                           # a relayed IPC reply may be big; the host waits up to 30 s
UI_TICK_MS = 50                                 # how often the Tk thread takes work from the other threads
UI_IDLE_AFTER = 20                              # empty ticks in a row before the slow tick
UI_IDLE_TICK_MS = 200                           # the Tk thread looks for work this often when idle
LINK_TRIES = 30                                 # start-up: wait for the host this many times (WATCH_S apart)
SIZE_KEY = "profiles_console_size"              # settings.json, travels in .hbak backups like every setting
GEOMETRY_KEY = "profiles_console_geometry"
REFRESH_MS = 3000
#: the window is hidden (tray / web view): the same 3 s - the MOD_CARDS of the host's Overview (the web view) follow
#: the node states from here (19.11.2026: was 60 s for a few hours, back to REFRESH_MS)
REFRESH_HIDDEN_MS = REFRESH_MS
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
COMPONENTS = (("wslcli", "WSL-CLI", "WSL", C["teal"]), ("cli", "CLI", "CLI", C["blue"]),
              ("gui", "GUI", "GUI", C["purple"]), ("chrome", "◎ Chrome", "◎", C["peach"]))

# WSL-CLI / CLI / GUI can be dragged into any order (one order for every card); Chrome stays after them.
# settings.json, so the order travels in .hbak backups and comes back on restore.
BUTTONS_ORDER_KEY = "profiles_console_buttons"
REORDERABLE = ("wslcli", "cli", "gui")


def normalize_order(order) -> list:
    """Saved order -> the 3 reorderable kinds, each once (unknown dropped, missing appended in default order)."""
    out = []
    for k in order if isinstance(order, (list, tuple)) else ():
        if k in REORDERABLE and k not in out:
            out.append(k)
    return out + [k for k in REORDERABLE if k not in out]


def button_order(get=None) -> list:
    return normalize_order((get or settings_manager.get_setting)(BUTTONS_ORDER_KEY, list(REORDERABLE)))


def components(order=None) -> tuple:
    """COMPONENTS in the order shown: the reorderable ones as saved, then the rest (Chrome)."""
    order = normalize_order(order if order is not None else button_order())
    by_kind = {c[0]: c for c in COMPONENTS}
    return tuple(by_kind[k] for k in order) + tuple(c for c in COMPONENTS if c[0] not in REORDERABLE)


def moved(order: list, kind: str, index: int) -> list:
    """order with kind put at index (index counted among the others)."""
    rest = [k for k in normalize_order(order) if k != kind]
    index = max(0, min(int(index), len(rest)))
    return rest[:index] + [kind] + rest[index:]


# ── data (no Tk: tested in tests/test_profiles_console.py) ──
def _default_nodes() -> Optional[list]:
    return HOST.node_list()


def fetch_rows(nodes: Callable[[], Optional[list]] = None, load: Callable[[], dict] = None) -> tuple[list, bool, str]:
    """(rows, live, error): rows for the cards from system_profiles.json (the mod owns it) and the host's
    NODE_LIST; live - the host answered (node state known)."""
    return fetch_and_feed(None, nodes=nodes, load=load)


def row_of(p: dict, live: bool) -> dict:
    from dialogs import bridge_part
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
        "sid": system_profiles.profile_sid(p),                    # Profile-N, never changes (SPEC 21)
        "user_name": (p.get("name") or "").strip(),
        "name": service_names.shown_name(p.get("name") or "", system_profiles.profile_sid(p)),
        "node_sid": (node or {}).get("sid", "") or p.get("pinned_sid", ""),
        "dnd_pos": p.get("dnd_pos"),
        "email": system_profiles.shown_email(p),
        "port": p.get("pinned_port"),
        "node": (node or {}).get("name", ""),
        "ip": (node or {}).get("ip", "") or (node or {}).get("ip_shown", "") or p.get("manual_ip", ""),
        "country": (node or {}).get("country", ""),
        "dot": dot,
        # IP globe like on the Overview cards (16): green - confirmed in this run of the node; date of that IP
        "ip_confirmed": bool((node or {}).get("ip_confirmed")),
        "ip_at": (node or {}).get("ip_at") or 0,
        "running": bool((node or {}).get("running")),
        # On-Bridge node (15.4): the bridge part - its own icon state and the last bridge IP with its date
        "on_bridge": bool((node or {}).get("on_bridge")),
        "bridge": bridge_part(node) if (node or {}).get("on_bridge") else None,
        "installed": {"cli": cli, "gui": gui, "wslcli": system_profiles.installed_wslcli(p),
                      "chrome": p.get("pinned_port") is not None},
        "agy": system_profiles.agy_enabled(p),          # right click -> Добавить / Убрать agy (SPEC 18.3)
    }


def check_ip(pid: int, with_bridge: bool = False, host=None, load=None) -> str:
    """"Check IP" / "Check IP + Bridge" of the profile's pinned node, done by the host (NODE_CHECK_IP: it records
    the result in the IP history; the card shows it on the next refresh). Returns '' or the error."""
    try:
        port = system_profiles.get((load or system_profiles.load)(), int(pid)).get("pinned_port")
    except Exception as e:
        return str(e)
    if port is None:
        return "no pinned node"
    return host_api.error_of((host or HOST).node_check_ip(int(port), with_bridge))


def ip_date(ts) -> str:
    import time
    return time.strftime("%d.%m.%y %H:%M", time.localtime(ts)) if ts else ""


def bridge_line(row: dict) -> str:
    """Text after the bridge icon: the GUI's summary (bridge in use, last bridge IP, its date)."""
    b = row.get("bridge") or {}
    return b.get("summary") or ("IP моста не проверен" if b.get("via") else "")


def sorted_rows(rows: list, default: bool) -> list:
    """Cards in the order shown (SPEC 22): by {L} when ⇅ is on, else the drag order (shared with the GUI)."""
    return sorted(rows, key=lambda r: ordering.sort_key(r.get("dnd_pos"), r["logical"], default, r["id"]))


# ── MOD_CARDS (MODS_CONTRACT.md Stage 3): the Overview cards of the SystemProfile section, drawn by the host ──
MOD_ID = "profiles"
CARDS_HEARTBEAT = 15.0       # push at least this often (the host drops cards older than 45 s)
CARDS_TICK = 1.0             # pusher thread wake-up (heartbeat check); a feed / force wakes it at once besides
CARDS_RETRY = 5.0            # after a failed push (host not running / refused) try again this much later
LOG: list = []               # last lines of the console's own log (no log file of its own)


def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    LOG.append(line)
    del LOG[:-200]
    if sys.stderr is not None:                       # pythonw: no stderr
        try:
            print(line, file=sys.stderr)
        except (OSError, ValueError):
            pass


def _push(line: str) -> bool:
    """One MOD_CARDS / MOD_NODE_TAGS line to the host IPC; True when the host answered {"ok": true}."""
    reply = send_ipc_request(line, port=DEFAULT_IPC_PORT, timeout=4)
    if not reply:
        return False
    try:
        data = json.loads(reply)
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    if not data.get("ok"):
        log(f"{line.split(' ', 1)[0]} refused: {data.get('error')}")
    return bool(data.get("ok"))


def send_cards(line: str) -> bool:
    """MOD_CARDS profiles <json> to the host IPC; True when the host answered {"ok": true}."""
    return _push(f"MOD_CARDS {MOD_ID} {line}")


def send_tags(line: str) -> bool:
    """MOD_NODE_TAGS profiles <json> to the host IPC; True when the host answered {"ok": true}."""
    return _push(f"MOD_NODE_TAGS {MOD_ID} {line}")


class CardsPusher:
    """Background pusher of the cards (never on the Tk thread). feed() gets the store's profiles
    ({"ok", "profiles", "error"}: the GET_SYSTEM_PROFILES shape); step() builds the cards and sends them when they
    changed (rev + 1) or the last push is CARDS_HEARTBEAT old. send / clock / lang / build are injectable
    (tests never touch the real ports)."""

    NAME = "MOD_CARDS"

    def __init__(self, send: Callable[[str], bool] = None, clock: Callable[[], float] = time.monotonic,
                 lang: Callable[[], str] = None, build=None, heartbeat: float = CARDS_HEARTBEAT) -> None:
        import cards
        self.send = send or self._default_send()
        self.clock = clock
        self.lang = lang or cards.settings_language     # the console itself is ru-only: the app's language
        self.build = build or self._default_build()
        self.heartbeat = heartbeat
        self.rev = 0
        self._lock = threading.Lock()
        self._data: Optional[dict] = None              # last good data
        self._dirty = False                            # new data not yet built
        self._body: Optional[str] = None               # last built JSON with rev 0 (change check)
        self._line: Optional[str] = None               # JSON line to push (with rev)
        self._pending = False                          # _line not delivered yet
        self._sent_at: Optional[float] = None
        self._retry_at: Optional[float] = None         # after a failed send: not before this
        self._wake = threading.Event()
        self._stop = False
        self._thread: Optional[threading.Thread] = None

    def _default_send(self):
        return send_cards

    def _default_build(self):
        import cards
        return cards.build_cards

    def accepts(self, reply: dict) -> bool:
        return bool(reply.get("ok"))

    def feed(self, reply) -> bool:
        """The store's profiles (JSON text or dict); False (ignored) when not ok."""
        if isinstance(reply, str):
            try:
                reply = json.loads(reply)
            except ValueError:
                return False
        if not isinstance(reply, dict) or not self.accepts(reply):
            return False
        with self._lock:
            self._data, self._dirty = reply, True
        self._wake.set()
        return True

    def pause(self) -> None:
        """Push nothing until the next feed (MOD_NODE_TAGS on a store error)."""
        with self._lock:
            self._data, self._dirty = None, False
            self._body = self._line = None
            self._pending = False

    def force(self) -> None:
        """Send the current line again at once (an inline edit was refused: the host shows the old value)."""
        with self._lock:
            if self._data is not None:
                self._dirty = True
            if self._line is not None:
                self._pending, self._retry_at = True, None
        self._wake.set()

    def step(self) -> bool:
        """Build (when new data came) and push (when changed or the heartbeat is due). True when sent."""
        with self._lock:
            data, dirty = self._data, self._dirty
            self._dirty = False
        if data is None:
            return False
        if dirty:
            lang = self.lang()
            doc = self.build(data, lang, 0)
            body = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            with self._lock:
                if self._data is None:                 # paused meanwhile
                    return False
                if body != self._body:
                    self._body = body
                    self.rev += 1
                    doc["rev"] = self.rev
                    self._line = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
                    self._pending, self._retry_at = True, None
        with self._lock:
            line = self._line
            if line is None:
                return False
            now = self.clock()
            if self._pending:
                due = self._retry_at is None or now >= self._retry_at
            else:
                due = self._sent_at is None or now - self._sent_at >= self.heartbeat
        if not due:
            return False
        try:
            ok = bool(self.send(line))
        except Exception as e:                       # never let a send kill the thread
            log(f"{self.NAME} send failed: {e}")
            ok = False
        with self._lock:
            if self._line is not line:               # paused / rebuilt meanwhile: that state wins
                return ok
            if ok:
                self._sent_at, self._pending, self._retry_at = now, False, None
            else:                                    # host not there / refused: try again a bit later
                self._pending, self._retry_at = True, now + CARDS_RETRY
        return ok

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop:
            self._wake.wait(CARDS_TICK)
            self._wake.clear()
            if self._stop:
                return
            try:
                self.step()
            except Exception as e:
                log(f"{self.NAME}: {e}")

    def start(self) -> "CardsPusher":
        self._thread = threading.Thread(target=self._loop, daemon=True, name=f"console-{self.NAME.lower()}")
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop = True
        self._wake.set()


class TagsPusher(CardsPusher):
    """MOD_NODE_TAGS: the pinned nodes' tags (node_tags.py), on change + CARDS_HEARTBEAT. Data with a store error
    is refused and pauses the pusher: a broken file must never unpin (unprotect) a node on the host - the host
    keeps the last complete set until a good one comes."""

    NAME = "MOD_NODE_TAGS"

    def _default_send(self):
        return send_tags

    def _default_build(self):
        import node_tags
        return node_tags.build_tags

    def accepts(self, reply: dict) -> bool:
        return bool(reply.get("ok")) and not reply.get("error")

    def feed(self, reply) -> bool:
        if isinstance(reply, dict) and reply.get("error"):
            self.pause()
            return False
        return super().feed(reply)


def store_reply(data: Optional[dict], error: str = "") -> dict:
    """What the pushers get: {"ok": True, "profiles": [...] (ordered), "error": reason or None}."""
    profiles = system_profiles.ordered(data) if data is not None else []
    return {"ok": True, "profiles": profiles, "error": error or None}


def feed_pushers(pushers, data: Optional[dict], error: str = "") -> None:
    """Cards always (a store error shows as the section hint); tags only from a store that loaded fine."""
    if pushers is None:
        return
    if not isinstance(pushers, (list, tuple)):
        pushers = (pushers,)
    reply = store_reply(data, error)
    for p in pushers:
        if p is not None:
            p.feed(reply)


def fetch_and_feed(pushers, nodes: Callable[[], Optional[list]] = None,
                   load: Callable[[], dict] = None) -> tuple[list, bool, str]:
    """Read system_profiles.json once: feed it to the pushers (cards, tags), ask the host's NODE_LIST for the
    node state and build the window's rows. (rows, live, error)."""
    load = load or system_profiles.load
    try:
        data, error = load(), ""
    except Exception as e:                                # unreadable file: show why, no cards, no tags push
        data, error = None, str(e)
    feed_pushers(pushers, data, error)
    if data is None:
        return [], False, error
    try:
        node_list = (nodes or _default_nodes)()
    except Exception:
        node_list = None
    live = node_list is not None
    reply = store_mod.reply_of(data, node_list)
    return [row_of(p, live) for p in reply["profiles"]], live, error


def set_name(pid: int, name: str, store=None) -> str:
    """The user's name of a profile (the service name Profile-N stays): straight into system_profiles.json (the
    mod owns it). Returns '' or the error."""
    try:
        (store or store_mod.Store(HOST)).set_name(int(pid), (name or "").strip())
    except Exception as e:
        return str(e)
    return ""


def set_order(ids: list, store=None) -> str:
    """Drag-and-drop order of the cards: ids top to bottom -> "dnd_pos" (system_profiles.json)."""
    try:
        (store or store_mod.Store(HOST)).set_positions([int(i) for i in ids])
    except Exception as e:
        return str(e)
    return ""


def restart_wsl_any(host=None, local=None) -> tuple[bool, str]:
    """WSL-Restart: by the host when it runs (SERVICES_RESTART wsl: its lock and HUD), else here."""
    reply = (host or HOST).services_restart("wsl")
    if reply is None:
        return (local or restart_wsl)()
    if reply.get("ok"):
        return True, f"WSL перезапускается в {HOST_NAME}…"
    return False, "WSL не перезапущен: " + str(reply.get("error") or "ошибка")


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
    if kind.lower() == "cli" and open_cli_in_herdr(int(row.get("id") or row["logical"]), lnk):
        return name
    os.startfile(str(lnk))
    return name


def open_cli_in_herdr(pid: int, lnk, herdr=None) -> bool:
    """Claude Code CLI of the profile in the herdr session of agy (workspace "claude-pN"; a second press while
    Claude runs -> a new tab = a new chat of the same profile). False -> the caller starts the shortcut itself."""
    if herdr is None:
        import agy_herdr as herdr
    if not herdr.available():
        return False
    import agy_launch
    import claude_herdr
    try:
        claude_herdr.open_cli(int(pid), Path(lnk), agy_launch.STATE_DIR)
        return True
    except Exception as e:                           # herdr broken -> the plain shortcut, never no CLI at all
        agy_launch.log_event(int(pid), f"claude herdr failed ({e}) - plain shortcut")
        return False


def console_python() -> str:
    """python.exe (with a console) for agy_launch.py: the app's .venv, else the one running the console."""
    py = HERE / ".venv" / "Scripts" / "python.exe"
    if py.exists():
        return str(py)
    exe = sys.executable
    return exe[:-len("pythonw.exe")] + "python.exe" if exe.lower().endswith("pythonw.exe") else exe


def open_agy(pid: int, popen=subprocess.Popen, herdr=None) -> None:
    """agy of the profile: agy_launch.py does the IP check, per-profile file token setup and agy (SPEC 18.3).
    Multiple profiles and chats run in parallel without interfering with each other or the desktop Antigravity app.
    With herdr installed it runs in the herdr workspace "agy-pN" (a closed window / dead Windows Terminal does not
    kill it; a second press opens one more chat of the profile in a new tab), else in a new console as before."""
    cmd = [console_python(), str(MOD_DIR / "agy_launch.py"), "--profile", str(int(pid))]
    if herdr is None:
        import agy_herdr as herdr
    if herdr.available():
        import agy_launch
        try:
            herdr.open_profile(int(pid), cmd, str(HERE), agy_launch.STATE_DIR,
                               launcher_running=agy_launch.launcher_running(int(pid)))
            return
        except Exception as e:                       # herdr broken -> the plain console, never no agy at all
            agy_launch.log_event(int(pid), f"herdr failed ({e}) - plain console")
    popen(cmd, cwd=str(HERE), creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0), close_fds=True)


def open_chrome(pid: int) -> str:
    """Chrome of the port the profile is pinned to NOW (read from system_profiles.json), IP check first."""
    port = system_profiles.port_of_profile(pid)
    chrome_launch.ensure_instance(port)
    return chrome_launch.launch(port, pid, label=f"Chrome Profile-{pid}")


WSL_RESTART_TEXT = "WSL-Restart"
WSL_RESTART_SHORT = "WSL ⟳"                      # size S


def restart_wsl(run=None, sleep=None) -> tuple[bool, str]:
    """The main GUI's WSL restart (vless2socks/wsl_restart.py): terminate distros -> shutdown
    (--force on a timeout) -> wait -> wake-up; the message in Russian for the console."""
    from vless2socks.wsl_restart import restart_wsl as _wsl_restart
    ok, msg = _wsl_restart(run=run, sleep=sleep)
    if ok:
        return True, f"WSL перезапущен {time.strftime('%H:%M:%S')}"
    return False, "WSL не перезапущен: " + msg.replace("WSL restart failed: ", "")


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
    """How the console is started (same rule as mod_host.launch_command: frozen exe -> --mod profiles)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--mod", "profiles"]
    pyw = HERE / ".venv" / "Scripts" / "pythonw.exe"
    exe = str(pyw) if pyw.exists() else sys.executable.replace("python.exe", "pythonw.exe")
    return [exe, str(MOD_DIR / "main.py")]


def send_console(cmd: str, timeout: float = 1.0) -> Optional[str]:
    try:
        with socket.create_connection(("127.0.0.1", CONSOLE_PORT), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(f"{cmd}\n".encode())
            return s.recv(64).decode(errors="replace").strip()
    except OSError:
        return None


def code_stamp(mod_dir: Optional[Path] = None) -> str:
    """Newest mtime of the mod's *.py files (same rule as mod_host.code_stamp): a console started from older
    code answers an older stamp to VERSION."""
    try:
        return str(int(max(f.stat().st_mtime for f in (mod_dir or MOD_DIR).rglob("*.py"))))
    except (OSError, ValueError):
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
    def __init__(self, background: bool = False, host=None) -> None:
        import tkinter as tk
        self.tk = tk
        self._quitting = False
        self.background = background                 # --background: no window, tray only
        self._jobs: "queue.SimpleQueue" = queue.SimpleQueue()    # work for the Tk thread (see _ui)
        self.host = host or HOST
        self.store = store_mod.Store(self.host, log=log)
        self.pusher = CardsPusher()                  # MOD_CARDS to the host (own thread, started below)
        self.tags_pusher = TagsPusher()              # MOD_NODE_TAGS (never on a store error)
        self._start_server()                         # first: a taken port (second console) fails before any window
        _set_app_id()
        _set_dpi_aware()                             # sharp window and a full-size taskbar icon at 150-200 %
        self.root = tk.Tk()
        if background:
            self.root.withdraw()                     # no window (before any idle task could map it): tray + port
        global SCALE
        SCALE = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self.root.title(f"Пульт профилей - {HOST_NAME}")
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
        self.btn_order = button_order()
        self._btn_drag: Optional[dict] = None       # a WSL-CLI / CLI / GUI button being dragged
        self._editing: Optional[int] = None         # profile id whose name is being edited
        self.editor = None
        self.live = False
        self.error = ""
        self._sig = None
        self._tray = None
        self.selecting = False                      # "☑ Выделить": checkboxes on the cards
        self.selected: set = set()                  # checked profile ids
        self._build_chrome()
        # saved in logical px (the size looks the same at 100-200 %); default M 410x768
        self.root.geometry(to_screen(settings_manager.get_setting(GEOMETRY_KEY, ""), SCALE, self.size))
        self._big_icons = ico if background else None     # background: no real window yet, set at the first show
        if ico and not background:
            self.root.update_idletasks()
            set_window_icons(self.root, ico)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.root.bind("<Configure>", self._on_configure, add="+")
        import dialogs
        self.dialogs = dialogs.Dialogs(self.root, self.store, self.host, colors=C, log=log,
                                       ui=self._ui, on_refused=self.push_now, show_console=self.show)
        self.store.add_listener(self._store_changed)
        self._start_tray()
        self.pusher.start()
        self.tags_pusher.start()
        self._start_workers()
        self._take_jobs()
        self.refresh()

    def _ui(self, fn: Callable[[], Any]) -> None:
        """Run fn on the Tk thread, from any thread. Other threads never touch Tk: the control server is up before
        the window exists (an ACTION right after an ensure_running start must not be lost) and Tk refuses calls
        from other threads until mainloop runs."""
        self._jobs.put(fn)

    def _take_jobs(self) -> None:
        """Tk thread: hand the queued work to Tk, one event each - a job that opens a modal dialog must not hold
        up the next ones, nor this loop (scheduled first for the same reason)."""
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
        except self.tk.TclError:                     # the window is gone
            pass

    @staticmethod
    def _job(fn: Callable[[], Any]) -> Callable[[], None]:
        def run() -> None:
            try:
                fn()
            except Exception as e:                   # one broken job never stops the others
                log(f"ui job: {type(e).__name__}: {e}")
        return run

    @property
    def pushers(self) -> tuple:
        return tuple(p for p in (getattr(self, "pusher", None), getattr(self, "tags_pusher", None)) if p is not None)

    def push_now(self) -> None:
        """Re-send the cards and tags at once (an inline edit was refused: the host shows the old value)."""
        for p in self.pushers:
            p.force()

    def _start_workers(self) -> None:
        """The 2 s mtime watch of system_profiles.json and the start-up work (link pins to the nodes' service
        names, re-check tails of deleted profiles) - in background threads, never on the Tk thread."""
        def watch():
            first = True
            while not self._quitting:
                try:
                    if self.store.poll() and not first:
                        log("🧩 system_profiles.json changed outside - reloaded")
                        self._store_changed()
                except Exception as e:
                    log(f"watch: {e}")
                first = False
                time.sleep(WATCH_S)

        def start_up():
            for _ in range(LINK_TRIES):              # the mod may start before the host
                try:
                    nodes = self.host.node_list()
                    if nodes is not None:
                        self.store.link_node_sids(nodes)
                        break
                except Exception as e:
                    log(f"link sids: {e}")
                    break
                if self._quitting:
                    return
                time.sleep(WATCH_S)
            data, err = self.store.read()
            if not err and data.get("retired"):
                time.sleep(4)                        # numbers locked by tails of deleted profiles (SPEC 23)
                self.store.tails_recheck_all()
        threading.Thread(target=watch, daemon=True, name="console-watch").start()
        threading.Thread(target=start_up, daemon=True, name="console-start-up").start()

    def _store_changed(self) -> None:
        """The store changed (by the mod or outside): push and redraw soon (any thread)."""
        self.refresh_once()
        self._ui(self.dialogs.refresh_tails)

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
        # ⚙: what used to be in the main window's Options (shortcuts on the Desktop, tails of deleted profiles)
        self.btn_gear = self._button(line1, texts.t("settings_menu"), C["subtext"], self.show_settings_menu, font=10, pad=7)
        self.btn_gear.pack(side=tk.RIGHT, padx=px((4, 10)), pady=px((8, 2)))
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
        self.btn_main = self._button(line2, f"⌂ {HOST_NAME}", C["blue"], self.go_main, font=9, pad=8)
        self.btn_main.pack(side=tk.RIGHT, padx=px((4, 10)), pady=px((2, 6)))
        # "☑" Выделить (as in the main window, compact - icon only, 04.11.2026): violet outline;
        # on - checkboxes and the bulk actions bar
        self.btn_select = self._button(line2, self._select_label(), C["purple"], self.toggle_selecting, font=9, pad=8)
        self.btn_select.configure(highlightthickness=px(1), highlightbackground=C["purple"], highlightcolor=C["purple"])
        self.btn_select.pack(side=tk.RIGHT, padx=px(4), pady=px((2, 6)))
        self.select_tip = Tooltip(self.btn_select, lambda: "Выделить профили (массовые действия)")
        # WSL-Restart: grey on purpose - a rare, heavy action (closes every WSL window and session)
        self.btn_wsl = self._button(line2, self._wsl_label(), C["muted"], self.restart_wsl, font=9, pad=8)
        self.btn_wsl.pack(side=tk.RIGHT, padx=px(4), pady=px((2, 6)))
        self.wsl_tip = Tooltip(self.btn_wsl, lambda: "Перезапустить WSL (wsl --shutdown): чинит зависший WSLg, "
                                                     "когда GUI-профили не открываются. Закроет все WSL-окна и WSL-CLI")
        self.wsl_busy = False
        self._fit_head_buttons()
        self.sel_bar = tk.Frame(self.root, bg=C["surface"])
        self._button(self.sel_bar, "☑ Все", C["subtext"], self.select_all, font=9, pad=6).pack(
            side=tk.LEFT, padx=px((8, 2)), pady=px(4))
        self._button(self.sel_bar, "☐ Снять", C["subtext"], self.clear_selection, font=9, pad=6).pack(
            side=tk.LEFT, padx=px(2), pady=px(4))
        self.btn_bulk_update = self._button(self.sel_bar, "⬆ GUI_WSL", C["purple"],
                                            lambda: self.update_wsl_gui(self.selected_ids()), font=9, pad=6)
        self.btn_bulk_update.configure(highlightthickness=px(1), highlightbackground=C["purple"])
        self.btn_bulk_update.pack(side=tk.RIGHT, padx=px((2, 8)), pady=px(4))
        from tooltip import Tooltip as _Tip
        self.bulk_tip = _Tip(self.btn_bulk_update, lambda: "Обновить GUI_WSL версию (Claude Desktop в WSL) у отмеченных профилей")
        # 🗑 shown only when more than one profile is checked (_sync_sel): delete them with all their sets
        self.btn_bulk_delete = self._button(self.sel_bar, "🗑", C["red"],
                                            lambda: self.delete_profiles(self.selected_ids()), font=9, pad=6)
        self.btn_bulk_delete.configure(highlightthickness=px(1), highlightbackground=C["red"])
        self.bulk_delete_tip = _Tip(self.btn_bulk_delete,
                                    lambda: "Удалить отмеченные профили со всеми наборами CLI / GUI / WSL-CLI (окно с промптом)")
        self.lbl_sel = tk.Label(self.sel_bar, text="", bg=C["surface"], fg=C["subtext"], font=("Segoe UI", 9, "bold"))
        self.lbl_sel.pack(side=tk.LEFT, padx=px(4))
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

    # ⚙ menu
    def show_settings_menu(self, popup: bool = True):
        tk = self.tk
        menu = tk.Menu(self.root, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                       selectcolor="#ff7700")
        self.desktop_var = tk.BooleanVar(master=self.root, value=bool(
            settings_manager.get_setting(system_profiles.DESKTOP_SHORTCUTS_KEY, True)))
        menu.add_checkbutton(label=texts.t("opt_vendor_desktop_shortcuts"), variable=self.desktop_var,
                             command=self.toggle_desktop_shortcuts)
        menu.add_separator()
        menu.add_command(label=texts.t("settings_tails"), command=self.dialogs.open_tails)
        self._settings_menu = menu
        if popup:
            x = self.btn_gear.winfo_rootx()
            y = self.btn_gear.winfo_rooty() + self.btn_gear.winfo_height()
            try:
                menu.tk_popup(x, y)
            finally:
                menu.grab_release()
        return menu

    def toggle_desktop_shortcuts(self) -> None:
        """Vendor C set installers also create {L}_CLI / {L}_GUI / {L}_WSL_CLI on the Desktop (settings.json)."""
        on = bool(self.desktop_var.get())
        settings_manager.set_setting(system_profiles.DESKTOP_SHORTCUTS_KEY, on)
        log(f"🖼 Vendor C shortcuts on the Desktop: {'on' if on else 'off'}")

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
        self.push_now()                               # the cards' order follows ⇅
        self._tell_gui(notify)

    def _tell_gui(self, notify=None) -> None:
        """REFRESH: the GUI redraws its Overview (order, ⇅) now, not at its next refresh."""
        notify = notify or self.host.refresh
        threading.Thread(target=lambda: _quiet(notify), daemon=True).start()

    def _mark_size(self) -> None:
        for key, b in self.size_btns.items():
            b.configure(fg=C["text"] if key == self.size else C["muted"],
                        bg=C["hover"] if key == self.size else C["control"])

    def _select_label(self) -> str:
        return "☑"                                    # compact in every size; the text is in the tooltip

    def _wsl_label(self) -> str:
        return WSL_RESTART_SHORT if self.size == "mini" else WSL_RESTART_TEXT   # S: the full text does not fit

    def _fit_head_buttons(self) -> None:
        """S (330 px): narrower paddings of ☑ and WSL ⟳, so the second header line fits the window."""
        pad = px(4 if self.size == "mini" else 8)
        for b in (self.btn_select, self.btn_wsl):
            b.configure(padx=pad)
            b.pack_configure(padx=px(2 if self.size == "mini" else 4))

    def restart_wsl(self, ask=None, restart=None) -> None:
        """WSL-Restart: confirm, then wsl --shutdown + wake-up in the background; the button shows progress."""
        if self.wsl_busy:
            return
        if ask is None:
            from tkinter import messagebox
            ask = lambda: messagebox.askyesno(
                "Пульт профилей", "Перезапустить WSL?\n\nЗакроются все WSL-окна (GUI-профили) и сессии WSL-CLI.",
                parent=self.root)
        if not ask():
            return
        restart = restart or (lambda: restart_wsl_any(self.host))
        self.wsl_busy = True
        self.btn_wsl.configure(text=self._wsl_label() + "…", cursor="watch")

        def done(ok: bool, msg: str) -> None:
            self.wsl_busy = False
            self.btn_wsl.configure(text=self._wsl_label(), cursor="hand2")
            self.lbl_status.configure(text=msg)
            if not ok:
                from tkinter import messagebox
                messagebox.showwarning("Пульт профилей", msg, parent=self.root)

        def work():
            try:
                ok, msg = restart()
            except Exception as e:                    # never leave the button stuck in "busy"
                ok, msg = False, f"WSL не перезапущен: {e}"
            try:
                self.root.after(0, lambda: done(ok, msg))
            except RuntimeError:                      # the window is already closed
                pass
        threading.Thread(target=work, daemon=True, name="console-wsl-restart").start()

    def set_size(self, key: str) -> None:
        if key not in SIZES or key == self.size:
            return
        self.size = key
        self.btn_select.configure(text=self._select_label())
        if not self.wsl_busy:
            self.btn_wsl.configure(text=self._wsl_label())
        self._fit_head_buttons()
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
        threading.Thread(target=self._fetch, daemon=True, name="console-refresh").start()
        try:
            hidden = self.root.state() == "withdrawn"
        except Exception:
            hidden = False
        self.root.after(REFRESH_HIDDEN_MS if hidden else REFRESH_MS, self.refresh)

    def _fetch(self) -> None:
        """Background thread: read the store, feed both pushers, ask NODE_LIST; the window follows on the Tk thread."""
        rows, live, err = fetch_and_feed(self.pushers, nodes=self.host.node_list)
        self._ui(lambda: self._apply(rows, live, err))

    def _apply(self, rows, live, err) -> None:
        default = ordering.is_default(settings_manager.get_setting)   # the GUI may have switched ⇅
        if default != self.sort_default:
            self.sort_default = default
            self._mark_sort()
        order = button_order()                                        # a restore may have brought another
        if order != self.btn_order:
            self.btn_order = order
            self._sig = None
        rows = sorted_rows(rows, self.sort_default)
        changed = rows != self.rows
        self.rows, self.live, self.error = rows, live, err
        if changed and self._tray is not None:
            try:
                self._tray.update_menu()               # the "Профили" submenu follows the cards
            except Exception:
                pass
        self.lbl_link.configure(fg=C["green"] if live else C["muted"])
        self.lbl_status.configure(text=(f"{HOST_NAME}: {'подключено' if live else 'не запущен - состояние узлов неизвестно'}"
                                        + (f" · {err}" if err else "")))
        self.render()

    # cards
    def render(self) -> None:
        if self._drag is not None or self._editing is not None or self._btn_drag is not None:
            return                                     # a redraw would drop the dragged card / button / editor
        self.rows = sorted_rows(self.rows, self.sort_default)
        sig = (self.size, self.sort_default, tuple(self.btn_order), json.dumps(self.rows, sort_keys=True),
               self.selecting, tuple(sorted(self.selected)))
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
        if self.selecting:
            on = row["id"] in self.selected
            box = self._button(top, "☑" if on else "☐", C["purple"] if on else C["subtext"],
                               lambda r=row: self.toggle_selected(r["id"]), font=f + 1, pad=3)
            box.rest_bg = C["card"]
            box.configure(bg=C["card"])
            box.pack(side=tk.LEFT, padx=px((0, 4)))
            card.check_btn = box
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
            self._agy_button(top, row, spec)
            self._bind_drag_tree(card)
            return
        if row["email"]:
            tk.Label(top, text=row["email"], bg=C["card"], fg=C["peach"], font=("Segoe UI", f - 2)).pack(side=tk.LEFT, padx=px((8, 0)))
        node = f":{row['port']}" if row["port"] is not None else "не закреплён"
        if spec["lines"] >= 3 and row["node"]:
            node = f"SystemProxy: {row['node']} {node}"
            tk.Label(card, text=node, bg=C["card"], fg=C["subtext"], font=("Consolas", f - 2), anchor="w").pack(fill=tk.X, padx=px(10))
            node = ""
        geo = " · ".join(x for x in (node, row["country"], row["ip"], ip_date(row.get("ip_at"))) if x)
        if geo:
            line = tk.Frame(card, bg=C["card"])
            line.pack(fill=tk.X, padx=px(10))
            if row["ip"]:
                tk.Label(line, text="🌐", bg=C["card"], fg=C["green"] if row.get("ip_confirmed") else C["muted"],
                         font=("Segoe UI", f - 2, "bold")).pack(side=tk.LEFT)
            tk.Label(line, text=geo, bg=C["card"], fg=C["yellow"] if row["ip"] else C["muted"],
                     font=("Segoe UI", f - 2, "bold"), anchor="w").pack(side=tk.LEFT)
        if row.get("on_bridge"):
            b = row.get("bridge") or {}
            line = tk.Frame(card, bg=C["card"])
            line.pack(fill=tk.X, padx=px(10))
            icon = tk.Label(line, text="🌉", bg=C["card"], fg=C["green"] if b.get("confirmed") else C["muted"],
                            font=("Segoe UI", f - 2, "bold"))
            icon.pack(side=tk.LEFT)
            card.bridge_icon = icon
            tk.Label(line, text=bridge_line(row) or "On-Bridge", bg=C["card"], fg=C["subtext"],
                     font=("Segoe UI", f - 2), anchor="w").pack(side=tk.LEFT)
        bar = tk.Frame(card, bg=C["card"])
        bar.pack(fill=tk.X, padx=px(8), pady=px((4, 8)))
        self._buttons(bar, row, spec, side=tk.LEFT)
        self._agy_button(bar, row, spec)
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
        err = setter(pid, name) if setter else set_name(pid, name, self.store)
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
        menu = tk.Menu(self.root, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                       selectcolor="#ff7700")   # bright orange marks, as in the main GUI (03.11.2026)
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

    # "☑ Выделить": several profiles at once (bulk "⬆ Обновить GUI_WSL")
    def toggle_selecting(self) -> None:
        self.selecting = not self.selecting
        self.selected = set()
        self.btn_select.rest_bg = C["hover"] if self.selecting else C["control"]
        self.btn_select.configure(bg=self.btn_select.rest_bg)
        if self.selecting:
            self.sel_bar.pack(fill=self.tk.X, after=self.head_lines[0].master)
        else:
            self.sel_bar.pack_forget()
        self._sync_sel()

    def toggle_selected(self, pid: int) -> None:
        self.selected ^= {int(pid)}
        self._sync_sel()

    def select_all(self) -> None:
        self.selected = {r["id"] for r in self.rows}
        self._sync_sel()

    def clear_selection(self) -> None:
        self.selected = set()
        self._sync_sel()

    def selected_ids(self) -> list:
        """Checked profile ids in the order shown."""
        return [r["id"] for r in self.rows if r["id"] in self.selected]

    def _sync_sel(self) -> None:
        self.selected &= {r["id"] for r in self.rows}
        with_gui = sum(1 for r in self.rows if r["id"] in self.selected and r["installed"]["gui"])
        self.lbl_sel.configure(text=f"✓ {len(self.selected)}" + (f" · GUI {with_gui}" if self.selected else ""))
        self.btn_bulk_update.configure(fg=C["purple"] if with_gui else C["muted"])
        if len(self.selected) > 1:
            if not self.btn_bulk_delete.winfo_manager():    # left of ⬆ GUI_WSL
                self.btn_bulk_delete.pack(side=self.tk.RIGHT, padx=px(2), pady=px(4), after=self.btn_bulk_update)
        else:
            self.btn_bulk_delete.pack_forget()
        self._sig = None
        self.render()

    def show_card_menu(self, pid: int, x: int, y: int, popup: bool = True):
        """Right click on a card: ⬆ Обновить GUI_WSL версию (and the "…" lines)."""
        row = next((r for r in self.rows if r["id"] == pid), None)
        if row is None:
            return None
        tk = self.tk
        menu = tk.Menu(self.root, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                       activeforeground=C["purple"])
        menu.add_command(label=f"🧩 {{{row['logical']}}} · {row['name']}", state="disabled")
        menu.add_separator()
        menu.add_command(label="⬆ Обновить GUI_WSL версию", command=lambda: self.update_wsl_gui([pid]),
                         state="normal" if row["installed"]["gui"] else "disabled")
        if self.selecting and len(self.selected) > 1:
            menu.add_command(label=f"⬆ Обновить GUI_WSL у выбранных ({len(self.selected)})",
                             command=lambda: self.update_wsl_gui(self.selected_ids()))
        menu.add_command(label="➖ Убрать agy" if row.get("agy") else "➕ Добавить agy",
                         command=lambda: self.toggle_agy(pid))
        menu.add_separator()
        menu.add_command(label="☑ Выделить" if not self.selecting else "☐ Выйти из выделения",
                         command=self.toggle_selecting)
        menu.add_separator()
        menu.add_command(label="🗑 Удалить профиль…", foreground=C["red"], activeforeground=C["red"],
                         command=lambda: self.delete_profiles([pid]))
        if self.selecting and len(self.selected) > 1:
            menu.add_command(label=f"🗑 Удалить выбранные ({len(self.selected)})…", foreground=C["red"],
                             activeforeground=C["red"], command=lambda: self.delete_profiles(self.selected_ids()))
        self._card_menu = menu
        if not popup:                                 # tests: the menu without the modal popup
            return menu
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()
        return menu

    def delete_profiles(self, pids: list, show: bool = True):
        """🗑 Удалить профиль: the same window with the prompt as in the GUI (profile_delete.py, SPEC 7.10)."""
        colors = {"bg": C["bg"], "surface": C["surface"], "text": C["text"], "subtext": C["subtext"],
                  "muted": C["muted"], "red": C["red"], "peach": C["peach"], "blue": C["blue"], "control": C["control"]}
        self._delete_win = profile_delete.open_window(self.root, pids, colors, show=show, log=log)
        return self._delete_win

    def update_wsl_gui(self, pids: list) -> None:
        if not pids:
            from tkinter import messagebox
            messagebox.showinfo(wsl_gui_update.TITLE, "Отметьте галочками профили с установленным WSL GUI.",
                                parent=self.root)
            return
        self._update_win = wsl_gui_update.run_with_window(self.root, pids, C,
                                                          on_done=lambda res: self.refresh_once())

    # drag and drop of the cards (SPEC 22): press on a card (not a button), 6 px, the card follows the pointer,
    # a line shows where it lands; the drop saves the order (SP_SET_ORDER) and turns ⇅ off
    DRAG_THRESHOLD = 6

    def _bind_drag_tree(self, card) -> None:
        def bind(w):
            w.bind("<Button-3>", lambda e, c=card: self.show_card_menu(c.pid, e.x_root, e.y_root), add="+")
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
        err = saver(ids) if saver else set_order(ids, self.store)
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
        shown = components(self.btn_order)
        items = shown if side == self.tk.LEFT else tuple(reversed(shown))
        for kind, text, short, accent in items:
            ok = row["installed"][kind]
            label = text if spec["texts"] else short
            b = self._button(parent, label, accent, lambda k=kind, r=row: self.run(r, k), font=spec["btn_font"],
                             pad=spec["btn_pad"], enabled=ok)
            b.pack(side=side, padx=px(2))
            if kind in REORDERABLE:
                self._bind_button_drag(b, kind, row if ok else None)

    # drag and drop of WSL-CLI / CLI / GUI inside a card: a click still starts the shortcut; moving the
    # pointer 6 px drags the button, a line shows where it lands, the drop changes the order for all cards
    def _bind_button_drag(self, b, kind: str, row: Optional[dict]) -> None:
        b.kind = kind
        b.unbind("<Button-1>")
        b.bind("<ButtonPress-1>", lambda e: self._btn_press(e, b, row))
        b.bind("<B1-Motion>", self._btn_motion)
        b.bind("<ButtonRelease-1>", self._btn_release)

    def _btn_press(self, e, b, row) -> None:
        self._btn_drag = {"btn": b, "row": row, "x0": e.x_root, "active": False, "index": None, "line": None}

    def _btn_siblings(self, b) -> list:
        return sorted((w for w in b.master.pack_slaves() if getattr(w, "kind", None) in REORDERABLE and w is not b),
                      key=lambda w: w.winfo_rootx())

    def _btn_motion(self, e) -> None:
        d = self._btn_drag
        if d is None:
            return
        b = d["btn"]
        if not d["active"]:
            if abs(e.x_root - d["x0"]) < px(self.DRAG_THRESHOLD):
                return
            d["active"] = True
            b.configure(bg=C["hover"])
            self.root.configure(cursor="sb_h_double_arrow")
        others = self._btn_siblings(b)
        i = sum(1 for w in others if w.winfo_rootx() + w.winfo_width() / 2 < e.x_root)
        d["index"] = i
        parent = b.master
        if i < len(others):
            lx = others[i].winfo_rootx() - parent.winfo_rootx() - px(3)
        elif others:
            last = others[-1]
            lx = last.winfo_rootx() - parent.winfo_rootx() + last.winfo_width() + px(1)
        else:
            lx = 0
        if d["line"] is None:
            d["line"] = self.tk.Frame(parent, bg=C["blue"], width=px(3))
        d["line"].place(in_=parent, x=max(0, lx), y=b.winfo_y(), width=px(3), height=b.winfo_height())
        d["line"].lift()

    def _btn_release(self, _e=None, saver=None) -> None:
        d, self._btn_drag = self._btn_drag, None
        if d is None:
            return
        if not d["active"]:                            # a plain click: the button's own action
            if d["row"] is not None:
                self.run(d["row"], d["btn"].kind)
            return
        self.root.configure(cursor="")
        if d["line"] is not None:
            d["line"].destroy()
        others = [w.kind for w in self._btn_siblings(d["btn"])]
        self.set_button_order(moved(others, d["btn"].kind, d["index"] if d["index"] is not None else len(others)),
                              saver)

    def set_button_order(self, order: list, saver=None) -> None:
        """New order of WSL-CLI / CLI / GUI for every card (settings.json -> backups / restore)."""
        order = normalize_order(order)
        if order != self.btn_order:
            self.btn_order = order
            (saver or settings_manager.set_setting)(BUTTONS_ORDER_KEY, list(order))
            if self._tray is not None:
                try:
                    self._tray.update_menu()
                except Exception:
                    pass
        self._sig = None
        self.render()

    def _agy_button(self, parent, row, spec) -> None:
        """"agy" (Antigravity CLI of the profile in a console, SPEC 18.3) on the right of the bar - only on the
        cards it was added to (right click -> Добавить agy); needs a pinned node."""
        if not row.get("agy"):
            return
        b = self._button(parent, "agy", C["yellow"], lambda r=row: self.run(r, "agy"), font=spec["btn_font"],
                         pad=spec["btn_pad"], enabled=row.get("port") is not None)
        b.agy = True
        b.pack(side=self.tk.RIGHT, padx=px(2))

    def toggle_agy(self, pid: int, setter=None) -> str:
        row = next((r for r in self.rows if r["id"] == pid), None)
        on = not (row or {}).get("agy")
        try:
            (setter or self.store.set_agy)(pid, on)
        except Exception as e:
            self.lbl_status.configure(text=f"agy не сохранён: {e}")
            return str(e)
        if row is not None:                          # shown at once; the next refresh confirms it
            row["agy"] = on
        self._sig = None
        self.render()
        return ""

    def refresh_once(self) -> None:
        threading.Thread(target=self._fetch, daemon=True, name="console-refresh-once").start()

    def run(self, row: dict, kind: str) -> None:
        if kind == "agy":
            try:
                open_agy(row["id"])
            except OSError as e:
                from tkinter import messagebox
                messagebox.showwarning("Пульт профилей", f"agy: {e}", parent=self.root)
            return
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

    def show_default(self) -> None:
        """SHOW / tray "Показать пульт" (15.11.2026, SPEC main 15): with settings.json "webui_default" (no key = on)
        the Пульт профилей in its OWN web window (app_window --app profiles, "/profiles"; not the main shell),
        else - or when it cannot start - the Tk window.
        The Tk window itself: SHOW_TK / tray "Старый вид (Tk)" / the web "Открыть окно мода (Tk)"."""
        try:
            from host_web import launch as web_launch
            if web_launch.wants_web():
                ok, _msg = web_launch.open_profiles_webui(None)
                if ok:
                    return
        except Exception:                                # noqa: BLE001 - never lose the window over the web view
            pass
        self.show()

    def show(self) -> None:
        hidden = self.root.state() == "withdrawn"
        self.root.deiconify()
        self.root.state("normal")
        if hidden:
            self.refresh_once()                  # hidden, the 3 s refresh ran once a minute: fresh rows now
        if self._big_icons:
            self.root.update_idletasks()
            set_window_icons(self.root, self._big_icons)
            self._big_icons = None
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(150, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()
        self._sig = None
        self.render()

    def _begin_quit(self) -> None:
        """_quitting first (PING -> QUITTING), then the control port closed at once (open_mod / ensure_running
        start a new copy instead of trusting "OK" from this dying one, 17.11.2026). Idempotent."""
        self._quitting = True
        try:
            self._srv.close()
        except (AttributeError, OSError):
            pass

    def quit(self) -> None:
        self._begin_quit()
        for p in self.pushers:
            p.stop()
        try:
            if self._tray is not None:
                self._tray.stop()
        finally:
            self.root.after(0, self.root.destroy)

    def _start_server(self) -> None:
        """Control port: one connection = one thread, so a long IPC line never holds up PING."""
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
                                 name="console-control").start()
        threading.Thread(target=serve, daemon=True, name="console-ipc").start()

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
                except Exception as e:                   # a bad line never kills the server
                    log(f"control: {type(e).__name__}: {e}")
                    reply = "UNKNOWN"
                conn.settimeout(CONTROL_SEND_S)
                conn.sendall(f"{reply}\n".encode("utf-8"))
            except OSError:
                pass

    def control_reply(self, line: str) -> str:
        """One line of the control port -> the answer (MODS_CONTRACT.md: PING SHOW VERSION QUIT; stage 3: REFRESH,
        ACTION <json>; stage 4: IPC <line>, EVENT <name> <json>). On the connection's own thread: Tk work goes
        through _ui, only IPC runs here (it may take seconds: a WSL check, NODE_LIST of a busy host)."""
        verb, _, rest = line.strip().partition(" ")
        verb = verb.upper()
        if verb == "VERSION":                            # code stamp this console runs (stale check)
            return CODE_STAMP
        if verb == "PING":                               # a copy that is closing is not alive (17.11.2026)
            return "QUITTING" if self._quitting else "OK"
        if verb == "SHOW":                               # the default view: the web section or the Tk window
            self._ui(self.show_default)
            return "OK"
        if verb == "SHOW_TK":                            # always the Tk window (the old view)
            self._ui(self.show)
            return "OK"
        if verb == "QUIT":
            self._begin_quit()                           # the port is free now, before the Tk thread takes the job
            self._ui(self.quit)
            return "OK"
        if verb == "REFRESH":                            # the host changed data we show: fetch + push now
            self.refresh_once()                          # fetch in its own thread, it feeds the pushers
            return "OK"
        if verb == "ACTION":                             # a card / node action of kind "mod"
            try:
                action = json.loads(rest)
            except ValueError:
                action = None
            if isinstance(action, dict):
                self._ui(lambda: self.dialogs.dispatch(action))
            else:
                log(f"ACTION: bad JSON {rest[:200]!r}")
            return "OK"
        if verb == "IPC":                                # a script's line relayed by the host
            return self.store.handle_ipc(rest)
        if verb == "WEB":                                # the main window's web section (web_api.py)
            import web_api
            return web_api.handle(self, rest)
        if verb == "EVENT":
            name, _, body = rest.strip().partition(" ")
            try:
                data = json.loads(body) if body.strip() else {}
            except ValueError:
                data = {}
            self.on_event(name, data if isinstance(data, dict) else {})
            return "OK"
        return "UNKNOWN"

    def on_event(self, name: str, data: dict) -> None:
        """Host -> mod events (any thread). Unknown names are ignored."""
        if name == "backup_restored":                    # system_profiles.json was replaced under us
            self.refresh_once()
            self._status(texts.t("backup_restored"))
        elif name == "services_restarted":
            which = ", ".join(str(w) for w in data.get("which") or [])
            self.refresh_once()
            self._status(texts.t("services_restarted", which=which))

    def _status(self, text: str) -> None:
        self._ui(lambda: self.lbl_status.configure(text=text))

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
                                        enabled=row["installed"][kind]) for kind, text, _, _ in components(self.btn_order)]
                items.append(pystray.MenuItem(f"{{{row['logical']}}} {row['name']}", pystray.Menu(*sub)))
            return items

        menu = pystray.Menu(
            pystray.MenuItem("Показать пульт", later(self.show_default), default=True),
            pystray.MenuItem("🖥 Старый вид (Tk)", later(self.show)),
            pystray.MenuItem(f"⌂ Открыть {HOST_NAME}", later(self.go_main)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Профили", pystray.Menu(lambda: profile_menus())),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Закрыть пульт", later(self.quit)),
        )
        self._tray = pystray.Icon(f"{HOST_NAME}-profiles", icon=image, title=f"Пульт профилей ({HOST_NAME})", menu=menu)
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


def main(argv: Optional[list] = None) -> int:
    background = "--background" in (sys.argv[1:] if argv is None else argv)
    # already running: bring it up; a service start (--background) leaves it as it is
    if send_console("PING" if background else "SHOW") == "OK":
        return 0
    # The console starts CLI / GUI / WSL-CLI: no Claude Code session markers in their environment,
    # even when the console itself was started from a Claude terminal (vless2socks/session_env.py)
    from vless2socks.session_env import scrub_session_env
    scrub_session_env()
    try:
        app = ProfilesConsole(background=background)
    except OSError:                                  # port taken by a console starting right now
        if not background:
            send_console("SHOW")
        return 0
    # the instance lock (mod_host.InstanceLock, 17.11.2026): written once the control port is ours, removed at exit.
    # No traffic here - nothing to wait for; the lock keeps "which copy is this mod" for --mod-restart (adopt_running)
    try:
        import atexit
        import mod_host
        lock = mod_host.InstanceLock(MOD_ID, log=log)
        lock.take()
        atexit.register(lock.release)
    except Exception as e:
        log(f"instance lock: {type(e).__name__}: {e}")
    app.root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
