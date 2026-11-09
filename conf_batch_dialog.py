"""Window "Пакетное добавление .conf": many WireGuard / AirVPN / AmneziaWG configs at once.

Top: the drop zone (dashed frame; files, folders and .zip dropped anywhere on the window, a click or "Выбрать файлы…"
opens the file dialog). Ctrl+V / <<Paste>> anywhere: files copied in Explorer first, else the clipboard text.
Below: the list - check box, type badge, editable name, type, endpoint, status, remove. Bottom: "Будет добавлено: N".

Reading and duplicates live in conf_batch.py, the drop and the clipboard files in win_files.py; the proxies are created
by the caller: on_add(items) (VlessApp.add_conf_batch). The window never shows a key or a link. It is not modal: the
user goes on dragging from Explorer, and no grab is needed for that.

The class is testable without showing anything: ConfBatchDialog(..., show=False), then add_paths / add_text / paste /
toggle / remove / confirm. WM_DROPFILES gives no hover feedback while dragging over the window (only a real IDropTarget
would): the frame reacts to the mouse pointer and flashes after files are taken.
"""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, ttk
from typing import Any, Callable, Iterable, Optional, Sequence

import conf_batch
import win_files
from entry_clipboard import attach_clipboard_and_context_menu, clipboard_text
from i18n import t
from macui import MacButton, mix, scale_of, ui_family
from tooltip import Tooltip

PASTE_KEYCODE = 86              # Windows VK_V: the same key under the Russian layout (keysym Cyrillic_em)
CONTROL_MASK = 4
FLASH_MS = 450
SIZE = (820, 640)               # design px
MIN_SIZE = (600, 460)
ZONE_HEIGHT = 168
LINK_SCHEMES = ("wireguard://", "wg://", "amneziawg://", "awg://")
#: columns of the list: check box, badge, name, type, endpoint, status, remove
COL_CHECK, COL_BADGE, COL_NAME, COL_TYPE, COL_ENDPOINT, COL_STATUS, COL_REMOVE = range(7)
FIXED_COLS = {COL_CHECK: 30, COL_BADGE: 46, COL_TYPE: 92, COL_REMOVE: 32}
NAME_SHARE, ENDPOINT_SHARE = 0.34, 0.27

PALETTE = {"bg": "#1e1e2e", "surface": "#181825", "overlay": "#313244", "card": "#252538", "text": "#cdd6f4",
           "subtext": "#a6adc8", "muted": "#6c7086", "red": "#f38ba8", "green": "#a6e3a1", "yellow": "#f9e2af",
           "blue": "#89b4fa", "purple": "#cba6f7", "peach": "#fab387", "hover": "#45475a"}


# ── pure logic ──
def type_title(item: Any) -> str:
    """"WireGuard" / "AirVPN" / "AmneziaWG"; "" for an item that could not be read."""
    if getattr(item, "provider", "") == "airvpn":
        return "AirVPN"
    return {"wireguard": "WireGuard", "amneziawg": "AmneziaWG"}.get(getattr(item, "kind", ""), "")


def badge_of(item: Any) -> tuple[str, str]:
    """Text of the type badge and its palette key."""
    if item.error:
        return "!", "red"
    return {"AirVPN": ("AV", "blue"), "AmneziaWG": ("AWG", "purple")}.get(type_title(item), ("WG", "green"))


def status_of(item: Any) -> tuple[str, str]:
    """Status text of a row and its palette key."""
    if item.error:
        return t("cb_status_error", text=" ".join(str(item.error).split())), "red"
    if item.duplicate:
        name = t("cb_in_this_list") if item.duplicate == conf_batch.IN_THIS_LIST else item.duplicate
        return t("cb_status_duplicate", name=name), "yellow"
    return t("cb_status_ready"), "green"


def looks_like_conf(text: str) -> bool:
    """Clipboard text that is a config rather than text meant for the name field."""
    low = str(text or "").strip().lower()
    return "[interface]" in low or low.startswith(LINK_SCHEMES)


def is_paste_key(event: Any) -> bool:
    """Ctrl+V under any layout: the Russian one reports another keysym but the same key code."""
    if not int(event.state or 0) & CONTROL_MASK:
        return False
    return event.keycode == PASTE_KEYCODE or event.keysym in ("v", "V", "Cyrillic_em", "Cyrillic_EM")


def elide(text: str, font: tkfont.Font, width: int) -> str:
    """`text` cut to `width` pixels with an ellipsis."""
    if font.measure(text) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if font.measure(text[:mid].rstrip() + "…") <= width:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + "…"


class _Row:
    """A list item with what the window keeps about it."""

    def __init__(self, win: tk.Misc, item: Any) -> None:
        self.item = item
        self.orig_name = item.name
        self.checked = False
        self.touched = False                # the user set the box himself: a recheck leaves it alone
        self.var = tk.BooleanVar(master=win, value=False)
        self.name_var = tk.StringVar(master=win, value=item.name)
        self.name_var.trace_add("write", self._on_name)
        self.endpoint_lbl: Optional[tk.Label] = None
        self.status_lbl: Optional[tk.Label] = None
        self.status_text = ""

    def _on_name(self, *_a) -> None:
        self.item.name = self.name_var.get()


class ConfBatchDialog:
    """Toplevel over `parent`. `on_add(items)` creates the proxies; `existing()` gives (name, url) of the present ones.
    `result`: the items added, None while open or after cancel."""

    def __init__(self, parent: tk.Misc, on_add: Callable[[list], Any],
                 existing: Callable[[], Iterable[tuple[str, str]]] = lambda: (),
                 colors: Optional[dict] = None, scale: Optional[float] = None, show: bool = True) -> None:
        self.parent = parent
        self.on_add = on_add
        self.existing = existing
        self.C = {**PALETTE, **(colors or {})}
        self.scale = scale if scale is not None else scale_of(parent)
        self.rows: list[_Row] = []
        self.result: Optional[list] = None
        self.zone_hover = False
        self.zone_flash = False
        self._flash_job: Optional[str] = None
        self._fit_job: Optional[str] = None
        self._fit_width = 0
        self._disable_drop: Optional[Callable[[], None]] = None

        w = self.win = tk.Toplevel(parent)
        w.withdraw()
        w.title(t("cb_title"))
        w.configure(bg=self.C["bg"])
        w.transient(parent)
        w.minsize(self.px(MIN_SIZE[0]), self.px(MIN_SIZE[1]))
        width = min(self.px(SIZE[0]), int(w.winfo_screenwidth() * 0.9))
        height = min(self.px(SIZE[1]), int(w.winfo_screenheight() * 0.9))
        w.geometry(f"{width}x{height}")
        w.protocol("WM_DELETE_WINDOW", self.cancel)
        family = ui_family(w)
        self.f_title = tkfont.Font(root=w, family=family, size=13, weight="bold")
        self.f_hint = tkfont.Font(root=w, family=family, size=9)
        self.f_cell = tkfont.Font(root=w, family=family, size=9)
        self.f_head = tkfont.Font(root=w, family=family, size=8, weight="bold")
        self.f_badge = tkfont.Font(root=w, family=family, size=8, weight="bold")
        self._build()
        self._bind_paste()
        w.bind("<Escape>", lambda e: self.cancel())
        w.bind("<MouseWheel>", self._on_wheel)
        self.render()
        if show:
            self.show()

    def px(self, v: float) -> int:
        return int(round(v * self.scale))

    # ── layout ──
    def _build(self) -> None:
        w, C = self.win, self.C
        bg = C["bg"]
        footer = tk.Frame(w, bg=C["surface"])
        footer.pack(side=tk.BOTTOM, fill=tk.X)
        self.lbl_count = tk.Label(footer, text="", bg=C["surface"], fg=C["text"], font=self.f_cell)
        self.lbl_count.pack(side=tk.LEFT, padx=self.px(14), pady=self.px(10))
        self.btn_cancel = MacButton(footer, text=t("btn_cancel"), variant="secondary", command=self.cancel)
        self.btn_cancel.pack(side=tk.RIGHT, padx=(self.px(6), self.px(14)), pady=self.px(10))
        self.btn_add = MacButton(footer, text=t("cb_add"), variant="success", command=self.confirm,
                                 width_labels=(t("btn_cancel"),))
        self.btn_add.pack(side=tk.RIGHT, pady=self.px(10))

        self.zone = tk.Canvas(w, bg=bg, height=self.px(ZONE_HEIGHT), highlightthickness=0, bd=0, cursor="hand2")
        self.zone.pack(fill=tk.X, padx=self.px(14), pady=(self.px(14), self.px(4)))
        self.btn_pick = MacButton(self.zone, text=t("cb_pick_files"), variant="primary", command=self.pick_files, bg=bg)
        self._zone_btn = self.zone.create_window(0, 0, window=self.btn_pick, anchor="n", tags="content")
        self.zone.bind("<Configure>", lambda e: self.draw_zone())
        self.zone.bind("<Button-1>", lambda e: self.pick_files())
        for widget in (self.zone, self.btn_pick):
            widget.bind("<Enter>", lambda e: self._set_hover(True), add="+")
            widget.bind("<Leave>", lambda e: self._set_hover(False), add="+")

        self.lbl_status = tk.Label(w, text="", bg=bg, fg=C["subtext"], font=self.f_cell, anchor="w")
        self.lbl_status.pack(fill=tk.X, padx=self.px(16))

        body = tk.Frame(w, bg=bg)
        body.pack(fill=tk.BOTH, expand=True, padx=(self.px(14), self.px(6)), pady=(self.px(2), self.px(8)))
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, minsize=self.px(18))    # kept while the scrollbar is hidden: the columns stay put
        body.rowconfigure(1, weight=1)
        self.head = tk.Frame(body, bg=bg)
        self.head.grid(row=0, column=0, sticky="ew")
        for col, key in ((COL_NAME, "cb_col_name"), (COL_TYPE, "cb_col_type"), (COL_ENDPOINT, "cb_col_endpoint"),
                         (COL_STATUS, "cb_col_status")):
            tk.Label(self.head, text=t(key), bg=bg, fg=C["muted"], font=self.f_head, anchor="w").grid(
                row=0, column=col, sticky="w", padx=(self.px(2), 0), pady=(0, self.px(2)))
        self.canvas = tk.Canvas(body, bg=bg, highlightthickness=0, bd=0)
        self.canvas.is_scroll_host = True       # tests/layout_audit: its content may run past the bottom
        self.scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._on_scroll)
        self.canvas.grid(row=1, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, rowspan=2, sticky="ns")
        self.list = tk.Frame(self.canvas, bg=bg)
        self._list_item = self.canvas.create_window(0, 0, window=self.list, anchor="nw")
        self.list.bind("<Configure>", lambda e: self._update_scrollregion())
        self.canvas.bind("<Configure>", self._on_canvas_size)

    def draw_zone(self) -> None:
        """The dashed frame, the arrow-into-tray icon, the two texts and the button, centered."""
        c, C = self.zone, self.C
        c.delete("frame")
        c.delete("drawn")
        width = max(c.winfo_width(), self.px(MIN_SIZE[0] - 28)) if c.winfo_width() > 1 else self.px(SIZE[0] - 28)
        height = c.winfo_height() if c.winfo_height() > 1 else self.px(ZONE_HEIGHT)
        color = C["green"] if self.zone_flash else (C["blue"] if self.zone_hover else C["muted"])
        tint = 0.16 if self.zone_flash else (0.08 if self.zone_hover else 0.0)
        edge = self.px(2)
        self.zone_rect = c.create_rectangle(
            edge, edge, width - edge, height - edge, outline=color, width=edge, dash=(6, 4),
            fill=mix(C["bg"], color, tint), tags="frame")

        mid, size, y = width / 2, self.px(30), self.px(0)
        line = dict(fill=color, width=self.px(2.5), capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=("drawn", "content"))
        c.create_line(mid, y, mid, y + size * 0.62, **line)                                   # arrow
        c.create_line(mid - size * 0.24, y + size * 0.38, mid, y + size * 0.64, mid + size * 0.24, y + size * 0.38, **line)
        c.create_line(mid - size * 0.5, y + size * 0.6, mid - size * 0.5, y + size * 0.92,    # tray
                      mid + size * 0.5, y + size * 0.92, mid + size * 0.5, y + size * 0.6, **line)
        y += size + self.px(6)
        title = c.create_text(mid, y, text=t("cb_drop_title"), font=self.f_title, fill=C["text"], anchor="n",
                              tags=("drawn", "content"))
        y = c.bbox(title)[3] + self.px(3)
        hint = c.create_text(mid, y, text=t("cb_drop_hint"), font=self.f_hint, fill=C["subtext"], anchor="n",
                             justify=tk.CENTER, width=width - self.px(36), tags=("drawn", "content"))
        y = c.bbox(hint)[3] + self.px(8)
        c.coords(self._zone_btn, mid, y)
        bottom = y + self.btn_pick.req_size()[1]
        c.move("content", 0, max(self.px(6), (height - bottom) / 2))

    def _set_hover(self, on: bool) -> None:
        self.zone_hover = on
        self.draw_zone()

    def flash(self) -> None:
        """Files were taken: the zone lights up for a moment."""
        self.zone_flash = True
        self.draw_zone()
        if self._flash_job is not None:
            self.win.after_cancel(self._flash_job)
        self._flash_job = self.win.after(FLASH_MS, self._flash_end)

    def _flash_end(self) -> None:
        self._flash_job = None
        self.zone_flash = False
        self.draw_zone()

    def set_status(self, text: str, color: str = "subtext") -> None:
        self.lbl_status.configure(text=text, fg=self.C[color])

    # ── taking files and text ──
    def add_paths(self, paths: Sequence[str]) -> None:
        """Files, folders, .zip: dropped, picked or copied in Explorer."""
        paths = list(paths or [])
        if paths:
            self._take(lambda: conf_batch.read_paths(paths))

    def add_text(self, text: str) -> None:
        self._take(lambda: conf_batch.read_text(text))

    def _take(self, read: Callable[[], list]) -> None:
        try:
            items = list(read())
        except Exception as err:
            self.set_status(t("cb_read_failed", err=err), "red")
            return
        if not items:
            self.set_status(t("cb_nothing_found"), "yellow")
            return
        self.rows.extend(_Row(self.win, item) for item in items)    # a repeated file also goes to the end
        self._recheck()
        self.render()
        bad = sum(1 for item in items if item.error)
        self.set_status(t("cb_taken_bad", n=len(items), bad=bad) if bad else t("cb_taken", n=len(items)),
                        "yellow" if bad else "subtext")
        self.flash()

    def _recheck(self) -> None:
        """Duplicates over the whole list; boxes the user has not set follow them."""
        marked = conf_batch.mark_duplicates([row.item for row in self.rows], self.existing())
        for row, item in zip(self.rows, marked):
            row.item = item
            if item.error:
                row.checked = False
            elif not row.touched:
                row.checked = not item.duplicate
            row.var.set(row.checked)

    def pick_files(self) -> None:
        paths = filedialog.askopenfilenames(
            parent=self.win, title=t("cb_title"),
            filetypes=[(t("cb_filetype"), "*.conf *.zip"), (t("cb_filetype_all"), "*.*")])
        self.add_paths(paths)

    # ── clipboard ──
    def _bind_paste(self) -> None:
        self.win.bind("<Control-KeyPress>", self._on_ctrl_key)
        self.win.bind("<<Paste>>", self._on_paste_event)
        # first in the bindtags of the name fields: files or a config go to the list, plain text to the field
        self._entry_tag = f"ConfBatchPaste{id(self)}"
        self.win.bind_class(self._entry_tag, "<Control-KeyPress>", self._on_entry_ctrl_key)
        self.win.bind_class(self._entry_tag, "<<Paste>>", lambda e: self._entry_paste())

    def _on_ctrl_key(self, event) -> Optional[str]:
        return self._on_paste_event(event) if is_paste_key(event) else None

    def _on_paste_event(self, event) -> Optional[str]:
        if isinstance(event.widget, tk.Entry):      # the field has already taken it
            return None
        self.paste()
        return "break"

    def _on_entry_ctrl_key(self, event) -> Optional[str]:
        return self._entry_paste() if is_paste_key(event) else None

    def _entry_paste(self) -> Optional[str]:
        if self._clipboard_files() or looks_like_conf(self._clipboard_text()):
            self.paste()
            return "break"
        return None

    def _clipboard_files(self) -> list[str]:
        try:
            return list(win_files.clipboard_files())
        except Exception:
            return []

    def _clipboard_text(self) -> str:
        try:
            return clipboard_text(self.win)
        except tk.TclError:                         # empty, or nothing that is text
            return ""

    def paste(self) -> None:
        """Files copied in Explorer first, else the clipboard text; nothing: a hint in the status line."""
        files = self._clipboard_files()
        if files:
            self.add_paths(files)
            return
        text = self._clipboard_text()
        if text.strip():
            self.add_text(text)
        else:
            self.set_status(t("cb_paste_empty"), "yellow")

    # ── list ──
    def render(self) -> None:
        for child in self.list.winfo_children():
            child.destroy()
        if self.rows:
            self.head.grid()
            for index, row in enumerate(self.rows):
                self._build_row(index, row)
        else:
            self.head.grid_remove()
            tk.Label(self.list, text=t("cb_empty"), bg=self.C["bg"], fg=self.C["muted"], font=self.f_cell).grid(
                row=0, column=0, columnspan=7, sticky="w", padx=self.px(4), pady=self.px(10))
        self._fit(force=True)
        self.update_count()

    def _build_row(self, index: int, row: _Row) -> None:
        C, bg = self.C, self.C["bg"]
        item = row.item
        gap = (self.px(2), self.px(2))
        check = tk.Checkbutton(self.list, variable=row.var, command=lambda: self.toggle(self.rows.index(row)),
                               bg=bg, activebackground=bg, selectcolor=C["overlay"], fg=C["text"], bd=0,
                               highlightthickness=0, state=tk.DISABLED if item.error else tk.NORMAL)
        check.grid(row=index, column=COL_CHECK, pady=gap)
        text, color = badge_of(item)
        tk.Label(self.list, text=text, bg=mix(bg, C[color], 0.22), fg=C[color], font=self.f_badge,
                 padx=self.px(4)).grid(row=index, column=COL_BADGE, sticky="w", pady=gap)
        entry = tk.Entry(self.list, textvariable=row.name_var, width=1, font=self.f_cell, bg=C["overlay"], fg=C["text"],
                         insertbackground=C["text"], disabledbackground=bg, disabledforeground=C["subtext"],
                         relief=tk.FLAT, bd=self.px(2), state=tk.DISABLED if item.error else tk.NORMAL)
        entry.grid(row=index, column=COL_NAME, sticky="ew", pady=gap)
        attach_clipboard_and_context_menu(entry, {"overlay": C["overlay"], "text": C["text"], "hover": C["hover"]})
        entry.bindtags((self._entry_tag,) + entry.bindtags())
        tk.Label(self.list, text=type_title(item), bg=bg, fg=C["subtext"], font=self.f_cell, anchor="w").grid(
            row=index, column=COL_TYPE, sticky="w", padx=(self.px(4), 0), pady=gap)
        row.endpoint_lbl = tk.Label(self.list, text="", bg=bg, fg=C["subtext"], font=self.f_cell, anchor="w")
        row.endpoint_lbl.grid(row=index, column=COL_ENDPOINT, sticky="w", padx=(self.px(4), 0), pady=gap)
        Tooltip(row.endpoint_lbl, lambda: row.item.endpoint)
        row.status_text, color = status_of(item)
        row.status_lbl = tk.Label(self.list, text="", bg=bg, fg=C[color], font=self.f_cell, anchor="w")
        row.status_lbl.grid(row=index, column=COL_STATUS, sticky="w", padx=(self.px(4), 0), pady=gap)
        Tooltip(row.status_lbl, lambda: row.status_text)
        remove = tk.Label(self.list, text="✕", bg=bg, fg=C["muted"], font=self.f_cell, cursor="hand2",
                          padx=self.px(4))
        remove.grid(row=index, column=COL_REMOVE, sticky="e", pady=gap)
        remove.bind("<Button-1>", lambda e: self.remove(self.rows.index(row)))
        remove.bind("<Enter>", lambda e: remove.configure(fg=C["red"]))
        remove.bind("<Leave>", lambda e: remove.configure(fg=C["muted"]))
        Tooltip(remove, lambda: t("cb_remove_tip"))

    def _on_canvas_size(self, event) -> None:
        self.canvas.itemconfigure(self._list_item, width=event.width)
        if self._fit_job is None:
            self._fit_job = self.win.after_idle(self._fit)
        self._update_scrollregion()

    def _fit(self, force: bool = False) -> None:
        """Column widths from the width of the list; long endpoints and statuses are cut (full text in the tip)."""
        self._fit_job = None
        width = self.canvas.winfo_width()
        if width <= 1:
            width = self.px(SIZE[0] - 44)
        if width == self._fit_width and not force:
            return
        self._fit_width = width
        fixed = {col: self.px(v) for col, v in FIXED_COLS.items()}
        flex = max(width - sum(fixed.values()), self.px(240))
        cols = {**fixed, COL_NAME: int(flex * NAME_SHARE), COL_ENDPOINT: int(flex * ENDPOINT_SHARE)}
        cols[COL_STATUS] = flex - cols[COL_NAME] - cols[COL_ENDPOINT]
        for frame in (self.head, self.list):
            for col, size in cols.items():
                frame.columnconfigure(col, minsize=size)
        pad = self.px(8)
        for row in self.rows:
            if row.status_lbl is not None and row.status_lbl.winfo_exists():
                row.endpoint_lbl.configure(text=elide(row.item.endpoint, self.f_cell, cols[COL_ENDPOINT] - pad))
                row.status_lbl.configure(text=elide(row.status_text, self.f_cell, cols[COL_STATUS] - pad))

    def _update_scrollregion(self) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all") or (0, 0, 0, 0))

    def _on_scroll(self, first: str, last: str) -> None:
        self.scrollbar.set(first, last)
        if float(first) <= 0.0 and float(last) >= 1.0:
            self.scrollbar.grid_remove()
        else:
            self.scrollbar.grid()

    def _on_wheel(self, event) -> None:
        if self.canvas.yview() != (0.0, 1.0):       # a short list does not move
            self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def toggle(self, index: int) -> None:
        row = self.rows[index]
        if not row.item.error:
            row.checked = not row.checked
            row.touched = True
        row.var.set(row.checked)
        self.update_count()

    def remove(self, index: int) -> None:
        del self.rows[index]
        self._recheck()                             # its twin is no longer a duplicate
        self.render()

    def chosen(self) -> list:
        return [row.item for row in self.rows if row.checked and not row.item.error]

    def update_count(self) -> None:
        n = len(self.chosen())
        self.lbl_count.configure(text=t("cb_count", n=n))
        self.btn_add.configure(state=tk.NORMAL if n else tk.DISABLED)

    # ── result ──
    def confirm(self) -> None:
        for row in self.rows:                       # an emptied name falls back to the one from the file
            row.item.name = row.item.name.strip() or row.orig_name
        items = self.chosen()
        if not items:
            return
        try:
            self.on_add(items)
        except Exception as err:                    # e.g. no free ports: nothing was created, the list stays
            self.set_status(t("cb_add_failed", err=err), "red")
            return
        self.result = items
        self._close()

    def cancel(self) -> None:
        self.result = None
        self._close()

    def alive(self) -> bool:
        try:
            return bool(self.win.winfo_exists())
        except tk.TclError:
            return False

    def _close(self) -> None:
        if self._disable_drop is not None:
            try:
                self._disable_drop()
            except Exception:
                pass
            self._disable_drop = None
        for job in (self._flash_job, self._fit_job):
            if job is not None:
                try:
                    self.win.after_cancel(job)
                except tk.TclError:
                    pass
        self._flash_job = self._fit_job = None
        try:
            self.win.destroy()
        except tk.TclError:
            pass

    # ── on screen ──
    def enable_drop(self) -> None:
        """Files dropped anywhere on the window; an error only costs the drop, the rest of the window works."""
        try:
            self._disable_drop = win_files.enable_drop(self.win, self.add_paths)
        except Exception as err:
            self.set_status(t("cb_drop_failed", err=err), "yellow")

    def show(self) -> None:
        w = self.win
        w.update_idletasks()
        try:
            parent = self.parent
            x = parent.winfo_rootx() + (parent.winfo_width() - w.winfo_reqwidth()) // 2
            y = parent.winfo_rooty() + self.px(30)
            w.geometry(f"+{max(0, x)}+{max(0, y)}")
        except tk.TclError:
            pass
        w.deiconify()
        self.enable_drop()
        self.raise_window()

    def raise_window(self) -> None:
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()
