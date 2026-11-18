"""The shell (header) of the main window web UI: /api/main/app/... (docs/main/api_settings.md).

POST /api/main/navigate {route} (or {tab, sub}): every open shell goes to #/<route> - SSE "navigate" {tab, sub}
(app_window --app main --route <r> of a second start; the host opening the web view on a section).

SSE: "app" - the header state when it changes (counts, WorkSpace, update, RestartServices busy / flags, watchdog,
tray icon); "log" {lines:[{seq,ts,text}]} - new lines of the host log (LOG_TAIL every 1 s)."""

from __future__ import annotations

from typing import Optional
from urllib.parse import unquote

from fastapi import APIRouter, Body, HTTPException

from main_ui import ctx

router = APIRouter()

#: tabs of the shell (frontend/src/main/store.ts TabKey) - a route to anything else is refused
SHELL_TABS = ("overview", "proxies", "mods", "settings", "backup", "wsl", "localization", "update")


def parse_route(route: str) -> tuple[str, list[str]]:
    """"mods/apps/discord" | "#/mods/apps" | "/main#/overview" -> (tab, sub); ValueError when bad."""
    r = str(route or "").strip()
    if "#" in r:
        r = r.split("#", 1)[1]
    parts = [unquote(p).strip() for p in r.split("/") if p.strip()]
    if not parts:
        raise ValueError("пустой маршрут")
    if parts[0] not in SHELL_TABS:
        raise ValueError(f"нет вкладки {parts[0]!r} (есть: {', '.join(SHELL_TABS)})")
    if len(parts) > 6 or any(len(p) > 200 for p in parts):
        raise ValueError("слишком длинный маршрут")
    return parts[0], parts[1:]


@router.post("/navigate")
def navigate(body: Optional[dict] = Body(None)):
    """Every open shell (/api/main/events stream) goes to the route: SSE "navigate" {tab, sub}.
    {ok, tab, sub, route, shells: n} - n = 0: no shell open (the caller opens its own window)."""
    b = body or {}
    try:
        if b.get("route") is not None:
            tab, sub = parse_route(str(b["route"]))
        else:
            sub_in = b.get("sub") or []
            if not isinstance(sub_in, list):
                raise ValueError("sub: список")
            tab, sub = parse_route("/".join([str(b.get("tab") or "")] + [str(x) for x in sub_in]))
    except ValueError as e:
        raise HTTPException(422, str(e))
    n = len(ctx._QUEUES)
    ctx.emit("navigate", {"tab": tab, "sub": sub})
    return {"ok": True, "tab": tab, "sub": sub, "route": "/".join([tab, *sub]), "shells": n}


@router.get("/app/state")
def app_state():
    return ctx.call("app.state")


@router.post("/app/refresh")
def app_refresh():
    return ctx.call("app.refresh")


@router.post("/app/show")
def app_show():
    return ctx.call("app.show")


@router.post("/app/hide")
def app_hide():
    return ctx.call("app.hide")


@router.post("/app/exit")
def app_exit(body: dict = Body(default={})):
    if (body or {}).get("confirm") is not True:
        raise HTTPException(422, "нужно подтверждение: {confirm: true}")
    return ctx.call("app.exit", danger=True, confirm=True)


@router.get("/app/log")
def app_log(after: int = 0, limit: int = 200):
    return ctx.call("app.log_tail", after=after, limit=limit)


@router.get("/app/services/flags")
def services_flags_get():
    return ctx.call("app.services_flags")


@router.put("/app/services/flags")
def services_flags_put(body: dict = Body(...)):
    flags = {k: v for k, v in (body or {}).items() if k in ("wsl", "work", "system", "telegram")}
    if not flags or any(not isinstance(v, bool) for v in flags.values()):
        raise HTTPException(422, "флаги wsl/work/system/telegram: true/false")
    return ctx.call("app.services_flags", flags=flags)


@router.post("/app/services/restart")
def services_restart(body: dict = Body(default={})):
    only = (body or {}).get("only")
    return ctx.call("app.services_restart", **({"only": only} if only else {}))


@router.get("/app/workspaces")
def workspaces():
    return ctx.call("app.workspace_list")


@router.put("/app/workspace")
def workspace_set(body: dict = Body(...)):
    return ctx.call("app.workspace_set", id=str((body or {}).get("id") or ""))


# ── SSE ──
_last_app: dict = {}
_log_pos = {"seq": 0}


def _strip(d: dict) -> dict:
    return {k: v for k, v in d.items() if k not in ("log_seq", "mock")}


@ctx.poller(every=1.0)
def poll_app() -> list:
    d = ctx.try_call("app.state")
    if not d:
        return []
    cur = _strip(d)
    if cur == _last_app.get("v"):
        return []
    _last_app["v"] = cur
    return [("app", d)]


@ctx.poller(every=1.0)
def poll_log() -> list:
    d = ctx.try_call("app.log_tail", after=_log_pos["seq"])
    if not d:
        return []
    nxt = int(d.get("next") or 0)
    if nxt < _log_pos["seq"]:                      # the host / sandbox restarted: its numbering starts again
        _log_pos["seq"] = 0
        return []
    lines = d.get("lines") or []
    _log_pos["seq"] = max(nxt, _log_pos["seq"])
    return [("log", {"lines": lines})] if lines else []
