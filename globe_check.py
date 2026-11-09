"""Manual reachability check by a click on a globe (decision of the user 08.11.2026), shared by the host and the mods.

Behaviour everywhere in vless2socks: a click on a globe starts a check; while it runs a wheel (an arc) turns around
the globe; then the globe is green when the check passed, or red for FAIL_MS (2 s) and then gray again.

Two ways to show it:
- `GlobeCanvas` - a small canvas with the globe and the wheel; a drop-in for the `tk.Label(text="🌐")` globes
  (`config(fg=...)` / `cget("fg")` work as on a Label).
- `CanvasSpinner` - the wheel on an EXISTING canvas around a globe drawn there (the Overview cards).

`run_check(anchor, check, show, ...)` - the common flow: `check()` runs in a thread (never on the Tk thread),
`show(state)` is called on the Tk thread with "checking", then "ok" or "fail", and after FAIL_MS "idle" when it
failed. One check per key at a time (a second click while it runs is ignored).

Pure Tk + threading; no gui / mods import. Colors are passed in (each window has its palette).
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Hashable, Optional

GLOBE = "🌐"
FAIL_MS = 2000                     # red after a failed check, then gray again
FRAME_MS = 60                      # wheel animation step
ARC_EXTENT = 100                   # degrees of the turning arc
STEP_DEG = 24

STATES = ("idle", "checking", "ok", "fail")

_running: set = set()
_lock = threading.Lock()


def busy(key: Hashable) -> bool:
    with _lock:
        return key in _running


def run_check(anchor, check: Callable[[], Any], show: Callable[[str], None], key: Hashable = None,
              done: Optional[Callable[[bool], None]] = None, fail_ms: int = FAIL_MS,
              thread: Optional[Callable[[Callable[[], None]], None]] = None) -> bool:
    """Start a manual check. `anchor` - any Tk widget (for `after`); `check()` -> truthy when reachable (an exception
    counts as a failure); `show(state)` on the Tk thread: "checking" at once, then "ok" / "fail", and "idle"
    `fail_ms` after a failure. `done(ok)` on the Tk thread after "ok" / "fail". `thread(fn)` - how to run `check`
    (tests run it inline). False: a check with this key is running already (nothing done)."""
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
        except Exception:            # the window is gone
            with _lock:
                _running.discard(key)

    if thread is not None:
        thread(work)
    else:
        threading.Thread(target=work, name="globe-check", daemon=True).start()
    return True


def color_of(state: str, colors: dict, idle: str = "") -> str:
    """The globe color of a state: ok - colors["green"], fail - colors["red"], checking / idle - `idle` (the color the
    globe had before: gray or green from the last automatic check), else colors["muted"]."""
    if state == "ok":
        return colors.get("green", "#a6e3a1")
    if state == "fail":
        return colors.get("red", "#f38ba8")
    return idle or colors.get("muted", "#6c7086")


class CanvasSpinner:
    """The turning wheel around a point of an existing canvas (cx, cy, radius r)."""

    def __init__(self, canvas, cx: float, cy: float, r: float, color: str = "#89b4fa", width: float = 2.0,
                 tag: str = "") -> None:
        self.cv, self.cx, self.cy, self.r = canvas, cx, cy, r
        self.color, self.width = color, width
        self.tag = tag or f"spin{id(self)}"
        self.angle = 0
        self.item = None
        self._job = None

    @property
    def running(self) -> bool:
        return self.item is not None

    def move(self, cx: float, cy: float, r: Optional[float] = None) -> None:
        self.cx, self.cy = cx, cy
        if r is not None:
            self.r = r
        if self.item is not None:
            self.cv.coords(self.item, cx - self.r, cy - self.r, cx + self.r, cy + self.r)

    def start(self) -> None:
        if self.item is not None:
            return
        r = self.r
        self.item = self.cv.create_arc(self.cx - r, self.cy - r, self.cx + r, self.cy + r, start=self.angle,
                                       extent=ARC_EXTENT, style="arc", outline=self.color, width=self.width,
                                       tags=(self.tag,))
        self._tick()

    def _tick(self) -> None:
        if self.item is None:
            return
        self.angle = (self.angle - STEP_DEG) % 360
        try:
            self.cv.itemconfigure(self.item, start=self.angle)
            self._job = self.cv.after(FRAME_MS, self._tick)
        except Exception:
            self.item = None

    def stop(self) -> None:
        if self._job is not None:
            try:
                self.cv.after_cancel(self._job)
            except Exception:
                pass
            self._job = None
        if self.item is not None:
            try:
                self.cv.delete(self.item)
            except Exception:
                pass
            self.item = None


def _tk():
    import tkinter
    return tkinter


class GlobeCanvas:
    """A globe with its own wheel: a small canvas that behaves like the old `tk.Label(text="🌐", fg=...)`.

    `GlobeCanvas(master, bg=..., fg=..., font=(...), spin_color=..., on_click=fn)`; `.widget` is the canvas (pack /
    grid it, or use `.pack()` / `.grid()` / `.place()` here); `config(fg=...)`, `cget("fg")`, `bind(...)`.
    `show(state, colors, idle)` applies a run_check state (wheel on "checking")."""

    def __init__(self, master, *, bg: str, fg: str, font=("Segoe UI Emoji", 10), spin_color: str = "#89b4fa",
                 on_click: Optional[Callable[[], None]] = None, cursor: str = "hand2", pad: int = 3,
                 ring_color: str = "#45475a") -> None:
        tk = _tk()
        import tkinter.font as tkfont
        self.font = font
        f = tkfont.Font(font=font)
        w = max(f.measure(GLOBE), f.metrics("linespace"))
        self.size = w + 2 * pad + 4
        self.widget = tk.Canvas(master, width=self.size, height=self.size, bg=bg, highlightthickness=0, bd=0,
                                cursor=cursor if on_click else "")
        c = self.size / 2
        # the visible globe is ~30% smaller than the glyph width: the wheel hugs it, a faint full ring under the
        # arc keeps a partial arc from looking off-center (same as the Overview cards)
        r = min(c - 1.5, 0.36 * f.measure(GLOBE) + 3)
        self.ring = self.widget.create_oval(c - r, c - r, c + r, c + r, outline="", width=1)
        self.ring_color = ring_color
        self.text = self.widget.create_text(c, c, text=GLOBE, font=font, fill=fg)
        self.spinner = CanvasSpinner(self.widget, c, c, r, color=spin_color, width=2)
        self._fg = fg
        # the canvas destroyed with the wheel turning (a redraw of the window): no "invalid command" of the timer
        self.widget.bind("<Destroy>", lambda _e: self.spinner.stop(), add="+")
        if on_click is not None:
            self.widget.bind("<Button-1>", lambda _e: on_click())

    # Label-like
    def config(self, **kw) -> None:
        if "fg" in kw:
            self._fg = kw.pop("fg")
            self.widget.itemconfigure(self.text, fill=self._fg)
        if "bg" in kw:
            self.widget.configure(bg=kw.pop("bg"))
        if "cursor" in kw:
            self.widget.configure(cursor=kw.pop("cursor"))
        if kw:
            self.widget.configure(**kw)

    configure = config

    def cget(self, key: str):
        if key in ("fg", "foreground"):
            return self._fg
        return self.widget.cget(key)

    def bind(self, *a, **kw):
        return self.widget.bind(*a, **kw)

    def pack(self, *a, **kw):
        return self.widget.pack(*a, **kw)

    def grid(self, *a, **kw):
        return self.widget.grid(*a, **kw)

    def place(self, *a, **kw):
        return self.widget.place(*a, **kw)

    def after(self, *a, **kw):
        return self.widget.after(*a, **kw)

    def destroy(self) -> None:
        self.spinner.stop()
        self.widget.destroy()

    def winfo_exists(self) -> bool:
        try:
            return bool(self.widget.winfo_exists())
        except Exception:
            return False

    def show(self, state: str, colors: dict, idle: str = "") -> None:
        if state == "checking":
            self.widget.itemconfigure(self.ring, outline=self.ring_color)
            self.spinner.start()
        else:
            self.spinner.stop()
            self.widget.itemconfigure(self.ring, outline="")
        self.config(fg=color_of(state, colors, idle))
