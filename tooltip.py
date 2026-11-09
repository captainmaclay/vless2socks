"""Hover tooltip for Tk widgets; the text may depend on the widget's state (a callable).

    Tooltip(widget, lambda: "on" if active else "off")

Shown after a short delay below the pointer, hidden on leave / click. Used by the sort toggle of the
Overview and of the Пульт профилей (SYSTEM_PROFILE_SPEC.md 22).
"""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Optional, Union


class Tooltip:
    DELAY_MS = 450

    def __init__(self, widget: tk.Misc, text: Union[str, Callable[[], str]], bg: str = "#11111b",
                 fg: str = "#cdd6f4", border: str = "#45475a"):
        self.widget = widget
        self.text = text
        self.colors = (bg, fg, border)
        self._job: Optional[str] = None
        self._tip: Optional[tk.Toplevel] = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")

    def current_text(self) -> str:
        return self.text() if callable(self.text) else str(self.text)

    def _schedule(self, _e=None) -> None:
        self._cancel()
        self._job = self.widget.after(self.DELAY_MS, self.show)

    def _cancel(self) -> None:
        if self._job is not None:
            try:
                self.widget.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    def show(self) -> None:
        self._job = None
        text = self.current_text()
        if not text or self._tip is not None:
            return
        bg, fg, border = self.colors
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.attributes("-topmost", True)
        frame = tk.Frame(tip, bg=border, padx=1, pady=1)
        frame.pack()
        tk.Label(frame, text=text, bg=bg, fg=fg, font=("Segoe UI", 9), justify=tk.LEFT, wraplength=420,
                 padx=8, pady=4).pack()
        x, y = self.widget.winfo_pointerxy()
        tip.wm_geometry(f"+{x + 12}+{y + 18}")
        self._tip = tip

    def hide(self, _e=None) -> None:
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None


class MenuTips(Tooltip):
    """Tooltips of tk.Menu entries: {entry label: text}; shown next to the pointer while the entry is active
    (<<MenuSelect>>), hidden when another entry is active or the menu closes."""

    def __init__(self, menu: tk.Menu, tips: dict, **kw):
        self.menu = menu
        self.tips = {str(k): v for k, v in tips.items() if v}
        self.label = ""
        super().__init__(menu, "", **kw)
        menu.bind("<<MenuSelect>>", self._select, add="+")
        menu.bind("<Unmap>", self.hide, add="+")

    def entry_tip(self, label: str) -> str:
        tip = self.tips.get(str(label), "")
        return tip() if callable(tip) else str(tip or "")

    def _select(self, _e=None) -> None:
        try:
            idx = self.menu.index("active")
            label = self.menu.entrycget(idx, "label") if idx is not None else ""
        except tk.TclError:
            label = ""
        if label == self.label and self._tip is not None:
            return
        self.hide()
        self.label = str(label or "")
        if self.entry_tip(self.label):
            self._schedule()

    def current_text(self) -> str:
        return self.entry_tip(self.label)
