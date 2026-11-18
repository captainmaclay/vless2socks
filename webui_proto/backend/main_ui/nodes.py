"""Shared node endpoints (Overview + Proxies): list, light states, start/stop/restart, delete."""

from __future__ import annotations

from fastapi import APIRouter, Body

from main_ui import ctx

router = APIRouter()


@router.get("/nodes")
def nodes_list():
    return ctx.call("nodes.list")


@router.get("/nodes/states")
def nodes_states():
    return ctx.call("nodes.states")


@router.post("/nodes/{sid}/start")
def node_start(sid: str):
    return ctx.call("nodes.start", sid=sid)


@router.post("/nodes/{sid}/stop")
def node_stop(sid: str):
    return ctx.call("nodes.stop", sid=sid)


@router.post("/nodes/{sid}/restart")
def node_restart(sid: str):
    return ctx.call("nodes.restart", sid=sid)


@router.post("/nodes/delete")
def nodes_delete(body: dict = Body(...)):
    return ctx.call("nodes.delete", sids=list(body.get("sids") or []))


_last_states: dict = {}


@ctx.poller(every=1.0)
def poll_states() -> list:
    """SSE "nodes.states": only the nodes whose runtime state changed; "nodes.changed" when the set changed."""
    d = ctx.try_call("nodes.states")
    if not d:
        return []
    cur = {s["sid"]: s for s in d.get("states", [])}
    out = []
    if _last_states and set(cur) != set(_last_states):
        out.append(("nodes.changed", {"reason": "set"}))
    diff = [s for sid, s in cur.items() if _last_states.get(sid) != s]
    if diff:
        out.append(("nodes.states", {"states": diff}))
    _last_states.clear()
    _last_states.update(cur)
    return out
