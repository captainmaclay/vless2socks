"""host_web ops of the tabs Options (settings.*), Localization (localization.*) and of the tray (tray.*).

settings.apply goes through the same handlers as the Tk widgets (gui._build_options_tab, the tray, the header menu)
and puts the new values into the Tk variables / entries of the Options tab when it is built, so the Tk window, the
tray and the web never disagree. Validation is the Tk one (stricter where Tk had none: reconnect_intervals must have
at least one integer > 0). The whole request is validated first; one bad key - nothing is applied (bad_args).
Reply: {applied: {key: "now"|"host"|"restart"}, values, tg_port?: {state, port}}. docs/main/api_settings.md."""

from __future__ import annotations

import socket

from host_web import WebError, op
from host_web import app as shell

TG_PORT_MIN, TG_PORT_MAX = 1024, 65535
LANGS = (("en", "🇬🇧 English (По умолчанию)"), ("ru", "🇷🇺 Русский (Исходный)"))

#: key -> when it takes effect: now (read at each use), host (the host keeps it in memory: applied by its handler),
#: restart (at the next start of vless2socks)
APPLIED = {
    "window_aspect_lock": "host", "sp_pin_top": "host", "sp_chain_geo_block": "host", "proxy_start_port": "now",
    "force_port_takeover": "now", "launch_at_startup": "host", "start_minimized_tray": "restart",
    "reconnect_intervals": "now", "auto_rotation_vless_count": "now", "auto_rotation_awg_count": "now",
    "telegram_proxy_port": "host", "restart_wsl": "host", "restart_work_proxy": "host",
    "restart_system_proxy": "host", "restart_telegram_proxy": "host", "wsl_watchdog_enabled": "host",
    "language": "host", "webui_default": "now", "lean_startup": "now", "chains_bridge_reserve": "now",
    "startup_extra_reserve": "restart", "awg_engine": "now", "awg_bind_interface": "now",
}
BOOL_KEYS = ("window_aspect_lock", "sp_pin_top", "sp_chain_geo_block", "force_port_takeover", "launch_at_startup",
             "start_minimized_tray", "restart_wsl", "restart_work_proxy", "restart_system_proxy",
             "restart_telegram_proxy", "wsl_watchdog_enabled", "webui_default", "lean_startup")
RESTART_FLAG = {"restart_wsl": "wsl", "restart_work_proxy": "work", "restart_system_proxy": "system",
                "restart_telegram_proxy": "telegram"}
TRAY_KEYS = ("launch_at_startup", "start_minimized_tray", "wsl_watchdog_enabled", "restart_wsl",
             "restart_work_proxy", "restart_system_proxy", "restart_telegram_proxy")


def _sm():
    import settings_manager
    return settings_manager


def _cm():
    import chains_model
    return chains_model


def _lean_reserve():
    """chains_model.lean_reserve: spares per chain while the lean startup is on, None - off."""
    return _cm().lean_reserve(_sm().get_setting)


def _reserve_count() -> int:
    cm = _cm()
    raw = _sm().get_setting(cm.LEAN_RESERVE_KEY, cm.DEFAULT_LEAN_RESERVE)
    try:
        n = cm.DEFAULT_LEAN_RESERVE if isinstance(raw, bool) else int(raw)
    except (TypeError, ValueError):
        n = cm.DEFAULT_LEAN_RESERVE
    return max(0, min(cm.MAX_LEAN_RESERVE, n))


def autostart_supported() -> bool:
    try:
        import autostart
        return bool(autostart.is_supported())
    except Exception:                                # noqa: BLE001
        return False


def port_free(app, port: int) -> bool:
    mod = shell.gui_module(app)
    fn = getattr(mod, "is_port_free", None)
    if fn is not None:
        return bool(fn(port))
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def tg_dispatcher():
    try:
        from vless2socks import telegram_proxy
        return telegram_proxy.get_tg_dispatcher()
    except Exception:                                # noqa: BLE001
        return None


def geo_block_on(app) -> bool:
    fn = getattr(app, "_chains_geo_block_on", None)
    if fn is not None:
        try:
            return bool(fn())
        except Exception:                            # noqa: BLE001
            pass
    return _sm().get_setting("sp_chain_geo_block", True) is not False


def values(app) -> dict:
    import auto_rotation
    import subscriptions
    sm = _sm()
    flags = shell.restart_flags(app)
    return {
        "window_aspect_lock": bool(sm.get_setting("window_aspect_lock", True)),
        "sp_pin_top": bool(sm.get_setting("sp_pin_top", True)),
        "sp_chain_geo_block": geo_block_on(app),
        "proxy_start_port": subscriptions.get_start_port(),
        "force_port_takeover": bool(sm.get_setting("force_port_takeover", True)),
        "launch_at_startup": bool(sm.get_setting("launch_at_startup", False)),
        # gui reads it with default True, but DEFAULT_SETTINGS (False) is merged first: False when missing
        "start_minimized_tray": bool(sm.get_setting("start_minimized_tray", True)),
        "reconnect_intervals": str(sm.get_setting("reconnect_intervals", sm.DEFAULT_RECONNECT_INTERVALS)),
        "auto_rotation_vless_count": auto_rotation.get_count("vless"),
        "auto_rotation_awg_count": auto_rotation.get_count("awg"),
        "telegram_proxy_port": sm.get_telegram_proxy_port(),
        "restart_wsl": flags["wsl"], "restart_work_proxy": flags["work"],
        "restart_system_proxy": flags["system"], "restart_telegram_proxy": flags["telegram"],
        "wsl_watchdog_enabled": bool(sm.get_setting("wsl_watchdog_enabled", True)),
        # 15.11.2026: windows of the host and of the mods open the web view by default (no key = True); off - Tk
        "webui_default": sm.get_setting("webui_default", True) is not False,
        # 16.11.2026 lean startup: the Watcher keeps up of the chain pools only what the chains use + N spares
        "lean_startup": _lean_reserve() is not None,
        "chains_bridge_reserve": _reserve_count(),
        # extra proxies started at program start beyond the rotation model (auto_rotation.get_extra)
        "startup_extra_reserve": auto_rotation.get_extra(sm.get_setting),
        # AmneziaWG: default engine ("auto" | "mihomo" | "xray-native" | "awg-wireproxy") & direct egress interface
        "awg_engine": sm.normalize_awg_engine(sm.get_setting(sm.AWG_ENGINE_KEY, "auto")),
        "awg_bind_interface": str(sm.get_setting(sm.AWG_BIND_KEY, "") or ""),
    }


def meta() -> dict:
    import auto_rotation
    import responsive
    import subscriptions
    from i18n import t
    sm = _sm()
    layouts = []
    for lay in getattr(responsive, "LAYOUTS", ()):
        layouts.append({"key": lay.key, "title": t(lay.title_key), "w": lay.preset[0], "h": lay.preset[1]})
    try:
        from vless2socks import awg_backends
        awg_engines = awg_backends.available_backends()
        awg_engine_choices = list(awg_backends.ENGINES)
    except Exception:                                # noqa: BLE001
        awg_engines = []
        awg_engine_choices = list(sm.AWG_ENGINES)
    return {
        "start_port": {"min": subscriptions.MIN_START_PORT, "max": subscriptions.MAX_START_PORT,
                       "default": getattr(subscriptions, "DEFAULT_START_PORT", 1080)},
        "tg_port": {"min": TG_PORT_MIN, "max": TG_PORT_MAX, "default": sm.DEFAULT_TELEGRAM_PROXY_PORT},
        "chains_reserve": {"min": 0, "max": _cm().MAX_LEAN_RESERVE, "default": _cm().DEFAULT_LEAN_RESERVE},
        "extra_reserve": {"min": 0, "max": auto_rotation.MAX_EXTRA, "default": auto_rotation.DEFAULT_EXTRA},
        "rotation": {"min": 0, "max": auto_rotation.MAX_COUNT,
                     "defaults": {"vless": auto_rotation.DEFAULT_VLESS_COUNT, "awg": auto_rotation.DEFAULT_AWG_COUNT}},
        "reconnect_default": sm.DEFAULT_RECONNECT_INTERVALS,
        "autostart_supported": autostart_supported(),
        "layouts": layouts,
        "awg_engines": awg_engines,
        "awg_engine_choices": awg_engine_choices,
        "applied": dict(APPLIED),
    }


def tg_state(app) -> dict:
    d = tg_dispatcher()
    port = _sm().get_telegram_proxy_port()
    if d is None:
        return {"port": port, "listen_port": port, "running": False}
    try:
        running = bool(d.is_running()) if getattr(d, "_running", False) else False
    except Exception:                                # noqa: BLE001
        running = False
    return {"port": port, "listen_port": int(getattr(d, "listen_port", port) or port), "running": running}


def snapshot(app) -> dict:
    v = values(app)
    return {"values": v, "meta": meta(),
            "parsed": {"reconnect_intervals": _sm().parse_reconnect_intervals(v["reconnect_intervals"])},
            "tg": tg_state(app),
            # the main node + the system TUN: the setting + the direct set (the full view - settings.system_tun_get)
            "system_tun": {**_sm().get_system_tun(), "direct_set": direct_view(app)}}


# ── validation ──
def _int(v, what: str) -> int:
    if isinstance(v, bool):
        raise ValueError(what)
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        raise ValueError(what)


def validate(app, key: str, v):
    """-> the clean value; ValueError(Russian text) when bad."""
    import auto_rotation
    import subscriptions
    if key not in APPLIED:
        raise ValueError(f"неизвестный ключ {key}")
    if key in BOOL_KEYS:
        if not isinstance(v, bool):
            raise ValueError(f"{key}: нужно true/false")
        if key == "launch_at_startup" and not autostart_supported():
            raise ValueError("автозапуск не поддерживается на этой системе")
        return v
    if key == "proxy_start_port":
        txt = f"Введите число {subscriptions.MIN_START_PORT}–{subscriptions.MAX_START_PORT}"
        if isinstance(v, bool):
            raise ValueError(txt)
        try:
            return subscriptions.parse_start_port(v)
        except ValueError:
            raise ValueError(txt)
    if key == "telegram_proxy_port":
        p = _int(v, f"Введите порт {TG_PORT_MIN}–{TG_PORT_MAX}")
        if not TG_PORT_MIN <= p <= TG_PORT_MAX:
            raise ValueError(f"Введите порт {TG_PORT_MIN}–{TG_PORT_MAX}")
        d = tg_dispatcher()
        listen = int(getattr(d, "listen_port", 0) or 0) if d is not None else 0
        if p != listen and p != _sm().get_telegram_proxy_port() and not port_free(app, p):
            raise ValueError(f"Порт {p} занят")
        return p
    if key == "reconnect_intervals":
        if not isinstance(v, str):
            raise ValueError("интервалы - строка чисел через запятую")
        txt = v.strip()
        if not any(p.strip().isdigit() and int(p.strip()) > 0 for p in txt.split(",")):
            raise ValueError("Нужно хотя бы одно целое число секунд больше 0")
        return txt
    if key in ("auto_rotation_vless_count", "auto_rotation_awg_count"):
        n = _int(v, f"Введите целое число 0–{auto_rotation.MAX_COUNT}")
        return auto_rotation.clamp_count(n, 0)
    if key == "chains_bridge_reserve":
        n = _int(v, f"Введите целое число 0–{_cm().MAX_LEAN_RESERVE}")
        return max(0, min(_cm().MAX_LEAN_RESERVE, n))
    if key == "startup_extra_reserve":
        n = _int(v, f"Введите целое число 0–{auto_rotation.MAX_EXTRA}")
        return max(0, min(auto_rotation.MAX_EXTRA, n))
    if key == "language":
        if v not in dict(LANGS):
            raise ValueError(f"неизвестный язык {v}")
        return v
    if key == "awg_engine":
        if not isinstance(v, str):
            raise ValueError("движок AmneziaWG: auto, mihomo, xray-native или awg-wireproxy")
        val = v.strip().lower()
        if val not in _sm().AWG_ENGINES:
            raise ValueError("движок AmneziaWG: auto, mihomo, xray-native или awg-wireproxy")
        return val
    if key == "awg_bind_interface":
        if not isinstance(v, str):
            raise ValueError("интерфейс AmneziaWG должен быть строкой")
        val = v.strip()
        if len(val) > 128 or "\n" in val or "\r" in val:
            raise ValueError("некорректное имя интерфейса AmneziaWG")
        return val
    raise ValueError(f"неизвестный ключ {key}")


# ── Tk sync helpers ──
def _set_var(app, name: str, value) -> None:
    var = getattr(app, name, None)
    if var is None:
        return
    try:
        var.set(value)
    except Exception:                                # noqa: BLE001 - a destroyed tab
        pass


def _set_entry(app, name: str, text: str) -> None:
    e = getattr(app, name, None)
    if e is None:
        return
    try:
        if e.winfo_exists():
            e.delete(0, "end")
            e.insert(0, text)
    except Exception:                                # noqa: BLE001
        pass


def _apply_one(app, key: str, v, out: dict) -> None:
    import auto_rotation
    import subscriptions
    sm = _sm()
    if key == "window_aspect_lock":                       # Options O1: checkbox + wm_aspect at once
        sm.set_setting("window_aspect_lock", v)
        _set_var(app, "aspect_lock_var", v)
        if hasattr(app, "_apply_aspect_lock"):
            app._apply_aspect_lock(v)
    elif key == "sp_pin_top":                             # O2: _on_pin_top_toggled reads the Tk variable
        if getattr(app, "sp_pin_top_var", None) is not None:
            _set_var(app, "sp_pin_top_var", v)
            app._on_pin_top_toggled()
        else:
            sm.set_setting("sp_pin_top", v)
            app._log(f"🖼 [View] SystemProfile pinned on top: {'on' if v else 'off'}")
            if hasattr(app, "refresh_overview"):
                app.refresh_overview()
    elif key == "sp_chain_geo_block":                     # O3b: the warning was asked by the web (confirm_geo_off)
        _set_var(app, "chains_geo_block_var", v)
        if getattr(app, "chains_geo_block_var", None) is None and hasattr(app, "_chains_geo_block_on"):
            # no Tk variable: the handler toggles the current state - only call it when it changes
            if geo_block_on(app) != v:
                app._on_chains_geo_block_toggled(ask=lambda: True)
        else:
            app._on_chains_geo_block_toggled(ask=lambda: True)
    elif key == "proxy_start_port":                       # O4
        subscriptions.set_start_port(v)
        _set_var(app, "start_port_var", str(v))
    elif key == "force_port_takeover":                    # O5
        sm.set_setting("force_port_takeover", v)
        _set_var(app, "force_port_var", v)
    elif key == "launch_at_startup":                      # O6: settings + HKCU Run (autostart.set_enabled)
        app._set_launch_at_startup(v)
    elif key == "start_minimized_tray":                   # O7
        app._set_start_minimized_tray(v)
    elif key == "reconnect_intervals":                    # O8
        sm.set_setting("reconnect_intervals", v)
        _set_entry(app, "intervals_entry", v)
    elif key in ("auto_rotation_vless_count", "auto_rotation_awg_count"):   # O9
        kind = "vless" if "vless" in key else "awg"
        n = auto_rotation.set_count(kind, v)
        spin = (getattr(app, "auto_rotation_spins", None) or {}).get(kind)
        if spin is not None:
            try:
                spin.delete(0, "end")
                spin.insert(0, str(n))
            except Exception:                         # noqa: BLE001
                pass
    elif key == "telegram_proxy_port":                    # O10: apply_telegram_port moves the dispatcher
        _set_entry(app, "tg_port_entry", str(v))
        d = tg_dispatcher()
        same = d is not None and int(getattr(d, "listen_port", 0) or 0) == v and sm.get_telegram_proxy_port() == v
        ok = app.apply_telegram_port(v)
        out["tg_port"] = {"state": "applied" if same else ("applying" if ok else "failed"), "port": v}
    elif key in RESTART_FLAG:
        shell.set_restart_flags(app, {RESTART_FLAG[key]: v})
    elif key == "wsl_watchdog_enabled":                   # tray "Сторож WSL"
        sm.set_setting("wsl_watchdog_enabled", v)
        wd = getattr(app, "wsl_watchdog", None)
        if wd is not None:
            wd.set_enabled(v)
        shell.refresh_tray(app)
    elif key == "webui_default":                          # read by the host at each window open (host_web.launch)
        sm.set_setting("webui_default", v)
        _set_var(app, "webui_default_var", v)
        app._log(f"🌐 [View] new interface by default: {'on' if v else 'off (Tk)'}")
    elif key in ("lean_startup", "chains_bridge_reserve"):   # read by the Watcher at each tick (chain_nodes)
        sm.set_setting(key, v)
        app._log(f"⟳ [Watcher] lean startup: " + (f"on, {_reserve_count()} spare(s) per chain" if _lean_reserve()
                                                   is not None else "off (every chain pool member is kept up)"))
        if hasattr(app, "watcher_refresh"):
            app.watcher_refresh()
    elif key == "startup_extra_reserve":                  # read at the next program start (watcher_initial_start)
        sm.set_setting(key, v)
        app._log(f"⟳ [Watcher] startup reserve beyond the model "
                 f"{auto_rotation.get_count('vless')}+{auto_rotation.get_count('awg')}: {v} proxy(ies)"
                 " - from the next start")
    elif key == "language":
        set_language(app, v)
    elif key == "awg_engine":
        sm.set_setting(sm.AWG_ENGINE_KEY, v)
        app._log(f"🛡 [AmneziaWG] движок по умолчанию: {v}")
    elif key == "awg_bind_interface":
        sm.set_setting(sm.AWG_BIND_KEY, v)
        app._log(f"🛡 [AmneziaWG] интерфейс выхода: {v or 'по умолчанию (таблица маршрутов)'}")


def apply(app, vals: dict, confirm_geo_off: bool = False) -> dict:
    if not isinstance(vals, dict) or not vals:
        raise WebError("нет значений", "bad_args")
    clean = {}
    for k, v in vals.items():
        try:
            clean[k] = validate(app, k, v)
        except ValueError as e:
            raise WebError(str(e), "bad_args")
    if clean.get("sp_chain_geo_block") is False and geo_block_on(app) and not confirm_geo_off:
        raise WebError("Цепочкам узлов SystemProfile будет разрешено ходить через мосты и звенья с российскими и "
                       "белорусскими IP. Трафик профилей (Claude и другие) сможет идти через эти страны. "
                       "Выключить защиту?", "confirm")
    out: dict = {}
    applied = {}
    for k, v in clean.items():
        _apply_one(app, k, v, out)
        applied[k] = APPLIED[k]
    res = snapshot(app)
    res["applied"] = applied
    res.update(out)
    return res


def set_language(app, lang: str) -> None:
    from i18n import get_current_language
    if lang == get_current_language():
        return
    _set_var(app, "lang_var", lang)
    app._apply_language(lang)


# ── settings.* ──
@op("settings.get")
def settings_get(app, args: dict) -> dict:
    shell.ensure_log(app)
    return snapshot(app)


@op("settings.apply")
def settings_apply(app, args: dict) -> dict:
    """{values: {key: value}, confirm_geo_off?: bool}"""
    shell.ensure_log(app)
    return apply(app, args.get("values"), bool(args.get("confirm_geo_off")))


@op("settings.reset")
def settings_reset(app, args: dict) -> dict:
    key = str(args.get("key") or "")
    sm = _sm()
    if key == "reconnect_intervals":
        return apply(app, {key: sm.DEFAULT_RECONNECT_INTERVALS})
    if key == "telegram_proxy_port":
        return apply(app, {key: sm.DEFAULT_TELEGRAM_PROXY_PORT})
    raise WebError(f"нельзя сбросить {key}", "bad_args")


@op("settings.tg_link", tk=False)
def settings_tg_link(app, args: dict) -> dict:
    from vless2socks import telegram_proxy
    return {"url": telegram_proxy.build_tg_socks_url(port=_sm().get_telegram_proxy_port())}


@op("settings.onbridge_plan")
def onbridge_plan(app, args: dict) -> dict:
    """The move of the classic On-Bridge proxies to their service chains: the plan only (no secrets in it)."""
    d = app._onbridge_migrate(dry_run=True)
    return {"plan": d.get("plan", []), "chain": d.get("chain", 0), "skip": d.get("skip", 0)}


@op("settings.onbridge_migrate")
def onbridge_migrate(app, args: dict) -> dict:
    """The move itself (backup of instances.json + settings.json first; nothing restarted)."""
    if args.get("confirm") is not True:
        raise WebError("нужно подтверждение переноса", "bad_args")
    shell.ensure_log(app)
    d = app._onbridge_migrate()
    if not d.get("ok"):
        raise WebError(str(d.get("error") or "перенос не удался"))
    d.pop("ok", None)
    return d


# ── settings.system_tun_*: the main node + the system TUN, the direct set (build/system_tun_brief.md) ──
# The direct set "Главный узел - прямые" goes through the facade of the core system_tun_direct
# (build/system_tun_direct_api.md): every reply here has "direct_set" = system_tun_direct.view(app).
SYSTEM_TUN_FIELDS = (
    "enabled", "port", "tun_name",
    "main2_enabled", "port2", "tun_slot", "chains_slot",
    "mode", "entry_sets", "exit_sets",
    "mode2", "entry_sets2", "exit_sets2",
)


def _std():
    import system_tun_direct
    return system_tun_direct


def _tun_nodes(app) -> list:
    """NODE_LIST-like rows of the proxies (system_tun_direct.nodes_of)."""
    return _std().nodes_of(app)


def direct_view(app) -> dict:
    """system_tun_direct.view(app): {nodes: [{sid, name, host, port, mode: "auto"|"manual", ok, ms, checked}],
    probing, checked, alive, warning, error}. The facade failed (a broken store) - the empty view with the error
    text, so that the settings page still opens."""
    try:
        return _std().view(app)
    except Exception as e:                           # noqa: BLE001
        return {"nodes": [], "probing": False, "checked": None, "alive": 0, "warning": "",
                "error": f"набор прямых недоступен: {e}"}


def _direct_call(app, fn, sid: str = "") -> dict:
    """One call of the facade system_tun_direct; its errors -> WebError with a Russian text (KeyError - the proxy
    is not in the set: not_found; ValueError - bad_args; anything else - the text of the failure)."""
    try:
        return fn()
    except KeyError:
        raise WebError(f"узла {sid} нет в наборе прямых", "not_found")
    except ValueError as e:
        raise WebError(str(e), "bad_args")
    except Exception as e:                           # noqa: BLE001
        raise WebError(f"набор прямых: {e}")


def _tun_tick(app) -> None:
    """Let the host follow the change at once (the chain, the bindings, the TUN, runtime/system_tun.json)."""
    fn = getattr(app, "_system_tun_tick", None)
    if fn is not None:
        try:
            fn()
        except Exception as e:                       # noqa: BLE001
            app._log(f"⚠️ [System TUN] {e}")


def system_tun_snapshot(app, view: dict | None = None) -> dict:
    """The setting + the main node + the direct set "Главный узел - прямые" + the probe (docs: MODS_CONTRACT.md
    "System TUN"): {enabled, port, tun_name, port_min, port_max, chain, current, state, problem, warning,
    direct_set: {nodes: [{sid, name, host, port, mode, ok, ms, checked}], probing, checked, alive, warning, error},
    probe: {running, reason, started, at, next, asked, alive, error, net},
    candidates: [{sid, name, host, port, ok}]}. `view` - a direct set view already taken from the facade."""
    sm, cm, std = _sm(), _cm(), _std()
    setting = sm.get_system_tun()
    if view is None:
        view = direct_view(app)
    nodes = _tun_nodes(app)
    data = cm.load()
    ctl = std.prober_of(app)
    st = ctl.state() if ctl is not None else {}
    chain = cm.system_tun_chain(data)
    cur = None
    if chain and chain.get("hops"):
        sid = str(chain["hops"][0].get("ref") or "")
        node = next((n for n in nodes if n["sid"] == sid), None)
        cur = {"sid": sid, "name": str((node or {}).get("name") or sid),
               "running": bool((node or {}).get("running"))}
    problem = cm.system_tun_problem(data, nodes) if setting["enabled"] else ""
    active_slot = 2 if (setting.get("main2_enabled") and setting.get("tun_slot") == 2) else 1
    active_mode = setting.get("mode2") if active_slot == 2 else setting.get("mode", "manual")
    if setting["enabled"] and active_mode == "manual" and not view["nodes"] and (view["probing"] or st.get("running")):
        state = "probing"                              # the first probe is still looking for direct nodes
    elif not setting["enabled"]:
        state = "off"
    else:
        state = "problem" if problem else "on"
    try:
        cands = std.candidates(app)
    except Exception:                                # noqa: BLE001
        cands = []
    mode_info = cm.system_tun_mode_info(data, nodes, setting, slot=1)
    mode_info2 = cm.system_tun_mode_info(data, nodes, setting, slot=2)
    return {**setting, "port_min": sm.SYSTEM_TUN_PORT_MIN, "port_max": sm.SYSTEM_TUN_PORT_MAX,
            "chain": (chain or {}).get("id"), "current": cur, "state": state,
            "problem": problem, "warning": view["warning"] if setting["enabled"] and not problem else "",
            "mode_info": mode_info, "mode_info2": mode_info2,
            "direct_set": view,
            "probe": {"running": bool(st.get("running")), "reason": str(st.get("run_reason") or st.get("reason") or ""),
                      "started": st.get("started"), "at": st.get("at"), "next": st.get("next"),
                      "asked": int(st.get("asked") or 0), "alive": int(st.get("alive") or 0),
                      "error": str(st.get("error") or ""), "net": list(st.get("net") or [])},
            "candidates": cands}


def _edit_chains(app, fn) -> None:
    """Change settings "chains" through `fn(data, nodes)` (ValueError / KeyError -> WebError), store it merged, tell
    the mods and let the host follow."""
    cm = _cm()
    nodes = _tun_nodes(app)
    import copy
    data = cm.load()
    base = copy.deepcopy(data)
    try:
        changed = fn(data, nodes)
    except KeyError as e:
        raise WebError(f"нет такого объекта: {e.args[0] if e.args else ''}", "not_found")
    except ValueError as e:
        raise WebError(str(e), "bad_args")
    if changed is not False:
        cm.save_merged(base, data)
        note = getattr(app, "_system_tun_notify_mods", None)
        if note is not None:
            note()
    _tun_tick(app)


def system_tun_set(app, vals: dict) -> dict:
    """{enabled?, port?, tun_name?, main2_enabled?, port2?, tun_slot?, chains_slot?, mode?, entry_sets?, exit_sets?,
    mode2?, entry_sets2?, exit_sets2?}: ports are checked (settings_manager.system_tun_port_problem) - "conflict";
    ensures slot 1 and (when main2_enabled or already created) slot 2 main node chains."""
    sm, cm = _sm(), _cm()
    if not isinstance(vals, dict) or not vals or any(k not in SYSTEM_TUN_FIELDS for k in vals):
        raise WebError(f"ключи: {', '.join(SYSTEM_TUN_FIELDS)}", "bad_args")
    cur = sm.get_system_tun()
    port = vals.get("port")
    if port is not None:
        if isinstance(port, bool) or not str(port).strip().isdigit():
            raise WebError(f"Введите порт {sm.SYSTEM_TUN_PORT_MIN}-{sm.SYSTEM_TUN_PORT_MAX}", "bad_args")
        port = int(str(port).strip())
        if port == cur["port"]:
            port = None
    port2 = vals.get("port2")
    if port2 is not None:
        if isinstance(port2, bool) or not str(port2).strip().isdigit():
            raise WebError(f"Введите порт {sm.SYSTEM_TUN_PORT_MIN}-{sm.SYSTEM_TUN_PORT_MAX}", "bad_args")
        port2 = int(str(port2).strip())
        if port2 == cur["port2"]:
            port2 = None
    nodes = _tun_nodes(app)
    node_ports = [n["port"] for n in nodes if n.get("port")]
    if port is not None:
        why = sm.system_tun_port_problem(port, node_ports=node_ports,
                                         is_free=lambda p: port_free(app, p), current=cur["port"], slot=1)
        if why:
            raise WebError(why, "conflict" if "занят" in why else "bad_args")
    if port2 is not None:
        eff_p1 = port if port is not None else cur["port"]
        if port2 == eff_p1:
            raise WebError("Порт Главного узла 2 совпадает с портом Главного узла 1", "conflict")
        why = sm.system_tun_port_problem(port2, node_ports=node_ports,
                                         is_free=lambda p: port_free(app, p), current=cur["port2"], slot=2)
        if why:
            raise WebError(why, "conflict" if "занят" in why else "bad_args")
    try:
        new = sm.set_system_tun(
            enabled=vals.get("enabled"),
            port=port,
            tun_name=vals.get("tun_name"),
            main2_enabled=vals.get("main2_enabled"),
            port2=port2,
            tun_slot=vals.get("tun_slot"),
            chains_slot=vals.get("chains_slot"),
            mode=vals.get("mode"),
            entry_sets=vals.get("entry_sets"),
            exit_sets=vals.get("exit_sets"),
            mode2=vals.get("mode2"),
            entry_sets2=vals.get("entry_sets2"),
            exit_sets2=vals.get("exit_sets2"),
            is_free=lambda p: port_free(app, p),
            node_ports=node_ports,
        )
    except ValueError as e:
        raise WebError(str(e), "bad_args")
    if new != cur:
        app._log(f"🛡 [System TUN] настройка: {'вкл' if new['enabled'] else 'выкл'}, сокет :{new['port']}, "
                 f"адаптер {new['tun_name']}, режим {new.get('mode', 'manual')}")

    slot1_want_reserves = (
        new.get("mode") == "dual_awg"
        and (
            (new.get("enabled") and ("enabled" in vals or "mode" in vals or not cur.get("enabled")))
            or ("mode" in vals)
        )
    )
    slot2_want_reserves = (
        new.get("mode2") == "dual_awg"
        and (
            (new.get("main2_enabled") and ("main2_enabled" in vals or "mode2" in vals or not cur.get("main2_enabled")))
            or ("mode2" in vals)
        )
    )
    want_reserves = bool(slot1_want_reserves or slot2_want_reserves)
    if want_reserves:
        if sm.get_setting(cm.PARALLEL_NODES_KEY, True) is False:
            sm.set_setting(cm.PARALLEL_NODES_KEY, True)
        raw2 = sm.get_setting(cm.RESERVE2_KEY, None)
        stored2 = dict(raw2) if isinstance(raw2, dict) else {}
        if stored2.get("enabled") is not True:
            stored2["enabled"] = True
            stored2.setdefault("default_all", False)
            sm.set_setting(cm.RESERVE2_KEY, stored2)

    def _sync_chains(data, nd):
        ch_rsv = False
        if want_reserves and hasattr(cm, "ensure_main_reserves"):
            ch_rsv = cm.ensure_main_reserves(
                data, nd, set_setting=sm.set_setting, get=sm.get_setting,
            ) or ch_rsv
            if hasattr(cm, "release_reserve_extra_awg"):
                ch_rsv = cm.release_reserve_extra_awg(data, nd) or ch_rsv
        _, ch1 = cm.ensure_system_tun_chain(
            data, nd, port=new["port"], enabled=new["enabled"], slot=1,
            mode=new.get("mode", "manual"),
            entry_sets=new.get("entry_sets") or [],
            exit_sets=new.get("exit_sets") or [],
        )
        ch2 = False
        if new.get("main2_enabled") or cm.system_tun_chain(data, slot=2) is not None:
            _, ch2 = cm.ensure_system_tun_chain(
                data, nd, port=new.get("port2", 1889), enabled=bool(new.get("main2_enabled")),
                create=bool(new.get("main2_enabled")), slot=2,
                mode=new.get("mode2", "manual"),
                entry_sets=new.get("entry_sets2") or [],
                exit_sets=new.get("exit_sets2") or [],
            )
        if want_reserves:
            for k in cm.RESERVE_SLOTS:
                rc = cm.reserve_chain(data, k)
                if rc is not None:
                    ch_rsv = cm.apply_reserve_mode(data, rc, nd, slot=k) or ch_rsv
        return ch_rsv or ch1 or ch2

    _edit_chains(app, _sync_chains)
    return system_tun_snapshot(app)


@op("settings.system_tun_get")
def system_tun_get(app, args: dict) -> dict:
    return system_tun_snapshot(app)


@op("settings.system_tun_set")
def system_tun_put(app, args: dict) -> dict:
    """{values: {enabled?, port?, tun_name?}} (or the fields at the top level)."""
    shell.ensure_log(app)
    vals = args.get("values") if isinstance(args.get("values"), dict) else \
        {k: args[k] for k in SYSTEM_TUN_FIELDS if k in args}
    return system_tun_set(app, vals)


@op("settings.system_tun_direct_refresh")
def system_tun_direct_refresh(app, args: dict) -> dict:
    """"Обновить прямые": system_tun_direct.refresh - the direct probe starts now in the background (also while the
    option is off; one is running - no second one). The reply has direct_set.probing = true ("started" - the same
    flag); the result - in the next settings.system_tun_get. No probe module / no host hook - "unsupported"."""
    shell.ensure_log(app)
    std = _std()
    if std.prober_of(app) is None or getattr(app, "system_tun_reprobe", None) is None:
        raise WebError("проба недоступна", "unsupported")
    view = _direct_call(app, lambda: std.refresh(app))
    return dict(system_tun_snapshot(app, view), started=bool(view["probing"]))


@op("settings.system_tun_direct_add")
def system_tun_direct_add(app, args: dict) -> dict:
    """{sid}: a VLESS proxy joins the direct set by hand (a re-probe never removes it)."""
    shell.ensure_log(app)
    sid = str(args.get("sid") or "")
    if not sid:
        raise WebError("не указан узел (sid)", "bad_args")
    return system_tun_snapshot(app, _direct_call(app, lambda: _std().add(app, sid), sid))


@op("settings.system_tun_direct_remove")
def system_tun_direct_remove(app, args: dict) -> dict:
    """{sid}: the proxy leaves the direct set (an auto one comes back when a later probe finds it alive)."""
    shell.ensure_log(app)
    sid = str(args.get("sid") or "")
    if not sid:
        raise WebError("не указан узел (sid)", "bad_args")
    return system_tun_snapshot(app, _direct_call(app, lambda: _std().remove(app, sid), sid))


@op("settings.system_tun_bypass")
def system_tun_bypass(app, args: dict) -> dict:
    """{chain, on}: "Напрямую, мимо TUN" of a chain (chains_model.set_tun_bypass; the main node - refused)."""
    shell.ensure_log(app)
    cid, on = str(args.get("chain") or ""), args.get("on")
    if not isinstance(on, bool):
        raise WebError("on: нужно true/false", "bad_args")
    cm = _cm()
    _edit_chains(app, lambda data, nd: bool(cm.set_tun_bypass(data, cid, on)))
    return system_tun_snapshot(app)


def _schedule_tun_tick(app) -> None:
    """Run _system_tun_tick immediately on the main thread (via after(0, ...) on Tk loop, else direct call)."""
    if not callable(getattr(app, "_system_tun_tick", None)):
        return
    after = getattr(app, "after", None)
    if callable(after) and getattr(app, "tk", None) is not None:
        try:
            after(0, lambda: _tun_tick(app))
            return
        except Exception:                            # noqa: BLE001
            pass
    _tun_tick(app)


@op("settings.system_tun_retry")
def system_tun_retry(app, args: dict) -> dict:
    """{enable?: bool, clear_node_bypass?: list[str], force_tick?: bool, urgent_sids?: list[str]}:
    Optionally enables System TUN, clears per-node tun_bypass flags, resets TUN retry block & rebind cooldowns,
    and schedules/runs _system_tun_tick immediately."""
    shell.ensure_log(app)
    sm = _sm()
    enable = args.get("enable")
    if enable is not None and not isinstance(enable, bool):
        raise WebError("enable: нужно true/false", "bad_args")
    force_tick = args.get("force_tick", True)
    if not isinstance(force_tick, bool):
        raise WebError("force_tick: нужно true/false", "bad_args")
    clear_raw = args.get("clear_node_bypass")
    if clear_raw is not None and not isinstance(clear_raw, (list, tuple)):
        raise WebError("clear_node_bypass: нужен список sid", "bad_args")
    clear_sids = [str(s).strip() for s in (clear_raw or []) if str(s or "").strip()]
    urgent_raw = args.get("urgent_sids")
    if urgent_raw is not None and not isinstance(urgent_raw, (list, tuple)):
        raise WebError("urgent_sids: нужен список sid", "bad_args")
    urgent_sids = [str(s).strip() for s in (urgent_raw or []) if str(s or "").strip()]

    cleared_bypass: list[str] = []
    if clear_sids:
        clear_fn = getattr(app, "clear_node_tun_bypass", None)
        if callable(clear_fn):
            cleared_bypass = list(clear_fn(clear_sids) or [])
        else:
            want = set(clear_sids)
            for inst in list(getattr(app, "instances", None) or []):
                cfg = getattr(inst, "cfg", None)
                if isinstance(cfg, dict) and str(cfg.get("sid") or "") in want and cfg.get("tun_bypass") is True:
                    cfg.pop("tun_bypass", None)
                    cleared_bypass.append(str(cfg["sid"]))
            if cleared_bypass and callable(getattr(app, "save_all", None)):
                app.save_all()

    just_enabled = False
    if enable is True and not sm.get_system_tun()["enabled"]:
        system_tun_set(app, {"enabled": True})
        just_enabled = True

    retry_fn = getattr(app, "system_tun_retry", None)
    if callable(retry_fn):
        retry_fn()
    else:
        app._system_tun_tries = 0
        app._system_tun_start_blocked = ""
        app._system_tun_check_at = -1e9

    combined = list(dict.fromkeys(urgent_sids + cleared_bypass))
    rebind_targets = None if (just_enabled or not combined) else combined
    rebind_fn = getattr(app, "system_tun_force_rebind", None)
    if callable(rebind_fn):
        rebind_fn(rebind_targets)
    else:
        want_rb = None if rebind_targets is None else set(rebind_targets)
        for inst in list(getattr(app, "instances", None) or []):
            cfg = getattr(inst, "cfg", None)
            sid = str(cfg.get("sid") or "") if isinstance(cfg, dict) else ""
            if want_rb is None or sid in want_rb:
                inst._system_tun_restart_at = -1e9

    if force_tick:
        _schedule_tun_tick(app)

    snap = system_tun_snapshot(app)
    return {
        "ok": True,
        "enabled": bool(snap.get("enabled")),
        "retried": True,
        "cleared_bypass": cleared_bypass,
        "system_tun": snap,
    }


# ── localization.* ──
@op("localization.get")
def localization_get(app, args: dict) -> dict:
    from i18n import get_current_language
    return {"lang": get_current_language(), "languages": [{"code": c, "label": lb} for c, lb in LANGS]}


@op("localization.set")
def localization_set(app, args: dict) -> dict:
    """The app language (Tk window, tray, mods' rows); the SPA texts stay Russian (SPEC 2.11)."""
    lang = str(args.get("lang") or "")
    if lang not in dict(LANGS):
        raise WebError(f"неизвестный язык {lang}", "bad_args")
    shell.ensure_log(app)
    set_language(app, lang)
    return localization_get(app, {})


# ── tray.* ──
def tray_items(app) -> list:
    from i18n import t
    v = values(app)
    mods = []
    for m in getattr(app, "_mods", None) or []:
        try:
            from i18n import get_current_language
            title = m.title(get_current_language())
        except Exception:                            # noqa: BLE001
            title = getattr(m, "id", "")
        mods.append({"id": f"mod:{m.id}", "text": f"{getattr(m, 'icon', '')} {title}".strip(), "enabled": True,
                     "visible": True})
    wd = shell.watchdog_state(app)
    return [
        {"id": "show", "text": t("tray_show"), "enabled": True, "visible": True, "default": True},
        {"id": "mods", "text": f"🎛 {t('tray_mods')}", "enabled": True, "visible": bool(mods), "children": mods},
        {"id": "launch_at_startup", "text": f"🚀 {t('tray_launch_at_startup')}", "checked": v["launch_at_startup"],
         "enabled": autostart_supported(), "visible": True},
        {"id": "start_minimized_tray", "text": f"📥 {t('tray_start_minimized')}",
         "checked": v["start_minimized_tray"], "enabled": True, "visible": True},
        {"id": "restart_services", "text": f"🔄 {t('btn_restart_services')}", "enabled": not shell.services_busy(app),
         "visible": True},
        {"id": "restart_telegram", "text": f"✈️ {t('lbl_restart_telegram_proxy')}",
         "enabled": not shell.services_busy(app), "visible": True},
        {"id": "wsl_watchdog", "text": f"🐧 {t('lbl_wsl_watchdog')}: {wd['text']}",
         "checked": v["wsl_watchdog_enabled"], "enabled": True, "visible": True},
        {"id": "rs", "text": f"⚙️ {t('restart_menu_title')}", "enabled": True, "visible": True, "children": [
            {"id": "rs_wsl", "text": f"🐧 {t('lbl_restart_wsl')}", "checked": v["restart_wsl"], "enabled": True,
             "visible": True},
            {"id": "rs_work", "text": f"💼 {t('lbl_restart_work_proxy')}", "checked": v["restart_work_proxy"],
             "enabled": True, "visible": True},
            {"id": "rs_system", "text": f"⚙️ {t('lbl_restart_system_proxy')}", "checked": v["restart_system_proxy"],
             "enabled": True, "visible": True},
            {"id": "rs_telegram", "text": f"✈️ {t('lbl_restart_telegram_proxy')}",
             "checked": v["restart_telegram_proxy"], "enabled": True, "visible": True},
        ]},
        {"id": "exit", "text": t("tray_exit"), "enabled": True, "visible": True, "danger": True},
    ]


@op("tray.get")
def tray_get(app, args: dict) -> dict:
    return dict(shell.tray_icon(app), supported=shell.tray_supported(app), items=tray_items(app),
                values={k: values(app)[k] for k in TRAY_KEYS})


@op("tray.set")
def tray_set(app, args: dict) -> dict:
    vals = args.get("values")
    if not isinstance(vals, dict) or not vals or any(k not in TRAY_KEYS for k in vals):
        raise WebError(f"ключи трея: {', '.join(TRAY_KEYS)}", "bad_args")
    shell.ensure_log(app)
    res = apply(app, vals)
    return dict(tray_get(app, {}), applied=res["applied"])


@op("tray.action")
def tray_action(app, args: dict) -> dict:
    """show | restart_services | restart_telegram | mod:<id>. Exit - app.exit (danger, token)."""
    aid = str(args.get("id") or "")
    shell.ensure_log(app)
    if aid == "show":
        return shell.show(app, {})
    if aid == "restart_services":
        return shell.services_restart(app, {})
    if aid == "restart_telegram":
        return shell.services_restart(app, {"only": "telegram"})
    if aid.startswith("mod:"):
        mid = aid[4:]
        if not any(getattr(m, "id", None) == mid for m in getattr(app, "_mods", None) or []):
            raise WebError(f"нет включённого мода {mid}", "not_found")
        app.open_mod(mid)
        return {"opened": mid}
    if aid == "exit":
        raise WebError("выход - через app.exit с подтверждением", "bad_args")
    raise WebError(f"неизвестный пункт {aid}", "bad_args")
