"""Failover sub-chains in the window of mod "chains" (SYSTEM_PROFILE_SPEC.md 15.8 C, MODS_CONTRACT.md "Failover
sub-chains (10.11.2026)"): the button "＋ Сабцепочка" at the foot of a chain card and its units under the chain
picture (decision of the user 10.11.2026: a sub-chain looks like the chain scaled down):

    Итог: 🌐 работает · 412 мс ...   [★ основная · ● работает · 50 мс]       <- the badge of the main unit
    сабцепочка 1      [bridge1]──▶[выход]                                ✕   <- a mini strip per sub-chain
    ● работает · 61 мс
    <subs_hint>

The mini strip is chain_strip.ChainStrip(bare=True, compact=True) of `unit_chain(chain, uid)` (the same hops, hop 1 -
the unit's own); a click on its hop 1 edits hop 1 of THAT unit, a click on hops 2..N edits the shared hop of the
chain (the window decides: ChainsConsole.unit_hop_click / unit_hop_menu).

`unit_rows` is pure (the tests check it without Tk); `UnitsPanel` draws the units and redraws them in place
(`update`) when the Watcher writes a probe (ChainsConsole.update_states). The model API of the units
(chains_failover.unit_chain / set_unit_hop / is_standard / standard_problem) is reached through the wrappers below:
a model without it yet keeps the window working (a copy with the unit's bridge, set_ref)."""

from __future__ import annotations

import copy
from typing import Any, Callable, Optional

import chains_failover
import chains_model
from chains_texts import t


def unit_rows(chain: dict, state: Optional[dict], title: Callable[[str], str]) -> list[dict]:
    """[{"id", "n", "main", "active", "role", "status", "color", "bridge", "ping", "removable", "error"}] - the
    units of the chain in order (the main one first) with what the runner wrote to the state ("units"); a unit the
    runner does not know yet - "… проверка". `title(sid)` - the user's name of a bridge."""
    st = state or {}
    by_id = {str(u.get("id") or ""): u for u in st.get("units") or [] if isinstance(u, dict)}
    rows = []
    for k, u in enumerate(chains_failover.units(chain)):
        s = by_id.get(u["id"]) or {}
        kill, ok = bool(s.get("kill")), s.get("ok")
        if kill:
            status, color = t("unit_kill"), "red"
        elif ok is True:
            status, color = t("unit_ok"), "green"
        elif ok is False:
            status, color = t("unit_down"), "red"
        else:
            status, color = t("unit_wait"), "muted"
        ms = s.get("ms")
        rows.append({"id": u["id"], "n": k, "main": u["main"], "active": bool(s.get("active")),
                     "role": t("unit_main") if u["main"] else t("unit_sub", n=k),
                     "status": status, "color": color,
                     "bridge": t("unit_bridge", name=title(u["ref"]) if u["ref"] else "-"),
                     "ping": t("unit_ping", ms=ms) if ok is True and not kill and ms is not None else "",
                     "removable": not u["main"], "error": str(s.get("error") or "")})
    return rows


def add_state(chain: dict, nodes=(), apps=None) -> tuple[bool, str]:
    """(may add, text of the button): "＋ Сабцепочка" or the gray one with the reason."""
    why = chains_failover.sub_problem(chain, nodes, apps)
    return (not why, t("sub_add") if not why else t("sub_add_no", why=why))


def inert_hops(chain: dict) -> list[tuple[int, list[str]]]:
    """[(hop number 1..N, [what])] - the hop switches that do not act in the sub-chain mode (C2-а, decision of the
    user 10.11.2026: hops 2..N are shared by all units and fixed): auto-pick, ⚡ fast and 🛡 reserve of hops 2..N,
    ⚡ fast of hop 1 (its auto-pick is the units' own bridge pick and acts). [] without subs."""
    if not chains_failover.has_subs(chain):
        return []
    out = []
    for i, h in enumerate((chain or {}).get("hops") or []):
        what = []
        if i and chains_model.hop_auto(h):
            what.append(t("subs_off_auto"))
        if h.get("fast") is True:
            what.append(t("subs_off_fast"))
        if i and h.get("reserve"):
            what.append(t("subs_off_reserve"))
        if what:
            out.append((i + 1, what))
    return out


def subs_hint(chain: dict) -> str:
    """The gray hint under the units: hops 2..N are fixed in the sub-chain mode, and - when some are on - the
    switches of the hops that do not act now. "" without subs."""
    if not chains_failover.has_subs(chain):
        return ""
    text = t("subs_hint")
    off = inert_hops(chain)
    if off:
        text += "\n" + t("subs_off", hops=", ".join(t("subs_off_hop", n=n, what=", ".join(w)) for n, w in off))
    return text


# ── the model API of the units (chains_failover, 10.11.2026) ──
def unit_chain(chain: dict, uid: str) -> dict:
    """A copy of the chain whose hops[0] is hop 1 of unit `uid` (chains_failover.unit_chain). ValueError - no such
    unit."""
    fn = getattr(chains_failover, "unit_chain", None)
    if fn is not None:
        return fn(chain, uid)
    u = chains_failover.unit_of(chain, uid)
    if u is None:
        raise ValueError(f"нет единицы {uid}")
    out = copy.deepcopy(chain)
    if not u["main"] and out.get("hops"):
        out["hops"][0] = {"kind": "proxy", "ref": u["ref"]}
    return out


def set_unit_hop(chain: dict, uid: str, hop: dict) -> None:
    """Hop 1 of unit `uid` = `hop` (chains_failover.set_unit_hop; ValueError with the reason)."""
    fn = getattr(chains_failover, "set_unit_hop", None)
    if fn is not None:
        fn(chain, uid, hop)
        return
    u = chains_failover.unit_of(chain, uid)
    if u is None:
        raise ValueError(f"нет единицы {uid}")
    if u["main"]:
        chain["hops"][0] = dict(hop)
    elif not chains_failover.set_ref(chain, uid, str(hop.get("ref") or "")):
        raise ValueError(f"мост {hop.get('ref')} не подходит")


def standard_units() -> int:
    return int(getattr(chains_failover, "STANDARD_UNITS", 3))


def standard_state(chain: dict, nodes=(), apps=None) -> tuple[bool, str]:
    """(on, why not): "Стандартная отказоустойчивость" of the chain - on (chains_failover.is_standard) and why it may
    not be turned on now (standard_problem; "" - may)."""
    on_fn = getattr(chains_failover, "is_standard", None)
    why_fn = getattr(chains_failover, "standard_problem", None)
    on = bool(on_fn(chain)) if on_fn is not None else False
    if why_fn is None:
        return on, "" if on else "нет в модели (chains_failover.standard_problem)"
    try:
        why = "" if on else str(why_fn(chain, nodes or (), apps) or "")
    except Exception as e:                    # the window never falls on a model refusal
        why = str(e) or type(e).__name__
    return on, why


def unit_view(chain: dict, uid: str, state: Optional[dict], nodes=(), apps=None, data=None):
    """chain_strip.ChainView of the mini strip of unit `uid`: the hops of unit_chain, the globes by the unit's last
    probe (the runner's "units" of the chain state: ok - every hop answered; else gray), no "( + )"."""
    import chain_strip
    st = state or {}
    probe = unit_chain(chain, uid)
    s = next((u for u in st.get("units") or [] if isinstance(u, dict) and str(u.get("id") or "") == uid), {})
    ok = s.get("ok") if isinstance(s.get("ok"), bool) and not s.get("kill") else None
    own = {"ok": ok, "hops": [True] * len(probe.get("hops") or []) if ok else [],
           "ping_ms": s.get("ms") if ok else None}
    if "running" in st:
        own["running"] = bool(st.get("running"))
    view = chain_strip.view_of(probe, own, nodes or [], apps, data=data)
    view.can_left = view.can_right = (False, "")
    return view


def _set(widget, **kw) -> None:
    """widget.configure(**kw) only when a value differs from what this panel last gave it (18.11.2026, CPU: the
    unchanged configure of the units' labels on every Watcher probe was ~10% of the samples of the mod, py-spy -
    each one re-measures the text and re-requests the geometry). The labels are configured by this panel only (their
    tooltips read the panel's data dict), so the remembered values are what the widget holds; a new widget (_build)
    starts with nothing remembered."""
    last = getattr(widget, "_v2s_cfg", None)
    if last is None:
        last = {}
        try:
            widget._v2s_cfg = last
        except AttributeError:
            widget.configure(**kw)
            return
    todo = {k: v for k, v in kw.items() if k not in last or last[k] != v}
    if todo:
        widget.configure(**todo)
        last.update(todo)


class UnitsPanel:
    """The units of one chain card: the badge of the main unit (in `main_parent` - the total line of the chain strip -
    when given, else at the top of the panel), a mini strip per sub-chain with its role, state, ping and "✕", the
    gray hint. `rows[uid]` = {"role", "status", "ping", "bridge", "remove", "strip", "line", "data"} ("remove" /
    "strip" None for the main unit, "bridge" None - the bridge is hop 1 of the mini strip). `unit_view(uid) ->
    ChainView` - the mini strip of a sub; `on_hop_click(uid, index)` / `on_hop_menu(uid, index, event)` - a click /
    right click on a hop of a mini strip."""

    LEFT_W = 190                  # the column of the role / state of a sub-chain (the mini strips line up)

    def __init__(self, parent, colors: dict, px: Callable[[Any], Any], button: Callable[..., Any],
                 on_remove: Callable[[str], Any], unit_view: Optional[Callable[[str], Any]] = None,
                 on_hop_click: Optional[Callable[[str, int], Any]] = None,
                 on_hop_menu: Optional[Callable[[str, int, Any], Any]] = None, main_parent=None,
                 scale: float = 1.0) -> None:
        import tkinter as tk
        self.tk = tk
        self.C = colors
        self.px = px
        self.button = button
        self.on_remove = on_remove
        self.unit_view = unit_view
        self.on_hop_click = on_hop_click
        self.on_hop_menu = on_hop_menu
        self.main_parent = main_parent
        self.scale = scale
        self.frame = tk.Frame(parent, bg=colors["card"])
        self.badge = None         # the pill of the main unit
        self.rows: dict[str, dict] = {}
        self._ids: list[str] = []
        self.hint = None          # the gray label "hops 2..N are fixed" (subs_hint)
        self._hint = ""

    def pack(self, **kw) -> None:
        self.frame.pack(**kw)

    def update(self, rows: list[dict], hint: str = "") -> None:
        """Draw the units; the same units - only the texts, colors and mini strips change (no blinking rebuild).
        `hint` - the gray line under them (subs_hint)."""
        ids = [r["id"] for r in rows]
        self._hint = hint
        if ids != self._ids:
            self._build(rows)
            return
        if self.hint is not None:
            _set(self.hint, text=hint)
        for r in rows:
            w = self.rows.get(r["id"])
            if w is None:
                continue
            _set(w["role"], text=r["role"], fg=self._role_fg(r))
            _set(w["status"], text=r["status"], fg=self.C[r["color"]])
            if w.get("bridge") is not None:
                _set(w["bridge"], text=r["bridge"])
            _set(w["ping"], text=r["ping"])
            w["data"].clear()
            w["data"].update(r)
            if w.get("strip") is not None:
                view = self._view(r["id"])
                # 18.11.2026 (CPU): the same view as drawn - nothing to redraw (a mini strip has no manual checks /
                # rename of its own: what it shows is its view only; ChainView / HopView are dataclasses, == by value)
                if view is not None and view != getattr(w["strip"], "view", None):
                    w["strip"].update_view(view)

    def _role_fg(self, r: dict) -> str:
        if r["active"]:
            return self.C["peach"]
        return self.C["subtext"] if r["main"] else self.C["text"]

    def _view(self, uid: str):
        if self.unit_view is None:
            return None
        try:
            return self.unit_view(uid)
        except (ValueError, KeyError):
            return None

    def _destroy(self) -> None:
        for c in self.frame.winfo_children():
            c.destroy()
        if self.badge is not None:
            try:
                self.badge.destroy()
            except self.tk.TclError:
                pass
        self.badge = None

    def _tips(self, role, status, data: dict) -> None:
        from tooltip import Tooltip
        Tooltip(role, lambda d=data: t("unit_active_tip") if d.get("active") else
                (d.get("id", "") if d.get("main") else t("unit_strip_tip", n=d.get("n", ""))))
        Tooltip(status, lambda d=data: (t("unit_kill_tip") + (f"\n{d['error']}" if d.get("error") else ""))
                if d.get("color") == "red" else d.get("error") or d.get("status", ""))

    def _main_badge(self, r: dict) -> dict:
        """"★ основная · ● работает · 50 мс" - a small pill next to the total line of the chain."""
        tk, C = self.tk, self.C
        parent = self.main_parent if self.main_parent is not None else self.frame
        bg = C.get("control", C["card"])
        pill = tk.Frame(parent, bg=bg)
        if self.main_parent is not None:
            pill.pack(side=tk.LEFT, padx=self.px((12, 0)))
        else:
            pill.pack(anchor="w", padx=self.px((14, 6)), pady=self.px((0, 2)))
        self.badge = pill
        data = dict(r)
        role = tk.Label(pill, text=r["role"], bg=bg, fg=self._role_fg(r), font=("Segoe UI", 8, "bold"))
        role.pack(side=tk.LEFT, padx=self.px((6, 0)), pady=self.px(1))
        status = tk.Label(pill, text=r["status"], bg=bg, fg=C[r["color"]], font=("Segoe UI", 8))
        status.pack(side=tk.LEFT, padx=self.px((6, 0)))
        ping = tk.Label(pill, text=r["ping"], bg=bg, fg=C["teal"], font=("Segoe UI", 8))
        ping.pack(side=tk.LEFT, padx=self.px((4, 6)))
        self._tips(role, status, data)
        return {"line": pill, "role": role, "status": status, "bridge": None, "ping": ping, "remove": None,
                "strip": None, "data": data}

    def _sub_line(self, r: dict) -> dict:
        """One sub-chain: the role, state and ping on the left, the mini strip, "✕" on the right."""
        tk, C = self.tk, self.C
        import chain_strip
        line = tk.Frame(self.frame, bg=C["card"])
        line.pack(fill=tk.X, padx=self.px((14, 6)), pady=self.px((0, 3)))
        data = dict(r)
        left = tk.Frame(line, bg=C["card"])
        left.pack(side=tk.LEFT, anchor="n", pady=self.px((16, 0)))
        role = tk.Label(left, text=r["role"], bg=C["card"], fg=self._role_fg(r), anchor="w",
                        font=("Segoe UI", 9, "bold"))
        role.pack(anchor="w")
        st = tk.Frame(left, bg=C["card"])
        st.pack(anchor="w")
        status = tk.Label(st, text=r["status"], bg=C["card"], fg=C[r["color"]], anchor="w", font=("Segoe UI", 8),
                          justify=tk.LEFT, wraplength=self.px(self.LEFT_W - 40))
        status.pack(side=tk.LEFT)
        ping = tk.Label(st, text=r["ping"], bg=C["card"], fg=C["teal"], font=("Segoe UI", 8))
        ping.pack(side=tk.LEFT, padx=self.px((4, 0)))
        tk.Frame(left, bg=C["card"], width=self.px(self.LEFT_W), height=0).pack(anchor="w")    # the column width
        self._tips(role, status, data)
        rm = None
        if r["removable"]:
            uid = r["id"]
            rm = self.button(line, t("unit_remove"), C["red"], lambda u=uid: self.on_remove(u), font=8,
                             pad=4, tip=lambda: t("unit_remove_tip"))
            rm.pack(side=tk.RIGHT, anchor="n", pady=self.px((16, 0)))
        strip = None
        view = self._view(r["id"])
        if view is not None:
            uid = r["id"]
            strip = chain_strip.ChainStrip(
                line, view, compact=True, bare=True, colors=C, scale=self.scale * 0.9, bg=C["card"],
                on_hop_click=(lambda i, u=uid: self.on_hop_click(u, i)) if self.on_hop_click else None,
                on_hop_menu=(lambda i, e, u=uid: self.on_hop_menu(u, i, e)) if self.on_hop_menu else None)
            strip.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=self.px((6, 4)))
        return {"line": line, "role": role, "status": status, "bridge": None, "ping": ping, "remove": rm,
                "strip": strip, "data": data}

    def _build(self, rows: list[dict]) -> None:
        tk = self.tk
        self._destroy()
        self.rows = {}
        self.hint = None
        self._ids = [r["id"] for r in rows]
        if not rows:
            return
        for r in rows:
            if r["main"]:
                self.rows[r["id"]] = self._main_badge(r)
        tk.Label(self.frame, text=t("units_head"), bg=self.C["card"], fg=self.C["muted"],
                 font=("Segoe UI", 8)).pack(anchor="w", padx=self.px((14, 6)))
        for r in rows:
            if not r["main"]:
                self.rows[r["id"]] = self._sub_line(r)
        self.hint = tk.Label(self.frame, text=self._hint, bg=self.C["card"], fg=self.C["muted"], font=("Segoe UI", 8),
                             anchor="w", justify=tk.LEFT, wraplength=self.px(560))
        self.hint.pack(anchor="w", padx=self.px((14, 6)), pady=self.px((1, 0)))
