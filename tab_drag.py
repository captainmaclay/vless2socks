"""Drag and drop with animation for the group tab chips of the Overview (SYSTEM_PROFILE_SPEC.md 8.2).

Press a chip and move it more than THRESHOLD px: it lifts and follows the pointer, the other chips slide
aside (animated) to show where it lands; on release it settles into its slot and the new order is handed
to `on_reorder(keys)` (the GUI saves it and rebuilds the strip). A press without a move stays a click.

The chips may wrap into several lines; while dragging every chip is positioned with place() inside the
container (whose size is frozen for the time of the drag), laid out with the same wrapping rule as the
packed strip: left to right, a new line when the next chip does not fit.
"""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Optional, Sequence

THRESHOLD = 6        # px the pointer has to move before a press becomes a drag
STEP_MS = 15         # animation frame
EASE = 0.35          # share of the remaining distance covered per frame


class ChipReorder:
    def __init__(self, container: tk.Widget, on_reorder: Callable[[list], None], gap: int = 6):
        self.container = container
        self.on_reorder = on_reorder
        self.gap = gap
        self.items: list = []            # [(key, chip)] in the current order
        self._press: Optional[tuple] = None
        self._drag: Optional[dict] = None
        self._anim_job = None

    # ── wiring ──
    def set_items(self, items: Sequence[tuple]) -> None:
        self.items = list(items)
        for key, chip in self.items:
            chip.bind("<ButtonPress-1>", lambda e, k=key: self._on_press(k, e), add="+")
            chip.bind("<B1-Motion>", lambda e, k=key: self._on_motion(k, e), add="+")
            chip.bind("<ButtonRelease-1>", lambda e, k=key: self._on_release(k, e), add="+")

    @property
    def dragging(self) -> bool:
        return self._drag is not None

    # ── layout ──
    def _sizes(self) -> dict:
        return {k: (c.winfo_width() or c.winfo_reqwidth(), c.winfo_height() or c.winfo_reqheight())
                for k, c in self.items}

    def layout(self, order: Sequence, sizes: dict, avail: int) -> dict:
        """key -> (x, y) for `order`, wrapping like the packed strip."""
        pos, x, y = {}, 0, 0
        line_h = max((h for _, h in sizes.values()), default=0)
        for k in order:
            w, _h = sizes[k]
            if x and x + w > avail:
                x, y = 0, y + line_h + self.gap
            pos[k] = (x, y)
            x += w + self.gap
        return pos

    # ── events ──
    def _on_press(self, key, e) -> None:
        self._press = (key, e.x_root, e.y_root)

    def _on_motion(self, key, e) -> None:
        if self._press is None or self._press[0] != key:
            return
        if self._drag is None:
            if abs(e.x_root - self._press[1]) < THRESHOLD and abs(e.y_root - self._press[2]) < THRESHOLD:
                return
            self._start(key, e)
        d = self._drag
        cx = e.x_root - self.container.winfo_rootx() - d["grab"][0]
        cy = e.y_root - self.container.winfo_rooty() - d["grab"][1]
        d["pos"][key] = (cx, cy)
        d["chip"].place_configure(x=int(cx), y=int(cy))
        d["order"] = self._best_order(key, cx, cy)
        targets = self.layout(d["order"], d["sizes"], d["avail"])
        d["targets"] = {k: v for k, v in targets.items() if k != key}
        self._animate()

    def _on_release(self, key, e) -> None:
        self._press = None
        d = self._drag
        if d is None:
            return
        d["targets"] = self.layout(d["order"], d["sizes"], d["avail"])
        d["finish"] = True
        self._animate()

    # ── drag ──
    def _start(self, key, e) -> None:
        cont = self.container
        cont.update_idletasks()
        sizes = self._sizes()
        pos = {}
        for k, c in self.items:
            pos[k] = (c.winfo_rootx() - cont.winfo_rootx(), c.winfo_rooty() - cont.winfo_rooty())
        width, height = cont.winfo_width(), cont.winfo_height()
        # freeze the container: the chips leave their line frames for place()
        cont.pack_propagate(False)
        cont.configure(width=width, height=height)
        for k, c in self.items:
            c.pack_forget()
            c.place(in_=cont, x=pos[k][0], y=pos[k][1])
            c.tk.call("raise", c._w)          # above the (now empty) line frames
        chip = dict(self.items)[key]
        # set now: the chip's own release handler runs before ours and must not open the tab
        chip._drag_moved = True
        chip.tk.call("raise", chip._w)
        try:
            chip.configure(cursor="fleur")
        except tk.TclError:
            pass
        self._drag = {
            "key": key, "chip": chip, "sizes": sizes, "pos": pos, "avail": max(width, 1),
            "grab": (self._press[1] - chip.winfo_rootx(), self._press[2] - chip.winfo_rooty()),
            "order": [k for k, _ in self.items], "targets": {}, "finish": False,
        }

    def _best_order(self, key, cx: float, cy: float) -> list:
        """Where the dragged chip lands: the insertion index whose slot is nearest to the chip now."""
        d = self._drag
        others = [k for k, _ in self.items if k != key]
        w, h = d["sizes"][key]
        best, best_dist = None, None
        for i in range(len(others) + 1):
            order = others[:i] + [key] + others[i:]
            sx, sy = self.layout(order, d["sizes"], d["avail"])[key]
            dist = (sx + w / 2 - (cx + w / 2)) ** 2 + 4 * (sy + h / 2 - (cy + h / 2)) ** 2
            if best_dist is None or dist < best_dist:
                best, best_dist = order, dist
        return best

    def _animate(self) -> None:
        if self._anim_job is not None:
            return
        self._anim_job = self.container.after(STEP_MS, self._step)

    def _step(self) -> None:
        self._anim_job = None
        d = self._drag
        if d is None:
            return
        chips = dict(self.items)
        moving = False
        for k, (tx, ty) in d["targets"].items():
            x, y = d["pos"][k]
            nx, ny = x + (tx - x) * EASE, y + (ty - y) * EASE
            if abs(tx - nx) < 0.6 and abs(ty - ny) < 0.6:
                nx, ny = tx, ty
            else:
                moving = True
            d["pos"][k] = (nx, ny)
            try:
                chips[k].place_configure(x=int(round(nx)), y=int(round(ny)))
            except tk.TclError:
                pass
        if moving:
            self._animate()
        elif d.get("finish"):
            self._finish()

    def _finish(self) -> None:
        d, self._drag = self._drag, None
        try:
            d["chip"].configure(cursor="")
        except tk.TclError:
            pass
        new_order = list(d["order"])
        changed = new_order != [k for k, _ in self.items]
        for _k, c in self.items:
            try:
                c.place_forget()
            except tk.TclError:
                pass
        try:
            self.container.pack_propagate(True)
        except tk.TclError:
            pass
        self.on_reorder(new_order if changed else [k for k, _ in self.items])

    # ── for tests: a whole drag without real pointer events ──
    def simulate(self, key, dx: int, dy: int = 0) -> list:
        chip = dict(self.items)[key]
        x0, y0 = chip.winfo_rootx() + 5, chip.winfo_rooty() + 5
        ev = lambda x, y: type("E", (), {"x_root": x, "y_root": y, "x": 5, "y": 5})()
        self._on_press(key, ev(x0, y0))
        self._on_motion(key, ev(x0 + THRESHOLD + 1, y0))
        self._on_motion(key, ev(x0 + dx, y0 + dy))
        order = list(self._drag["order"])
        self._on_release(key, ev(x0 + dx, y0 + dy))
        while self._drag is not None:            # run the animation to its end
            if self._anim_job is not None:
                self.container.after_cancel(self._anim_job)
                self._anim_job = None
            self._step()
        return order


class NotebookReorder:
    """Drag a ttk.Notebook tab along its row to put it in another place (main tabs and the Моды row).

    Press a tab and move it more than THRESHOLD px: the tab follows the pointer, swapping places with
    the tabs it passes. On release `on_reorder(tab_ids)` gets the new order when it changed.
    A press without a move stays a click: `on_click(tab_id)`.
    """

    def __init__(self, nb, on_reorder: Optional[Callable[[list], None]] = None,
                 on_click: Optional[Callable[[str], None]] = None):
        self.nb = nb
        self.on_reorder = on_reorder
        self.on_click = on_click
        self._press: Optional[dict] = None
        nb.bind("<ButtonPress-1>", self._on_press, add="+")
        nb.bind("<B1-Motion>", self._on_motion, add="+")
        nb.bind("<ButtonRelease-1>", self._on_release, add="+")

    def _tab_at(self, x: int, y: int) -> Optional[int]:
        try:
            idx = self.nb.tk.call(self.nb._w, "identify", "tab", x, y)
        except tk.TclError:
            return None
        return None if str(idx) == "" else int(idx)

    def _on_press(self, e) -> None:
        idx = self._tab_at(e.x, e.y)
        if idx is None:
            self._press = None
            return
        tabs = list(self.nb.tabs())
        self._press = {"x": e.x, "y": e.y, "last_x": e.x, "tab": tabs[idx], "order": tabs, "moved": False}

    def _on_motion(self, e) -> None:
        p = self._press
        if p is None:
            return
        if not p["moved"]:
            if abs(e.x - p["x"]) < THRESHOLD:
                return
            p["moved"] = True
            try:
                self.nb.configure(cursor="fleur")
            except tk.TclError:
                pass
        dx = e.x - p["last_x"]
        p["last_x"] = e.x
        if dx == 0:
            return
        tabs = list(self.nb.tabs())
        try:
            cur = tabs.index(p["tab"])
        except ValueError:
            self._press = None
            return
        target = self._tab_at(e.x, p["y"])          # stay on the tab row whatever the pointer's y
        if target is None:
            if e.x < 0:
                target = 0
            elif e.x > 0 and self._tab_at(max(0, e.x - 1), p["y"]) is None and e.x > self._row_end(p["y"]):
                target = len(tabs) - 1
            else:
                return
        # only move in the direction of the pointer: a wide tab passing a narrow one does not flip back
        if (dx > 0 and target > cur) or (dx < 0 and target < cur):
            self.nb.insert(target, p["tab"])

    def _row_end(self, y: int) -> int:
        """x right after the last tab of the row."""
        tabs = self.nb.tabs()
        if not tabs:
            return 0
        x = 0
        width = self.nb.winfo_width()
        last = len(tabs) - 1
        while x < width and self._tab_at(x, y) != last:
            x += 4
        while x < width and self._tab_at(x, y) == last:
            x += 4
        return x

    def _on_release(self, e) -> None:
        p, self._press = self._press, None
        if p is None:
            return
        if p["moved"]:
            try:
                self.nb.configure(cursor="")
            except tk.TclError:
                pass
            order = list(self.nb.tabs())
            if order != p["order"] and self.on_reorder:
                self.on_reorder(order)
        elif self.on_click and self._tab_at(e.x, e.y) is not None:
            self.on_click(p["tab"])
