"""Mod "apps": modal choice of the proxies of one type for a subgroup ("discord1.vless").

Top: search by name with autocomplete (a list of matches under the field: arrows / Enter / Esc / click).
Below: filters - WorkSpace first (the main one: "Все WorkSpace" + workspaces.load(), membership by NODE
"workspaces"), then the group ("Все группы" + proxy_groups.load_groups(), by NODE "groups"); then the proxies of
this type only (NODE "proto") with check boxes: user's name, port, running dot, service name in grey. The chosen
ones are on top in their order (↑↓ or dragging by ≡ change it = the fallback order). No filter -> every proxy of the type.

A host without "proto" / "groups" / "workspaces" in NODE_LIST (older vless2socks): the type cannot be told -
every proxy is shown with a note, filters off.

HopPicker - the same dialog in the single-choice mode for a hop of a chain (the mini editor of a chain, MODS_CONTRACT.md
"Mod apps: a chain inside an application"): proxies of every type with a type filter (the CHAIN_PROTOS of the
chains first), for hop 1 also the groups of the applications; a hop that cannot take that place is shown grayed with
the reason (`problem(hop) -> str`, chains_model.hop_problem). A click on an allowed row is the choice.

The logic is pure (filter_nodes, suggest, legacy_nodes, hop_rows) for the tests; the dialog grabs only when really
shown (show()), tests build it and call its methods without show().
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Optional, Sequence

import apps_host
from apps_texts import t

ALL = ""            # "no filter" value of the WorkSpace / group filters


# ── pure logic ──
def legacy_nodes(nodes: Iterable[dict]) -> bool:
    """True when the host gives no type of proxy (older vless2socks without NODE "proto")."""
    nodes = list(nodes or [])
    return bool(nodes) and not any("proto" in n for n in nodes)


def _text(node: dict) -> str:
    return " ".join(str(x) for x in (apps_host.shown_name(node), node.get("sid") or "", node.get("port") or "")).lower()


def filter_nodes(nodes: Iterable[dict], proto: str, query: str = "", workspace: str = ALL, group: str = ALL,
                 selected: Sequence[str] = ()) -> list[dict]:
    """Proxies to list: the chosen ones first (in their order, always shown - so they can be unchecked), then the
    other proxies of type `proto` ("" - of any type) that pass the search text and the WorkSpace / group filters,
    in host order.
    A node without "proto" / "workspaces" / "groups" passes that filter (an older host cannot tell)."""
    nodes = [n for n in nodes or [] if isinstance(n, dict) and n.get("sid")]
    by_sid = {str(n["sid"]): n for n in nodes}
    out = [by_sid[s] for s in selected if s in by_sid]
    chosen = set(selected)
    q = " ".join(str(query or "").lower().split())
    for n in nodes:
        if n["sid"] in chosen:
            continue
        if proto and "proto" in n and n.get("proto") != proto:       # proto "": any type (hop picker)
            continue
        if workspace and "workspaces" in n and workspace not in (n.get("workspaces") or []):
            continue
        if group and "groups" in n and group not in (n.get("groups") or []):
            continue
        if q and q not in _text(n):
            continue
        out.append(n)
    return out


def suggest(nodes: Iterable[dict], text: str, proto: str = "", limit: int = 8) -> list[str]:
    """Names for the autocomplete under the search field: names starting with the text first, then the ones
    containing it; unique, case-insensitive; only proxies of `proto` when given (and the host knows types)."""
    q = " ".join(str(text or "").lower().split())
    if not q:
        return []
    starts, contains, seen = [], [], set()
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        if proto and "proto" in n and n.get("proto") != proto:
            continue
        name = apps_host.shown_name(n)
        key = name.lower()
        if not name or key in seen:
            continue
        if key.startswith(q):
            starts.append(name)
            seen.add(key)
        elif q in key or q in str(n.get("sid") or "").lower():
            contains.append(name)
            seen.add(key)
    return (starts + contains)[:limit]


def dropped(items: list, sid: str, before: Optional[str]) -> list:
    """`sid` put right before `before` (None: last)."""
    if sid not in items:
        return list(items)
    out = [s for s in items if s != sid]
    out.insert(out.index(before) if before in out else len(out), sid)
    return out


def moved(items: list, sid: str, delta: int) -> list:
    out = list(items)
    if sid not in out:
        return out
    i = out.index(sid)
    j = i + delta
    if 0 <= j < len(out):
        out[i], out[j] = out[j], out[i]
    return out


# ── dialog ──
class ProxyPicker:
    """Toplevel over `parent`; `result` = the chosen service names in order (None = cancelled)."""

    def __init__(self, parent, proto: str, nodes: Optional[list], selected: Sequence[str] = (),
                 colors: Optional[dict] = None, workspaces: Optional[list] = None, groups: Optional[list] = None,
                 title_suffix: str = "", scale: float = 1.0) -> None:
        import tkinter as tk
        import apps_model
        self.tk = tk
        self.C = colors or {}
        self.scale = scale
        self.proto = proto
        self.nodes = [n for n in (nodes or []) if isinstance(n, dict) and n.get("sid")]
        self.legacy = legacy_nodes(self.nodes)
        self.selected: list[str] = list(dict.fromkeys(s for s in selected if s))
        self.result: Optional[list[str]] = None
        if workspaces is None:
            try:
                import workspaces as ws_mod
                workspaces = ws_mod.load()
            except Exception:
                workspaces = []
        if groups is None:
            try:
                import proxy_groups
                groups = proxy_groups.load_groups()
            except Exception:
                groups = []
        self.ws_items = [(ALL, t("all_ws"))] + [(w["id"], w["name"]) for w in workspaces]
        self.group_items = [(ALL, t("all_groups"))] + [(g["id"], g["name"]) for g in groups]
        self.workspace = ALL
        self.group = ALL
        self.query = ""
        self.sugg_items: list[str] = []
        C = self.C
        w = self.win = tk.Toplevel(parent)
        w.withdraw()
        w.title(t("pick_title", proto=apps_model.proto_title(proto)) + (f" - {title_suffix}" if title_suffix else ""))
        w.configure(bg=C.get("bg", "#1e1e2e"))
        w.transient(parent)
        w.minsize(self.px(380), self.px(360))
        w.geometry(f"{self.px(460)}x{self.px(520)}")
        w.protocol("WM_DELETE_WINDOW", self.cancel)
        self._build()
        self.render()

    def px(self, v: float) -> int:
        return int(round(v * self.scale))

    def _c(self, key: str, default: str = "#cdd6f4") -> str:
        return self.C.get(key, default)

    def _build(self) -> None:
        tk = self.tk
        w = self.win
        bg, surface = self._c("bg", "#1e1e2e"), self._c("surface", "#181825")
        top = tk.Frame(w, bg=surface)
        top.pack(fill=tk.X)
        tk.Label(top, text=t("pick_search"), bg=surface, fg=self._c("subtext"), font=("Segoe UI", 8)).pack(
            anchor="w", padx=self.px(12), pady=(self.px(8), 0))
        box = tk.Frame(top, bg=self._c("control", "#313244"), highlightthickness=1,
                       highlightbackground=self._c("hover", "#45475a"), highlightcolor=self._c("blue", "#89b4fa"))
        box.pack(fill=tk.X, padx=self.px(12), pady=(self.px(2), self.px(6)))
        tk.Label(box, text="🔎", bg=self._c("control", "#313244"), fg=self._c("muted"), font=("Segoe UI", 9)).pack(
            side=tk.LEFT, padx=(self.px(6), 0))
        self.search_var = tk.StringVar(master=w)
        self.entry = tk.Entry(box, textvariable=self.search_var, bg=self._c("control", "#313244"), fg=self._c("text"),
                              insertbackground=self._c("text"), relief=tk.FLAT, font=("Segoe UI", 10), bd=0)
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=self.px(6), pady=self.px(5))
        self.search_var.trace_add("write", lambda *_: self.on_search())
        self.entry.bind("<Down>", lambda e: self.sugg_move(1))
        self.entry.bind("<Up>", lambda e: self.sugg_move(-1))
        self.entry.bind("<Return>", lambda e: self.sugg_pick())
        self.entry.bind("<Escape>", lambda e: self.on_escape())
        self.search_box = box
        # the list of matches: placed under the field, over the rest of the window
        self.sugg = tk.Listbox(w, bg=self._c("card", "#252538"), fg=self._c("text"), font=("Segoe UI", 10),
                               selectbackground=self._c("hover", "#45475a"), selectforeground=self._c("text"),
                               activestyle="none", relief=tk.FLAT, highlightthickness=1,
                               highlightbackground=self._c("blue", "#89b4fa"), bd=0, exportselection=False)
        self.sugg.bind("<ButtonRelease-1>", lambda e: self.sugg_pick())

        flt = tk.Frame(w, bg=bg)
        flt.pack(fill=tk.X, padx=self.px(12), pady=(self.px(6), self.px(2)))
        self.ws_var = tk.StringVar(master=w, value=self.ws_items[0][1])
        self.group_var = tk.StringVar(master=w, value=self.group_items[0][1])
        self.ws_menu = self._option(flt, self.ws_var, self.ws_items, self.set_workspace)
        self.ws_menu.pack(side=tk.LEFT)
        self.group_menu = self._option(flt, self.group_var, self.group_items, self.set_group)
        self.group_menu.pack(side=tk.LEFT, padx=(self.px(6), 0))
        self.note = tk.Label(w, text=t("pick_old_host") if self.legacy else "", bg=bg, fg=self._c("yellow"),
                             font=("Segoe UI", 8), anchor="w", justify=tk.LEFT, wraplength=self.px(420))
        if self.legacy:
            self.note.pack(fill=tk.X, padx=self.px(12))
            self.ws_menu.configure(state=tk.DISABLED)
            self.group_menu.configure(state=tk.DISABLED)

        bottom = tk.Frame(w, bg=surface)
        bottom.pack(side=tk.BOTTOM, fill=tk.X)
        self.lbl_count = tk.Label(bottom, text="", bg=surface, fg=self._c("subtext"), font=("Segoe UI", 9))
        self.lbl_count.pack(side=tk.LEFT, padx=self.px(12), pady=self.px(8))
        self.btn_cancel = self._button(bottom, t("pick_cancel"), self._c("subtext"), self.cancel)
        self.btn_cancel.pack(side=tk.RIGHT, padx=(self.px(4), self.px(12)), pady=self.px(8))
        self.btn_ok = self._button(bottom, t("pick_ok"), self._c("green", "#a6e3a1"), self.ok)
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
        w.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(int(-e.delta / 120), "units"))

    def _button(self, parent, text, fg, command, font=9):
        tk = self.tk
        b = tk.Label(parent, text=text, bg=self._c("control", "#313244"), fg=fg, cursor="hand2",
                     font=("Segoe UI", font, "bold"), padx=self.px(10), pady=self.px(3))
        b.bind("<Button-1>", lambda e: command())
        b.bind("<Enter>", lambda e: b.configure(bg=self._c("hover", "#45475a")))
        b.bind("<Leave>", lambda e: b.configure(bg=self._c("control", "#313244")))
        return b

    def _option(self, parent, var, items, on_pick):
        tk = self.tk
        mb = tk.Menubutton(parent, textvariable=var, bg=self._c("control", "#313244"), fg=self._c("text"),
                           activebackground=self._c("hover", "#45475a"), activeforeground=self._c("text"),
                           relief=tk.FLAT, font=("Segoe UI", 9), padx=self.px(8), pady=self.px(3), indicatoron=False,
                           cursor="hand2", direction="below")
        menu = tk.Menu(mb, tearoff=0, bg=self._c("surface", "#181825"), fg=self._c("text"),
                       activebackground=self._c("hover", "#45475a"))
        for value, label in items:
            menu.add_command(label=label, command=lambda v=value, lb=label: (var.set(lb + " ▾"), on_pick(v)))
        mb.configure(menu=menu)
        var.set(var.get() + " ▾")
        return mb

    # ── filters / search ──
    def set_workspace(self, ws_id: str) -> None:
        self.workspace = ws_id
        self.render()

    def set_group(self, group_id: str) -> None:
        self.group = group_id
        self.render()

    def on_search(self) -> None:
        self.query = self.search_var.get()
        self.sugg_items = suggest(self.nodes, self.query, "" if self.legacy else self.proto)
        self._show_sugg()
        self.render()

    def _show_sugg(self) -> None:
        tk = self.tk
        lb = self.sugg
        lb.delete(0, tk.END)
        exact = len(self.sugg_items) == 1 and self.sugg_items[0].lower() == self.query.strip().lower()
        if not self.sugg_items or exact:
            lb.place_forget()
            return
        for name in self.sugg_items:
            lb.insert(tk.END, name)
        lb.configure(height=min(len(self.sugg_items), 8))
        self.win.update_idletasks()
        x = self.search_box.winfo_x()
        y = self.search_box.winfo_y() + self.search_box.winfo_height() + self.search_box.master.winfo_y()
        lb.place(x=x, y=y, width=self.search_box.winfo_width())
        lb.lift()

    def sugg_visible(self) -> bool:
        return bool(self.sugg.winfo_manager())

    def sugg_move(self, delta: int) -> str:
        if not self.sugg_visible():
            return "break"
        size = self.sugg.size()
        cur = self.sugg.curselection()
        i = (cur[0] + delta) if cur else (0 if delta > 0 else size - 1)
        i = max(0, min(size - 1, i))
        self.sugg.selection_clear(0, self.tk.END)
        self.sugg.selection_set(i)
        self.sugg.see(i)
        return "break"

    def sugg_pick(self) -> str:
        if not self.sugg_visible():
            return "break"
        cur = self.sugg.curselection()
        i = cur[0] if cur else 0
        if 0 <= i < len(self.sugg_items):
            self.search_var.set(self.sugg_items[i])
            self.entry.icursor(self.tk.END)
        self.sugg.place_forget()
        return "break"

    def on_escape(self) -> str:
        if self.sugg_visible():
            self.sugg.place_forget()
        elif self.search_var.get():
            self.search_var.set("")
        else:
            self.cancel()
        return "break"

    # ── list ──
    def visible(self) -> list[dict]:
        if self.legacy:
            return filter_nodes(self.nodes, self.proto, self.query, ALL, ALL, self.selected)
        return filter_nodes(self.nodes, self.proto, self.query, self.workspace, self.group, self.selected)

    def toggle(self, sid: str) -> None:
        if sid in self.selected:
            self.selected.remove(sid)
        else:
            self.selected.append(sid)
        self.render()

    def move(self, sid: str, delta: int) -> None:
        self.selected = moved(self.selected, sid, delta)
        self.render()

    def grip_release(self, sid: str, y_root: int) -> None:
        """The ≡ of a chosen row let go at screen height y_root: the row takes the place among the chosen shown."""
        below = [s for s in self.selected if s != sid and s in self.rows
                 and self.rows[s].winfo_rooty() + self.rows[s].winfo_height() / 2 >= y_root]
        order = dropped(self.selected, sid, below[0] if below else None)
        if order != self.selected:
            self.selected = order
            self.render()

    def render(self) -> None:
        tk = self.tk
        for c in self.list.winfo_children():
            c.destroy()
        self.rows: dict[str, Any] = {}
        self.grips: dict[str, Any] = {}
        known = {n["sid"] for n in self.nodes}
        bg, card = self._c("bg", "#1e1e2e"), self._c("card", "#252538")
        # chosen proxies the host does not know (deleted): still listed, so they can be unchecked
        for sid in [s for s in self.selected if s not in known]:
            self._row({"sid": sid, "name": sid, "unknown": True}, card)
        shown = self.visible()
        for n in shown:
            self._row(n, card if n["sid"] in self.selected else bg)
        if not shown and not self.selected:
            tk.Label(self.list, text=t("pick_none"), bg=bg, fg=self._c("muted"), font=("Segoe UI", 9)).pack(
                anchor="w", padx=self.px(8), pady=self.px(10))
        self.lbl_count.configure(text=t("pick_selected", n=len(self.selected)))

    def _row(self, node: dict, row_bg: str) -> None:
        tk = self.tk
        sid = str(node["sid"])
        chosen = sid in self.selected
        row = tk.Frame(self.list, bg=row_bg)
        row.pack(fill=tk.X, pady=(0, self.px(1)), padx=(0, self.px(6)))
        var = tk.BooleanVar(master=self.win, value=chosen)
        cb = tk.Checkbutton(row, variable=var, command=lambda: self.toggle(sid), bg=row_bg,
                            activebackground=row_bg, selectcolor=self._c("control", "#313244"),
                            fg=self._c("text"), bd=0, highlightthickness=0)
        cb.var = var                                  # kept alive: a collected variable unchecks the box
        cb.pack(side=tk.LEFT, padx=(self.px(4), 0))
        running = node.get("running")
        tk.Label(row, text="●", bg=row_bg, font=("Segoe UI", 9),
                 fg=self._c("green", "#a6e3a1") if running else self._c("muted", "#6c7086")).pack(side=tk.LEFT)
        name = tk.Label(row, text=apps_host.shown_name(node, sid), bg=row_bg, fg=self._c("text"),
                        font=("Segoe UI", 10, "bold" if chosen else "normal"), anchor="w")
        name.pack(side=tk.LEFT, padx=(self.px(4), 0))
        name.bind("<Button-1>", lambda e: self.toggle(sid))
        port = apps_host.node_port(node) if not node.get("unknown") else None
        extra = f":{port}" if port else t("pick_unknown")
        tk.Label(row, text=extra, bg=row_bg, fg=self._c("subtext"), font=("Segoe UI", 9)).pack(
            side=tk.LEFT, padx=(self.px(6), 0))
        tk.Label(row, text=sid, bg=row_bg, fg=self._c("muted"), font=("Segoe UI", 8)).pack(
            side=tk.LEFT, padx=(self.px(6), 0))
        if chosen:
            for text, delta in (("↓", 1), ("↑", -1)):
                self._button(row, text, self._c("subtext"), lambda d=delta: self.move(sid, d)).pack(
                    side=tk.RIGHT, padx=self.px(1), pady=self.px(1))
            grip = tk.Label(row, text="≡", bg=row_bg, fg=self._c("subtext"), font=("Segoe UI", 11),
                            cursor="sb_v_double_arrow")
            grip.pack(side=tk.RIGHT, padx=self.px(4))
            grip.bind("<ButtonRelease-1>", lambda e: self.grip_release(sid, e.y_root))
            self.grips[sid] = grip
        self.rows[sid] = row

    # ── result ──
    def ok(self) -> None:
        self.result = list(self.selected)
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

    def show(self) -> Optional[list[str]]:
        """Modal: shown over the parent, grab, wait; returns the result."""
        w = self.win
        w.update_idletasks()
        parent = w.master
        try:
            x = parent.winfo_rootx() + max(0, (parent.winfo_width() - w.winfo_width()) // 2)
            y = parent.winfo_rooty() + self.px(40)
            w.geometry(f"+{x}+{y}")
        except self.tk.TclError:
            pass
        w.deiconify()
        w.lift()
        try:
            w.grab_set()
        except self.tk.TclError:
            pass
        self.entry.focus_set()
        w.wait_window()
        return self.result


def pick(parent, proto: str, nodes, selected=(), colors=None, title_suffix: str = "", scale: float = 1.0,
         factory: Callable[..., ProxyPicker] = ProxyPicker) -> Optional[list[str]]:
    return factory(parent, proto, nodes, selected, colors=colors, title_suffix=title_suffix, scale=scale).show()


# ── a hop of a chain: one choice ──
def hop_rows(nodes: Iterable[dict], problem: Callable[[dict], str], groups: Sequence[tuple[str, str]] = (),
             query: str = "", proto: str = "", workspace: str = ALL, group: str = ALL) -> list[dict]:
    """Rows of the hop picker: {"hop": {"kind", "ref"}, "title", "node", "reason"}. The groups of the applications
    (`groups` = [(ref "discord1.vless", title "Приложение1 › Discord · VLESS")], only offered for hop 1) come first,
    then the proxies (filter_nodes with proto "" = any type); the allowed ones first, the grayed ones (reason from
    `problem(hop)`) after them, each part in its order."""
    q = " ".join(str(query or "").lower().split())
    allowed, blocked = [], []
    for ref, title in groups:
        if q and q not in f"{title} {ref}".lower():
            continue
        if proto and ref.rsplit(".", 1)[-1] != proto:
            continue
        hop = {"kind": "group", "ref": ref}
        reason = problem(hop) or ""
        (blocked if reason else allowed).append({"hop": hop, "title": title, "node": None, "reason": reason})
    for n in filter_nodes(nodes, proto, query, workspace, group):
        hop = {"kind": "proxy", "ref": str(n["sid"])}
        reason = problem(hop) or ""
        (blocked if reason else allowed).append({"hop": hop, "title": apps_host.shown_name(n), "node": n,
                                                 "reason": reason})
    return allowed + blocked


class HopPicker(ProxyPicker):
    """ProxyPicker in the single-choice mode: `result` = the chosen hop {"kind", "ref"} (None = cancelled)."""

    def __init__(self, parent, nodes: Optional[list], problem: Callable[[dict], str], current: Optional[dict] = None,
                 groups_items: Sequence[tuple[str, str]] = (), protos: Sequence[str] = (), title: str = "",
                 colors: Optional[dict] = None, workspaces: Optional[list] = None, groups: Optional[list] = None,
                 scale: float = 1.0) -> None:
        import apps_model
        self.problem = problem
        self.current = dict(current) if current else None
        self.groups_items = list(groups_items)
        # the type filter: the allowed types first (CHAIN_PROTOS), then the others
        order = list(protos) + [p for p in apps_model.PROXY_PROTOS if p not in protos]
        self.proto_items = [(ALL, t("all_protos"))] + [(p, apps_model.proto_title(p)) for p in order]
        self.proto_filter = ALL
        self.hop_result: Optional[dict] = None
        super().__init__(parent, "", nodes, (), colors=colors, workspaces=workspaces, groups=groups, scale=scale)
        self.win.title(title or t("hop_pick_title"))
        flt = self.ws_menu.master
        self.proto_var = self.tk.StringVar(master=self.win, value=self.proto_items[0][1])
        self.proto_menu = self._option(flt, self.proto_var, self.proto_items, self.set_proto)
        self.proto_menu.pack(side=self.tk.LEFT, padx=(self.px(6), 0))
        self.btn_ok.pack_forget()                       # a click on a row is the choice
        self.render()

    def set_proto(self, proto: str) -> None:
        self.proto_filter = proto
        self.render()

    def rows_data(self) -> list[dict]:
        ws, grp = (ALL, ALL) if self.legacy else (self.workspace, self.group)
        return hop_rows(self.nodes, self.problem, self.groups_items, self.query, self.proto_filter, ws, grp)

    def render(self) -> None:
        if not hasattr(self, "proto_filter") or not hasattr(self, "list"):
            return
        tk = self.tk
        for c in self.list.winfo_children():
            c.destroy()
        self.rows = {}
        self.grips = {}
        self.reasons: dict[str, str] = {}
        data = self.rows_data()
        for row in data:
            self._hop_row(row)
        if not data:
            tk.Label(self.list, text=t("pick_none_any"), bg=self._c("bg", "#1e1e2e"), fg=self._c("muted"),
                     font=("Segoe UI", 9)).pack(anchor="w", padx=self.px(8), pady=self.px(10))
        self.lbl_count.configure(text=t("hop_pick_hint"))

    def _hop_row(self, row: dict) -> None:
        tk = self.tk
        hop, node, reason = row["hop"], row["node"], row["reason"]
        key = f"{hop['kind']}:{hop['ref']}"
        current = self.current is not None and self.current.get("kind") == hop["kind"] \
            and self.current.get("ref") == hop["ref"]
        bg = self._c("card", "#252538") if current else self._c("bg", "#1e1e2e")
        fg = self._c("muted", "#6c7086") if reason else self._c("text")
        line = tk.Frame(self.list, bg=bg)
        line.pack(fill=tk.X, pady=(0, self.px(1)), padx=(0, self.px(6)))
        top = tk.Frame(line, bg=bg)
        top.pack(fill=tk.X)
        if node is None:
            mark, mark_fg = "▣", self._c("purple", "#cba6f7")
        else:
            mark, mark_fg = "●", self._c("green", "#a6e3a1") if node.get("running") else self._c("muted", "#6c7086")
        tk.Label(top, text=mark, bg=bg, fg=mark_fg if not reason else self._c("hover", "#45475a"),
                 font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(self.px(6), 0))
        tk.Label(top, text=row["title"], bg=bg, fg=fg, font=("Segoe UI", 10, "bold" if current else "normal"),
                 anchor="w").pack(side=tk.LEFT, padx=(self.px(4), 0))
        if node is not None:
            import apps_model
            proto = str(node.get("proto") or "")
            port = apps_host.node_port(node)
            extra = " · ".join(x for x in (apps_model.proto_title(proto) if proto else "", f":{port}" if port else "")
                               if x)
            tk.Label(top, text=extra, bg=bg, fg=self._c("muted") if reason else self._c("purple", "#cba6f7"),
                     font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(self.px(6), 0))
        tk.Label(top, text=hop["ref"], bg=bg, fg=self._c("muted"), font=("Segoe UI", 8)).pack(
            side=tk.LEFT, padx=(self.px(6), 0))
        if reason:
            tk.Label(line, text=reason, bg=bg, fg=self._c("muted", "#6c7086"), font=("Segoe UI", 8), anchor="w",
                     justify=tk.LEFT, wraplength=self.px(400)).pack(fill=tk.X, padx=(self.px(22), 0))
            self.reasons[key] = reason
        else:
            for w in [line, top] + list(top.winfo_children()):
                w.configure(cursor="hand2")
                w.bind("<Button-1>", lambda e, h=hop: self.choose(h))
        self.rows[key] = line

    def choose(self, hop: dict) -> None:
        if self.problem(hop):
            return
        self.hop_result = {"kind": hop["kind"], "ref": hop["ref"]}
        self.result = [hop["ref"]]
        self._close()

    def cancel(self) -> None:
        self.hop_result = None
        super().cancel()

    def show_hop(self) -> Optional[dict]:
        self.show()
        return self.hop_result


def pick_hop(parent, nodes, problem: Callable[[dict], str], current: Optional[dict] = None,
             groups_items: Sequence[tuple[str, str]] = (), protos: Sequence[str] = (), title: str = "",
             colors=None, scale: float = 1.0, factory: Callable[..., HopPicker] = HopPicker) -> Optional[dict]:
    """Modal choice of one hop; None = cancelled."""
    return factory(parent, nodes, problem, current, groups_items=groups_items, protos=protos, title=title,
                   colors=colors, scale=scale).show_hop()
