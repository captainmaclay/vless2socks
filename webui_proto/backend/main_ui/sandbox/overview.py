"""Sandbox of the Overview ops (host_web/overview.py): the same op names and reply shapes over the shared demo nodes
(state["nodes"]) and the tab's own demo data (state["overview"]): groups, the web view, the Watcher, a stale mod
section ("Профили"), one application of the mod "Приложения", a favorites set. Nothing is started, no network,
no files: starts / checks / Chrome / mod actions only change memory.

Extra keys this tab keeps on the demo nodes: killswitch, dnd_pos, workspaces_excluded (all JSON-safe, no secrets) and
_sp_pinned (sandbox-only: Proxy-1 is pinned by the demo SystemProfile - refusals of delete / SystemProxy off).
"""

from __future__ import annotations

import copy
import hashlib
import json
import time

from main_ui.ctx import HostError
from main_ui.sandbox import sb_op

MASK = "***.***.***.***"
TYPES = [("vless", "VLESS", "🔷"), ("wireguard", "WireGuard", "🐉"), ("amneziawg", "AmneziaWG", "🛡"),
         ("socks5", "SOCKS5", "🧦"), ("openvpn", "OpenVPN", "🔐")]
TYPE_ORDER = [t[0] for t in TYPES]
SYSTEM = [
    {"id": "sys:profile", "name": "Профили (SystemProfile)", "icon": "🧩", "flag": ""},
    {"id": "sys:system", "name": "SystemProxy", "icon": "⚙", "flag": "system_proxy"},
    {"id": "sys:telegram", "name": "TelegramProxy", "icon": "✈", "flag": "telegram_proxy"},
    {"id": "sys:work", "name": "WorkProxy", "icon": "💼", "flag": "work_proxy"},
    {"id": "sys:bridge", "name": "Bridge", "icon": "🌉", "flag": "bridge"},
    {"id": "sys:apps", "name": "Приложения", "icon": "📦", "flag": ""},
] + [{"id": f"sys:type-{p}", "name": n, "icon": i, "flag": "", "proto": p} for p, n, i in TYPES]
SYSTEM_IDS = [c["id"] for c in SYSTEM]
FLAG_CATS = [c for c in SYSTEM if c["flag"]]
PILL_ICONS = {"flag:telegram": "✈", "flag:system": "⚙", "flag:work": "💼", "flag:bridge": "🌉", "all": "◉",
              "auto_rotation": "⟳"}
GLOBE_S = 1.2           # a manual globe check "takes" this long
FAIL_S = 2.0            # then red this long


def seed() -> dict:
    return {
        "groups": [{"id": "g1", "name": "Работа"}, {"id": "g2", "name": "Финляндия"}],
        "view": {"mode": "list", "filter": {"ref": "", "by_type": False}, "running_first": True, "tabs": []},
        "sort_default": False, "sp_pin_top": True,
        "watcher": {"enabled": True, "targets": ["all"], "ar": False, "vless": 2, "awg": 1},
        "host_ip": "198.51.100.23", "host_at": time.time(),
        "globe": {},                    # sid -> [state, since]
        "mods": {"profiles": {"live": False, "enabled": True, "saved_at": time.time() - 3600}},
        "mod_actions": [],              # what the demo mod "received"
        "sets": [{"id": "s1", "name": "Быстрые", "types": ["vless", "wireguard"], "proxies": ["Proxy-1", "Proxy-4"]}],
        "apps": [{"sys": "app-discord", "instance": "Приложение1", "app": "Discord",
                  "subs": [{"proto": "vless", "auto": True, "proxies": ["Proxy-2", "Proxy-1"]}]}],
        "chrome": [], "seq": 0,
    }


# ── helpers ──
def _s(state) -> dict:
    if "overview" not in state:
        state["overview"] = seed()
    return state["overview"]


def _nodes(state) -> list:
    for n in state["nodes"]:
        n.setdefault("killswitch", n["sid"] == "Proxy-1")     # the same default as sandbox/proxies.py
        n.setdefault("dnd_pos", None)
        n.setdefault("_sp_pinned", n["sid"] == "Proxy-1")    # the demo SystemProfile Profile-1 holds it
    return state["nodes"]


def _find(state, sid) -> dict:
    sid_s = str(sid)
    if sid_s.startswith("chain:"):
        raise HostError("цепочка управляется на вкладке «Цепочки»", "bad_args")
    for n in _nodes(state):
        if n["sid"] == sid_s:
            return n
    raise HostError(f"нет узла {sid}", "not_found")


def _sids(state, args) -> list:
    sids = args.get("sids")
    if not isinstance(sids, list) or not sids:
        raise HostError("не выбраны прокси", "bad_args")
    plain = [str(s) for s in sids if not str(s).startswith("chain:")]
    if not plain:
        raise HostError("не выбраны прокси", "bad_args")
    return [_find(state, s) for s in plain]


def _bump(state) -> None:
    _s(state)["seq"] += 1


def _workspaces(state) -> list:
    app = state.get("app")
    if isinstance(app, dict) and isinstance(app.get("workspaces"), list):
        return app["workspaces"]
    return _s(state).setdefault("workspaces", [{"id": "ws1", "name": "Работа", "groups": ["g1"]}])


def _scope(state):
    app = state.get("app")
    ws_id = app.get("workspace", "") if isinstance(app, dict) else _s(state).get("workspace", "")
    return next((w for w in _workspaces(state) if w["id"] == ws_id), None) if ws_id else None


def _ws_contains(ws, n) -> bool:
    if ws["id"] in (n.get("workspaces_excluded") or []):
        return False
    return ws["id"] in (n.get("workspaces") or []) or bool(set(n.get("groups") or []) & set(ws.get("groups") or []))


def _group(state, gid):
    return next((g for g in _s(state)["groups"] if g["id"] == gid), None)


def _known(state) -> set:
    return {g["id"] for g in _s(state)["groups"]}


def _gids(state, n) -> list:
    known = _known(state)
    return [g for g in n.get("groups") or [] if g in known]


def _type_title(proto):
    return next(((n, i) for p, n, i in TYPES if p == proto), ("", "❔"))


def _in_cat(state, gid, n) -> bool:
    cat = next((c for c in SYSTEM if c["id"] == gid), None)
    if cat is None:
        return False
    if cat.get("proto"):
        return n.get("proto") == cat["proto"]
    if gid == "sys:apps":
        return n["sid"] in {sid for a in _s(state)["apps"] for sub in a["subs"] for sid in sub["proxies"]}
    if gid == "sys:bridge":
        return bool(n.get("bridge") or n.get("bridge_node"))
    return bool(cat["flag"] and n.get(cat["flag"]))


def _ar_members(state) -> set:
    s = _s(state)
    if not s["watcher"]["ar"]:
        return set()
    v = [n["sid"] for n in _nodes(state) if n.get("proto") == "vless"][: s["watcher"]["vless"]]
    a = [n["sid"] for n in _nodes(state) if n.get("proto") == "amneziawg"][: s["watcher"]["awg"]]
    return set(v + a)


def _tick(state) -> None:
    """Finish the fake globe checks."""
    now = time.time()
    g = _s(state)["globe"]
    for sid, (st, since) in list(g.items()):
        if st == "checking" and now - since >= GLOBE_S:
            n = next((x for x in _nodes(state) if x["sid"] == sid), None)
            if n is not None and n["running"]:
                n["ip_confirmed"] = True
                g.pop(sid)
            else:
                g[sid] = ["fail", now]
            _bump(state)
        elif st == "fail" and now - since >= FAIL_S:
            g.pop(sid)
            _bump(state)


# ── view ──
def _view(state) -> dict:
    s = _s(state)
    v = copy.deepcopy(s["view"])
    known = _known(state)
    v["tabs"] = [t for t in v["tabs"] if t in known or t in SYSTEM_IDS]
    gid = v["mode"][6:] if v["mode"].startswith("group:") else ""
    if gid and gid not in v["tabs"]:
        v["mode"] = "groups"
    v["sort_default"] = s["sort_default"]
    return v


def _ordered(state, pool) -> list:
    default = _s(state)["sort_default"]

    def key(n):
        pos = n.get("dnd_pos")
        num = float(n.get("order", 0))
        return (num, num, n["sid"]) if default or pos is None else (float(pos), num, n["sid"])
    return sorted(pool, key=key)


def _set_of(state, sid):
    return next((x for x in _s(state)["sets"] if x["id"] == sid), None)


def _filtered(state, pool, v) -> list:
    ref, by_type = v["filter"]["ref"], v["filter"]["by_type"]
    if ref.startswith("type:"):
        pool = [n for n in pool if (n.get("proto") or "other") == ref[5:]]
    elif ref.startswith("group:") and _group(state, ref[6:]):
        pool = [n for n in pool if ref[6:] in _gids(state, n)]
    elif ref.startswith("set:") and _set_of(state, ref[4:]):
        st = _set_of(state, ref[4:])
        pool = [n for n in pool if n["sid"] in st["proxies"] and (not st["types"] or n.get("proto") in st["types"])]
    if by_type:
        pool = sorted(pool, key=lambda n: TYPE_ORDER.index(n["proto"]) if n.get("proto") in TYPE_ORDER else 99)
    return pool


def _resolve(state, ref):
    if ref.startswith("type:"):
        name, icon = _type_title(ref[5:])
        return {"kind": "type", "key": ref[5:], "name": name, "icon": icon}
    if ref.startswith("group:"):
        g = _group(state, ref[6:])
        return {"kind": "group", "key": g["id"], "name": g["name"], "icon": "📁"} if g else None
    if ref.startswith("set:"):
        st = _set_of(state, ref[4:])
        return {"kind": "set", "key": st["id"], "name": st["name"], "icon": "★"} if st else None
    return None


# ── rows ──
def _dot(n) -> str:
    if n.get("transitioning"):
        return "starting"
    if n["running"] and n["healthy"]:
        return "up"
    return "unhealthy" if n["running"] else "down"


def _card(state, n, section, group_badge=None) -> dict:
    s = _s(state)
    title, _icon = _type_title(n.get("proto"))
    port = n["port"]
    badges = []
    if n.get("killswitch"):
        badges.append({"text": "🛡️ KS", "color": "green", "kind": "ks"})
    if n.get("system_proxy"):
        badges.append({"text": "SystemProfile: Profile-1", "color": "peach", "kind": "mod-0"})
    if n.get("work_proxy"):
        badges.append({"text": "💼 Work_Proxy", "color": "teal", "kind": "work"})
    if n.get("telegram_proxy"):
        badges.append({"text": "✈️ TelegramProxy", "color": "peach", "kind": "tg"})
    if n["sid"] in _ar_members(state):
        badges.append({"text": "⟳ АР", "color": "green", "kind": "ar"})
    if n.get("onbridge_chain"):
        badges.append({"text": "⛓ On-Bridge · FI Helsinki VLESS :1191", "color": "blue", "kind": "chain",
                       "click": {"kind": "onbridge", "sid": n["sid"]}})
    elif n.get("bridge") or n.get("bridge_node"):
        badges.append({"text": "🌉 Bridge", "color": "blue", "kind": "bridge"})
    elif n.get("on_bridge"):
        badges.append({"text": "↪ On-Bridge → :1083" if n["running"] else "↪ On-Bridge", "color": "blue",
                       "kind": "onbridge"})
    if n.get("reserved"):
        badges.append({"text": f"🔒 резерв цепочки {n['reserved'].get('name', '')}", "color": "peach",
                       "kind": "reserve", "click": {"kind": "chain", "chain": n["reserved"].get("chain", "")}})
    if group_badge:
        badges.append({"text": f"📁 {group_badge}", "color": "blue", "kind": "group"})
    ip = n.get("ip_shown") or ""
    geo = f"{n.get('flag') or ''} {n.get('country') or ''} · {ip} · 14.11.26 10:15 · 3 дн. без смены".strip() \
        if ip else "Unknown"
    shows = bool(n.get("on_bridge") and not n.get("bridge")) or bool(n.get("onbridge_chain"))
    g = s["globe"].get(n["sid"])
    gstate = g[0] if g else "idle"
    order = n.get("order", 0)
    order_text = f"#{int(order) if float(order).is_integer() else order}"
    trans = bool(n.get("transitioning"))
    proto = str(n.get("proto") or "")
    is_awg = proto == "amneziawg"
    probe = n.get("awg_probe") if is_awg else None
    return {
        "kind": "card", "sid": n["sid"], "section": section, "port": port, "dot": _dot(n), "order": order,
        "order_text": order_text, "name": n["name"],
        "ports": f"{title + ' · ' if title else ''}SOCKS5: 127.0.0.1:{port}  |  HTTP: 127.0.0.1:{port + 10000}",
        "geo": geo, "geo_color": "yellow" if ip else "muted", "ip": ip,
        "ip_today": bool(n["running"]),
        "globe": "red" if gstate == "fail" else ("green" if n["running"] and n.get("ip_confirmed") else "gray"),
        "globe_state": gstate,
        "bridge": ("green" if n["running"] else "muted") if shows else None,
        "bridge_text": (":1083 · 203.0.113.13 · 14.11 10:15" if n["running"] else "IP моста не проверен") if shows else "",
        "bridge_click": ({"kind": "onbridge", "sid": n["sid"]} if n.get("onbridge_chain") else
                         {"kind": "setup", "sid": n["sid"]}) if shows else None,
        "badges": badges,
        "toggle": {"label": "⏳ ..." if trans else ("⏹  Стоп" if n["running"] else "▶  Старт"),
                   "state": "busy" if trans else ("stop" if n["running"] else "start")},
        "running": bool(n["running"]), "healthy": bool(n.get("healthy")),
        "unhealthy": bool(n["running"] and not n.get("healthy")),
        "upstream_reason": str(n.get("upstream_reason") or ""),
        "proto": proto,
        "awg_engine": str(n.get("awg_engine") or "") if is_awg else "",
        "awg_active_engine": str(n.get("awg_active_engine") or "") if is_awg else "",
        "awg_probe": copy.deepcopy(probe) if isinstance(probe, dict) else None,
        "transitioning": trans,
        "reserved": f"зарезервирован цепочкой {n['reserved'].get('name', '')}" if n.get("reserved") else "",
        "system_proxy": bool(n.get("system_proxy")),
        "tun_bypass": bool(n.get("tun_bypass")),
    }


def _header(key, icon, name, members, section=None, renamable=False, system=False, note="", fixed=False,
            menu=None) -> dict:
    return {"kind": "header", "key": key, "section": section or f"sec:{key}", "icon": icon, "name": name,
            "count_text": f"({len(members)})" + (f"   {note}" if note else ""), "count": len(members),
            "renamable": renamable, "system": system, "fixed_order": fixed, "menu": menu,
            "members": [n["sid"] for n in members], "actions": bool(members),
            "system_running": [n["name"] for n in members if n["running"] and n.get("system_proxy")]}


def _hint(text, italic=True, big=False) -> dict:
    return {"kind": "hint", "text": text, "italic": italic, "big": big}


def _topology(state, reveal) -> dict:
    s = _s(state)
    nodes = _nodes(state)
    bridges = [n for n in nodes if n.get("bridge")]
    up = [b for b in bridges if b["running"]]
    via = [n for n in nodes if n.get("on_bridge") and not n.get("bridge")]
    running = [n for n in nodes if n["running"]]
    healthy = [n for n in running if n["healthy"]]
    value = f"{len(up)}/{len(bridges)}" + (f" · через мост: {len(via)}" if via else "")
    bcolor = "muted" if not bridges else ("red" if not up and via else ("muted" if not up else "green"))
    sp = [n for n in nodes if n.get("system_proxy")]
    ok = sum(1 for n in sp if n["running"] and n["healthy"])
    stages = [{"title": "🖥 host", "value": s["host_ip"] if reveal else MASK, "color": "text"},
              {"title": "🌉 Bridge", "value": value, "color": bcolor},
              {"title": "vless2socks", "value": f"{len(healthy)}/{len(running)}",
               "color": "green" if running and len(healthy) == len(running) else "yellow"},
              {"title": "Vendor C", "value": f"{ok}/{max(1, len(sp))}", "color": "green" if ok else "red"}]
    return {"kind": "topology", "key": "__topology__", "stages": stages,
            "note": "проверено " + time.strftime("%H:%M", time.localtime(s["host_at"])), "eye": True,
            "eye_open": bool(reveal)}


def _mod_section(state) -> dict:
    nodes = _nodes(state)
    port = next((n["port"] for n in nodes if n.get("system_proxy")), None)
    return {"key": "sys:profile", "icon": "🧩", "name": "SystemProfile", "count_text": "(2)",
            "button": {"name": "new", "text": "＋ Профиль", "style": "accent", "action": {"kind": "mod", "id": "new"}},
            "bulk_actions": [{"name": "check", "text": "🌐 Проверить IP", "min_selected": 1, "enabled": True,
                              "action": {"kind": "mod", "id": "bulk_check"}}],
            "reorder_action": {"kind": "mod", "id": "reorder"}, "hint": "", "hint_always": False,
            "cards": [
                {"key": "p1", "order_text": "{1}", "name": "Profile-1", "node_port": port, "node_label": "SystemProxy",
                 "badges": [{"text": "CLI", "color": "blue", "action": {"kind": "mod", "id": "cli"}},
                            {"text": "IP 10.0.0.5", "color": "muted", "action": None,
                             "edit": {"value": "10.0.0.5", "validate": "ip", "action": {"kind": "mod", "id": "ip"}}}],
                 "buttons": [{"name": "open", "text": "Открыть", "short": "↗", "style": "accent", "enabled": True,
                              "action": {"kind": "mod", "id": "open"}},
                             {"name": "node", "text": "Узел", "short": "", "style": "control", "enabled": True,
                              "action": {"kind": "host", "cmd": "node.show", "args": [port or 0]}}],
                 "select": "p1", "context_action": {"kind": "mod", "id": "ctx"}, "order_action": None,
                 "rename_action": {"kind": "mod", "id": "rename"}},
                {"key": "p2", "order_text": "{2}", "name": "Profile-2", "node_port": None, "node_label": "SystemProxy",
                 "no_node_text": "не закреплён", "badges": [], "buttons": [], "select": "p2", "context_action": None,
                 "order_action": None, "rename_action": None},
            ]}


def _mod_button(b) -> dict:
    return {"name": b.get("name", ""), "text": b.get("text", ""), "short": b.get("short") or "",
            "accent": b.get("style") == "accent", "enabled": bool(b.get("enabled", True) and b.get("action"))}


def _mod_rows(state, standalone) -> list:
    s = _s(state)
    m = s["mods"]["profiles"]
    sec = _mod_section(state)
    rows = [{"kind": "mod_header", "key": sec["key"], "section": "mod:profiles", "mod": "profiles",
             "icon": sec["icon"], "name": sec["name"], "count_text": sec["count_text"], "live": m["live"],
             "enabled": m["enabled"], "start": not m["live"] and m["enabled"], "button": _mod_button(sec["button"]),
             "bulk": [{"name": b["name"], "text": b["text"], "min_selected": b["min_selected"], "enabled": b["enabled"]}
                      for b in sec["bulk_actions"]], "reorder": True}]
    if not m["live"]:
        rows.append(_hint(f"Профили не запущен: данные на {time.strftime('%H:%M', time.localtime(m['saved_at']))}"
                          if m["enabled"] else "Профили выключен"))
    for c in sec["cards"]:
        node = next((n for n in _nodes(state) if c["node_port"] is not None and n["port"] == c["node_port"]), None)
        if node is None:
            dot, ports, geo, ip, globe = "down", f"{c['node_label']}: {c.get('no_node_text') or 'не закреплён'}", "", "", None
        else:
            dot = _dot(node)
            ports = f"{c['node_label']}: {node['name']} :{node['port']}"
            ip = node.get("ip_shown") or ""
            geo = f"{node.get('flag') or ''} {node.get('country') or ''} · {ip}" if ip else "Unknown"
            globe = "green" if node["running"] and node.get("ip_confirmed") else "gray"
        rows.append({
            "kind": "mod_card", "mod": "profiles", "key": c["key"], "section": "mod:profiles", "dot": dot,
            "order_text": c["order_text"], "order_action": bool(c["order_action"]), "name": c["name"],
            "rename_action": bool(c["rename_action"]), "ports": ports, "geo": geo,
            "geo_color": "yellow" if ip else "muted", "ip": ip, "node_sid": node["sid"] if node else "",
            "globe": globe, "globe_state": "idle", "bridge": None, "bridge_text": "",
            "badges": [{"text": b["text"], "color": b["color"], "kind": f"mod-{i}", "action": bool(b.get("action")),
                        "edit": ({"value": b["edit"]["value"], "validate": b["edit"].get("validate") or ""}
                                 if b.get("edit") else None)} for i, b in enumerate(c["badges"])],
            "buttons": [_mod_button(b) for b in c["buttons"]], "select": c["select"],
            "context": bool(c["context_action"])})
    del standalone
    return rows


def _apps_rows(state, pool, standalone) -> list:
    by_sid = {n["sid"]: n for n in pool}
    rows = []
    for a in _s(state)["apps"]:
        for sub in a["subs"]:
            members = [by_sid[sid] for sid in sub["proxies"] if sid in by_sid]
            if not members and not standalone:
                continue
            key = f"apps:{a['sys']}"
            title = f"{a['instance']} › {a['app']} · {_type_title(sub['proto'])[0]}"
            note = f"{a['sys']} · {'автоподъём' if sub['auto'] else 'без автоподъёма'}"
            rows.append(_header(key, "📦", title, members, system=True, note=note, fixed=True, menu="apps"))
            rows.extend(_card(state, n, f"sec:{key}") for n in members)
    return rows


def _pool(state, v):
    ws = _scope(state)
    nodes = _nodes(state)
    pool = [n for n in nodes if _ws_contains(ws, n)] if ws else list(nodes)
    pool = _filtered(state, _ordered(state, pool), v)
    base = list(pool)
    if v["running_first"]:
        pool = [n for n in pool if n["running"]] + [n for n in pool if not n["running"]]
    return ws, pool, base


def _tg_chain_cards(section: str) -> list[dict]:
    """Read-only CardRow entries for chains marked `telegram_proxy: True` in the sandbox chains store.
    Reads SANDBOX without acquiring `server._lock` to avoid ABBA deadlock with `server._bypass_nodes()`."""
    try:
        import server
        if server.B.get is server.sb_get:
            data = (server._read_json(server.SANDBOX, {}) or {}).get("chains")
        else:
            data = server.B.get("chains", {})
        chains = data.get("chains") if isinstance(data, dict) else (data if isinstance(data, list) else None)
        if not isinstance(chains, list):
            return []
        out: list[dict] = []
        for c in chains:
            if not isinstance(c, dict) or c.get("telegram_proxy") is not True:
                continue
            cid = str(c.get("id") or "")
            if not cid:
                continue
            rm = (getattr(server.B.rt, "m", None) or {}).get(cid) or {}
            state_s = str(rm.get("state") or ("up" if c.get("auto") else "down"))
            running = state_s in ("up", "starting")
            port = int(c.get("port") or 0)
            name = str(c.get("name") or cid)
            exit_ip = str(rm.get("ip") or "") if running else ""
            geo_text = exit_ip
            out.append({
                "kind": "card",
                "is_chain": True,
                "chain_id": cid,
                "sid": f"chain:{cid}",
                "section": section,
                "port": port,
                "dot": "up" if state_s == "up" else "starting" if state_s == "starting" else "down",
                "order": 999999,
                "order_text": "⛓",
                "name": name,
                "ports": (f"SOCKS :{port} · HTTP :{port + 10000}" if port else "Порт не назначен"),
                "geo": geo_text,
                "geo_color": None,
                "ip": exit_ip,
                "ip_today": False,
                "globe": "green" if state_s == "up" else "gray",
                "globe_state": "idle",
                "bridge": None,
                "bridge_text": "",
                "bridge_click": None,
                "badges": [
                    {"text": "⛓ Цепочка", "color": "blue", "kind": "chain", "click": {"kind": "chain", "chain": cid}},
                    {"text": "✈ TelegramProxy", "color": "peach", "kind": "telegram"},
                ],
                "toggle": {"label": "Стоп" if running else "Старт", "state": "stop" if running else "start"},
                "running": running,
                "transitioning": False,
                "reserved": "",
                "system_proxy": False,
            })
        return out
    except Exception:
        return []


def build_rows(state, v, reveal=False):
    s = _s(state)
    ws, pool, base = _pool(state, v)
    groups = s["groups"]
    names = {g["id"]: g["name"] for g in groups}
    mode = v["mode"]
    gid = mode[6:] if mode.startswith("group:") else ""
    tab_group = _group(state, gid) if gid else None
    cat = next((c for c in SYSTEM if c["id"] == gid), None)
    rows, shown = [], []

    def cards(members, section, badge=False):
        for n in members:
            rows.append(_card(state, n, section, ", ".join(names[g] for g in _gids(state, n)) or None if badge else None))
            shown.append(n)

    if gid == "sys:profile" or not gid:
        rows.append(_topology(state, reveal))
    if gid == "sys:profile":
        rows.extend(_mod_rows(state, True))
    elif gid == "sys:apps":
        rows.extend(_apps_rows(state, pool, True))
        shown.extend(n for n in pool if any(r.get("sid") == n["sid"] for r in rows))
        if not rows:
            rows.append(_header("sys:apps", "📦", "Приложения", [], system=True, menu="apps"))
            rows.append(_hint("Добавьте приложение в моде «Приложения»"))
    elif cat is not None:
        members = [n for n in pool if _in_cat(state, gid, n)]
        chain_cards = _tg_chain_cards(f"sec:{gid}") if gid == "sys:telegram" else []
        hdr = _header(gid, cat["icon"], cat["name"], members, system=True)
        if chain_cards:
            total = len(members) + len(chain_cards)
            running_n = sum(1 for n in members if n["running"]) + sum(1 for c in chain_cards if c.get("running"))
            hdr["count"] = total
            hdr["count_text"] = f"({running_n}/{total})" if running_n else f"({total})"
        rows.append(hdr)
        if not members and not chain_cards:
            rows.append(_hint("Прокси с этим флагом пока нет — отметьте его в меню правой кнопки на карточке прокси "
                              "или в его настройках."))
        cards(members, f"sec:{gid}")
        if chain_cards:
            rows.extend(chain_cards)
    elif tab_group is not None:
        members = [n for n in pool if gid in _gids(state, n)]
        rows.append(_header(gid, "📁", tab_group["name"], members, renamable=True, menu="group"))
        if not members:
            rows.append(_hint("Пусто — назначьте прокси кнопкой 📁 на карточке"))
        cards(members, f"sec:{gid}")
    elif mode == "groups":
        if s["sp_pin_top"]:
            rows.extend(_mod_rows(state, False))
        if ws is not None:
            rows.append(_hint(f"🗂 {ws['name']} · прокси: {len(pool)}", italic=False))
        for g in groups:
            members = [n for n in pool if g["id"] in _gids(state, n)]
            if ws is not None and not members:
                continue
            rows.append(_header(g["id"], "📁", g["name"], members, renamable=True, menu="group"))
            if not members:
                rows.append(_hint("Пусто — назначьте прокси кнопкой 📁 на карточке"))
            cards(members, f"sec:{g['id']}")
        loose = [n for n in pool if not _gids(state, n)]
        if loose or not groups:
            rows.append(_header("__unsorted__", "📂", "Unsorted", loose))
            cards(loose, "sec:__unsorted__")
        rows.extend(_apps_rows(state, pool, False))
    else:
        if s["sp_pin_top"]:
            rows.extend(_mod_rows(state, False))
        if ws is not None:
            rows.append(_hint(f"🗂 {ws['name']} · прокси: {len(pool)}", italic=False))
            if not pool:
                rows.append(_hint("В этом WorkSpace пока ничего нет - отправьте сюда группы или прокси из их меню "
                                  "правой кнопки."))
        elif not _nodes(state):
            rows.append(_hint("Нет настроенных SOCKS5 прокси. Нажмите «＋ Добавить SOCKS» для добавления.",
                              italic=False, big=True))
        cards(pool, "sec:__list__", badge=True)
    return rows, shown, base, mode


def _visible(state, v) -> list:
    ws = _scope(state)
    pool = [n for n in _nodes(state) if _ws_contains(ws, n)] if ws else list(_nodes(state))
    gid = v["mode"][6:] if v["mode"].startswith("group:") else ""
    if gid and any(c["id"] == gid for c in SYSTEM):
        return [n for n in pool if _in_cat(state, gid, n)]
    if gid:
        return [n for n in pool if gid in _gids(state, n)]
    return pool


def _watcher(state) -> dict:
    s = _s(state)
    w = s["watcher"]
    nodes = _nodes(state)
    ws = _scope(state)

    def pill(key, label, members):
        up, total = sum(1 for n in members if n["running"]), len(members)
        st = "none" if not total else ("ok" if up == total else ("partial" if up else "down"))
        return {"key": key, "label": label, "up": up, "total": total, "state": st,
                "icon": PILL_ICONS.get(key, "🗂" if key.startswith("workspace:") else "📁")}
    scoped = [n for n in nodes if _ws_contains(ws, n)] if ws else nodes
    tg_cards = _tg_chain_cards("")
    tg_nodes = [n for n in scoped if n.get("telegram_proxy")]
    tg_up = sum(1 for n in tg_nodes if n["running"]) + sum(1 for c in tg_cards if c.get("running"))
    tg_total = len(tg_nodes) + len(tg_cards)
    tg_state = "none" if not tg_total else ("ok" if tg_up == tg_total else ("partial" if tg_up else "down"))
    pills = [{"key": "flag:telegram", "label": "TelegramProxy", "up": tg_up, "total": tg_total,
              "state": tg_state, "icon": PILL_ICONS["flag:telegram"]},
             pill("flag:system", "SystemProxy", [n for n in nodes if n.get("system_proxy")]),
             pill("flag:work", "WorkProxy", [n for n in nodes if n.get("work_proxy")]),
             pill("flag:bridge", "Bridge", [n for n in nodes if n.get("bridge")])]
    if w["ar"]:
        mem = _ar_members(state)
        pills.append(pill("auto_rotation", "Auto-Rotation", [n for n in nodes if n["sid"] in mem]))
    elif "all" in w["targets"]:
        pills.append(pill("all", ws["name"] if ws else "All", scoped))
    else:
        for key in w["targets"]:
            g = _group(state, key[6:]) if key.startswith("group:") else None
            if g:
                pills.append(pill(key, g["name"], [n for n in scoped if g["id"] in _gids(state, n)]))
    counts = {}
    for n in scoped:
        for g in _gids(state, n):
            counts[g] = counts.get(g, 0) + 1
    ar = w["ar"]
    return {"enabled": w["enabled"], "targets": list(w["targets"]), "pills": pills,
            "auto_rotation": {"enabled": ar, "vless": w["vless"], "awg": w["awg"],
                              "desc": f"Включено: поддерживается только набор ротации ({w['vless']} VLESS + {w['awg']} "
                                      "AmneziaWG из WorkSpace, лучшие по надёжности и пингу) и прокси, которые всегда "
                                      "под наблюдением; выбор ниже не действует. Упавшие участники заменяются "
                                      "автоматически."},
            "menu": {"all": {"key": "all", "label": "Все прокси" if ws is None else f"Все прокси {ws['name']}",
                             "count": len(scoped), "checked": "all" in w["targets"] and not ar},
                     "groups": [{"key": f"group:{g['id']}", "id": g["id"], "label": g["name"],
                                 "count": counts.get(g["id"], 0), "checked": f"group:{g['id']}" in w["targets"] and not ar}
                                for g in s["groups"] if ws is None or counts.get(g["id"], 0)],
                     "always": "⚙ SystemProxy, 💼 WorkProxy, 🌉 Bridge и ✈ TelegramProxy — всегда (запускаются при "
                               "старте и поднимаются после падения)",
                     "hint": "Выбранные прокси запускаются при старте программы и поднимаются после падения. Выбор "
                             "группы или флага снимает «Все».",
                     "inactive": "не действует при Авто-ротации"}}


def _tabs_out(state, v) -> list:
    out = []
    for gid in v["tabs"]:
        cat = next((c for c in SYSTEM if c["id"] == gid), None)
        if cat:
            out.append({"id": gid, "title": cat["name"], "icon": cat["icon"], "system": True})
        elif _group(state, gid):
            out.append({"id": gid, "title": _group(state, gid)["name"], "icon": "📁", "system": False})
    return out


def _options(state) -> list:
    nodes = _nodes(state)
    out = [{"section": "all", "ref": "", "icon": "", "name": "", "count": len(nodes)}]
    protos = [n.get("proto") or "other" for n in nodes]
    for p, name, icon in TYPES:
        out.append({"section": "type", "ref": f"type:{p}", "icon": icon, "name": name, "count": protos.count(p)})
    if "other" in protos:
        out.append({"section": "type", "ref": "type:other", "icon": "❔", "name": "", "count": protos.count("other")})
    for g in _s(state)["groups"]:
        out.append({"section": "group", "ref": f"group:{g['id']}", "icon": "📁", "name": g["name"],
                    "count": sum(1 for n in nodes if g["id"] in _gids(state, n))})
    for st in _s(state)["sets"]:
        out.append({"section": "set", "ref": f"set:{st['id']}", "icon": "★", "name": st["name"],
                    "count": sum(1 for n in nodes if n["sid"] in st["proxies"] and n.get("proto") in st["types"])})
    return out


def _rev(state) -> str:
    _tick(state)
    tg_chains = [(c["chain_id"], c["dot"], c["name"]) for c in _tg_chain_cards("sec:sys:telegram")]
    data = {"nodes": _nodes(state), "ov": {k: v for k, v in _s(state).items() if k not in ("mod_actions", "chrome")},
            "app": (state.get("app") or {}).get("workspace"), "ws": _workspaces(state),
            "tg_chains": tg_chains}
    return hashlib.sha1(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:16]


@sb_op("overview.state")
def op_state(state, args):
    _tick(state)
    v = _view(state)
    rows, _shown, _base, mode = build_rows(state, v, bool(args.get("reveal_host_ip")))
    v["mode"] = mode
    ws = _scope(state)
    scope = [n for n in _nodes(state) if _ws_contains(ws, n)] if ws else _nodes(state)
    target = _resolve(state, v["filter"]["ref"])
    return {
        "view": {**v, "filter_target": target, "filter_count": sum(1 for r in rows if r["kind"] == "card"),
                 "sp_pin_top": _s(state)["sp_pin_top"]},
        "tabs": _tabs_out(state, v),
        "groups": [{"id": g["id"], "name": g["name"],
                    "count": sum(1 for n in _nodes(state) if g["id"] in _gids(state, n))} for g in _s(state)["groups"]],
        "filter_options": _options(state), "rows": rows, "visible": [n["sid"] for n in _visible(state, v)],
        "watcher": _watcher(state),
        "counts": {"total": len(scope), "running": sum(1 for n in scope if n["running"])},
        "scope": {"id": ws["id"], "name": ws["name"]} if ws else None,
        "workspaces": [{"id": w["id"], "name": w["name"]} for w in _workspaces(state)],
        "classic_onbridge": sum(1 for n in _nodes(state) if n.get("on_bridge") and not n.get("bridge")
                                and not n.get("onbridge_chain")),
        "rev": _rev(state),
    }


@sb_op("overview.rev")
def op_rev(state, args):
    return {"rev": _rev(state)}


@sb_op("overview.view")
def op_view(state, args):
    s = _s(state)
    v = s["view"]
    if "mode" in args:
        mode = str(args["mode"] or "")
        if mode not in ("list", "groups") and not (mode.startswith("group:") and mode[6:] in _view(state)["tabs"]):
            raise HostError("неизвестный вид", "bad_args")
        v["mode"] = mode
    if "filter_ref" in args:
        ref = str(args["filter_ref"] or "")
        v["filter"]["ref"] = ref if ref.startswith(("type:", "group:", "set:")) else ""
    if "by_type" in args:
        v["filter"]["by_type"] = bool(args["by_type"])
    if "running_first" in args:
        v["running_first"] = bool(args["running_first"])
    if "sort_default" in args:
        s["sort_default"] = bool(args["sort_default"])
    _bump(state)
    return {"view": _view(state)}


@sb_op("overview.tabs")
def op_tabs(state, args):
    v = _s(state)["view"]
    known = _known(state)
    if "open" in args:
        ids = [str(g) for g in args.get("open") or [] if str(g) in known or str(g) in SYSTEM_IDS]
        if not ids:
            raise HostError("нет таких групп", "bad_args")
        v["tabs"] = list(dict.fromkeys(v["tabs"] + ids))
        v["mode"] = f"group:{ids[-1]}"
    if "close" in args:
        gid = str(args["close"])
        if v["mode"] == f"group:{gid}":
            v["mode"] = "groups"
        v["tabs"] = [g for g in v["tabs"] if g != gid]
    if "order" in args:
        order = [str(g) for g in args.get("order") or [] if str(g) in v["tabs"]]
        v["tabs"] = list(dict.fromkeys(order + v["tabs"]))
    _bump(state)
    return {"view": _view(state), "tabs": _tabs_out(state, _view(state))}


@sb_op("overview.tab_picker")
def op_tab_picker(state, args):
    v = _view(state)
    system, types = [], []
    for c in SYSTEM:
        count = 2 if c["id"] == "sys:profile" else sum(1 for n in _nodes(state) if _in_cat(state, c["id"], n))
        if c["id"] == "sys:telegram":
            count += len(_tg_chain_cards("sec:sys:telegram"))
        row = {"id": c["id"], "title": c["name"], "icon": c["icon"], "count": count, "open": c["id"] in v["tabs"]}
        (types if c.get("proto") else system).append(row)
    return {"system": system, "types": types,
            "groups": [{"id": g["id"], "title": g["name"], "icon": "📁",
                        "count": sum(1 for n in _nodes(state) if g["id"] in _gids(state, n)), "open": g["id"] in v["tabs"]}
                       for g in _s(state)["groups"]]}


# ── groups ──
def _check_name(state, name, ignore=None) -> str:
    name = " ".join(str(name or "").split())[:40]
    if not name:
        raise HostError("Название группы не может быть пустым.", "bad_args")
    if any(g["name"].casefold() == name.casefold() and g["id"] != ignore for g in _s(state)["groups"]):
        raise HostError(f"Группа «{name}» уже существует.", "taken")
    return name


@sb_op("groups.list")
def op_groups_list(state, args):
    groups = _s(state)["groups"]
    taken = {g["name"].casefold() for g in groups}
    n = 1
    while f"группа {n}" in taken:
        n += 1
    return {"groups": [{"id": g["id"], "name": g["name"],
                        "count": sum(1 for x in _nodes(state) if g["id"] in _gids(state, x))} for g in groups],
            "suggest": f"Группа {n}"}


@sb_op("groups.create")
def op_groups_create(state, args):
    name = _check_name(state, args.get("name"))
    targets = _sids(state, {"sids": args["add_sids"]}) if args.get("add_sids") else []
    s = _s(state)
    i = 1
    while any(g["id"] == f"g{i}" for g in s["groups"]):
        i += 1
    group = {"id": f"g{i}", "name": name}
    s["groups"].append(group)
    added = 0
    for n in targets:
        if group["id"] not in (n.get("groups") or []):
            n["groups"] = list(n.get("groups") or []) + [group["id"]]
            added += 1
    _bump(state)
    return {"group": group, "added": added}


@sb_op("groups.rename")
def op_groups_rename(state, args):
    g = _group(state, str(args.get("id") or ""))
    if g is None:
        raise HostError("нет такой группы", "not_found")
    g["name"] = _check_name(state, args.get("name"), g["id"])
    _bump(state)
    return {"group": g}


def _members(state, gid):
    members = [n for n in _nodes(state) if gid in _gids(state, n)]
    exclusive = [n for n in members if _gids(state, n) == [gid]]
    return members, exclusive, [n for n in members if n not in exclusive]


def _brief(n) -> dict:
    return {"sid": n["sid"], "name": n["name"], "port": n["port"]}


@sb_op("groups.delete_preview")
def op_groups_delete_preview(state, args):
    g = _group(state, str(args.get("id") or ""))
    if g is None:
        raise HostError("нет такой группы", "not_found")
    members, exclusive, shared = _members(state, g["id"])
    return {"group": g, "members": len(members), "exclusive": [_brief(n) for n in exclusive],
            "shared": [_brief(n) for n in shared]}


@sb_op("groups.delete")
def op_groups_delete(state, args):
    gid = str(args.get("id") or "")
    mode = str(args.get("mode") or "only")
    if _group(state, gid) is None:
        raise HostError("нет такой группы", "not_found")
    if mode not in ("only", "with_proxies"):
        raise HostError("mode: only | with_proxies", "bad_args")
    members, exclusive, shared = _members(state, gid)
    s = _s(state)
    deleted = []
    if mode == "with_proxies" and members:
        deleted = [n["sid"] for n in exclusive]
        state["nodes"] = [n for n in state["nodes"] if n["sid"] not in deleted]
        members = shared
    for n in members:
        n["groups"] = [g for g in n.get("groups") or [] if g != gid]
    s["groups"] = [g for g in s["groups"] if g["id"] != gid]
    for w in _workspaces(state):
        w["groups"] = [g for g in w.get("groups") or [] if g != gid]
    s["watcher"]["targets"] = [k for k in s["watcher"]["targets"] if k != f"group:{gid}"] or ["all"]
    _bump(state)
    return {"deleted_proxies": deleted, "left": [n["sid"] for n in members]}


# ── nodes ──
@sb_op("overview.start")
def op_start(state, args):
    nodes = list(_nodes(state)) if args.get("all") else _sids(state, args)
    reserved = [{"sid": n["sid"], "name": n["name"], "reason": f"зарезервирован цепочкой {n['reserved'].get('name', '')}"}
                for n in nodes if not n["running"] and n.get("reserved")]
    queued = 0
    for n in nodes:
        if not n["running"] and not n.get("reserved"):
            _run(n, True, state=state)
            queued += 1
    _bump(state)
    return {"queued": queued, "reserved": reserved}


def _run(n, on, state=None) -> None:
    from main_ui.sandbox.nodes import _set_running, _settings_awg_engine
    eng = _settings_awg_engine(state) if isinstance(state, dict) else "auto"
    _set_running(n, on, settings_engine=eng)
    if on and n.get("healthy"):
        n["ip_confirmed"] = True


@sb_op("overview.stop")
def op_stop(state, args):
    nodes = list(_nodes(state)) if args.get("all") else _sids(state, args)
    running = [n for n in nodes if n["running"]]
    for n in running:
        _run(n, False)
    _bump(state)
    return {"stopped": len(running)}


def _order(raw) -> float:
    try:
        val = float(str(raw).strip().replace(",", "."))
    except (TypeError, ValueError):
        raise HostError("Пожалуйста, введите корректное число (например: 0, 1, 1.5).", "bad_args")
    if val < 0:
        raise HostError("Номер порядка не может быть отрицательным (минимум 0).", "bad_args")
    return int(val) if val.is_integer() else val


@sb_op("overview.set")
def op_set(state, args):
    nodes = _sids(state, args)
    s = args.get("set")
    if not isinstance(s, dict) or not s:
        raise HostError("нечего менять", "bad_args")
    changed, refused, added, already = [], [], 0, 0
    if "order" in s:
        val = _order(s["order"])
        for n in nodes:
            n["order"] = val
            changed.append(n["sid"])
    if "name" in s:
        for n in nodes:
            n["name"] = str(s["name"] or "").strip()[:200] or f"Proxy {n['port']}"
            changed.append(n["sid"])
    if "killswitch" in s:
        for n in nodes:
            n["killswitch"] = bool(s["killswitch"])
            changed.append(n["sid"])
    if "tun_bypass" in s:                    # "Напрямую, мимо TUN" (instances.json "tun_bypass", 16.11.2026)
        for n in nodes:
            if s["tun_bypass"]:
                n["tun_bypass"] = True
            else:
                n.pop("tun_bypass", None)
            changed.append(n["sid"])
    for field in ("system_proxy", "telegram_proxy", "work_proxy", "bridge"):
        if field in s:
            for n in nodes:
                if field == "system_proxy" and not s[field] and n.get("_sp_pinned"):
                    refused.append({"sid": n["sid"], "field": field, "reason": "закреплён за SystemProfile Profile-1"})
                    continue
                n[field] = bool(s[field])
                if field == "bridge":
                    n["bridge_node"] = bool(s[field])
                changed.append(n["sid"])
    if "group" in s:
        g = s["group"] if isinstance(s["group"], dict) else {}
        gid = str(g.get("id") or "")
        if _group(state, gid) is None:
            raise HostError("нет такой группы", "not_found")
        for n in nodes:
            cur = [x for x in n.get("groups") or [] if x != gid]
            n["groups"] = cur + [gid] if g.get("member", True) else cur
            changed.append(n["sid"])
    if "add_group" in s:
        gid = str(s["add_group"] or "")
        if _group(state, gid) is None:
            raise HostError("нет такой группы", "not_found")
        for n in nodes:
            if gid in (n.get("groups") or []):
                already += 1
            else:
                n["groups"] = list(n.get("groups") or []) + [gid]
                added += 1
            changed.append(n["sid"])
    if s.get("clear_groups"):
        for n in nodes:
            n["groups"] = []
            changed.append(n["sid"])
    if "workspace" in s:
        w = s["workspace"] if isinstance(s["workspace"], dict) else {}
        _ws_set(state, nodes, str(w.get("id") or ""), bool(w.get("member", True)))
        changed.extend(n["sid"] for n in nodes)
    _bump(state)
    return {"changed": sorted(set(changed)), "refused": refused, "added": added, "already": already}


@sb_op("overview.onbridge")
def op_onbridge(state, args):
    """The service chains live in the Proxies sandbox (sandbox/proxies.py onbridge.set): one truth for both tabs."""
    from main_ui.sandbox import proxies as sp
    nodes = _sids(state, args)
    on = bool(args.get("on"))
    changed, errors = [], []
    for n in nodes:
        if n.get("bridge"):
            errors.append({"sid": n["sid"], "name": n["name"], "reason": "узел - мост"})
        elif on and n.get("proto") == "openvpn" and not n.get("onbridge_chain"):
            errors.append({"sid": n["sid"], "name": n["name"],
                           "reason": "OpenVPN не может ехать через мост цепочки"})
        elif bool(n.get("onbridge_chain")) != on:
            try:
                sp.onbridge_set(state, {"sid": n["sid"], "on": on})
            except HostError as e:
                errors.append({"sid": n["sid"], "name": n["name"], "reason": e.text})
                continue
            changed.append(n["sid"])
    _bump(state)
    return {"changed": changed, "errors": errors}


@sb_op("overview.migrate")
def op_migrate(state, args):
    from main_ui.sandbox import proxies as sp
    dry = bool(args.get("dry_run", True))
    plan = [{"sid": n["sid"], "bridge": "Proxy-3", "chain": f"On-Bridge · {n['name']}"}
            for n in _nodes(state) if n.get("on_bridge") and not n.get("bridge") and not n.get("onbridge_chain")]
    names = {n["sid"]: n["name"] for n in _nodes(state)}
    if dry:
        return {"dry_run": True, "plan": plan, "backup": "", "skip": [], "names": names, "classic": len(plan)}
    done, errors = [], []
    for p in plan:
        try:
            sp.onbridge_set(state, {"sid": p["sid"], "on": True})
            done.append(p["sid"])
        except HostError as e:
            errors.append({"sid": p["sid"], "reason": e.text})
    _bump(state)
    return {"dry_run": False, "plan": plan, "backup": "sandbox-backup.hbak", "done": done,
            "skip": [], "errors": errors, "names": names, "classic": len(plan) - len(done)}


@sb_op("overview.check_ip")
def op_check_ip(state, args):
    nodes = _sids(state, args)
    n = sum(1 for x in nodes if x["running"])
    for x in nodes:
        if x["running"]:
            x["ip_confirmed"] = True
    _bump(state)
    return {"checked": n, "skipped": len(nodes) - n}


@sb_op("overview.refresh_geo")
def op_refresh_geo(state, args):
    ws = _scope(state)
    scope = [n for n in _nodes(state) if _ws_contains(ws, n)] if ws else _nodes(state)
    return {"count": len(scope)}


@sb_op("overview.globe")
def op_globe(state, args):
    n = _find(state, str(args.get("sid") or ""))
    g = _s(state)["globe"]
    if g.get(n["sid"], [""])[0] == "checking":
        return {"started": False}
    g[n["sid"]] = ["checking", time.time()]
    _bump(state)
    return {"started": True}


@sb_op("overview.chrome")
def op_chrome(state, args):
    n = _find(state, str(args.get("sid") or ""))
    _s(state)["chrome"].append(n["sid"])
    return {"started": True}


@sb_op("overview.reorder")
def op_reorder(state, args):
    keys = [_find(state, str(s)) for s in (args.get("keys") or []) if not str(s).startswith("chain:")]
    if not keys:
        raise HostError("пустой порядок", "bad_args")
    s = _s(state)
    s["sort_default"] = False
    v = _view(state)
    _rows, shown, base, _mode = build_rows(state, v)
    proxies = list({id(n): n for n in shown}.values())
    if v["running_first"]:
        run = [k for k in keys if k["running"]]
        rest = [k for k in keys if not k["running"]]
        section = {id(k) for k in keys}
        ordered = []
        for k in base:
            if id(k) in section:
                q = run if k["running"] else rest
                if q:
                    ordered.append(q.pop(0))
        keys = ordered + run + rest
        proxies = list(base)
    proxies += [n for n in _ordered(state, _nodes(state)) if all(n is not p for p in proxies)]
    section = {id(k) for k in keys}
    queue = list(keys)
    out = [queue.pop(0) if id(p) in section and queue else p for p in proxies]
    for i, n in enumerate(out):
        n["dnd_pos"] = float(i)
    _bump(state)
    return {"sort_default": False}


@sb_op("overview.menu")
def op_menu(state, args):
    n = _find(state, str(args.get("sid") or ""))
    why = "OpenVPN не может ехать через мост цепочки" if n.get("proto") == "openvpn" and not n.get("onbridge_chain") else ""
    shows = bool(n.get("on_bridge") and not n.get("bridge")) or bool(n.get("onbridge_chain"))
    classic = bool(n.get("on_bridge") and not n.get("bridge") and not n.get("onbridge_chain"))
    apps = [{"app_sys": a["sys"], "title": f"{a['instance']} › {a['app']}", "position": sub["proxies"].index(n["sid"]) + 1}
            for a in _s(state)["apps"] for sub in a["subs"] if n["sid"] in sub["proxies"]]
    return {
        "sid": n["sid"], "name": n["name"], "killswitch": bool(n.get("killswitch")),
        "tun_bypass": bool(n.get("tun_bypass")),
        "onbridge": {"on": bool(n.get("onbridge_chain")), "disabled": bool(n.get("bridge") or why), "why": why},
        "shows_bridge": shows,
        "classic_migrate_n": sum(1 for x in _nodes(state) if x.get("on_bridge") and not x.get("bridge")
                                 and not x.get("onbridge_chain")) if classic else 0,
        "flags": [{"id": c["id"], "icon": c["icon"], "name": c["name"], "on": _in_cat(state, c["id"], n)}
                  for c in FLAG_CATS],
        "lock_reason": "закреплён за SystemProfile Profile-1" if n.get("_sp_pinned") else "",
        "groups": [{"id": g["id"], "name": g["name"], "member": g["id"] in _gids(state, n)} for g in _s(state)["groups"]],
        "workspaces": [{"id": w["id"], "name": w["name"], "member": _ws_contains(w, n)} for w in _workspaces(state)],
        "apps": apps,
        "mod_items": [{"mod": "profiles", "text": "🧩 Открыть профиль", "idx": 0}] if n.get("system_proxy") else [],
    }


@sb_op("overview.names")
def op_names(state, args):
    n = _find(state, str(args.get("sid") or ""))
    lines = [{"label": "Служебное название (неизменное)", "value": n["sid"]},
             {"label": "Название (ваше, изменяемое)", "value": n["name"]},
             {"label": "Порт", "value": f":{n['port']}"}]
    if n.get("system_proxy"):
        lines.append({"label": "SystemProfile", "value": "Profile-1"})
    return {"lines": lines, "hint": "Клик по строке - копировать. Связи - по служебному названию."}


@sb_op("overview.mod_menu")
def op_mod_menu(state, args):
    n = _find(state, str(args.get("sid") or ""))
    if int(args.get("idx", -1)) != 0 or not n.get("system_proxy"):
        raise HostError("нет такого пункта", "not_found")
    _s(state)["mod_actions"].append({"mod": "profiles", "id": "open_profile", "args": [n["port"], 0, 0]})
    return {"sent": True}


@sb_op("overview.apps")
def op_apps(state, args):
    return {"apps": [{"sys": a["sys"], "instance": a["instance"], "app": a["app"],
                      "n": sum(len(s["proxies"]) for s in a["subs"]),
                      "subs": [{"proto": _type_title(s["proto"])[0], "n": len(s["proxies"])} for s in a["subs"]]}
                     for a in _s(state)["apps"]], "installed": True}


@sb_op("overview.delete_preview")
def op_delete_preview(state, args):
    nodes = _sids(state, args)
    ws = _scope(state)
    return {"items": [_brief(n) for n in nodes],
            "locked": [{**_brief(n), "reason": "закреплён за SystemProfile Profile-1"} for n in nodes if n.get("_sp_pinned")],
            "reserved": [{**_brief(n), "reason": f"зарезервирован цепочкой {n['reserved'].get('name', '')}"}
                         for n in nodes if n.get("reserved")],
            "last": len(nodes) >= len(_nodes(state)),
            "ws": {"id": ws["id"], "name": ws["name"]} if ws else None}


def _ws_set(state, nodes, ws_id, member) -> int:
    ws = next((w for w in _workspaces(state) if w["id"] == ws_id), None)
    if ws is None:
        raise HostError("нет такого WorkSpace", "not_found")
    changed = 0
    for n in nodes:
        if member:
            ex = [x for x in n.get("workspaces_excluded") or [] if x != ws_id]
            if ws_id not in (n.get("workspaces") or []) or ex != (n.get("workspaces_excluded") or []):
                n["workspaces"] = list(n.get("workspaces") or []) + ([ws_id] if ws_id not in (n.get("workspaces") or []) else [])
                n["workspaces_excluded"] = ex
                changed += 1
        elif _ws_contains(ws, n):
            n["workspaces"] = [x for x in n.get("workspaces") or [] if x != ws_id]
            if _ws_contains(ws, n):
                n["workspaces_excluded"] = list(n.get("workspaces_excluded") or []) + [ws_id]
            changed += 1
    return changed


@sb_op("overview.ws_remove")
def op_ws_remove(state, args):
    nodes = _sids(state, args)
    ws = _scope(state)
    if ws is None:
        raise HostError("WorkSpace не открыт", "bad_args")
    n = _ws_set(state, nodes, ws["id"], False)
    _bump(state)
    return {"removed": n, "ws": {"id": ws["id"], "name": ws["name"]}}


@sb_op("overview.ws_list")
def op_ws_list(state, args):
    ws = _scope(state)
    return {"workspaces": [{"id": w["id"], "name": w["name"], "groups": list(w.get("groups") or [])}
                           for w in _workspaces(state)], "current": ws["id"] if ws else ""}


@sb_op("overview.ws_set_proxies")
def op_ws_set_proxies(state, args):
    n = _ws_set(state, _sids(state, args), str(args.get("ws") or ""), bool(args.get("member", True)))
    _bump(state)
    return {"changed": n}


@sb_op("overview.ws_set_group")
def op_ws_set_group(state, args):
    gid, ws_id = str(args.get("group") or ""), str(args.get("ws") or "")
    if _group(state, gid) is None:
        raise HostError("нет такой группы", "not_found")
    ws = next((w for w in _workspaces(state) if w["id"] == ws_id), None)
    if ws is None:
        raise HostError("нет такого WorkSpace", "not_found")
    member = bool(args.get("member", True))
    cur = list(ws.get("groups") or [])
    new = list(dict.fromkeys(cur + [gid])) if member else [g for g in cur if g != gid]
    ws["groups"] = new
    _bump(state)
    return {"changed": new != cur}


@sb_op("overview.ws_create")
def op_ws_create(state, args):
    wss = _workspaces(state)
    i = 1
    while any(w["name"] == f"WorkSpace{i}" for w in wss):
        i += 1
    ws = {"id": f"ws{len(wss) + 1}-{i}", "name": f"WorkSpace{i}", "groups": []}
    wss.append(ws)
    gid = str(args.get("add_group") or "")
    if gid:
        if _group(state, gid) is None:
            raise HostError("нет такой группы", "not_found")
        ws["groups"].append(gid)
    if args.get("add_sids"):
        _ws_set(state, _sids(state, {"sids": args["add_sids"]}), ws["id"], True)
    _bump(state)
    return {"workspace": {"id": ws["id"], "name": ws["name"]}}


# ── Watcher ──
@sb_op("watcher.state")
def op_watcher_state(state, args):
    return _watcher(state)


@sb_op("watcher.set")
def op_watcher_set(state, args):
    _s(state)["watcher"]["enabled"] = bool(args.get("enabled"))
    _bump(state)
    return _watcher(state)


@sb_op("watcher.target")
def op_watcher_target(state, args):
    key = str(args.get("key") or "")
    w = _s(state)["watcher"]
    if key != "all" and not (key.startswith("group:") and _group(state, key[6:])):
        raise HostError("неизвестная цель", "bad_args")
    if w["ar"]:
        w["ar"] = False
        cur = [k for k in w["targets"] if k != key]
        w["targets"] = ["all"] if key == "all" else ([k for k in cur if k != "all"] + [key])
    elif key == "all":
        w["targets"] = ["all"]
    elif key in w["targets"]:
        w["targets"] = [k for k in w["targets"] if k != key] or ["all"]
    else:
        w["targets"] = [k for k in w["targets"] if k != "all"] + [key]
    _bump(state)
    return _watcher(state)


@sb_op("watcher.auto_rotation")
def op_watcher_ar(state, args):
    w = _s(state)["watcher"]
    was = w["ar"]
    on = bool(args.get("on")) if "on" in args else not was
    w["ar"] = on
    out = {"outside": 0, "pool": 0}
    if on and not was and w["enabled"]:
        mem = _ar_members(state)
        always = lambda n: n.get("system_proxy") or n.get("work_proxy") or n.get("telegram_proxy") or n.get("bridge")  # noqa: E731
        outside = [n for n in _nodes(state) if n["running"] and n["sid"] not in mem and not always(n)]
        out = {"outside": len(outside), "pool": len(mem)}
    _bump(state)
    return {**_watcher(state), **out}


@sb_op("watcher.stop_outside")
def op_watcher_stop_outside(state, args):
    mem = _ar_members(state)
    always = lambda n: n.get("system_proxy") or n.get("work_proxy") or n.get("telegram_proxy") or n.get("bridge")  # noqa: E731
    outside = [n for n in _nodes(state) if n["running"] and n["sid"] not in mem and not always(n)]
    for n in outside:
        _run(n, False)
    _bump(state)
    return {"stopping": len(outside)}


# ── misc ──
@sb_op("overview.tg_link")
def op_tg_link(state, args):
    return {"url": "tg://socks?server=127.0.0.1&port=1080"}


@sb_op("overview.mod_action")
def op_mod_action(state, args):
    mod = str(args.get("mod") or "")
    if mod != "profiles":
        raise HostError(f"нет секции мода {mod}", "not_found")
    ref = str(args.get("ref") or "")
    sec = _mod_section(state)
    rec = {"mod": mod, "ref": ref, "card": args.get("card"), "text": args.get("text"), "keys": args.get("keys") or []}
    if ref.startswith("edit:"):
        import ipaddress
        text = str(args.get("text") or "").strip()
        if text:
            try:
                ipaddress.ip_address(text)
            except ValueError:
                raise HostError("Неверный IP-адрес", "bad_args")
    card = next((c for c in sec["cards"] if c["key"] == args.get("card")), None)
    if ref.startswith("button:") and card is not None:
        b = next((b for b in card["buttons"] if b["name"] == ref[7:]), None)
        if b is None:
            raise HostError("нет такой кнопки", "not_found")
        if b["action"]["kind"] == "host":
            node = next((n for n in _nodes(state) if n["port"] == b["action"]["args"][0]), None)
            return {"host": {"cmd": b["action"]["cmd"], "args": [str(x) for x in b["action"]["args"]],
                             "sid": node["sid"] if node else "", "ip": (node or {}).get("ip_shown", "")}}
    _s(state)["mod_actions"].append(rec)
    return {"sent": True}


@sb_op("overview.mod_start")
def op_mod_start(state, args):
    mod = str(args.get("mod") or "")
    if mod != "profiles":
        raise HostError(f"мод {mod} не установлен", "not_found")
    _s(state)["mods"]["profiles"]["live"] = True
    _bump(state)
    return {"started": True}
