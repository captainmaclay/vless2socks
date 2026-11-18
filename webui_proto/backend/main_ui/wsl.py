"""WSL isolation tab: /api/main/wsl... -> host ops wsl.* (host_web/wsl.py; sandbox/wsl.py).

The host runs the jobs (one at a time) and keeps their log; this module only relays and turns the log into SSE:
    wsl_log  {seq, ts, job, level, msg}            one per journal line
    wsl_done {job, action, ok, result}             when a job ends
Nothing here wakes WSL by itself: GET /wsl/status without refresh=1 only reads the cached status.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from main_ui import ctx

router = APIRouter()


def _port(v) -> int:
    try:
        p = int(str(v).strip())
    except (TypeError, ValueError):
        raise HTTPException(422, "Некорректный номер порта.")
    if not 1 <= p <= 65535:
        raise HTTPException(422, "Некорректный номер порта.")
    return p


@router.get("/wsl/status")
def wsl_status(port: str = "", refresh: int = 0):
    args: dict = {"refresh": bool(refresh)}
    if port.strip():
        args["port"] = _port(port)
    return ctx.call("wsl.status", **args)


@router.get("/wsl/active_port")
def wsl_active_port():
    return ctx.call("wsl.active_port")


@router.post("/wsl/apply")
def wsl_apply(body: dict = Body(...)):
    return ctx.call("wsl.apply", port=_port(body.get("port")))


@router.post("/wsl/audit")
def wsl_audit(body: dict = Body(...)):
    return ctx.call("wsl.audit", port=_port(body.get("port")))


@router.post("/wsl/remove")
def wsl_remove(body: dict = Body(...)):
    if body.get("confirm") is not True:
        raise HTTPException(422, "нужно подтверждение")
    args = {"confirm": True, "full_clean": bool(body.get("full_clean"))}
    if str(body.get("port") or "").strip():
        args["port"] = _port(body["port"])
    return ctx.call("wsl.remove", **args)


@router.get("/wsl/log")
def wsl_log(since: int = 0):
    return ctx.call("wsl.log", since=since)


@router.delete("/wsl/log")
def wsl_log_clear():
    return ctx.call("wsl.clear_log")


_seen: dict = {"seq": None, "epoch": None, "done": set()}


@ctx.poller(every=0.5)
def poll_wsl() -> list:
    d = ctx.try_call("wsl.log", since=_seen["seq"] or 0)
    if not d:
        return []
    seq = int(d.get("seq") or 0)
    if _seen["seq"] is None:                         # first look: what is already there is history
        _seen.update(seq=seq, epoch=d.get("epoch"),
                     done={j["id"] for j in d.get("jobs") or [] if j.get("state") == "done"})
        return []
    if d.get("epoch") != _seen["epoch"] or seq < _seen["seq"]:   # host restarted / sandbox reset
        _seen.update(seq=0, epoch=d.get("epoch"), done=set())
        d = ctx.try_call("wsl.log", since=0) or d
    for line in d.get("lines") or []:
        ctx.emit("wsl_log", line)
    _seen["seq"] = max(seq, int(d.get("seq") or 0))
    jobs = d.get("jobs") or []
    for j in jobs:
        if j.get("state") == "done" and j["id"] not in _seen["done"]:
            _seen["done"].add(j["id"])
            ctx.emit("wsl_done", {"job": j["id"], "action": j.get("action"), "ok": j.get("ok"),
                                  "result": j.get("result")})
    _seen["done"] &= {j["id"] for j in jobs}
    return []


@router.post("/wsl/sandbox")
def wsl_sandbox(body: dict = Body(default={})):
    """Sandbox only: {reset: true} - this tab's demo state (e2e)."""
    if ctx.live():
        raise HTTPException(409, "только в песочнице")
    return ctx.call("wsl.sandbox", reset=bool(body.get("reset")))
