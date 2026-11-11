"""Overview list drawn as items of one Canvas.

Each Tk widget is a native window on Windows. The Overview used ~20 widgets per
proxy card, so a view of 70 proxies meant ~1500 native windows to create, map,
lay out and destroy: switching views took 5-8 s. Drawn as canvas items (texts and
rectangles, no child windows) the same list redraws in tens of milliseconds.

The renderer only draws models and dispatches clicks; the app builds the models.
"""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass, field, fields, is_dataclass, replace
from types import SimpleNamespace
from typing import Any, Callable, Hashable, Optional

from entry_clipboard import attach_clipboard_and_context_menu
from globe_check import CanvasSpinner
from macui import MAC, draw_rounded, lighten, set_rounded_fill


#: Selection checkboxes: a saturated blue (the palette's blue is a pale pastel)
CHECK_BLUE = MAC["accent"]
CHECKED_TAG = "chk_on"


@dataclass
class Button:
    label: str
    command: Optional[Callable[[], Any]] = None
    bg: str = "#313244"
    fg: str = "#cdd6f4"
    enabled: bool = True
    bold: bool = False
    name: str = ""           # stable id for tests / lookups ("toggle", "geo", ...)
    # Every label this button can show (e.g. Start / Stop / ⏳): it is drawn as wide as the
    # widest, so a status change never shifts the other buttons and can be applied in place
    width_labels: tuple[str, ...] = ()
    # compact label used when the card is narrow ("▶" for "▶  Start"); "" = same as label
    short: str = ""
    short_width_labels: tuple[str, ...] = ()
    # drawn icon instead of a text glyph ("play" / "stop"): a square button with the shape exactly
    # in its center (font glyphs like ▶ carry their own side bearings and sit off-center)
    icon: str = ""


GLOBE = "🌐"
BRIDGE_ICON = "🌉"
EYE_SHUT = "👁"          # host IP hidden: click shows it
EYE_OPEN = "🙈"          # host IP shown: click hides it


@dataclass
class CardModel:
    key: Hashable                      # the proxy
    dot: str
    order_text: str
    name: str
    ports: str
    geo: str
    geo_fg: str
    on_order: Optional[Callable[[], Any]] = None
    on_rename: Optional[Callable[[], Any]] = None
    badges: list[tuple[str, str]] = field(default_factory=list)      # (text, color)
    # Inline edit of a badge by double click: badge index -> (initial text, on_rename);
    # on_rename has the HeaderModel contract (text, from_blur) -> True when the edit is over
    badge_edits: dict[int, tuple[str, Callable[[str, bool], bool]]] = field(default_factory=dict)
    buttons: list[Button] = field(default_factory=list)               # right side, left to right
    checked: Optional[bool] = None                                    # None: no checkbox
    on_check: Optional[Callable[[bool], Any]] = None
    # IP globe before the geo text (SYSTEM_PROFILE_SPEC.md 16): its color - green when this run of
    # the proxy confirmed the IP, gray when not; None: no globe
    globe: Optional[str] = None
    # click on the globe itself: the manual reachability check of the node (globe_check.py, decision of 08.11.2026);
    # None: the globe is not clickable. globe_spin: a check is running - the wheel turns around the globe (kept
    # turning across redraws: its angle is remembered per card key)
    on_globe_click: Optional[Callable[[], Any]] = None
    globe_spin: bool = False
    # click on the geo line (flag, country, IP...): copy the IP (SYSTEM_PROFILE_SPEC.md 16); None: not clickable
    on_geo_click: Optional[Callable[[], Any]] = None
    # click on a badge: badge index -> action (SystemProfile CLI / GUI / WSL-CLI open their shortcuts)
    badge_clicks: dict[int, Callable[[], Any]] = field(default_factory=dict)
    # On-Bridge (SYSTEM_PROFILE_SPEC.md 15.4): bridge icon after the geo text - green when this run of the
    # proxy confirmed the bridge IP, gray when not; None: not On-Bridge, no bridge part. bridge_text: the
    # bridge in use, the last bridge IP and when it was checked
    bridge: Optional[str] = None
    bridge_text: str = ""
    on_bridge_click: Optional[Callable[[], Any]] = None


@dataclass
class HeaderModel:
    key: Hashable                      # group id, or None for Unsorted
    icon: str
    name: str
    count_text: str
    first: bool = False
    # Inline rename: called with the new text; returns True when the edit is over
    # (saved, or nothing to save) and False to keep editing (e.g. invalid name).
    on_rename: Optional[Callable[[str, bool], bool]] = None
    select_button: Optional[Button] = None
    # group actions after the count: ▶ start / ■ stop the whole group (left to right)
    actions: list[Button] = field(default_factory=list)
    # the cards below stand in an order set elsewhere (an application's fallback order): no drag and drop
    fixed_order: bool = False
    # the card keys select_button selects: the app relabels the button in place when the selection changes
    select_keys: tuple = ()


@dataclass
class TopologyModel:
    """Main-Proxy-Bridge chain above the cards: host_ip -> tunnel -> vless2socks -> Vendor C."""
    stages: list[tuple[str, str, str]]          # (title, value, color) left to right
    button: Optional[Button] = None             # the mode switch, right after the chain
    note: str = ""                              # muted text after the button (e.g. "checked 12:03")
    key: Hashable = "__topology__"
    # eye after the first stage (host IP hidden behind asterisks until clicked); None: no eye
    eye: Optional[Callable[[], Any]] = None
    eye_open: bool = False


@dataclass
class HintModel:
    text: str
    italic: bool = True
    big: bool = False


_SIG_FIELDS: dict[type, Optional[tuple[str, ...]]] = {}     # class -> dataclass field names (None: not one)


def _sig(value: Any) -> Any:
    """What a model draws, comparable: callbacks count only as there / not there (the drawn items call the
    model they belong to at click time, so a model with new callbacks and the same look needs no redraw)."""
    if value is None or isinstance(value, (str, int, float)):
        return value
    if isinstance(value, (list, tuple)):
        return tuple(_sig(v) for v in value)
    if isinstance(value, dict):
        return tuple((k, _sig(v)) for k, v in value.items())
    cls = type(value)
    names = _SIG_FIELDS.get(cls, False)
    if names is False:
        names = _SIG_FIELDS[cls] = tuple(f.name for f in fields(value)) if is_dataclass(value) else None
    if names is not None:
        return (cls,) + tuple(_sig(getattr(value, n)) for n in names)
    if callable(value):
        return True
    return value                       # card keys (the proxy object, tuples) as they are


class OverviewView:
    RADIUS = 7          # corner radius of drawn buttons, design px (as macui)

    # Sizes depend on the fonts and the screen scaling (125-200% on most laptops),
    # so they are computed in __init__ (see _layout_metrics), never fixed pixels.

    def __init__(self, canvas: tk.Canvas, palette: dict[str, str]):
        self.canvas = canvas
        self.C = palette
        self.f_name = tkfont.Font(family="Segoe UI", size=10, weight="bold")
        self.f_small = tkfont.Font(family="Segoe UI", size=9)
        self.f_small_b = tkfont.Font(family="Segoe UI", size=9, weight="bold")
        self.f_badge = tkfont.Font(family="Segoe UI", size=7, weight="bold")
        self.f_mono = tkfont.Font(family="Consolas", size=9)
        self.f_order = tkfont.Font(family="Consolas", size=10, weight="bold")
        self.f_dot = tkfont.Font(family="Segoe UI", size=14)
        self.f_head = tkfont.Font(family="Segoe UI", size=11, weight="bold")
        self.f_head_icon = tkfont.Font(family="Segoe UI", size=11)
        self.f_hint = tkfont.Font(family="Segoe UI", size=9, slant="italic")
        self.f_empty = tkfont.Font(family="Segoe UI", size=11)

        self.rows: list[Any] = []
        self.card_slots: dict[Hashable, list[tuple[int, str]]] = {}    # key -> [(y, tag)]
        self.header_slots: dict[Hashable, tuple[int, str]] = {}
        self._commands: dict[str, Callable[[], Any]] = {}
        self._button_index: dict[str, tuple[str, Hashable]] = {}   # tag -> (button name, owner key)
        self._uid = 0
        self._width = 0
        self._editor: Optional[tk.Entry] = None
        self._editor_finish: Optional[Callable[..., None]] = None
        self._editor_serial: Optional[int] = None    # event that opened the inline editor
        self._deferred: Optional[list] = None      # rows waiting for an inline edit to end

        self._layout_metrics()
        self._button_bg: dict[str, str] = {}      # button tag -> normal fill
        self._button_shape: dict[str, tuple[int, int, int]] = {}   # button tag -> (shape item, w, h)
        self._owner_buttons: dict[str, list[str]] = {}   # card/header tag -> its button tags
        self._slot_live: dict[str, dict[str, Any]] = {}
        self._card_owner: dict[str, Hashable] = {}             # card tag -> its key   # card tag -> model + item ids for in-place status
        self._hovered: Optional[str] = None
        self._measure_cache: dict[tuple[int, str], int] = {}
        self._fit_cache: dict[tuple[int, str, int], str] = {}
        # the wheels of running globe checks: card tag -> CanvasSpinner; the angle per card key survives redraws
        self._spinners: dict[str, CanvasSpinner] = {}
        self._spin_angle: dict[Hashable, int] = {}
        canvas.bind("<Configure>", self._on_resize, add="+")
        # One handler each for the whole canvas: binding every drawn button separately
        # cost thousands of tag_bind calls per redraw
        canvas.bind("<Button-1>", self._on_click, add="+")
        canvas.bind("<Motion>", self._on_motion, add="+")
        # Right click on a card: the app shows its menu for that card's key
        self.on_card_context: Optional[Callable[[Hashable, int, int], Any]] = None
        # ... and on a section header: its group key (None for Unsorted)
        self.on_header_context: Optional[Callable[[Hashable, int, int], Any]] = None
        canvas.bind("<Button-3>", self._on_context, add="+")
        canvas.bind("<Leave>", lambda _e: self._set_hover(None), add="+")
        # Drag and drop of cards inside their section (SYSTEM_PROFILE_SPEC.md 22): press on a card (not on a
        # button / badge / IP), move DRAG_THRESHOLD px, the card follows the pointer, a line shows where it lands;
        # release -> on_card_reorder(keys of that section in the new order). None: drag and drop is off.
        self.on_card_reorder: Optional[Callable[[list], Any]] = None
        self._sections: list[list[tuple[Hashable, int, str]]] = []   # cards between headers: [(key, y, tag)]
        self._card_section: dict[str, int] = {}                       # card tag -> its section index
        self._fixed_sections: set[int] = set()                        # sections under a fixed_order header
        self._drag: Optional[dict[str, Any]] = None
        canvas.bind("<ButtonPress-1>", self._drag_press, add="+")
        canvas.bind("<B1-Motion>", self._drag_motion, add="+")
        canvas.bind("<ButtonRelease-1>", self._drag_release, add="+")

    # ── public ──────────────────────────────────────────────
    def render(self, rows: list[Any], reset_scroll: bool = False) -> None:
        """Draw the whole list (fast: tens of ms for ~80 cards).

        While a group name is being edited, background redraws wait until the edit is
        over (they would wipe the entry); a view switch (reset_scroll) closes it."""
        if (self._editor is not None or self.dragging()) and not reset_scroll:
            self._deferred = rows             # a drag waits as well: the redraw would drop the card
            return
        self._deferred = None
        self._close_editor()
        cv = self.canvas
        under_bg = self._solid(cv.cget("bg"))
        density = self._pick_density(rows, self._current_width())
        if self._redraw_changed(rows, density, under_bg):
            if reset_scroll:
                cv.yview_moveto(0)
            return
        self.rows = rows
        self._under_bg = under_bg
        self.density = density
        self.CARD_H = self.BASE_CARD_H + (self.STACK_EXTRA if self.density[1] else 0)
        self._drawn = (self._current_width(), density, under_bg, dict(self.C), self.scale)
        self._row_slots = []
        self._row_sigs = None
        self._stop_spinners()
        cv.delete("all")
        self._commands.clear()
        self._button_index.clear()
        self._button_bg.clear()
        self._button_shape.clear()
        self._owner_buttons.clear()
        self._slot_live.clear()
        self._card_owner.clear()
        self._hovered = None
        self.card_slots = {}
        self.header_slots = {}
        self.topology_slot = None
        self._drag = None
        self._sections = [[]]
        self._card_section = {}
        self._fixed_sections = set()
        width = self._current_width()
        y = 0
        for row in rows:
            if isinstance(row, CardModel):
                y += self.CARD_GAP
                tag = self._new_tag("card")
                self._draw_card(row, y, width, tag)
                self._row_slots.append((y, tag))
                self.card_slots.setdefault(row.key, []).append((y, tag))
                self._card_owner[tag] = row.key
                sec = self._sections[-1]
                if sec and self._card_kind(sec[-1][0]) != self._card_kind(row.key):
                    self._sections.append([])  # another kind of card (profiles, then proxies in the List view)
                self._sections[-1].append((row.key, y, tag))
                self._card_section[tag] = len(self._sections) - 1
                y += self.CARD_H + self.CARD_GAP
                continue
            if isinstance(row, (HeaderModel, TopologyModel)) and self._sections[-1]:
                self._sections.append([])     # a header starts a new section: cards never move across it
            if isinstance(row, HeaderModel):
                # a header with no cards leaves its section to the next header
                (self._fixed_sections.add if row.fixed_order else self._fixed_sections.discard)(len(self._sections) - 1)
                y += self.FIRST_HEADER_GAP if row.first else self.HEADER_GAP
                tag = self._new_tag("head")
                self._draw_header(row, y, width, tag)
                self._row_slots.append((y, tag))
                self.header_slots[row.key] = (y, tag)
                y += self.HEADER_H + self.FIRST_HEADER_GAP
            elif isinstance(row, TopologyModel):
                y += self.FIRST_HEADER_GAP
                tag = self._new_tag("topo")
                self._draw_topology(row, y, width, tag)
                self._row_slots.append((y, tag))
                self.topology_slot = (y, tag)       # not a group header: no group context menu
                y += self.HEADER_H
            elif isinstance(row, HintModel):
                self._row_slots.append(None)
                if row.big:
                    cv.create_text(width // 2, y + self.EMPTY_H // 2, text=row.text, font=self.f_empty, fill=self.C["subtext"])
                    y += self.EMPTY_H
                else:
                    cv.create_text(self.px(12), y + self.HINT_H / 2, text=row.text, font=self.f_hint,
                                   fill=self.C["muted"], anchor="w")
                    y += self.HINT_H
        cv.configure(scrollregion=(0, 0, width, max(y, 1)))
        if reset_scroll:
            cv.yview_moveto(0)

    def _redraw_changed(self, rows: list[Any], density: tuple[bool, bool], under_bg: str) -> bool:
        """The same list as drawn (same rows in the same places, same width and look) with some rows changed:
        only those rows are redrawn, the others keep their items and take the new model (their clicks call it).
        A refresh of a long list where nothing or one card changed costs the models, not ~20 canvas items a
        card. False: the layout differs, render() draws everything."""
        old = self.rows
        slots = getattr(self, "_row_slots", None)
        if (not old or slots is None or len(old) != len(rows) or len(slots) != len(rows)
                or getattr(self, "_drawn", None) != (self._current_width(), density, under_bg, self.C, self.scale)):
            return False
        for o, n in zip(old, rows):
            if type(o) is not type(n):
                return False
            if isinstance(n, CardModel) and o.key != n.key:
                return False
            if isinstance(n, HeaderModel) and (o.key != n.key or o.first != n.first or o.fixed_order != n.fixed_order):
                return False
            if isinstance(n, HintModel) and o != n:
                return False
        width = self._current_width()
        self._drag = None
        old_sigs = getattr(self, "_row_sigs", None) or [_sig(o) for o in old]
        new_sigs = [_sig(n) for n in rows]
        for i, (o, n) in enumerate(zip(old, rows)):
            slot = slots[i]
            if slot is None:
                continue
            y, tag = slot
            if old_sigs[i] == new_sigs[i]:
                live = self._slot_live.get(tag)
                if live is not None:
                    live["model"] = n
                continue
            self._forget_commands(tag)
            self.canvas.delete(tag)
            if isinstance(n, CardModel):
                self._draw_card(n, y, width, tag)
            elif isinstance(n, HeaderModel):
                self._draw_header(n, y, width, tag)
            else:
                self._draw_topology(n, y, width, tag)
        self.rows = list(rows)
        self._row_sigs = new_sigs
        return True

    def _live(self, tag: str) -> Any:
        """The model a drawn card / header / topology line shows now (its clicks call this model)."""
        return self._slot_live[tag]["model"]

    def update_card(self, model: CardModel) -> None:
        """Redraw every copy of one card in place (a proxy can be in several groups)."""
        slots = self.card_slots.get(model.key)
        if not slots:
            return
        width = None
        held = False
        for y, tag in slots:
            if self._update_in_place(tag, model):
                continue
            if self.dragging() and self._drag["tag"] == tag:
                held = True                         # the card is under the pointer: redrawn after the drop
                continue
            if width is None:
                width = self._current_width()
            self._forget_commands(tag)
            self.canvas.delete(tag)
            self._draw_card(model, y, width, tag)
        self.rows = [model if isinstance(r, CardModel) and r.key == model.key else r for r in self.rows]
        self._row_sigs = None
        if held and self._deferred is None:
            self._deferred = self.rows

    @staticmethod
    def _layout_key(m: CardModel) -> tuple:
        """Everything that decides where things are drawn: if it is unchanged, a status
        change is just new colors / a new label on the dot and the first button."""
        first = m.buttons[0] if m.buttons else None
        return (
            m.checked, m.order_text, m.name, m.ports, m.geo, m.geo_fg, m.globe, m.on_geo_click is None,
            m.globe_spin, m.on_globe_click is None,
            m.bridge, m.bridge_text, m.on_bridge_click is None,
            tuple(m.badges), m.on_rename is None, tuple(sorted(m.badge_clicks)),
            tuple((b.name, b.label, b.bg, b.fg, b.enabled) for b in m.buttons[1:]),
            (first.name, tuple(first.width_labels), first.bold) if first else None,
            bool(first and first.width_labels),
        )

    def _update_in_place(self, tag: str, m: CardModel) -> bool:
        live = self._slot_live.get(tag)
        if not live or not live.get("button") or not m.buttons or not m.buttons[0].width_labels:
            return False
        old: CardModel = live["model"]
        if self._layout_key(old) != self._layout_key(m):
            return False
        cv = self.canvas
        btn = m.buttons[0]
        btn_tag, rect, text = live["button"]
        cv.itemconfig(live["dot"], fill=m.dot)
        self._button_shape.setdefault(btn_tag, (rect, 0, 0, ""))
        self._paint_button(btn_tag, btn.bg)
        cv.itemconfig(text, text=self._label(btn), fill=btn.fg if btn.enabled else self.C["muted"])
        # the click target follows the new state (e.g. Start -> disabled -> Stop)
        self._commands.pop(btn_tag, None)
        self._button_bg[btn_tag] = btn.bg
        if btn.enabled and btn.command:
            self._commands[btn_tag] = btn.command
        if self._hovered == btn_tag:
            self._hovered = None
            cv.config(cursor="")
        live["model"] = m
        return True

    def update_header(self, model: HeaderModel) -> None:
        slot = self.header_slots.get(model.key)
        if not slot:
            return
        y, tag = slot
        self._forget_commands(tag)
        self.canvas.delete(tag)
        self._draw_header(model, y, self._current_width(), tag)
        self.rows = [model if isinstance(r, HeaderModel) and r.key == model.key else r for r in self.rows]
        self._row_sigs = None

    def set_checked(self, changes: dict) -> bool:
        """Tick / untick the checkboxes of cards in place: {card key: checked}, every drawn copy of each card.
        Only the box items are redrawn - a selection click on a long list never rebuilds it.
        False (nothing changed): a card of these has no drawn checkbox, the app redraws the list instead."""
        if self.dragging():
            return False
        slots = [(key, tag) for key in changes for _y, tag in self.card_slots.get(key, [])]
        if any(not (self._slot_live.get(tag) or {}).get("check") for _key, tag in slots):
            return False
        for key, tag in slots:
            live = self._slot_live[tag]
            m: CardModel = live["model"]
            value = bool(changes[key])
            if m.checked == value:
                continue
            m = replace(m, checked=value)
            box, x, mid = live["check"]
            self.canvas.delete(box)
            self._draw_check(m, x, mid, tag, box)
            live["model"] = m
        if changes:
            self.rows = [replace(r, checked=bool(changes[r.key]))
                         if isinstance(r, CardModel) and r.checked is not None and r.key in changes else r
                         for r in self.rows]
            self._row_sigs = None
        return True

    def texts(self) -> list[str]:
        """All drawn texts, top to bottom then left to right (for tests and diagnostics)."""
        items = [i for i in self.canvas.find_all() if self.canvas.type(i) == "text"]
        items.sort(key=lambda i: (round(self.canvas.coords(i)[1] / 8), self.canvas.coords(i)[0]))
        return [self.canvas.itemcget(i, "text") for i in items]

    def buttons(self, name: Optional[str] = None, key: Hashable = "__any__") -> list[str]:
        """Tags of clickable buttons, optionally filtered by button name and card/header key."""
        out = []
        for tag, (btn_name, owner) in self._button_index.items():
            if (name is None or btn_name == name) and (key == "__any__" or owner == key):
                out.append(tag)
        return out

    def card_dots(self, key: Hashable) -> list[str]:
        """Status dot color of every drawn copy of a card."""
        out = []
        for _y, tag in self.card_slots.get(key, []):
            for item in self.canvas.find_withtag(tag):
                if self.canvas.type(item) == "text" and self.canvas.itemcget(item, "text") == "●":
                    out.append(self.canvas.itemcget(item, "fill"))
        return out

    def card_checked(self, key: Hashable) -> list[bool]:
        """Checkbox state of every drawn copy of a card (empty list: no checkbox)."""
        out = []
        for _y, tag in self.card_slots.get(key, []):
            boxes = [b for b in self.buttons("check", key) if self.canvas.find_withtag(b)
                     and tag in self.canvas.gettags(self.canvas.find_withtag(b)[0])]
            for b in boxes:
                out.append(any(CHECKED_TAG in self.canvas.gettags(i) for i in self.canvas.find_withtag(b)))
        return out

    def invoke(self, tag: str) -> None:
        cmd = self._commands.get(tag)
        if cmd is not None:
            cmd()

    def button_text(self, tag: str) -> str:
        for item in self.canvas.find_withtag(tag):
            if self.canvas.type(item) == "text":
                return self.canvas.itemcget(item, "text")
        return ""

    def button_fill(self, tag: str) -> str:
        """Normal fill of a drawn button (its color without hover)."""
        if tag in self._button_bg:
            return self._button_bg[tag]
        for item in self.canvas.find_withtag(tag):
            if self.canvas.type(item) == "rectangle":
                return self.canvas.itemcget(item, "fill")
        return ""

    # ── drawing ─────────────────────────────────────────────
    def _layout_metrics(self) -> None:
        try:
            scale = float(self.canvas.winfo_fpixels("1i")) / 96.0
        except Exception:
            scale = 1.0
        self.scale = max(1.0, scale)
        px = self.px
        line = lambda f: int(f.metrics("linespace"))
        self.PAD_X = px(2)
        self.CARD_PAD = px(8)
        self.LINE_GAP = px(4)
        self.NAME_H = max(line(self.f_name), line(self.f_badge) + px(6))
        self.DETAIL_H = max(line(self.f_mono), line(self.f_small_b))
        self.BASE_CARD_H = self.CARD_PAD * 2 + self.NAME_H + self.LINE_GAP + self.DETAIL_H
        self.CARD_H = self.BASE_CARD_H
        self.CARD_GAP = px(3)                           # above and below every card
        self.BTN_H = line(self.f_small_b) + px(6)
        self.HEADER_H = max(line(self.f_head), self.BTN_H) + px(8)
        self.HEADER_GAP = px(18)
        self.FIRST_HEADER_GAP = px(4)
        self.HINT_H = line(self.f_hint) + px(6)
        self.STACK_EXTRA = self.LINE_GAP * 2 + self.BTN_H
        # narrowest text column (name + ports) a card may keep before its buttons move
        # to their own line
        self.MIN_TEXT_W = px(430)   # name / ports + country without cutting
        self.EMPTY_H = px(90)

    def px(self, value: float) -> int:
        """Design pixels (96 dpi) to screen pixels."""
        return int(round(value * self.scale))

    def _solid(self, color: str) -> str:
        """Any Tk color as #rrggbb (the background rounded images are blended with in advance)."""
        try:
            r, g, b = self.canvas.winfo_rgb(color)
            return f"#{r >> 8:02x}{g >> 8:02x}{b >> 8:02x}"
        except (tk.TclError, TypeError):
            return ""

    def _under(self, owner_tag: str) -> str:
        """The solid color under a button of this owner: the card, or the canvas behind headers."""
        if owner_tag.startswith("card"):
            return self.C["card"]
        under = getattr(self, "_under_bg", None)
        if under is None:
            under = self._under_bg = self._solid(self.canvas.cget("bg"))
        return under

    def _fit(self, font: tkfont.Font, text: str, max_w: float) -> str:
        """`text` shortened with an ellipsis so it is at most max_w wide."""
        if max_w <= 0:
            return ""
        full = self._w(font, text)
        if full <= max_w:
            return text
        key = (id(font), text, int(max_w))
        cached = self._fit_cache.get(key)
        if cached is not None:
            return cached
        # Start from the proportional estimate, then correct by a character or two:
        # a few measurements instead of a binary search over every prefix
        n = max(0, min(len(text) - 1, int(len(text) * max_w / max(full, 1))))
        while n > 0 and font.measure(text[:n] + "…") > max_w:
            n -= 1
        while n + 1 < len(text) and font.measure(text[:n + 1] + "…") <= max_w:
            n += 1
        result = text[:n] + "…" if n else ""
        if len(self._fit_cache) > 4000:
            self._fit_cache.clear()
        self._fit_cache[key] = result
        return result

    def _w(self, font: tkfont.Font, text: str) -> int:
        key = (id(font), text)
        width = self._measure_cache.get(key)
        if width is None:
            if len(self._measure_cache) > 4000:
                self._measure_cache.clear()
            width = self._measure_cache[key] = font.measure(text)
        return width

    def _current_width(self) -> int:
        w = self.canvas.winfo_width()
        if w <= 1:
            w = int(self.canvas.cget("width") or 780)
        self._width = max(w, 420)
        return self._width

    def _on_resize(self, event) -> None:
        if abs(event.width - self._width) > 2 and self.rows:
            # debounce: dragging the window edge fires many events
            if getattr(self, "_resize_job", None):
                try:
                    self.canvas.after_cancel(self._resize_job)
                except Exception:
                    pass
            self._resize_job = self.canvas.after(60, lambda: self.render(self.rows))

    def _new_tag(self, prefix: str) -> str:
        self._uid += 1
        return f"{prefix}{self._uid}"

    def _stop_spinners(self, owner_tag: Optional[str] = None) -> None:
        """Stop the globe wheels (of one card, or all), remembering where each one was turned to."""
        for tg in ([owner_tag] if owner_tag is not None else list(self._spinners)):
            sp = self._spinners.pop(tg, None)
            if sp is None:
                continue
            key = self._card_owner.get(tg)
            if key is not None:
                self._spin_angle[key] = sp.angle
            sp.stop()
            self.canvas.delete(f"{tg}spintrack")

    def spinning(self, key: Hashable) -> bool:
        """A globe wheel turns on a card of this key (tests, screenshots)."""
        return any(self._card_owner.get(tg) == key and sp.running for tg, sp in self._spinners.items())

    def _forget_commands(self, owner_tag: str) -> None:
        self._stop_spinners(owner_tag)
        for tg in self._owner_buttons.pop(owner_tag, []):
            self._commands.pop(tg, None)
            self._button_index.pop(tg, None)
            self._button_bg.pop(tg, None)
            self._button_shape.pop(tg, None)
            if self._hovered == tg:
                self._hovered = None
        self._slot_live.pop(owner_tag, None)

    def _button(self, x_right: int, y: int, h: int, btn: Button, owner_tag: str, owner_key: Hashable,
                font: Optional[tkfont.Font] = None, pad: int = 6, command: Optional[Callable[[], Any]] = None) -> int:
        """Draw a button whose right edge is x_right; returns its left edge."""
        font = font or (self.f_small_b if btn.bold else self.f_small)
        if btn.icon:
            return self._icon_button(x_right, y, h, btn, owner_tag, owner_key, command)
        short = getattr(self, "density", (False, False))[0] and bool(btn.short)
        label_now = btn.short if short else btn.label
        extra = btn.short_width_labels if short else btn.width_labels
        w = max(self._w(font, label) for label in (label_now,) + tuple(extra)) + 2 * self.px(pad)
        x0 = x_right - w
        tag = self._new_tag("btn")
        bg = btn.bg
        cv = self.canvas
        # rounded, anti-aliased, with the faint macOS gloss (see macui.draw_rounded)
        under = self._under(owner_tag)
        rect = draw_rounded(cv, x0, y, x_right, y + h, self.px(self.RADIUS), bg, tags=(owner_tag, tag), under=under)
        text = cv.create_text(x0 + w / 2, y + h / 2, text=label_now, font=font,
                              fill=btn.fg if btn.enabled else self.C["muted"], tags=(owner_tag, tag))
        self._register(tag, btn, owner_key, bg, owner_tag, command)
        self._button_shape[tag] = (rect, int(round(w)), int(round(h)), under)
        self._last_button = (tag, rect, text)
        return x0

    def _register(self, tag: str, btn: Button, owner_key: Hashable, bg: str, owner_tag: str = "",
                  command: Optional[Callable[[], Any]] = None) -> None:
        """command: what a click runs instead of btn.command (the same action looked up in the owner's live model)."""
        if owner_tag:
            owned = self._owner_buttons.setdefault(owner_tag, [])
            if tag not in owned:
                owned.append(tag)
        self._button_index[tag] = (btn.name or btn.label, owner_key)
        if btn.enabled and btn.command:
            self._commands[tag] = command or btn.command
            self._button_bg[tag] = bg

    def _button_tag_at(self, event) -> Optional[str]:
        for item in self.canvas.find_withtag("current"):
            for tg in self.canvas.gettags(item):
                if tg in self._commands:
                    return tg
        return None

    def _on_click(self, event) -> None:
        # the canvas never takes the focus, so a click beside the inline editor is no FocusOut;
        # the press that opened the editor (2nd click of the double click) is not "beside" it
        opening = self._editor_serial is not None and getattr(event, "serial", None) == self._editor_serial
        if self._editor is not None and not opening:
            self._close_editor(save=True)
        tag = self._button_tag_at(event)
        if tag is not None:
            self.invoke(tag)

    def card_key_at(self, x: float, y: float) -> Optional[Hashable]:
        """Key of the card drawn at canvas coordinates (x, y), if any."""
        for item in reversed(self.canvas.find_overlapping(x, y, x, y)):
            for tg in self.canvas.gettags(item):
                key = self._card_owner.get(tg)
                if key is not None:
                    return key
        return None

    def header_at(self, y: float) -> tuple[bool, Hashable]:
        """(True, group key) of the section header drawn at canvas height y (its whole
        row, not just the text), else (False, None); Unsorted's key is None."""
        for key, (top, _tag) in self.header_slots.items():
            if top <= y <= top + self.HEADER_H:
                return True, key
        return False, None

    def _on_context(self, event) -> None:
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        key = self.card_key_at(x, y)
        if key is not None:
            if self.on_card_context is not None:
                self.on_card_context(key, event.x_root, event.y_root)
            return
        found, key = self.header_at(y)
        if found and self.on_header_context is not None:
            self.on_header_context(key, event.x_root, event.y_root)

    def _on_motion(self, event) -> None:
        self._set_hover(self._button_tag_at(event))

    # ── drag and drop (SYSTEM_PROFILE_SPEC.md 22) ──────────
    DRAG_THRESHOLD = 6      # design px the pointer moves before a press becomes a drag

    @staticmethod
    def _card_kind(key: Hashable) -> Hashable:
        """Cards of one section are of one kind: ("system_profile", id) keys apart from proxies."""
        return key[0] if isinstance(key, tuple) and key else "card"

    def _card_tag_at(self, x: float, y: float) -> Optional[str]:
        for item in reversed(self.canvas.find_overlapping(x, y, x, y)):
            for tg in self.canvas.gettags(item):
                if tg in self._card_owner:
                    return tg
        return None

    def _on_active_part(self, x: float, y: float) -> bool:
        """A button, a clickable badge or the IP under the pointer: a press there is a click, never a drag."""
        for item in self.canvas.find_overlapping(x, y, x, y):
            for tg in self.canvas.gettags(item):
                if tg in self._commands or "badge" in tg or tg.endswith(("geo", "globe")):
                    return True
        return False

    def _drag_press(self, event) -> None:
        self._drag = None
        if self.on_card_reorder is None or self._editor is not None:
            return
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        tag = self._card_tag_at(x, y)
        if tag is None or self._on_active_part(x, y):
            return
        sec = self._sections[self._card_section[tag]]
        if len(sec) < 2 or self._card_section[tag] in self._fixed_sections:
            return                                    # nothing to reorder in this section
        self._drag = {"tag": tag, "key": self._card_owner[tag], "section": self._card_section[tag],
                      "y0": y, "last": y, "active": False, "index": None, "line": None}

    def _drop_index(self, y: float) -> int:
        """Place in the section (without the dragged card) the card would land at for pointer height y."""
        d = self._drag
        others = [(k, top, tg) for k, top, tg in self._sections[d["section"]] if tg != d["tag"]]
        return sum(1 for _k, top, _tg in others if top + self.CARD_H / 2 < y)

    def _drag_motion(self, event) -> None:
        d = self._drag
        if d is None:
            return
        cv = self.canvas
        edge, h = self.px(16), cv.winfo_height()
        if h > 4 * edge:                                 # near the edge: the list scrolls with the drag
            if event.y < edge:
                cv.yview_scroll(-1, "units")
            elif event.y > h - edge:
                cv.yview_scroll(1, "units")
        y = cv.canvasy(event.y)
        if not d["active"]:
            if abs(y - d["y0"]) < self.px(self.DRAG_THRESHOLD):
                return
            d["active"] = True
            self._set_hover(None)
            cv.tag_raise(d["tag"])
            cv.config(cursor="fleur")
        cv.move(d["tag"], 0, y - d["last"])
        d["last"] = y
        d["index"] = self._drop_index(y)
        self._draw_drop_line()

    def _draw_drop_line(self) -> None:
        d = self._drag
        cv = self.canvas
        if d["line"] is not None:
            cv.delete(d["line"])
        others = [top for _k, top, tg in self._sections[d["section"]] if tg != d["tag"]]
        i = d["index"]
        if i < len(others):
            ly = others[i] - self.CARD_GAP
        else:
            ly = others[-1] + self.CARD_H + self.CARD_GAP
        width = self._current_width()
        d["line"] = cv.create_line(self.PAD_X, ly, width - self.PAD_X, ly, fill=self.C.get("blue", "#89b4fa"),
                                   width=max(2, self.px(2.5)), tags=("dropline",))

    def _drag_release(self, _event=None) -> None:
        d, self._drag = self._drag, None
        if d is None or not d["active"]:
            return
        cv = self.canvas
        cv.config(cursor="")
        if d["line"] is not None:
            cv.delete(d["line"])
        section = self._sections[d["section"]]
        old = [k for k, _top, _tg in section]
        keys = [k for k, _top, tg in section if tg != d["tag"]]
        keys.insert(d["index"] if d["index"] is not None else len(keys), d["key"])
        cv.move(d["tag"], 0, d["y0"] - d["last"])          # back in its slot until the app redraws
        if keys != old and self.on_card_reorder is not None:
            self.on_card_reorder(keys)
        deferred = self._deferred
        if deferred is not None and self._editor is None:
            self.render(deferred)                           # a redraw that waited for the drop

    def dragging(self) -> bool:
        return self._drag is not None and self._drag["active"]

    def _icon_button(self, x_right: int, y: int, h: int, btn: Button, owner_tag: str, owner_key: Hashable,
                     command: Optional[Callable[[], Any]] = None) -> int:
        """Square button with a drawn play triangle / stop square centered in it."""
        w = h
        x0 = x_right - w
        tag = self._new_tag("btn")
        cv = self.canvas
        under = self._under(owner_tag)
        rect = draw_rounded(cv, x0, y, x_right, y + h, self.px(self.RADIUS), btn.bg, tags=(owner_tag, tag), under=under)
        cx, cy = x0 + w / 2, y + h / 2
        fill = btn.fg if btn.enabled else self.C["muted"]
        r = h * 0.22                                   # half the icon size
        if btn.icon == "play":
            # optical center of a triangle is its centroid: shift right by r/3 from the box center
            pts = (cx - r * 0.75, cy - r, cx - r * 0.75, cy + r, cx + r * 1.05, cy)
            shape = cv.create_polygon(*pts, fill=fill, outline=fill, tags=(owner_tag, tag))
        else:
            q = r * 0.85
            shape = cv.create_rectangle(cx - q, cy - q, cx + q, cy + q, fill=fill, outline=fill, tags=(owner_tag, tag))
        self._register(tag, btn, owner_key, btn.bg, owner_tag, command)
        self._button_shape[tag] = (rect, int(round(w)), int(round(h)), under)
        self._last_button = (tag, rect, shape)
        return x0

    def _paint_button(self, tag: str, fill: str) -> None:
        shape = self._button_shape.get(tag)
        if shape is None:
            return
        item, w, h, under = shape
        try:
            set_rounded_fill(self.canvas, item, w, h, self.px(self.RADIUS), fill, under=under)
        except tk.TclError:
            pass

    def _set_hover(self, tag: Optional[str]) -> None:
        if tag == self._hovered:
            return
        cv = self.canvas
        if self._hovered:
            self._paint_button(self._hovered, self._button_bg.get(self._hovered, ""))
        self._hovered = tag
        cv.config(cursor="hand2" if tag else "")
        if tag and self._button_index.get(tag, ("", None))[0] != "check":   # checkboxes keep their color
            bg = self._button_bg.get(tag, "")
            if bg:
                self._paint_button(tag, lighten(bg, 0.10))

    def _text_button(self, x: int, y: int, text: str, font: tkfont.Font, fill: str, command, owner_tag: str,
                     owner_key: Hashable, name: str, anchor: str = "w") -> int:
        """A clickable bare text (no background); returns its right edge."""
        tag = self._new_tag("btn")
        self.canvas.create_text(x, y, text=text, font=font, fill=fill, anchor=anchor, tags=(owner_tag, tag))
        self._register(tag, Button(text, command, bg="", fg=fill, name=name), owner_key, "", owner_tag)
        return x + self._w(font, text)

    # density = (short_labels, stacked)
    DENSITIES = ((False, False), (True, False), (False, True), (True, True))

    def _label(self, btn: Button) -> str:
        return btn.short if (getattr(self, "density", (False, False))[0] and btn.short) else btn.label

    def _btn_width(self, btn: Button, short: bool) -> int:
        font = self.f_small_b if btn.bold else self.f_small
        label = btn.short if (short and btn.short) else btn.label
        extra = btn.short_width_labels if (short and btn.short) else btn.width_labels
        return max(self._w(font, lab) for lab in (label,) + tuple(extra)) + 2 * self.px(6)

    def _buttons_width(self, m: CardModel, short: bool) -> int:
        return sum(self._btn_width(b, short) + self.px(4) for b in m.buttons)

    def _lead_width(self, m: CardModel) -> int:
        """Checkbox, dot and order number in front of the text column."""
        px = self.px
        w = self.PAD_X + px(10)
        if m.checked is not None:
            w += px(16) + px(8)
        return w + self._w(self.f_dot, "●") + px(4) + self._w(self.f_order, m.order_text) + px(14)

    def _pick_density(self, rows: list[Any], width: int) -> tuple[bool, bool]:
        cards = [r for r in rows if isinstance(r, CardModel)]
        if not cards:
            return (False, False)
        lead = max(self._lead_width(m) for m in cards)
        # cards mostly share their button sets: each distinct set is measured once (not 4 x every card)
        sets = {tuple((b.bold, b.label, b.short, tuple(b.width_labels), tuple(b.short_width_labels))
                      for b in m.buttons): m for m in cards}.values()
        widest = {short: max(self._buttons_width(m, short) for m in sets) for short in (False, True)}
        for short, stacked in self.DENSITIES:
            if stacked:
                # buttons get their own line: it must hold them
                if lead + widest[short] + self.px(20) <= width:
                    return (short, stacked)
                continue
            need = lead + self.MIN_TEXT_W + widest[short] + self.px(28)
            if need <= width:
                return (short, stacked)
        return (True, True)

    def _draw_card(self, m: CardModel, y: int, width: int, tag: str) -> None:
        cv, C, px = self.canvas, self.C, self.px
        x1 = width - self.PAD_X
        cv.create_rectangle(self.PAD_X, y, x1, y + self.CARD_H, fill=C["card"], outline="", tags=(tag,))
        mid = y + self.BASE_CARD_H / 2
        x = self.PAD_X + px(10)

        check = None
        if m.checked is not None:
            box = self._new_tag("btn")
            check = (box, x, mid)
            self._draw_check(m, x, mid, tag, box)
            x += 2 * px(8) + px(8)

        dot_item = cv.create_text(x, mid, text="●", font=self.f_dot, fill=m.dot, anchor="w", tags=(tag,))
        x += self._w(self.f_dot, "●") + px(4)
        on_order = (lambda t=tag: self._live(t).on_order()) if m.on_order else None
        x = self._text_button(x, mid, m.order_text, self.f_order, C["blue"], on_order, tag, m.key, "order") + px(14)

        # buttons: on the right of the text, or (narrow window) on their own line below it
        short, stacked = getattr(self, "density", (False, False))
        right = x1 - px(10)
        first_button = None
        if stacked:
            by = y + self.BASE_CARD_H - self.CARD_PAD + self.LINE_GAP
            bx_right = x + self._buttons_width(m, short)
            for i in reversed(range(len(m.buttons))):
                bx_right = self._button(bx_right, by, self.BTN_H, m.buttons[i], tag, m.key,
                                        command=lambda t=tag, i=i: self._live(t).buttons[i].command()) - px(4)
                first_button = self._last_button
            limit = right
        else:
            for i in reversed(range(len(m.buttons))):
                right = self._button(right, mid - self.BTN_H / 2, self.BTN_H, m.buttons[i], tag, m.key,
                                     command=lambda t=tag, i=i: self._live(t).buttons[i].command()) - px(4)
                first_button = self._last_button
            limit = right - px(8)
        self._slot_live[tag] = {"model": m, "dot": dot_item, "button": first_button, "check": check}

        # name row + badges
        ty = y + self.CARD_PAD + self.NAME_H / 2
        rename_w = (self._w(self.f_small, "✎") + px(6)) if m.on_rename else 0
        name = self._fit(self.f_name, m.name, limit - x - rename_w)
        cv.create_text(x, ty, text=name, font=self.f_name, fill=C["text"], anchor="w", tags=(tag, f"{tag}name"))
        bx = x + self._w(self.f_name, name) + px(6)
        if m.on_rename:
            # double LMB on the name renames, like ✎ (SPEC 21.4): only the user's name changes, never the sid
            on_rename = lambda t=tag: self._live(t).on_rename()
            cv.tag_bind(f"{tag}name", "<Double-Button-1>", lambda ev, f=on_rename: f())
            bx = self._text_button(bx, ty, "✎", self.f_small, C["subtext"], on_rename, tag, m.key, "rename") + px(6)
        bh = (self.NAME_H - px(2)) / 2
        for i, (text, color) in enumerate(m.badges):
            w = self._w(self.f_badge, text) + px(10)
            if bx + w > limit:
                break
            btag = f"{tag}badge{i}"
            draw_rounded(cv, bx, ty - bh, bx + w, ty + bh, int(bh), C["hover"], gloss=False, tags=(tag, btag),
                         under=C["card"])
            text_item = cv.create_text(bx + w / 2, ty, text=text, font=self.f_badge, fill=color, tags=(tag, btag))
            if i in m.badge_edits:
                value = m.badge_edits[i][0]
                edit = SimpleNamespace(name=value, on_rename=lambda text, blur, t=tag, i=i:
                                       self._live(t).badge_edits[i][1](text, blur))
                cv.tag_bind(btag, "<Double-Button-1>",
                            lambda ev, e=edit, x0=bx, it=text_item: self._start_edit(e, x0, ty, it, self.f_badge,
                                                                                     opened_by=ev))
            if i in m.badge_clicks:
                cv.tag_bind(btag, "<Button-1>", lambda ev, t=tag, i=i: self._live(t).badge_clicks[i]())
                cv.tag_bind(btag, "<Enter>", lambda ev: cv.config(cursor="hand2"))
                cv.tag_bind(btag, "<Leave>", lambda ev: cv.config(cursor=""))
            bx += w + px(6)

        # ports + geo, cut to the space left of the buttons
        dy = ty + self.NAME_H / 2 + self.LINE_GAP + self.DETAIL_H / 2
        ports = self._fit(self.f_mono, m.ports, limit - x)
        cv.create_text(x, dy, text=ports, font=self.f_mono, fill=C["subtext"], anchor="w", tags=(tag,))
        gx = x + self._w(self.f_mono, ports) + px(12)
        globe_w = self._w(self.f_small_b, GLOBE) + px(4)
        if m.globe and gx + globe_w <= limit:          # narrow card: no room, no globe (never clipped)
            globe_tag = f"{tag}globe"
            cv.create_text(gx, dy, text=GLOBE, font=self.f_small_b, fill=m.globe, anchor="w", tags=(tag, globe_tag))
            if m.on_globe_click is not None:
                cv.tag_bind(globe_tag, "<Button-1>", lambda ev, t=tag: self._live(t).on_globe_click())
                cv.tag_bind(globe_tag, "<Enter>", lambda ev: cv.config(cursor="hand2"))
                cv.tag_bind(globe_tag, "<Leave>", lambda ev: cv.config(cursor=""))
            self._card_owner.setdefault(tag, m.key)
            if m.globe_spin:
                gw = self._w(self.f_small_b, GLOBE)
                # the emoji is drawn ~0.72 of its advance wide: the wheel hugs the drawn globe, not the advance
                r, lw = gw * 0.36 + px(3), max(1.5, px(1.6))
                # a faint full ring under the turning arc: the wheel reads as centered on the globe
                cv.create_oval(gx + gw / 2 - r, dy - r, gx + gw / 2 + r, dy + r, outline=C.get("hover", "#45475a"),
                               width=lw, tags=(tag, f"{tag}spintrack"))
                sp = CanvasSpinner(cv, gx + gw / 2, dy, r, color=C["blue"], width=lw, tag=f"{tag}spin")
                sp.angle = self._spin_angle.get(m.key, 0)
                self._spinners[tag] = sp
                sp.start()
                cv.addtag_withtag(tag, sp.item)          # part of the card: moves and goes with it
            else:
                self._spin_angle.pop(m.key, None)
            gx += globe_w
        # On-Bridge: the bridge part after the geo text; when both do not fit, the geo text keeps at least half
        gap = px(12)
        icon_w = self._w(self.f_small_b, BRIDGE_ICON) + px(4)
        bridge_w = (icon_w + self._w(self.f_small, m.bridge_text)) if m.bridge else 0
        room = limit - gx
        geo_room = room
        if m.bridge:
            # the geo text keeps at least its flag, country and IP; the bridge part gets the rest
            head = " · ".join(m.geo.split(" · ")[:2])
            geo_room = max(min(self._w(self.f_small_b, head) + px(14), room - icon_w - gap), room - bridge_w - gap)
        geo = self._fit(self.f_small_b, m.geo, geo_room)
        if geo:
            geo_tag = f"{tag}geo"
            cv.create_text(gx, dy, text=geo, font=self.f_small_b, fill=m.geo_fg, anchor="w", tags=(tag, geo_tag))
            if m.on_geo_click is not None:
                cv.tag_bind(geo_tag, "<Button-1>", lambda ev, t=tag: self._live(t).on_geo_click())
                cv.tag_bind(geo_tag, "<Enter>", lambda ev: cv.config(cursor="hand2"))
                cv.tag_bind(geo_tag, "<Leave>", lambda ev: cv.config(cursor=""))
            gx += self._w(self.f_small_b, geo) + gap
        if m.bridge and gx + icon_w <= limit:          # no room: no bridge part (never clipped)
            br_tag = f"{tag}bridge"
            cv.create_text(gx, dy, text=BRIDGE_ICON, font=self.f_small_b, fill=m.bridge, anchor="w",
                           tags=(tag, br_tag, f"{tag}bridgeicon"))
            gx += icon_w
            text = self._fit(self.f_small, m.bridge_text, limit - gx)
            if text:
                cv.create_text(gx, dy, text=text, font=self.f_small, fill=C["subtext"], anchor="w",
                               tags=(tag, br_tag, f"{tag}bridgetext"))
            if m.on_bridge_click is not None:
                cv.tag_bind(br_tag, "<Button-1>", lambda ev, t=tag: self._live(t).on_bridge_click())
                cv.tag_bind(br_tag, "<Enter>", lambda ev: cv.config(cursor="hand2"))
                cv.tag_bind(br_tag, "<Leave>", lambda ev: cv.config(cursor=""))

    def _draw_check(self, m: CardModel, x: float, mid: float, tag: str, box: str) -> None:
        """The selection checkbox of a card, left edge x (its items carry the card tag and its own box tag)."""
        cv, px = self.canvas, self.px
        half = px(8)
        side = 2 * half
        # Checked: a solid saturated-blue box with a white tick drawn as a line (a font
        # glyph rendered thin and pale); unchecked: dark box with the same blue border
        fill = CHECK_BLUE if m.checked else self.C["surface"]
        cv.create_rectangle(x, mid - half, x + side, mid + half, fill=fill, outline=CHECK_BLUE,
                            width=max(1, px(1.5)), tags=(tag, box))
        if m.checked:
            tick = [(x + side * 0.22, mid + side * 0.02), (x + side * 0.42, mid + side * 0.22),
                    (x + side * 0.78, mid - side * 0.20)]
            cv.create_line(*[c for pt in tick for c in pt], fill="#ffffff", width=max(2, px(2.2)),
                           capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=(tag, box, CHECKED_TAG))
        self._commands.pop(box, None)
        # registered with its own fill: hovering never darkens the box
        self._register(box, Button("☐", (lambda t=tag, v=not m.checked: self._live(t).on_check(v)) if m.on_check
                                   else None, bg=fill, name="check"), m.key, fill, tag)

    def _draw_header(self, m: HeaderModel, y: int, width: int, tag: str) -> None:
        cv, C, px = self.canvas, self.C, self.px
        self._slot_live[tag] = {"model": m}
        mid = y + self.HEADER_H / 2
        x = self.PAD_X
        cv.create_text(x, mid, text=m.icon, font=self.f_head_icon, fill=C["blue"], anchor="w", tags=(tag,))
        x += self._w(self.f_head_icon, m.icon) + px(6)
        name_item = cv.create_text(x, mid, text=m.name, font=self.f_head, fill=C["text"], anchor="w", tags=(tag, f"{tag}name"))
        name_x = x
        x += self._w(self.f_head, m.name) + px(6)
        if m.on_rename:
            x = self._text_button(x, mid, "✎", self.f_small, C["subtext"],
                                  lambda: self._start_edit(self._live(tag), name_x, mid, name_item), tag, m.key,
                                  "rename") + px(6)
            cv.tag_bind(name_item, "<Double-Button-1>",
                        lambda ev: self._start_edit(self._live(tag), name_x, mid, name_item, opened_by=ev))
        cv.create_text(x, mid, text=m.count_text, font=self.f_small, fill=C["subtext"], anchor="w", tags=(tag,))
        x += self._w(self.f_small, m.count_text) + px(10)
        for i, action in enumerate(m.actions):
            bw = self.BTN_H if action.icon else self._w(self.f_small_b, action.label) + px(16)
            self._button(x + bw, mid - self.BTN_H / 2, self.BTN_H, action, tag, m.key, font=self.f_small_b,
                         command=lambda i=i: self._live(tag).actions[i].command())
            x += bw + px(4)
        if m.actions:
            x += px(6)
        if m.select_button:
            bw = self._w(self.f_small_b, m.select_button.label) + px(16)
            self._button(x + bw, mid - self.BTN_H / 2, self.BTN_H, m.select_button, tag, m.key, font=self.f_small_b,
                         command=lambda: self._live(tag).select_button.command())
            x += bw + px(10)
        cv.create_line(x, mid, width - self.PAD_X, mid, fill=C["overlay"], tags=(tag,))

    def _draw_topology(self, m: TopologyModel, y: int, width: int, tag: str) -> None:
        cv, C, px = self.canvas, self.C, self.px
        self._slot_live[tag] = {"model": m}
        mid = y + self.HEADER_H / 2
        x = self.PAD_X
        cv.create_text(x, mid, text="🧭", font=self.f_head_icon, fill=C["blue"], anchor="w", tags=(tag,))
        x += self._w(self.f_head_icon, "🧭") + px(6)
        btn_w = (self._w(self.f_small_b, m.button.label) + px(16)) if m.button else 0
        limit = width - self.PAD_X - btn_w - px(10)
        arrow = "  →  "
        for i, (title, value, color) in enumerate(m.stages):
            if i:
                cv.create_text(x, mid, text=arrow, font=self.f_small, fill=C["muted"], anchor="w", tags=(tag,))
                x += self._w(self.f_small, arrow)
            text = f"{title} {value}".strip()
            text = self._fit(self.f_small_b, text, max(px(40), limit - x))
            cv.create_text(x, mid, text=text, font=self.f_small_b, fill=color, anchor="w", tags=(tag, f"{tag}stage{i}"))
            x += self._w(self.f_small_b, text)
            if i == 0 and m.eye is not None:
                x += px(6)
                x = self._text_button(x, mid, EYE_OPEN if m.eye_open else EYE_SHUT, self.f_small_b,
                                      C["blue"] if m.eye_open else C["subtext"], lambda: self._live(tag).eye(),
                                      tag, m.key, "eye")
        x += px(12)
        if m.button:
            self._button(x + btn_w, mid - self.BTN_H / 2, self.BTN_H, m.button, tag, m.key, font=self.f_small_b,
                         command=lambda: self._live(tag).button.command())
            x += btn_w + px(8)
        if m.note:
            cv.create_text(x, mid, text=m.note, font=self.f_small, fill=C["muted"], anchor="w", tags=(tag,))

    # ── inline group rename ─────────────────────────────────
    def _start_edit(self, m: HeaderModel, x: int, mid: float, name_item: int, font=None, opened_by=None) -> None:
        """Inline editor over a group name or a card badge (m: anything with .name / .on_rename).

        opened_by: the double-click event; the canvas' own <Button-1> sees that same press
        and must not take it for a click beside the editor."""
        self._close_editor(save=True)
        self._editor_serial = getattr(opened_by, "serial", None)
        cv = self.canvas
        entry = tk.Entry(cv, font=font or self.f_head, width=max(24, len(m.name) + 4), bg=self.C["card"], fg=self.C["text"],
                         insertbackground=self.C["text"], relief=tk.FLAT)
        entry.insert(0, m.name)
        entry.select_range(0, tk.END)
        win = cv.create_window(x, mid, window=entry, anchor="w")
        cv.itemconfig(name_item, state="hidden")
        self._editor = entry
        state = {"busy": False, "done": False}

        def finish(save: bool, from_blur: bool = False):
            if state["busy"] or state["done"] or not entry.winfo_exists():
                return
            if save and m.on_rename:
                state["busy"] = True
                try:
                    closed = m.on_rename(entry.get(), from_blur)
                finally:
                    state["busy"] = False
                if not closed:
                    if entry.winfo_exists():
                        entry.focus_set()
                    return
            state["done"] = True
            self._editor = None
            self._editor_finish = None
            try:
                cv.delete(win)
                cv.itemconfig(name_item, state="normal")
                entry.destroy()
            except tk.TclError:
                pass
            deferred = getattr(self, "_deferred", None)
            if deferred is not None:
                cv.after_idle(lambda: self.render(deferred) if self._editor is None else None)

        entry.bind("<Return>", lambda e: finish(True))
        entry.bind("<KP_Enter>", lambda e: finish(True))
        entry.bind("<Escape>", lambda e: finish(False))
        entry.bind("<FocusOut>", lambda e: None if getattr(entry, "menu_active", False)
                   else finish(True, from_blur=True))
        attach_clipboard_and_context_menu(entry, self.C)
        self._editor_finish = finish
        entry.focus_set()

    def _close_editor(self, save: bool = False) -> None:
        """End the inline edit the proper way (the hidden text comes back, the entry window goes),
        saving what was typed when `save`; a value the owner rejects is dropped."""
        finish = getattr(self, "_editor_finish", None)
        if self._editor is not None and finish is not None:
            if save:
                finish(True, True)
            if self._editor is not None:
                finish(False)
        if self._editor is not None:
            try:
                self._editor.destroy()
            except tk.TclError:
                pass
            self._editor = None
        self._editor_finish = None

    @property
    def editor(self) -> Optional[tk.Entry]:
        return self._editor
