"""Mod "chains": modal choice of ONE hop of a chain (a new hop on the left / right, or a replacement).

Top: search by name; filters - the type ("Все типы", VLESS, WireGuard...), WorkSpace and group (as the apps picker,
by NODE "workspaces" / "groups"). The list: for place 0 (bridge1) first the groups of the applications
("Приложение1 › Discord · VLESS", apps_model.subgroups), then the proxies of vless2socks (name, port, running dot,
type, service name). A hop not allowed at that place (chains_model.hop_problem: a type that cannot be dialled
through the previous hop, a group after hop 1...) or a node reserved by another chain (NODE "reserved",
09.11.2026 - hop_problem does not check it) is grayed with the reason and cannot be chosen.
Click - choose, double click / Enter - choose and close.

A new hop (decision of the user 09.11.2026) starts with KindChooser ("Что поставить в звено?": one proxy
or favorites sets); SetsChooser marks several favorites sets for one hop, grouped by the proxy type.

The logic is pure (items, filter_items) for the tests; the dialog grabs only when really shown (show()), tests
build it and call its methods without show().
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

import chains_host
import chains_model
from chains_texts import t

ALL = ""
TYPES = (("vless", "VLESS"), ("wireguard", "WireGuard"), ("amneziawg", "AmneziaWG"), ("socks5", "SOCKS5"),
         ("openvpn", "OpenVPN"))


@dataclass
class Item:
    hop: dict                      # chains_model.hop(kind, ref)
    label: str
    proto: str
    port: Optional[int] = None
    running: Optional[bool] = None
    problem: str = ""
    group: bool = False
    workspaces: Optional[list] = None
    groups: Optional[list] = None

    @property
    def key(self) -> str:
        return f"{self.hop.get('kind')}:{self.hop.get('ref')}"


def check_hops(hops: list, index: int, mode: str) -> list:
    """The hops a candidate is checked against (chains_model.hop_problem: the hop at `index` is the replaced one):
    for a replacement the chain as it is; for an insertion a placeholder takes the new place first."""
    hops = list(hops or [])
    if mode == "replace":
        return hops
    index = max(0, min(index, len(hops)))
    return hops[:index] + [{"kind": "proxy", "ref": "<new hop>"}] + hops[index:]


def reserved_problem(node: Optional[dict], chain_id: str = "") -> str:
    """NODE "reserved" {"chain", "name"} of ANOTHER chain (not `chain_id`): "зарезервирован цепочкой <name>",
    "" - free (or held by this very chain)."""
    r = chains_model.reserved_of(node)
    if not r or str(r.get("chain") or "") == str(chain_id or ""):
        return ""
    return t("reserved_by", name=r.get("name") or r.get("chain"))


def items(hops: list, index: int, mode: str, nodes=(), apps_data=None, chain_id: str = "") -> list[Item]:
    """Every candidate for place `index`: the apps groups (place 0 only), then the proxies of the host, each with
    the reason it cannot go there (problem, "" - it can); a node reserved by another chain than `chain_id` is not
    allowed either (reserved_problem)."""
    base = check_hops(hops, index, mode)
    nodes = [n for n in (nodes or []) if isinstance(n, dict) and n.get("sid")]
    out: list[Item] = []

    def problem(hop: dict) -> str:
        try:
            return chains_model.hop_problem(base, index, hop, nodes, apps_data) or ""
        except Exception as e:
            return str(e)

    if index == 0 and apps_data:
        try:
            import apps_model
            subs = apps_model.subgroups(apps_data)
        except Exception:
            subs = []
        for sv in subs:
            if sv.proto == "chain":                    # a chain is not a hop of a chain (not now)
                continue
            hop = chains_model.hop("group", sv.sys)
            out.append(Item(hop=hop, label=sv.title, proto=sv.proto, group=True, problem=problem(hop)))
    for n in nodes:
        hop = chains_model.hop("proxy", str(n["sid"]))
        out.append(Item(hop=hop, label=chains_host.shown_name(n), proto=str(n.get("proto") or ""),
                        port=chains_host.node_port(n), running=bool(n.get("running")),
                        problem=problem(hop) or reserved_problem(n, chain_id),
                        workspaces=n.get("workspaces") if "workspaces" in n else None,
                        groups=n.get("groups") if "groups" in n else None))
    return out


def filter_items(all_items: list[Item], query: str = "", proto: str = ALL, workspace: str = ALL,
                 group: str = ALL) -> list[Item]:
    """Search text (name, service name, port) and the filters; allowed ones first, each part in its order."""
    q = " ".join(str(query or "").lower().split())
    shown = []
    for it in all_items:
        if proto and it.proto != proto:
            continue
        if not it.group:
            if workspace and it.workspaces is not None and workspace not in it.workspaces:
                continue
            if group and it.groups is not None and group not in it.groups:
                continue
        elif workspace or group:
            continue
        if q and q not in " ".join((it.label, str(it.hop.get("ref") or ""), str(it.port or ""))).lower():
            continue
        shown.append(it)
    return sorted(shown, key=lambda it: (not it.group, bool(it.problem)))


def proto_title(proto: str) -> str:
    return dict(TYPES).get(proto, proto.upper() if proto else "?")


# ── dialog ──
class HopPicker:
    """Toplevel over `parent`; `result` = the chosen hop dict (None = cancelled)."""

    def __init__(self, parent, hops: list, index: int, mode: str = "insert", nodes: Optional[list] = None,
                 apps_data: Optional[dict] = None, colors: Optional[dict] = None, title: str = "",
                 workspaces: Optional[list] = None, groups: Optional[list] = None, scale: float = 1.0,
                 current: Optional[dict] = None, only_type: str = "", type_filter: str = "",
                 chain_id: str = "") -> None:
        import tkinter as tk
        self.tk = tk
        self.C = colors or {}
        self.scale = scale
        self.index = index
        self.mode = mode
        self.chain_id = str(chain_id or "")
        self.nodes = [n for n in (nodes or []) if isinstance(n, dict)]
        self.all = items(hops, index, mode, self.nodes, apps_data, self.chain_id)
        self.only_type = only_type
        if only_type:                                  # "Тип звена": only proxies of that type
            self.all = [it for it in self.all if not it.group and it.proto == only_type]
        self.result: Optional[dict] = None
        self.chosen: Optional[str] = None
        if current:
            key = f"{current.get('kind')}:{current.get('ref')}"
            if any(it.key == key and not it.problem for it in self.all):
                self.chosen = key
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
        self.type_items = [(ALL, t("all_types"))] + list(TYPES)
        self.ws_items = [(ALL, t("all_ws"))] + [(w["id"], w["name"]) for w in workspaces]
        self.group_items = [(ALL, t("all_groups"))] + [(g["id"], g["name"]) for g in groups]
        self.proto = ALL
        self.workspace = ALL
        self.group = ALL
        self.query = ""
        w = self.win = tk.Toplevel(parent)
        w.withdraw()
        w.title(title or t("pick_title_insert", role=""))
        w.configure(bg=self._c("bg", "#1e1e2e"))
        w.transient(parent)
        w.minsize(self.px(420), self.px(360))
        w.geometry(f"{self.px(520)}x{self.px(560)}")
        w.protocol("WM_DELETE_WINDOW", self.cancel)
        self._build()
        first = only_type or type_filter
        if first:                                      # the hop's type is the first filter
            self.proto = first
            self.type_var.set(dict(self.type_items).get(first, first))
        self.render()

    def px(self, v: float) -> int:
        return int(round(v * self.scale))

    def _c(self, key: str, default: str = "#cdd6f4") -> str:
        return self.C.get(key, default)

    def _build(self) -> None:
        tk = self.tk
        w = self.win
        bg, surface, control = self._c("bg", "#1e1e2e"), self._c("surface", "#181825"), self._c("control", "#313244")
        top = tk.Frame(w, bg=surface)
        top.pack(fill=tk.X)
        tk.Label(top, text=t("pick_search"), bg=surface, fg=self._c("subtext"), font=("Segoe UI", 8)).pack(
            anchor="w", padx=self.px(12), pady=(self.px(8), 0))
        box = tk.Frame(top, bg=control, highlightthickness=1, highlightbackground=self._c("hover", "#45475a"),
                       highlightcolor=self._c("blue", "#89b4fa"))
        box.pack(fill=tk.X, padx=self.px(12), pady=(self.px(2), self.px(8)))
        tk.Label(box, text="🔎", bg=control, fg=self._c("muted"), font=("Segoe UI", 9)).pack(
            side=tk.LEFT, padx=(self.px(6), 0))
        self.search_var = tk.StringVar(master=w)
        self.entry = tk.Entry(box, textvariable=self.search_var, bg=control, fg=self._c("text"),
                              insertbackground=self._c("text"), relief=tk.FLAT, font=("Segoe UI", 10), bd=0)
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=self.px(6), pady=self.px(5))
        self.search_var.trace_add("write", lambda *_: self.on_search())
        self.entry.bind("<Return>", lambda e: self.ok())
        self.entry.bind("<Escape>", lambda e: self.on_escape())

        flt = tk.Frame(w, bg=bg)
        flt.pack(fill=tk.X, padx=self.px(12), pady=(self.px(6), self.px(2)))
        self.type_var = tk.StringVar(master=w, value=self.type_items[0][1])
        self.ws_var = tk.StringVar(master=w, value=self.ws_items[0][1])
        self.group_var = tk.StringVar(master=w, value=self.group_items[0][1])
        self.type_menu = self._option(flt, self.type_var, self.type_items, self.set_proto)
        self.type_menu.pack(side=tk.LEFT)
        self.ws_menu = self._option(flt, self.ws_var, self.ws_items, self.set_workspace)
        self.ws_menu.pack(side=tk.LEFT, padx=(self.px(6), 0))
        self.group_menu = self._option(flt, self.group_var, self.group_items, self.set_group)
        self.group_menu.pack(side=tk.LEFT, padx=(self.px(6), 0))

        bottom = tk.Frame(w, bg=surface)
        bottom.pack(side=tk.BOTTOM, fill=tk.X)
        self.lbl_chosen = tk.Label(bottom, text="", bg=surface, fg=self._c("subtext"), font=("Segoe UI", 9),
                                   anchor="w")
        self.lbl_chosen.pack(side=tk.LEFT, padx=self.px(12), pady=self.px(8), fill=tk.X, expand=True)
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

    def _option(self, parent, var, options, on_pick):
        tk = self.tk
        mb = tk.Menubutton(parent, textvariable=var, bg=self._c("control", "#313244"), fg=self._c("text"),
                           activebackground=self._c("hover", "#45475a"), activeforeground=self._c("text"),
                           relief=tk.FLAT, font=("Segoe UI", 9), padx=self.px(8), pady=self.px(3), indicatoron=False,
                           cursor="hand2", direction="below")
        menu = tk.Menu(mb, tearoff=0, bg=self._c("surface", "#181825"), fg=self._c("text"),
                       activebackground=self._c("hover", "#45475a"))
        for value, label in options:
            menu.add_command(label=label, command=lambda v=value, lb=label: (var.set(lb + " ▾"), on_pick(v)))
        mb.configure(menu=menu)
        var.set(var.get() + " ▾")
        return mb

    # ── filters ──
    def set_proto(self, proto: str) -> None:
        self.proto = proto
        self.render()

    def set_workspace(self, ws_id: str) -> None:
        self.workspace = ws_id
        self.render()

    def set_group(self, group_id: str) -> None:
        self.group = group_id
        self.render()

    def on_search(self) -> None:
        self.query = self.search_var.get()
        self.render()

    def on_escape(self) -> str:
        if self.search_var.get():
            self.search_var.set("")
        else:
            self.cancel()
        return "break"

    def visible(self) -> list[Item]:
        return filter_items(self.all, self.query, self.proto, self.workspace, self.group)

    # ── list ──
    def render(self) -> None:
        """Rows are built ONCE and cached (live 09.11.2026: rebuilding ~250 rows on every click blanked the list for
        ~0.6 s); a filter / search only re-packs the cached rows in order, a click repaints its rows (mark)."""
        tk = self.tk
        cache = self.__dict__.setdefault("_row_cache", {})
        extra = self.__dict__.setdefault("_extra", {})
        for c in self.list.pack_slaves():
            c.pack_forget()
        self.rows: dict[str, Any] = {}
        bg = self._c("bg", "#1e1e2e")
        shown = self.visible()
        groups = [it for it in shown if it.group]
        proxies = [it for it in shown if not it.group]
        if groups:
            self._section(t("pick_groups"))
            for it in groups:
                self._row(it)
        if proxies:
            if groups:
                self._section(t("pick_proxies"))
            for it in proxies:
                self._row(it)
        if not shown:
            text = t("pick_host_down") if not self.nodes and not groups else t("pick_none")
            lbl = extra.get("none")
            if lbl is None:
                lbl = extra["none"] = tk.Label(self.list, text=text, bg=bg, fg=self._c("muted"),
                                               font=("Segoe UI", 9))
            lbl.configure(text=text)
            lbl.pack(anchor="w", padx=self.px(8), pady=self.px(10))
        live = {id(it) for it in self.all}
        for key in [k for k, r in cache.items() if id(r.item) not in live]:   # items replaced by a subclass
            cache.pop(key).destroy()
        self.lbl_chosen.configure(text=self._chosen_text())

    def refresh_marks(self, keys=None) -> None:
        """Repaint the chosen mark of the rows `keys` (None - every shown row) without rebuilding the list."""
        cache = self.__dict__.get("_row_cache", {})
        for key in (list(self.rows) if keys is None else keys):
            row = cache.get(key)
            if row is not None:
                self._paint(row.item, row)
        self.lbl_chosen.configure(text=self._chosen_text())

    def _chosen_text(self) -> str:
        chosen = next((it for it in self.all if it.key == self.chosen), None)
        return t("pick_chosen", name=chosen.label) if chosen else t("pick_nothing")

    def _is_chosen(self, it: Item) -> bool:
        return it.key == self.chosen

    def _section(self, text: str) -> None:
        extra = self.__dict__.setdefault("_extra", {})
        lbl = extra.get(("section", text))
        if lbl is None:
            lbl = extra[("section", text)] = self.tk.Label(
                self.list, text=text, bg=self._c("bg", "#1e1e2e"), fg=self._c("subtext"),
                font=("Segoe UI", 8, "bold"), anchor="w")
        lbl.pack(fill=self.tk.X, padx=self.px(6), pady=(self.px(6), self.px(2)))

    def _row(self, it: Item) -> None:
        cache = self.__dict__.setdefault("_row_cache", {})
        row = cache.get(it.key)
        if row is not None and (row.item is not it or row.problem != it.problem):
            row.destroy()                                # the item changed (a subclass recomputed the problems)
            row = None
        if row is None:
            row = cache[it.key] = self._make_row(it)
        self._paint(it, row)
        row.pack(fill=self.tk.X, pady=(0, self.px(1)), padx=(0, self.px(6)))
        self.rows[it.key] = row

    def _paint(self, it: Item, row) -> None:
        chosen = self._is_chosen(it)
        if getattr(row, "painted", None) is chosen:
            return
        row_bg = self._c("hover", "#45475a") if chosen else self._c("card", "#252538")
        for w in row.bg_parts:
            w.configure(bg=row_bg)
        row.name_lbl.configure(font=("Segoe UI", 10, "bold" if chosen else "normal"))
        row.painted = chosen

    def _make_row(self, it: Item):
        tk = self.tk
        chosen = False
        blocked = bool(it.problem)
        row_bg = self._c("card", "#252538")
        row = tk.Frame(self.list, bg=row_bg, cursor="arrow" if blocked else "hand2")
        line = tk.Frame(row, bg=row_bg)
        line.pack(fill=tk.X, padx=self.px(6), pady=(self.px(3), self.px(0 if blocked else 3)))
        dim = self._c("muted", "#6c7086")
        if it.group:
            dot_fg = dim
            dot = "▣"
        else:
            dot_fg = self._c("green", "#a6e3a1") if it.running else dim
            dot = "●"
        parts = [row, line]
        parts.append(tk.Label(line, text=dot, bg=row_bg, fg=dot_fg, font=("Segoe UI", 9)))
        parts.append(tk.Label(line, text=it.label, bg=row_bg, fg=dim if blocked else self._c("text"),
                              font=("Segoe UI", 10, "bold" if chosen else "normal"), anchor="w"))
        parts.append(tk.Label(line, text=proto_title(it.proto), bg=row_bg,
                              fg=dim if blocked else self._c("purple", "#cba6f7"), font=("Segoe UI", 8, "bold")))
        if it.port:
            parts.append(tk.Label(line, text=f":{it.port}", bg=row_bg, fg=self._c("subtext"), font=("Segoe UI", 9)))
        if not it.group:
            parts.append(tk.Label(line, text=str(it.hop.get("ref")), bg=row_bg, fg=dim, font=("Segoe UI", 8)))
        for i, w in enumerate(parts[2:]):
            w.pack(side=tk.LEFT, padx=(self.px(4 if i else 0), 0))
        if blocked:
            reason = tk.Label(row, text=it.problem, bg=row_bg, fg=self._c("yellow", "#f9e2af"), font=("Segoe UI", 8),
                              anchor="w", justify=tk.LEFT, wraplength=self.px(440))
            reason.pack(fill=tk.X, padx=self.px(24), pady=(0, self.px(3)))
            parts.append(reason)
        else:
            for w in parts:
                w.bind("<Button-1>", lambda e, k=it.key: self.choose(k))
                w.bind("<Double-Button-1>", lambda e, k=it.key: (self.choose(k), self.ok()))
        row.item = it
        row.problem = it.problem
        row.bg_parts = parts
        row.name_lbl = parts[3]
        row.painted = chosen
        return row

    def choose(self, key: str) -> bool:
        it = next((i for i in self.all if i.key == key), None)
        if it is None or it.problem:
            return False
        old, self.chosen = self.chosen, key
        self.refresh_marks([k for k in (old, key) if k])
        return True

    # ── result ──
    def ok(self) -> None:
        it = next((i for i in self.all if i.key == self.chosen), None)
        if it is None:
            return
        self.result = dict(it.hop)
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

    def show(self) -> Optional[dict]:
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


class PoolPicker(HopPicker):
    """Auto-pick of one hop (decision of the user 08.11.2026): the flag "Автоподбор при падении" and the pool - the
    proxies the hop may be picked from (several, click toggles). The same search and filters as HopPicker; proxies
    that cannot take the place are grayed with the reason (chains_model.pool_candidates: a proto not allowed there,
    a busy WireGuard key...). `result` = {"auto": bool, "pool": [sid, ...]} (None = cancelled); the current proxy of
    the hop is always in the pool. A hop via the node's own socket ("socket", 09.11.2026) may mix types: the list is
    not limited by the hop's type, the gray ones and their reasons come from pool_candidates only. `data` - the
    "chains" data: a proxy reserved by another chain of the data is grayed too (pool_candidates(data=...))."""

    def __init__(self, parent, chain: dict, index: int, nodes: Optional[list] = None,
                 apps_data: Optional[dict] = None, colors: Optional[dict] = None, title: str = "",
                 workspaces: Optional[list] = None, groups: Optional[list] = None, scale: float = 1.0,
                 data: Optional[dict] = None) -> None:
        self.chain = chain
        hop_ = (chain.get("hops") or [])[index]
        self.current = str(hop_.get("ref") or "")
        super().__init__(parent, list(chain.get("hops") or []), index, "replace", nodes, apps_data, colors=colors,
                         title=title or t("pool_title", role=chains_model.role(index, len(chain["hops"]))),
                         workspaces=workspaces, groups=groups, scale=scale, chain_id=str(chain.get("id") or ""))
        self.socket = chains_model.hop_socket(hop_)
        probe = chain
        if self.socket and hop_.get("type"):         # via the socket: a stored type does not limit the pool
            probe = dict(chain, hops=[dict(h) for h in chain.get("hops") or []])
            probe["hops"][index].pop("type", None)
        why = {c["sid"]: c["why"] for c in chains_model.pool_candidates(
            probe, index, [n.get("sid") for n in self.nodes], self.nodes, apps_data, data=data)}
        self.all = [it for it in self.all if not it.group]
        for it in self.all:
            it.problem = why.get(str(it.hop.get("ref")), it.problem)
            if str(it.hop.get("ref")) == self.current:
                it.problem = ""
        usable = {str(it.hop.get("ref")) for it in self.all if not it.problem}
        self.selected = [sid for sid in (hop_.get("pool") or []) if sid in usable]
        if self.current and self.current not in self.selected:
            self.selected.insert(0, self.current)
        self.auto_var = self.tk.BooleanVar(master=self.win, value=bool(hop_.get("auto", True)))
        self.chk_auto = self.tk.Checkbutton(
            self.win, text=t("pool_auto"), variable=self.auto_var, bg=self._c("bg", "#1e1e2e"),
            fg=self._c("text"), activebackground=self._c("bg", "#1e1e2e"), activeforeground=self._c("text"),
            selectcolor=self._c("control", "#313244"), font=("Segoe UI", 10, "bold"), bd=0, highlightthickness=0,
            anchor="w", justify="left", wraplength=self.px(470))
        self.chk_auto.pack(fill=self.tk.X, padx=self.px(12), pady=(self.px(6), 0), before=self.win.pack_slaves()[1])
        self.lbl_socket = None
        if self.socket:
            self.lbl_socket = self.tk.Label(
                self.win, text=t("pool_socket_hint"), bg=self._c("bg", "#1e1e2e"), fg=self._c("subtext"),
                font=("Segoe UI", 8), anchor="w", justify="left", wraplength=self.px(470))
            self.lbl_socket.pack(fill=self.tk.X, padx=self.px(12), pady=(self.px(2), 0),
                                 before=self.win.pack_slaves()[2])
        self.render()

    def _is_chosen(self, it: Item) -> bool:
        return str(it.hop.get("ref")) in getattr(self, "selected", [])

    def _chosen_text(self) -> str:
        return t("pool_chosen", n=len(getattr(self, "selected", [])))

    def choose(self, key: str) -> bool:
        it = next((i for i in self.all if i.key == key), None)
        if it is None or it.problem:
            return False
        sid = str(it.hop.get("ref"))
        if sid in self.selected:
            if sid == self.current:
                return False                     # the hop's own proxy stays in the pool
            self.selected.remove(sid)
        else:
            self.selected.append(sid)
        self.refresh_marks([key])
        return True

    def select_visible(self, on: bool = True) -> None:
        for it in self.visible():
            sid = str(it.hop.get("ref"))
            if it.problem or sid == self.current:
                continue
            if on and sid not in self.selected:
                self.selected.append(sid)
            elif not on and sid in self.selected:
                self.selected.remove(sid)
        self.refresh_marks()

    def ok(self) -> None:
        order = [str(it.hop.get("ref")) for it in self.all]
        pool = sorted(self.selected, key=lambda sid: (sid != self.current, order.index(sid) if sid in order else 1e9))
        self.result = {"auto": bool(self.auto_var.get()), "pool": pool}
        self._close()


def types_title(types) -> str:
    """The title of several types: WireGuard + AmneziaWG."""
    return " + ".join(proto_title(x) for x in types or [])


class SetPicker(HopPicker):
    """A user set ("Избранное", decision of the user 09.11.2026) of proxies of one type or of several (`types`,
    e.g. WireGuard + AmneziaWG of a reserved exit; `type_` stays for the old callers = the first type): the name
    and the proxies (click toggles), the same search and filters; only proxies of those types are listed.
    `reserve_check(sid) -> reason` (a reserved hop: chains_model.reserve_problem): a proxy with a reason is gray
    with it under the row and cannot be checked (one already in the set may still be unchecked).
    `result` = {"name", "proxies", "types"} (None = cancelled). Whether a proxy may take a given hop is decided per
    hop at auto-pick time."""

    def __init__(self, parent, type_: str, nodes: Optional[list] = None, apps_data: Optional[dict] = None,
                 colors: Optional[dict] = None, title: str = "", set_: Optional[dict] = None,
                 workspaces: Optional[list] = None, groups: Optional[list] = None, scale: float = 1.0,
                 types: Optional[list] = None, reserve_check: Optional[Callable[[str], str]] = None) -> None:
        kinds = [x for x in (types or []) if x]
        if not kinds and set_:
            kinds = [x for x in (set_.get("types") or [set_.get("type")]) if x]
        if not kinds and type_:
            kinds = [type_]
        kinds = list(dict.fromkeys(kinds))
        self.set_types = kinds
        self.set_type = kinds[0] if kinds else type_
        self.reserve_check = reserve_check
        super().__init__(parent, [], 0, "insert", nodes, apps_data, colors=colors,
                         title=title or t("set_title_new", type=types_title(kinds)), workspaces=workspaces,
                         groups=groups, scale=scale, only_type=kinds[0] if len(kinds) == 1 else "")
        if len(kinds) > 1:                             # several types: every proxy of them, no type filter first
            self.all = [it for it in self.all if not it.group and it.proto in kinds]
        for it in self.all:
            it.problem = ""
            if reserve_check is not None:
                try:
                    it.problem = str(reserve_check(str(it.hop.get("ref"))) or "")
                except Exception as e:
                    it.problem = str(e)
        known = {str(it.hop.get("ref")) for it in self.all}
        self.selected = [sid for sid in (set_ or {}).get("proxies") or [] if sid in known]
        tk = self.tk
        bg = self._c("bg", "#1e1e2e")
        top = tk.Frame(self.win, bg=bg)
        tk.Label(top, text=t("set_name"), bg=bg, fg=self._c("subtext"), font=("Segoe UI", 9)).pack(side=tk.LEFT)
        self.name_var = tk.StringVar(master=self.win, value=str((set_ or {}).get("name") or ""))
        self.name_entry = tk.Entry(top, textvariable=self.name_var, bg=self._c("control", "#313244"),
                                   fg=self._c("text"), insertbackground=self._c("text"), relief=tk.FLAT,
                                   font=("Segoe UI", 10))
        self.name_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(self.px(6), 0), ipady=self.px(3))
        btns = tk.Frame(self.win, bg=bg)
        self.btn_all = self._button(btns, t("set_all"), self._c("blue", "#89b4fa"), lambda: self.select_visible(True),
                                    font=8)
        self.btn_all.pack(side=tk.LEFT)
        self.btn_none = self._button(btns, t("set_none"), self._c("subtext"), lambda: self.select_visible(False),
                                     font=8)
        self.btn_none.pack(side=tk.LEFT, padx=(self.px(6), 0))
        anchor = self.win.pack_slaves()[1]
        top.pack(fill=tk.X, padx=self.px(12), pady=(self.px(8), 0), before=anchor)
        btns.pack(fill=tk.X, padx=self.px(12), pady=(self.px(4), 0), before=anchor)
        self.lbl_reserve = None
        if reserve_check is not None:
            self.lbl_reserve = tk.Label(self.win, text=t("set_reserve_hint"), bg=bg, fg=self._c("subtext"),
                                        font=("Segoe UI", 8), anchor="w", justify="left", wraplength=self.px(470))
            self.lbl_reserve.pack(fill=tk.X, padx=self.px(12), pady=(self.px(2), 0), before=anchor)
        self.render()

    def _is_chosen(self, it: Item) -> bool:
        return str(it.hop.get("ref")) in getattr(self, "selected", [])

    def _chosen_text(self) -> str:
        return t("set_chosen", n=len(getattr(self, "selected", [])))

    def _make_row(self, it: Item):
        row = super()._make_row(it)
        if it.problem:                       # gray: never checked, but one in the set may be unchecked (choose)
            for w in [row] + list(row.winfo_children()) + [c for f in row.winfo_children()
                                                          for c in f.winfo_children()]:
                w.bind("<Button-1>", lambda e, k=it.key: self.choose(k))
        return row

    def choose(self, key: str) -> bool:
        it = next((i for i in self.all if i.key == key), None)
        if it is None:
            return False
        sid = str(it.hop.get("ref"))
        if sid in self.selected:
            self.selected.remove(sid)
        elif it.problem:
            return False                         # not reservable: never checked
        else:
            self.selected.append(sid)
        self.refresh_marks([key])
        return True

    def select_visible(self, on: bool = True) -> None:
        for it in self.visible():
            sid = str(it.hop.get("ref"))
            if on and sid not in self.selected and not it.problem:
                self.selected.append(sid)
            elif not on and sid in self.selected:
                self.selected.remove(sid)
        self.refresh_marks()

    def ok(self) -> None:
        order = [str(it.hop.get("ref")) for it in self.all]
        proxies = sorted(self.selected, key=lambda sid: order.index(sid) if sid in order else 1e9)
        self.result = {"name": " ".join(self.name_var.get().split()), "proxies": proxies,
                       "types": list(self.set_types)}
        self._close()


def set_rows(data: Optional[dict], nodes=()) -> list[dict]:
    """The rows of the favorites manager: every user set with its id, name, types (and their title), the number
    of its proxies (of its types, with NODE_LIST) and the number of hops bound to it."""
    out = []
    for s in (data or {}).get("sets", []) or []:
        kinds = chains_model.set_types(str(s.get("id") or ""), data) or [x for x in [s.get("type")] if x]
        out.append({"id": str(s.get("id") or ""), "name": str(s.get("name") or ""), "types": kinds,
                    "types_title": types_title(kinds),
                    "n": len(chains_model.set_members(data, str(s.get("id") or ""), nodes or [])),
                    "users": len(chains_model.set_users(data, str(s.get("id") or "")))})
    return out


# the types a new favorites set may have in the manager: every hop type and the mixed reserve exit
NEW_SET_TYPES = [[tp] for tp, _ in TYPES] + [list(chains_model.RESERVE_PROTOS)]


class SetsManager:
    """"Управление избранным…" (decision of the user 09.11.2026): every favorites set with its name, types, number
    of proxies and of hops bound to it; ✎ edit / 🗑 delete per row, "＋ Новое избранное" with a menu of the types
    (each hop type and "WireGuard + AmneziaWG"). Not modal: the actions are callbacks of the window
    (on_new(types), on_edit(set_id), on_delete(set_id)) and `rows()` gives the fresh rows (set_rows) - refresh()
    redraws after every change. Built without show() for the tests."""

    def __init__(self, parent, rows: Callable[[], list], on_new: Callable[[list], Any],
                 on_edit: Callable[[str], Any], on_delete: Callable[[str], Any], colors: Optional[dict] = None,
                 scale: float = 1.0, title: str = "") -> None:
        import tkinter as tk
        self.tk = tk
        self.C = colors or {}
        self.scale = scale
        self.rows_fn = rows
        self.on_new, self.on_edit, self.on_delete = on_new, on_edit, on_delete
        self.widgets: dict[str, Any] = {}
        w = self.win = tk.Toplevel(parent)
        w.withdraw()
        w.title(title or t("sets_title"))
        bg, surface = self._c("bg", "#1e1e2e"), self._c("surface", "#181825")
        w.configure(bg=bg)
        w.transient(parent)
        w.minsize(self.px(420), self.px(300))
        w.geometry(f"{self.px(660)}x{self.px(420)}")
        w.protocol("WM_DELETE_WINDOW", self.close)
        top = tk.Frame(w, bg=surface)
        top.pack(fill=tk.X)
        hint = tk.Label(top, text=t("sets_hint"), bg=surface, fg=self._c("subtext"), font=("Segoe UI", 8),
                        anchor="w", justify="left", wraplength=self.px(520))
        hint.pack(fill=tk.X, padx=self.px(12), pady=self.px(8))
        hint.bind("<Configure>", lambda e: hint.configure(wraplength=max(self.px(200), e.width - self.px(4))))
        bottom = tk.Frame(w, bg=surface)
        bottom.pack(side=tk.BOTTOM, fill=tk.X)
        self.btn_close = self._button(bottom, t("sets_close"), self._c("subtext"), self.close)
        self.btn_close.pack(side=tk.RIGHT, padx=(self.px(4), self.px(12)), pady=self.px(8))
        self.btn_new = tk.Menubutton(bottom, text=t("sets_new") + " ▾", bg=self._c("control", "#313244"),
                                     fg=self._c("green", "#a6e3a1"), activebackground=self._c("hover", "#45475a"),
                                     activeforeground=self._c("green", "#a6e3a1"), relief=tk.FLAT,
                                     font=("Segoe UI", 9, "bold"), padx=self.px(10), pady=self.px(3),
                                     indicatoron=False, cursor="hand2", direction="above")
        self.new_menu = tk.Menu(self.btn_new, tearoff=0, bg=surface, fg=self._c("text"),
                                activebackground=self._c("hover", "#45475a"))
        for kinds in NEW_SET_TYPES:
            self.new_menu.add_command(label=types_title(kinds), command=lambda k=kinds: self.new(k))
        self.btn_new.configure(menu=self.new_menu)
        self.btn_new.pack(side=tk.LEFT, padx=self.px(12), pady=self.px(8))
        self.list = tk.Frame(w, bg=bg)
        self.list.pack(fill=tk.BOTH, expand=True, padx=self.px(8), pady=self.px(4))
        self.refresh()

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

    def refresh(self) -> None:
        tk = self.tk
        try:
            if not self.win.winfo_exists():
                return
        except tk.TclError:
            return
        for c in self.list.winfo_children():
            c.destroy()
        self.widgets = {}
        self.shown = list(self.rows_fn() or [])
        bg, card = self._c("bg", "#1e1e2e"), self._c("card", "#252538")
        if not self.shown:
            tk.Label(self.list, text=t("sets_empty"), bg=bg, fg=self._c("muted", "#6c7086"),
                     font=("Segoe UI", 9)).pack(anchor="w", padx=self.px(8), pady=self.px(10))
        for r in self.shown:
            row = tk.Frame(self.list, bg=card)
            row.pack(fill=tk.X, pady=(0, self.px(2)))
            delete = self._button(row, t("sets_delete"), self._c("red", "#f38ba8"),
                                  lambda sid=r["id"]: self.delete(sid), font=8)
            delete.pack(side=tk.RIGHT, padx=(self.px(4), self.px(8)))
            edit = self._button(row, t("sets_edit"), self._c("blue", "#89b4fa"),
                                lambda sid=r["id"]: self.edit(sid), font=8)
            edit.pack(side=tk.RIGHT, padx=self.px(4))
            left = tk.Frame(row, bg=card)                # the buttons first: a narrow window cuts the text
            left.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=self.px(8), pady=self.px(4))
            name = tk.Label(left, text=r["name"], bg=card, fg=self._c("text"), font=("Segoe UI", 10, "bold"),
                            anchor="w")
            name.pack(fill=tk.X)
            info = tk.Label(left, text=t("sets_row", types=r["types_title"], n=r["n"], users=r["users"]), bg=card,
                            fg=self._c("subtext"), font=("Segoe UI", 8), anchor="w", justify="left")
            info.pack(fill=tk.X)
            info.bind("<Configure>", lambda e, lb=info: lb.configure(wraplength=max(self.px(120), e.width)))
            self.widgets[f"name:{r['id']}"] = name
            self.widgets[f"info:{r['id']}"] = info
            self.widgets[f"edit:{r['id']}"] = edit
            self.widgets[f"delete:{r['id']}"] = delete

    def new(self, kinds: list) -> Any:
        res = self.on_new(list(kinds))
        self.refresh()
        return res

    def edit(self, set_id: str) -> Any:
        res = self.on_edit(set_id)
        self.refresh()
        return res

    def delete(self, set_id: str) -> Any:
        res = self.on_delete(set_id)
        self.refresh()
        return res

    def close(self) -> None:
        try:
            self.win.destroy()
        except self.tk.TclError:
            pass

    def show(self) -> "SetsManager":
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
        return self


def set_types_title(s: Optional[dict]) -> str:
    """The title of the types of a set dict: "WireGuard + AmneziaWG"."""
    s = s or {}
    return types_title([x for x in (s.get("types") or [s.get("type")]) if x])


_kinds_title = types_title                 # SetsChooser has a parameter of that name


class _Modal:
    """The common part of the small modal windows below (colors, scale, buttons, close, show)."""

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

    def _focus(self) -> None:
        self.win.focus_set()

    def show(self):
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
        self._focus()
        w.wait_window()
        return self.result


class KindChooser(_Modal):
    """The FIRST choice of a new hop (decision of the user 09.11.2026): "Что поставить в звено?" - two large
    variants: "● Один прокси" (then HopPicker) and "⭐ Наборы избранного" (then SetsChooser). `result` = PROXY |
    SETS | None (cancelled). Keys 1 / 2 choose, Esc cancels. Built without show() for the tests."""

    PROXY = "proxy"
    SETS = "sets"

    def __init__(self, parent, colors: Optional[dict] = None, title: str = "", scale: float = 1.0,
                 question: str = "") -> None:
        import tkinter as tk
        self.tk = tk
        self.C = colors or {}
        self.scale = scale
        self.result: Optional[str] = None
        bg, card = self._c("bg", "#1e1e2e"), self._c("card", "#252538")
        w = self.win = tk.Toplevel(parent)
        w.withdraw()
        w.title(title or t("kind_title"))
        w.configure(bg=bg)
        w.transient(parent)
        w.resizable(False, False)
        w.protocol("WM_DELETE_WINDOW", self.cancel)
        self.lbl_question = tk.Label(w, text=question or t("kind_question"), bg=bg, fg=self._c("text"),
                                     font=("Segoe UI", 11, "bold"), anchor="w")
        self.lbl_question.pack(fill=tk.X, padx=self.px(16), pady=(self.px(14), self.px(8)))
        self.cards: dict[str, Any] = {}
        variants = ((self.PROXY, t("kind_proxy"), t("kind_proxy_sub"), self._c("green", "#a6e3a1")),
                    (self.SETS, t("kind_sets"), t("kind_sets_sub"), self._c("yellow", "#f9e2af")))
        for kind, head, sub, color in variants:
            box = tk.Frame(w, bg=card, cursor="hand2", highlightthickness=1,
                           highlightbackground=self._c("hover", "#45475a"))
            box.pack(fill=tk.X, padx=self.px(16), pady=(0, self.px(8)))
            h = tk.Label(box, text=head, bg=card, fg=color, font=("Segoe UI", 13, "bold"), anchor="w", cursor="hand2")
            h.pack(fill=tk.X, padx=self.px(14), pady=(self.px(10), 0))
            s = tk.Label(box, text=sub, bg=card, fg=self._c("subtext"), font=("Segoe UI", 9), anchor="w",
                         justify="left", wraplength=self.px(380), cursor="hand2")
            s.pack(fill=tk.X, padx=self.px(14), pady=(self.px(2), self.px(10)))
            parts = (box, h, s)
            for x in parts:
                x.bind("<Button-1>", lambda e, k=kind: self.choose(k))
                x.bind("<Enter>", lambda e, p=parts: [y.configure(bg=self._c("hover", "#45475a")) for y in p])
                x.bind("<Leave>", lambda e, p=parts: [y.configure(bg=self._c("card", "#252538")) for y in p])
            box.head, box.sub = h, s
            self.cards[kind] = box
        bottom = tk.Frame(w, bg=self._c("surface", "#181825"))
        bottom.pack(fill=tk.X, pady=(self.px(4), 0))
        self.btn_cancel = self._button(bottom, t("pick_cancel"), self._c("subtext"), self.cancel)
        self.btn_cancel.pack(side=tk.RIGHT, padx=self.px(12), pady=self.px(8))
        w.bind("<Escape>", lambda e: self.cancel())
        w.bind("1", lambda e: self.choose(self.PROXY))
        w.bind("2", lambda e: self.choose(self.SETS))

    def choose(self, kind: str) -> bool:
        if kind not in (self.PROXY, self.SETS):
            return False
        self.result = kind
        self._close()
        return True


class SetsChooser(_Modal):
    """Several favorites sets for ONE hop (decision of the user 09.11.2026): every set at once, grouped by the proxy
    type (`groups` = chains_model.sets_by_type: [(type, [set dict])] - VLESS, WireGuard, AmneziaWG, SOCKS5, OpenVPN;
    a set of several types is in each of its groups), each row - a check, the name, the types, the number of
    proxies. Click on a row - check / uncheck (rows are built once and cached, a click repaints only the rows of
    that set); click on a group header (or its button "Отметить все") - the whole group (its visible sets); search
    by name; "Отметить видимые" / "Снять видимые". A set with a problem (`problem(set_id) -> reason`,
    chains_model.sets_problem) is gray with the reason and is never checked (a checked one may be unchecked).
    Bottom: "Выбрано: N наборов · M прокси" (`union(ids) -> M`, the size of the union; without it - the sum of
    `size(set_id)`). "＋ Новое избранное ▾" - a menu of the types, `on_new(types) -> set dict | None` creates it (the
    window's SetPicker + new_set); the new set is put into its groups and checked. `result` = the set ids in the
    order they were checked, None - cancelled ("Выбрать" with nothing checked does nothing)."""

    def __init__(self, parent, groups, selected=(), problem: Optional[Callable[[str], str]] = None,
                 size: Optional[Callable[[str], int]] = None, types_title: Optional[Callable[[dict], str]] = None,
                 colors: Optional[dict] = None, title: str = "", scale: float = 1.0,
                 on_new: Optional[Callable[[list], Optional[dict]]] = None,
                 union: Optional[Callable[[list], int]] = None, hint: str = "") -> None:
        import tkinter as tk
        self.tk = tk
        self.C = colors or {}
        self.scale = scale
        self.groups: list = []
        for tp, sets_ in groups or []:
            self.groups.append((str(tp), [s for s in sets_ or [] if isinstance(s, dict) and s.get("id")]))
        self.problem_fn = problem
        self.size_fn = size
        self.types_fn = types_title or set_types_title
        self.union_fn = union
        self.on_new = on_new
        self._problems: dict[str, str] = {}
        self._sizes: dict[str, int] = {}
        known = {str(s["id"]) for _, sets_ in self.groups for s in sets_}
        self.selected: list[str] = [str(x) for x in dict.fromkeys(selected or []) if str(x) in known]
        self.query = ""
        self.result: Optional[list] = None
        self.rows: dict[str, Any] = {}
        self._row_cache: dict[str, Any] = {}
        self._headers: dict[str, Any] = {}
        self._extra: dict[str, Any] = {}
        bg, surface, control = self._c("bg", "#1e1e2e"), self._c("surface", "#181825"), self._c("control", "#313244")
        w = self.win = tk.Toplevel(parent)
        w.withdraw()
        w.title(title or t("sets_pick_title", role=""))
        w.configure(bg=bg)
        w.transient(parent)
        w.minsize(self.px(440), self.px(380))
        w.geometry(f"{self.px(560)}x{self.px(600)}")
        w.protocol("WM_DELETE_WINDOW", self.cancel)

        top = tk.Frame(w, bg=surface)
        top.pack(fill=tk.X)
        self.lbl_hint = tk.Label(top, text=hint or t("sets_pick_hint"), bg=surface, fg=self._c("subtext"),
                                 font=("Segoe UI", 8), anchor="w", justify="left", wraplength=self.px(520))
        self.lbl_hint.pack(fill=tk.X, padx=self.px(12), pady=(self.px(8), 0))
        self.lbl_hint.bind("<Configure>", lambda e: self.lbl_hint.configure(
            wraplength=max(self.px(200), e.width - self.px(4))))
        box = tk.Frame(top, bg=control, highlightthickness=1, highlightbackground=self._c("hover", "#45475a"),
                       highlightcolor=self._c("blue", "#89b4fa"))
        box.pack(fill=tk.X, padx=self.px(12), pady=(self.px(6), self.px(8)))
        tk.Label(box, text="🔎", bg=control, fg=self._c("muted"), font=("Segoe UI", 9)).pack(
            side=tk.LEFT, padx=(self.px(6), 0))
        self.search_var = tk.StringVar(master=w)
        self.entry = tk.Entry(box, textvariable=self.search_var, bg=control, fg=self._c("text"),
                              insertbackground=self._c("text"), relief=tk.FLAT, font=("Segoe UI", 10), bd=0)
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=self.px(6), pady=self.px(5))
        self.search_var.trace_add("write", lambda *_: self.on_search())
        self.entry.bind("<Return>", lambda e: self.ok())
        self.entry.bind("<Escape>", lambda e: self.on_escape())

        btns = tk.Frame(w, bg=bg)
        btns.pack(fill=tk.X, padx=self.px(12), pady=(self.px(6), self.px(2)))
        self.btn_all = self._button(btns, t("set_all"), self._c("blue", "#89b4fa"), lambda: self.select_visible(True),
                                    font=8)
        self.btn_all.pack(side=tk.LEFT)
        self.btn_none = self._button(btns, t("set_none"), self._c("subtext"), lambda: self.select_visible(False),
                                     font=8)
        self.btn_none.pack(side=tk.LEFT, padx=(self.px(6), 0))

        bottom = tk.Frame(w, bg=surface)
        bottom.pack(side=tk.BOTTOM, fill=tk.X)
        self.lbl_chosen = tk.Label(bottom, text="", bg=surface, fg=self._c("text"), font=("Segoe UI", 9, "bold"),
                                   anchor="w")
        self.lbl_chosen.pack(side=tk.TOP, fill=tk.X, padx=self.px(12), pady=(self.px(6), 0))
        self.btn_new = None
        self.new_menu = None
        if on_new is not None:
            self.btn_new = tk.Menubutton(bottom, text=t("sets_new") + " ▾", bg=control,
                                         fg=self._c("green", "#a6e3a1"), activebackground=self._c("hover", "#45475a"),
                                         activeforeground=self._c("green", "#a6e3a1"), relief=tk.FLAT,
                                         font=("Segoe UI", 9, "bold"), padx=self.px(10), pady=self.px(3),
                                         indicatoron=False, cursor="hand2", direction="above")
            self.new_menu = tk.Menu(self.btn_new, tearoff=0, bg=surface, fg=self._c("text"),
                                    activebackground=self._c("hover", "#45475a"))
            for kinds in NEW_SET_TYPES:
                self.new_menu.add_command(label=_kinds_title(kinds), command=lambda k=kinds: self.new(k))
            self.btn_new.configure(menu=self.new_menu)
            self.btn_new.pack(side=tk.LEFT, padx=self.px(12), pady=self.px(8))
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
        self.render()

    def _focus(self) -> None:
        self.entry.focus_set()

    # ── data ──
    def _set(self, sid: str) -> dict:
        return next((s for _, sets_ in self.groups for s in sets_ if str(s["id"]) == sid), {})

    def problem(self, sid: str) -> str:
        if sid not in self._problems:
            why = ""
            if self.problem_fn is not None:
                try:
                    why = str(self.problem_fn(sid) or "")
                except Exception as e:
                    why = str(e)
            self._problems[sid] = why
        return self._problems[sid]

    def size(self, sid: str) -> int:
        if sid not in self._sizes:
            n = 0
            try:
                n = int(self.size_fn(sid)) if self.size_fn is not None else len(self._set(sid).get("proxies") or [])
            except Exception:
                n = 0
            self._sizes[sid] = n
        return self._sizes[sid]

    def union_size(self) -> int:
        if self.union_fn is not None:
            try:
                return int(self.union_fn(list(self.selected)))
            except Exception:
                pass
        return sum(self.size(sid) for sid in self.selected)

    def visible_groups(self) -> list:
        """[(type, [set])] of the groups with sets matching the search (by name), in the order of `groups`."""
        q = " ".join(self.query.lower().split())
        out = []
        for tp, sets_ in self.groups:
            shown = [s for s in sets_ if not q or q in str(s.get("name") or "").lower()]
            if shown:
                out.append((tp, shown))
        return out

    def visible(self) -> list[str]:
        """The visible set ids (each once)."""
        return list(dict.fromkeys(str(s["id"]) for _, sets_ in self.visible_groups() for s in sets_))

    # ── search ──
    def on_search(self) -> None:
        self.query = self.search_var.get()
        self.render()

    def on_escape(self) -> str:
        if self.search_var.get():
            self.search_var.set("")
        else:
            self.cancel()
        return "break"

    # ── list ──
    def render(self) -> None:
        """Rows and headers are built ONCE and cached; the search re-packs them in order."""
        tk = self.tk
        for c in self.list.pack_slaves():
            c.pack_forget()
        self.rows = {}
        shown = self.visible_groups()
        for tp, sets_ in shown:
            head = self._headers.get(tp)
            if head is None:
                head = self._headers[tp] = self._make_header(tp)
            head.pack(fill=tk.X, padx=(0, self.px(6)), pady=(self.px(8), self.px(2)))
            self._paint_header(tp)
            for s in sets_:
                key = f"{tp}|{s['id']}"
                row = self._row_cache.get(key)
                if row is not None and row.problem != self.problem(str(s["id"])):
                    row.destroy()
                    row = None
                if row is None:
                    row = self._row_cache[key] = self._make_row(tp, s)
                self._paint(row)
                row.pack(fill=tk.X, pady=(0, self.px(1)), padx=(self.px(10), self.px(6)))
                self.rows[key] = row
        if not shown:
            text = t("sets_pick_none_found") if self.query.strip() else t("sets_pick_empty")
            lbl = self._extra.get("none")
            if lbl is None:
                lbl = self._extra["none"] = tk.Label(self.list, text=text, bg=self._c("bg", "#1e1e2e"),
                                                     fg=self._c("muted", "#6c7086"), font=("Segoe UI", 9))
            lbl.configure(text=text)
            lbl.pack(anchor="w", padx=self.px(8), pady=self.px(10))
        self.lbl_chosen.configure(text=self.chosen_text())

    def _group_sets(self, tp: str, visible: bool = True) -> list[str]:
        src = self.visible_groups() if visible else self.groups
        return [str(s["id"]) for g, sets_ in src if g == tp for s in sets_]

    def _make_header(self, tp: str):
        tk = self.tk
        bg = self._c("bg", "#1e1e2e")
        head = tk.Frame(self.list, bg=bg, cursor="hand2")
        n = len(self._group_sets(tp, visible=False))
        title = tk.Label(head, text=f"{proto_title(tp)} · {n}", bg=bg, fg=self._c("purple", "#cba6f7"),
                         font=("Segoe UI", 10, "bold"), anchor="w", cursor="hand2")
        title.pack(side=tk.LEFT)
        btn = self._button(head, t("sets_pick_group_all"), self._c("blue", "#89b4fa"),
                           lambda x=tp: self.toggle_group(x), font=8)
        btn.pack(side=tk.RIGHT)
        for x in (head, title):
            x.bind("<Button-1>", lambda e, k=tp: self.toggle_group(k))
        head.title, head.btn = title, btn
        return head

    def _paint_header(self, tp: str) -> None:
        head = self._headers.get(tp)
        if head is None:
            return
        n = len(self._group_sets(tp, visible=False))
        head.title.configure(text=f"{proto_title(tp)} · {n}")
        on = self._group_full(tp)
        head.btn.configure(text=t("sets_pick_group_none") if on else t("sets_pick_group_all"))

    def _group_full(self, tp: str) -> bool:
        """Every usable (not gray) visible set of the group is checked (and there is one)."""
        usable = [sid for sid in self._group_sets(tp) if not self.problem(sid)]
        return bool(usable) and all(sid in self.selected for sid in usable)

    def _make_row(self, tp: str, s: dict):
        tk = self.tk
        sid = str(s["id"])
        why = self.problem(sid)
        row_bg = self._c("card", "#252538")
        dim = self._c("muted", "#6c7086")
        row = tk.Frame(self.list, bg=row_bg, cursor="hand2")
        line = tk.Frame(row, bg=row_bg)                  # the check and the name
        line.pack(fill=tk.X, padx=self.px(6), pady=(self.px(3), 0))
        check = tk.Label(line, text="☐", bg=row_bg, fg=dim if why else self._c("text"), font=("Segoe UI", 11))
        check.pack(side=tk.LEFT)
        name = tk.Label(line, text=str(s.get("name") or sid), bg=row_bg, fg=dim if why else self._c("text"),
                        font=("Segoe UI", 10), anchor="w")
        name.pack(side=tk.LEFT, padx=(self.px(4), 0))
        info = tk.Frame(row, bg=row_bg)                  # the types and the number of proxies under the name
        info.pack(fill=tk.X, padx=(self.px(30), self.px(6)), pady=(0, self.px(0 if why else 3)))
        kinds = tk.Label(info, text=self.types_fn(s), bg=row_bg, fg=dim if why else self._c("purple", "#cba6f7"),
                         font=("Segoe UI", 8, "bold"))
        count = tk.Label(info, text=t("sets_pick_count", n=self.size(sid)), bg=row_bg, fg=self._c("subtext"),
                         font=("Segoe UI", 8))
        parts = [row, line, check, name, info, kinds, count]
        kinds.pack(side=tk.LEFT)
        count.pack(side=tk.LEFT, padx=(self.px(6), 0))
        if s.get("builtin"):
            star = tk.Label(info, text=t("sets_pick_builtin"), bg=row_bg, fg=dim, font=("Segoe UI", 8))
            star.pack(side=tk.LEFT, padx=(self.px(6), 0))
            parts.append(star)
        if why:
            reason = tk.Label(row, text=why, bg=row_bg, fg=self._c("yellow", "#f9e2af"), font=("Segoe UI", 8),
                              anchor="w", justify=tk.LEFT, wraplength=self.px(440))
            reason.pack(fill=tk.X, padx=(self.px(30), self.px(6)), pady=(0, self.px(3)))
            parts.append(reason)
        for x in parts:                      # gray: never checked, a checked one may be unchecked (toggle)
            x.bind("<Button-1>", lambda e, k=sid: self.toggle(k))
        row.sid = sid
        row.problem = why
        row.bg_parts = parts
        row.check_lbl = check
        row.name_lbl = name
        row.kinds_lbl = kinds
        row.count_lbl = count
        row.painted = None
        return row

    def _paint(self, row) -> None:
        chosen = row.sid in self.selected
        if row.painted is chosen:
            return
        row_bg = self._c("hover", "#45475a") if chosen else self._c("card", "#252538")
        for x in row.bg_parts:
            x.configure(bg=row_bg)
        row.check_lbl.configure(text="☑" if chosen else "☐",
                                fg=self._c("green", "#a6e3a1") if chosen else
                                (self._c("muted", "#6c7086") if row.problem else self._c("text")))
        row.name_lbl.configure(font=("Segoe UI", 10, "bold" if chosen else "normal"))
        row.painted = chosen

    def refresh_marks(self, sids=None) -> None:
        """Repaint the rows of the sets `sids` (None - every shown row) and the group headers - no rebuild."""
        want = None if sids is None else set(sids)
        for row in self.rows.values():
            if want is None or row.sid in want:
                self._paint(row)
        for tp in list(self._headers):
            self._paint_header(tp)
        self.lbl_chosen.configure(text=self.chosen_text())

    def chosen_text(self) -> str:
        return t("sets_pick_chosen", n=len(self.selected), m=self.union_size())

    # ── marking ──
    def toggle(self, sid: str) -> bool:
        sid = str(sid)
        if not self._set(sid):
            return False
        if sid in self.selected:
            self.selected.remove(sid)
        elif self.problem(sid):
            return False
        else:
            self.selected.append(sid)
        self.refresh_marks([sid])
        return True

    def toggle_group(self, tp: str) -> bool:
        """The whole group (its visible sets): all usable checked - uncheck the group, else check the usable rest."""
        sids = self._group_sets(tp)
        if not sids:
            return False
        if self._group_full(tp):
            for sid in sids:
                if sid in self.selected:
                    self.selected.remove(sid)
        else:
            for sid in sids:
                if sid not in self.selected and not self.problem(sid):
                    self.selected.append(sid)
        self.refresh_marks(sids)
        return True

    def select_visible(self, on: bool = True) -> None:
        for sid in self.visible():
            if on and sid not in self.selected and not self.problem(sid):
                self.selected.append(sid)
            elif not on and sid in self.selected:
                self.selected.remove(sid)
        self.refresh_marks()

    def new(self, kinds: list) -> Optional[dict]:
        """"＋ Новое избранное": on_new(types) makes it; it goes into its groups and is checked (when usable)."""
        if self.on_new is None:
            return None
        st = self.on_new(list(kinds))
        if not isinstance(st, dict) or not st.get("id"):
            return None
        sid = str(st["id"])
        own = [x for x in (st.get("types") or [st.get("type")]) if x] or list(kinds)
        order = [tp for tp, _ in TYPES]
        for tp in own:
            group = next((g for g in self.groups if g[0] == tp), None)
            if group is None:
                group = (tp, [])
                self.groups.append(group)
                self.groups.sort(key=lambda g: order.index(g[0]) if g[0] in order else len(order))
            if not any(str(s["id"]) == sid for s in group[1]):
                group[1].append(dict(st))
            head = self._headers.pop(tp, None)       # the count of the group changed
            if head is not None:
                head.destroy()
        self._problems.pop(sid, None)
        self._sizes.pop(sid, None)
        if not self.problem(sid) and sid not in self.selected:
            self.selected.append(sid)
        self.render()
        return st

    # ── result ──
    def ok(self) -> None:
        if not self.selected:
            return
        self.result = list(self.selected)
        self._close()


class ChainsSettings(_Modal):
    """⚙ "Настройки цепочек" of the window (decision of the user 10.11.2026). Item "Bridge отказоустойчивости": the
    active favorites sets (`sets_names() -> "A + B"`; by default the builtin "Все AmneziaWG"), "Выбрать…" ->
    `on_choose() -> [set id] | None` (the window's SetsChooser over this one), then `on_save(ids) -> ""` (saved) or
    the error text shown in red here (chains_model.set_failover_sets refused). The gray hint says what the sets are
    for. Built without show() for the tests; `result` is always None (every choice is saved at once).
    Item "Копии AmneziaWG" (11.11.2026, only with `on_dedupe`): the red button -> on_dedupe() (the window asks first)."""

    def __init__(self, parent, sets_names: Callable[[], str], on_choose: Callable[[], Optional[list]],
                 on_save: Callable[[list], str], colors: Optional[dict] = None, title: str = "",
                 scale: float = 1.0, on_dedupe: Optional[Callable[[], Any]] = None) -> None:
        import tkinter as tk
        self.tk = tk
        self.C = colors or {}
        self.scale = scale
        self.result = None
        self.sets_names = sets_names
        self.on_choose = on_choose
        self.on_save = on_save
        bg, card = self._c("bg", "#1e1e2e"), self._c("card", "#252538")
        w = self.win = tk.Toplevel(parent)
        w.withdraw()
        w.title(title or t("settings_title"))
        w.configure(bg=bg)
        w.transient(parent)
        w.resizable(False, False)
        w.protocol("WM_DELETE_WINDOW", self.cancel)
        tk.Label(w, text=t("settings_title"), bg=bg, fg=self._c("text"), font=("Segoe UI", 11, "bold"),
                 anchor="w").pack(fill=tk.X, padx=self.px(16), pady=(self.px(14), self.px(8)))
        box = self.box = tk.Frame(w, bg=card, highlightthickness=1, highlightbackground=self._c("hover", "#45475a"))
        box.pack(fill=tk.X, padx=self.px(16), pady=(0, self.px(10)))
        tk.Label(box, text=t("fo_sets_head"), bg=card, fg=self._c("peach", "#fab387"), font=("Segoe UI", 10, "bold"),
                 anchor="w").pack(fill=tk.X, padx=self.px(12), pady=(self.px(8), self.px(2)))
        row = tk.Frame(box, bg=card)
        row.pack(fill=tk.X, padx=self.px(12))
        self.lbl_sets = tk.Label(row, text="", bg=card, fg=self._c("yellow", "#f9e2af"), font=("Segoe UI", 9),
                                 anchor="w", justify="left", wraplength=self.px(300))
        self.lbl_sets.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.btn_choose = self._button(row, t("fo_sets_choose"), self._c("yellow", "#f9e2af"), self.choose)
        self.btn_choose.pack(side=tk.RIGHT, padx=(self.px(8), 0))
        self.lbl_hint = tk.Label(box, text=t("fo_sets_hint"), bg=card, fg=self._c("muted", "#6c7086"),
                                 font=("Segoe UI", 8), anchor="w", justify="left", wraplength=self.px(420))
        self.lbl_hint.pack(fill=tk.X, padx=self.px(12), pady=(self.px(4), self.px(2)))
        self.lbl_error = tk.Label(box, text="", bg=card, fg=self._c("red", "#f38ba8"), font=("Segoe UI", 8),
                                  anchor="w", justify="left", wraplength=self.px(420))
        self.lbl_hint.pack_configure(pady=(self.px(4), self.px(10)))    # the error goes under it when there is one
        self.on_dedupe = on_dedupe
        self.box_dedupe = self.btn_dedupe = self.lbl_dedupe = None
        if on_dedupe is not None:                # "Копии AmneziaWG" (11.11.2026): only when the window wires it
            dd = self.box_dedupe = tk.Frame(w, bg=card, highlightthickness=1,
                                            highlightbackground=self._c("hover", "#45475a"))
            dd.pack(fill=tk.X, padx=self.px(16), pady=(0, self.px(10)))
            tk.Label(dd, text=t("dd_head"), bg=card, fg=self._c("peach", "#fab387"), font=("Segoe UI", 10, "bold"),
                     anchor="w").pack(fill=tk.X, padx=self.px(12), pady=(self.px(8), self.px(2)))
            self.lbl_dd_hint = tk.Label(dd, text=t("dd_hint"), bg=card, fg=self._c("muted", "#6c7086"),
                                        font=("Segoe UI", 8), anchor="w", justify="left", wraplength=self.px(420))
            self.lbl_dd_hint.pack(fill=tk.X, padx=self.px(12), pady=(0, self.px(6)))
            self.btn_dedupe = self._button(dd, t("dd_button"), self._c("red", "#f38ba8"), self.dedupe)
            self.btn_dedupe.pack(anchor="w", padx=self.px(12), pady=(0, self.px(8)))
            self.lbl_dedupe = tk.Label(dd, text="", bg=card, fg=self._c("subtext", "#a6adc8"), font=("Segoe UI", 8),
                                       anchor="w", justify="left", wraplength=self.px(420))
        bottom = tk.Frame(w, bg=self._c("surface", "#181825"))
        bottom.pack(fill=tk.X)
        self.btn_close = self._button(bottom, t("settings_close"), self._c("subtext"), self.cancel)
        self.btn_close.pack(side=tk.RIGHT, padx=self.px(12), pady=self.px(8))
        w.bind("<Escape>", lambda e: self.cancel())
        self.refresh()

    def refresh(self) -> None:
        names = self.sets_names() or ""
        self.lbl_sets.configure(text=t("fo_sets_now", names=names) if names else t("fo_sets_none"))

    def choose(self) -> bool:
        """"Выбрать…": the chooser, then save; an error stays in red under the hint."""
        ids = self.on_choose()
        if not ids:
            return False
        err = self.on_save(list(ids)) or ""
        self.lbl_error.configure(text=err)
        if err:
            self.lbl_error.pack(fill=self.tk.X, padx=self.px(12), pady=(0, self.px(8)))
        else:
            self.lbl_error.pack_forget()
        self.refresh()
        return not err

    def dedupe(self) -> Any:
        """"Удалить копии AmneziaWG": on_dedupe() (the window asks and deletes); its "text" shows under the button."""
        if self.on_dedupe is None:
            return None
        res = self.on_dedupe()
        text = str(res.get("text") or "") if isinstance(res, dict) else ""
        if self.lbl_dedupe is not None:
            self.lbl_dedupe.configure(text=text)
            if text:
                self.lbl_dedupe.pack(fill=self.tk.X, padx=self.px(12), pady=(0, self.px(8)))
            else:
                self.lbl_dedupe.pack_forget()
        return res


def pick_kind(parent, colors=None, title: str = "", scale: float = 1.0, question: str = "",
              factory: Callable[..., KindChooser] = KindChooser) -> Optional[str]:
    return factory(parent, colors=colors, title=title, scale=scale, question=question).show()


def pick_sets(parent, groups, selected=(), problem=None, size=None, colors=None, title: str = "",
              scale: float = 1.0, on_new=None, union=None, hint: str = "",
              factory: Callable[..., SetsChooser] = SetsChooser) -> Optional[list]:
    return factory(parent, groups, selected=list(selected or []), problem=problem, size=size, colors=colors,
                   title=title, scale=scale, on_new=on_new, union=union, hint=hint).show()


def pick_set(parent, type_: str, nodes=None, apps_data=None, colors=None, title: str = "",
             set_: Optional[dict] = None, scale: float = 1.0,
             factory: Callable[..., SetPicker] = SetPicker, types: Optional[list] = None,
             reserve_check: Optional[Callable[[str], str]] = None) -> Optional[dict]:
    kw: dict[str, Any] = {}
    if types:
        kw["types"] = list(types)
    if reserve_check is not None:
        kw["reserve_check"] = reserve_check
    return factory(parent, type_, nodes, apps_data, colors=colors, title=title, set_=set_, scale=scale, **kw).show()


def pick_pool(parent, chain: dict, index: int, nodes=None, apps_data=None, colors=None, title: str = "",
              scale: float = 1.0, factory: Callable[..., PoolPicker] = PoolPicker,
              data: Optional[dict] = None) -> Optional[dict]:
    kw = {"data": data} if data is not None else {}
    return factory(parent, chain, index, nodes, apps_data, colors=colors, title=title, scale=scale, **kw).show()


def pick(parent, hops: list, index: int, mode: str = "insert", nodes=None, apps_data=None, colors=None,
         title: str = "", scale: float = 1.0, current: Optional[dict] = None,
         factory: Callable[..., HopPicker] = HopPicker, only_type: str = "", type_filter: str = "",
         chain_id: str = "") -> Optional[dict]:
    kw: dict[str, Any] = {}
    if only_type:
        kw["only_type"] = only_type
    if type_filter:
        kw["type_filter"] = type_filter
    if chain_id:
        kw["chain_id"] = chain_id
    return factory(parent, hops, index, mode, nodes, apps_data, colors=colors, title=title, scale=scale,
                   current=current, **kw).show()
