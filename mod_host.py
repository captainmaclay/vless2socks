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
           "backup_files", "valid_backup_path", "relay_table", "runtime_dir", "runtime_root", "BACKGROUND_FLAG", "HOST_IPC_COMMANDS"]

MOD_API_VERSION = 2
MODS_DIR_NAME = "mods"
DISABLED_KEY = "mods_disabled"            # settings.json: list of mod ids switched off

_ID_RE = re.compile(r"^[a-z0-9_-]+$")
_IPC_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
BACKGROUND_FLAG = "--background"          # a service mod started with the host: no window, tray only
MAX_REPLY_BYTES = 4 * 1024 * 1024         # request_control: longest reply read
#: host-side state of the mods (node tags / cards caches): <RUNTIME_ROOT>/<mod_id>/...
RUNTIME_ROOT = APP_DIR / "runtime" / "mods"
#: host IPC commands the host answers itself - a mod cannot take them over (relay_table)
HOST_IPC_COMMANDS = frozenset({
    "SHOW", "RESTART", "REFRESH", "UPDATE_CLAUDE", "UPDATE_VENDOR_C", "PING",
    "MOD_HELLO", "MOD_LIST", "MOD_CARDS", "MOD_NODE_TAGS",
    "NODE_LIST", "NODE_CHECK_IP", "NODE_SET_ON_BRIDGE", "NODE_SHOW", "NODE_BRIDGE_SETUP",
    "NODE_START", "NODE_STOP", "NODE_RESTART", "SERVICES_RESTART", "NODE_CONF",
    "NODE_CHAIN_BRIDGE", "NODE_RESERVE", "ONBRIDGE_MIGRATE", "NODE_DELETE"})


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
    Blocks: never call it on the Tk thread."""
    if not m.control_port:
        return False
    if send_control(m, "PING") == "OK":
        return True
    try:
        popen(launch_command(m, extra=[BACKGROUND_FLAG]), cwd=str(APP_DIR), close_fds=True)
    except OSError:
        return False
    waited = 0.0
    while waited < timeout:
        wait(0.3)
        waited += 0.3
        if send_control(m, "PING", timeout=0.5) == "OK":
            return True
    return False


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


def open_mod(m: ModManifest, popen=subprocess.Popen, wait=time.sleep) -> str:
    """Bring the mod's window up; start it when it is not running. A copy running older code: a mod without
    traffic is closed and started anew (an update reaches the screen without closing it by hand); a mod that
    carries traffic (manifest "carries_traffic": chains, the TUN) is only shown - restarting it would drop every
    working connection (13.11.2026: opening "Цепочки" rebuilt all 8 chains); its window offers the update."""
    if m.control_port and send_control(m, "PING") == "OK":
        if _inside_bundle(m) or send_control(m, "VERSION") == code_stamp(m):
            send_control(m, "SHOW")
            return "shown"
        if m.carries_traffic:
            send_control(m, "SHOW")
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
        return 0
    restart_mod(m, popen=popen, wait=wait, extra=extra, wait_s=RESTART_WAIT_S)
    return 0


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
