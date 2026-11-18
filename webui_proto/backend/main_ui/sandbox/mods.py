"""Sandbox of the Моды tab: three demo mods (chains, apps, profiles - texts as their manifests), demo applications
and a demo profiles section. Same op names / reply shapes as host_web/mods.py. Nothing is started, no port is
touched: "open" only marks the mod running in memory."""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import json

from main_ui.sandbox import sb_op

ORDER_KEY = "mods_tab_order"
FOLDER = r"C:\vless2socks\mods"

MODS = [
    {"id": "apps", "icon": "📦", "version": "1.0.0", "api": 2, "control_port": 10197, "service": True,
     "carries_traffic": True, "autostart_setting": None,
     "name": {"ru": "Приложения", "en": "Applications"},
     "description": {"ru": "TUN для приложений: трафик выбранных программ (TCP и UDP) идёт через группы прокси с "
                           "резервом по порядку; Watcher сам поднимает и переподнимает TUN.",
                     "en": "TUN for applications: the traffic of the chosen programs (TCP and UDP) goes through "
                           "proxy groups with fallback in order; the Watcher brings the TUN up and keeps it up."}},
    {"id": "chains", "icon": "⛓", "version": "1.0.0", "api": 2, "control_port": 10196, "service": True,
     "carries_traffic": True, "autostart_setting": None,
     "name": {"ru": "Цепочки", "en": "Chains"},
     "description": {"ru": "Цепочки прокси: ПК -> bridge1 -> ... -> выход -> интернет. Своя локальная пара "
                           "SOCKS5/HTTP у каждой цепочки, глобус и пинг у каждого звена, выходной IP; Watcher "
                           "держит нужные цепочки поднятыми.",
                     "en": "Proxy chains: PC -> bridge1 -> ... -> exit -> Internet. Every chain has its own local "
                           "SOCKS5/HTTP pair, a globe and a ping per hop, the exit IP; the Watcher keeps the chains "
                           "in use up."}},
    {"id": "profiles", "icon": "🧩", "version": "1.0.0", "api": 2, "control_port": 10198, "service": True,
     "carries_traffic": False, "autostart_setting": "profiles_console_autostart",
     "name": {"ru": "Профиль", "en": "Profile"},
     "description": {"ru": "Пульт профилей: отдельное компактное окно с профилями SystemProfile - CLI, GUI, "
                           "WSL-CLI и Chrome каждого профиля в один клик.",
                     "en": "Profiles console: a separate compact window with the SystemProfiles - CLI, GUI, "
                           "WSL-CLI and Chrome of each profile in one click."}},
]

APPS = {"instances": [
    {"id": "i1", "name": "Приложение1", "apps": [
        {"sys": "discord", "name": "Discord", "exe": "Discord.exe", "subs": [
            {"proto": "vless", "proxies": ["Proxy-1", "Proxy-2"], "auto": True},
            {"proto": "wireguard", "proxies": ["Proxy-4"], "auto": False}]},
        {"sys": "telegram", "name": "Telegram", "exe": "Telegram.exe", "subs": [
            {"proto": "vless", "proxies": ["Proxy-2"], "auto": True}]}]}]}
PROTO_TITLES = {"vless": "VLESS", "wireguard": "WireGuard", "amneziawg": "AmneziaWG", "socks5": "SOCKS5"}


def _section() -> dict:
    """A demo push of the profiles mod as mod_cards.parse returns it."""
    def card(key, name, port, email):
        return {"key": key, "order_text": key, "order_action": None, "name": name, "rename_action":
                {"kind": "mod", "id": "rename", "args": [key]}, "node_port": port, "node_label": "SystemProxy",
                "no_node_text": "не привязан",
                "badges": [{"text": email, "color": "muted", "action": None, "edit": None},
                           {"text": "IP: —", "color": "muted", "action": None,
                            "edit": {"value": "", "action": {"kind": "mod", "id": "set_ip", "args": [key]},
                                     "validate": "ip"}}],
                "buttons": [{"text": "CLI", "short": None, "name": "cli", "enabled": True, "style": "control",
                             "action": {"kind": "mod", "id": "cli", "args": [key]}}],
                "select": key, "context_action": None}
    return {"key": "sys:profile", "icon": "🧩", "name": "SystemProfile", "count_text": "2",
            "button": {"text": "+ Профиль", "short": None, "name": "create", "enabled": True, "style": "accent",
                       "action": {"kind": "mod", "id": "create", "args": []}},
            "hint": None, "hint_always": False,
            "cards": [card("1", "Profile-1", 1081, "a@example.com"), card("2", "Profile-2", None, "b@example.com")],
            "topology": None, "reorder_action": {"kind": "mod", "id": "reorder", "args": []},
            "bulk_actions": [{"text": "🗑", "short": None, "name": "delete", "enabled": True, "style": "control",
                              "action": {"kind": "mod", "id": "bulk_delete", "args": []}, "min_selected": 2}]}


def seed() -> dict:
    return {
        "mods": copy.deepcopy(MODS),
        "settings": {ORDER_KEY: ["mod:chains", "mod:apps", "mod:profiles"], "profiles_console_autostart": True,
                     "mods_disabled": []},
        "runtime": {"chains": {"running": True, "code_stale": False, "cards_live": False},
                    "apps": {"running": True, "code_stale": True, "cards_live": False},
                    "profiles": {"running": False, "code_stale": False, "cards_live": False}},
        "opened": [], "actions": [],
        "apps": copy.deepcopy(APPS),
        "section": _section(), "section_saved_at": 1763100000.0,
    }


def _err(text: str, code: str = ""):
    from main_ui.ctx import HostError
    return HostError(text, code)


def _st(state) -> dict:
    return state["mods"]


def _title(m: dict, lang: str) -> str:
    for k in (lang, "en", "ru"):
        if m["name"].get(k):
            return m["name"][k]
    return m["id"]


def _about(m: dict, lang: str) -> str:
    for k in (lang, "en", "ru"):
        if m["description"].get(k):
            return m["description"][k]
    return ""


def _enabled(s: dict, mid: str) -> bool:
    return mid not in (s["settings"].get("mods_disabled") or [])


def _order(s: dict) -> list:
    ids = [m["id"] for m in s["mods"]]
    out = []
    for k in s["settings"].get(ORDER_KEY) or []:
        k = str(k)
        mid = "profiles" if k == "profile" else (k[4:] if k.startswith("mod:") else k)
        if mid in ids and mid not in out:
            out.append(mid)
    return out + [i for i in sorted(ids) if i not in out]


def _auto(s: dict, m: dict):
    key = m.get("autostart_setting")
    return None if not key else {"key": key, "value": bool(s["settings"].get(key, True))}


def _lang(state: dict) -> str:
    """The app language (localization.set, sandbox/settings.py) - as host_web/mods.py _lang()."""
    return str((state.get("settings") or {}).get("lang") or "ru")


def _rev(s: dict, lang: str = "ru") -> str:
    doc = {"order": _order(s), "en": sorted(m["id"] for m in s["mods"] if _enabled(s, m["id"])),
           "auto": {m["id"]: _auto(s, m) for m in s["mods"]}, "lang": lang}
    return hashlib.md5(json.dumps(doc, sort_keys=True).encode()).hexdigest()[:12]


def _find(s: dict, mid: str) -> dict:
    m = next((x for x in s["mods"] if x["id"] == mid), None)
    if m is None:
        raise _err(f"мод {mid} не установлен", "not_found")
    return m


def _mod(s: dict, m: dict, lang: str) -> dict:
    rt = s["runtime"].get(m["id"], {})
    cards = None
    if m["id"] == "profiles":
        cards = {"live": bool(rt.get("cards_live")), "saved_at": s["section_saved_at"], "section_key": "sys:profile"}
    return {"id": m["id"], "icon": m["icon"], "title": _title(m, lang), "about": _about(m, lang),
            "name": dict(m["name"]), "description": dict(m["description"]), "version": m["version"], "api": m["api"],
            "control_port": m["control_port"], "service": m["service"], "carries_traffic": m["carries_traffic"],
            "enabled": _enabled(s, m["id"]), "autostart": _auto(s, m),
            "running": rt.get("running"), "code_stale": rt.get("code_stale"),
            "version_stamp": "1763100000" if rt.get("running") else None, "code_stamp": "1763100500",
            "cards": cards, "tags_live": bool(rt.get("cards_live")), "web": m["id"] in ("chains", "profiles", "apps")}


@sb_op("mods.list")
def mods_list(state, args):
    s = _st(state)
    lang = str(args.get("lang") or _lang(state))
    by = {m["id"]: m for m in s["mods"]}
    order = _order(s)
    return {"mods": [_mod(s, by[i], lang) for i in order], "order": order, "folder": FOLDER, "lang": lang,
            "rev": _rev(s, _lang(state))}


@sb_op("mods.state")
def mods_state(state, args):
    s = _st(state)
    ids = args.get("ids")
    out = []
    for m in s["mods"]:
        if ids and m["id"] not in ids:
            continue
        d = _mod(s, m, "ru")
        out.append({"id": m["id"], "running": d["running"], "code_stale": d["code_stale"],
                    "version_stamp": d["version_stamp"], "code_stamp": d["code_stamp"],
                    "cards_live": bool(d["cards"] and d["cards"]["live"]), "tags_live": d["tags_live"]})
    return {"mods": out, "rev": _rev(s, _lang(state))}


@sb_op("mods.open")
def mods_open(state, args):
    s = _st(state)
    m = _find(s, str(args["id"]))
    if not _enabled(s, m["id"]):
        raise _err(f"{_title(m, _lang(state))} выключен", "disabled")
    s["opened"].append({"id": m["id"], "focus": args.get("focus") or ""})
    s["runtime"].setdefault(m["id"], {})["running"] = True          # "started" - in memory only
    return {"started": True, "id": m["id"]}


@sb_op("mods.window")
def mods_window(state, args):
    """The profiles window (app_window --app profiles): nothing opens in the sandbox - recorded, mock."""
    s = _st(state)
    m = _find(s, str(args["id"]))
    if m["id"] != "profiles":
        raise _err(f"у мода {m['id']} нет отдельного окна", "unsupported")
    if not _enabled(s, m["id"]):
        raise _err(f"{_title(m, _lang(state))} выключен", "disabled")
    s.setdefault("windows", []).append(m["id"])
    return {"started": True, "mock": True, "id": m["id"]}


@sb_op("mods.set_order")
def mods_set_order(state, args):
    s = _st(state)
    order = args.get("order")
    if not isinstance(order, list):
        raise _err("order: список id", "bad_args")
    ids = {m["id"] for m in s["mods"]}
    bad = [x for x in order if x not in ids]
    if bad:
        raise _err(f"нет таких модов: {', '.join(map(str, bad))}", "bad_args")
    clean = list(dict.fromkeys(order))
    rest = [i for i in _order(s) if i not in clean]
    s["settings"][ORDER_KEY] = [f"mod:{i}" for i in clean + rest]
    return {"order": clean + rest}


@sb_op("mods.set_autostart")
def mods_set_autostart(state, args):
    s = _st(state)
    m = _find(s, str(args["id"]))
    if not m.get("autostart_setting"):
        raise _err(f"у мода {m['id']} нет автозапуска", "not_found")
    on = args.get("on")
    if not isinstance(on, bool):
        raise _err("on: true или false", "bad_args")
    s["settings"][m["autostart_setting"]] = on
    return {"key": m["autostart_setting"], "value": on}


@sb_op("mods.watchdog")
def mods_watchdog(state, args):
    return {"on": _st(state)["settings"].get("mods_watchdog", True) is not False}


@sb_op("mods.set_watchdog")
def mods_set_watchdog(state, args):
    """As host_web: saved; on -> every enabled service mod that is not running is "started" (in memory)."""
    s = _st(state)
    on = args.get("on")
    if not isinstance(on, bool):
        raise _err("on: true или false", "bad_args")
    s["settings"]["mods_watchdog"] = on
    if on:
        for m in s["mods"]:
            rt = s["runtime"].get(m["id"])
            if m.get("service") and m.get("control_port") and _enabled(s, m["id"]) and rt is not None:
                rt["running"] = True
    return {"on": on, "kicked": on}


_HOST_CMDS = {"node.copy_ip", "node.bridge_setup", "node.show", "view.section"}


@sb_op("mods.action")
def mods_action(state, args):
    s = _st(state)
    m = _find(s, str(args["id"]))
    act = args.get("action")
    if not isinstance(act, dict) or act.get("kind") not in ("mod", "host"):
        raise _err("action: unknown kind", "bad_args")
    a = list(act.get("args") or [])
    text = args.get("text")
    if text is not None:
        text = str(text).strip()
        if args.get("validate") == "ip" and text:
            try:
                ipaddress.ip_address(text)
            except ValueError:
                raise _err("Это не IP-адрес.", "bad_args")
        a.append(text)
    if act["kind"] == "mod":
        if not act.get("id"):
            raise _err("action: mod action needs a non-empty 'id'", "bad_args")
        if args.get("section"):
            a += [str(k) for k in args.get("keys") or []]
        s["actions"].append({"mod": m["id"], "card": args.get("card"), "id": act["id"], "args": a})
        return {"delivered": "queued" if _enabled(s, m["id"]) else "disabled"}
    cmd = act.get("cmd")
    if cmd not in _HOST_CMDS:
        raise _err(f"action: unknown host command {cmd!r}", "bad_args")
    if cmd == "view.section":
        return {"navigate": {"tab": "overview", "section": str(a[0])}}
    node = next((n for n in state.get("nodes", []) if str(n.get("port")) == str(a[0])), None)
    if node is None:
        raise _err(f"нет узла на порту {a[0]}", "not_found")
    if cmd == "node.copy_ip":
        return {"ip": node.get("ip_shown") or node.get("ip") or "", "sid": node["sid"]}
    nav = {"tab": "proxies", "sid": node["sid"], "port": node["port"]}
    if cmd == "node.bridge_setup":
        nav["dialog"] = "bridge_setup"
    return {"navigate": nav}


def _memberships(s: dict) -> dict:
    out: dict = {}
    for inst in s["apps"]["instances"]:
        for app in inst["apps"]:
            for sub in app["subs"]:
                for pos, sid in enumerate(sub["proxies"], 1):
                    pt = PROTO_TITLES.get(sub["proto"], sub["proto"])
                    out.setdefault(sid, []).append({
                        "app_sys": app["sys"], "title": f"{inst['name']} › {app['name']} · {pt}", "position": pos,
                        "instance": inst["name"], "app": app["name"], "proto": sub["proto"],
                        "sub_sys": f"{app['sys']}.{sub['proto']}"})
    return out


@sb_op("mods.apps_memberships")
def mods_apps_memberships(state, args):
    found = _memberships(_st(state))
    sid = args.get("sid")
    if sid:
        return {"sid": str(sid), "memberships": found.get(str(sid), [])}
    return {"by_sid": found}


@sb_op("mods.apps_summary")
def mods_apps_summary(state, args):
    out = []
    for inst in _st(state)["apps"]["instances"]:
        for app in inst["apps"]:
            subs = [{"proto": x["proto"], "proto_title": PROTO_TITLES.get(x["proto"], x["proto"]),
                     "n": len(x["proxies"])} for x in app["subs"]]
            out.append({"instance": inst["name"], "app": app["name"], "sys": app["sys"],
                        "n": sum(x["n"] for x in subs), "subs": subs})
    return {"apps": out}


@sb_op("mods.sections")
def mods_sections(state, args):
    s = _st(state)
    sec = s["section"]
    key = args.get("key")
    if key and key != sec["key"]:
        return {"sections": []}
    return {"sections": [{"mod": "profiles", "live": bool(s["runtime"]["profiles"].get("cards_live")),
                          "saved_at": s["section_saved_at"], "enabled": _enabled(s, "profiles"),
                          "section": copy.deepcopy(sec), "rev": 1}]}


@sb_op("mods.sandbox_set")
def mods_sandbox_set(state, args):
    """Sandbox only (e2e / demo): {id, running?, code_stale?, cards_live?, enabled?}."""
    s = _st(state)
    m = _find(s, str(args["id"]))
    rt = s["runtime"].setdefault(m["id"], {})
    for k in ("running", "code_stale", "cards_live"):
        if k in args:
            rt[k] = args[k]
    if "enabled" in args:
        dis = [x for x in s["settings"].get("mods_disabled") or [] if x != m["id"]]
        if not args["enabled"]:
            dis.append(m["id"])
        s["settings"]["mods_disabled"] = dis
    return {"id": m["id"], "runtime": dict(rt), "enabled": _enabled(s, m["id"])}
