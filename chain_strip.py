"""The picture of a proxy chain (MODS_CONTRACT.md "# Mod chains"): shared by the mods "chains" and "apps".

    PC -> ( + ) ─ [bridge1] ──▶ [bridge2] ──▶ [выход] ─ ( + ) -> Internet

ChainStrip (a tk.Frame) has three parts:
- head: the chain globe (green - the whole chain answered the last check), the user name (tooltip "Служебный id:
  chain-3", double click -> edit in place: Enter - on_rename(new name), Esc - cancel), the ✎ hint and `head_extra` -
  a frame on the right where the window of a mod puts its own buttons (start / stop, auto, delete...);
- hops: one box per hop in traffic order with "──▶" between them, the role badge above every box ("bridge1",
  "bridge2", ..., "выход" for the last one), inside - the hop globe (green when the probe through that hop answered,
  else gray), the name, the type, a note ("через :1262") and an error in red. A click on a box -> on_hop_click(index),
  a right click -> on_hop_menu(index, event). A hop whose node rides another chain (a chain inside a chain,
  HopView.nested) has a mini line "⛓ <name>: A → B" - a click -> on_nested_click(chain id). "( + )" on both sides -> on_add_left() / on_add_right(); a side that
  cannot take a hop (ChainView.can_left / can_right False) has its plus grayed with the reason in the tooltip.
  A narrow window wraps the boxes onto more lines;
- total: "Итог: 🌐 работает · 412 мс · 🇳🇱 185.184.195.70 · проверено 01:31" and the error of the last check in red.

Globes (globe_check.GlobeCanvas): a click -> on_globe_click(index) (-1 the whole chain); the mod runs the check
(globe_check.run_check) and shows it with show_check(index, state): the wheel while it runs, green / red 2 s.
update_view() changes the boxes in place (the same widgets) while the number of hops stays the same.

compact=True - smaller fonts and paddings (the mini editor under an application in the mod "apps").
bare=True - the hops only: no head, no total line, no "( + )" (the mini strip of a failover sub-chain under the
strip of its chain, mods/chains/chains_subs_ui.UnitsPanel).
view_of(chain, state, nodes, apps_data, data) builds the ChainView from a chains_model record and state.json.
No host calls, no threads: the caller gives the data, update_view() redraws.
"""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass, field
from typing import Any, Optional

from globe_check import STATES, GlobeCanvas

#: the project palette (as in mods/apps/apps_console.C); `colors` of ChainStrip overrides any of them
C = {"bg": "#1e1e2e", "surface": "#181825", "card": "#252538", "control": "#313244", "hover": "#45475a",
     "text": "#cdd6f4", "subtext": "#a6adc8", "muted": "#6c7086", "red": "#f38ba8", "green": "#a6e3a1",
     "yellow": "#f9e2af", "blue": "#89b4fa", "peach": "#fab387", "teal": "#94e2d5", "purple": "#cba6f7"}

GLOBE = "🌐"
ARROW = "──▶"
LINK = "─"
PLUS = "( + )"
EDIT = "✎"
PROTO_TITLES = {"vless": "VLESS", "wireguard": "WireGuard", "amneziawg": "AmneziaWG", "socks5": "SOCKS5",
                "openvpn": "OpenVPN", "chain": "Цепочка"}

TEXTS = {
    "ru": {"id_tip": "Служебный id: {id}", "rename_tip": "Служебный id: {id}\nДвойной щелчок - переименовать",
           "total": "Итог:", "ok": "работает", "fail": "не отвечает", "unknown": "не проверено", "stopped": "остановлена",
           "ms": "{ms} мс", "at": "проверено {at}", "add_left": "Добавить звено слева - новый bridge1",
           "add_right": "Добавить звено справа - новый выход", "hop_tip": "Щелчок - заменить, правая кнопка - меню",
           "no_hops": "звеньев нет - нажмите ( + )", "port": "порт :{port}",
           "nested_tip": "Цепочка внутри цепочки - открыть", "exit_node": "свой сокет :{port} · On-Bridge",
           "auto_hop": "🔄 авто из {n}", "fav_hop": "⭐ {name} · {n}", "fav_short": "⭐ {name}",
           "fav_more": "{names} + ещё {k}", "fav_many_short": "⭐ {k} {word} · {n}",
           "fast_hop": "⚡ быстрейший", "fast_ms": "⚡ быстрейший · {ms} мс", "fast_short": "⚡",
           "fast_ms_short": "⚡ {ms} мс", "reserve_hop": "🛡 резерв {n} (подтверждено {m})",
           "reserve_short": "🛡 {m}/{n}", "cands_tip": "Кандидаты (замер):", "cand_ok": "ок", "cand_fail": "нет",
           "cand_unknown": "?",
           "hop_id_tip": "Служебный id звена: {id}", "lock_user": "🔒 Закреплено: автоподбор выключен\nЩелчок - открепить",
           "lock_fixed": "🔒 {why}", "type_tip": "Тип звена: {type}",
           "globe_tip": "Щелчок - проверить сейчас", "remove_tip": "Удалить звено",
           "socket": "через сокет :{port}", "socket_down": "через сокет · узел не запущен",
           "socket_plain": "через сокет", "clone": "⧉ копия {name}", "clone_short": "⧉ копия", "clone_tip": "Копия цепочки {name}"},
    "en": {"id_tip": "Service id: {id}", "rename_tip": "Service id: {id}\nDouble click - rename",
           "total": "Total:", "ok": "works", "fail": "no answer", "unknown": "not checked", "stopped": "stopped",
           "ms": "{ms} ms", "at": "checked {at}", "add_left": "Add a hop on the left - a new bridge1",
           "add_right": "Add a hop on the right - a new exit", "hop_tip": "Click - replace, right click - menu",
           "no_hops": "no hops - press ( + )", "port": "port :{port}",
           "nested_tip": "A chain inside the chain - open", "exit_node": "own socket :{port} · On-Bridge",
           "auto_hop": "🔄 auto of {n}", "fav_hop": "⭐ {name} · {n}", "fav_short": "⭐ {name}",
           "fav_more": "{names} + {k} more", "fav_many_short": "⭐ {k} {word} · {n}",
           "fast_hop": "⚡ fastest", "fast_ms": "⚡ fastest · {ms} ms", "fast_short": "⚡",
           "fast_ms_short": "⚡ {ms} ms", "reserve_hop": "🛡 reserve {n} (confirmed {m})",
           "reserve_short": "🛡 {m}/{n}", "cands_tip": "Candidates (measured):", "cand_ok": "ok", "cand_fail": "no",
           "cand_unknown": "?",
           "hop_id_tip": "Hop service id: {id}", "lock_user": "🔒 Pinned: auto-pick off\nClick - unpin",
           "lock_fixed": "🔒 {why}", "type_tip": "Hop type: {type}",
           "globe_tip": "Click - check now", "remove_tip": "Remove the hop",
           "socket": "via the socket :{port}", "socket_down": "via the socket · the node is not running",
           "socket_plain": "via the socket", "clone": "⧉ copy of {name}", "clone_short": "⧉ copy", "clone_tip": "A copy of the chain {name}"},
}


def _lang() -> str:
    try:
        import settings_manager
        lang = settings_manager.get_setting("language", "en")
    except Exception:
        lang = "en"
    return lang if lang in TEXTS else "en"


def _t(key: str, **kw: Any) -> str:
    val = TEXTS[_lang()].get(key) or TEXTS["en"].get(key, key)
    try:
        return val.format(**kw) if kw else val
    except (KeyError, IndexError, ValueError):
        return val


def proto_title(proto: str) -> str:
    return PROTO_TITLES.get(str(proto or "").lower(), str(proto or "").upper())


@dataclass
class HopView:
    role: str
    title: str
    proto: str
    ok: Optional[bool]
    note: str = ""
    error: str = ""
    nested: Optional[tuple] = None                     # (chain id, name, "A → B"): the node rides another chain
    ref: str = ""                                      # the hop ref (sid / group): the last known title of it
    hop_id: str = ""                                   # the hop service id (hop-<N>), "" - not given yet
    lock: str = ""                                     # "user" - 🔒 pinned by the user, "fixed" - no auto-pick here
    lock_why: str = ""                                 # the reason of "fixed"
    # fastest favorites with reserved exits (decision of the user 09.11.2026)
    cands: list = field(default_factory=list)          # [{"sid", "name", "ok", "ms"}]: the Watcher measures
    fast: bool = False                                 # chains_model.hop_fast: the working one with the lowest ping
    reserve: bool = False                              # chains_model.hop_reserve: the pool is reserved by the chain
    fav: str = ""                                      # the names of the bound favorites ("A + B", "Все VLESS")
    fav_n: int = 0                                     # the size of its pool (the union of the sets)
    fav_ids: list = field(default_factory=list)        # the ids of the bound favorites (chains_model.hop_sets)
    reserve_n: int = 0                                 # len(chains_model.reserve_pool(hop))
    reserve_ok: int = 0                                # of them confirmed by the host (state "reserved")


@dataclass
class ChainView:
    id: str
    name: str
    hops: list = field(default_factory=list)          # list[HopView]
    ok: Optional[bool] = None
    ping_ms: Optional[int] = None
    ip: str = ""
    flag: str = ""
    at: str = ""                                       # "HH:MM" of the last check
    error: str = ""
    port: int = 0
    running: bool = False
    can_left: tuple = (True, "")
    can_right: tuple = (True, "")
    clone_of: str = ""                                 # the name of the original of a copy (chains_model.clone_chain)


def status_text(ok: Optional[bool], checked: bool = False) -> str:
    """работает / не отвечает / не проверено; a chain checked before and stopped now - остановлена."""
    if ok is True:
        return _t("ok")
    if ok is False:
        return _t("fail")
    return _t("stopped") if checked else _t("unknown")


def total_parts(view: ChainView) -> list:
    """The bottom line without the globe: ["работает", "412 мс", "🇳🇱 185.184.195.70", "проверено 01:31"]."""
    parts = [status_text(view.ok, bool(view.at) and not view.running)]
    if view.ping_ms is not None:
        parts.append(_t("ms", ms=int(view.ping_ms)))
    if view.ip:
        parts.append(f"{view.flag} {view.ip}".strip())
    if view.at:
        parts.append(_t("at", at=view.at))
    return parts


def _hhmm(at: Any) -> str:
    """"2026-11-08T01:31:22" -> "01:31"; anything else as it is (short)."""
    text = str(at or "").strip()
    if not text:
        return ""
    if "T" in text:
        text = text.split("T", 1)[1]
    elif " " in text:
        text = text.rsplit(" ", 1)[1]
    return text[:5]


def _int(v: Any) -> Optional[int]:
    try:
        return int(v) if v not in (None, "", False) else None
    except (TypeError, ValueError):
        return None


#: (kind, ref) -> (title, proto, exit port) of the last NODE_LIST / apps data that knew the hop: while a node
#: restarts or NODE_LIST is not there yet the box keeps the name it had (no "Proxy-240" / "свой сокет :-" blink)
_KNOWN: dict = {}
_KNOWN_MAX = 512


def _known(hop: dict, title: str, proto: str, port: int, known: bool) -> tuple:
    key = (str(hop.get("kind") or ""), str(hop.get("ref") or ""))
    if known:
        if len(_KNOWN) >= _KNOWN_MAX and key not in _KNOWN:
            _KNOWN.clear()
        _KNOWN[key] = (title, proto, port or _KNOWN.get(key, ("", "", 0))[2])
        return title, proto, port or _KNOWN[key][2]
    last = _KNOWN.get(key)
    if last is None:
        return title, proto, port
    return last[0] or title, proto or last[1], port or last[2]


#: the keys of a view dict (IPC VIEW / VIEWS of the mod "chains", decision of the user 09.11.2026)
_HOP_KEYS = ("role", "title", "proto", "ok", "note", "error", "nested", "ref", "hop_id", "lock", "lock_why",
             "cands", "fast", "reserve", "fav", "fav_n", "fav_ids", "reserve_n", "reserve_ok")
_FAV_SHORT = 12                                        # compact: the name of the favorites cut to so many chars
_FAV_NAMES = 2                                         # the note names so many favorites, then "+ ещё N"


def fav_names(names) -> str:
    """The names of the favorites of a hop for its note: "A", "A + B", "A + B + ещё 2"."""
    names = [str(x) for x in names or [] if str(x)]
    head = " + ".join(names[:_FAV_NAMES])
    return _t("fav_more", names=head, k=len(names) - _FAV_NAMES) if len(names) > _FAV_NAMES else head


def _sets_word(k: int) -> str:
    if _lang() == "en":
        return "set" if k == 1 else "sets"
    if k % 10 == 1 and k % 100 != 11:
        return "набор"
    if 2 <= k % 10 <= 4 and not 12 <= k % 100 <= 14:
        return "набора"
    return "наборов"


def cand_ms(hop: HopView) -> Optional[int]:
    """The ping of the current proxy of the hop by its last measure (cands), None - not measured / not working."""
    for c in hop.cands or []:
        if isinstance(c, dict) and c.get("sid") == hop.ref and c.get("ok") is True:
            return None if isinstance(c.get("ms"), bool) else _int(c.get("ms"))
    return None


def note_marks(hop: HopView) -> list:
    """[(full, short)] of the marks of the hop in its note, in this order: ⭐ favorites, ⚡ fastest, 🛡 reserve."""
    out = []
    if hop.fav:
        k = len(hop.fav_ids or [])
        if k > 1:                                      # several favorites (09.11.2026): "⭐ 2 набора · 50"
            short = _t("fav_many_short", k=k, word=_sets_word(k), n=hop.fav_n)
        else:
            short = _t("fav_short", name=hop.fav if len(hop.fav) <= _FAV_SHORT
                       else hop.fav[:_FAV_SHORT - 1].rstrip() + "…")
        out.append((_t("fav_hop", name=hop.fav, n=hop.fav_n), short))
    if hop.fast:
        ms = cand_ms(hop)
        out.append((_t("fast_ms", ms=ms), _t("fast_ms_short", ms=ms)) if ms is not None
                   else (_t("fast_hop"), _t("fast_short")))
    if hop.reserve:
        out.append((_t("reserve_hop", n=hop.reserve_n, m=hop.reserve_ok),
                    _t("reserve_short", n=hop.reserve_n, m=hop.reserve_ok)))
    return out


def compact_note(hop: HopView) -> str:
    """The note of the compact strip: the marks short ("⚡ 120 мс", "🛡 1/2", "⭐ Discord")."""
    note = hop.note
    for full, short in note_marks(hop):
        note = note.replace(full, short)
    return note


def _cands_of(rows: Any, nodes=()) -> list:
    """[{"sid", "name", "ok", "ms"}] of the Watcher measures of a hop (state "cands"); junk rows skipped; the name
    from NODE_LIST (the sid when unknown)."""
    import chains_model
    out = []
    for r in rows if isinstance(rows, (list, tuple)) else []:
        if not isinstance(r, dict) or not str(r.get("sid") or ""):
            continue
        sid = str(r["sid"])
        name = str(r.get("name") or "") or chains_model.hop_title({"kind": "proxy", "ref": sid}, nodes)
        ms = None if isinstance(r.get("ms"), bool) else _int(r.get("ms"))
        out.append({"sid": sid, "name": name, "ok": r["ok"] if isinstance(r.get("ok"), bool) else None, "ms": ms})
    return out
_VIEW_KEYS = ("id", "name", "ok", "ping_ms", "ip", "flag", "at", "error", "port", "running", "can_left", "can_right",
              "clone_of")


def view_to_dict(view: ChainView) -> dict:
    """JSON-safe dict of a ChainView: the mod "chains" sends the view of its card (VIEW / VIEWS), the mod "apps"
    draws the same picture (view_from_dict)."""
    out = {k: getattr(view, k) for k in _VIEW_KEYS}
    out["can_left"], out["can_right"] = list(view.can_left), list(view.can_right)
    out["hops"] = []
    for h in view.hops:
        d = {k: getattr(h, k) for k in _HOP_KEYS}
        d["nested"] = list(h.nested) if h.nested else None
        d["cands"] = [dict(c) for c in h.cands or []]
        d["fav_ids"] = [str(x) for x in h.fav_ids or []]
        out["hops"].append(d)
    return out


def view_from_dict(d: Any) -> Optional[ChainView]:
    """ChainView of view_to_dict(); tolerant: unknown keys ignored, missing ones default; None - not a view."""
    if not isinstance(d, dict) or not str(d.get("id") or ""):
        return None

    def opt_bool(v):
        return v if isinstance(v, bool) else None

    def num(v):
        return 0 if isinstance(v, bool) else _int(v) or 0

    def pair(v):
        v = list(v) if isinstance(v, (list, tuple)) else []
        return (bool(v[0]) if v else True, str(v[1]) if len(v) > 1 else "")

    hops = []
    raw_hops = d.get("hops") if isinstance(d.get("hops"), (list, tuple)) else []
    for h in raw_hops:
        if not isinstance(h, dict):
            continue
        nested = h.get("nested")
        hops.append(HopView(role=str(h.get("role") or ""), title=str(h.get("title") or ""),
                            proto=str(h.get("proto") or ""), ok=opt_bool(h.get("ok")), note=str(h.get("note") or ""),
                            error=str(h.get("error") or ""),
                            nested=tuple(str(x) for x in nested) if isinstance(nested, (list, tuple)) and nested
                            else None,
                            ref=str(h.get("ref") or ""), hop_id=str(h.get("hop_id") or ""),
                            lock=str(h.get("lock") or "") if h.get("lock") in ("user", "fixed") else "",
                            lock_why=str(h.get("lock_why") or ""),
                            cands=_cands_of(h.get("cands")), fast=h.get("fast") is True,
                            reserve=h.get("reserve") is True, fav=str(h.get("fav") or ""), fav_n=num(h.get("fav_n")),
                            fav_ids=[str(x) for x in h.get("fav_ids") if isinstance(x, str) and x]
                            if isinstance(h.get("fav_ids"), (list, tuple)) else [],
                            reserve_n=num(h.get("reserve_n")), reserve_ok=num(h.get("reserve_ok"))))
    return ChainView(id=str(d["id"]), name=str(d.get("name") or d["id"]), hops=hops, ok=opt_bool(d.get("ok")),
                     ping_ms=None if isinstance(d.get("ping_ms"), bool) else _int(d.get("ping_ms")), ip=str(d.get("ip") or ""), flag=str(d.get("flag") or ""),
                     at=str(d.get("at") or ""), error=str(d.get("error") or ""), port=0 if isinstance(d.get("port"), bool) else _int(d.get("port")) or 0,
                     running=bool(d.get("running")), can_left=pair(d.get("can_left")),
                     can_right=pair(d.get("can_right")), clone_of=str(d.get("clone_of") or ""))


def view_of(chain: dict, state: Optional[dict], nodes=(), apps_data=None, data=None) -> ChainView:
    """ChainView of a chains_model record. `state` - the whole state.json ({id: {...}}) or the record of this chain
    ({"ok", "ping_ms", "ip", "flag", "at", "hops", "via", "error", "running"}); None / {} - not checked yet.
    `data` - the whole "chains" (names and hops of a chain inside the chain, HopView.nested)."""
    import chains_model
    cid = str(chain.get("id") or "")
    st = state or {}
    if cid and isinstance(st.get(cid), dict):
        st = st[cid]
    elif not any(k in st for k in ("ok", "hops", "at", "error", "ping_ms")):
        st = {}
    hops = list(chain.get("hops") or [])
    nodes = list(nodes or [])
    oks = st.get("hops") if isinstance(st.get("hops"), list) else []
    via = _int(st.get("via"))
    all_cands = st.get("cands") if isinstance(st.get("cands"), dict) else {}
    reserved = {str(x) for x in st.get("reserved") or [] if x} if isinstance(st.get("reserved"), list) else set()
    views = []
    for i, hop in enumerate(hops):
        ok = oks[i] if i < len(oks) and isinstance(oks[i], bool) else None
        note = f"через :{via}" if i == 0 and via else ""
        ref = str(hop.get("ref") or "")
        if hop.get("kind") == "group":
            known = chains_model._group_sub(apps_data, ref)[1] is not None
        elif chains_model.is_carrier_ref(ref):
            known = True
        else:
            known = any(str(n.get("sid") or "") == ref for n in nodes)
        exit_mode = i > 0 and i == chains_model.node_index(chain)      # node mode: this hop is the node itself
        port = chains_model.node_port(chain, nodes) if exit_mode else 0
        favs = [st for st in (chains_model.find_set(data, x) for x in chains_model.hop_sets(hop)) if st]
        fav_ids = [str(st.get("id") or "") for st in favs]
        fav = fav_names(str(st.get("name") or st.get("id") or "") for st in favs)
        fav_n = len(hop.get("pool") or []) if fav else 0
        title, proto, port = _known(hop, chains_model.hop_title(hop, nodes, apps_data),
                                    proto_title(chains_model.hop_type(hop, nodes, apps_data)
                                                or chains_model.hop_proto(hop, nodes, apps_data)), port, known)
        if exit_mode:                                  # the exit node keeps its own socket
            note = _t("exit_node", port=port if port else "-")
        elif chains_model.hop_socket(hop):             # through the node's own socket (09.11.2026)
            sport = chains_model.socket_port(hop, nodes)
            note = _t("socket", port=sport) if sport else _t("socket_down") if known else _t("socket_plain")
            if chains_model.hop_auto(hop):
                n = len(hop.get("pool") or [])
                auto = _t("fav_hop", name=fav, n=n) if fav else _t("auto_hop", n=n)
                note = " · ".join((note, auto))
        elif chains_model.hop_auto(hop):               # auto-pick on failure from its pool (On-Bridge: the bridges)
            own = str(chain.get("node") or "") if chains_model.is_service(chain) else ""
            pool = chains_model.effective_pool(hop, nodes, own) if own else (hop.get("pool") or [])
            fav_n = len(pool) if fav else 0
            auto = _t("fav_hop", name=fav, n=fav_n) if fav else _t("auto_hop", n=len(pool))
            note = " · ".join(x for x in (note, auto) if x)
        fast, reserve = chains_model.hop_fast(hop), chains_model.hop_reserve(hop)
        rpool = chains_model.reserve_pool(hop) if reserve else []
        hv = HopView(role=chains_model.role(i, len(hops)), title=title, proto=proto, ok=ok, ref=ref,
                     hop_id=str(hop.get("id") or ""), cands=_cands_of(all_cands.get(str(i)), nodes), fast=fast,
                     reserve=reserve, fav=fav, fav_n=fav_n, fav_ids=fav_ids if fav else [], reserve_n=len(rpool),
                     reserve_ok=sum(1 for s in rpool if s in reserved))
        if not exit_mode:                              # ⚡ fastest, 🛡 reserve after the pool (⭐ is in it already)
            extra = [full for full, _short in note_marks(hv)[1 if fav else 0:]]
            note = " · ".join(x for x in [note] + extra if x)
        hv.note = note
        lock_why = chains_model.lock_reason(chain, i)
        lock = "user" if hop.get("lock") and hop.get("kind") == "proxy" and not lock_why else "fixed" if lock_why             else ""
        nested = None
        if nodes:
            try:
                nested = chains_model.nested_of(hop, nodes, data, apps_data, own=cid)
            except Exception:
                nested = None
        error = ""
        if (apps_data is not None) if hop.get("kind") == "group" else bool(nodes):   # unknown data: no verdict
            try:
                error = chains_model.hop_problem(hops, i, hop, nodes, apps_data, chain_id=cid)
            except Exception:
                error = ""
        if not error and nodes:
            try:                                      # the same WireGuard key used by a node / an application
                conflict = next((c for c in chains_model.wg_conflicts(chain, nodes, apps_data) if c["index"] == i),
                                None)
                error = chains_model.conflict_text(conflict) if conflict else ""
            except Exception:
                error = ""
        hv.error, hv.nested, hv.lock, hv.lock_why = error, nested, lock, lock_why
        views.append(hv)
    ok = st.get("ok") if isinstance(st.get("ok"), bool) else None
    running = bool(st.get("running", False))
    src = chains_model.find(data, str(chain.get("clone_of") or "")) if chain.get("clone_of") and data else None
    if "running" in st and not running:          # stopped: gray globes, the last ping / IP / time stay
        ok = None
        for v in views:
            v.ok = None
    return ChainView(
        id=cid, name=str(chain.get("name") or cid), hops=views, ok=ok,
        ping_ms=_int(st.get("ping_ms")), ip=str(st.get("ip") or ""), flag=str(st.get("flag") or ""),
        at=_hhmm(st.get("at")), error=str(st.get("error") or ""), port=_int(chain.get("port")) or 0,
        running=running,
        can_left=tuple(chains_model.can_add(chain, "left", nodes, apps_data)),
        can_right=tuple(chains_model.can_add(chain, "right", nodes, apps_data)),
        clone_of=str(src.get("name") or src.get("id") or "") if src else "")


class ChainStrip(tk.Frame):
    """The chain picture; see the module doc. `widgets` - named parts (tests, the mods): name, globe, edit,
    plus_left, plus_right, hop:<i>, badge:<i>, hop_globe:<i>, hop_title:<i>, hop_proto:<i>, hop_error:<i>,
    hop_nested:<i>, total, total_globe, error. The globes are globe_check.GlobeCanvas (config(fg=...) / cget("fg")
    as on a Label); a click on one -> on_globe_click(index), index -1 = the whole chain (the head and the total
    globe); show_check(index, state) shows the manual check (the wheel, red, green).

    update_view() changes the boxes IN PLACE while the number of hops is the same (no destroy / create: a redraw
    never shows a half-built box, fix 08.11.2026); a different number of hops rebuilds them."""

    def __init__(self, master, view: ChainView, *, compact: bool = False, on_add_left=None, on_add_right=None,
                 on_hop_click=None, on_hop_menu=None, on_rename=None, colors: Optional[dict] = None,
                 scale: float = 1.0, bg: Optional[str] = None, on_nested_click=None, on_globe_click=None,
                 on_lock_click=None, bare: bool = False, on_hop_remove=None):
        self.C = dict(C)
        self.bare = bare                               # hops only (the mini strip of a sub-chain)
        self.C.update(colors or {})
        self.scale = scale
        self.compact = compact
        self.bg = bg or self.C["card"]
        super().__init__(master, bg=self.bg)
        self.view = view
        self.on_add_left = on_add_left
        self.on_add_right = on_add_right
        self.on_hop_click = on_hop_click
        self.on_hop_menu = on_hop_menu
        self.on_rename = on_rename
        self.on_nested_click = on_nested_click         # on_nested_click(chain id): the mini line of a nested chain
        self.on_globe_click = on_globe_click           # on_globe_click(index): -1 the whole chain, else the hop
        self.on_lock_click = on_lock_click             # on_lock_click(index): the 🔒 of a hop pinned by the user
        # on_hop_remove(index): "✕" in the corner of a hop box (13.11.2026: the sole bridge1 too - the chain becomes
        # its exit alone); shown while the chain has 2+ hops, None - no "✕" (the mini editors, service chains)
        self.on_hop_remove = on_hop_remove
        self.widgets: dict[str, Any] = {}
        self.tips: dict[str, Any] = {}
        self.editor: Optional[tk.Entry] = None
        self._cells: list = []
        self._parts: list = []                         # per hop: the widgets of its box (see _hop_cell)
        self._cols = 0
        self._relayout_job = None                      # one deferred re-layout at a time (see _schedule_relayout)
        self._checks: dict[int, tuple] = {}            # index -> (manual check state, auto ok when it was shown)
        f = self.fonts = self._fonts(compact)
        pad = self.pads = {"x": self.px(6 if compact else 10), "y": self.px(2 if compact else 4)}

        self.head = tk.Frame(self, bg=self.bg)
        if not bare:
            self.head.pack(fill=tk.X, padx=pad["x"], pady=(pad["y"], 0))
        self.head_extra = tk.Frame(self.head, bg=self.bg)     # the mod's own buttons go here
        self.head_extra.pack(side=tk.RIGHT)
        self.lbl_globe = self._globe(self.head, -1, self.bg, f["globe_big"])
        self.lbl_globe.pack(side=tk.LEFT)
        self.lbl_name = tk.Label(self.head, text="", bg=self.bg, fg=self.C["text"], font=f["name"], cursor="xterm")
        self.lbl_name.pack(side=tk.LEFT, padx=(self.px(4), 0))
        self.lbl_name.bind("<Double-Button-1>", lambda e: self.start_rename())
        self.lbl_edit = tk.Label(self.head, text=EDIT, bg=self.bg, fg=self.C["muted"], font=f["small"],
                                 cursor="hand2")
        self.lbl_edit.pack(side=tk.LEFT, padx=(self.px(3), 0))
        self.lbl_edit.bind("<Button-1>", lambda e: self.start_rename())
        # a copy (chains_model.clone_chain): "⧉ копия <the original>" after the name, shown only for a copy
        # (compact: "⧉ копия", the original in the tooltip "Копия цепочки <name>")
        self.lbl_clone = tk.Label(self.head, text="", bg=self.bg, fg=self.C["muted"], font=f["small"])
        self.widgets.update(globe=self.lbl_globe, name=self.lbl_name, edit=self.lbl_edit, clone=self.lbl_clone)
        self._tip("name", self.lbl_name, lambda: self._name_tip("rename_tip" if self.on_rename else "id_tip"))
        self._tip("edit", self.lbl_edit, lambda: self._name_tip("rename_tip"))
        self._tip("clone", self.lbl_clone, lambda: self._name_tip("id_tip"))
        if on_globe_click:
            self._tip("globe", self.lbl_globe.widget, lambda: _t("globe_tip"))

        self.hops_row = tk.Frame(self, bg=self.bg)
        self.hops_row.pack(fill=tk.X, padx=0 if bare else pad["x"], pady=(0 if bare else self.px(4 if compact else 8), 0))
        self.hops_row.bind("<Configure>", self._on_width, add="+")
        probe = tk.Label(self.hops_row, text=" bridge1 ", font=f["badge"])
        self._badge_h = probe.winfo_reqheight()
        probe.destroy()
        self.plus_left = self._plus("left")
        self.link_left = tk.Label(self.hops_row, text=LINK, bg=self.bg, fg=self.C["muted"], font=f["arrow"])
        self.link_right = tk.Label(self.hops_row, text=LINK, bg=self.bg, fg=self.C["muted"], font=f["arrow"])
        self.plus_right = self._plus("right")

        self.total = tk.Frame(self, bg=self.bg)
        if not bare:
            self.total.pack(fill=tk.X, padx=pad["x"], pady=(self.px(4 if compact else 8), pad["y"]))
        self.lbl_total_head = tk.Label(self.total, text=_t("total"), bg=self.bg, fg=self.C["subtext"],
                                       font=f["text_bold"])
        self.lbl_total_head.pack(side=tk.LEFT)
        self.lbl_total_globe = self._globe(self.total, -1, self.bg, f["globe"])
        self.lbl_total_globe.pack(side=tk.LEFT, padx=(self.px(4), 0))
        if on_globe_click:
            self._tip("total_globe", self.lbl_total_globe.widget, lambda: _t("globe_tip"))
        self.lbl_total = tk.Label(self.total, text="", bg=self.bg, fg=self.C["text"], font=f["text"], anchor="w")
        self.lbl_total.pack(side=tk.LEFT, padx=(self.px(3), 0))
        self.lbl_error = tk.Label(self, text="", bg=self.bg, fg=self.C["red"], font=f["small"], anchor="w",
                                  justify=tk.LEFT, wraplength=self.px(560))
        self.widgets.update(total=self.lbl_total, total_globe=self.lbl_total_globe, error=self.lbl_error)
        self.update_view(view)

    # ── helpers ──
    def px(self, v):
        if isinstance(v, tuple):
            return tuple(self.px(x) for x in v)
        return int(round(v * self.scale))

    @staticmethod
    def _fonts(compact: bool) -> dict:
        s = -1 if compact else 0
        return {"name": ("Segoe UI", 10 + s, "bold"), "text": ("Segoe UI", 9 + s), "text_bold": ("Segoe UI", 9 + s, "bold"),
                "small": ("Segoe UI", 8 + s), "mini": ("Segoe UI", 7),
                "badge": ("Segoe UI", 7 + s + (1 if not compact else 0), "bold"),
                "hop": ("Segoe UI", 9 + s, "bold"), "globe": ("Segoe UI Emoji", 9 + s),
                "globe_big": ("Segoe UI Emoji", 11 + s), "arrow": ("Segoe UI", 10 + s), "plus": ("Segoe UI", 10 + s, "bold")}

    def _tip(self, key: str, widget, text) -> None:
        try:
            from tooltip import Tooltip
        except ImportError:
            return
        self.tips[key] = Tooltip(widget, text)

    def _name_tip(self, key: str) -> str:
        """"Служебный id: chain-7" (+ the rename hint), and for a copy "Копия цепочки <the original>"."""
        lines = _t(key, id=self.view.id).split("\n")
        if self.view.clone_of:
            lines.insert(1, _t("clone_tip", name=self.view.clone_of))
        return "\n".join(lines)

    def _globe_fg(self, ok: Optional[bool]) -> str:
        return self.C["green"] if ok is True else self.C["muted"]

    def _globe(self, parent, index: int, bg: str, font) -> GlobeCanvas:
        click = (lambda k=index: self.on_globe_click(k)) if self.on_globe_click else None
        g = GlobeCanvas(parent, bg=bg, fg=self.C["muted"], font=font, spin_color=self.C["blue"], on_click=click,
                        pad=self.px(2 if self.compact else 3))
        g.spinner.width = max(2, round(1.5 * self.scale))      # the wheel is seen around the globe, not on it
        return g

    def _auto_ok(self, index: int) -> Optional[bool]:
        if index < 0:
            return self.view.ok
        hops = self.view.hops
        return hops[index].ok if 0 <= index < len(hops) else None

    def _globes_of(self, index: int) -> list:
        if index < 0:
            return [self.lbl_globe, self.lbl_total_globe]
        g = self.widgets.get(f"hop_globe:{index}")
        return [g] if g is not None else []

    def _paint_globes(self, index: int) -> None:
        """The color of the globe(s) of `index`: the last automatic check, unless a manual check shows its own state
        (the wheel, red for globe_check.FAIL_MS, green until a newer automatic result for that globe comes)."""
        auto = self._auto_ok(index)
        idle = self._globe_fg(auto)
        state, at = self._checks.get(index, ("idle", None))
        if state == "ok" and auto != at:
            state = "idle"
        if state == "idle":
            self._checks.pop(index, None)
        for g in self._globes_of(index):
            if state == "idle":
                g.spinner.stop()
                if g.cget("fg") != idle:
                    g.config(fg=idle)
            else:
                g.show(state, self.C, idle)

    def show_check(self, index: int, state: str) -> None:
        """A manual check of `index` (-1 - the whole chain): "checking" / "ok" / "fail" / "idle" (globe_check.run_check
        show)."""
        if state not in STATES:
            return
        self._checks[index] = (state, self._auto_ok(index))
        try:
            self._paint_globes(index)
        except tk.TclError:
            pass

    def check_state(self, index: int) -> str:
        return self._checks.get(index, ("idle", None))[0]

    # ── view ──
    def update_view(self, view: ChainView) -> None:
        self.view = view                              # a rename in progress stays open (the label is hidden)
        _set(self.lbl_name, text=view.name or view.id)
        _set(self.lbl_edit, fg=self.C["muted"] if self.on_rename else self.bg)
        # compact (the mini editor, the chooser): "⧉ копия" only, the original's name in the tooltip
        _set(self.lbl_clone, text=(_t("clone_short") if self.compact else _t("clone", name=view.clone_of))
             if view.clone_of else "")
        if view.clone_of and not self.lbl_clone.winfo_manager():
            self.lbl_clone.pack(side=tk.LEFT, padx=(self.px(6), 0), after=self.lbl_edit)
        elif not view.clone_of and self.lbl_clone.winfo_manager():
            self.lbl_clone.pack_forget()
        if len(view.hops) == len(self._parts) and self._cells:
            for i, hop in enumerate(view.hops):
                self._fill_cell(i, hop)
            self._update_plus(self.plus_left, view.can_left)
            self._update_plus(self.plus_right, view.can_right)
        else:
            self._build_hops()
        self._checks = {k: v for k, v in self._checks.items() if k < len(view.hops)}
        for index in [-1] + list(range(len(view.hops))):
            self._paint_globes(index)
        color = self.C["green"] if view.ok else self.C["red"] if view.ok is False else self.C["subtext"]
        _set(self.lbl_total, text=" · ".join(total_parts(view)), fg=color)
        _set(self.lbl_error, text=view.error)
        if view.error and not self.bare:
            if not self.lbl_error.winfo_manager():
                self.lbl_error.pack(fill=tk.X, padx=self.pads["x"], pady=(0, self.pads["y"] + self.px(2)))
        else:
            self.lbl_error.pack_forget()

    def _plus(self, side: str) -> tk.Label:
        b = tk.Label(self.hops_row, text=PLUS, bg=self.bg, font=self.fonts["plus"])
        b.side = side
        b.allowed, b.reason, b.set_once = True, "", False
        tip = lambda: (_t("add_left" if b.side == "left" else "add_right")) if b.allowed else b.reason
        self._tip(f"plus_{side}", b, tip)
        self.widgets[f"plus_{side}"] = b
        return b

    def _update_plus(self, b: tk.Label, can: tuple) -> None:
        allowed = bool(can[0]) if can else True
        reason = str(can[1]) if can and len(can) > 1 else ""
        if b.set_once and (allowed, reason) == (b.allowed, b.reason):
            return
        b.set_once = True
        b.allowed, b.reason = allowed, reason
        b.configure(fg=self.C["green"] if allowed else self.C["hover"], cursor="hand2" if allowed else "arrow")
        cb = self.on_add_left if b.side == "left" else self.on_add_right
        for seq in ("<Button-1>", "<Enter>", "<Leave>"):
            b.unbind(seq)
        if allowed and cb:
            b.bind("<Button-1>", lambda e: cb())
            b.bind("<Enter>", lambda e: b.configure(fg=self.C["teal"]), add="+")
            b.bind("<Leave>", lambda e: b.configure(fg=self.C["green"]), add="+")

    def _build_hops(self) -> None:
        for cell in self._cells:
            cell.destroy()
        for k in [k for k in self.widgets if k.startswith(("hop", "badge"))]:
            del self.widgets[k]
        for k in [k for k in self.tips if k.startswith("hop")]:
            del self.tips[k]
        v = self.view
        self._cells, self._parts = [], []
        for i, hop in enumerate(v.hops):
            self._cells.append(self._hop_cell(i))
            self._fill_cell(i, hop)
        if not v.hops:
            empty = tk.Label(self.hops_row, text=_t("no_hops"), bg=self.bg, fg=self.C["muted"],
                             font=self.fonts["small"])
            self._cells.append(empty)
        self._update_plus(self.plus_left, v.can_left)
        self._update_plus(self.plus_right, v.can_right)
        self._cols = 0
        self._layout(self._columns(self.hops_row.winfo_width()))
        self._schedule_relayout()                      # the real widths of the new boxes are known after idle

    def _hop_cell(self, i: int) -> tk.Frame:
        """The widgets of one hop box (_fill_cell puts the texts in): made once per number of hops."""
        f, C_ = self.fonts, self.C
        cell = tk.Frame(self.hops_row, bg=self.bg)
        if i > 0:
            tk.Label(cell, text=ARROW, bg=self.bg, fg=C_["subtext"], font=f["arrow"]).pack(
                side=tk.LEFT, padx=self.px((4, 4) if self.compact else (6, 6)), pady=(self._badge_h, 0))
        col = tk.Frame(cell, bg=self.bg)
        col.pack(side=tk.LEFT)
        exit_hop = i == len(self.view.hops) - 1
        badge = tk.Label(col, text=" ", bg=C_["peach"] if exit_hop else C_["blue"], fg=C_["surface"], font=f["badge"])
        badge.pack(anchor="w", padx=(self.px(6), 0))
        # NO width= on the box (root cause of the collapsing exit box, live 08.11.2026): a Tk frame with a width /
        # height option re-requests exactly that size (width x 0) on EVERY configure - the hover border colour
        # (<Enter> / <Leave>) and _fill_cell configure it - and stays squeezed to its border until its content
        # happens to be re-packed. The minimum width is a separate 0-high strut that is never configured.
        box = tk.Frame(col, bg=C_["surface"], highlightthickness=1, highlightbackground=C_["hover"],
                       cursor="hand2")
        box.pack(anchor="w", fill=tk.X)
        box.border = C_["hover"]
        strut = tk.Frame(box, bg=C_["surface"], width=self.px(150 if self.compact else 190), height=0)
        strut.pack(anchor="w")
        inner_x = self.px(5 if self.compact else 8)
        line1 = tk.Frame(box, bg=C_["surface"])
        line1.pack(fill=tk.X, padx=inner_x, pady=(self.px(2 if self.compact else 4), 0))
        globe = self._globe(line1, i, C_["surface"], f["globe"])
        globe.pack(side=tk.LEFT)
        title = tk.Label(line1, text=" ", bg=C_["surface"], fg=C_["text"], font=f["hop"], anchor="w")
        title.pack(side=tk.LEFT, padx=(self.px(3), 0))
        lock = tk.Label(line1, text="🔒", bg=C_["surface"], fg=C_["yellow"], font=f["small"])
        lock.kind = ""
        lock.bind("<Button-1>", lambda e, k=i, w=lock: self._lock_clicked(k, w.kind))
        self._tip(f"hop_lock:{i}", lock, lambda k=i: self._lock_tip(k))
        if self.on_hop_remove and len(self.view.hops) > 1:   # the number of hops changes - the boxes are rebuilt
            rm = tk.Label(line1, text="✕", bg=C_["surface"], fg=C_["muted"], font=f["small"], cursor="hand2")
            rm.pack(side=tk.RIGHT, padx=(self.px(6), 0))
            rm.bind("<Button-1>", lambda e, k=i: self.on_hop_remove and self.on_hop_remove(k))
            rm.bind("<Enter>", lambda e, w=rm: w.configure(fg=C_["red"]), add="+")
            rm.bind("<Leave>", lambda e, w=rm: w.configure(fg=C_["muted"]), add="+")
            self._tip(f"hop_remove:{i}", rm, lambda: _t("remove_tip"))
            self.widgets[f"hop_remove:{i}"] = rm
        proto = tk.Label(box, text=" ", bg=C_["surface"], fg=C_["purple"], font=f["small"], anchor="w")
        proto.pack(fill=tk.X, padx=inner_x)
        wrap = self.px(170 if self.compact else 210)
        nested = tk.Label(box, text="", bg=C_["surface"], fg=C_["blue"], font=f["mini"], anchor="w",
                          justify=tk.LEFT, cursor="hand2", wraplength=wrap)
        nested.cid = ""
        nested.bind("<Button-1>", lambda e, w=nested: self._nested_clicked(w.cid))
        nested.bind("<Enter>", lambda e, w=nested: w.configure(fg=C_["teal"]), add="+")
        nested.bind("<Leave>", lambda e, w=nested: w.configure(fg=C_["blue"]), add="+")
        err = tk.Label(box, text="", bg=C_["surface"], fg=C_["red"], font=f["small"], anchor="w",
                       justify=tk.LEFT, wraplength=wrap)
        for w in (box, line1, title, proto, badge, err):
            w.bind("<Button-1>", lambda e, k=i: self.on_hop_click and self.on_hop_click(k))
            w.bind("<Button-3>", lambda e, k=i: self.on_hop_menu and self.on_hop_menu(k, e))
        for w in (box, line1, title, proto, badge, err, globe.widget, nested):
            w.bind("<Enter>", lambda e, b=box: b.configure(highlightbackground=C_["blue"]), add="+")
            w.bind("<Leave>", lambda e, b=box: b.configure(highlightbackground=b.border), add="+")
        self._tip(f"hop:{i}", title, lambda k=i: self._hop_tip(k))
        if self.on_globe_click:
            self._tip(f"hop_globe:{i}", globe.widget, lambda: _t("globe_tip"))
        self._parts.append({"box": box, "badge": badge, "globe": globe, "title": title, "proto": proto,
                            "nested": nested, "error": err, "inner": inner_x, "lock": lock})
        self.widgets.update({f"hop:{i}": box, f"badge:{i}": badge, f"hop_globe:{i}": globe,
                             f"hop_title:{i}": title, f"hop_proto:{i}": proto})
        return cell

    def _hop_tip(self, i: int) -> str:
        hops = self.view.hops
        hv = hops[i] if 0 <= i < len(hops) else None
        lines = [_t("hop_id_tip", id=hv.hop_id)] if hv is not None and hv.hop_id else []
        if hv is not None and hv.cands:                # the Watcher measures: name, ok / no, ms; ▶ the current one
            lines.append(_t("cands_tip"))
            for c in hv.cands:
                ok = _t("cand_ok") if c.get("ok") is True else _t("cand_fail") if c.get("ok") is False \
                    else _t("cand_unknown")
                parts = [str(c.get("name") or c.get("sid") or ""), ok]
                if c.get("ms") is not None:
                    parts.append(_t("ms", ms=c["ms"]))
                lines.append(("▶ " if c.get("sid") == hv.ref else "◦ ") + " · ".join(parts))
        return "\n".join(lines + [_t("hop_tip")])

    def _lock_tip(self, i: int) -> str:
        hops = self.view.hops
        hv = hops[i] if 0 <= i < len(hops) else None
        if hv is None or not hv.lock:
            return ""
        return _t("lock_user") if hv.lock == "user" else _t("lock_fixed", why=hv.lock_why)

    def _lock_clicked(self, i: int, kind: str) -> None:
        if kind == "user" and self.on_lock_click:
            self.on_lock_click(i)

    def _nested_clicked(self, cid: str) -> None:
        if self.on_nested_click and cid:
            self.on_nested_click(cid)

    def _fill_cell(self, i: int, hop: HopView) -> None:
        p, C_ = self._parts[i], self.C
        inner_y = self.px(2 if self.compact else 4)
        border = C_["red"] if hop.error else (C_["green"] if hop.ok else C_["hover"])
        _set(p["badge"], text=f" {hop.role} ")
        p["box"].border = border
        _set(p["box"], highlightbackground=border)
        _set(p["title"], text=hop.title or " ")
        lk = p["lock"]
        lk.kind = hop.lock
        if hop.lock:
            _set(lk, fg=C_["yellow"] if hop.lock == "user" else C_["muted"],
                 cursor="hand2" if hop.lock == "user" and self.on_lock_click else "arrow")
            _pack(lk, side=tk.LEFT, padx=(self.px(4), 0))
            self.widgets[f"hop_lock:{i}"] = lk
        else:
            lk.pack_forget()
            self.widgets.pop(f"hop_lock:{i}", None)
        note = compact_note(hop) if self.compact else hop.note
        _set(p["proto"], text=" · ".join(x for x in (hop.proto, note) if x) or " ")
        last_line = not hop.error and not hop.nested
        _pack(p["proto"], fill=tk.X, padx=p["inner"], pady=(0, inner_y if last_line else 0))
        after = p["proto"]
        if hop.nested:
            cid, name, text = (tuple(hop.nested) + ("", "", ""))[:3]
            p["nested"].cid = cid
            _set(p["nested"], text=f"⛓ {name}: {text}" if text else f"⛓ {name}")
            _pack(p["nested"], fill=tk.X, padx=p["inner"], pady=(0, 0 if hop.error else inner_y), after=after)
            after = p["nested"]
            self.widgets[f"hop_nested:{i}"] = p["nested"]
            if f"hop_nested:{i}" not in self.tips:
                self._tip(f"hop_nested:{i}", p["nested"], lambda: _t("nested_tip"))
        else:
            p["nested"].pack_forget()
            self.widgets.pop(f"hop_nested:{i}", None)
        if hop.error:
            _set(p["error"], text=hop.error)
            _pack(p["error"], fill=tk.X, padx=p["inner"], pady=(0, inner_y), after=after)
            self.widgets[f"hop_error:{i}"] = p["error"]
        else:
            p["error"].pack_forget()
            self.widgets.pop(f"hop_error:{i}", None)

    # ── wrapping of the boxes ──
    def _columns(self, width: int) -> int:
        """How many boxes fit on one line: the most columns whose widest boxes plus the pluses fit in `width`.
        NO update_idletasks here (fix 08.11.2026): it ran inside the <Configure> binding, i.e. inside Tk's own
        geometry pass; the re-entered pack / grid pass could be aborted and never redone, and the exit box stayed
        collapsed to its border (live: an empty "выход" box, the badge sunk). The widths of the moment are used and
        the layout is redone after idle (_schedule_relayout). (The collapsed exit box itself was the box width=
        option, see _hop_cell.)"""
        n = max(1, len(self._cells))
        if width <= 1:
            return n
        side = 0 if self.bare else sum(w.winfo_reqwidth() for w in (self.plus_left, self.link_left, self.link_right,
                                                                       self.plus_right))
        widths = [c.winfo_reqwidth() for c in self._cells]
        for k in range(n, 0, -1):
            cols = [max(widths[j::k], default=0) for j in range(k)]
            if side + sum(cols) <= width:
                return k
        return 1

    def _layout(self, cols: int) -> None:
        if cols == self._cols:
            return
        self._cols = cols
        for w in self.hops_row.winfo_children():
            w.grid_forget()
        rows = (len(self._cells) + cols - 1) // cols
        pad = (self._badge_h, self.px(4))             # centred on the boxes, under the role badges
        if not self.bare:
            self.plus_left.grid(row=0, column=0, sticky="w", pady=pad)
            self.link_left.grid(row=0, column=1, sticky="w", pady=pad)
        for k, cell in enumerate(self._cells):
            cell.grid(row=k // cols, column=2 + k % cols, sticky="nw", pady=(0, self.px(2 if self.bare else 4)))
        if self.bare:
            return
        last = (len(self._cells) - 1) % cols if self._cells else 0
        self.link_right.grid(row=rows - 1, column=3 + last, sticky="w", pady=pad)
        self.plus_right.grid(row=rows - 1, column=4 + last, sticky="w", pady=pad)

    def _on_width(self, e) -> None:
        """<Configure> of the row: nothing is laid out here (we are inside Tk's geometry pass) - only scheduled."""
        self._schedule_relayout()

    def _schedule_relayout(self) -> None:
        if self._relayout_job is None:
            try:
                self._relayout_job = self.after_idle(self._relayout)
            except tk.TclError:
                self._relayout_job = None

    def destroy(self) -> None:
        """A pending re-layout is cancelled (no "invalid command name ..._relayout" after the window is gone)."""
        job, self._relayout_job = self._relayout_job, None
        if job is not None:
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass
        super().destroy()

    def _relayout(self) -> None:
        self._relayout_job = None
        try:
            if not self.winfo_exists():
                return
            self._layout(self._columns(self.hops_row.winfo_width()))
        except tk.TclError:
            return

    def collapsed(self) -> list:
        """Indexes of the hop boxes that are shown but squeezed to their border (their content not laid out)."""
        out = []
        for i, p in enumerate(self._parts):
            box = p["box"]
            try:
                if box.winfo_ismapped() and min(box.winfo_height(), box.winfo_reqheight()) <= 4:
                    out.append(i)
            except tk.TclError:
                pass
        return out

    # ── rename in place ──
    def start_rename(self) -> Optional[tk.Entry]:
        if self.on_rename is None or self.editor is not None:
            return self.editor
        value = self.view.name
        e = tk.Entry(self.head, bg=self.C["control"], fg=self.C["text"], insertbackground=self.C["text"],
                     relief=tk.FLAT, font=self.fonts["name"], width=max(12, len(value) + 2))
        e.insert(0, value)
        e.select_range(0, tk.END)
        e.pack(side=tk.LEFT, padx=(self.px(4), 0), after=self.lbl_globe.widget)
        self.lbl_name.pack_forget()
        self.lbl_edit.pack_forget()
        e.bind("<Return>", lambda ev: self._end_rename(True))
        e.bind("<KP_Enter>", lambda ev: self._end_rename(True))
        e.bind("<Escape>", lambda ev: self._end_rename(False))
        e.bind("<FocusOut>", lambda ev: self._end_rename(False))
        try:
            e.focus_set()
        except tk.TclError:
            pass
        self.editor = e
        self.widgets["editor"] = e
        return e

    def _end_rename(self, save: bool) -> None:
        e = self.editor
        if e is None:
            return
        self.editor = None
        self.widgets.pop("editor", None)
        text = " ".join(e.get().split())
        try:
            e.destroy()
        except tk.TclError:
            pass
        self.lbl_name.pack(side=tk.LEFT, padx=(self.px(4), 0), after=self.lbl_globe.widget)
        self.lbl_edit.pack(side=tk.LEFT, padx=(self.px(3), 0), after=self.lbl_name)
        if save and text and text != self.view.name and self.on_rename:
            self.on_rename(text)


def _set(widget, **kw) -> None:
    """configure only what changed (an unchanged label is not redrawn)."""
    if any(str(widget.cget(k)) != str(v) for k, v in kw.items()):
        widget.configure(**kw)


def _pack(widget, **kw) -> None:
    """pack (again) only when it is not packed so already (`after` - where a widget not packed now goes)."""
    after = kw.pop("after", None)
    if widget.winfo_manager() == "pack":
        info = widget.pack_info()
        if all(_norm(widget, info.get(k)) == _norm(widget, v) for k, v in kw.items()):
            return
        widget.pack_configure(**kw)
        return
    if after is not None and after.winfo_manager() == "pack":
        kw["after"] = after
    widget.pack(**kw)


def _norm(widget, value) -> str:
    """A pack option as one text: (0, 4) / "0 4" -> "0 4", (4, 4) -> "4"."""
    try:
        parts = [str(x) for x in widget.tk.splitlist(value)] if not isinstance(value, (tuple, list)) else             [str(x) for x in value]
    except Exception:
        parts = [str(value)]
    if len(parts) == 2 and parts[0] == parts[1]:
        parts = parts[:1]
    return " ".join(parts)
