#!/usr/bin/env python3
"""Headless daemon of mod "profiles" (SYSTEM_PROFILE_SPEC.md 20, MODS_CONTRACT.md).

Pure Python with zero tkinter / UI dependencies. The UI is the web window (host_web.launch.open_profiles_webui)
talking to this daemon over the control port via ``WEB <json>`` (web_api.py).

Data: the mod owns system_profiles.json (store.py: load -> change -> save; a 2 s mtime watch picks up outside
writes); node state comes from the host's NODE_LIST (host_api.py, IPC 10199). Single instance: a second start
sends SHOW to the daemon's own port 10198 (a second ``--background`` start checks PING and exits).

Control port 10198, one connection = one thread (long work never blocks PING): PING VERSION QUIT REFRESH
SHOW SHOW_TK ACTION <json> IPC <line> WEB <json> EVENT <name> <json>.
Pushes to the host: MOD_CARDS (cards.py) and MOD_NODE_TAGS (node_tags.py; never on a store error).

    pythonw mods/profiles/main.py [--background]   (or: vless2socks.exe --mod profiles [--background])
"""

from __future__ import annotations

import atexit
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

# HERE = the app root (APP_DIR: .venv, gui.py and the host modules below), not the mod folder;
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
import host_api  # noqa: E402
import store as store_mod  # noqa: E402
import texts  # noqa: E402
from vless2socks.ipc_server import (  # noqa: E402
    DEFAULT_IPC_PORT,
    env_port,
    mod_port_var,
    request_show_running_instance,
    send_ipc_request,
)
from vless2socks.session_env import scrub_session_env  # noqa: E402

HOST = host_api.HostAPI()                       # the host's IPC (10199 Full / 10299 Lite; tests pass fakes)
HOST_NAME = host_api.HOST_NAME                  # "vless2socks" or "vless2socksLite"
WATCH_S = 2.0                                   # mtime poll of system_profiles.json (outside writes)

MOD_ID = "profiles"
CONSOLE_PORT = env_port(mod_port_var("profiles"), DEFAULT_IPC_PORT - 1)   # 10198 Full / 10298 Lite
CONTROL_MAX = 4 * 1024 * 1024                   # longest control line read (ACTION / WEB / IPC backup <json>)
CONTROL_READ_S = 2.0                            # a client has this long to send its line
CONTROL_SEND_S = 35.0                           # a relayed IPC reply may be big; the host waits up to 30 s
LINK_TRIES = 30                                 # start-up: wait for the host this many times (WATCH_S apart)
REFRESH_MS = 3000
REFRESH_S = REFRESH_MS / 1000.0

C = {"bg": "#1e1e2e", "surface": "#181825", "card": "#252538", "control": "#313244", "hover": "#45475a",
     "text": "#cdd6f4", "subtext": "#a6adc8", "muted": "#6c7086", "red": "#f38ba8", "green": "#a6e3a1",
     "yellow": "#f9e2af", "blue": "#89b4fa", "peach": "#fab387", "teal": "#94e2d5", "purple": "#cba6f7"}

# component -> (button text, short text, accent)
COMPONENTS = (("wslcli", "WSL-CLI", "WSL", C["teal"]), ("cli", "CLI", "CLI", C["blue"]),
              ("gui", "GUI", "GUI", C["purple"]), ("chrome", "◎ Chrome", "◎", C["peach"]))

# WSL-CLI / CLI / GUI can be dragged into any order (one order for every card); Chrome stays after them.
# settings.json, so the order travels in .hbak backups and comes back on restore.
BUTTONS_ORDER_KEY = "profiles_console_buttons"
REORDERABLE = ("wslcli", "cli", "gui")

# Actions requiring interactive prompts/menus -> delegate to the web profiles UI.
_INTERACTIVE_ACTIONS = frozenset({
    "logical", "rename", "service_names", "repin", "context_menu",
    "bulk_update_wsl_gui", "bulk_delete", "node_menu", "unpin",
})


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


def bridge_part(node: Optional[dict]) -> Optional[dict]:
    """The bridge part of an On-Bridge node (the host's _ipc_ip_fields 'bridge' dict), None otherwise."""
    if not node:
        return None
    for key in ("bridge_view", "bridge_info", "bridge"):
        v = node.get(key)
        if isinstance(v, dict):
            return v
    return None


def keys_of(args: list) -> list:
    """Host-appended keys of a section action: [[k1, k2]] or [k1, k2] -> [int, ...]."""
    if len(args) == 1 and isinstance(args[0], (list, tuple)):
        args = list(args[0])
    return [int(k) for k in args]


# ── data ──
def _default_nodes() -> Optional[list]:
    return HOST.node_list()


def fetch_rows(nodes: Callable[[], Optional[list]] = None, load: Callable[[], dict] = None) -> tuple[list, bool, str]:
    """(rows, live, error): rows for the cards from system_profiles.json (the mod owns it) and the host's
    NODE_LIST; live - the host answered (node state known)."""
    return fetch_and_feed(None, nodes=nodes, load=load)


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
        "agy": system_profiles.agy_enabled(p),          # Добавить / Убрать agy (SPEC 18.3)
    }


def check_ip(pid: int, with_bridge: bool = False, host=None, load=None) -> str:
    """"Check IP" / "Check IP + Bridge" of the profile's pinned node, done by the host (NODE_CHECK_IP).
    Returns '' or the error."""
    try:
        port = system_profiles.get((load or system_profiles.load)(), int(pid)).get("pinned_port")
    except Exception as e:
        return str(e)
    if port is None:
        return "no pinned node"
    return host_api.error_of((host or HOST).node_check_ip(int(port), with_bridge))


def ip_date(ts) -> str:
    return time.strftime("%d.%m.%y %H:%M", time.localtime(ts)) if ts else ""


def bridge_line(row: dict) -> str:
    """Text after the bridge icon: the summary (bridge in use, last bridge IP, its date)."""
    b = row.get("bridge") or {}
    return b.get("summary") or ("IP моста не проверен" if b.get("via") else "")


def sorted_rows(rows: list, default: bool) -> list:
    """Cards in the order shown (SPEC 22): by {L} when ⇅ is on, else the drag order."""
    return sorted(rows, key=lambda r: ordering.sort_key(r.get("dnd_pos"), r["logical"], default, r["id"]))


# ── MOD_CARDS / MOD_NODE_TAGS pushers (MODS_CONTRACT.md Stage 3) ──
CARDS_HEARTBEAT = 15.0       # push at least this often (the host drops cards older than 45 s)
CARDS_TICK = 1.0             # pusher thread wake-up (heartbeat check); a feed / force wakes it at once besides
CARDS_RETRY = 5.0            # after a failed push (host not running / refused) try again this much later
LOG: list = []               # last lines of the daemon's own log (no log file of its own)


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
    """Background pusher of MOD_CARDS. feed() gets the store's profiles
    ({"ok", "profiles", "error"}: the GET_SYSTEM_PROFILES shape); step() builds the cards and sends them when they
    changed (rev + 1) or the last push is CARDS_HEARTBEAT old. send / clock / lang / build are injectable
    (tests never touch the real ports)."""

    NAME = "MOD_CARDS"

    def __init__(self, send: Callable[[str], bool] = None, clock: Callable[[], float] = time.monotonic,
                 lang: Callable[[], str] = None, build=None, heartbeat: float = CARDS_HEARTBEAT) -> None:
        import cards
        self.send = send or self._default_send()
        self.clock = clock
        self.lang = lang or cards.settings_language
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
    node state and build the rows. (rows, live, error)."""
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
    """The user's name of a profile (the service name Profile-N stays): straight into system_profiles.json.
    Returns '' or the error."""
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
    """What the "…" menu shows: service name, user's name, pinned node."""
    lines = [("Служебное название", row["sid"]), ("Имя", row["user_name"] or "- (показывается служебное)")]
    if row.get("port") is not None:
        lines.append(("Закреплённый узел", f"{row.get('node_sid') or 'без служебного названия'} :{row['port']}"))
    return lines


# ── launchers (CLI / GUI / WSL-CLI / Chrome / agy / WSL restart) ──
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
    """python.exe (with a console) for agy_launch.py: the app's .venv, else the one running the daemon."""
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
WSL_RESTART_SHORT = "WSL ⟳"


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
    """How the daemon is started (same rule as mod_host.launch_command: frozen exe -> --mod profiles)."""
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
    """Newest mtime of the mod's *.py files (same rule as mod_host.code_stamp): a daemon started from older
    code answers an older stamp to VERSION."""
    try:
        return str(int(max(f.stat().st_mtime for f in (mod_dir or MOD_DIR).rglob("*.py"))))
    except (OSError, ValueError):
        return "0"


CODE_STAMP = code_stamp()          # of the code this process loaded


def open_console(popen=subprocess.Popen, wait=None) -> str:
    """Ensure the profiles daemon is running with current code and open the web profiles UI."""
    wait = wait or time.sleep
    running = send_console("PING") == "OK"
    if running:
        if send_console("VERSION") == code_stamp():
            send_console("SHOW")
            return "shown"
        if send_console("QUIT") != "OK":
            send_console("SHOW")
            return "shown (old version)"
        for _ in range(30):                           # until its port is free
            wait(0.1)
            if send_console("PING", timeout=0.3) != "OK":
                break
        popen(console_command(), cwd=str(HERE), close_fds=True)
        return "restarted (newer code)"
    popen(console_command(), cwd=str(HERE), close_fds=True)
    return "started"


# ── headless daemon ──
class ProfilesConsole:
    """Headless daemon of mod "profiles": Store, MOD_CARDS / MOD_NODE_TAGS pushers, background workers,
    and the single-instance TCP control server (WEB / IPC / ACTION / EVENT / SHOW / REFRESH / PING / QUIT)."""

    def __init__(self, background: bool = False, host=None) -> None:
        self._quitting = False
        self._stop_event = threading.Event()
        self.background = background
        self.host = host or HOST
        self.store = store_mod.Store(self.host, log=log)
        self.pusher = CardsPusher()                  # MOD_CARDS to the host (own thread, started below)
        self.tags_pusher = TagsPusher()              # MOD_NODE_TAGS (never on a store error)
        self.rows: list = []
        self.live = False
        self.error = ""
        self.sort_default = ordering.is_default(settings_manager.get_setting)
        self.btn_order = button_order()
        self._start_server()                         # first: a taken port (second copy) fails fast
        self.store.add_listener(self._store_changed)
        self.pusher.start()
        self.tags_pusher.start()
        self._start_workers()
        self.refresh_once()

    @property
    def pushers(self) -> tuple:
        return tuple(p for p in (getattr(self, "pusher", None), getattr(self, "tags_pusher", None)) if p is not None)

    def push_now(self) -> None:
        """Re-send the cards and tags at once (an inline edit was refused: the host shows the old value)."""
        for p in self.pushers:
            p.force()

    def _start_workers(self) -> None:
        """2 s mtime watch of system_profiles.json, start-up tasks (link pins, re-check tails),
        and the periodic 3 s refresh loop."""
        def watch():
            first = True
            while not self._quitting and not self._stop_event.is_set():
                try:
                    if self.store.poll() and not first:
                        log("🧩 system_profiles.json changed outside - reloaded")
                        self._store_changed()
                except Exception as e:
                    log(f"watch: {e}")
                first = False
                if self._stop_event.wait(WATCH_S):
                    return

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
                if self._quitting or self._stop_event.wait(WATCH_S):
                    return
            data, err = self.store.read()
            if not err and data.get("retired"):
                if self._stop_event.wait(4.0):       # numbers locked by tails of deleted profiles (SPEC 23)
                    return
                self.store.tails_recheck_all()

        def refresh_loop():
            while not self._quitting and not self._stop_event.wait(REFRESH_S):
                if self._quitting:
                    return
                try:
                    self._fetch()
                except Exception as e:
                    log(f"refresh: {e}")

        threading.Thread(target=watch, daemon=True, name="console-watch").start()
        threading.Thread(target=start_up, daemon=True, name="console-start-up").start()
        threading.Thread(target=refresh_loop, daemon=True, name="console-refresh-loop").start()

    def _store_changed(self) -> None:
        """The store changed (by the mod or outside): fetch and push soon (any thread)."""
        self.refresh_once()

    def _fetch(self) -> None:
        """Read the store, feed both pushers, ask NODE_LIST and cache the latest rows."""
        rows, live, err = fetch_and_feed(self.pushers, nodes=self.host.node_list)
        self.sort_default = ordering.is_default(settings_manager.get_setting)
        self.btn_order = button_order()
        self.rows = sorted_rows(rows, self.sort_default)
        self.live = live
        self.error = err

    def refresh_once(self) -> None:
        threading.Thread(target=self._fetch, daemon=True, name="console-refresh-once").start()

    def show_default(self) -> None:
        """SHOW / SHOW_TK: open the Пульт профилей web window (host_web.launch.open_profiles_webui)."""
        try:
            from host_web import launch as web_launch
            ok, msg = web_launch.open_profiles_webui(None)
            if not ok and msg:
                log(f"show_default: {msg}")
        except Exception as e:
            log(f"show_default: {type(e).__name__}: {e}")

    show = show_default

    def _bg_store(self, work: Callable[[], Any], on_error: Optional[Callable[[], None]] = None) -> None:
        def run():
            try:
                work()
            except (system_profiles.SystemProfileError, OSError, ValueError) as e:
                log(f"⚠️ {e}")
                if on_error is not None:
                    on_error()
        threading.Thread(target=run, daemon=True, name="console-action-store").start()

    def _bg_open_component(self, pid: int, kind: str) -> None:
        def run():
            data, err = self.store.read()
            if err:
                log(f"🧩 Profile-{pid}: store unreadable ({err})")
                return
            try:
                p = system_profiles.get(data, pid)
                name = open_component({"id": int(p["id"]), "logical": int(p.get("logical") or p["id"])}, kind)
                log(f"🧩 Profile-{pid}: {name} started")
            except Exception as e:
                log(f"🧩 Profile-{pid}: {kind}: {e}")
        threading.Thread(target=run, daemon=True, name="console-action-component").start()

    def _bg_chrome(self, pid: int) -> None:
        def run():
            try:
                res = open_chrome(pid)
                log(f"🌐 Profile-{pid}: {res}")
            except Exception as e:
                log(f"🌐 Profile-{pid}: {e}")
                if "проверка IP" not in str(e):      # a failed IP check is toasted by verify_and_notify
                    chrome_launch.toast_failure(f"Chrome Profile-{pid}", str(e))
        threading.Thread(target=run, daemon=True, name="console-action-chrome").start()

    def dispatch_action(self, action: dict) -> bool:
        """Handle one ACTION <json> from the host: headless ops execute directly, interactive dialogs
        open the web profiles window instead of Tk dialogs."""
        aid = (action or {}).get("id")
        args = list((action or {}).get("args") or [])
        try:
            if aid == "create":
                self._bg_store(self.store.create)
            elif aid == "set_email":
                pid = int(args[0])
                text = str(args[1]) if len(args) > 1 else ""
                self._bg_store(lambda: self.store.set_email_manual(pid, text), on_error=self.push_now)
            elif aid == "set_manual_ip":
                pid = int(args[0])
                text = str(args[1]) if len(args) > 1 else ""
                self._bg_store(lambda: self.store.set_manual_ip(pid, text), on_error=self.push_now)
            elif aid == "open_component":
                self._bg_open_component(int(args[0]), str(args[1]))
            elif aid == "chrome":
                self._bg_chrome(int(args[0]))
            elif aid == "reorder":
                ids = keys_of(args)
                self._bg_store(lambda: self.store.set_positions(ids))
            elif aid in _INTERACTIVE_ACTIONS:
                threading.Thread(target=self.show_default, daemon=True, name="console-action-web").start()
            else:
                log(f"ACTION: unknown id {aid!r}")
                return False
        except (IndexError, TypeError, ValueError) as e:
            log(f"ACTION {aid}: bad args {args!r} ({e})")
            return False
        return True

    def _begin_quit(self) -> None:
        """_quitting first (PING -> QUITTING), then close the control port at once so a new copy can bind
        it immediately. Idempotent."""
        self._quitting = True
        try:
            self._srv.close()
        except (AttributeError, OSError):
            pass

    def quit(self) -> None:
        self._begin_quit()
        for p in self.pushers:
            p.stop()
        ev = getattr(self, "_stop_event", None)
        if ev is not None:
            ev.set()

    def run(self) -> None:
        """Block the main thread until quit() signals _stop_event."""
        try:
            while not self._stop_event.wait(1.0):
                pass
        except KeyboardInterrupt:
            self.quit()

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
        """One line of the control port -> the answer (MODS_CONTRACT.md: PING SHOW SHOW_TK VERSION QUIT;
        REFRESH, ACTION <json>, IPC <line>, WEB <json>, EVENT <name> <json>)."""
        verb, _, rest = line.strip().partition(" ")
        verb = verb.upper()
        if verb == "VERSION":                            # code stamp this daemon runs (stale check)
            return CODE_STAMP
        if verb == "PING":                               # a copy that is closing is not alive
            return "QUITTING" if self._quitting else "OK"
        if verb in ("SHOW", "SHOW_TK"):                  # open the web profiles window
            threading.Thread(target=self.show_default, daemon=True, name="console-show").start()
            return "OK"
        if verb == "QUIT":
            self._begin_quit()                           # the port is free now, before replying
            self.quit()
            return "OK"
        if verb == "REFRESH":                            # the host changed data we show: fetch + push now
            self.refresh_once()
            return "OK"
        if verb == "ACTION":                             # a card / node action of kind "mod"
            try:
                action = json.loads(rest)
            except ValueError:
                action = None
            if isinstance(action, dict):
                self.dispatch_action(action)
            else:
                log(f"ACTION: bad JSON {rest[:200]!r}")
            return "OK"
        if verb == "IPC":                                # a script's line relayed by the host
            return self.store.handle_ipc(rest)
        if verb == "WEB":                                # the web UI backend (web_api.py)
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
            log(texts.t("backup_restored"))
        elif name == "services_restarted":
            which = ", ".join(str(w) for w in data.get("which") or [])
            self.refresh_once()
            log(texts.t("services_restarted", which=which))


def _quiet(fn) -> None:
    try:
        fn()
    except Exception:
        pass


def main(argv: Optional[list] = None) -> int:
    background = "--background" in (sys.argv[1:] if argv is None else argv)
    # already running: bring up web UI; a service start (--background) leaves it as it is
    if send_console("PING" if background else "SHOW") == "OK":
        return 0
    # The daemon starts CLI / GUI / WSL-CLI: no Claude Code session markers in their environment,
    # even when the daemon itself was started from a Claude terminal (vless2socks/session_env.py)
    scrub_session_env()
    try:
        app = ProfilesConsole(background=background)
    except OSError:                                  # port taken by a daemon starting right now
        if not background:
            send_console("SHOW")
        return 0
    # the instance lock (mod_host.InstanceLock): written once the control port is ours, removed at exit
    lock = None
    try:
        import mod_host
        lock = mod_host.InstanceLock(MOD_ID, log=log)
        lock.take()
        atexit.register(lock.release)
    except Exception as e:
        log(f"instance lock: {type(e).__name__}: {e}")
    if not background:
        threading.Thread(target=app.show_default, daemon=True, name="console-show").start()
    try:
        app.run()
    finally:
        if lock is not None:
            _quiet(lock.release)
    return 0


if __name__ == "__main__":
    sys.exit(main())
