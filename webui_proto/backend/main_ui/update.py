"""Update tab: /api/main/update... -> host ops update.* (host_web/update.py; sandbox/update.py).

GET /update - the state (UPDATE_STATE); POST /update/check - start a check (the result comes as SSE "update");
POST /update/start {confirm: true} - danger op: from the source tree only {open_url}; the frozen .exe downloads,
swaps itself and the host EXITS (the shell then shows "host down"). POST /update/sandbox - mock scenario (sandbox).
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from main_ui import ctx

router = APIRouter()


@router.get("/update")
def update_state():
    return ctx.call("update.state")


@router.post("/update/check")
def update_check():
    return ctx.call("update.check")


@router.post("/update/start")
def update_start(body: dict = Body(...)):
    if body.get("confirm") is not True:
        raise HTTPException(422, "нужно подтверждение")
    return ctx.call("update.start", danger=True, confirm=True)


@router.post("/update/sandbox")
def update_sandbox(body: dict = Body(...)):
    """Sandbox only: {scenario?: available|up_to_date|error, frozen?: bool, reset?: bool}."""
    if ctx.live():
        raise HTTPException(409, "только в песочнице")
    return ctx.call("update.sandbox", **{k: body[k] for k in ("scenario", "frozen", "reset") if k in body})


_last: dict = {}


@ctx.poller(every=1.0)
def poll_update() -> list:
    """SSE "update" (the whole state) when it changes."""
    d = ctx.try_call("update.state")
    if not d:
        return []
    key = {k: v for k, v in d.items() if k != "mock"}
    if _last and key != _last:
        ctx.emit("update", key)
    _last.clear()
    _last.update(key)
    return []
