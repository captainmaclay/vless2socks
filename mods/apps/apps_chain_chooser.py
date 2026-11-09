"""Mod "apps": modal choice of an assembled chain for an application ("Выбрать ▾" / "Другая ▾" of the mini editor).

Top: search by name. Below: every chain of "chains" (a service On-Bridge one marked "будет создана копия": the
application gets its copy, never the original - apps_console.use_chain, 09.11.2026), each shown as
its picture - a compact chain_strip.ChainStrip of its view (the view the mod "chains" sends with VIEWS, without that
mod - chain_strip.view_of), only to look at (no edit callbacks); under it "для: ... · используют: ...". The chain the
application uses now is outlined. A click selects, a double click / "Выбрать" / Enter chooses and closes, Esc /
"Отмена" cancels. The result is the chain id (apps_console.use_chain does the rest).

An item: {"id", "name", "view": ChainView, "owner": str (label), "users": [str], "search": str}. filter_items is pure
(tests); the dialog grabs only when really shown (show()), tests build it and call its methods without show().

SetChoice / pick_set_choice: one step of the wizard "⚡ Цепочка из избранного…" (apps_console.favorites_chain) -
the favorites (chains "sets") that fit the hop with their counts; the result is a set id, NEW_SET (then the set
dialog chains_picker.SetPicker) or None.
"""

from __future__ import annotations

from typing import Any, Callable, Optional, Sequence

from apps_texts import t


# ── pure logic ──
def filter_items(items: Sequence[dict], query: str) -> list[dict]:
    """Items whose name (or hop titles / id: the "search" text) has every word of `query`, case-insensitive."""
    words = str(query or "").lower().split()
    if not words:
        return list(items)
    out = []
    for it in items:
        text = " ".join((str(it.get("name") or ""), str(it.get("search") or ""), str(it.get("id") or ""))).lower()
        if all(w in text for w in words):
            out.append(it)
    return out


def info_line(item: dict) -> str:
    """"для: Приложение1 › Discord · используют: Приложение1 › Discord, Приложение2 › Telegram"."""
    parts = []
    if item.get("owner"):
        parts.append(t("chooser_for", owner=item["owner"]))
    users = [str(u) for u in item.get("users") or [] if u]
    parts.append(t("chooser_users", users=", ".join(users)) if users else t("chooser_no_users"))
    return " · ".join(parts)


# ── the dialog ──
class ChainChooser:
    """Toplevel over `parent`; `result` = the chosen chain id (None = cancelled)."""

    def __init__(self, parent, items: Sequence[dict], current: str = "", title: str = "",
                 colors: Optional[dict] = None, scale: float = 1.0) -> None:
        import tkinter as tk
        self.tk = tk
        self.C = colors or {}
        self.scale = scale
        self.items = [it for it in items if it.get("id") and it.get("view") is not None]
        self.current = str(current or "")
        self.selected = self.current if any(it["id"] == self.current for it in self.items) else ""
        self.query = ""
        self.result: Optional[str] = None
        self.cards: dict[str, Any] = {}
        self.strips: dict[str, Any] = {}
        w = self.win = tk.Toplevel(parent)
        w.withdraw()
        w.title(title or t("chooser_title_plain"))
        w.configure(bg=self._c("bg", "#1e1e2e"))
        w.transient(parent)
        w.minsize(self.px(520), self.px(360))
        w.geometry(f"{self.px(720)}x{self.px(560)}")
        w.protocol("WM_DELETE_WINDOW", self.cancel)
        self._build()
        self.render()

    def px(self, v: float) -> int:
        return int(round(v * self.scale))

    def _c(self, key: str, default: str = "#cdd6f4") -> str:
        return self.C.get(key, default)

    def _button(self, parent, text, fg, command, font=9):
        tk = self.tk
        b = tk.Label(parent, text=text, bg=self._c("control", "#313244"), fg=fg, cursor="hand2",
                     font=("Segoe UI", font, "bold"), padx=self.px(10), pady=self.px(3))
        b.bind("<Button-1>", lambda e: command())
        b.bind("<Enter>", lambda e: b.configure(bg=self._c("hover", "#45475a")))
        b.bind("<Leave>", lambda e: b.configure(bg=self._c("control", "#313244")))
        return b

    def _build(self) -> None:
        tk = self.tk
        w = self.win
        bg, surface = self._c("bg", "#1e1e2e"), self._c("surface", "#181825")
        top = tk.Frame(w, bg=surface)
        top.pack(fill=tk.X)
        tk.Label(top, text=t("chooser_search"), bg=surface, fg=self._c("subtext"), font=("Segoe UI", 8)).pack(
            anchor="w", padx=self.px(12), pady=(self.px(8), 0))
        box = tk.Frame(top, bg=self._c("control", "#313244"), highlightthickness=1,
                       highlightbackground=self._c("hover", "#45475a"), highlightcolor=self._c("blue", "#89b4fa"))
        box.pack(fill=tk.X, padx=self.px(12), pady=(self.px(2), self.px(8)))
        tk.Label(box, text="🔎", bg=self._c("control", "#313244"), fg=self._c("muted"), font=("Segoe UI", 9)).pack(
            side=tk.LEFT, padx=(self.px(6), 0))
        self.search_var = tk.StringVar(master=w)
        self.entry = tk.Entry(box, textvariable=self.search_var, bg=self._c("control", "#313244"), fg=self._c("text"),
                              insertbackground=self._c("text"), relief=tk.FLAT, font=("Segoe UI", 10), bd=0)
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=self.px(6), pady=self.px(5))
        self.search_var.trace_add("write", lambda *_: self.set_query(self.search_var.get()))
        w.bind("<Escape>", lambda e: self.cancel())
        w.bind("<Return>", lambda e: self.ok())

        bottom = tk.Frame(w, bg=surface)
        bottom.pack(side=tk.BOTTOM, fill=tk.X)
        self.lbl_count = tk.Label(bottom, text="", bg=surface, fg=self._c("subtext"), font=("Segoe UI", 9),
                                  anchor="w")
        self.lbl_count.pack(side=tk.LEFT, padx=self.px(12), pady=self.px(8))
        self.btn_cancel = self._button(bottom, t("chooser_cancel"), self._c("subtext"), self.cancel)
        self.btn_cancel.pack(side=tk.RIGHT, padx=(self.px(4), self.px(12)), pady=self.px(8))
        self.btn_ok = self._button(bottom, t("chooser_ok"), self._c("green", "#a6e3a1"), self.ok)
        self.btn_ok.pack(side=tk.RIGHT, padx=self.px(4), pady=self.px(8))

        body = tk.Frame(w, bg=bg)
        body.pack(fill=tk.BOTH, expand=True, padx=(self.px(8), 0), pady=self.px(4))
        self.canvas = tk.Canvas(body, bg=bg, highlightthickness=0, bd=0)
        sb = tk.Scrollbar(body, orient=tk.VERTICAL, command=self.canvas.yview, width=10)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.list = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window(0, 0, window=self.list, anchor="nw")
        self.list.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._win, width=e.width))
        w.bind("<MouseWheel>", self._on_wheel)
        self.empty = tk.Label(self.list, text="", bg=bg, fg=self._c("subtext"), font=("Segoe UI", 9),
                              anchor="w", justify=tk.LEFT, wraplength=self.px(480))
        self.empty.bind("<Configure>", lambda e: self.empty.configure(wraplength=max(self.px(200), e.width - 8)))
        for it in self.items:
            self._card(it)

    def _on_wheel(self, e) -> None:
        if self.canvas.yview() != (0.0, 1.0):
            self.canvas.yview_scroll(int(-e.delta / 120), "units")

    def _card(self, item: dict) -> None:
        """One chain: its picture (read-only) + the owner / users line; a click selects, a double click chooses."""
        tk = self.tk
        import chain_strip
        cid = item["id"]
        card_bg = self._c("card", "#252538")
        card = tk.Frame(self.list, bg=card_bg, highlightthickness=self.px(2),
                        highlightbackground=self._c("hover", "#45475a"))
        strip = chain_strip.ChainStrip(card, item["view"], compact=True, colors=self.C, scale=self.scale,
                                       bg=card_bg)
        strip.pack(fill=tk.X)
        # only to look at: no ( + ) and no links to them (nothing to add here)
        for lbl in (strip.plus_left, strip.plus_right, strip.link_left, strip.link_right):
            lbl.configure(text="", cursor="arrow", padx=0)
            for seq in ("<Button-1>", "<Enter>", "<Leave>"):
                lbl.unbind(seq)
        foot = tk.Frame(card, bg=card_bg)
        foot.pack(fill=tk.X, padx=self.px(8), pady=(0, self.px(5)))
        mark = tk.Label(foot, text=t("chooser_current") if cid == self.current else "", bg=card_bg,
                        fg=self._c("peach", "#fab387"), font=("Segoe UI", 8, "bold"))
        if cid == self.current:
            mark.pack(side=tk.LEFT, padx=(0, self.px(6)))
        problem = str(item.get("problem") or "")
        text = info_line(item)
        if item.get("service"):                    # never used itself: the application gets its copy
            service = t("chooser_service_clone", name=item["clone"]) if item.get("clone") else t("chooser_service")
            text = service + " · " + text
        if problem:
            text += " · " + t("chooser_blocked", why=problem)
        info = tk.Label(foot, text=text, bg=card_bg, fg=self._c("yellow", "#f9e2af") if problem else
                        self._c("subtext"), font=("Segoe UI", 8), anchor="w", justify=tk.LEFT,
                        wraplength=self.px(560))
        info.pack(side=tk.LEFT, fill=tk.X, expand=True)
        info.bind("<Configure>", lambda e: info.configure(wraplength=max(self.px(160), e.width - 4)))
        self._bind_tree(card, cid)
        card.info = info
        self.cards[cid] = card
        self.strips[cid] = strip

    def _bind_tree(self, widget, cid: str) -> None:
        widget.bind("<Button-1>", lambda e: self.select(cid), add="+")
        widget.bind("<Double-Button-1>", lambda e: self.choose(cid), add="+")
        for child in widget.winfo_children():
            self._bind_tree(child, cid)

    # ── list ──
    def visible(self) -> list[dict]:
        return filter_items(self.items, self.query)

    def set_query(self, query: str) -> None:
        self.query = str(query or "")
        self.render()

    def render(self) -> None:
        tk = self.tk
        for card in self.cards.values():
            card.pack_forget()
        self.empty.pack_forget()
        shown = self.visible()
        for it in shown:
            self.cards[it["id"]].pack(fill=tk.X, padx=(0, self.px(6)), pady=(0, self.px(6)))
        if not self.items:
            self.empty.configure(text=t("chooser_empty"))
            self.empty.pack(fill=tk.X, padx=self.px(8), pady=self.px(12))
        elif not shown:
            self.empty.configure(text=t("chooser_no_match"))
            self.empty.pack(fill=tk.X, padx=self.px(8), pady=self.px(12))
        self.lbl_count.configure(text=t("chooser_count", n=len(shown), all=len(self.items)) if self.items else "")
        self.paint()
        try:
            self.canvas.yview_moveto(0)
        except self.tk.TclError:
            pass

    def border_of(self, cid: str) -> str:
        """Outline: blue - selected, peach - the chain of the application now, else the quiet border."""
        if cid == self.selected:
            return self._c("blue", "#89b4fa")
        if cid == self.current:
            return self._c("peach", "#fab387")
        return self._c("hover", "#45475a")

    def paint(self) -> None:
        for cid, card in self.cards.items():
            card.configure(highlightbackground=self.border_of(cid))
        ok = bool(self.selected) and any(it["id"] == self.selected for it in self.visible())
        self.btn_ok.configure(fg=self._c("green", "#a6e3a1") if ok else self._c("muted", "#6c7086"),
                              cursor="hand2" if ok else "arrow")

    # ── result ──
    def blocked(self, cid: str) -> str:
        """Why the chain cannot be chosen ("" - it can): a service chain held by another application / chain."""
        it = next((i for i in self.items if i["id"] == cid), None)
        return str((it or {}).get("problem") or "")

    def select(self, cid: str) -> None:
        if cid in self.cards and not self.blocked(cid):
            self.selected = cid
            self.paint()

    def choose(self, cid: str) -> None:
        if cid in self.cards and not self.blocked(cid):
            self.selected = cid
            self.ok()

    def ok(self) -> None:
        if not self.selected or not any(it["id"] == self.selected for it in self.visible()):
            return
        if self.blocked(self.selected):
            return
        self.result = self.selected
        self._close()

    def cancel(self) -> None:
        self.result = None
        self._close()

    def _close(self) -> None:
        try:
            self.win.update_idletasks()               # the strips' pending re-layouts run before they are gone
            self.win.grab_release()
        except self.tk.TclError:
            pass
        try:
            self.win.destroy()
        except self.tk.TclError:
            pass

    def show(self) -> Optional[str]:
        """Modal: shown over the parent, grab, wait; returns the chosen chain id or None."""
        w = self.win
        w.update_idletasks()
        parent = w.master
        try:
            x = parent.winfo_rootx() + max(0, (parent.winfo_width() - w.winfo_width()) // 2)
            y = parent.winfo_rooty() + self.px(40)
            w.geometry(f"+{max(0, x)}+{max(0, y)}")
        except self.tk.TclError:
            pass
        w.deiconify()
        w.lift()
        try:
            w.grab_set()
        except self.tk.TclError:
            pass
        self.entry.focus_set()
        if self.selected in self.cards:              # the current chain is seen without scrolling
            w.after_idle(lambda: self.scroll_to(self.selected))
        w.wait_window()
        return self.result

    def scroll_to(self, cid: str) -> None:
        card = self.cards.get(cid)
        if card is None:
            return
        try:
            self.win.update_idletasks()
            total = max(1, self.list.winfo_height())
            self.canvas.yview_moveto(max(0.0, (card.winfo_y() - self.px(6)) / total))
        except self.tk.TclError:
            pass


def pick_chain(parent, items: Sequence[dict], current: str = "", title: str = "", colors=None, scale: float = 1.0,
               factory: Callable[..., ChainChooser] = ChainChooser) -> Optional[str]:
    """Modal choice of an assembled chain; None = cancelled."""
    return factory(parent, items, current, title=title, colors=colors, scale=scale).show()


# ── "⚡ Цепочка из избранного…": one step of the wizard (decision of the user 09.11.2026) ──
NEW_SET = "+new"                                  # the result "create new favorites" (the SetPicker comes next)


class SetChoice:
    """A step of the wizard: the favorites (sets) that fit the hop as a radio list "<name> (<count>)", a button
    "＋ Новое избранное <type>…" (result NEW_SET), "Далее" (result - the chosen set id), Esc / "Отмена" (None).
    An item: {"id", "name", "n"}. Built withdrawn; show() only when really shown (tests call the methods)."""

    def __init__(self, parent, items: Sequence[dict], head: str = "", new_label: str = "", current: str = "",
                 title: str = "", colors: Optional[dict] = None, scale: float = 1.0) -> None:
        import tkinter as tk
        self.tk = tk
        self.C = colors or {}
        self.scale = scale
        self.items = [dict(it) for it in items if it.get("id")]
        self.result: Optional[str] = None
        cur = str(current or "")
        first = self.items[0]["id"] if self.items else ""
        w = self.win = tk.Toplevel(parent)
        w.withdraw()
        w.title(title or t("fav_wizard"))
        bg, surface = self._c("bg", "#1e1e2e"), self._c("surface", "#181825")
        w.configure(bg=bg)
        w.transient(parent)
        w.minsize(self.px(380), self.px(220))
        w.protocol("WM_DELETE_WINDOW", self.cancel)
        w.bind("<Escape>", lambda e: self.cancel())
        w.bind("<Return>", lambda e: self.ok())
        self.var = tk.StringVar(master=w, value=cur if any(it["id"] == cur for it in self.items) else first)
        self.lbl_head = tk.Label(w, text=head, bg=bg, fg=self._c("text"), font=("Segoe UI", 10, "bold"),
                                 anchor="w", justify=tk.LEFT, wraplength=self.px(440))
        self.lbl_head.pack(fill=tk.X, padx=self.px(12), pady=(self.px(10), self.px(4)))
        bottom = tk.Frame(w, bg=surface)
        bottom.pack(side=tk.BOTTOM, fill=tk.X)
        self.btn_new = self._button(bottom, new_label or t("fav_new", type=""), self._c("blue", "#89b4fa"),
                                    self.new)
        self.btn_new.pack(side=tk.LEFT, padx=self.px(12), pady=self.px(8))
        self.btn_cancel = self._button(bottom, t("fav_cancel"), self._c("subtext"), self.cancel)
        self.btn_cancel.pack(side=tk.RIGHT, padx=(self.px(4), self.px(12)), pady=self.px(8))
        self.btn_ok = self._button(bottom, t("fav_next"), self._c("green", "#a6e3a1"), self.ok)
        self.btn_ok.pack(side=tk.RIGHT, padx=self.px(4), pady=self.px(8))
        body = tk.Frame(w, bg=bg)
        body.pack(fill=tk.BOTH, expand=True, padx=self.px(12), pady=self.px(4))
        self.radios: dict[str, Any] = {}
        for it in self.items:
            rb = tk.Radiobutton(body, text=t("fav_count", name=it.get("name") or it["id"], n=int(it.get("n") or 0)),
                                value=it["id"], variable=self.var, bg=bg, fg=self._c("text"),
                                selectcolor=self._c("control", "#313244"), activebackground=self._c("hover", "#45475a"),
                                activeforeground=self._c("text"), font=("Segoe UI", 9), anchor="w")
            rb.bind("<Double-Button-1>", lambda e, x=it["id"]: self.choose(x))
            rb.pack(fill=tk.X)
            self.radios[it["id"]] = rb
        self.lbl_empty = None
        if not self.items:
            self.lbl_empty = tk.Label(body, text=t("fav_none"), bg=bg, fg=self._c("subtext"), font=("Segoe UI", 9),
                                      anchor="w", justify=tk.LEFT)
            self.lbl_empty.pack(fill=tk.X)

    def px(self, v: float) -> int:
        return int(round(v * self.scale))

    def _c(self, key: str, default: str = "#cdd6f4") -> str:
        return self.C.get(key, default)

    def _button(self, parent, text, fg, command, font=9):
        tk = self.tk
        b = tk.Label(parent, text=text, bg=self._c("control", "#313244"), fg=fg, cursor="hand2",
                     font=("Segoe UI", font, "bold"), padx=self.px(10), pady=self.px(3))
        b.bind("<Button-1>", lambda e: command())
        b.bind("<Enter>", lambda e: b.configure(bg=self._c("hover", "#45475a")))
        b.bind("<Leave>", lambda e: b.configure(bg=self._c("control", "#313244")))
        return b

    def choose(self, sid: str) -> None:
        if any(it["id"] == sid for it in self.items):
            self.var.set(sid)
            self.ok()

    def ok(self) -> None:
        sid = self.var.get()
        if not any(it["id"] == sid for it in self.items):
            return
        self.result = sid
        self._close()

    def new(self) -> None:
        self.result = NEW_SET
        self._close()

    def cancel(self) -> None:
        self.result = None
        self._close()

    def _close(self) -> None:
        try:
            self.win.grab_release()
        except self.tk.TclError:
            pass
        try:
            self.win.destroy()
        except self.tk.TclError:
            pass

    def show(self) -> Optional[str]:
        """Modal: shown over the parent, grab, wait; returns a set id, NEW_SET or None."""
        w = self.win
        w.update_idletasks()
        parent = w.master
        try:
            x = parent.winfo_rootx() + max(0, (parent.winfo_width() - w.winfo_width()) // 2)
            y = parent.winfo_rooty() + self.px(60)
            w.geometry(f"+{max(0, x)}+{max(0, y)}")
        except self.tk.TclError:
            pass
        w.deiconify()
        w.lift()
        try:
            w.grab_set()
        except self.tk.TclError:
            pass
        w.focus_set()
        w.wait_window()
        return self.result


def pick_set_choice(parent, items: Sequence[dict], head: str = "", new_label: str = "", current: str = "",
                    title: str = "", colors=None, scale: float = 1.0,
                    factory: Callable[..., SetChoice] = SetChoice) -> Optional[str]:
    """Modal step of the wizard "⚡ Цепочка из избранного…": a set id, NEW_SET or None (cancelled)."""
    return factory(parent, items, head=head, new_label=new_label, current=current, title=title, colors=colors,
                   scale=scale).show()
