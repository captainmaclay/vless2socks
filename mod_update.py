"""Newer code of a mod that carries traffic (chains, the TUN of applications) - never applied by itself
(13.11.2026: opening "Цепочки" restarted the mod for its newer code and rebuilt all 8 chains, the proxies of every
chain reconnected for ~20 s while they all worked).

mod_host.open_mod only shows such a mod (manifest "carries_traffic"); the mod sees by itself that the code on disk
is newer than the code it runs (is_stale, from its watch thread) and shows UpdateNotice - a line under its header
"the code is updated, the working connections are kept" with "Обновить сейчас". Only that button (after a question)
restarts it: spawn_restart starts the helper `mod_host --mod-restart <id>` detached, the helper sends QUIT, waits
for the port and starts the mod anew (the mod cannot start itself after its own QUIT).
"""

from __future__ import annotations

import subprocess
import tkinter as tk
from typing import Any, Callable, Optional

CHECK_EVERY_S = 10.0           # the watch threads look at the stamp this often


def is_stale(loaded: str, current: Callable[[], str]) -> bool:
    """The code on disk is newer than the one this process loaded ("0" - unknown: never stale)."""
    try:
        now = current()
    except Exception:
        return False
    return bool(loaded) and loaded != "0" and now not in ("", "0") and now != loaded


def spawn_restart(mod_id: str, background: bool = False, popen=subprocess.Popen) -> bool:
    """Start the helper that restarts the mod (detached: it outlives the mod it closes). False - it did not start."""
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


class UpdateNotice:
    """The line "code updated" of a mod window: packed before `before` while the code is stale. A window that
    shows another page (its body hidden) gets it when the body is back (refresh())."""

    def __init__(self, root: tk.Misc, before: tk.Widget, colors: dict, px: Callable[[Any], Any], text: str,
                 button_text: str, on_update: Callable[[], Any], button: Callable[..., Any]) -> None:
        C = colors
        self.before = before
        self.stale = False
        self.frame = tk.Frame(root, bg=C["surface"], highlightthickness=1, highlightbackground=C["peach"])
        self.label = tk.Label(self.frame, text=text, bg=C["surface"], fg=C["peach"], font=("Segoe UI", 9),
                              anchor="w", justify=tk.LEFT)
        self.label.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=px((10, 6)), pady=px(5))
        self.label.bind("<Configure>", lambda e: self.label.configure(wraplength=max(px(160), e.width - px(4))))
        self.button = button(self.frame, button_text, C["peach"], on_update)
        self.button.pack(side=tk.RIGHT, padx=px((4, 8)), pady=px(5))
        self._px = px

    @property
    def shown(self) -> bool:
        return bool(self.frame.winfo_manager())

    def set(self, stale: bool) -> None:
        self.stale = bool(stale)
        self.refresh()

    def refresh(self) -> None:
        if not self.stale:
            self.frame.pack_forget()
            return
        if self.shown:
            return
        try:
            if not self.before.winfo_manager():          # the body is hidden (a page on the window): later
                return
            self.frame.pack(fill=tk.X, padx=self._px(8), pady=self._px((6, 0)), before=self.before)
        except tk.TclError:
            pass


def ask_and_restart(mod_id: str, parent: tk.Misc, title: str, question: str, background: bool,
                    ask: Optional[Callable[[], bool]] = None,
                    spawn: Optional[Callable[..., bool]] = None) -> Optional[bool]:
    """"Обновить сейчас": the question, then the helper. True - the helper started, False - it did not start,
    None - the user said no."""
    if ask is None:
        from tkinter import messagebox
        ask = lambda: messagebox.askyesno(title, question, parent=parent)
    if not ask():
        return None
    return bool((spawn or spawn_restart)(mod_id, background=background))
