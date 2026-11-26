"""host_web: the Overview tab of the main window web UI (docs/main/api_overview.md, req_overview.md).

Ops `overview.*`, `groups.*`, `workspaces.*`, `watcher.*` - all on the Tk thread, over the live app (VlessApp) and
the same modules the Tk Overview uses (proxy_groups, overview_filter, ordering, workspaces, proxy_watcher,
auto_rotation, mod cards / node tags). The rows of the Overview are built HERE with the Tk model builders
(_card_model, _header_model, _apps_section_rows, _topology_row, _node_card_part) - one logic with Tk - and turned
into JSON. The web view (mode, filter, running first, open tabs) is its own settings key VIEW_KEY; "sort_default"
is shared with Tk (ordering.SORT_DEFAULT_KEY). Never returns proxy links, keys or passwords.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Optional

import auto_rotation
import ordering
import overview_filter
import proxy_groups
import proxy_watcher
import settings_manager
import workspaces
from host_web import WebError, op
from host_web.nodes import find

VIEW_KEY = "webui_main.overview"
LIST, GROUPS = proxy_groups.VIEW_LIST, proxy_groups.VIEW_GROUPS
TELEGRAM_CATEGORY_ID = getattr(proxy_groups, "TELEGRAM_CATEGORY_ID", "sys:telegram")
UNSORTED = "__unsorted__"


# ── helpers ──
def _g(app) -> dict:
    """The globals of the module that defines the app's Overview methods (gui as __main__ or imported)."""
    return type(app)._card_model.__globals__


def _t(app, key: str, **kw) -> str:
    try:
        return _g(app)["t"](key, **kw)
    except Exception:
        return key


def _sid(inst) -> str:
    return str(inst.cfg.get("sid", "") or "")


def _port(inst) -> int:
    try:
        return int(inst.get_listen()[1])
    except (ValueError, TypeError):
        return 0


def _insts(app, sids) -> list:
    if not isinstance(sids, list) or not sids:
        raise WebError("не выбраны прокси", "bad_args")
    return [find(app, str(s)) for s in sids]


def _log(app, msg: str) -> None:
    try:
        app._log(msg)
    except Exception:
        pass


def _call(app, name: str, *a, **kw):
    fn = getattr(app, name, None)
    if callable(fn):
        try:
            return fn(*a, **kw)
        except Exception:
            return None
    return None


_COLOR_ORDER = ("green", "yellow", "red", "blue", "teal", "peach", "purple", "muted", "subtext", "text")


def _cname(app, value: Optional[str]) -> Optional[str]:
    """Tk palette hex -> its semantic name (green / yellow / red / blue / teal / peach / purple / muted / text)."""
    if value is None:
        return None
    pal = _g(app).get("C", {})
    v = str(value).lower()
    for name in _COLOR_ORDER:
        if str(pal.get(name, "")).lower() == v:
            return name
    return str(value)


def _groups_info():
    groups = proxy_groups.load_groups()
    return groups, {g["id"] for g in groups}, {g["id"]: g["name"] for g in groups}


# ── the web's own view (settings.json VIEW_KEY) ──
def _tabs_valid(raw, known: set) -> list:
    out: list = []
    for gid in raw if isinstance(raw, list) else []:
        gid = str(gid)
        if (gid in known or gid in proxy_groups.SYSTEM_IDS) and gid not in out:
            out.append(gid)
    return out


def view_load() -> dict:
    raw = settings_manager.get_setting(VIEW_KEY, None)
    raw = raw if isinstance(raw, dict) else {}
    _groups, known, _names = _groups_info()
    tabs = _tabs_valid(raw.get("tabs"), known)
    mode = raw.get("mode") if isinstance(raw.get("mode"), str) else LIST
    gid = proxy_groups.group_id_of_view(mode)
    if gid:
        if gid not in tabs:
            mode = GROUPS
    elif mode not in (LIST, GROUPS):
        mode = LIST
    ref, by_type = overview_filter.parse(raw.get("filter"))
    return {"mode": mode, "filter": {"ref": ref, "by_type": by_type},
            "running_first": bool(raw.get("running_first", True)), "tabs": tabs,
            "sort_default": ordering.is_default(settings_manager.get_setting)}


def view_save(v: dict) -> None:
    settings_manager.set_setting(VIEW_KEY, {
        "mode": v["mode"], "filter": overview_filter.dump(v["filter"]["ref"], v["filter"]["by_type"]),
        "running_first": bool(v["running_first"]), "tabs": list(v["tabs"])})


# ── rows: one pipeline with the Tk _render_overview, but for the web's view ──
def _dot(inst) -> str:
    if inst.is_transitioning:
        return "starting"
    if inst.running and inst.healthy:
        return "up"
    if inst.running:
        return "unhealthy"
    return "down"


def _ip_today(app, inst) -> bool:
    fn = getattr(app, "_ip_updated_today", None)
    if callable(fn):
        try:
            return bool(fn(inst))
        except Exception:
            return False
    return False


def _badge_meta(app, inst, group_badge) -> list:
    """Kinds (and click targets) of the badges _card_model draws, in its order."""
    G = _g(app)
    out: list = []
    if inst.cfg.get("killswitch", False):
        out.append({"kind": "ks"})
    try:
        tags = app._node_tags_for(inst)
    except Exception:
        tags = {"badges": []}
    out.extend({"kind": f"mod-{i}"} for i, _b in enumerate(tags.get("badges") or []))
    if inst.is_work_proxy():
        out.append({"kind": "work"})
    if inst.is_telegram_proxy():
        out.append({"kind": "tg"})
    if auto_rotation.is_enabled() and auto_rotation.is_member(inst):
        out.append({"kind": "ar"})
    if inst.rides_chain() or inst.has_onbridge_chain():
        if inst.has_onbridge_chain():
            out.append({"kind": "chain", "click": {"kind": "onbridge", "sid": _sid(inst)}})
        else:
            cb = inst.chain_bridge() or {}
            out.append({"kind": "chain", "click": {"kind": "chain", "chain": str(cb.get("chain", ""))}})
    elif inst.is_bridge_node():
        out.append({"kind": "bridge"})
    elif inst.is_on_bridge():
        out.append({"kind": "onbridge"})
    if inst.is_reserved():
        res = (inst.chain_reserve() or {}) if hasattr(inst, "chain_reserve") else {}
        out.append({"kind": "reserve", "click": {"kind": "chain", "chain": str(res.get("chain", ""))}})
    if group_badge:
        out.append({"kind": "group"})
    del G
    return out


def _card_row(app, inst, idx: int, group_badge, section: str) -> dict:
    G = _g(app)
    m = app._card_model(inst, idx, group_badge)
    meta = _badge_meta(app, inst, group_badge)
    badges = []
    for i, (text, color) in enumerate(m.badges):
        b = {"text": str(text).strip(), "color": _cname(app, color), "kind": "x"}
        if i < len(meta):
            b.update(meta[i])
        badges.append(b)
    shows = bool(G.get("shows_bridge", lambda _i: False)(inst))
    bridge_click = None
    if shows:
        if inst.has_onbridge_chain():
            bridge_click = {"kind": "onbridge", "sid": _sid(inst)}
        elif inst.rides_chain():
            bridge_click = {"kind": "chain", "chain": str((inst.chain_bridge() or {}).get("chain", ""))}
        else:
            bridge_click = {"kind": "setup", "sid": _sid(inst)}
    gstate = app._globe_state(inst) if hasattr(app, "_globe_state") else "idle"
    view = inst.ip_view()
    toggle = m.buttons[0] if m.buttons else None
    from host_web import proxies as hp
    proto = hp.proto_of(inst.cfg.get("url"))
    is_awg = proto == "amneziawg"
    return {
        "kind": "card", "sid": _sid(inst), "section": section, "port": _port(inst),
        "dot": _dot(inst), "order": inst.get_order(), "order_text": m.order_text, "name": m.name,
        "ports": m.ports, "geo": m.geo, "geo_color": _cname(app, m.geo_fg), "ip": view.get("ip") or "",
        "ip_today": _ip_today(app, inst),
        "globe": "red" if gstate == "fail" else ("green" if view.get("confirmed") else "gray"),
        "globe_state": gstate,
        "bridge": _cname(app, m.bridge) if m.bridge else None, "bridge_text": m.bridge_text,
        "bridge_click": bridge_click,
        "badges": badges,
        "toggle": {"label": toggle.label if toggle else "",
                   "state": "busy" if inst.is_transitioning else ("stop" if inst.running else "start")},
        "running": bool(inst.running), "healthy": bool(inst.healthy),
        "unhealthy": bool(inst.running and not inst.healthy),
        "upstream_reason": hp._upstream_reason_of(inst),
        "proto": proto,
        "awg_engine": str(inst.cfg.get("awg_engine") or "") if is_awg else "",
        "awg_active_engine": str(getattr(inst, "awg_active_engine", "") or "") if is_awg else "",
        "awg_probe": hp._awg_probe_of(inst, proto),
        "transitioning": bool(inst.is_transitioning),
        "tun_bypass": inst.cfg.get("tun_bypass") is True,
        "reserved": inst.reserve_reason() if inst.is_reserved() else "",
        "system_proxy": bool(inst.is_system_proxy()),
    }


def _header_row(app, hm, members: list, system: bool, section: str) -> dict:
    key = hm.key if hm.key is not None else UNSORTED
    menu = None
    if isinstance(key, str) and (key == proxy_groups.APPS_CATEGORY_ID or key.startswith("apps:")):
        menu = "apps"
    elif hm.on_rename is not None:
        menu = "group"
    return {
        "kind": "header", "key": str(key), "section": section, "icon": hm.icon, "name": hm.name,
        "count_text": hm.count_text, "count": len(members), "renamable": hm.on_rename is not None,
        "system": bool(system), "fixed_order": bool(hm.fixed_order), "menu": menu,
        "members": [_sid(i) for i in members], "actions": bool(hm.actions),
        "system_running": [i.get_display_name() for i in members
                           if (i.running or getattr(i, "process", None)) and not i.is_transitioning
                           and i.is_system_proxy()],
    }


def _hint(text: str, italic: bool = True, big: bool = False) -> dict:
    return {"kind": "hint", "text": text, "italic": italic, "big": big}


def _topology(app, reveal: bool) -> dict:
    tm = app._topology_row()
    stages = [{"title": a, "value": b, "color": _cname(app, c)} for a, b, c in tm.stages]
    host_ip = str(getattr(app, "_host_ip", "") or "")
    if host_ip and stages:
        stages[0]["value"] = host_ip if reveal else _g(app).get("HOST_IP_MASK", "***.***.***.***")
    return {"kind": "topology", "key": "__topology__", "stages": stages, "note": tm.note,
            "eye": bool(host_ip), "eye_open": bool(host_ip and reveal)}


def _mod_rows(app, first: bool, standalone: bool, key: Optional[str] = None) -> list:
    """The mods' sections (as Tk _mod_rows): header, stale / disabled hint, hint, cards with the live node part."""
    G = _g(app)
    rows: list = []
    try:
        sections = app._mod_sections(key)
    except Exception:
        sections = []
    for m, data, live, at in sections:
        try:
            sec = data["section"]
            mod_id = m.id
            try:
                name = m.title(G["get_current_language"]())
            except Exception:
                name = mod_id
            try:
                enabled = bool(G["mod_host"].is_enabled(m))
            except Exception:
                enabled = True
            skey = f"mod:{mod_id}"
            head = sec.get("button")
            rows.append({
                "kind": "mod_header", "key": str(sec["key"]), "section": skey, "mod": mod_id, "icon": sec["icon"],
                "name": sec["name"], "count_text": sec["count_text"], "live": bool(live), "enabled": enabled,
                "start": (not live and enabled),
                "button": _mod_button(head) if head else None,
                "bulk": [{"name": b.get("name", ""), "text": b.get("text", ""), "min_selected": b.get("min_selected", 1),
                          "enabled": bool(b.get("enabled", True))} for b in (sec.get("bulk_actions") or [])],
                "reorder": bool(sec.get("reorder_action")),
            })
            if not live:
                when = time.strftime("%H:%M", time.localtime(at)) if at else "--:--"
                rows.append(_hint(_t(app, "mod_stale_hint", name=name, time=when) if enabled
                                  else _t(app, "mod_disabled", name=name)))
            if sec.get("hint") and (standalone or sec["cards"] or sec.get("hint_always")):
                rows.append(_hint(sec["hint"]))
            for card in sec["cards"]:
                rows.append(_mod_card_row(app, mod_id, card, skey))
        except Exception as err:                     # a bad push must never break the Overview
            _log(app, f"⚠️ [Mods] web: section not drawn ({err})")
    if standalone and not rows:
        rows.append(_hint(_t(app, "mods_none")))
    del first
    return rows


def _mod_button(b: dict) -> dict:
    return {"name": b.get("name", ""), "text": b.get("text", ""), "short": b.get("short") or "",
            "accent": b.get("style") == "accent", "enabled": bool(b.get("enabled", True) and b.get("action"))}


def _mod_card_row(app, mod_id: str, card: dict, section: str) -> dict:
    part = app._node_card_part(card["node_port"], card["node_label"], card.get("no_node_text"))
    node = app._node_by_port(card["node_port"]) if card.get("node_port") is not None else None
    dot_c = _cname(app, part["dot"])
    dot = {"green": "up", "yellow": "unhealthy", "red": "down"}.get(dot_c or "", "down")
    if node is not None and node.is_transitioning:
        dot = "starting"
    view = node.ip_view() if node is not None else {}
    gstate = app._globe_state(node) if node is not None and hasattr(app, "_globe_state") else "idle"
    return {
        "kind": "mod_card", "mod": mod_id, "key": str(card["key"]), "section": section, "dot": dot,
        "order_text": card.get("order_text", ""), "order_action": bool(card.get("order_action")),
        "name": card.get("name", ""), "rename_action": bool(card.get("rename_action")),
        "ports": part["ports"], "geo": part["geo"], "geo_color": _cname(app, part["geo_fg"]),
        "ip": (view.get("ip") or "") if node is not None else "",
        "node_sid": _sid(node) if node is not None else "",
        "globe": None if part["globe"] is None else ("red" if gstate == "fail" else
                                                      ("green" if view.get("confirmed") else "gray")),
        "globe_state": gstate,
        "bridge": _cname(app, part["bridge"]) if part["bridge"] else None, "bridge_text": part["bridge_text"],
        "badges": [{"text": str(b["text"]).strip(), "color": b.get("color", "text"), "kind": f"mod-{i}",
                    "action": bool(b.get("action")),
                    "edit": ({"value": b["edit"].get("value", ""), "validate": b["edit"].get("validate") or ""}
                             if b.get("edit") else None)}
                   for i, b in enumerate(card.get("badges") or [])],
        "buttons": [_mod_button(b) for b in card.get("buttons") or []],
        "select": card.get("select"), "context": bool(card.get("context_action")),
    }


def _pool(app, v: dict):
    """(scope ws, ordered + filtered pool, base order without running-first, groups, member_ids, sets)."""
    groups, known, _names = _groups_info()
    member_ids = {inst: inst.get_group_ids(known) for inst in app.instances}
    ws = proxy_watcher.scope_ws()
    pool = workspaces.members(ws, app.instances) if ws is not None else list(app.instances)
    pool = app._overview_ordered(pool)
    ref, by_type = v["filter"]["ref"], v["filter"]["by_type"]
    sets = overview_filter.load_sets() if ref.startswith(overview_filter.SET) else []
    pool = overview_filter.apply(pool, ref, by_type, groups, sets, member_ids.get)
    base = list(pool)
    if v["running_first"]:
        pool = ordering.running_first(pool, lambda i: bool(getattr(i, "running", False)))
    return ws, pool, base, groups, member_ids, sets


def _tg_chains() -> list[dict]:
    """Chains marked ``telegram_proxy: True`` (never raises)."""
    try:
        import chains_model
        loader = getattr(chains_model, "load_cached", None) or chains_model.load
        return chains_model.telegram_proxy_chains(loader())
    except Exception:
        return []


def _chain_running(app, cid: str, port: int, st_map: dict) -> bool:
    st = st_map.get(cid) if isinstance(st_map, dict) else None
    if isinstance(st, dict) and "running" in st:
        return bool(st.get("running"))
    cached = getattr(app, "_tg_chain_up", None)
    if isinstance(cached, dict) and port in cached:
        return bool(cached[port])
    if port > 0:
        try:
            import socket
            with socket.create_connection(("127.0.0.1", port), timeout=0.03):
                return True
        except OSError:
            return False
    return False


def _tg_chain_cards(app, section: str) -> list[dict]:
    """Read-only CardRow entries for chains marked ``telegram_proxy: True`` (shown in sys:telegram)."""
    chains = _tg_chains()
    if not chains:
        return []
    try:
        import chains_model
        st_map = chains_model.load_state() or {}
    except Exception:
        st_map = {}
    cards: list[dict] = []
    for c in chains:
        try:
            cid = str(c.get("id") or "")
            if not cid:
                continue
            name = str(c.get("name") or cid)
            try:
                port = int(c.get("port") or 0)
            except (TypeError, ValueError):
                port = 0
            running = _chain_running(app, cid, port, st_map)
            dot = "up" if running else "down"
            cards.append({
                "kind": "card", "is_chain": True, "chain_id": cid, "sid": f"chain:{cid}",
                "section": section, "port": port, "dot": dot, "order": 999999, "order_text": "⛓",
                "name": name,
                "ports": (f"SOCKS :{port} · HTTP :{port + 10000}" if port else "Порт не назначен"),
                "geo": "", "geo_color": None, "ip": "", "ip_today": False,
                "globe": "gray", "globe_state": "idle",
                "bridge": None, "bridge_text": "", "bridge_click": None,
                "badges": [
                    {"text": "⛓ Цепочка", "color": "blue", "kind": "chain", "click": {"kind": "chain", "chain": cid}},
                    {"text": "✈ TelegramProxy", "color": "peach", "kind": "telegram"},
                ],
                "toggle": {"label": "Стоп" if running else "Старт", "state": "stop" if running else "start"},
                "running": running, "transitioning": False, "reserved": "", "system_proxy": False,
            })
        except Exception:
            continue
    return cards


def build_rows(app, v: dict, reveal: bool = False) -> tuple[list, list, dict]:
    """(rows, shown card instances in order, extra) for the web view `v`."""
    mode = v["mode"]
    ws, pool, base, groups, member_ids, _sets = _pool(app, v)
    names = {g["id"]: g["name"] for g in groups}
    index = {inst: i for i, inst in enumerate(app.instances)}
    tab_gid = proxy_groups.group_id_of_view(mode)
    tab_group = next((g for g in groups if g["id"] == tab_gid), None)
    system_tab = proxy_groups.system_category(tab_gid)
    if tab_gid and tab_group is None and system_tab is None:
        tab_gid, mode = None, GROUPS
    sp_on_top = bool(settings_manager.get_setting(_g(app).get("SP_PIN_TOP_KEY", "sp_pin_top"), True))
    rows: list = []
    shown: list = []

    def cards(members, section, badge_of=None):
        for inst in members:
            rows.append(_card_row(app, inst, index[inst], badge_of(inst) if badge_of else None, section))
            shown.append(inst)

    def header(group, members, first, system=False, section=None):
        hm = app._header_model(group, members, first=first, system=system)
        key = hm.key if hm.key is not None else UNSORTED
        rows.append(_header_row(app, hm, members, system, section or f"sec:{key}"))
        return f"sec:{key}"

    if tab_gid == proxy_groups.PROFILE_CATEGORY_ID or not tab_gid:
        rows.append(_topology(app, reveal))
    if tab_gid == proxy_groups.PROFILE_CATEGORY_ID:
        rows.extend(_mod_rows(app, first=True, standalone=True, key=tab_gid))
    elif tab_gid == proxy_groups.APPS_CATEGORY_ID:
        rows.extend(_apps_rows(app, pool, index, standalone=True, shown=shown))
        if not any(r["kind"] == "header" for r in rows):
            header(system_tab, [], True, system=True)
            rows.append(_hint(_t(app, "apps_empty_hint")))
    elif system_tab is not None:
        members = [inst for inst in pool if proxy_groups.in_system_category(tab_gid, inst)]
        sec = header(system_tab, members, True, system=True)
        chain_cards = _tg_chain_cards(app, sec) if tab_gid == TELEGRAM_CATEGORY_ID else []
        if chain_cards:
            hdr = rows[-1]
            total = len(members) + len(chain_cards)
            hdr["count"] = total
            hdr["count_text"] = f"({total})"
        if not members and not chain_cards:
            rows.append(_hint(_t(app, "system_category_empty_hint")))
        cards(members, sec)
        if chain_cards:
            rows.extend(chain_cards)
    elif tab_group is not None:
        members = [inst for inst in pool if tab_group["id"] in member_ids[inst]]
        sec = header(tab_group, members, True)
        if not members:
            rows.append(_hint(_t(app, "group_empty_hint")))
        cards(members, sec)
    elif mode == GROUPS:
        if sp_on_top:
            rows.extend(_mod_rows(app, first=True, standalone=False))
        if ws is not None:
            rows.append(_hint(_t(app, "ws_view_title", name=ws["name"], n=len(pool)), italic=False))
            if not pool:
                rows.append(_hint(_t(app, "ws_empty_hint")))
        elif not app.instances and not groups:
            rows.append(_hint(_t(app, "empty_overview"), italic=False, big=True))
        for group, members in proxy_groups.partition(pool, groups, lambda i: member_ids[i]):
            if ws is not None and not members:
                continue
            sec = header(group, members, False)
            if group is not None and not members:
                rows.append(_hint(_t(app, "group_empty_hint")))
            cards(members, sec)
        rows.extend(_apps_rows(app, pool, index, standalone=False, shown=shown))
    else:
        if sp_on_top:
            rows.extend(_mod_rows(app, first=True, standalone=False))
        if ws is not None:
            rows.append(_hint(_t(app, "ws_view_title", name=ws["name"], n=len(pool)), italic=False))
            if not pool:
                rows.append(_hint(_t(app, "ws_empty_hint")))
        elif not app.instances:
            rows.append(_hint(_t(app, "empty_overview"), italic=False, big=True))
        cards(pool, "sec:__list__", lambda i: ", ".join(names[g] for g in member_ids[i]) or None)
    return rows, shown, {"base": base, "mode": mode, "tab_gid": tab_gid}


def _apps_rows(app, pool, index, standalone: bool, shown: list) -> list:
    """The applications' subgroups (Tk _apps_section_rows models -> rows)."""
    G = _g(app)
    try:
        models = app._apps_section_rows(pool, index, first=False, standalone=standalone)
    except Exception:
        return []
    by_card = {id(inst): inst for inst in pool}
    rows: list = []
    section = None
    members_of: dict = {}
    # pair the CardModels with their instances: their key is the instance itself
    HeaderModel, CardModel = G.get("HeaderModel"), G.get("CardModel")
    cur: list = []
    pending = None
    for mdl in models:
        if HeaderModel is not None and isinstance(mdl, HeaderModel):
            if pending is not None:
                members_of[id(pending)] = cur
            pending, cur = mdl, []
        elif CardModel is not None and isinstance(mdl, CardModel):
            cur.append(mdl.key)
    if pending is not None:
        members_of[id(pending)] = cur
    for mdl in models:
        if HeaderModel is not None and isinstance(mdl, HeaderModel):
            members = members_of.get(id(mdl), [])
            row = _header_row(app, mdl, members, True, f"sec:{mdl.key}")
            rows.append(row)
            section = row["section"]
        elif CardModel is not None and isinstance(mdl, CardModel):
            inst = mdl.key if mdl.key in index else by_card.get(id(mdl.key))
            if inst is None:
                continue
            rows.append(_card_row(app, inst, index[inst], None, section or "sec:apps"))
            shown.append(inst)
    return rows


def visible_instances(app, v: dict) -> list:
    """As Tk _visible_instances, for the web's view: the scope narrowed to the open tab's members."""
    ws = proxy_watcher.scope_ws()
    pool = workspaces.members(ws, app.instances) if ws is not None else list(app.instances)
    gid = proxy_groups.group_id_of_view(v["mode"])
    if gid and proxy_groups.system_category(gid) is not None:
        return [i for i in pool if proxy_groups.in_system_category(gid, i)]
    if gid:
        return [i for i in pool if gid in i.get_group_ids({gid})]
    return pool


# ── watcher ──
def _targets(app) -> list:
    _groups, known, _ = _groups_info()
    cur = getattr(app, "watcher_targets", None)
    return list(cur) if isinstance(cur, list) else proxy_watcher.get_targets(known)


def _watcher_enabled(app) -> bool:
    cur = getattr(app, "watcher_enabled", None)
    return bool(cur) if cur is not None else proxy_watcher.is_enabled()


def watcher_state(app) -> dict:
    groups, _known, _ = _groups_info()
    targets = _targets(app)
    on_ar = auto_rotation.is_enabled()
    icons = getattr(app, "PILL_ICONS", {}) or {}
    ws = proxy_watcher.scope_ws()
    pool = workspaces.members(ws, app.instances) if ws is not None else list(app.instances)
    tg_cards = _tg_chain_cards(app, "")
    tg_nodes = [i for i in pool if i.is_telegram_proxy() and proxy_watcher.has_url(i.cfg)]
    tg_up = sum(1 for i in tg_nodes if i.running) + sum(1 for c in tg_cards if c.get("running"))
    tg_total = len(tg_nodes) + len(tg_cards)
    tg_state = "none" if not tg_total else ("ok" if tg_up == tg_total else ("partial" if tg_up else "down"))
    pills = []
    for p in proxy_watcher.pills(app.instances, targets, groups):
        icon = icons.get(p.key, "🗂" if p.key.startswith(proxy_watcher.WORKSPACE_PREFIX) else "📁")
        if p.key == proxy_watcher.FLAG_TELEGRAM:
            pills.append({"key": p.key, "label": p.label, "up": tg_up, "total": tg_total,
                          "state": tg_state, "icon": icon})
        else:
            pills.append({"key": p.key, "label": p.label, "up": p.up, "total": p.total,
                          "state": p.state, "icon": icon})
    counts = proxy_groups.member_counts(i.cfg for i in pool)
    vless, awg = auto_rotation.get_count("vless"), auto_rotation.get_count("awg")
    rows = [{"key": proxy_watcher.ALL,
             "label": _t(app, "watcher_all") if ws is None else _t(app, "watcher_all_ws", name=ws["name"]),
             "count": sum(1 for i in pool if proxy_watcher.has_url(i.cfg)),
             "checked": proxy_watcher.shown_checked(targets, proxy_watcher.ALL, on_ar)}]
    groups_rows = []
    for g in groups:
        if ws is not None and not counts.get(g["id"], 0):
            continue
        key = proxy_watcher.group_key(g["id"])
        groups_rows.append({"key": key, "id": g["id"], "label": g["name"], "count": counts.get(g["id"], 0),
                            "checked": proxy_watcher.shown_checked(targets, key, on_ar)})
    return {"enabled": _watcher_enabled(app), "targets": targets, "pills": pills,
            "auto_rotation": {"enabled": on_ar, "vless": vless, "awg": awg,
                              "desc": _t(app, "watcher_auto_rotation_desc", vless=vless, awg=awg)},
            "menu": {"all": rows[0], "groups": groups_rows, "always": _t(app, "watcher_always"),
                     "hint": _t(app, "watcher_menu_hint"), "inactive": _t(app, "watcher_rotation_inactive")}}


# ── state ──
def _tabs_out(v: dict) -> list:
    groups, _known, names = _groups_info()
    out = []
    for gid in v["tabs"]:
        cat = proxy_groups.system_category(gid)
        if cat is not None:
            out.append({"id": gid, "title": cat["name"], "icon": cat["icon"], "system": True})
        elif gid in names:
            out.append({"id": gid, "title": names[gid], "icon": "📁", "system": False})
    del groups
    return out


def state(app, args: dict) -> dict:
    v = view_load()
    reveal = bool(args.get("reveal_host_ip"))
    rows, _shown, extra = build_rows(app, v, reveal)
    if extra["mode"] != v["mode"]:
        v["mode"] = extra["mode"]
    groups, _known, _names = _groups_info()
    counts = proxy_groups.member_counts(i.cfg for i in app.instances)
    sets = overview_filter.load_sets()
    target = overview_filter.resolve(v["filter"]["ref"], groups, sets)
    ws = proxy_watcher.scope_ws()
    scope = workspaces.members(ws, app.instances) if ws is not None else list(app.instances)
    n_shown = sum(1 for r in rows if r["kind"] == "card")
    return {
        "view": {**v, "filter_target": ({"kind": target["kind"], "key": target["key"], "name": target["name"],
                                          "icon": target["icon"]} if target else None),
                 "filter_count": n_shown,
                 "sp_pin_top": bool(settings_manager.get_setting(_g(app).get("SP_PIN_TOP_KEY", "sp_pin_top"), True))},
        "tabs": _tabs_out(v),
        "groups": [{"id": g["id"], "name": g["name"], "count": counts.get(g["id"], 0)} for g in groups],
        "filter_options": overview_filter.options(app.instances, groups, sets),
        "rows": rows,
        "visible": [_sid(i) for i in visible_instances(app, v)],
        "watcher": watcher_state(app),
        "counts": {"total": len(scope), "running": sum(1 for i in scope if i.running)},
        "scope": {"id": ws["id"], "name": ws["name"]} if ws is not None else None,
        "workspaces": [{"id": w["id"], "name": w["name"]} for w in workspaces.load()],
        "classic_onbridge": _call(app, "_onbridge_classic_count") or 0,
        "rev": rev(app),
    }


def rev(app) -> str:
    """A cheap fingerprint of everything the Overview shows (the SSE poller compares it)."""
    parts: list = []
    for i in list(app.instances):
        geo = i.geo_info or {}
        parts.append((_sid(i), bool(i.running), bool(i.healthy), bool(i.is_transitioning), geo.get("ip", ""),
                      bool(getattr(i, "_ip_confirmed_at", 0)), json.dumps(i.cfg.get("groups"), default=str),
                      i.cfg.get("name", ""), str(i.cfg.get("order", "")), str(i.cfg.get("dnd_pos", "")),
                      bool(i.cfg.get("killswitch")), bool(i.cfg.get("tun_bypass")), bool(i.is_system_proxy()),
                      bool(i.is_work_proxy()),
                      bool(i.is_telegram_proxy()), bool(i.is_bridge_node()), bool(i.is_on_bridge()),
                      json.dumps(i.cfg.get("workspaces"), default=str), json.dumps(i.cfg.get("chain_bridge"), default=str),
                      json.dumps(i.cfg.get("chain_reserve"), default=str), getattr(i, "_bridge_port", None),
                      i.cfg.get("awg_engine", ""), getattr(i, "awg_active_engine", ""),
                      bool(getattr(i, "_awg_probe_done", False)), getattr(i, "_upstream_reason", ""),
                      json.dumps(getattr(i, "awg_probe", None), default=str)))
    parts.append(sorted((getattr(app, "_globe_checks", None) or {}).items()))
    parts.append((getattr(app, "_host_ip", ""), getattr(app, "_host_ip_at", 0)))
    try:
        st = settings_manager.SETTINGS_FILE.stat()
        parts.append((st.st_mtime_ns, st.st_size))
    except (OSError, AttributeError):
        pass
    try:
        for m in app._installed_mods():
            store = app._mod_cards_store()
            live = store.live(m.id)
            parts.append((m.id, live is not None, json.dumps(live if live is not None else
                                                             (store.cached(m.id) or [None])[0], default=str)))
    except Exception:
        pass
    try:
        parts.append(json.dumps(app._node_tags_store().__dict__, default=str)[:20000])
    except Exception:
        pass
    try:
        tg_chains = _tg_chains()
        if tg_chains:
            import chains_model
            try:
                st_map = chains_model.load_state() or {}
            except Exception:
                st_map = {}
            parts.append([(c.get("id"), c.get("name"), c.get("port"),
                           (st_map.get(c.get("id")) or {}).get("running"))
                          for c in tg_chains])
        else:
            parts.append(())
    except Exception:
        pass
    parts.append((auto_rotation.is_enabled(), _watcher_enabled(app), tuple(_targets(app))))
    return hashlib.sha1(json.dumps(parts, default=str, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


@op("overview.state")
def op_state(app, args: dict) -> dict:
    return state(app, args)


@op("overview.rev")
def op_rev(app, args: dict) -> dict:
    return {"rev": rev(app)}


# ── view ──
@op("overview.view")
def op_view(app, args: dict) -> dict:
    v = view_load()
    if "mode" in args:
        mode = str(args["mode"] or "")
        gid = proxy_groups.group_id_of_view(mode)
        if mode not in (LIST, GROUPS) and not (gid and gid in v["tabs"]):
            raise WebError("неизвестный вид", "bad_args")
        v["mode"] = mode
    if "filter_ref" in args:
        ref, _ = overview_filter.parse({"ref": args["filter_ref"]})
        v["filter"]["ref"] = ref
    if "by_type" in args:
        v["filter"]["by_type"] = bool(args["by_type"])
    if "running_first" in args:
        v["running_first"] = bool(args["running_first"])
    if "sort_default" in args:                     # shared with Tk and the profiles mod: Tk restyles ⇅ itself
        settings_manager.set_setting(ordering.SORT_DEFAULT_KEY, bool(args["sort_default"]))
        _call(app, "_style_sort_default_btn")
        _call(app, "refresh_overview")
    view_save(v)
    return {"view": view_load()}


@op("overview.tabs")
def op_tabs(app, args: dict) -> dict:
    """{open:[gid]} - open (and show the last one), {close: gid}, {order:[gid]}."""
    v = view_load()
    _groups, known, _ = _groups_info()
    if "open" in args:
        ids = [str(g) for g in args.get("open") or []]
        ids = [g for g in ids if g in known or g in proxy_groups.SYSTEM_IDS]
        if not ids:
            raise WebError("нет таких групп", "bad_args")
        v["tabs"] = _tabs_valid(v["tabs"] + ids, known)
        v["mode"] = proxy_groups.group_view_mode(ids[-1])
    if "close" in args:
        gid = str(args["close"])
        if v["mode"] == proxy_groups.group_view_mode(gid):
            v["mode"] = GROUPS
        v["tabs"] = [g for g in v["tabs"] if g != gid]
    if "order" in args:
        order = _tabs_valid([str(g) for g in args.get("order") or []], known)
        v["tabs"] = order + [g for g in v["tabs"] if g not in order]
    view_save(v)
    return {"view": view_load(), "tabs": _tabs_out(view_load())}


@op("overview.tab_picker")
def op_tab_picker(app, args: dict) -> dict:
    v = view_load()
    groups, _known, _ = _groups_info()
    counts = proxy_groups.member_counts(inst.cfg for inst in app.instances)
    system, types = [], []
    for cat in proxy_groups.SYSTEM_CATEGORIES:
        if cat["id"] == proxy_groups.PROFILE_CATEGORY_ID:
            count = _call(app, "_mod_section_count", cat["id"]) or 0
        else:
            count = sum(1 for inst in app.instances if proxy_groups.in_system_category(cat["id"], inst))
            if cat["id"] == TELEGRAM_CATEGORY_ID:
                count += len(_tg_chains())
        row = {"id": cat["id"], "title": cat["name"], "icon": cat["icon"], "count": count, "open": cat["id"] in v["tabs"]}
        (types if proxy_groups.is_type_category(cat["id"]) else system).append(row)
    return {"system": system, "types": types,
            "groups": [{"id": g["id"], "title": g["name"], "icon": "📁", "count": counts.get(g["id"], 0),
                        "open": g["id"] in v["tabs"]} for g in groups]}


# ── groups ──
def _name_error(err) -> WebError:
    if getattr(err, "code", "") == "taken":
        return WebError(f"Группа «{err.name}» уже существует.", "taken")
    return WebError("Название группы не может быть пустым.", "bad_args")


@op("groups.list")
def op_groups_list(app, args: dict) -> dict:
    groups, _known, _ = _groups_info()
    counts = proxy_groups.member_counts(inst.cfg for inst in app.instances)
    return {"groups": [{"id": g["id"], "name": g["name"], "count": counts.get(g["id"], 0)} for g in groups],
            "suggest": app.suggest_group_name() if hasattr(app, "suggest_group_name") else "Группа 1"}


@op("groups.create")
def op_groups_create(app, args: dict) -> dict:
    """{name, add_sids?} - create a group (and put these proxies in it)."""
    try:
        group = proxy_groups.create_group(str(args.get("name") or ""))
    except proxy_groups.GroupNameError as err:
        raise _name_error(err)
    _call(app, "on_groups_changed")
    added = 0
    sids = args.get("add_sids") or []
    if sids:
        for inst in _insts(app, sids):
            if proxy_groups.add_group_ref(inst.cfg, group["id"]):
                added += 1
        if added:
            app.save_all()
            _call(app, "on_groups_changed")
    return {"group": group, "added": added}


@op("groups.rename")
def op_groups_rename(app, args: dict) -> dict:
    gid = str(args.get("id") or "")
    if proxy_groups.get_group(gid) is None:
        raise WebError("нет такой группы", "not_found")
    try:
        group = proxy_groups.rename_group(gid, str(args.get("name") or ""))
    except proxy_groups.GroupNameError as err:
        raise _name_error(err)
    _call(app, "on_groups_changed")
    return {"group": group}


def _group_members(app, gid: str):
    _groups, known, _ = _groups_info()
    members = [inst for inst in app.instances if gid in inst.get_group_ids(known)]
    exclusive = [inst for inst in members if inst.get_group_ids(known) == [gid]]
    shared = [inst for inst in members if inst not in exclusive]
    return members, exclusive, shared


def _brief(inst) -> dict:
    return {"sid": _sid(inst), "name": inst.get_display_name(), "port": _port(inst)}


@op("groups.delete_preview")
def op_groups_delete_preview(app, args: dict) -> dict:
    gid = str(args.get("id") or "")
    group = proxy_groups.get_group(gid)
    if group is None:
        raise WebError("нет такой группы", "not_found")
    members, exclusive, shared = _group_members(app, gid)
    return {"group": group, "members": len(members), "exclusive": [_brief(i) for i in exclusive],
            "shared": [_brief(i) for i in shared]}


@op("groups.delete")
def op_groups_delete(app, args: dict) -> dict:
    """{id, mode: "only" | "with_proxies"} - as Tk delete_group_flow after its questions."""
    gid = str(args.get("id") or "")
    mode = str(args.get("mode") or "only")
    if proxy_groups.get_group(gid) is None:
        raise WebError("нет такой группы", "not_found")
    if mode not in ("only", "with_proxies"):
        raise WebError("mode: only | with_proxies", "bad_args")
    members, exclusive, shared = _group_members(app, gid)
    deleted: list = []
    if not members or mode == "only":
        for inst in members:
            proxy_groups.remove_group_ref(inst.cfg, gid)
        proxy_groups.delete_group(gid)
        workspaces.drop_group(gid)
        if members:
            app.save_all()
    else:
        for inst in shared:
            proxy_groups.remove_group_ref(inst.cfg, gid)
        proxy_groups.delete_group(gid)
        workspaces.drop_group(gid)
        deleted = [_sid(i) for i in exclusive]
        app._remove_instances(exclusive)
    _call(app, "on_groups_changed")
    return {"deleted_proxies": deleted, "left": [_sid(i) for i in shared] if mode == "with_proxies" else
            [_sid(i) for i in members]}


# ── nodes: bulk start / stop, settings, groups, bridge, On-Bridge, IP ──
@op("overview.start")
def op_start(app, args: dict) -> dict:
    """{sids} or {all: true}: start_proxies_throttled (reserved nodes left out, as Tk Start all / group ▶)."""
    insts = list(app.instances) if args.get("all") else _insts(app, args.get("sids"))
    reserved = [{"sid": _sid(i), "name": i.get_display_name(), "reason": i.reserve_reason()}
                for i in insts if not i.running and i.is_reserved()]
    queued = app.start_proxies_throttled(insts)
    if not args.get("all"):
        _log(app, f"▶ [Group] start: {queued} of {len(insts)} proxies queued")
    _call(app, "update_tray_icon")
    _call(app, "_update_header_stats")
    _call(app, "refresh_overview")
    return {"queued": queued, "reserved": reserved}


@op("overview.stop")
def op_stop(app, args: dict) -> dict:
    """{sids} or {all: true}: stop the running ones (the web asks first for SystemProxy / all)."""
    insts = list(app.instances) if args.get("all") else _insts(app, args.get("sids"))
    running = [i for i in insts if (i.running or getattr(i, "process", None)) and not i.is_transitioning]
    for inst in running:
        inst.stop_async()
    if running and not args.get("all"):
        _log(app, f"■ [Group] stop: {len(running)} of {len(insts)} proxies")
    _call(app, "update_tray_icon")
    _call(app, "_update_header_stats")
    _call(app, "refresh_overview")
    return {"stopped": len(running)}


def _after_flags(app) -> None:
    _call(app, "watcher_refresh")
    _call(app, "refresh_overview")
    if getattr(app, "watcher_enabled", False) and hasattr(app, "_watcher_tick"):
        try:
            app.after(0, app._watcher_tick)
        except Exception:
            pass


_FLAGS = {"system_proxy": "set_system_proxy", "telegram_proxy": "set_telegram_proxy",
          "work_proxy": "set_work_proxy", "bridge": "set_bridge_node"}


def parse_order(raw) -> float:
    try:
        val = float(str(raw).strip().replace(",", "."))
    except (TypeError, ValueError):
        raise WebError("Пожалуйста, введите корректное число (например: 0, 1, 1.5).", "bad_args")
    if val != val or val in (float("inf"), float("-inf")):
        raise WebError("Пожалуйста, введите корректное число (например: 0, 1, 1.5).", "bad_args")
    if val < 0:
        raise WebError("Номер порядка не может быть отрицательным (минимум 0).", "bad_args")
    return val


@op("overview.set")
def op_set(app, args: dict) -> dict:
    """{sids, set: {name?, order?, killswitch?, system_proxy?, telegram_proxy?, work_proxy?, bridge?,
    group?: {id, member}, add_group?, clear_groups?, workspace?: {id, member}}} -> {changed, refused, added, already}."""
    insts = _insts(app, args.get("sids"))
    s = args.get("set")
    if not isinstance(s, dict) or not s:
        raise WebError("нечего менять", "bad_args")
    changed: list = []
    refused: list = []
    added = already = 0
    flags = False
    if "order" in s:
        val = parse_order(s["order"])
        for inst in insts:
            inst.set_order(val)
            changed.append(_sid(inst))
    if "name" in s:
        for inst in insts:
            inst.set_name(str(s["name"] or "").strip()[:200])
            changed.append(_sid(inst))
    if "killswitch" in s:
        for inst in insts:
            inst.set_killswitch(bool(s["killswitch"]))
            changed.append(_sid(inst))
    if "tun_bypass" in s:                    # "Напрямую, мимо TUN" (instances.json "tun_bypass", 16.11.2026)
        for inst in insts:
            if s["tun_bypass"]:
                inst.cfg["tun_bypass"] = True
            else:
                inst.cfg.pop("tun_bypass", None)
            changed.append(_sid(inst))
        if insts:
            app.save_all()
            _call(app, "refresh_overview")
    for field, setter in _FLAGS.items():
        if field not in s:
            continue
        want = bool(s[field])
        for inst in insts:
            if field == "system_proxy" and not want:
                why = inst._route_lock_reason() if hasattr(inst, "_route_lock_reason") else ""
                if why:
                    refused.append({"sid": _sid(inst), "field": field, "reason": why})
                    continue
            getattr(inst, setter)(want)
            changed.append(_sid(inst))
            flags = True
    if "group" in s:
        g = s["group"] if isinstance(s["group"], dict) else {}
        gid = str(g.get("id") or "")
        if proxy_groups.get_group(gid) is None:
            raise WebError("нет такой группы", "not_found")
        for inst in insts:
            inst.set_group_membership(gid, bool(g.get("member", True)))
            changed.append(_sid(inst))
    if "add_group" in s:
        gid = str(s["add_group"] or "")
        group = proxy_groups.get_group(gid)
        if group is None:
            raise WebError("нет такой группы", "not_found")
        added = sum(1 for inst in insts if proxy_groups.add_group_ref(inst.cfg, gid))
        already = len(insts) - added
        if added:
            app.save_all()
            _call(app, "on_groups_changed")
        changed.extend(_sid(i) for i in insts)
    if s.get("clear_groups"):
        for inst in insts:
            inst.clear_groups()
            changed.append(_sid(inst))
    if "workspace" in s:
        w = s["workspace"] if isinstance(s["workspace"], dict) else {}
        ws_id = str(w.get("id") or "")
        if workspaces.get(ws_id) is None:
            raise WebError("нет такого WorkSpace", "not_found")
        n = app._ws_set_proxies(insts, ws_id, bool(w.get("member", True)))
        changed.extend(_sid(i) for i in insts) if n else None
    if flags:
        _after_flags(app)
    return {"changed": sorted(set(changed)), "refused": refused, "added": added, "already": already}


@op("overview.onbridge")
def op_onbridge(app, args: dict) -> dict:
    """{sids, on}: "⛓ On-Bridge через цепочку" (_onbridge_set_many) -> {changed, errors:[{sid, reason}]}."""
    insts = _insts(app, args.get("sids"))
    res = app._onbridge_set_many(insts, bool(args.get("on")))
    return {"changed": [_sid(i) for i in res.get("changed", [])],
            "errors": [{"sid": _sid(i), "name": i.get_display_name(), "reason": str(r)} for i, r in res.get("errors", [])]}


def _jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, ensure_ascii=False, default=str))


@op("overview.migrate")
def op_migrate(app, args: dict) -> dict:
    """{dry_run}: the move of the classic On-Bridge nodes to their service chains (plan / do it, with a backup)."""
    dry = bool(args.get("dry_run", True))
    res = app._onbridge_migrate(dry_run=dry)
    res = _jsonable(res or {})
    res.pop("ok", None)
    names = {_sid(i): i.get_display_name() for i in app.instances}
    return {**res, "names": names, "classic": _call(app, "_onbridge_classic_count") or 0}


@op("overview.check_ip")
def op_check_ip(app, args: dict) -> dict:
    insts = _insts(app, args.get("sids"))
    n = app._check_ip_many(insts, with_bridge=bool(args.get("bridge")))
    return {"checked": n, "skipped": len(insts) - n}


@op("overview.refresh_geo")
def op_refresh_geo(app, args: dict) -> dict:
    scope = app._scope_instances()
    app.refresh_all_geo()
    return {"count": len(scope)}


@op("overview.globe")
def op_globe(app, args: dict) -> dict:
    inst = find(app, str(args.get("sid") or ""))
    return {"started": bool(app._globe_check_node(inst))}


@op("overview.chrome")
def op_chrome(app, args: dict) -> dict:
    inst = find(app, str(args.get("sid") or ""))
    app.open_chrome_for(inst)
    return {"started": True}


@op("overview.reorder")
def op_reorder(app, args: dict) -> dict:
    """{keys: [sid...]} - the section's cards in the new order (as Tk on_card_reorder for proxies): sort by default
    goes off, the running-first view is saved in the user's order, every proxy gets a dnd_pos."""
    keys = [find(app, str(s)) for s in args.get("keys") or []]
    if not keys:
        raise WebError("пустой порядок", "bad_args")
    if ordering.is_default(settings_manager.get_setting):
        settings_manager.set_setting(ordering.SORT_DEFAULT_KEY, False)
        _call(app, "_style_sort_default_btn")
    v = view_load()
    _rows, shown, extra = build_rows(app, v)
    proxies = list(dict.fromkeys(shown))
    if v["running_first"]:
        base = extra["base"]
        run = {i: bool(i.running) for i in base}
        keys = ordering.drop_order(keys, base, lambda i: run.get(i, bool(i.running)))
        proxies = list(base)
    proxies += [i for i in app._overview_ordered(app.instances) if i not in proxies]
    for inst, pos in ordering.reorder(proxies, keys).items():
        inst.cfg["dnd_pos"] = pos
    app.save_all()
    _log(app, "📦 " + _t(app, "dnd_saved_log"))
    _call(app, "refresh_overview")
    return {"sort_default": False}


# ── card menus ──
@op("overview.menu")
def op_menu(app, args: dict) -> dict:
    """What the right-click menu of a card shows (checks, disabled items, submenus)."""
    G = _g(app)
    inst = find(app, str(args.get("sid") or ""))
    groups, known, _ = _groups_info()
    member_of = set(inst.get_group_ids(known))
    ob_on = inst.has_onbridge_chain()
    why = inst.onbridge_refusal() if not ob_on else ""
    shows = bool(G.get("shows_bridge", lambda _i: False)(inst))
    classic = inst.is_on_bridge() and not inst.is_bridge_node() and not ob_on
    apps = []
    try:
        sid = _sid(inst)
        found = G["apps_model"].memberships(app._apps_data()).get(sid, []) if sid else []
        apps = [{"app_sys": m.app_sys, "title": m.title, "position": m.position} for m in found]
    except Exception:
        pass
    try:
        items = app._node_tags_for(inst).get("menu") or []
    except Exception:
        items = []
    return {
        "sid": _sid(inst), "name": inst.get_display_name(), "killswitch": bool(inst.cfg.get("killswitch", False)),
        "tun_bypass": inst.cfg.get("tun_bypass") is True,
        "onbridge": {"on": ob_on, "disabled": bool(inst.is_bridge_node() or why), "why": why},
        "shows_bridge": shows, "classic_migrate_n": (_call(app, "_onbridge_classic_count") or 0) if classic else 0,
        "flags": [{"id": c["id"], "icon": c["icon"], "name": c["name"],
                   "on": bool(proxy_groups.in_system_category(c["id"], inst))} for c in proxy_groups.FLAG_CATEGORIES],
        "lock_reason": _call(app, "_node_lock_reason", inst) or "",
        "groups": [{"id": g["id"], "name": g["name"], "member": g["id"] in member_of} for g in groups],
        "workspaces": [{"id": w["id"], "name": w["name"], "member": bool(workspaces.contains(w, inst.cfg))}
                       for w in workspaces.load()],
        "apps": apps,
        "mod_items": [{"mod": mod_id, "text": item.get("text", ""), "idx": i} for i, (mod_id, item) in enumerate(items)],
    }


@op("overview.names")
def op_names(app, args: dict) -> dict:
    inst = find(app, str(args.get("sid") or ""))
    return {"lines": [{"label": str(a), "value": str(b)} for a, b in app.service_name_lines(inst)],
            "hint": _t(app, "sid_hint")}


@op("overview.mod_menu")
def op_mod_menu(app, args: dict) -> dict:
    """A mods' node-menu item of a card ({sid, idx}): kind "mod" -> ACTION to the mod; kind "host" -> told back."""
    inst = find(app, str(args.get("sid") or ""))
    items = app._node_tags_for(inst).get("menu") or []
    idx = int(args.get("idx", -1))
    if not 0 <= idx < len(items):
        raise WebError("нет такого пункта", "not_found")
    mod_id, item = items[idx]
    return _run_mod_action(app, mod_id, None, item.get("action"), extra_args=[_port(inst), 0, 0])


@op("overview.apps")
def op_apps(app, args: dict) -> dict:
    """The applications of the mod "Приложения" (the category menu): apps with their subgroups."""
    G = _g(app)
    am = G.get("apps_model")
    data = app._apps_data()
    out = []
    for ainst in data.get("instances", []):
        for a in ainst.get("apps", []):
            out.append({"sys": a.get("sys", ""), "instance": ainst.get("name", ""), "app": a.get("name", ""),
                        "n": sum(len(s.get("proxies", [])) for s in a.get("subs", [])),
                        "subs": [{"proto": am.proto_title(s.get("proto")) if am else s.get("proto"),
                                  "n": len(s.get("proxies", []))} for s in a.get("subs", [])]})
    return {"apps": out, "installed": app._installed_mod(getattr(app, "APPS_MOD_ID", "apps")) is not None
            if hasattr(app, "_installed_mod") else False}


# ── delete ──
@op("overview.delete_preview")
def op_delete_preview(app, args: dict) -> dict:
    """{sids} -> what "Удалить" will do: the WorkSpace shown (3 answers), locked (protected by a mod) and reserved
    nodes (refused), whether it would delete the last proxy."""
    insts = _insts(app, args.get("sids"))
    ws = proxy_watcher.scope_ws()
    locked = [{**_brief(i), "reason": app._node_lock_reason(i)} for i in insts if _call(app, "_node_lock_reason", i)]
    reserved = [{**_brief(i), "reason": i.reserve_reason()} for i in insts if i.is_reserved()]
    return {"items": [_brief(i) for i in insts], "locked": locked, "reserved": reserved,
            "last": len(insts) >= len(app.instances),
            "ws": {"id": ws["id"], "name": ws["name"]} if ws is not None else None}


@op("overview.ws_remove")
def op_ws_remove(app, args: dict) -> dict:
    """{sids}: take them out of the WorkSpace shown (they stay in the app, as Tk "Убрать из WorkSpace")."""
    insts = _insts(app, args.get("sids"))
    ws = proxy_watcher.scope_ws()
    if ws is None:
        raise WebError("WorkSpace не открыт", "bad_args")
    changed = sum(1 for inst in insts if workspaces.remove_proxy(ws, inst.cfg))
    if hasattr(app, "_selected"):
        app._selected = set(app._selected) - set(insts)
    _log(app, f"🗂 [WorkSpace] {ws['name']}: -{changed} proxies (the proxies stay in the app)")
    app._ws_changed()
    _call(app, "_update_header_stats")
    return {"removed": changed, "ws": {"id": ws["id"], "name": ws["name"]}}


# ── WorkSpaces (create / members; rename, delete and the scope are the header's) ──
@op("overview.ws_list")
def op_ws_list(app, args: dict) -> dict:
    ws = proxy_watcher.scope_ws()
    return {"workspaces": [{"id": w["id"], "name": w["name"], "groups": list(w.get("groups") or [])}
                           for w in workspaces.load()], "current": ws["id"] if ws is not None else ""}


@op("overview.ws_set_proxies")
def op_ws_set_proxies(app, args: dict) -> dict:
    insts = _insts(app, args.get("sids"))
    ws_id = str(args.get("ws") or "")
    if workspaces.get(ws_id) is None:
        raise WebError("нет такого WorkSpace", "not_found")
    return {"changed": app._ws_set_proxies(insts, ws_id, bool(args.get("member", True)))}


@op("overview.ws_set_group")
def op_ws_set_group(app, args: dict) -> dict:
    gid, ws_id = str(args.get("group") or ""), str(args.get("ws") or "")
    if proxy_groups.get_group(gid) is None:
        raise WebError("нет такой группы", "not_found")
    if workspaces.get(ws_id) is None:
        raise WebError("нет такого WorkSpace", "not_found")
    return {"changed": bool(app._ws_set_group(gid, ws_id, bool(args.get("member", True))))}


@op("overview.ws_create")
def op_ws_create(app, args: dict) -> dict:
    """{add_sids?, add_group?}: a new WorkSpace{N} with these proxies / this group (as "+ Новый WorkSpace с этим")."""
    sids = args.get("add_sids") or []
    insts = _insts(app, sids) if sids else []
    gid = str(args.get("add_group") or "")
    if gid and proxy_groups.get_group(gid) is None:
        raise WebError("нет такой группы", "not_found")

    def then(ws):
        for inst in insts:
            workspaces.set_proxy(inst.cfg, ws["id"], True)
        if gid:
            workspaces.set_group(ws["id"], gid, True)
    ws = app._ws_new(then)
    return {"workspace": {"id": ws["id"], "name": ws["name"]}}


# ── Watcher ──
@op("watcher.state")
def op_watcher_state(app, args: dict) -> dict:
    return watcher_state(app)


@op("watcher.set")
def op_watcher_set(app, args: dict) -> dict:
    app.set_watcher_enabled(bool(args.get("enabled")))
    return watcher_state(app)


@op("watcher.target")
def op_watcher_target(app, args: dict) -> dict:
    key = str(args.get("key") or "")
    if key != proxy_watcher.ALL and not (proxy_watcher.group_id_of(key) or proxy_watcher.workspace_id_of(key)):
        raise WebError("неизвестная цель", "bad_args")
    app.toggle_watcher_target(key)
    return watcher_state(app)


def _outside(app) -> list:
    return auto_rotation.outside_pool(app.instances, proxy_watcher.get_scope(), proxy_watcher.scope_ws())


@op("watcher.auto_rotation")
def op_watcher_ar(app, args: dict) -> dict:
    """{on}: as the menu row, without the question: the reply says how many run outside the pool (the web asks,
    then watcher.stop_outside)."""
    was = auto_rotation.is_enabled()
    on = bool(args.get("on")) if "on" in args else not was
    app.toggle_auto_rotation(on, confirm=False)
    out = {"outside": 0, "pool": 0}
    if on and not was and _watcher_enabled(app):
        scope = proxy_watcher.get_scope()
        out = {"outside": len(_outside(app)), "pool": len(auto_rotation.state().active(scope))}
    return {**watcher_state(app), **out}


@op("watcher.stop_outside")
def op_watcher_stop_outside(app, args: dict) -> dict:
    return {"stopping": app.stop_outside_pool(_outside(app))}


# ── misc: Telegram link, mods ──
@op("overview.tg_link", tk=False)
def op_tg_link(app, args: dict) -> dict:
    from vless2socks import telegram_proxy
    return {"url": telegram_proxy.build_tg_socks_url()}


def _find_mod_section(app, mod_id: str):
    for m, data, live, at in app._mod_sections():
        if m.id == mod_id:
            return m, data, live, at
    raise WebError(f"нет секции мода {mod_id}", "not_found")


def _run_mod_action(app, mod_id: str, card_key, action, extra_args=None, text=None) -> dict:
    """kind "mod" -> ACTION to the mod (in the background, started when needed); kind "host" -> what the web does."""
    G = _g(app)
    mc = G.get("mod_cards")
    try:
        kind, name, a = mc.check_action(action)
    except Exception as err:
        raise WebError(f"действие мода отклонено: {err}", "bad_args")
    if kind == "host":
        port = None
        try:
            port = int(a[0]) if name.startswith("node.") else None
        except (ValueError, TypeError, IndexError):
            port = None
        node = app._node_by_port(port) if port is not None else None
        out = {"cmd": name, "args": [str(x) for x in a]}
        if node is not None:
            out.update({"sid": _sid(node), "ip": node.ip_view().get("ip") or ""})
        return {"host": out}
    args = list(a)
    if text is not None:
        args.append(text)
    if extra_args:
        args.extend(extra_args)
    app._mod_send_action(mod_id, card_key, name, args)
    return {"sent": True}


@op("overview.mod_action")
def op_mod_action(app, args: dict) -> dict:
    """{mod, card?, ref, text?, keys?}: ref - "button:<name>" | "badge:<i>" | "edit:<i>" | "order" | "rename" |
    "context" | "section_button" | "bulk:<name>" | "reorder"."""
    mod_id = str(args.get("mod") or "")
    ref = str(args.get("ref") or "")
    _m, data, _live, _at = _find_mod_section(app, mod_id)
    sec = data["section"]
    keys = [str(k) for k in args.get("keys") or []]
    if ref == "section_button":
        return _run_mod_action(app, mod_id, None, (sec.get("button") or {}).get("action"))
    if ref.startswith("bulk:"):
        b = next((b for b in sec.get("bulk_actions") or [] if b.get("name") == ref[5:]), None)
        if b is None:
            raise WebError("нет такого действия", "not_found")
        app._mod_section_action(mod_id, b.get("action"), keys)
        return {"sent": True}
    if ref == "reorder":
        action = sec.get("reorder_action")
        if not action:
            raise WebError("мод не принимает порядок", "bad_args")
        app._mod_section_action(mod_id, action, keys)
        _log(app, f"🎛 [Mods] {mod_id}: " + _t(app, "dnd_saved_log"))
        return {"sent": True}
    ck = str(args.get("card") or "")
    card = next((c for c in sec["cards"] if str(c["key"]) == ck), None)
    if card is None:
        raise WebError("нет такой карточки", "not_found")
    if ref.startswith("button:"):
        b = next((b for b in card.get("buttons") or [] if b.get("name") == ref[7:]), None)
        if b is None:
            raise WebError("нет такой кнопки", "not_found")
        return _run_mod_action(app, mod_id, card["key"], b.get("action"))
    if ref.startswith(("badge:", "edit:")):
        i = int(ref.split(":", 1)[1])
        badges = card.get("badges") or []
        if not 0 <= i < len(badges):
            raise WebError("нет такого бейджа", "not_found")
        b = badges[i]
        if ref.startswith("badge:"):
            return _run_mod_action(app, mod_id, card["key"], b.get("action"))
        edit = b.get("edit")
        if not edit:
            raise WebError("бейдж не правится", "bad_args")
        text = str(args.get("text") or "").strip()
        if text == str(edit.get("value") or "").strip():
            return {"sent": False}
        if edit.get("validate") == "ip" and text:
            import ipaddress
            try:
                ipaddress.ip_address(text)
            except ValueError:
                raise WebError(_t(app, "sp_err_bad_ip"), "bad_args")
        return _run_mod_action(app, mod_id, card["key"], edit.get("action"), text=text)
    if ref in ("order", "rename", "context"):
        action = card.get({"order": "order_action", "rename": "rename_action", "context": "context_action"}[ref])
        if not action:
            raise WebError("нет действия", "not_found")
        return _run_mod_action(app, mod_id, card["key"], action, extra_args=[0, 0] if ref == "context" else None)
    raise WebError("неизвестное действие", "bad_args")


@op("overview.mod_start")
def op_mod_start(app, args: dict) -> dict:
    mod_id = str(args.get("mod") or "")
    if hasattr(app, "_installed_mod") and app._installed_mod(mod_id) is None:
        raise WebError(f"мод {mod_id} не установлен", "not_found")
    app.open_mod(mod_id)
    return {"started": True}
