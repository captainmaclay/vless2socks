"""host_web ops of the shell (header): state of the app, Refresh, show / hide the Tk window, exit, the host log,
RestartServices (flags and start), the WorkSpace selector. docs/main/api_settings.md.

Nothing in gui.py is changed for this: the log ring buffer wraps app._log on the first app.* / settings.* call
(ensure_log), the RestartServices flags go through the same Tk variables the header menu and the tray use."""

from __future__ import annotations

import collections
import itertools
import sys
import threading
import time

from host_web import API_VERSION, WebError, op

LOG_MAX = 500
SERVICES = ("wsl", "work", "system", "telegram")
#: RestartServices flag -> (settings.json key, Tk variable of gui.VlessApp)
FLAG_KEYS = {"wsl": ("restart_wsl", "restart_wsl_var"), "work": ("restart_work_proxy", "restart_work_proxy_var"),
             "system": ("restart_system_proxy", "restart_system_proxy_var"),
             "telegram": ("restart_telegram_proxy", "restart_telegram_proxy_var")}


# ── log ring buffer (LOG_TAIL) ──
class LogRing:
    def __init__(self, size: int = LOG_MAX):
        self.lines: collections.deque = collections.deque(maxlen=size)
        self.seq = itertools.count(1)
        self.last = 0
        self.lock = threading.Lock()

    def add(self, text: str) -> None:
        with self.lock:
            n = next(self.seq)
            self.last = n
            self.lines.append({"seq": n, "ts": time.strftime("%H:%M:%S"), "text": str(text)})

    def tail(self, after: int = 0, limit: int = 200) -> dict:
        with self.lock:
            out = [ln for ln in self.lines if ln["seq"] > after]
            return {"lines": out[-limit:], "next": self.last}


def ensure_log(app) -> LogRing:
    """The ring buffer of the host log: app._log is wrapped once (the line is recorded on the GUI thread - gui._log
    hands lines from worker threads over to it with after(), so each line is recorded once)."""
    ring = app.__dict__.get("_web_log_ring")
    if ring is not None:
        return ring
    ring = LogRing()
    orig = app._log
    real_gui = hasattr(app, "_drain_ui_queue")

    def logged(msg, *a, **kw):
        if not real_gui or threading.current_thread() is threading.main_thread():
            try:
                ring.add(msg)
            except Exception:                        # noqa: BLE001 - logging never breaks the caller
                pass
        return orig(msg, *a, **kw)

    app._web_log_ring = ring
    app._log = logged
    return ring


def gui_module(app):
    return sys.modules.get(type(app).__module__)


def settings_mod():
    import settings_manager
    return settings_manager


def tray_supported(app) -> bool:
    return bool(getattr(app, "_tray_icon", None))


def services_busy(app) -> bool:
    return bool(getattr(app, "_restart_services_busy", False))


def restart_flags(app) -> dict:
    """The flags RestartServices really uses: the Tk variables (settings.json when there are none)."""
    sm = settings_mod()
    out = {}
    for k, (key, var) in FLAG_KEYS.items():
        v = getattr(app, var, None)
        try:
            out[k] = bool(v.get()) if v is not None else bool(sm.get_setting(key, True))
        except Exception:                            # noqa: BLE001
            out[k] = bool(sm.get_setting(key, True))
    return out


def set_restart_flags(app, flags: dict) -> dict:
    """Same as the header menu checkboxes: Tk variables + settings.json (all four at once) + the tray menu."""
    cur = restart_flags(app)
    for k, v in flags.items():
        if k not in FLAG_KEYS:
            raise WebError(f"неизвестный флаг {k}", "bad_args")
        cur[k] = bool(v)
    for k, (_key, var) in FLAG_KEYS.items():
        tv = getattr(app, var, None)
        if tv is not None:
            tv.set(cur[k])
    settings_mod().set_restart_services_flags(cur["wsl"], cur["work"], cur["system"], cur["telegram"])
    refresh_tray(app)
    return cur


def refresh_tray(app) -> None:
    try:
        fn = getattr(app, "_tray_refresh_menu", None)
        if fn:
            fn()
    except Exception:                                # noqa: BLE001
        pass


def watchdog_state(app) -> dict:
    wd = getattr(app, "wsl_watchdog", None)
    if wd is None:
        return {"enabled": bool(settings_mod().get_setting("wsl_watchdog_enabled", True)), "status": "off",
                "recovering": False, "text": "off"}
    try:
        st = wd.get_state()
    except Exception:                                # noqa: BLE001
        st = {"enabled": bool(getattr(wd, "enabled", False)), "status": "", "recovering": False}
    enabled = bool(getattr(wd, "enabled", st.get("enabled")))
    text = "off" if not enabled else ("recovering" if st.get("recovering") else str(st.get("status") or ""))
    return {"enabled": enabled, "status": str(st.get("status") or ""), "recovering": bool(st.get("recovering")),
            "text": text}


def tray_icon(app) -> dict:
    """Color and title the tray icon shows (gui.update_tray_icon)."""
    from i18n import t
    inst = list(getattr(app, "instances", []))
    healthy = sum(1 for i in inst if i.running and i.healthy)
    running = sum(1 for i in inst if i.running)
    if healthy:
        return {"icon": "green", "title": t("tray_running", count=healthy)}
    if running:
        return {"icon": "yellow", "title": t("tray_starting")}
    return {"icon": "red", "title": t("tray_stopped")}


def scope_instances(app) -> list:
    fn = getattr(app, "_scope_instances", None)
    return list(fn()) if fn else list(getattr(app, "instances", []))


def workspace_now() -> dict | None:
    import proxy_watcher
    ws = proxy_watcher.scope_ws()
    return {"id": ws["id"], "name": ws.get("name", "")} if ws else None


def update_info(app) -> dict:
    latest = None
    try:
        latest = app.update_available() if hasattr(app, "update_available") else None
    except Exception:                                # noqa: BLE001
        latest = None
    return {"available": latest is not None, "version": getattr(latest, "version", "") if latest else "",
            "downloading": bool(getattr(app, "_update_downloading", False))}


# ── ops ──
@op("app.ping", tk=False)
def ping(app, args: dict) -> dict:
    from vless2socks import __version__
    return {"api": API_VERSION, "version": __version__}


@op("app.state")
def state(app, args: dict) -> dict:
    """The header: counts (the open WorkSpace or all), WorkSpace, update, RestartServices, WSL watchdog, tray."""
    from i18n import get_current_language
    from vless2socks import __version__
    from vless2socks.paths import FROZEN
    ring = ensure_log(app)
    scope = scope_instances(app)
    ws = workspace_now()
    return {
        "version": __version__, "lang": get_current_language(), "hidden": bool(getattr(app, "_hidden", False)),
        "counts": {"total": len(scope), "running": sum(1 for i in scope if i.running),
                   "healthy": sum(1 for i in scope if i.running and i.healthy),
                   "all": len(getattr(app, "instances", [])), "scope": ws["id"] if ws else ""},
        "workspace": ws,
        "update": update_info(app),
        "services": {"busy": services_busy(app), "flags": restart_flags(app)},
        "watchdog": watchdog_state(app),
        "tray": dict(tray_icon(app), supported=tray_supported(app)),
        "frozen": bool(FROZEN),
        "log_seq": ring.last,
    }


@op("app.refresh")
def refresh(app, args: dict) -> dict:
    """⟳ in the header (manual_refresh_ui): Overview, mod cards, route locks; REFRESH to the live mods."""
    ensure_log(app)
    if hasattr(app, "manual_refresh_ui"):
        app.manual_refresh_ui()
    else:
        app._refresh_views()
    return {}


@op("app.show")
def show(app, args: dict) -> dict:
    """The Tk window ("Старый вид"): the same as IPC SHOW / tray "Показать окно"."""
    app._do_show()
    return {"hidden": False}


@op("app.hide")
def hide(app, args: dict) -> dict:
    """The Tk window to the tray. Without a tray gui._hide_to_tray would EXIT - refused here."""
    if not tray_supported(app):
        raise WebError("нет значка в трее - окно нельзя скрыть (закрытие завершит приложение)", "no_tray")
    app._hide_to_tray()
    return {"hidden": True}


@op("app.exit", danger=True)
def app_exit(app, args: dict) -> dict:
    """Exit vless2socks (gui._exit: every proxy stops). Answers first, exits a moment later."""
    if args.get("confirm") is not True:
        raise WebError("нужно подтверждение выхода", "bad_args")
    ensure_log(app)
    app._log("🚪 [Web] exit requested")
    app.after(300, app._exit)
    return {"exiting": True}


@op("app.log_tail", tk=False)
def log_tail(app, args: dict) -> dict:
    after = int(args.get("after") or 0)
    limit = max(1, min(500, int(args.get("limit") or 200)))
    ring = app.__dict__.get("_web_log_ring")
    if ring is None:                                 # first call: install on the Tk thread
        if hasattr(app, "_ipc_on_gui") and threading.current_thread() is not threading.main_thread():
            app._ipc_on_gui(lambda: (ensure_log(app), "")[1])
            ring = app.__dict__.get("_web_log_ring") or ensure_log(app)
        else:
            ring = ensure_log(app)
    return ring.tail(after, limit)


@op("app.services_flags")
def services_flags(app, args: dict) -> dict:
    """{flags?: {wsl?, work?, system?, telegram?}} -> the four flags (set when given)."""
    ensure_log(app)
    flags = args.get("flags")
    if flags is None:
        return {"flags": restart_flags(app)}
    if not isinstance(flags, dict):
        raise WebError("flags - объект", "bad_args")
    return {"flags": set_restart_flags(app, flags)}


@op("app.services_restart")
def services_restart(app, args: dict) -> dict:
    """{only?: wsl|work|system|telegram}: without `only` - by the flags (like the header button)."""
    ensure_log(app)
    only = str(args.get("only") or "").lower()
    if only and only not in SERVICES:
        raise WebError(f"неизвестный сервис {only}", "bad_args")
    if services_busy(app):
        raise WebError("перезапуск уже идёт", "busy")
    if only:
        which = [only]
    else:
        flags = restart_flags(app)
        which = [k for k in SERVICES if flags[k]]
        if not which:
            raise WebError("Выберите хотя бы один сервис для перезапуска.", "nothing")
    app.execute_restart_services(only=only or None)
    return {"started": True, "which": which}


@op("app.workspace_list")
def workspace_list(app, args: dict) -> dict:
    import workspaces
    inst = list(getattr(app, "instances", []))
    cur = workspace_now()
    return {"current": cur["id"] if cur else "", "all": len(inst),
            "items": [{"id": w["id"], "name": w.get("name", ""), "count": len(workspaces.members(w, inst))}
                      for w in workspaces.load()]}


@op("app.workspace_set")
def workspace_set(app, args: dict) -> dict:
    """The header selector: show only this WorkSpace ("" - all proxies); also the Watcher scope."""
    import workspaces
    ws_id = str(args.get("id") or "")
    if ws_id and workspaces.get(ws_id) is None:
        raise WebError(f"нет WorkSpace {ws_id}", "not_found")
    app.set_current_workspace(ws_id)
    return workspace_list(app, {})
