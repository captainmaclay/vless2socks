"""Mod code staleness detection and detached restart helper (pure Python, no Tkinter)."""

from __future__ import annotations

import subprocess
from typing import Any, Callable, Optional

CHECK_EVERY_S = 10.0


def is_stale(loaded: str, current: Callable[[], str]) -> bool:
    """True when code on disk is newer than the loaded stamp ("0" - unknown: never stale)."""
    try:
        now = current()
    except Exception:
        return False
    return bool(loaded) and loaded != "0" and now not in ("", "0") and now != loaded


def spawn_restart(mod_id: str, background: bool = False, popen=subprocess.Popen) -> bool:
    """Start the detached helper `mod_host --mod-restart <id>` that cleanly restarts the mod."""
    import mod_host
    cmd = mod_host.restart_command(mod_id, background=background)
    kw: dict = {"cwd": str(mod_host.APP_DIR), "close_fds": True}
    try:
        from vless2socks.noconsole import no_window_kwargs
        kw.update(no_window_kwargs())
    except Exception:
        pass
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    if flags:
        kw["creationflags"] = kw.get("creationflags", 0) | flags
    try:
        popen(cmd, **kw)
        return True
    except OSError:
        return False


def ask_and_restart(mod_id: str, parent: Any = None, title: str = "", question: str = "", background: bool = True,
                    ask: Optional[Callable[[], bool]] = None,
                    spawn: Optional[Callable[..., bool]] = None) -> Optional[bool]:
    """Restart the mod via spawn_restart (optionally gated by `ask()`)."""
    if ask is not None and not ask():
        return None
    return bool((spawn or spawn_restart)(mod_id, background=background))
