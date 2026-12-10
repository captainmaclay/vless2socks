"""Manual reachability check runner (pure Python, no Tkinter)."""

from __future__ import annotations

import threading
from typing import Any, Callable, Hashable, Optional

GLOBE = "🌐"
FAIL_MS = 2000
STATES = ("idle", "checking", "ok", "fail")

_running: set = set()
_lock = threading.Lock()


def busy(key: Hashable) -> bool:
    with _lock:
        return key in _running


def run_check(anchor, check: Callable[[], Any], show: Callable[[str], None], key: Hashable = None,
              done: Optional[Callable[[bool], None]] = None, fail_ms: int = FAIL_MS,
              thread: Optional[Callable[[Callable[[], None]], None]] = None) -> bool:
    """Start a manual reachability check on a worker thread and deliver state transitions via anchor.after."""
    key = key if key is not None else id(anchor)
    with _lock:
        if key in _running:
            return False
        _running.add(key)
    show("checking")

    def finish(ok: bool) -> None:
        with _lock:
            _running.discard(key)
        try:
            show("ok" if ok else "fail")
        finally:
            if done is not None:
                done(ok)
        if not ok:
            try:
                anchor.after(fail_ms, lambda: show("idle"))
            except Exception:
                pass

    def work() -> None:
        try:
            ok = bool(check())
        except Exception:
            ok = False
        try:
            anchor.after(0, lambda: finish(ok))
        except Exception:
            with _lock:
                _running.discard(key)

    if thread is not None:
        thread(work)
    else:
        threading.Thread(target=work, name="globe-check", daemon=True).start()
    return True


def color_of(state: str, colors: dict, idle: str = "") -> str:
    if state == "ok":
        return colors.get("green", "#a6e3a1")
    if state == "fail":
        return colors.get("red", "#f38ba8")
    return idle or colors.get("muted", "#6c7086")
