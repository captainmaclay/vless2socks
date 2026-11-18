#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Claude Code CLI of a profile inside herdr (SYSTEM_PROFILE_SPEC.md 18.2, 18.11.2026): the CLI badge of a card runs
the profile's {L}_CLI shortcut chain (its Vendor_C_Socket_<port>.bat: IP check, proxy env, CLAUDE_CONFIG_DIR,
claude.exe) in a pane of the same herdr session as agy (agy_herdr.SESSION), so one herdr window holds the agy and
Claude sessions of every profile, each profile in its own workspace "claude-pN".

    open_cli(pid, lnk, state_dir)  - server up, workspace "claude-pN" (created once); the bat goes into a free pane
                                     of that workspace (a shell at its prompt), else into a NEW TAB of it - a second
                                     press while Claude runs opens a new chat of the same profile; the pane's tab and
                                     workspace focused; a client window opened when ours is not open, else the
                                     running window shows it.

herdr not installed / broken -> the caller starts the shortcut as before (os.startfile).
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import agy_herdr as ah

LABEL = "claude-p{pid}"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_SHELL_TITLES = ("powershell.exe", "pwsh.exe", "powershell", "pwsh")
BUSY_GRACE_S = 15.0                                   # a pane we typed into, still without a title, counts as busy
TITLE_LAG_S = 6.0                                     # the bat's title shows 1-2 s after `pane run`
_LOCK = threading.Lock()                              # two clicks at once must not pick the same free pane
_BAT_RE = re.compile(r'/[kc]\s+"?([^"]+?\.(?:bat|cmd))"?\s*$', re.I)


def bat_of_shortcut(lnk: Path, run: Callable[..., Any] = subprocess.run) -> Optional[str]:
    """The .bat a {L}_CLI shortcut runs (`cmd.exe /k "C:\\MyFiles\\Proxy\\Vendor_C_Socket_1327.bat"`), None if the
    shortcut is not of that form (then the caller just starts the shortcut)."""
    path = str(lnk).replace("'", "''")
    ps = (f"$l=(New-Object -ComObject WScript.Shell).CreateShortcut('{path}');"
          "Write-Output $l.TargetPath; Write-Output $l.Arguments")
    try:
        p = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
                creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = [s.strip() for s in (p.stdout or "").splitlines()]
    if len(lines) < 2:
        return None
    target, args = lines[0], lines[1]
    if target.lower().endswith((".bat", ".cmd")):
        return target
    if not target.lower().endswith("cmd.exe"):
        return None
    m = _BAT_RE.search(args)
    return m.group(1) if m else None


def _recent_path(state_dir: Path) -> Path:
    return state_dir / "herdr_claude_panes.json"


def _recent(state_dir: Path) -> dict:
    try:
        return json.loads(_recent_path(state_dir).read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {}


def _mark_recent(state_dir: Path, pane_id: str, now: float) -> None:
    rec = {k: v for k, v in _recent(state_dir).items() if now - float(v) < BUSY_GRACE_S}
    rec[pane_id] = now
    state_dir.mkdir(parents=True, exist_ok=True)
    _recent_path(state_dir).write_text(json.dumps(rec), encoding="utf-8")


def pane_free(pane: dict, recent: dict, now: float) -> bool:
    """A shell at its prompt: no agent detected, the title is the shell's (or none yet), and we did not type a
    command into it in the last BUSY_GRACE_S seconds (the bat's own title appears a moment later)."""
    if pane.get("agent") or pane.get("agent_status") not in (None, "", "unknown", "idle", "done"):
        return False
    title = (pane.get("terminal_title_stripped") or pane.get("terminal_title") or "").strip().lower()
    age = now - float(recent.get(pane.get("pane_id"), 0))
    if title.endswith(_SHELL_TITLES):
        return age > TITLE_LAG_S                      # the bat already ended (e.g. a failed IP check)
    return not title and age >= BUSY_GRACE_S


def open_cli(pid: int, lnk: Path, state_dir: Path, cwd: Optional[str] = None, exe: Optional[str] = None,
             api_call: Callable[..., dict] = ah.api, popen: Callable[..., Any] = subprocess.Popen,
             ensure: Optional[Callable[[str], None]] = None, bat_of: Callable[[Path], Optional[str]] = bat_of_shortcut,
             clock: Callable[[], float] = time.time) -> str:
    """The CLI badge with herdr. Returns "started" (first chat of the profile / a free pane reused) or
    "new_chat" (Claude already runs there: a new tab). HerdrError when herdr cannot do it."""
    exe = exe or ah.herdr_exe()
    if not exe:
        raise ah.HerdrError("not_installed")
    bat = bat_of(lnk)
    if not bat:
        raise ah.HerdrError("no_bat", f"{lnk.name}: не cmd /k <bat>")
    cwd = cwd or str(Path(bat).parent)
    (ensure or (lambda x: ah.ensure_server(x, api_call=api_call, popen=popen)))(exe)
    with _LOCK:
        return _open_locked(pid, bat, cwd, state_dir, exe, api_call, popen, clock)


def _next_chat(ws_id: str, exe: str, api_call: Callable[..., dict]) -> int:
    nums = [1]
    for t in api_call(["tab", "list", "--workspace", ws_id], exe).get("tabs") or []:
        m = re.fullmatch(r"(?:chat-)?(\d+)", str(t.get("label") or ""))
        if m:
            nums.append(int(m.group(1)))
    return max(nums) + 1


def _open_locked(pid: int, bat: str, cwd: str, state_dir: Path, exe: str, api_call: Callable[..., dict],
                 popen: Callable[..., Any], clock: Callable[[], float]) -> str:
    label = LABEL.format(pid=int(pid))
    now = clock()
    ws = ah.find_workspace(label, exe, api_call)
    done = "started"
    if ws is None:
        res = api_call(["workspace", "create", "--label", label, "--cwd", cwd, "--no-focus"], exe)
        ws_id, pane, tab = res["workspace"]["workspace_id"], res["root_pane"]["pane_id"], res["root_pane"]["tab_id"]
    else:
        ws_id = ws["workspace_id"]
        panes = api_call(["pane", "list", "--workspace", ws_id], exe).get("panes") or []
        recent = _recent(state_dir)
        free = next((p for p in panes if pane_free(p, recent, now)), None)
        if free is not None:
            pane, tab = free["pane_id"], free.get("tab_id")
        else:
            n = _next_chat(ws_id, exe, api_call)
            res = api_call(["tab", "create", "--workspace", ws_id, "--cwd", cwd, "--label", f"chat-{n}",
                            "--no-focus"], exe)
            pane, tab = res["root_pane"]["pane_id"], res["tab"]["tab_id"]
            done = "new_chat"
    api_call(["pane", "run", pane, ah.ps_command(["cmd", "/c", bat])], exe)
    _mark_recent(state_dir, pane, now)
    api_call(["workspace", "focus", ws_id], exe)
    if tab:
        try:
            api_call(["tab", "focus", tab], exe)
        except ah.HerdrError:
            pass
    if not ah.client_open(state_dir):
        ah.open_client(exe, state_dir, popen)
    return done
