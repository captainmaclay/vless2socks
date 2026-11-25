"""Sandbox of the Options / Localization / tray ops (host_web/settings.py): settings in memory, the Telegram port
"moves" in ~1 s, busy ports are mocked, autostart never touches the registry. Same op names and reply shapes."""

from __future__ import annotations

import copy
import time

from main_ui.ctx import HostError
from main_ui.sandbox import sb_op
from main_ui.sandbox import app as shell

START_MIN, START_MAX, START_DEF = 1024, 55535, 1080
TG_MIN, TG_MAX, TG_DEF = 1024, 65535, 9910
ROT_MAX = 200
RESERVE_MAX, RESERVE_DEF = 10, 1
EXTRA_MAX, EXTRA_DEF = 50, 0                         # auto_rotation.MAX_EXTRA / DEFAULT_EXTRA                     # chains_model.MAX_LEAN_RESERVE / DEFAULT_LEAN_RESERVE
RECONNECT_DEFAULT = "10, 15, 30, 60, 120, 180, 30"
BUSY_PORTS = {9000, 9050, 9150}
TG_MOVE_S = 1.0
LANGS = (("en", "🇬🇧 English (По умолчанию)"), ("ru", "🇷🇺 Русский (Исходный)"))
MODS = [{"id": "chains", "icon": "⛓", "title": "Цепочки"}, {"id": "apps", "icon": "🧩", "title": "Приложения"},
        {"id": "profiles", "icon": "👤", "title": "Пульт профилей"}]

APPLIED = {
    "window_aspect_lock": "host", "sp_pin_top": "host", "sp_chain_geo_block": "host", "proxy_start_port": "now",
    "force_port_takeover": "now", "launch_at_startup": "host", "start_minimized_tray": "restart",
    "reconnect_intervals": "now", "auto_rotation_vless_count": "now", "auto_rotation_awg_count": "now",
    "telegram_proxy_port": "host", "restart_wsl": "host", "restart_work_proxy": "host",
    "restart_system_proxy": "host", "restart_telegram_proxy": "host", "wsl_watchdog_enabled": "host",
    "language": "host", "webui_default": "now", "lean_startup": "now", "chains_bridge_reserve": "now",
    "startup_extra_reserve": "restart", "awg_engine": "now", "awg_bind_interface": "now",
}
AWG_ENGINE_CHOICES = ("auto", "mihomo", "xray-native", "awg-wireproxy")
AWG_ENGINES_META = [
    {
        "id": "mihomo",
        "label": "Mihomo (Clash.Meta)",
        "library": "MetaCubeX/mihomo (wireguard-go + amnezia-wg-option)",
        "installed": True,
        "path": "bin/mihomo.exe",
        "supports_via": True,
        "supports_bind": True,
        "supports_awg_full": True,
        "note": "Основной движок: полный AmneziaWG 1.0–3.1, мост (via), привязка к интерфейсу, UDP.",
    },
    {
        "id": "xray-native",
        "label": "Xray Native WireGuard",
        "library": "XTLS/Xray-core (wireguard noKernelTun + finalmask)",
        "installed": True,
        "path": "bin/xray.exe",
        "supports_via": True,
        "supports_bind": False,
        "supports_awg_full": False,
        "note": "Без лишнего процесса mihomo: для WG и AWG без S1..S4, нестандартных H1..H4 и I1..I5 (например Proton FREE).",
    },
    {
        "id": "awg-wireproxy",
        "label": "awg-wireproxy (amneziawg-go)",
        "library": "bropines/awg-wireproxy (amneziawg-go v3.1)",
        "installed": False,
        "path": None,
        "supports_via": False,
        "supports_bind": False,
        "supports_awg_full": True,
        "note": "Эталонная библиотека amneziawg-go (~12 МБ): только прямое подключение без via и interface-name.",
    },
]
BOOL_KEYS = ("window_aspect_lock", "sp_pin_top", "sp_chain_geo_block", "force_port_takeover", "launch_at_startup",
             "start_minimized_tray", "restart_wsl", "restart_work_proxy", "restart_system_proxy",
             "restart_telegram_proxy", "wsl_watchdog_enabled", "webui_default", "lean_startup")
RESTART_FLAG = {"restart_wsl": "wsl", "restart_work_proxy": "work", "restart_system_proxy": "system",
                "restart_telegram_proxy": "telegram"}
TRAY_KEYS = ("launch_at_startup", "start_minimized_tray", "wsl_watchdog_enabled", "restart_wsl",
             "restart_work_proxy", "restart_system_proxy", "restart_telegram_proxy")
LAYOUTS = [{"key": "mini", "title": "Мини (боковая панель)", "w": 560, "h": 920},
           {"key": "snap", "title": "Половина экрана (Snap)", "w": 768, "h": 920},
           {"key": "compact", "title": "Компакт 4:3", "w": 900, "h": 680},
           {"key": "standard", "title": "Стандарт 16:10", "w": 1280, "h": 800},
           {"key": "wide", "title": "Широкая 16:9", "w": 1536, "h": 864}]
PLAN = [
    {"sid": "Proxy-8", "name": "DE On-Bridge", "port": 1088, "proto": "vless", "pref": "Proxy-3", "pref_port": 1083,
     "strict": False, "action": "chain", "why": "", "note": ""},
    {"sid": "Proxy-5", "name": "KZ AmneziaWG", "port": 1085, "proto": "amneziawg", "pref": "", "pref_port": None,
     "strict": False, "action": "skip", "why": "AmneziaWG - свой процесс, через цепочку не переносится", "note": ""},
]


def seed() -> dict:
    return {
        "values": {
            "window_aspect_lock": True, "sp_pin_top": True, "sp_chain_geo_block": True, "proxy_start_port": START_DEF,
            "force_port_takeover": True, "launch_at_startup": False, "start_minimized_tray": False,
            "reconnect_intervals": RECONNECT_DEFAULT, "auto_rotation_vless_count": 15, "auto_rotation_awg_count": 5,
            "telegram_proxy_port": TG_DEF, "restart_wsl": True, "restart_work_proxy": True,
            "restart_system_proxy": True, "restart_telegram_proxy": True, "wsl_watchdog_enabled": True,
            "webui_default": True, "lean_startup": True, "chains_bridge_reserve": RESERVE_DEF,
            "startup_extra_reserve": EXTRA_DEF, "awg_engine": "auto", "awg_bind_interface": "",
        },
        "tg": {"listen_port": TG_DEF, "running": True, "move_at": 0.0},
        "lang": "ru", "autostart_supported": True, "plan": copy.deepcopy(PLAN), "migrated": False,
    }


def _st(state: dict) -> dict:
    return state["settings"]


def parse_intervals(raw: str) -> list:
    out = []
    for p in str(raw).split(","):
        p = p.strip()
        if p.isdigit() and int(p) > 0:
            out.append(int(p))
    return out or [10, 15, 30, 60, 120, 180, 30]


def _tg_tick(state: dict) -> None:
    tg = _st(state)["tg"]
    if tg["move_at"] and time.time() >= tg["move_at"]:
        tg["move_at"] = 0.0
        tg["listen_port"] = _st(state)["values"]["telegram_proxy_port"]
        shell.log(state, f"✈️ [TelegramProxy] listening on 127.0.0.1:{tg['listen_port']}")


def values(state: dict) -> dict:
    v = dict(_st(state)["values"])
    f = shell.flags(state)
    v.update({"restart_wsl": f["wsl"], "restart_work_proxy": f["work"], "restart_system_proxy": f["system"],
              "restart_telegram_proxy": f["telegram"]})
    return v


def snapshot(state: dict) -> dict:
    _tg_tick(state)
    st = _st(state)
    v = values(state)
    return {
        "values": v,
        "meta": {"start_port": {"min": START_MIN, "max": START_MAX, "default": START_DEF},
                 "tg_port": {"min": TG_MIN, "max": TG_MAX, "default": TG_DEF},
                 "chains_reserve": {"min": 0, "max": RESERVE_MAX, "default": RESERVE_DEF},
                 "extra_reserve": {"min": 0, "max": EXTRA_MAX, "default": EXTRA_DEF},
                 "rotation": {"min": 0, "max": ROT_MAX, "defaults": {"vless": 15, "awg": 5}},
                 "reconnect_default": RECONNECT_DEFAULT, "autostart_supported": st["autostart_supported"],
                 "layouts": copy.deepcopy(LAYOUTS), "awg_engines": copy.deepcopy(AWG_ENGINES_META),
                 "awg_engine_choices": list(AWG_ENGINE_CHOICES), "applied": dict(APPLIED)},
        "parsed": {"reconnect_intervals": parse_intervals(v["reconnect_intervals"])},
        "tg": {"port": v["telegram_proxy_port"], "listen_port": st["tg"]["listen_port"], "running": st["tg"]["running"]},
    }


def _int(v, what: str) -> int:
    if isinstance(v, bool):
        raise ValueError(what)
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        raise ValueError(what)


def validate(state: dict, key: str, v):
    st = _st(state)
    if key not in APPLIED:
        raise ValueError(f"неизвестный ключ {key}")
    if key in BOOL_KEYS:
        if not isinstance(v, bool):
            raise ValueError(f"{key}: нужно true/false")
        if key == "launch_at_startup" and not st["autostart_supported"]:
            raise ValueError("автозапуск не поддерживается на этой системе")
        return v
    if key == "proxy_start_port":
        p = _int(v, f"Введите число {START_MIN}–{START_MAX}")
        if not START_MIN <= p <= START_MAX:
            raise ValueError(f"Введите число {START_MIN}–{START_MAX}")
        return p
    if key == "telegram_proxy_port":
        p = _int(v, f"Введите порт {TG_MIN}–{TG_MAX}")
        if not TG_MIN <= p <= TG_MAX:
            raise ValueError(f"Введите порт {TG_MIN}–{TG_MAX}")
        if p != st["tg"]["listen_port"] and p != st["values"]["telegram_proxy_port"] and p in BUSY_PORTS:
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
        n = _int(v, f"Введите целое число 0–{ROT_MAX}")
        return max(0, min(ROT_MAX, n))
    if key == "chains_bridge_reserve":
        n = _int(v, f"Введите целое число 0–{RESERVE_MAX}")
        return max(0, min(RESERVE_MAX, n))
    if key == "startup_extra_reserve":
        n = _int(v, f"Введите целое число 0–{EXTRA_MAX}")
        return max(0, min(EXTRA_MAX, n))
    if key == "language":
        if v not in dict(LANGS):
            raise ValueError(f"неизвестный язык {v}")
        return v
    if key == "awg_engine":
        if not isinstance(v, str):
            raise ValueError("движок AmneziaWG: auto, mihomo, xray-native или awg-wireproxy")
        val = v.strip().lower()
        if val not in AWG_ENGINE_CHOICES:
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


def apply(state: dict, vals, confirm_geo_off: bool = False) -> dict:
    if not isinstance(vals, dict) or not vals:
        raise HostError("нет значений", "bad_args")
    clean = {}
    for k, v in vals.items():
        try:
            clean[k] = validate(state, k, v)
        except ValueError as e:
            raise HostError(str(e), "bad_args")
    st = _st(state)
    if clean.get("sp_chain_geo_block") is False and st["values"]["sp_chain_geo_block"] and not confirm_geo_off:
        raise HostError("Цепочкам узлов SystemProfile будет разрешено ходить через мосты и звенья с российскими и "
                        "белорусскими IP. Выключить защиту?", "confirm")
    out: dict = {}
    applied = {}
    for k, v in clean.items():
        applied[k] = APPLIED[k]
        if k in RESTART_FLAG:
            shell.set_flags(state, {RESTART_FLAG[k]: v})
            continue
        if k == "language":
            st["lang"] = v
            shell.log(state, f"🌐 [Lang] {v}")
            continue
        if k == "telegram_proxy_port":
            same = st["tg"]["listen_port"] == v
            st["values"][k] = v
            if not same:
                st["tg"]["move_at"] = time.time() + TG_MOVE_S
            out["tg_port"] = {"state": "applied" if same else "applying", "port": v}
            continue
        if k == "webui_default" and st["values"].get(k) != v:
            shell.log(state, f"🌐 [View] new interface by default: {'on' if v else 'off (Tk)'}")
        if k in ("lean_startup", "chains_bridge_reserve") and st["values"].get(k) != v:
            lean = v if k == "lean_startup" else st["values"].get("lean_startup", True)
            n = v if k == "chains_bridge_reserve" else st["values"].get("chains_bridge_reserve", RESERVE_DEF)
            shell.log(state, "⟳ [Watcher] lean startup: " + (f"on, {n} spare(s) per chain" if lean
                                                             else "off (every chain pool member is kept up)"))
        if k == "startup_extra_reserve" and st["values"].get(k) != v:
            vals = st["values"]
            shell.log(state, f"⟳ [Watcher] startup reserve beyond the model {vals['auto_rotation_vless_count']}+"
                             f"{vals['auto_rotation_awg_count']}: {v} proxy(ies) - from the next start")
        if k == "sp_chain_geo_block" and st["values"][k] != v:
            shell.log(state, f"🛡 [Chains] geo block {'on' if v else 'off'}")
        if k == "awg_engine" and st["values"].get(k) != v:
            shell.log(state, f"🛡 [AmneziaWG] движок по умолчанию: {v}")
        if k == "awg_bind_interface" and st["values"].get(k) != v:
            shell.log(state, f"🛡 [AmneziaWG] интерфейс выхода: {v or 'по умолчанию (таблица маршрутов)'}")
        st["values"][k] = v
    res = snapshot(state)
    res["applied"] = applied
    res.update(out)
    res["mock"] = True
    return res


@sb_op("settings.get")
def settings_get(state, args):
    return snapshot(state)


@sb_op("settings.apply")
def settings_apply(state, args):
    return apply(state, args.get("values"), bool(args.get("confirm_geo_off")))


@sb_op("settings.reset")
def settings_reset(state, args):
    key = str(args.get("key") or "")
    if key == "reconnect_intervals":
        return apply(state, {key: RECONNECT_DEFAULT})
    if key == "telegram_proxy_port":
        return apply(state, {key: TG_DEF})
    raise HostError(f"нельзя сбросить {key}", "bad_args")


@sb_op("settings.tg_link")
def settings_tg_link(state, args):
    return {"url": f"tg://socks?server=127.0.0.1&port={_st(state)['values']['telegram_proxy_port']}"}


@sb_op("settings.onbridge_plan")
def onbridge_plan(state, args):
    plan = [] if _st(state)["migrated"] else copy.deepcopy(_st(state)["plan"])
    return {"plan": plan, "chain": sum(1 for p in plan if p["action"] == "chain"),
            "skip": sum(1 for p in plan if p["action"] != "chain")}


@sb_op("settings.onbridge_migrate")
def onbridge_migrate(state, args):
    if args.get("confirm") is not True:
        raise HostError("нужно подтверждение переноса", "bad_args")
    st = _st(state)
    plan = [] if st["migrated"] else copy.deepcopy(st["plan"])
    rows = []
    for p in plan:
        p["result"] = "done" if p["action"] == "chain" else "skip"
        if p["result"] == "done":
            p["chain"] = f"ob-{p['sid']}"
        rows.append(p)
    done = sum(1 for r in rows if r["result"] == "done")
    if done:
        st["migrated"] = True
        for n in state["nodes"]:
            if any(r["sid"] == n["sid"] and r["result"] == "done" for r in rows):
                n["on_bridge"] = False
                n["onbridge_chain"] = f"ob-{n['sid']}"
    backup = "sandbox/backups/onbridge-20261114" if done else ""
    shell.log(state, f"⛓ [On-Bridge] перенесено {done}, пропущено {len(rows) - done}")
    return {"dry_run": False, "plan": rows, "backup": backup, "done": done, "skip": len(rows) - done, "errors": 0}


@sb_op("localization.get")
def localization_get(state, args):
    return {"lang": _st(state)["lang"], "languages": [{"code": c, "label": lb} for c, lb in LANGS]}


@sb_op("localization.set")
def localization_set(state, args):
    lang = str(args.get("lang") or "")
    if lang not in dict(LANGS):
        raise HostError(f"неизвестный язык {lang}", "bad_args")
    if lang != _st(state)["lang"]:
        _st(state)["lang"] = lang
        shell.log(state, f"🌐 [Lang] {lang}")
    return localization_get(state, {})


def _tray_mods(state: dict) -> list:
    """The enabled mods in the tab order (host: app._mods) - from the Моды sandbox when present."""
    sm = state.get("mods")
    if not isinstance(sm, dict) or "mods" not in sm:
        return [dict(m) for m in MODS]
    from main_ui.sandbox import mods as sbm
    lang = _st(state).get("lang") or "ru"
    by = {m["id"]: m for m in sm["mods"]}
    return [{"id": i, "icon": by[i]["icon"], "title": sbm._title(by[i], lang)}
            for i in sbm._order(sm) if sbm._enabled(sm, i)]


def tray_items(state: dict) -> list:
    v = values(state)
    wd = shell.watchdog(state)
    b = shell.busy(state)
    mods = [{"id": f"mod:{m['id']}", "text": f"{m['icon']} {m['title']}", "enabled": True, "visible": True}
            for m in _tray_mods(state)]
    return [
        {"id": "show", "text": "Показать окно", "enabled": True, "visible": True, "default": True},
        {"id": "mods", "text": "🎛 Моды", "enabled": True, "visible": bool(mods), "children": mods},
        {"id": "launch_at_startup", "text": "🚀 Запуск вместе с системой", "checked": v["launch_at_startup"],
         "enabled": _st(state)["autostart_supported"], "visible": True},
        {"id": "start_minimized_tray", "text": "📥 Запуск в трее", "checked": v["start_minimized_tray"],
         "enabled": True, "visible": True},
        {"id": "restart_services", "text": "🔄 RestartServices", "enabled": not b, "visible": True},
        {"id": "restart_telegram", "text": "✈️ Restart TelegramProxy", "enabled": not b, "visible": True},
        {"id": "wsl_watchdog", "text": f"🐧 Сторож WSL (автовосстановление): {wd['text']}",
         "checked": v["wsl_watchdog_enabled"], "enabled": True, "visible": True},
        {"id": "rs", "text": "⚙️ Настройки RestartServices", "enabled": True, "visible": True, "children": [
            {"id": "rs_wsl", "text": "🐧 Restart WSL", "checked": v["restart_wsl"], "enabled": True, "visible": True},
            {"id": "rs_work", "text": "💼 Restart WorkProxy", "checked": v["restart_work_proxy"], "enabled": True,
             "visible": True},
            {"id": "rs_system", "text": "⚙️ Restart SystemProxy", "checked": v["restart_system_proxy"],
             "enabled": True, "visible": True},
            {"id": "rs_telegram", "text": "✈️ Restart TelegramProxy", "checked": v["restart_telegram_proxy"],
             "enabled": True, "visible": True},
        ]},
        {"id": "exit", "text": "Выход", "enabled": True, "visible": True, "danger": True},
    ]


@sb_op("tray.get")
def tray_get(state, args):
    v = values(state)
    return dict(shell.tray_icon(state), supported=state["app"]["tray"], items=tray_items(state),
                values={k: v[k] for k in TRAY_KEYS})


@sb_op("tray.set")
def tray_set(state, args):
    vals = args.get("values")
    if not isinstance(vals, dict) or not vals or any(k not in TRAY_KEYS for k in vals):
        raise HostError(f"ключи трея: {', '.join(TRAY_KEYS)}", "bad_args")
    res = apply(state, vals)
    return dict(tray_get(state, {}), applied=res["applied"])


@sb_op("tray.action")
def tray_action(state, args):
    aid = str(args.get("id") or "")
    if aid == "show":
        return shell.app_show(state, {})
    if aid == "restart_services":
        return shell.app_services_restart(state, {})
    if aid == "restart_telegram":
        return shell.app_services_restart(state, {"only": "telegram"})
    if aid.startswith("mod:"):
        mid = aid[4:]
        if not any(m["id"] == mid for m in _tray_mods(state)):
            raise HostError(f"нет включённого мода {mid}", "not_found")
        shell.log(state, f"🎛 [Mods] open {mid} (sandbox: no window)")
        return {"opened": mid}
    if aid == "exit":
        raise HostError("выход - через app.exit с подтверждением", "bad_args")
    raise HostError(f"неизвестный пункт {aid}", "bad_args")
