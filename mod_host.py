"""Host side of the mods (MODS_CONTRACT.md, contract v1).

A mod is a separate process with its own window. The host knows a mod only through its
``mods/<id>/manifest.json`` and its control port; it never imports mod code. No tkinter here:
gui.py draws the tabs, this module finds, checks, starts and talks to the mods.

Stage 4 (MODS_STAGE4_PLAN.md 5.0, api 2): manifest fields ``service`` (started in the background with the
host), ``backup_files`` (files under APP_DIR the host's backups carry) and ``ipc_commands`` (host IPC lines
relayed to the mod as ``IPC <line>``); request_control / ensure_running / runtime_dir for the host.
"""

from __future__ import annotations

import json
import re
import runpy
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence

import settings_manager
from vless2socks.ipc_server import env_port, mod_port_var
from vless2socks.paths import APP_DIR, BUNDLE_DIR, FROZEN

__all__ = ["MOD_API_VERSION", "MODS_DIR_NAME", "DISABLED_KEY", "ModError", "ModManifest", "mods_dirs",
           "load_manifest", "discover", "find", "is_enabled", "launch_command", "send_control", "open_mod",
           "code_stamp", "run_mod_in_process", "ipc_reply", "request_control", "ensure_running",
           "backup_files", "valid_backup_path", "relay_table", "runtime_dir", "runtime_root", "BACKGROUND_FLAG", "HOST_IPC_COMMANDS",
           "kept_services", "ServiceWatch", "WATCHDOG_KEY", "watchdog_on"]

MOD_API_VERSION = 2
MODS_DIR_NAME = "mods"
DISABLED_KEY = "mods_disabled"            # settings.json: list of mod ids switched off

_ID_RE = re.compile(r"^[a-z0-9_-]+$")
_IPC_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
BACKGROUND_FLAG = "--background"          # a service mod started with the host: no window, tray only
MAX_REPLY_BYTES = 4 * 1024 * 1024         # request_control: longest reply read
QUIT_WAIT_S = 10.0                        # ensure_running: a copy answering "QUITTING" frees its port within this
#: host-side state of the mods (node tags / cards caches): <RUNTIME_ROOT>/<mod_id>/...
RUNTIME_ROOT = APP_DIR / "runtime" / "mods"
#: host IPC commands the host answers itself - a mod cannot take them over (relay_table)
HOST_IPC_COMMANDS = frozenset({
    "SHOW", "RESTART", "REFRESH", "UPDATE_CLAUDE", "UPDATE_VENDOR_C", "PING",
    "MOD_HELLO", "MOD_LIST", "MOD_CARDS", "MOD_NODE_TAGS",
    "NODE_LIST", "NODE_CHECK_IP", "NODE_SET_ON_BRIDGE", "NODE_SHOW", "NODE_BRIDGE_SETUP",
    "NODE_START", "NODE_STOP", "NODE_RESTART", "SERVICES_RESTART", "NODE_CONF",
    "NODE_CHAIN_BRIDGE", "NODE_RESERVE", "ONBRIDGE_MIGRATE", "NODE_DELETE", "WEB"})


class ModError(ValueError):
    """A manifest that cannot be used; the message says why."""


@dataclass(frozen=True)
class ModManifest:
    id: str
    api: int
    version: str
    name: dict
    description: dict
    icon: str
    entry: str
    control_port: Optional[int]
    autostart_setting: Optional[str]
    dir: Path = field(compare=False)
    service: bool = False                         # api 2: started with --background at host start
    backup_files: tuple = ()                      # api 2: paths relative to APP_DIR, "/" separators
    ipc_commands: tuple = ()                      # api 2: host IPC names relayed to the mod
    # the mod carries live traffic (chains, the TUN of applications): newer code on disk never restarts it by itself
    # (open_mod only shows it) - the user restarts it from its window when it suits him (13.11.2026)
    carries_traffic: bool = False

    def title(self, lang: str) -> str:
        return _pick(self.name, lang) or self.id

    def about(self, lang: str) -> str:
        """Description in ``lang`` (same fallback as title), "" when there is none."""
        return _pick(self.description, lang)

    def entry_path(self) -> Path:
        return self.dir / self.entry


def _pick(texts: dict, lang: str) -> str:
    for key in (lang, "en", "ru"):
        value = texts.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _texts(value, what: str, required: bool) -> dict:
    if isinstance(value, str):
        value = {"en": value}
    if value is None and not required:
        return {}
    if not isinstance(value, dict) or not any(isinstance(v, str) and v.strip() for v in value.values()):
        raise ModError(f"'{what}' must be a non-empty object {{lang: text}}")
    return {str(k): str(v) for k, v in value.items() if isinstance(v, str)}


def load_manifest(mod_dir: Path) -> ModManifest:
    """Read and check ``<mod_dir>/manifest.json``; raises :class:`ModError` with the reason."""
    mod_dir = Path(mod_dir)
    path = mod_dir / "manifest.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ModError("no manifest.json") from None
    except (OSError, ValueError) as err:
        raise ModError(f"manifest.json unreadable: {err}") from None
    if not isinstance(data, dict):
        raise ModError("manifest.json is not an object")

    mod_id = data.get("id")
    if not isinstance(mod_id, str) or not _ID_RE.match(mod_id):
        raise ModError("'id' missing or not [a-z0-9_-]+")
    if mod_id != mod_dir.name:
        raise ModError(f"id '{mod_id}' != folder name '{mod_dir.name}'")

    api = data.get("api", 1)
    if isinstance(api, bool) or not isinstance(api, int) or api < 1:
        raise ModError("'api' must be a positive integer")
    if api > MOD_API_VERSION:
        raise ModError(f"api {api} is newer than the host's {MOD_API_VERSION}")

    entry = data.get("entry")
    if not isinstance(entry, str) or not entry.strip():
        raise ModError("'entry' missing")
    entry_file = (mod_dir / entry).resolve()
    try:
        entry_file.relative_to(mod_dir.resolve())
    except ValueError:
        raise ModError("'entry' points outside the mod folder") from None
    if not entry_file.is_file():
        raise ModError(f"entry '{entry}' not found")

    try:
        port = env_port(mod_port_var(str(data.get("id"))), data.get("control_port"))
    except ValueError as e:
        raise ModError(str(e)) from e
    if port is not None and (isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535):
        raise ModError("'control_port' must be 1..65535")
    autostart = data.get("autostart_setting")
    if autostart is not None and (not isinstance(autostart, str) or not autostart.strip()):
        raise ModError("'autostart_setting' must be a setting name")

    service = data.get("service", False)
    if not isinstance(service, bool):
        raise ModError("'service' must be true or false")
    carries = data.get("carries_traffic", False)
    if not isinstance(carries, bool):
        raise ModError("'carries_traffic' must be true or false")
    files = data.get("backup_files") or []
    if not isinstance(files, list):
        raise ModError("'backup_files' must be a list")
    for f in files:
        if not valid_backup_path(f):
            raise ModError(f"'backup_files': bad path {f!r} (relative, '/' separators, no '..')")
    commands = data.get("ipc_commands") or []
    if not isinstance(commands, list) or not all(isinstance(c, str) and _IPC_NAME_RE.match(c) for c in commands):
        raise ModError("'ipc_commands' must be a list of names [A-Z][A-Z0-9_]*")

    return ModManifest(
        id=mod_id, api=api, version=str(data.get("version") or "0"),
        name=_texts(data.get("name"), "name", True),
        description=_texts(data.get("description"), "description", False),
        icon=str(data.get("icon") or "🧩"), entry=entry, control_port=port,
        autostart_setting=autostart, dir=mod_dir, service=service,
        backup_files=tuple(dict.fromkeys(files)), ipc_commands=tuple(dict.fromkeys(commands)),
        carries_traffic=carries)


def valid_backup_path(f) -> bool:
    """A backup_files entry: relative to APP_DIR, "/" separators, no "..", no drive / absolute path."""
    if not isinstance(f, str) or not f or f != f.strip():
        return False
    if "\\" in f or ":" in f or f.startswith("/"):
        return False
    return all(p not in ("", ".", "..") for p in f.split("/"))


def mods_dirs() -> list:
    """Where mods are looked for: next to gui.py / the exe, then (frozen) the ones bundled into the exe."""
    dirs = [APP_DIR / MODS_DIR_NAME]
    bundled = BUNDLE_DIR / MODS_DIR_NAME
    if bundled != dirs[0]:
        dirs.append(bundled)
    return dirs


def discover(mods_dir: Optional[Path] = None, log: Optional[Callable[[str], None]] = None) -> list:
    """All valid mods sorted by id; broken ones are skipped with ``log(reason)``. Never raises.
    Without ``mods_dir`` the folders of :func:`mods_dirs` are searched, the first one wins for an id."""
    roots: Iterable[Path] = [Path(mods_dir)] if mods_dir is not None else mods_dirs()
    found: dict = {}
    for root in roots:
        try:
            children = sorted(p for p in root.iterdir() if p.is_dir())
        except OSError:
            continue
        for child in children:
            if child.name.startswith((".", "_")) or child.name in found:
                continue
            try:
                found[child.name] = load_manifest(child)
            except ModError as err:
                if log:
                    try:
                        log(f"⚠️ [Mods] {child.name}: skipped - {err}")
                    except Exception:
                        pass
            except Exception as err:            # never crash the host because of a mod
                if log:
                    try:
                        log(f"⚠️ [Mods] {child.name}: skipped - {err}")
                    except Exception:
                        pass
    return [found[k] for k in sorted(found)]


def find(mod_id: str, mods_dir: Optional[Path] = None, log=None) -> Optional[ModManifest]:
    for m in discover(mods_dir, log=log):
        if m.id == mod_id:
            return m
    return None


def is_enabled(m: ModManifest, settings_get=None) -> bool:
    """False when the id is in settings ``mods_disabled``. ``settings_get`` defaults to
    ``settings_manager.get_setting`` (looked up at call time, so a patched one is used)."""
    get = settings_get or settings_manager.get_setting
    try:
        disabled = get(DISABLED_KEY, [])
    except Exception:
        return True
    if not isinstance(disabled, (list, tuple, set)):
        return True
    return m.id not in disabled


def launch_command(m: ModManifest, frozen: Optional[bool] = None, executable: Optional[str] = None,
                   extra: Sequence[str] = ()) -> list:
    """Frozen: the same exe with ``--mod <id>``; dev: pythonw (the project's .venv first) + the entry script.
    ``extra`` (e.g. ``["--background"]``) is appended to the mod's own argv."""
    frozen = FROZEN if frozen is None else frozen
    exe = executable or sys.executable
    if frozen:
        return [exe, "--mod", m.id, *extra]
    pyw = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
    if pyw.exists():
        exe = str(pyw)
    else:
        exe = exe.replace("python.exe", "pythonw.exe")
    return [exe, str(m.entry_path()), *extra]


def send_control(m: ModManifest, cmd: str, timeout: float = 1.0) -> Optional[str]:
    """One line to the mod's control port, its one-line answer; None when nothing answers."""
    if not m.control_port:
        return None
    try:
        with socket.create_connection(("127.0.0.1", m.control_port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(f"{cmd}\n".encode())
            return s.recv(256).decode(errors="replace").strip()
    except OSError:
        return None


def request_control(m: ModManifest, line: str, timeout: float = 30.0) -> Optional[str]:
    """One line to the mod's control port and its WHOLE one-line answer (up to MAX_REPLY_BYTES; used for
    ``IPC <line>`` relays whose JSON can be long). None when nothing answers or it times out.
    Blocks up to ``timeout``: never call it on the Tk thread."""
    if not m.control_port:
        return None
    buf = b""
    try:
        with socket.create_connection(("127.0.0.1", m.control_port), timeout=min(timeout, 2.0)) as s:
            s.settimeout(timeout)
            s.sendall(f"{line.strip()}\n".encode("utf-8"))
            while b"\n" not in buf and len(buf) <= MAX_REPLY_BYTES:
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
    except OSError:
        return None
    if not buf:
        return None
    return buf.split(b"\n", 1)[0][:MAX_REPLY_BYTES].decode("utf-8", errors="replace").strip()


def ensure_running(m: ModManifest, popen=subprocess.Popen, wait=time.sleep, timeout: float = 8.0) -> bool:
    """True when the mod answers PING - started with ``--background`` first when it does not (then PING
    every 0.3 s up to ``timeout``). A mod without a control port cannot be checked: False.
    17.11.2026: any reply but "OK" is "not alive" - "QUITTING" is a copy that is closing (it frees its port at once):
    wait until the port is silent (<= QUIT_WAIT_S), start, and when the start still does not answer halfway through
    ``timeout`` (it lost the port to the closing copy and exited) - start once more.
    Blocks: never call it on the Tk thread."""
    if not m.control_port:
        return False
    first = send_control(m, "PING")
    if first == "OK":
        return True
    closing = first is not None
    if closing:
        waited = 0.0
        while waited < QUIT_WAIT_S:
            reply = send_control(m, "PING", timeout=0.5)
            if reply == "OK":                         # someone else started it meanwhile
                return True
            if reply is None:
                break
            wait(0.3)
            waited += 0.3
    cmd = launch_command(m, extra=[BACKGROUND_FLAG])
    try:
        popen(cmd, cwd=str(APP_DIR), close_fds=True)
    except OSError:
        return False
    waited = 0.0
    again = closing
    while waited < timeout:
        wait(0.3)
        waited += 0.3
        reply = send_control(m, "PING", timeout=0.5)
        if reply == "OK":
            return True
        if again and reply is None and waited >= timeout / 2:
            again = False
            try:
                popen(cmd, cwd=str(APP_DIR), close_fds=True)
            except OSError:
                pass
    return False


WATCH_INTERVAL_S = 15.0         # ServiceWatch: one PING round this often
WATCH_MISSES = 2                # PING missed this many rounds in a row -> started again (a --mod-restart helper
                                # that QUITs a mod and starts it itself gets its gap)
WATCH_BACKOFF_S = (30.0, 60.0, 120.0, 300.0)   # a start that did not answer: the next try only after this long
WATCHDOG_KEY = "mods_watchdog"  # settings.json bool (Моды -> ⚙, default on): ServiceWatch starts the stopped mods


def watchdog_on(settings_get=None) -> bool:
    """settings ``mods_watchdog`` (read at call time; missing / unreadable -> on)."""
    get = settings_get or settings_manager.get_setting
    try:
        val = get(WATCHDOG_KEY, True)
    except Exception:
        return True
    return val is not False


def kept_services(mods, settings_get=None) -> list:
    """The mods the host keeps up while it runs: ``service`` (they have the --background start), a control port
    to check them, not switched off (settings ``mods_disabled``, read at call time). Autostart settings do not
    count: they only decide whether the window opens at start (16.11.2026)."""
    return [m for m in mods if m.service and m.control_port and is_enabled(m, settings_get)]


class ServiceWatch:
    """The service mods live as long as the host (16.11.2026): ``run`` PINGs them every WATCH_INTERVAL_S in a
    background thread and starts (``ensure``, i.e. --background, no window) the one that missed WATCH_MISSES
    rounds; a start that does not answer backs off (WATCH_BACKOFF_S) - no restart storm. ``stop_all`` (host
    exit) ends the watch and QUITs them: a chain or the apps TUN rides on the host's nodes, which go down with it.
    settings ``mods_watchdog`` (WATCHDOG_KEY, read every round) off -> no PINGs, no starts; back on -> the first
    round starts at once every kept mod that does not answer (no WATCH_MISSES wait, no backoff), as ``kick`` does.
    ``ensure`` / ``send`` / ``clock`` / ``settings_get`` are injectable (gui passes its own mod_host reference)."""

    def __init__(self, mods, ensure=None, send=None, settings_get=None, clock=time.monotonic,
                 log: Optional[Callable[[str], None]] = None):
        self.mods = list(mods)
        self.ensure = ensure or ensure_running
        self.send = send or send_control
        self.settings_get = settings_get
        self.clock = clock
        self.log = log
        self.stopped = False
        self._misses: dict = {}
        self._fails: dict = {}
        self._next: dict = {}
        self._off = False                   # the last round saw the watchdog off
        self._lock = threading.Lock()       # check() from the watch thread and kick() from the web op

    def _say(self, msg: str) -> None:
        if self.log:
            try:
                self.log(msg)
            except Exception:
                pass

    def check(self, force: bool = False) -> list:
        """One round; the ids started in it. ``force`` (kick / the watchdog just turned on): a mod that does not
        answer is started now - no WATCH_MISSES wait, no backoff."""
        with self._lock:
            if not watchdog_on(self.settings_get):
                self._off = True
                for d in (self._misses, self._fails, self._next):
                    d.clear()
                return []
            if self._off:
                self._off = False
                force = True
                self._say("🎛 [Mods] watcher on - starting the mods that do not answer")
            return self._round(force)

    def kick(self) -> list:
        """The watchdog was just switched on (web Моды -> ⚙): start now every kept mod that does not answer.
        Off -> nothing. Blocks (PING + starts): never on the Tk thread."""
        if self.stopped:
            return []
        return self.check(force=True)

    def _round(self, force: bool) -> list:
        started = []
        for m in kept_services(self.mods, self.settings_get):
            if self.stopped:
                break
            if self.send(m, "PING") == "OK":
                for d in (self._misses, self._fails, self._next):
                    d.pop(m.id, None)
                continue
            self._misses[m.id] = self._misses.get(m.id, 0) + 1
            if not force and (self._misses[m.id] < WATCH_MISSES or self.clock() < self._next.get(m.id, 0.0)):
                continue
            if self.ensure(m):
                started.append(m.id)
                for d in (self._misses, self._fails, self._next):
                    d.pop(m.id, None)
                self._say(f"🎛 [Mods] {m.id}: not answering - started again in the background")
                continue
            n = self._fails.get(m.id, 0)
            self._fails[m.id] = n + 1
            delay = WATCH_BACKOFF_S[min(n, len(WATCH_BACKOFF_S) - 1)]
            self._next[m.id] = self.clock() + delay
            self._say(f"⚠️ [Mods] {m.id}: does not start - next try in {int(delay)} s")
        return started

    def run(self, stop, interval: float = WATCH_INTERVAL_S) -> None:
        """Rounds until ``stop`` (threading.Event) is set or stop_all ran; blocks: a daemon thread only."""
        while not stop.wait(interval) and not self.stopped:
            try:
                self.check()
            except Exception as err:
                self._say(f"⚠️ [Mods] watch: {err}")

    def stop_all(self) -> list:
        """Host exit: no more starts, QUIT to every kept mod; the ids that answered OK."""
        self.stopped = True
        return [m.id for m in kept_services(self.mods, self.settings_get) if self.send(m, "QUIT") == "OK"]


def _installed(mods) -> list:
    return list(discover()) if mods is None else list(mods)


def backup_files(mods=None) -> list:
    """Union of the installed mods' ``backup_files`` (validated again), sorted."""
    out = set()
    for m in _installed(mods):
        for f in getattr(m, "backup_files", ()) or ():
            if valid_backup_path(f):
                out.add(f)
    return sorted(out)


def relay_table(mods=None, log: Optional[Callable[[str], None]] = None) -> dict:
    """Host IPC name -> the mod that answers it (``IPC <line>`` on its control port). Names the host
    handles itself are ignored with a warning; on a clash the first mod by id wins."""
    table: dict = {}
    for m in sorted(_installed(mods), key=lambda x: x.id):
        for name in getattr(m, "ipc_commands", ()) or ():
            if name in HOST_IPC_COMMANDS:
                if log:
                    log(f"⚠️ [Mods] {m.id}: IPC command {name} belongs to the host - ignored")
                continue
            if name in table:
                if log:
                    log(f"⚠️ [Mods] {m.id}: IPC command {name} already taken by {table[name].id} - ignored")
                continue
            table[name] = m
    return table


def runtime_root() -> Path:
    """Folder of the host-side mod state (caches); tests point RUNTIME_ROOT elsewhere."""
    return Path(RUNTIME_ROOT)


def runtime_dir(mod_id: str) -> Path:
    """APP_DIR/runtime/mods/<id>: node tags / cards caches of one mod (not created here)."""
    return runtime_root() / mod_id


# ── the instance lock of a mod (17.11.2026) ──
# After QUIT a mod closes its control port at once (a new copy can bind it) but goes on stopping its chains / TUN for
# up to quit()'s 8 s + EXIT_GRACE_S 12 s. A new copy started meanwhile shared the pid / config files of
# runtime/mods/<id>/*, met the chain ports still taken and its kill_orphans could kill the xray the old copy was still
# (re)starting. Now every copy writes <runtime_dir>/instance.lock = {"pid", "created", "name"} right after it bound
# its control port (so it is the only new copy) and starts its traffic work (Watcher: kill_orphans, the chains / TUN)
# only after the copy named in the lock before it is gone - at most PREVIOUS_WAIT_S, then that one process (the same
# pid AND the same creation time: a reused pid is never touched) is killed. The lock is removed at exit (only when it
# is still this copy's).
INSTANCE_LOCK = "instance.lock"
PREVIOUS_WAIT_S = 30.0          # the old copy: quit() 8 s + EXIT_GRACE_S 12 s + Tk / load margin
PREVIOUS_KILL_WAIT_S = 5.0      # after TerminateProcess: until the old copy is really gone
CREATED_SLACK_S = 1.0           # creation times of the same process read twice differ by rounding only


def _proc_info(pid: int):
    """(exe name, creation unix time) of a live process, None when it is gone (chain_runtime: no psutil)."""
    from vless2socks.chain_runtime import _proc_info as info
    return info(int(pid))


def _kill_pid(pid: int) -> bool:
    from vless2socks.chain_runtime import _kill
    return _kill(int(pid))


def instance_lock_path(mod_id: str) -> Path:
    return runtime_dir(mod_id) / INSTANCE_LOCK


def _read_record(path: Path) -> Optional[dict]:
    try:
        rec = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict):
        return None
    try:
        rec["pid"] = int(rec.get("pid") or 0)
        rec["created"] = float(rec["created"]) if rec.get("created") is not None else None
    except (TypeError, ValueError):
        return None
    return rec if rec["pid"] > 0 else None


def _write_record(path: Path, rec: dict) -> bool:
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{rec.get('pid')}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(rec), encoding="utf-8")
        tmp.replace(path)
        return True
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def process_record(pid: int, info=None) -> Optional[dict]:
    """{"pid", "created", "name"} of a live process (None: gone / cannot be read)."""
    got = (info or _proc_info)(pid)
    if got is None:
        return None
    name, created = got
    return {"pid": int(pid), "created": float(created), "name": str(name)}


def same_process(rec: Optional[dict], info=None) -> bool:
    """The process of the record is alive and it IS that process: the same creation time (a pid reused by another
    process has a later one) and, when known, the same exe name. A record without a creation time - never."""
    if not rec or not rec.get("pid") or rec.get("created") is None:
        return False
    got = (info or _proc_info)(rec["pid"])
    if got is None:
        return False
    name, created = got
    if abs(float(created) - float(rec["created"])) > CREATED_SLACK_S:
        return False
    return not rec.get("name") or str(rec["name"]).lower() == str(name).lower()


class InstanceLock:
    """The instance lock of one mod copy. take() right after the control port is bound; wait_previous() before the
    traffic work starts (in a thread: the control port answers meanwhile); release() at exit."""

    def __init__(self, mod_id: str, path: Optional[Path] = None, pid: Optional[int] = None, info=None, kill=None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 log: Optional[Callable[[str], None]] = None) -> None:
        self.mod_id = mod_id
        self.path = Path(path) if path is not None else instance_lock_path(mod_id)
        self.pid = int(pid) if pid is not None else _own_pid()
        self.info = info or _proc_info
        self.kill = kill or _kill_pid
        self.clock, self.sleep = clock, sleep
        self.log = log or (lambda msg: None)
        self.own: Optional[dict] = None
        self.previous: Optional[dict] = None

    def take(self) -> Optional[dict]:
        """Read the copy before (a live one - self.previous) and write this copy's record. Returns self.previous."""
        prev = _read_record(self.path)
        if prev is not None and (prev["pid"] == self.pid or not same_process(prev, self.info)):
            prev = None                               # gone / a reused pid / this very process
        self.previous = prev
        self.own = process_record(self.pid, self.info) or {"pid": self.pid, "created": None, "name": ""}
        if not _write_record(self.path, self.own):
            self.log(f"instance lock: cannot write {self.path}")
        if prev is not None:
            self.log(f"instance lock: the previous copy (pid {prev['pid']}) is still alive")
        return prev

    def wait_previous(self, limit: float = PREVIOUS_WAIT_S, step: float = 0.2) -> str:
        """Until the previous copy is gone: "none" (there was none), "gone", "killed" (still alive after `limit` -
        killed by its pid, only that process), "stuck" (could not be killed). The lock is written again after."""
        prev = self.previous
        if prev is None:
            return "none"
        start = self.clock()
        result = "gone"
        while same_process(prev, self.info):
            if self.clock() - start >= limit:
                self.log(f"instance lock: the previous copy (pid {prev['pid']}) still alive after {limit:.0f} s - "
                         f"killing it")
                self.kill(prev["pid"])
                result = "stuck"
                end = self.clock() + PREVIOUS_KILL_WAIT_S
                while self.clock() < end:
                    if not same_process(prev, self.info):
                        result = "killed"
                        break
                    self.sleep(step)
                break
            self.sleep(step)
        if result == "gone":
            self.log(f"instance lock: the previous copy (pid {prev['pid']}) is gone after "
                     f"{self.clock() - start:.1f} s")
        elif result == "stuck":
            self.log(f"instance lock: the previous copy (pid {prev['pid']}) could not be killed")
        self.previous = None
        if self.own is not None:                      # the old copy's release may have raced our first write
            _write_record(self.path, self.own)
        return result

    def release(self) -> None:
        """Remove the lock when it still names this copy (a newer copy's lock is left alone). Idempotent."""
        rec = _read_record(self.path)
        if rec is None or rec["pid"] != self.pid:
            return
        if self.own and self.own.get("created") is not None and rec.get("created") is not None \
                and abs(rec["created"] - self.own["created"]) > CREATED_SLACK_S:
            return
        try:
            self.path.unlink()
        except OSError:
            pass


def _own_pid() -> int:
    import os
    return os.getpid()


def listener_pid(port: int, run=subprocess.run) -> Optional[int]:
    """The pid listening on 127.0.0.1:<port> (TCP), from one ``netstat -ano -p TCP`` run; None when not found."""
    try:
        out = run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=10,
                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING":
            local = parts[1]
            if local.rsplit(":", 1)[-1] == str(port) and local.rsplit(":", 1)[0] in ("127.0.0.1", "0.0.0.0"):
                try:
                    return int(parts[4])
                except ValueError:
                    return None
    return None


def adopt_running(m: ModManifest, listener=None, info=None) -> Optional[int]:
    """Before QUIT of a running copy (restart_cli): make sure the instance lock names it, so the new copy waits for
    it. A copy of older code (no lock) or a lost lock: the pid listening on its control port is written (the copy
    answered PING "OK" just now). Returns the pid in the lock, None when it cannot be found."""
    path = instance_lock_path(m.id)
    rec = _read_record(path)
    if rec is not None and same_process(rec, info):
        return rec["pid"]
    pid = (listener or listener_pid)(m.control_port)
    if not pid or pid == _own_pid():
        return None
    rec = process_record(pid, info)
    if rec is None or not _write_record(path, rec):
        return None
    return pid


def code_stamp(m: ModManifest) -> str:
    """mtime (whole seconds) of the newest ``*.py`` in the mod folder: a mod started from older code
    answers an older VERSION. "0" on error."""
    try:
        newest = max((p.stat().st_mtime for p in Path(m.dir).rglob("*.py")), default=None)
    except OSError:
        return "0"
    return "0" if newest is None else str(int(newest))


def _start(m: ModManifest, popen) -> None:
    popen(launch_command(m), cwd=str(APP_DIR), close_fds=True)


def _inside_bundle(m: ModManifest) -> bool:
    """A mod shipped inside the onefile exe: every process unpacks its own copy with fresh mtimes, so the
    stamps of host and mod never match - comparing them would restart the mod on every open."""
    if not FROZEN or BUNDLE_DIR == APP_DIR:
        return False
    try:
        Path(m.dir).resolve().relative_to(BUNDLE_DIR.resolve())
        return True
    except (OSError, ValueError):
        return False


RESTART_WAIT_S = 20.0           # QUIT -> the port free: a mod with traffic stops its processes first (chains ~8 s)
UPDATE_PENDING = "shown (newer code waits - its connections are kept)"


def _send_show(m: ModManifest, show: str) -> None:
    """``show`` to the running copy; a copy without SHOW_TK (older code answers UNKNOWN) gets plain SHOW."""
    if send_control(m, show) != "OK" and show != "SHOW":
        send_control(m, "SHOW")


def open_mod(m: ModManifest, popen=subprocess.Popen, wait=time.sleep, show: str = "SHOW") -> str:
    """Bring the mod's window up; start it when it is not running. A copy running older code: a mod without
    traffic is closed and started anew (an update reaches the screen without closing it by hand); a mod that
    carries traffic (manifest "carries_traffic": chains, the TUN) is only shown - restarting it would drop every
    working connection (13.11.2026: opening "Цепочки" rebuilt all 8 chains); its window offers the update.
    ``show``: the control command for a running copy ("SHOW_TK" - chains' Tk window, gui.show_mod_tk)."""
    if m.control_port and send_control(m, "PING") == "OK":
        if _inside_bundle(m) or send_control(m, "VERSION") == code_stamp(m):
            _send_show(m, show)
            return "shown"
        if m.carries_traffic:
            _send_show(m, show)
            return UPDATE_PENDING
        return restart_mod(m, popen=popen, wait=wait, show_on_fail=True)
    _start(m, popen)
    return "started"


def restart_mod(m: ModManifest, popen=subprocess.Popen, wait=time.sleep, extra: Sequence[str] = (),
                show_on_fail: bool = False, wait_s: float = 3.0) -> str:
    """QUIT the running copy, wait until its control port is free (<= wait_s), start it anew (with `extra`,
    e.g. ["--background"]). A copy that cannot be asked to close is left running."""
    if send_control(m, "QUIT") != "OK":                   # cannot be asked to close
        if show_on_fail:
            send_control(m, "SHOW")
        return "shown (old version)"
    for _ in range(max(1, int(wait_s / 0.1))):            # until its port is free
        wait(0.1)
        if send_control(m, "PING", timeout=0.3) != "OK":
            break
    popen(launch_command(m, extra=extra), cwd=str(APP_DIR), close_fds=True)
    return "restarted (newer code)"


def restart_command(mod_id: str, background: bool = False, frozen: Optional[bool] = None,
                    executable: Optional[str] = None) -> list:
    """The helper process that restarts mod `mod_id` from OUTSIDE (a mod cannot start itself after its own QUIT):
    frozen - ``vless2socks.exe --mod-restart <id> [--background]``; dev - ``pythonw mod_host.py --mod-restart ...``."""
    frozen = FROZEN if frozen is None else frozen
    tail = ["--mod-restart", mod_id] + (["--background"] if background else [])
    exe = executable or sys.executable
    if frozen:
        return [exe, *tail]
    pyw = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
    exe = str(pyw) if pyw.exists() else exe.replace("python.exe", "pythonw.exe")
    return [exe, str(APP_DIR / "mod_host.py"), *tail]


def restart_cli(argv: Sequence[str], popen=subprocess.Popen, wait=time.sleep) -> int:
    """``--mod-restart <id> [--background]``: restart that mod (the user pressed "Обновить" in its window)."""
    args = list(argv)
    try:
        mod_id = args[args.index("--mod-restart") + 1]
    except (ValueError, IndexError):
        return 2
    m = next((x for x in discover() if x.id == mod_id), None)
    if m is None or not m.control_port:
        return 2
    extra = ["--background"] if "--background" in args else []
    if send_control(m, "PING") != "OK":
        popen(launch_command(m, extra=extra), cwd=str(APP_DIR), close_fds=True)
    else:
        try:                                          # the new copy waits for this one (instance lock, 17.11.2026)
            adopt_running(m)
        except Exception:
            pass
        if restart_mod(m, popen=popen, wait=wait, extra=extra, wait_s=RESTART_WAIT_S) != "restarted (newer code)":
            return 0
    confirm_started(m, popen=popen, wait=wait, extra=extra)
    return 0


RESTART_CONFIRM_S = 30.0        # restart_cli: the new copy must answer PING within this (one more start halfway)


def confirm_started(m: ModManifest, popen=subprocess.Popen, wait=time.sleep, extra: Sequence[str] = (),
                    timeout: float = RESTART_CONFIRM_S) -> bool:
    """After a start: PING every 0.5 s until "OK" (True). 17.11.2026: the copy started by --mod-restart could
    meet the old one still holding the port (it took "OK" from it and exited) and the mod stayed down until
    ServiceWatch (~4 min) - so a mod not up halfway through ``timeout`` gets one more start (a second copy while
    the first is alive only finds the port taken and exits). "Up" = PING "OK" from a copy that runs the code on
    disk (VERSION == code_stamp; a bundle - any): an old copy still answering is not the new one."""
    waited, again = 0.0, True
    stamp = code_stamp(m)
    while waited < timeout:
        wait(0.5)
        waited += 0.5
        if send_control(m, "PING", timeout=0.5) == "OK" and (
                _inside_bundle(m) or send_control(m, "VERSION", timeout=0.5) == stamp):
            return True
        if again and waited >= timeout / 2:
            again = False
            try:
                popen(launch_command(m, extra=extra), cwd=str(APP_DIR), close_fds=True)
            except OSError:
                pass
    return False


def run_mod_in_process(mod_id: str, mods_dir: Optional[Path] = None, rest: Optional[Sequence[str]] = None) -> int:
    """``vless2socks.exe --mod <id> [args...]``: run the mod's entry in this process as ``__main__`` with
    ``sys.argv = [entry, *rest]``; ``rest`` defaults to what follows ``--mod <id>`` in sys.argv
    (``--background`` of a service mod)."""
    if rest is None:
        argv = list(sys.argv)
        rest = []
        for i in range(len(argv) - 1):
            if argv[i] == "--mod" and argv[i + 1] == mod_id:
                rest = argv[i + 2:]
                break
    m = find(mod_id, mods_dir, log=lambda msg: print(msg, file=sys.stderr))
    if m is None:
        print(f"mod '{mod_id}' is not installed", file=sys.stderr)
        return 2
    sys.path.insert(0, str(m.dir))
    sys.argv = [str(m.entry_path()), *rest]
    try:
        runpy.run_path(str(m.entry_path()), run_name="__main__")
    except SystemExit as e:
        code = e.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 1
    return 0


def ipc_reply(name: str, args: list, app_version: str = "", mods_dir: Optional[Path] = None,
              settings_get=None) -> str:
    """Host IPC (port 10199) commands of the mods, one line of JSON; reads manifests and settings only.
    ``MOD_HELLO <id> <api>`` -> host API and app version (``api too new`` when the mod wants a newer host);
    ``MOD_LIST`` -> every installed mod with its version, api and enabled flag."""
    def reply(ok: bool, **extra) -> str:
        return json.dumps({"ok": ok, **extra}, ensure_ascii=False)

    if name == "MOD_HELLO":
        try:
            api = int(args[1])
        except (IndexError, ValueError):
            return reply(False, error="bad arguments")
        if api > MOD_API_VERSION:
            return reply(False, error="api too new", host_api=MOD_API_VERSION)
        return reply(True, host_api=MOD_API_VERSION, app_version=app_version)
    if name == "MOD_LIST":
        mods = [{"id": m.id, "version": m.version, "api": m.api, "enabled": is_enabled(m, settings_get)}
                for m in discover(mods_dir)]
        return reply(True, mods=mods)
    return reply(False, error="unknown command")


if __name__ == "__main__":                          # dev: the helper of restart_command
    sys.exit(restart_cli(sys.argv[1:]))
