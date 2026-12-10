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

from dataclasses import dataclass, field
from typing import Any, Optional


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
