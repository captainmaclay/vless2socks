"""Sandbox of the shell ops (host_web/app.py): header state, refresh, show / hide / exit (mocked), the host log,
RestartServices (a fake run of ~2.5 s), the WorkSpace selector. Same op names and reply shapes as the host."""

from __future__ import annotations

import time

from main_ui.ctx import HostError
from main_ui.sandbox import sb_op

SERVICES = ("wsl", "work", "system", "telegram")
RESTART_S = 2.5
LOG_MAX = 500

WORKSPACES = [{"id": "ws1", "name": "Работа", "groups": ["g1"]}, {"id": "ws2", "name": "Дом", "groups": ["g2"]}]


def seed() -> dict:
    s = {"seq": 0, "log": [], "hidden": True, "exited": False, "busy_until": 0.0, "busy_which": [],
         "flags": {"wsl": True, "work": True, "system": True, "telegram": True},
         "workspace": "", "workspaces": [dict(w, groups=list(w["groups"])) for w in WORKSPACES],
         "update": {"available": True, "version": "9.9.9", "downloading": False},
         "watchdog": {"enabled": True, "status": "ok", "recovering": False},
         "lang": "ru", "tray": True}
    for text in ("▶️ [Start] vless2socks (sandbox)", "🌐 [Proxy-1] NL Amsterdam VLESS: connected 203.0.113.11",
                 "🌐 [Proxy-2] DE Frankfurt VLESS: connected 203.0.113.12", "🧭 [Watcher] 3 proxies watched"):
        _add(s, text)
    return s


def _add(s: dict, text: str) -> None:
    s["seq"] += 1
    s["log"].append({"seq": s["seq"], "ts": time.strftime("%H:%M:%S"), "text": text})
    del s["log"][:-LOG_MAX]


def log(state: dict, text: str) -> None:
    """Other sandbox modules (settings) write to the same log."""
    _add(state["app"], text)


def tick(state: dict) -> None:
    """Finish a fake RestartServices run once its time is over."""
    s = state["app"]
    if s["busy_until"] and time.time() >= s["busy_until"]:
        s["busy_until"] = 0.0
        _add(s, f"✅ [RestartServices] done: {', '.join(s['busy_which'])}")
        s["busy_which"] = []


def busy(state: dict) -> bool:
    tick(state)
    return bool(state["app"]["busy_until"])


def _members(state: dict, ws: dict) -> list:
    return [n for n in state["nodes"] if ws["id"] in (n.get("workspaces") or [])
            or set(n.get("groups") or []) & set(ws.get("groups") or [])]


def _ws(state: dict, ws_id: str):
    return next((w for w in state["app"]["workspaces"] if w["id"] == ws_id), None)


def watchdog(state: dict) -> dict:
    w = state["app"]["watchdog"]
    on = bool(state.get("settings", {}).get("values", {}).get("wsl_watchdog_enabled", w["enabled"]))
    text = "off" if not on else ("recovering" if w["recovering"] else w["status"])
    return {"enabled": on, "status": w["status"], "recovering": w["recovering"], "text": text}


def tray_icon(state: dict) -> dict:
    nodes = state["nodes"]
    healthy = sum(1 for n in nodes if n["running"] and n["healthy"])
    running = sum(1 for n in nodes if n["running"])
    if healthy:
        return {"icon": "green", "title": f"vless2socks — {healthy} работает"}
    if running:
        return {"icon": "yellow", "title": "vless2socks — запускается..."}
    return {"icon": "red", "title": "vless2socks — остановлен"}


def flags(state: dict) -> dict:
    return dict(state["app"]["flags"])


def set_flags(state: dict, new: dict) -> dict:
    for k, v in new.items():
        if k not in SERVICES:
            raise HostError(f"неизвестный флаг {k}", "bad_args")
        state["app"]["flags"][k] = bool(v)
    st = state.get("settings")
    if st is not None:
        for k, key in (("wsl", "restart_wsl"), ("work", "restart_work_proxy"), ("system", "restart_system_proxy"),
                       ("telegram", "restart_telegram_proxy")):
            st["values"][key] = state["app"]["flags"][k]
    return flags(state)


def _update(state: dict) -> dict:
    u = state.get("update")
    if isinstance(u, dict) and "scenario" in u:      # the update tab's sandbox: the header shows what its check found
        from main_ui.sandbox import update as sb_update        # (live: app.update_available() after a check)
        st = sb_update._state(state)
        return {"available": bool(st["available"]), "version": str((st.get("latest") or {}).get("version") or ""),
                "downloading": bool(st["downloading"])}
    if isinstance(u, dict) and ("available" in u or "latest" in u):
        latest = u.get("latest") or {}
        return {"available": bool(u.get("available")), "version": str(latest.get("version") or u.get("version") or ""),
                "downloading": bool(u.get("downloading"))}
    return dict(state["app"]["update"])


@sb_op("app.state")
def app_state(state, args):
    s = state["app"]
    tick(state)
    ws = _ws(state, s["workspace"]) if s["workspace"] else None
    scope = _members(state, ws) if ws else state["nodes"]
    return {
        "version": "sandbox", "lang": state.get("settings", {}).get("lang", s["lang"]), "hidden": s["hidden"],
        "counts": {"total": len(scope), "running": sum(1 for n in scope if n["running"]),
                   "healthy": sum(1 for n in scope if n["running"] and n["healthy"]), "all": len(state["nodes"]),
                   "scope": ws["id"] if ws else ""},
        "workspace": {"id": ws["id"], "name": ws["name"]} if ws else None,
        "update": _update(state),
        "services": {"busy": bool(s["busy_until"]), "flags": flags(state)},
        "watchdog": watchdog(state),
        "tray": dict(tray_icon(state), supported=s["tray"]),
        "frozen": False,
        "log_seq": s["seq"],
    }


@sb_op("app.refresh")
def app_refresh(state, args):
    _add(state["app"], "⟳ [UI] refreshed")
    return {}


@sb_op("app.show")
def app_show(state, args):
    state["app"]["hidden"] = False
    _add(state["app"], "🪟 [Web] Tk window shown (sandbox: no window)")
    return {"hidden": False}


@sb_op("app.hide")
def app_hide(state, args):
    if not state["app"]["tray"]:
        raise HostError("нет значка в трее - окно нельзя скрыть (закрытие завершит приложение)", "no_tray")
    state["app"]["hidden"] = True
    return {"hidden": True}


@sb_op("app.exit")
def app_exit(state, args):
    if args.get("confirm") is not True:
        raise HostError("нужно подтверждение выхода", "bad_args")
    state["app"]["exited"] = True
    _add(state["app"], "🚪 [Web] exit requested (sandbox: nothing stops)")
    return {"exiting": True}


@sb_op("app.log_tail")
def app_log_tail(state, args):
    tick(state)
    s = state["app"]
    after = int(args.get("after") or 0)
    limit = max(1, min(500, int(args.get("limit") or 200)))
    out = [ln for ln in s["log"] if ln["seq"] > after]
    return {"lines": out[-limit:], "next": s["seq"]}


@sb_op("app.services_flags")
def app_services_flags(state, args):
    f = args.get("flags")
    if f is None:
        return {"flags": flags(state)}
    if not isinstance(f, dict):
        raise HostError("flags - объект", "bad_args")
    return {"flags": set_flags(state, f)}


@sb_op("app.services_restart")
def app_services_restart(state, args):
    only = str(args.get("only") or "").lower()
    if only and only not in SERVICES:
        raise HostError(f"неизвестный сервис {only}", "bad_args")
    if busy(state):
        raise HostError("перезапуск уже идёт", "busy")
    which = [only] if only else [k for k in SERVICES if state["app"]["flags"][k]]
    if not which:
        raise HostError("Выберите хотя бы один сервис для перезапуска.", "nothing")
    s = state["app"]
    s["busy_until"] = time.time() + RESTART_S
    s["busy_which"] = which
    _add(s, f"🔄 [RestartServices] start: {', '.join(which)} (sandbox: nothing restarts)")
    return {"started": True, "which": which}


@sb_op("app.workspace_list")
def app_workspace_list(state, args):
    s = state["app"]
    return {"current": s["workspace"], "all": len(state["nodes"]),
            "items": [{"id": w["id"], "name": w["name"], "count": len(_members(state, w))} for w in s["workspaces"]]}


@sb_op("app.workspace_set")
def app_workspace_set(state, args):
    ws_id = str(args.get("id") or "")
    if ws_id and _ws(state, ws_id) is None:
        raise HostError(f"нет WorkSpace {ws_id}", "not_found")
    state["app"]["workspace"] = ws_id
    w = _ws(state, ws_id)
    _add(state["app"], f"🗂 [WorkSpace] shown: {w['name'] if w else 'all proxies'}")
    return app_workspace_list(state, {})
