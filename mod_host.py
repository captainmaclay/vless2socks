"""Host side of the mods (MODS_CONTRACT.md, contract v1).

A mod is a separate process with its own window. The host knows a mod only through its
``mods/<id>/manifest.json`` and its control port; it never imports mod code. No tkinter here:
gui.py draws the tabs, this module finds, checks, starts and talks to the mods.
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
from typing import Callable, Iterable, Optional

import settings_manager
from vless2socks.paths import APP_DIR, BUNDLE_DIR, FROZEN

__all__ = ["MOD_API_VERSION", "MODS_DIR_NAME", "DISABLED_KEY", "ModError", "ModManifest", "mods_dirs",
           "load_manifest", "discover", "find", "is_enabled", "launch_command", "send_control", "open_mod",
           "code_stamp", "run_mod_in_process", "ipc_reply"]

MOD_API_VERSION = 1
MODS_DIR_NAME = "mods"
DISABLED_KEY = "mods_disabled"            # settings.json: list of mod ids switched off

_ID_RE = re.compile(r"^[a-z0-9_-]+$")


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

    port = data.get("control_port")
    if port is not None and (isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535):
        raise ModError("'control_port' must be 1..65535")
    autostart = data.get("autostart_setting")
    if autostart is not None and (not isinstance(autostart, str) or not autostart.strip()):
        raise ModError("'autostart_setting' must be a setting name")

    return ModManifest(
        id=mod_id, api=api, version=str(data.get("version") or "0"),
        name=_texts(data.get("name"), "name", True),
        description=_texts(data.get("description"), "description", False),
        icon=str(data.get("icon") or "🧩"), entry=entry, control_port=port,
        autostart_setting=autostart, dir=mod_dir)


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


def launch_command(m: ModManifest, frozen: Optional[bool] = None, executable: Optional[str] = None) -> list:
    """Frozen: the same exe with ``--mod <id>``; dev: pythonw (the project's .venv first) + the entry script."""
    frozen = FROZEN if frozen is None else frozen
    exe = executable or sys.executable
    if frozen:
        return [exe, "--mod", m.id]
    pyw = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
    if pyw.exists():
        exe = str(pyw)
    else:
        exe = exe.replace("python.exe", "pythonw.exe")
    return [exe, str(m.entry_path())]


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


def open_mod(m: ModManifest, popen=subprocess.Popen, wait=time.sleep) -> str:
    """Bring the mod's window up; start it when it is not running; a copy running older code is
    closed and started anew so an update reaches the screen without closing it by hand."""
    if m.control_port and send_control(m, "PING") == "OK":
        if _inside_bundle(m) or send_control(m, "VERSION") == code_stamp(m):
            send_control(m, "SHOW")
            return "shown"
        if send_control(m, "QUIT") != "OK":               # cannot be asked to close
            send_control(m, "SHOW")
            return "shown (old version)"
        for _ in range(30):                                 # until its port is free (<= 3 s)
            wait(0.1)
            if send_control(m, "PING", timeout=0.3) != "OK":
                break
        _start(m, popen)
        return "restarted (newer code)"
    _start(m, popen)
    return "started"


def run_mod_in_process(mod_id: str, mods_dir: Optional[Path] = None) -> int:
    """``vless2socks.exe --mod <id>``: run the mod's entry in this process as ``__main__``."""
    m = find(mod_id, mods_dir, log=lambda msg: print(msg, file=sys.stderr))
    if m is None:
        print(f"mod '{mod_id}' is not installed", file=sys.stderr)
        return 2
    sys.path.insert(0, str(m.dir))
    sys.argv = [str(m.entry_path())]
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
