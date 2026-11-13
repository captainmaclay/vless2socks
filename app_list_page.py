"""The page "Приложения цепочки" (13.11.2026): the programs that go through one chain, on the whole window of the mod
"apps" or "chains" - opened by "+ App.exe" of a chain, closed by the back arrow at the top left (back to the view
the user came from).

Three parts, the logic apart from the drawing:
- rows_of(apps_data, cid) -> [AppRow]: pure (apps_model data -> what a row shows), no Tk;
- PageHost(root): push(frame) hides what the window shows (its packed children, in order) and puts the page on the
  whole window; pop() destroys the page and packs the children back as they were;
- AppListPage: the page itself in the style of macui (macOS grouped list): a header with "‹ <back>" and "+ App.exe",
  the title, then ONE canvas with a rounded inset group - a row per program: a rounded letter avatar, the name, the
  .exe and the instance, the path (middle-ellipsized to the width), "Папка" and "Отвязать" pills, separators.
  One canvas, no frame per row: scrolling stays smooth with any number of rows; a path that arrives later (the
  resolver runs in threads, app_paths.PathResolver) changes ONE text item (set_path), nothing is rebuilt.
Nothing here waits: the owner resolves the paths in threads and calls set_path from its Tk queue.
"""

from __future__ import annotations

import hashlib
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass, replace
from typing import Any, Callable, Optional

import macui

# path states of a row
SEARCHING = "searching"
FOUND = "found"
MISSING = "missing"            # a stored path whose file is gone
UNKNOWN = "unknown"            # nothing found

ROW_H = 60
SIDE = 16                      # the group's margin from the window sides
AVATAR = 34
RADIUS = 12                    # the group's corners
AVATAR_COLORS = ("blue", "peach", "teal", "purple", "green", "yellow", "red")

TEXTS_RU = {
    "title": "Приложения цепочки",
    "add": "+ App.exe",
    "empty": "К этой цепочке не прикреплено ни одной программы",
    "empty_hint": "Нажмите \"+ App.exe\" - программа пойдёт через цепочку в TUN",
    "searching": "ищу путь…",
    "unknown": "путь не найден - программа не запущена и не найдена в обычных папках",
    "missing": "файл не найден: {path}",
    "reveal": "Папка",
    "detach": "Отвязать",
    "reveal_tip": "Показать файл в Проводнике",
    "detach_tip": "Программа больше не идёт через эту цепочку (в \"Приложениях\" она остаётся)",
    "count": "{n} прогр.",
    "note": "Через цепочку программы ходят в TUN \"Приложений\" (Watcher). Путь: из выбранного .exe, иначе - "
            "запущенный процесс, реестр, обычные папки установки.",
    "source_stored": "выбран при добавлении",
    "source_running": "по запущенной программе",
    "source_registry": "из реестра",
    "source_folder": "найден в папке установки",
}
TEXTS_EN = {
    "title": "Chain applications",
    "add": "+ App.exe",
    "empty": "No program is attached to this chain",
    "empty_hint": "Press \"+ App.exe\" - the program will go through the chain in the TUN",
    "searching": "looking for the path…",
    "unknown": "path not found - the program is not running and not in the usual folders",
    "missing": "file not found: {path}",
    "reveal": "Folder",
    "detach": "Detach",
    "reveal_tip": "Show the file in Explorer",
    "detach_tip": "The program no longer goes through this chain (it stays in \"Applications\")",
    "count": "{n} progr.",
    "note": "Through the chain the programs go in the TUN of \"Applications\" (Watcher). Path: the picked .exe, else "
            "the running process, the registry, the usual install folders.",
    "source_stored": "picked when added",
    "source_running": "from the running program",
    "source_registry": "from the registry",
    "source_folder": "found in the install folder",
}


def texts(lang: str) -> dict:
    return dict(TEXTS_EN if str(lang or "").lower().startswith("en") else TEXTS_RU)


# ── the logic (no Tk) ──
@dataclass(frozen=True)
class AppRow:
    key: str                    # the app's service name ("discord1")
    name: str
    exe: str
    instance: str
    stored: str = ""            # apps_model "path"
    path: str = ""
    state: str = SEARCHING
    source: str = ""
    others: int = 0             # other chains of the same program


def rows_of(apps_data: Optional[dict], cid: str) -> list[AppRow]:
    """The programs whose chain subgroup holds `cid`, in the stored order (path not known yet: SEARCHING)."""
    out: list[AppRow] = []
    if not isinstance(apps_data, dict):
        return out
    for inst in apps_data.get("instances") or []:
        for app in inst.get("apps") or []:
            chains = [c for s in app.get("subs") or [] if s.get("proto") == "chain" for c in s.get("proxies") or []]
            if cid not in chains:
                continue
            out.append(AppRow(key=str(app.get("sys") or ""), name=str(app.get("name") or app.get("exe") or ""),
                              exe=str(app.get("exe") or ""), instance=str(inst.get("name") or ""),
                              stored=str(app.get("path") or ""), others=len(chains) - 1))
    return out


def rows_signature(rows: list[AppRow]) -> tuple:
    return tuple((r.key, r.name, r.exe, r.instance, r.stored, r.others) for r in rows)


def with_found(row: AppRow, found: Any) -> AppRow:
    """The row with an app_paths.Found applied."""
    path = str(getattr(found, "path", "") or "")
    if not path:
        return replace(row, path="", state=UNKNOWN, source="")
    state = FOUND if getattr(found, "exists", False) else MISSING
    return replace(row, path=path, state=state, source=str(getattr(found, "source", "") or ""))


def avatar_color(exe: str, colors: dict) -> str:
    keys = [k for k in AVATAR_COLORS if k in colors] or ["blue"]
    n = int(hashlib.sha1(str(exe or "").lower().encode("utf-8")).hexdigest()[:6], 16)
    return colors.get(keys[n % len(keys)], "#89b4fa")


def initial(name: str) -> str:
    text = "".join(ch for ch in str(name or "") if ch.isalnum())
    return (text[:1] or "?").upper()


def ellipsize_middle(text: str, fits: Callable[[str], bool]) -> str:
    """The longest "head…tail" of `text` that `fits` (the whole text when it fits)."""
    if fits(text) or len(text) < 4:
        return text if fits(text) else ""
    lo, hi = 1, len(text) - 1
    best = "…"
    while lo <= hi:
        keep = (lo + hi) // 2
        head = keep // 2
        cand = text[:head] + "…" + text[len(text) - (keep - head):]
        if fits(cand):
            best, lo = cand, keep + 1
        else:
            hi = keep - 1
    return best


# ── the window swap ──
class PageHost:
    """Hides the packed children of `root` and shows one page on the whole window; pop() puts them back."""

    def __init__(self, root: tk.Misc) -> None:
        self.root = root
        self.page: Optional[tk.Widget] = None
        self._hidden: list[tuple[tk.Widget, dict]] = []

    @property
    def open(self) -> bool:
        return self.page is not None

    def push(self, page: tk.Widget) -> None:
        if self.page is not None:
            self.pop()
        hidden = []
        for w in self.root.pack_slaves():
            if w is page:
                continue
            info = dict(w.pack_info())
            info.pop("in", None)
            hidden.append((w, info))
            w.pack_forget()
        self._hidden = hidden
        self.page = page
        page.pack(fill=tk.BOTH, expand=True)

    def pop(self) -> None:
        page, self.page = self.page, None
        if page is not None:
            try:
                page.destroy()
            except tk.TclError:
                pass
        for w, info in self._hidden:
            try:
                w.pack(**info)
            except tk.TclError:
                pass
        self._hidden = []


# ── the page ──
class AppListPage:
    """See the module doc. Callbacks: on_back(), on_add(anchor widget), on_detach(key), on_reveal(path)."""

    def __init__(self, master: tk.Misc, *, colors: dict, title: str, subtitle: str, back_text: str,
                 on_back: Callable[[], Any], on_add: Callable[[Any], Any],
                 on_detach: Optional[Callable[[str], Any]] = None, on_reveal: Optional[Callable[[str], Any]] = None,
                 text: Optional[dict] = None, scale: float = 1.0) -> None:
        self.C = colors
        self.s = max(1.0, float(scale or 1.0))
        self.tx = dict(TEXTS_RU, **(text or {}))
        self.on_back, self.on_add = on_back, on_add
        self.on_detach, self.on_reveal = on_detach, on_reveal
        self.rows: list[AppRow] = []
        self._sig: tuple = ()
        self._items: dict[str, dict] = {}       # key -> {"path": item, "y": top, "avail": px}
        self._hover_key: Optional[str] = None
        self._hover_item: Optional[int] = None
        self._pills: dict[int, tuple] = {}      # canvas item -> (key, kind, w, h, fill, under)
        self._redraw_job = None
        C = colors
        self.frame = tk.Frame(master, bg=C["bg"])
        fam = macui.ui_family(self.frame)
        self.f_name = tkfont.Font(root=self.frame, family=fam, size=10, weight="bold")
        self.f_meta = tkfont.Font(root=self.frame, family=fam, size=8)
        self.f_path = tkfont.Font(root=self.frame, family=fam, size=8)
        self.f_pill = tkfont.Font(root=self.frame, family=fam, size=8, weight="bold")
        self.f_avatar = tkfont.Font(root=self.frame, family=fam, size=12, weight="bold")
        self.f_empty = tkfont.Font(root=self.frame, family=fam, size=11, weight="bold")

        head = tk.Frame(self.frame, bg=C["surface"])
        head.pack(fill=tk.X)
        self.btn_back = macui.MacButton(head, text=f"‹  {back_text}", command=self.on_back, variant="ghost",
                                        fg=C["blue"], bg=C["surface"], font=macui.ui_font(head, 10, True),
                                        padx=10, pady=4)
        self.btn_back.pack(side=tk.LEFT, padx=self.px((6, 4)), pady=self.px(8))
        self.btn_add = macui.MacButton(head, text=self.tx["add"], command=lambda: self.on_add(self.btn_add),
                                       fill=C["control"], fg=C["green"], bg=C["surface"],
                                       font=macui.ui_font(head, 9, True), padx=12, pady=4)
        self.btn_add.pack(side=tk.RIGHT, padx=self.px((4, 12)), pady=self.px(8))

        titles = tk.Frame(self.frame, bg=C["bg"])
        titles.pack(fill=tk.X, padx=self.px(SIDE), pady=self.px((12, 2)))
        self.lbl_title = tk.Label(titles, text=title or self.tx["title"], bg=C["bg"], fg=C["text"],
                                  font=(fam, 15, "bold"), anchor="w")
        self.lbl_title.pack(fill=tk.X)
        self.lbl_sub = tk.Label(titles, text=subtitle, bg=C["bg"], fg=C["subtext"], font=(fam, 9), anchor="w",
                                justify=tk.LEFT)
        self.lbl_sub.pack(fill=tk.X)
        # the owner's status line while the page covers its window (shown only with a text)
        self.lbl_status = tk.Label(titles, text="", bg=C["bg"], fg=C["green"], font=(fam, 9), anchor="w",
                                   justify=tk.LEFT)

        body = tk.Frame(self.frame, bg=C["bg"])
        body.pack(fill=tk.BOTH, expand=True, pady=self.px((6, 0)))
        self.canvas = tk.Canvas(body, bg=C["bg"], highlightthickness=0, bd=0)
        sb = tk.Scrollbar(body, orient=tk.VERTICAL, command=self.canvas.yview, width=10)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.canvas.bind("<Configure>", lambda e: self._schedule_redraw())
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", lambda e: self._set_hover(None))
        self.canvas.tag_bind("pill", "<Button-1>", self._on_pill)
        self.canvas.tag_bind("row", "<Double-Button-1>", self._on_double)

    # sizes
    def px(self, v):
        if isinstance(v, tuple):
            return tuple(self.px(x) for x in v)
        return int(round(v * self.s))

    # data
    def set_subtitle(self, text: str) -> None:
        self.lbl_sub.configure(text=text)

    def set_status(self, text: str) -> None:
        self.lbl_status.configure(text=text)
        if text:
            self.lbl_status.pack(fill=tk.X, pady=self.px((4, 0)))
        else:
            self.lbl_status.pack_forget()

    def set_rows(self, rows: list[AppRow]) -> bool:
        """New rows; rebuilt only when what they show changed (a known path of a kept row stays). True - redrawn."""
        sig = rows_signature(rows)
        if sig == self._sig:
            return False
        old = {r.key: r for r in self.rows}
        merged = []
        for r in rows:
            prev = old.get(r.key)
            if prev is not None and prev.exe == r.exe and prev.stored == r.stored and prev.state != SEARCHING:
                r = replace(r, path=prev.path, state=prev.state, source=prev.source)
            merged.append(r)
        self.rows, self._sig = merged, sig
        self.redraw()
        return True

    def row(self, key: str) -> Optional[AppRow]:
        return next((r for r in self.rows if r.key == key), None)

    def set_path(self, key: str, found: Any) -> bool:
        """A path arrived (app_paths.Found): only that row's path line changes."""
        for i, r in enumerate(self.rows):
            if r.key == key:
                self.rows[i] = with_found(r, found)
                self._paint_path(self.rows[i])
                self._paint_pills(self.rows[i])
                return True
        return False

    def scroll(self, delta_units: int) -> None:
        self.canvas.yview_scroll(int(delta_units), "units")

    # drawing
    def _schedule_redraw(self) -> None:
        if self._redraw_job is not None:
            try:
                self.canvas.after_cancel(self._redraw_job)
            except tk.TclError:
                pass
        self._redraw_job = self.canvas.after(30, self.redraw)

    def _width(self) -> int:
        w = self.canvas.winfo_width()
        return w if w > 50 else self.px(560)

    def redraw(self) -> None:
        self._redraw_job = None
        c, C = self.canvas, self.C
        c.delete("all")
        self._items, self._pills = {}, {}
        self._hover_key = self._hover_item = None
        w = self._width()
        x0, x1 = self.px(SIDE), w - self.px(SIDE)
        top = self.px(6)
        if not self.rows:
            cy = top + self.px(70)
            macui.draw_rounded(c, w / 2 - self.px(28), cy - self.px(28), w / 2 + self.px(28), cy + self.px(28),
                               self.px(14), C["card"], border=C["control"], gloss=False, under=C["bg"])
            c.create_text(w / 2, cy, text="📦", font=(self.f_avatar.actual("family"), 18), fill=C["subtext"])
            c.create_text(w / 2, cy + self.px(50), text=self.tx["empty"], font=self.f_empty, fill=C["text"],
                          width=x1 - x0, justify=tk.CENTER, tags=("empty",))
            c.create_text(w / 2, cy + self.px(74), text=self.tx["empty_hint"], font=self.f_meta, fill=C["subtext"],
                          width=x1 - x0, justify=tk.CENTER)
            c.configure(scrollregion=(0, 0, w, cy + self.px(100)))
            return
        rh = self.px(ROW_H)
        h = rh * len(self.rows)
        macui.draw_rounded(c, x0, top, x1, top + h, self.px(RADIUS), C["card"], border=C["control"], gloss=False,
                           under=C["bg"], tags=("group",))
        for i, r in enumerate(self.rows):
            self._draw_row(i, r, x0, x1, top + i * rh, last=i == len(self.rows) - 1)
        note_y = top + h + self.px(10)
        c.create_text(x0 + self.px(6), note_y, text=self.tx["note"], anchor="nw", font=self.f_meta,
                      fill=C["muted"], width=max(self.px(120), x1 - x0 - self.px(12)), tags=("note",))
        bbox = c.bbox("all") or (0, 0, w, note_y)
        c.configure(scrollregion=(0, 0, w, bbox[3] + self.px(16)))

    def _draw_row(self, i: int, r: AppRow, x0: int, x1: int, y: int, last: bool) -> None:
        c, C = self.canvas, self.C
        rh = self.px(ROW_H)
        tag = f"row:{r.key}"
        # the hit area of the row (hover / double click), under everything of the row
        c.create_rectangle(x0 + 1, y + 1, x1 - 1, y + rh - 1, fill="", outline="", tags=("row", tag))
        av = self.px(AVATAR)
        ax, ay = x0 + self.px(12), y + (rh - av) / 2
        imgs = []                               # rounded images baked "under" the card: re-baked on hover
        av_item = macui.draw_rounded(c, ax, ay, ax + av, ay + av, self.px(9), avatar_color(r.exe, C), gloss=True,
                                     under=C["card"], tags=("row", tag))
        imgs.append((av_item, int(av), int(av), self.px(9), avatar_color(r.exe, C), True))
        c.create_text(ax + av / 2, ay + av / 2, text=initial(r.name), font=self.f_avatar, fill=C["bg"],
                      tags=("row", tag))
        tx = ax + av + self.px(12)
        name_id = c.create_text(tx, y + self.px(20), text=r.name, anchor="w", font=self.f_name, fill=C["text"],
                                tags=("row", tag))
        nb = c.bbox(name_id)
        meta = f"{r.exe}  ·  {r.instance}" if r.instance else r.exe
        if r.others:
            meta += f"  ·  +{r.others} ⛓"
        c.create_text((nb[2] if nb else tx) + self.px(8), y + self.px(21), text=meta, anchor="w",
                      font=self.f_meta, fill=C["muted"], tags=("row", tag, f"meta:{r.key}"))
        # pills on the right: "Папка", "Отвязать"
        px_ = x1 - self.px(12)
        pills = []
        for kind, label, fg in (("detach", self.tx["detach"], C["red"]), ("reveal", self.tx["reveal"], C["blue"])):
            if kind == "detach" and self.on_detach is None:
                continue
            if kind == "reveal" and self.on_reveal is None:
                continue
            pw = self.f_pill.measure(label) + self.px(18)
            ph = self.px(22)
            pill_x0 = px_ - pw
            py = y + (rh - ph) / 2
            item = macui.draw_rounded(c, pill_x0, py, px_, py + ph, self.px(11), C["control"], gloss=False,
                                      under=C["card"], tags=("pill", tag, f"pill:{kind}:{r.key}"))
            text = c.create_text(pill_x0 + pw / 2, py + ph / 2, text=label, font=self.f_pill, fill=fg,
                                 tags=("pill", tag, f"pill:{kind}:{r.key}"))
            imgs.append((item, int(pw), int(ph), self.px(11), C["control"], False))
            self._pills[item] = (r.key, kind, int(pw), int(ph), C["control"], C["card"])
            self._pills[text] = (r.key, kind, int(pw), int(ph), C["control"], C["card"])
            pills.append((kind, item, text))
            px_ = pill_x0 - self.px(6)
        avail = max(self.px(80), px_ - tx - self.px(6))
        path_id = c.create_text(tx, y + self.px(41), text="", anchor="w", font=self.f_path, fill=C["subtext"],
                                tags=("row", tag, f"path:{r.key}"))
        self._items[r.key] = {"path": path_id, "y": y, "avail": avail, "pills": pills, "imgs": imgs}
        self._paint_path(r)
        self._paint_pills(r)
        if not last:
            c.create_line(tx, y + rh, x1, y + rh, fill=C["control"], tags=("sep",))

    def _path_text(self, r: AppRow) -> tuple[str, str]:
        C = self.C
        if r.state == SEARCHING:
            return self.tx["searching"], C["muted"]
        if r.state == UNKNOWN:
            return self.tx["unknown"], C["muted"]
        if r.state == MISSING:
            return self.tx["missing"].format(path=r.path), C["peach"]
        return r.path, C["subtext"]

    def _paint_path(self, r: AppRow) -> None:
        it = self._items.get(r.key)
        if not it:
            return
        text, color = self._path_text(r)
        avail = it["avail"]
        shown = ellipsize_middle(text, lambda s: self.f_path.measure(s) <= avail)
        self.canvas.itemconfigure(it["path"], text=shown, fill=color)

    def _paint_pills(self, r: AppRow) -> None:
        it = self._items.get(r.key)
        if not it:
            return
        for kind, item, text in it.get("pills", []):
            if kind == "reveal":
                on = r.state == FOUND
                self.canvas.itemconfigure(text, fill=self.C["blue"] if on else self.C["muted"])

    # interaction
    def _key_at(self, event) -> Optional[str]:
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        for item in reversed(self.canvas.find_overlapping(x, y, x, y)):
            for tg in self.canvas.gettags(item):
                if tg.startswith("row:"):
                    return tg[4:]
        return None

    def _on_motion(self, event) -> None:
        self._set_hover(self._key_at(event))
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        over_pill = any("pill" in self.canvas.gettags(i) for i in self.canvas.find_overlapping(x, y, x, y))
        self.canvas.configure(cursor="hand2" if over_pill else "")

    def _hover_color(self) -> str:
        return macui.mix(self.C["card"], self.C["hover"], 0.45)

    def _rebake(self, key: Optional[str], under: str) -> None:
        """The opaque rounded images of a row (avatar, pills) drawn again on `under` (no dark corners on hover)."""
        it = self._items.get(key) if key else None
        lit = under != self.C["card"]
        for item, w, h, radius, fill, gloss in (it or {}).get("imgs", []):
            if lit and not gloss:                   # a pill on the lit row: a step lighter than the highlight
                fill = self.C["hover"]
            try:
                macui.set_rounded_fill(self.canvas, item, w, h, radius, fill, gloss=gloss, under=under)
            except tk.TclError:
                pass

    def _set_hover(self, key: Optional[str]) -> None:
        if key == self._hover_key:
            return
        c = self.canvas
        if self._hover_item is not None:
            c.delete(self._hover_item)
            self._hover_item = None
        self._rebake(self._hover_key, self.C["card"])
        self._hover_key = key
        it = self._items.get(key) if key else None
        if it is None:
            return
        w = self._width()
        x0, x1 = self.px(SIDE) + self.px(4), w - self.px(SIDE) - self.px(4)
        y = it["y"]
        self._hover_item = macui.draw_rounded(c, x0, y + self.px(3), x1, y + self.px(ROW_H) - self.px(3),
                                              self.px(9), self._hover_color(),
                                              gloss=False, under=self.C["card"], tags=("hover",))
        self._rebake(key, self._hover_color())
        c.tag_lower("hover", f"row:{key}")
        try:
            c.tag_raise("hover", "group")
        except tk.TclError:
            pass

    def _on_pill(self, event) -> None:
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        for item in reversed(self.canvas.find_overlapping(x, y, x, y)):
            info = self._pills.get(item)
            if info is None:
                continue
            key, kind = info[0], info[1]
            r = self.row(key)
            if r is None:
                return
            if kind == "detach" and self.on_detach is not None:
                self.on_detach(key)
            elif kind == "reveal" and self.on_reveal is not None and r.state == FOUND:
                self.on_reveal(r.path)
            return

    def _on_double(self, event) -> None:
        key = self._key_at(event)
        r = self.row(key) if key else None
        if r is not None and r.state == FOUND and self.on_reveal is not None:
            self.on_reveal(r.path)

    def destroy(self) -> None:
        try:
            self.frame.destroy()
        except tk.TclError:
            pass


def reveal(path: str, popen=None) -> bool:
    """Explorer with the file selected (in the caller's thread: run it in a worker)."""
    import subprocess
    import sys
    if not path:
        return False
    try:
        if sys.platform == "win32":
            (popen or subprocess.Popen)(["explorer", "/select,", path])
        else:
            import os
            (popen or subprocess.Popen)(["xdg-open", os.path.dirname(path)])
        return True
    except OSError:
        return False
