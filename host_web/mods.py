"""host_web: the Моды tab of the main window web UI (docs/main/req_mods.md, api_mods.md).

The Tk tab is thin (gui.py _create_mods_row / _build_mod_page): a row of the enabled mods, a page per mod
(icon, title, about, version, "Открыть", the autostart checkbox) and a click = open the mod's window. The web
shows the same plus a read-only status (running / newer code waits) - no restart, no enable / disable.

Ops (one logic with Tk - the app's own methods are called where Tk has them):
    mods.list            {probe?}            -> {mods:[MOD], order:[id], folder, lang}
    mods.state           {ids?}              -> {mods:[{id, running, code_stale, cards_live, tags_live}], rev}
    mods.open            {id, focus?}        -> {started:true}   (app.show_mod_tk: the Tk window of the mod, always)
    mods.window          {id}                -> {started, id}   (app.open_mod_window: the mod's OWN web window -
                                                                  "profiles" = app_window --app profiles, + the mod
                                                                  started in the background; 15.11.2026)
    mods.set_order       {order:[id]}        -> {order}          (settings mods_tab_order, the Tk row reordered)
    mods.set_autostart   {id, on}            -> {key, value}     (settings <autostart_setting>, the Tk checkbox)
    mods.watchdog        {}                  -> {on}             (settings mods_watchdog: Моды -> ⚙ "watcher")
    mods.set_watchdog    {on}                -> {on, kicked}     (on -> the host's ServiceWatch starts the stopped
                                                                  service mods now, in a background thread)
    mods.action          {id, action, card?, text?, validate?, keys?, pointer?, section?}
                                             -> {delivered} | {navigate} | {ip}   (as gui._mod_card_action)
    mods.apps_memberships {sid?}             -> {memberships:[...]} | {by_sid:{sid:[...]}}
    mods.apps_summary    {}                  -> {apps:[...]}
    mods.sections        {key?}              -> {sections:[{mod, live, saved_at, enabled, section}]}
PING / VERSION go to the mods' control ports from the IPC thread (tk=False), never from the Tk thread.
"""

from __future__ import annotations

import concurrent.futures as _cf
import hashlib
import ipaddress
import json
from typing import Optional

import mod_host
import settings_manager
from host_web import WebError, op

ORDER_KEY = "mods_tab_order"          # = gui.MODS_TAB_ORDER_KEY ("mod:<id>" items; old "profile" understood)
WEB_SECTIONS = {"chains", "profiles", "apps"}             # mods with a built-in web section of the shell (#/mods/<id>)
PING_TIMEOUT_S = 2.0                  # 17.11.2026: 0.5 s showed a live mod busy with 40 probe threads as stopped


def _lang() -> str:
    try:
        from i18n import get_current_language
        return str(get_current_language() or "ru")
    except Exception:
        return "ru"


def _t(key: str, default: str, **kw) -> str:
    try:
        from i18n import t
        s = t(key, **kw)
        return s if s and s != key else default
    except Exception:
        return default


def installed(app) -> list:
    """Every installed (valid) mod, enabled or not - the host's own list (read once at its start, as Tk)."""
    fn = getattr(app, "_installed_mods", None)
    if fn is not None:
        return list(fn())
    return list(mod_host.discover())


def _installed_mod(app, mod_id: str):
    return next((m for m in installed(app) if m.id == mod_id), None)


def enabled(app, m) -> bool:
    """Enabled for the host: in its row of tabs (app._mods, fixed at start) - what Tk opens; no row - settings."""
    mods = getattr(app, "_mods", None)
    if mods is not None:
        return any(x.id == m.id for x in mods)
    return mod_host.is_enabled(m)


def saved_order(mods: list) -> list:
    """Ids in the saved order (settings mods_tab_order; "profile" = old key of "profiles"), then the rest by id."""
    raw = settings_manager.get_setting(ORDER_KEY) or []
    ids = [m.id for m in mods]
    out: list = []
    if isinstance(raw, list):
        for key in raw:
            k = str(key)
            mid = "profiles" if k == "profile" else (k[4:] if k.startswith("mod:") else k)
            if mid in ids and mid not in out:
                out.append(mid)
    return out + [i for i in sorted(ids) if i not in out]


#: 19.11.2026 (CPU): mods.state (the web view polls it every 3 s) walks every *.py of every mod for code_stamp; the
#: stamp is remembered per mod folder this long there (mods.list / explicit calls always walk the folder)
CODE_STAMP_TTL_S = 15.0
_stamp_cache: dict = {}


def _code_stamp(m, cached: bool) -> str:
    import time
    key = str(getattr(m, "dir", "") or "")
    now = time.monotonic()
    got = _stamp_cache.get(key) if cached else None
    if got is not None and now - got[0] < CODE_STAMP_TTL_S:
        return got[1]
    stamp = mod_host.code_stamp(m)
    _stamp_cache[key] = (now, stamp)
    return stamp


def probe(m, cached: bool = False) -> dict:
    """{running, version_stamp, code_stamp, code_stale}: PING / VERSION on the mod's port. No port -> None values.
    Blocks up to ~2 * PING_TIMEOUT_S: never on the Tk thread."""
    if not m.control_port:
        return {"running": None, "version_stamp": None, "code_stamp": None, "code_stale": None}
    up = mod_host.send_control(m, "PING", timeout=PING_TIMEOUT_S) == "OK"
    if not up:
        return {"running": False, "version_stamp": None, "code_stamp": None, "code_stale": False}
    ver = mod_host.send_control(m, "VERSION", timeout=PING_TIMEOUT_S)
    stamp = _code_stamp(m, cached)
    stale = (not mod_host._inside_bundle(m)) and ver is not None and ver != stamp
    return {"running": True, "version_stamp": ver, "code_stamp": stamp, "code_stale": bool(stale)}


def _probe_all(mods: list, cached: bool = False) -> dict:
    if not mods:
        return {}
    with _cf.ThreadPoolExecutor(max_workers=min(8, len(mods)), thread_name_prefix="web-mods-ping") as ex:
        futs = {m.id: ex.submit(probe, m, cached) for m in mods}
        out = {}
        for mid, f in futs.items():
            try:
                out[mid] = f.result(timeout=3.0)
            except Exception:
                out[mid] = {"running": None, "version_stamp": None, "code_stamp": None, "code_stale": None}
        return out


def _cards(app, mod_id: str) -> Optional[dict]:
    """Liveness of the mod's Overview section (CardsStore): {live, saved_at, section_key}; None - never pushed."""
    store_fn = getattr(app, "_mod_cards_store", None)
    if store_fn is None:
        return None
    try:
        store = store_fn()
        cached = store.cached(mod_id)
        live = store.live(mod_id) is not None
    except Exception:
        return None
    if cached is None and not live:
        return None
    data, at = cached if cached else (None, None)
    key = None
    try:
        key = data["section"]["key"] if data else None
    except (KeyError, TypeError):
        pass
    return {"live": live, "saved_at": at, "section_key": key}


def _tags_live(app, mod_id: str) -> bool:
    fn = getattr(app, "_node_tags_store", None)
    if fn is None:
        return False
    try:
        return bool(fn().live(mod_id))
    except Exception:
        return False


def _autostart(m) -> Optional[dict]:
    if not m.autostart_setting:
        return None
    return {"key": m.autostart_setting, "value": bool(settings_manager.get_setting(m.autostart_setting, True))}


def mod_dict(app, m, lang: str, st: Optional[dict] = None) -> dict:
    st = st or {}
    cards = _cards(app, m.id)
    return {
        "id": m.id, "icon": m.icon, "title": m.title(lang), "about": m.about(lang),
        "name": dict(m.name), "description": dict(m.description), "version": m.version, "api": m.api,
        "control_port": m.control_port, "service": bool(m.service), "carries_traffic": bool(m.carries_traffic),
        "enabled": enabled(app, m), "autostart": _autostart(m),
        "running": st.get("running"), "code_stale": st.get("code_stale"),
        "version_stamp": st.get("version_stamp"), "code_stamp": st.get("code_stamp"),
        "cards": cards, "tags_live": _tags_live(app, m.id), "web": m.id in WEB_SECTIONS,
    }


def _rev(app, mods: list) -> str:
    """Fingerprint of what the page shows apart from the runtime status: order, enabled, autostart values and the
    app language (titles / about texts follow it: a language change in Tk or the web -> SSE mods.changed)."""
    doc = {"order": saved_order(mods), "en": sorted(m.id for m in mods if enabled(app, m)),
           "auto": {m.id: _autostart(m) for m in mods}, "lang": _lang()}
    return hashlib.md5(json.dumps(doc, sort_keys=True, default=str).encode()).hexdigest()[:12]


@op("mods.list", tk=False)
def mods_list(app, args: dict) -> dict:
    mods = installed(app)
    lang = str(args.get("lang") or _lang())
    st = _probe_all(mods) if args.get("probe", True) else {}
    by_id = {m.id: m for m in mods}
    order = saved_order(mods)
    try:
        folder = str(mod_host.mods_dirs()[0])
    except Exception:
        folder = ""
    return {"mods": [mod_dict(app, by_id[i], lang, st.get(i)) for i in order], "order": order,
            "folder": folder, "lang": lang, "rev": _rev(app, mods)}


@op("mods.state", tk=False)
def mods_state(app, args: dict) -> dict:
    """Light state for the SSE poller (and GET /mods/{id}/status)."""
    mods = installed(app)
    ids = args.get("ids")
    pick = [m for m in mods if not ids or m.id in ids]
    st = _probe_all(pick, cached=True)
    out = []
    for m in pick:
        s = st.get(m.id) or {}
        c = _cards(app, m.id)
        out.append({"id": m.id, "running": s.get("running"), "code_stale": s.get("code_stale"),
                    "version_stamp": s.get("version_stamp"), "code_stamp": s.get("code_stamp"),
                    "cards_live": bool(c and c["live"]), "tags_live": _tags_live(app, m.id)})
    return {"mods": out, "rev": _rev(app, mods)}


def _need(app, mod_id: str, must_be_enabled: bool = True):
    m = _installed_mod(app, mod_id)
    if m is None:
        raise WebError(f"мод {mod_id} не установлен", "not_found")
    if must_be_enabled and not enabled(app, m):
        raise WebError(f"{m.title(_lang())} выключен", "disabled")
    return m


@op("mods.open")
def mods_open(app, args: dict) -> dict:
    """The same as a click on the mod's tab in Tk (app.open_mod), with FOCUS <arg> as the badges / menus do
    (open_apps_mod / open_chains_mod: FOCUS retried while the mod comes up). Work runs in the host's background."""
    mod_id = str(args["id"])
    focus = str(args.get("focus") or "").strip()
    if focus and (len(focus) > 200 or any(c in focus for c in "\r\n")):
        raise WebError("bad focus", "bad_args")
    m = _need(app, mod_id)
    if hasattr(app, "show_mod_tk"):                  # always the mod's Tk window, whatever "webui_default" (SPEC 15)
        app.show_mod_tk(m.id, focus)
    elif focus and mod_id == getattr(app, "APPS_MOD_ID", "apps") and hasattr(app, "open_apps_mod"):
        app.open_apps_mod(focus)
    elif focus and mod_id == getattr(app, "CHAINS_MOD_ID", "chains") and hasattr(app, "open_chains_mod"):
        app.open_chains_mod(focus)
    elif hasattr(app, "open_mod"):
        app.open_mod(m.id)
    else:
        raise WebError("хост не умеет открывать моды", "unsupported")
    return {"started": True, "id": m.id}


@op("mods.window")
def mods_window(app, args: dict) -> dict:
    """The mod's own compact web window (host_web/launch.window_app; only "profiles" has one): as the tray / the Tk
    "Открыть" with "webui_default" - app.open_mod_window (the window + the mod in the background)."""
    from host_web import launch as web_launch
    mod_id = str(args["id"])
    m = _need(app, mod_id)
    if web_launch.window_app(m.id) is None:
        raise WebError(f"у мода {m.id} нет отдельного окна", "unsupported")
    if hasattr(app, "open_mod_window"):
        started = bool(app.open_mod_window(m.id))
    else:
        started, _msg = web_launch.open_main_webui(app, None, window=web_launch.window_app(m.id))
    return {"started": bool(started), "id": m.id}


@op("mods.set_order")
def mods_set_order(app, args: dict) -> dict:
    order = args.get("order")
    if not isinstance(order, list) or not all(isinstance(x, str) for x in order):
        raise WebError("order: список id", "bad_args")
    mods = installed(app)
    ids = {m.id for m in mods}
    bad = [x for x in order if x not in ids]
    if bad:
        raise WebError(f"нет таких модов: {', '.join(bad)}", "bad_args")
    clean = list(dict.fromkeys(order))
    rest = [i for i in saved_order(mods) if i not in clean]
    names = [f"mod:{i}" for i in clean + rest]
    settings_manager.set_setting(ORDER_KEY, names)
    _apply_tk_order(app)
    try:
        app._log("🗂 [GUI] tab order (web): " + ", ".join(names))
    except Exception:
        pass
    return {"order": clean + rest}


def _apply_tk_order(app) -> None:
    """The Tk row follows at once (gui._restore_tab_order with the saved key) - nothing else is rebuilt."""
    nb, keys, fn = (getattr(app, "mods_notebook", None), getattr(app, "_mods_tab_keys", None),
                    getattr(app, "_restore_tab_order", None))
    if nb is None or not keys or fn is None:
        return
    try:
        fn(nb, keys, ORDER_KEY)
    except Exception:
        pass


@op("mods.set_autostart")
def mods_set_autostart(app, args: dict) -> dict:
    m = _need(app, str(args["id"]), must_be_enabled=False)
    if not m.autostart_setting:
        raise WebError(f"у мода {m.id} нет автозапуска", "not_found")
    on = args.get("on")
    if not isinstance(on, bool):
        raise WebError("on: true или false", "bad_args")
    settings_manager.set_setting(m.autostart_setting, on)
    var = (getattr(app, "__dict__", {}).get("_mod_autostart_vars") or {}).get(m.id)
    if var is not None:                        # the Tk checkbox shows the new value too
        try:
            var.set(on)
        except Exception:
            pass
    return {"key": m.autostart_setting, "value": on}


@op("mods.watchdog", tk=False)
def mods_watchdog(app, args: dict) -> dict:
    """The "Автозапуск остановленных модов (watcher)" switch of Моды -> ⚙ (settings mods_watchdog, default on)."""
    return {"on": mod_host.watchdog_on()}


@op("mods.set_watchdog", tk=False)
def mods_set_watchdog(app, args: dict) -> dict:
    """Saves settings mods_watchdog; on -> app._service_watch.kick() in a daemon thread (PING + --background
    starts block) - every enabled service mod that does not answer is started now, not after WATCH_MISSES rounds."""
    on = args.get("on")
    if not isinstance(on, bool):
        raise WebError("on: true или false", "bad_args")
    settings_manager.set_setting(mod_host.WATCHDOG_KEY, on)
    watch = getattr(app, "__dict__", {}).get("_service_watch")
    kicked = False
    if on and watch is not None and hasattr(watch, "kick"):
        import threading
        threading.Thread(target=watch.kick, daemon=True, name="mod-watch-kick").start()
        kicked = True
    try:
        app._log(f"🎛 [Mods] watcher (web): {'on' if on else 'off'}")
    except Exception:
        pass
    return {"on": on, "kicked": kicked}


@op("mods.action")
def mods_action(app, args: dict) -> dict:
    """A click / inline edit / bulk action of a mod's card (gui._mod_card_action / _mod_section_action):
    kind "mod" -> ACTION {card, id, args} to the mod in the host's background (PING, started when needed, sent once:
    app._mod_send_action -> _mod_deliver); kind "host" -> what the web does itself (navigate / the IP to copy)."""
    import mod_cards
    m = _need(app, str(args["id"]), must_be_enabled=False)
    try:
        kind, name, a = mod_cards.check_action(args.get("action"))
    except mod_cards.CardsError as e:
        raise WebError(str(e), "bad_args")
    card = args.get("card")
    card = None if card is None else str(card)
    text = args.get("text")
    if text is not None:
        text = str(text).strip()
        if args.get("validate") == "ip" and text:
            try:
                ipaddress.ip_address(text)
            except ValueError:
                raise WebError(_t("sp_err_bad_ip", "Это не IP-адрес."), "bad_args")
        a = a + [text]
    if kind == "mod":
        if args.get("section"):
            keys = args.get("keys") or []
            if not isinstance(keys, list):
                raise WebError("keys: список", "bad_args")
            a = a + [str(k) for k in keys]
        else:
            ptr = args.get("pointer")
            if isinstance(ptr, (list, tuple)) and len(ptr) == 2:
                a = a + [int(ptr[0]), int(ptr[1])]
        app._mod_send_action(m.id, card, name, a)      # a disabled mod: _mod_deliver logs + tray, sends nothing
        return {"delivered": "queued" if mod_host.is_enabled(m) else "disabled"}
    return _host_action(app, name, a)


def _host_action(app, cmd: str, a: list) -> dict:
    if cmd == "view.section":
        return {"navigate": {"tab": "overview", "section": str(a[0])}}
    try:
        port = int(a[0])
    except (TypeError, ValueError):
        raise WebError(f"плохой порт {a[0]!r}", "bad_args")
    inst = app._node_by_port(port) if hasattr(app, "_node_by_port") else None
    if inst is None:
        raise WebError(f"нет узла на порту {port}", "not_found")
    sid = inst.cfg.get("sid", "")
    if cmd == "node.copy_ip":
        try:
            ip = inst.ip_view()["ip"]
        except Exception:
            ip = ""
        return {"ip": ip or "", "sid": sid}
    if cmd == "node.show":
        return {"navigate": {"tab": "proxies", "sid": sid, "port": port}}
    if cmd == "node.bridge_setup":
        return {"navigate": {"tab": "proxies", "sid": sid, "port": port, "dialog": "bridge_setup"}}
    raise WebError(f"неизвестная команда {cmd}", "bad_args")


# ── applications (apps_model): the "📦 Приложения ›" menu of a proxy card, the category menu ──
def _apps_data(app) -> dict:
    fn = getattr(app, "_apps_data", None)
    if fn is not None:
        return fn()
    import apps_model
    try:
        return apps_model.load()
    except Exception:
        return apps_model.empty()


def _membership(x) -> dict:
    return {"app_sys": x.app_sys, "title": x.title, "position": x.position, "instance": x.instance_name,
            "app": x.app_name, "proto": x.proto, "sub_sys": x.sub_sys}


@op("mods.apps_memberships", tk=False)
def mods_apps_memberships(app, args: dict) -> dict:
    import apps_model
    found = apps_model.memberships(_apps_data(app))
    sid = args.get("sid")
    if sid:
        return {"sid": str(sid), "memberships": [_membership(x) for x in found.get(str(sid), [])]}
    return {"by_sid": {s: [_membership(x) for x in lst] for s, lst in found.items()}}


@op("mods.apps_summary", tk=False)
def mods_apps_summary(app, args: dict) -> dict:
    import apps_model
    data = _apps_data(app)
    out = []
    for inst in data.get("instances", []):
        for a in inst.get("apps", []):
            subs = [{"proto": s.get("proto", ""), "proto_title": apps_model.proto_title(s.get("proto", "")),
                     "n": len(s.get("proxies", []))} for s in a.get("subs", [])]
            out.append({"instance": inst.get("name", ""), "app": a.get("name", ""), "sys": a.get("sys", ""),
                        "n": sum(s["n"] for s in subs), "subs": subs})
    return {"apps": out}


@op("mods.sections", tk=False)
def mods_sections(app, args: dict) -> dict:
    """The mods' Overview sections (gui._mod_sections: the live push, else the cached one) for the web Overview."""
    key = args.get("key")
    fn = getattr(app, "_mod_sections", None)
    rows = fn(str(key) if key else None) if fn is not None else []
    return {"sections": [{"mod": m.id, "live": bool(live), "saved_at": at, "enabled": enabled(app, m),
                          "section": data["section"], "rev": data.get("rev", 0)} for m, data, live, at in rows]}
