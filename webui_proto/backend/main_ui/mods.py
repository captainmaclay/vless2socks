"""The Моды tab of the main window web UI: /api/main/mods/... (docs/main/api_mods.md).

Every call goes through the host op (host_web/mods.py live, main_ui/sandbox/mods.py in the sandbox) - the backend
never PINGs / starts mods itself. The chains section of the shell (#/mods/chains) uses the chains API as it is
(/api/state, /api/events, /api/chains/...).

SSE (/api/main/events): "mods" {mods:[{id, running, code_stale, cards_live, tags_live}]} when a status changed,
"mods.changed" {reason:"settings"} when order / autostart / enabled changed (also from Tk), "navigate" {tab, sub}
from POST /mods/chains/show (the chains window asks an open shell to show its section, req_mods 9.5).
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body, HTTPException

from main_ui import ctx

router = APIRouter()


@router.get("/mods")
def mods_list(probe: bool = True):
    d = ctx.call("mods.list", probe=probe)
    d["host_up"] = True
    return d


@router.put("/mods/order")
def mods_order(body: dict = Body(...)):
    order = body.get("order")
    if not isinstance(order, list):
        raise HTTPException(422, "order: список id")
    return ctx.call("mods.set_order", order=[str(x) for x in order])


@router.get("/mods/watchdog")
def mods_watchdog():
    """Моды -> ⚙ "Автозапуск остановленных модов (watcher)": settings mods_watchdog {on}."""
    return ctx.call("mods.watchdog")


@router.put("/mods/watchdog")
def mods_set_watchdog(body: dict = Body(...)):
    """{on}: saved; on -> the host starts the stopped service mods now (ServiceWatch.kick) {on, kicked}."""
    on = body.get("on")
    if not isinstance(on, bool):
        raise HTTPException(422, "on: true или false")
    return ctx.call("mods.set_watchdog", on=on)


@router.get("/mods/apps/memberships")
def apps_memberships(sid: Optional[str] = None):
    return ctx.call("mods.apps_memberships", **({"sid": sid} if sid else {}))


@router.get("/mods/apps/summary")
def apps_summary():
    return ctx.call("mods.apps_summary")


@router.get("/mods/sections")
def sections(key: Optional[str] = None):
    return ctx.call("mods.sections", **({"key": key} if key else {}))


@router.post("/mods/chains/show")
def chains_show(body: Optional[dict] = Body(None)):
    """The chains window (or anything else) asks the open shell(s) to show #/mods/chains[/<cid>]: SSE "navigate".
    {shells: n} - how many shell streams got it; 0 -> the caller opens its own window."""
    focus = str((body or {}).get("focus") or "").strip()
    sub = ["chains"] + ([focus] if focus else [])
    n = len(ctx._QUEUES)
    ctx.emit("navigate", {"tab": "mods", "sub": sub})
    return {"ok": True, "shells": n}


@router.post("/mods/profiles/window")
def profiles_window(body: Optional[dict] = Body(None)):
    """The Пульт профилей in its OWN compact web window (app_window --app profiles, "/profiles"; 15.11.2026):
    live - the host op mods.window (app.open_mod_window: the window + the mod started in the background);
    sandbox - {started:true, mock:true}, nothing opens. A second call brings the open window up (single instance)."""
    return ctx.call("mods.window", id="profiles")


@router.post("/mods/_sandbox")
def sandbox_set(body: dict = Body(...)):
    """Sandbox only (e2e): change a demo mod's runtime state {id, running?, code_stale?, enabled?, cards_live?}."""
    if ctx.live():
        raise HTTPException(409, "только в песочнице")
    return ctx.call("mods.sandbox_set", **body)


@router.post("/mods/{mod_id}/open")
def mod_open(mod_id: str, body: Optional[dict] = Body(None)):
    focus = (body or {}).get("focus")
    return ctx.call("mods.open", id=mod_id, **({"focus": str(focus)} if focus else {}))


@router.put("/mods/{mod_id}/autostart")
def mod_autostart(mod_id: str, body: dict = Body(...)):
    on = body.get("on")
    if not isinstance(on, bool):
        raise HTTPException(422, "on: true или false")
    return ctx.call("mods.set_autostart", id=mod_id, on=on)


@router.get("/mods/{mod_id}/status")
def mod_status(mod_id: str):
    d = ctx.call("mods.state", ids=[mod_id])
    found = [m for m in d.get("mods", []) if m.get("id") == mod_id]
    if not found:
        raise HTTPException(404, f"мод {mod_id} не установлен")
    return found[0]


@router.post("/mods/{mod_id}/action")
def mod_action(mod_id: str, body: dict = Body(...)):
    allowed = ("card", "action", "text", "validate", "keys", "pointer", "section")
    args = {k: body[k] for k in allowed if k in body}
    if not isinstance(args.get("action"), dict):
        raise HTTPException(422, "action: объект {kind, id|cmd, args}")
    return ctx.call("mods.action", id=mod_id, **args)


# ── SSE poller ──
_last: dict = {"state": None, "rev": None}


@ctx.poller(every=3.0)
def poll_mods() -> list:
    """"mods" when a mod's runtime status changed (the first poll of the process sends the whole list),
    "mods.changed" when the order / autostart / enabled set changed (Tk drag, settings edits)."""
    d = ctx.try_call("mods.state")
    if not d:
        return []
    cur = {m["id"]: {k: m.get(k) for k in ("id", "running", "code_stale", "cards_live", "tags_live")}
           for m in d.get("mods", [])}
    out = []
    if cur != _last["state"]:
        out.append(("mods", {"mods": list(cur.values())}))
        _last["state"] = cur
    rev = d.get("rev")
    if _last["rev"] is not None and rev != _last["rev"]:
        out.append(("mods.changed", {"reason": "settings"}))
    _last["rev"] = rev
    return out
