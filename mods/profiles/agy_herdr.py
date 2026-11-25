#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
agy of a profile inside herdr (SYSTEM_PROFILE_SPEC.md 18.3, 18.11.2026): the agy session lives in a pane of the
herdr server, not in a Windows Terminal tab, so a closed window or Windows Terminal dying together with the shell
(explorer / SystemTray.dll crash) no longer kills agy - reopen the window and the same session is there.

    open_profile(pid, cmd, cwd)  - server of SESSION up (headless, detached), workspace "agy-pN" (created once), the
                                   launcher command typed into its first pane when no launcher of the profile runs,
                                   else into a new tab "agy K" (one more chat, 19.11.2026), the workspace focused, a
                                   client window opened when ours is not open.

herdr not installed -> available() is False and profiles_console starts the launcher in a plain console as before.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Optional

SESSION = "v2s-agy"                                  # own named herdr session: never the user's default one
LABEL = "agy-p{pid}"                                 # one workspace per profile
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0x8) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
_BREAKAWAY = 0x01000000                              # CREATE_BREAKAWAY_FROM_JOB: survive the console / mod job
_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10)


class HerdrError(RuntimeError):
    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


def herdr_exe() -> Optional[str]:
    found = shutil.which("herdr")
    if found:
        return found
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    exe = Path(base) / "Programs" / "Herdr" / "bin" / "herdr.exe"
    return str(exe) if exe.is_file() else None


def available() -> bool:
    return herdr_exe() is not None


def api(args: list[str], exe: Optional[str] = None, run: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    """One herdr CLI call on SESSION; its JSON "result". A server error (JSON on stderr) -> HerdrError(code)."""
    exe = exe or herdr_exe()
    if not exe:
        raise HerdrError("not_installed")
    p = run([exe, "--session", SESSION, *args], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=20, creationflags=_NO_WINDOW)
    if p.returncode != 0:
        try:
            err = json.loads((p.stderr or p.stdout).strip().splitlines()[-1]).get("error") or {}
        except (ValueError, IndexError, AttributeError):
            err = {}
        raise HerdrError(err.get("code") or f"rc{p.returncode}", err.get("message") or (p.stderr or "").strip())
    try:
        return json.loads(p.stdout).get("result") or {}
    except ValueError:
        return {}


def ensure_server(exe: str, api_call: Callable[..., dict] = api, popen: Callable[..., Any] = subprocess.Popen,
                  sleep: Callable[[float], None] = time.sleep, wait_s: float = 10.0) -> None:
    """SESSION's server running: start `herdr --session SESSION server` detached (no console of ours, out of our
    job) and wait until it answers."""
    try:
        api_call(["workspace", "list"], exe)
        return
    except HerdrError as e:
        if e.code != "server_not_running":
            raise
    cmd = [exe, "--session", SESSION, "server"]
    try:
        popen(cmd, creationflags=_DETACHED | _BREAKAWAY, close_fds=True,
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:                                   # the job forbids breakaway
        popen(cmd, creationflags=_DETACHED, close_fds=True,
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(int(wait_s * 4)):
        sleep(0.25)
        try:
            api_call(["workspace", "list"], exe)
            return
        except HerdrError as e:
            if e.code != "server_not_running":
                raise
    raise HerdrError("server_not_started", f"herdr --session {SESSION} server не ответил за {wait_s:.0f} с")


def find_workspace(label: str, exe: str, api_call: Callable[..., dict] = api) -> Optional[dict]:
    for w in api_call(["workspace", "list"], exe).get("workspaces") or []:
        if w.get("label") == label:
            return w
    return None


def first_pane(ws_id: str, exe: str, api_call: Callable[..., dict] = api) -> str:
    panes = api_call(["pane", "list", "--workspace", ws_id], exe).get("panes") or []
    if not panes:
        raise HerdrError("no_pane", ws_id)
    return panes[0]["pane_id"]


def ps_command(cmd: list[str]) -> str:
    """argv -> one PowerShell line for the pane's shell (pwsh / powershell is herdr's default shell on Windows)."""
    return "& " + " ".join("'" + a.replace("'", "''") + "'" for a in cmd)


# ── our client window (herdr does not list attached clients): pid + creation time in a marker ──

def _creation_time(pid: int) -> Optional[int]:
    """Creation time (FILETIME as int) of a live process, None if it is gone. Guards against pid reuse."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(0x1000, False, int(pid))       # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:     # STILL_ACTIVE
            return None
        c, e, k, u = (wintypes.FILETIME() for _ in range(4))
        if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
            return None
        return (c.dwHighDateTime << 32) | c.dwLowDateTime
    finally:
        k32.CloseHandle(h)


def process_marker(pid: int) -> dict[str, int]:
    return {"pid": int(pid), "created": _creation_time(pid) or 0}


def marker_alive(rec: Optional[dict], creation_time: Callable[[int], Optional[int]] = _creation_time) -> bool:
    if not rec or not rec.get("pid"):
        return False
    ct = creation_time(int(rec["pid"]))
    return ct is not None and (not rec.get("created") or ct == int(rec["created"]))


def _read_json(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def client_open(state_dir: Path, alive: Callable[[Optional[dict]], bool] = marker_alive) -> bool:
    return alive(_read_json(state_dir / "herdr_client.json"))


def open_client(exe: str, state_dir: Path, popen: Callable[..., Any] = subprocess.Popen) -> None:
    """A window attached to SESSION (the default terminal: Windows Terminal); its pid goes to the marker."""
    p = popen([exe, "--session", SESSION], creationflags=_NEW_CONSOLE, close_fds=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "herdr_client.json").write_text(json.dumps(process_marker(p.pid)), encoding="utf-8")


def open_profile(pid: int, cmd: list[str], cwd: str, state_dir: Path, launcher_running: bool,
                 exe: Optional[str] = None, api_call: Callable[..., dict] = api,
                 popen: Callable[..., Any] = subprocess.Popen,
                 ensure: Optional[Callable[[str], None]] = None) -> str:
    """The agy button with herdr. Returns what was done: "started" (the launcher typed into the first pane) |
    "new_chat" (a launcher of the profile already runs: one more chat in a new tab of the same workspace, the
    launcher joins the running sign-in and kills nothing - 19.11.2026)."""
    exe = exe or herdr_exe()
    if not exe:
        raise HerdrError("not_installed")
    (ensure or (lambda x: ensure_server(x, api_call=api_call, popen=popen)))(exe)
    label = LABEL.format(pid=int(pid))
    ws = find_workspace(label, exe, api_call)
    if ws is None:
        res = api_call(["workspace", "create", "--label", label, "--cwd", cwd, "--no-focus"], exe)
        ws_id, pane = res["workspace"]["workspace_id"], res["root_pane"]["pane_id"]
        launcher_running = False                         # a launcher outside herdr (plain console): pane 1 is empty
    else:
        ws_id, pane = ws["workspace_id"], first_pane(ws["workspace_id"], exe, api_call)
    tab_id = None
    if launcher_running:
        n = int((ws or {}).get("tab_count") or 1) + 1
        res = api_call(["tab", "create", "--workspace", ws_id, "--label", f"agy {n}", "--cwd", cwd, "--no-focus"],
                       exe)
        pane, tab_id = res["root_pane"]["pane_id"], res["tab"]["tab_id"]
        done = "new_chat"
    else:
        done = "started"
    api_call(["pane", "run", pane, ps_command(cmd)], exe)
    api_call(["workspace", "focus", ws_id], exe)
    if tab_id:
        api_call(["tab", "focus", tab_id], exe)
    if not client_open(state_dir):
        open_client(exe, state_dir, popen)
    return done
