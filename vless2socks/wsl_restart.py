"""Clean WSL restart - one implementation for the main GUI (RestartServices) and the profiles console.

Steps (the main GUI's order, 04.11.2026 also used by the console's WSL-Restart button):
1. Query running distros.
2. ``wsl --terminate <distro>`` for each - drops hung GUI/X11 apps (Claude Desktop / Electron),
   after which ``--shutdown`` does not get stuck on them.
3. ``wsl --shutdown`` - the WSL 2 VM and WSLg. A hung WSLg can keep it busy for longer than
   the timeout; then ``wsl --shutdown --force`` (WSL 2.5+). A timeout is not a failure by itself:
   the VM is often down a few seconds later, so step 4 decides.
4. Wait until nothing is Running.
5. Wake-up: start the distro that was running (or the default one) - WSLg comes up with it.

``run`` / ``sleep`` are looked up at call time, so tests can patch ``subprocess.run``.
"""

from __future__ import annotations

import subprocess
import sys
import time
from typing import Callable, Optional

__all__ = ["restart_wsl", "running_distros"]

SHUTDOWN_TIMEOUT = 30
FORCE_TIMEOUT = 30
STOP_WAIT_SEC = 15
WAKE_TIMEOUT = 60


def _decode(out) -> str:
    if isinstance(out, str):
        return out
    if hasattr(out, "decode"):                        # bytes (UTF-16LE from wsl.exe)
        return out.decode("utf-16le", errors="replace").replace("\x00", "")
    return ""


def running_distros(text: str) -> list[str]:
    """Names of Running distros from ``wsl --list --verbose`` (with or without the default '*')."""
    names: list[str] = []
    for line in text.strip().splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 3 and parts[0] == "*" and parts[2] == "Running":
            names.append(parts[1])
        elif len(parts) >= 2 and parts[1] == "Running":
            name = parts[0].lstrip("*").strip()
            if name:
                names.append(name)
    return names


def restart_wsl(run: Optional[Callable] = None, sleep: Optional[Callable] = None,
                log: Callable[[str], None] = lambda s: None) -> tuple[bool, str]:
    """Restart WSL; (ok, message). The message for success is "WSL successfully restarted"."""
    if sys.platform != "win32":
        return False, "WSL restart is only available on Windows"
    run = run or subprocess.run
    sleep = sleep or time.sleep
    kw = {"capture_output": True, "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}

    def listing() -> Optional[str]:
        try:
            return _decode(run(["wsl.exe", "--list", "--verbose"], timeout=5, **kw).stdout)
        except Exception:
            return None

    try:
        # 1-2. running distros, terminated one by one
        was_running = running_distros(listing() or "")
        for distro in was_running:
            log(f"terminate {distro}")
            try:
                run(["wsl.exe", "--terminate", distro], timeout=10, **kw)
            except Exception:
                pass

        # 3. shutdown; on a timeout - force
        log("shutdown")
        try:
            run(["wsl.exe", "--shutdown"], timeout=SHUTDOWN_TIMEOUT, **kw)
        except subprocess.TimeoutExpired:
            log("shutdown timed out, --force")
            try:
                run(["wsl.exe", "--shutdown", "--force"], timeout=FORCE_TIMEOUT, **kw)
            except subprocess.TimeoutExpired:
                pass                                   # step 4 decides whether WSL is down

        # 4. until nothing runs
        stopped = False
        for _ in range(int(STOP_WAIT_SEC / 0.5)):
            text = listing()
            if text is not None and "Running" not in text:
                stopped = True
                break
            sleep(0.5)
        if not stopped:
            return False, "WSL restart failed: WSL did not stop (wsl --shutdown)"

        # 5. wake-up
        wake = ["wsl.exe", "-d", was_running[0], "-e", "/bin/true"] if was_running else ["wsl.exe", "-e", "/bin/true"]
        log("wake-up")
        run(wake, timeout=WAKE_TIMEOUT, **kw)
        return True, "WSL successfully restarted"
    except Exception as e:
        return False, f"WSL restart failed: {e}"
