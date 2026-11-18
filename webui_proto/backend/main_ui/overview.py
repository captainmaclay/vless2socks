"""The Overview tab of the main window web API (docs/main/api_overview.md): /api/main/overview/..., /groups...,
/watcher... -> host ops overview.* / groups.* / watcher.* (host_web/overview.py, live) or the sandbox
(main_ui/sandbox/overview.py). SSE: "overview.changed" {rev} when anything the Overview shows changed."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body

from main_ui import ctx

router = APIRouter()


def _b(body: Optional[dict]) -> dict:
    return body if isinstance(body, dict) else {}


# ── state / view / tabs ──
@router.get("/overview/state")
def state(reveal_host_ip: int = 0):
    return ctx.call("overview.state", reveal_host_ip=bool(reveal_host_ip))


@router.put("/overview/view")
def view(body: dict = Body(...)):
    keys = ("mode", "filter_ref", "by_type", "sort_default", "running_first")
    return ctx.call("overview.view", **{k: v for k, v in _b(body).items() if k in keys})


@router.post("/overview/tabs")
def tabs_open(body: dict = Body(...)):
    return ctx.call("overview.tabs", open=list(_b(body).get("open") or []))


@router.put("/overview/tabs")
def tabs_order(body: dict = Body(...)):
    return ctx.call("overview.tabs", order=list(_b(body).get("order") or []))


@router.delete("/overview/tabs/{gid}")
def tabs_close(gid: str):
    return ctx.call("overview.tabs", close=gid)


@router.get("/overview/tab_picker")
def tab_picker():
    return ctx.call("overview.tab_picker")


# ── groups ──
@router.get("/groups")
def groups_list():
    return ctx.call("groups.list")


@router.post("/groups")
def groups_create(body: dict = Body(...)):
    b = _b(body)
    return ctx.call("groups.create", name=str(b.get("name") or ""), add_sids=list(b.get("add_sids") or []))


@router.patch("/groups/{gid}")
def groups_rename(gid: str, body: dict = Body(...)):
    return ctx.call("groups.rename", id=gid, name=str(_b(body).get("name") or ""))


@router.get("/groups/{gid}/delete_preview")
def groups_delete_preview(gid: str):
    return ctx.call("groups.delete_preview", id=gid)


@router.delete("/groups/{gid}")
def groups_delete(gid: str, mode: str = "only"):
    return ctx.call("groups.delete", id=gid, mode=mode)


@router.post("/groups/{gid}/workspace")
def groups_workspace(gid: str, body: dict = Body(...)):
    b = _b(body)
    return ctx.call("overview.ws_set_group", group=gid, ws=str(b.get("ws_id") or ""), member=bool(b.get("member", True)))


# ── nodes of the Overview (start/stop/delete of one node: /api/main/nodes/...) ──
@router.post("/overview/nodes/start")
def nodes_start(body: dict = Body(...)):
    b = _b(body)
    return ctx.call("overview.start", **({"all": True} if b.get("all") else {"sids": list(b.get("sids") or [])}))


@router.post("/overview/nodes/stop")
def nodes_stop(body: dict = Body(...)):
    b = _b(body)
    return ctx.call("overview.stop", **({"all": True} if b.get("all") else {"sids": list(b.get("sids") or [])}))


@router.post("/overview/nodes/set")
def nodes_set(body: dict = Body(...)):
    b = _b(body)
    return ctx.call("overview.set", sids=list(b.get("sids") or []), set=dict(b.get("set") or {}))


@router.patch("/overview/nodes/{sid}")
def node_patch(sid: str, body: dict = Body(...)):
    return ctx.call("overview.set", sids=[sid], set=_b(body))


@router.post("/overview/nodes/onbridge")
def nodes_onbridge(body: dict = Body(...)):
    b = _b(body)
    return ctx.call("overview.onbridge", sids=list(b.get("sids") or []), on=bool(b.get("on")))


@router.get("/overview/onbridge/migrate")
def migrate_plan():
    return ctx.call("overview.migrate", dry_run=True)


@router.post("/overview/onbridge/migrate")
def migrate_run():
    return ctx.call("overview.migrate", dry_run=False)


@router.post("/overview/nodes/check_ip")
def nodes_check_ip(body: dict = Body(...)):
    b = _b(body)
    return ctx.call("overview.check_ip", sids=list(b.get("sids") or []), bridge=bool(b.get("bridge")))


@router.post("/overview/geo/refresh_all")
def geo_refresh_all():
    return ctx.call("overview.refresh_geo")


@router.post("/overview/nodes/{sid}/globe")
def node_globe(sid: str):
    return ctx.call("overview.globe", sid=sid)


@router.post("/overview/nodes/{sid}/chrome")
def node_chrome(sid: str):
    return ctx.call("overview.chrome", sid=sid)


@router.post("/overview/nodes/reorder")
def nodes_reorder(body: dict = Body(...)):
    return ctx.call("overview.reorder", keys=list(_b(body).get("keys") or []))


@router.get("/overview/nodes/{sid}/menu")
def node_menu(sid: str):
    return ctx.call("overview.menu", sid=sid)


@router.get("/overview/nodes/{sid}/names")
def node_names(sid: str):
    return ctx.call("overview.names", sid=sid)


@router.post("/overview/nodes/{sid}/mod_menu/{idx}")
def node_mod_menu(sid: str, idx: int):
    return ctx.call("overview.mod_menu", sid=sid, idx=idx)


@router.post("/overview/nodes/delete_preview")
def nodes_delete_preview(body: dict = Body(...)):
    return ctx.call("overview.delete_preview", sids=list(_b(body).get("sids") or []))


@router.post("/overview/nodes/ws_remove")
def nodes_ws_remove(body: dict = Body(...)):
    return ctx.call("overview.ws_remove", sids=list(_b(body).get("sids") or []))


# ── WorkSpaces from the Overview menus (the header owns the selector, rename and delete) ──
@router.get("/overview/workspaces")
def ws_list():
    return ctx.call("overview.ws_list")


@router.post("/overview/workspaces")
def ws_create(body: dict = Body(...)):
    b = _b(body)
    return ctx.call("overview.ws_create", add_sids=list(b.get("add_sids") or []), add_group=str(b.get("add_group") or ""))


@router.post("/overview/workspaces/{ws_id}/proxies")
def ws_proxies(ws_id: str, body: dict = Body(...)):
    b = _b(body)
    return ctx.call("overview.ws_set_proxies", sids=list(b.get("sids") or []), ws=ws_id, member=bool(b.get("member", True)))


# ── Watcher ──
@router.get("/watcher")
def watcher():
    return ctx.call("watcher.state")


@router.post("/watcher")
def watcher_set(body: dict = Body(...)):
    return ctx.call("watcher.set", enabled=bool(_b(body).get("enabled")))


@router.post("/watcher/targets")
def watcher_target(body: dict = Body(...)):
    return ctx.call("watcher.target", key=str(_b(body).get("key") or ""))


@router.post("/watcher/auto_rotation")
def watcher_ar(body: dict = Body(...)):
    return ctx.call("watcher.auto_rotation", on=bool(_b(body).get("on")))


@router.post("/watcher/stop_outside")
def watcher_stop_outside():
    return ctx.call("watcher.stop_outside")


# ── misc ──
@router.get("/overview/telegram_link")
def tg_link():
    return ctx.call("overview.tg_link")


@router.get("/overview/apps")
def apps():
    return ctx.call("overview.apps")


@router.post("/overview/mods/{mod_id}/action")
def mod_action(mod_id: str, body: dict = Body(...)):
    b = _b(body)
    args = {"mod": mod_id, "ref": str(b.get("ref") or "")}
    if b.get("card") is not None:
        args["card"] = str(b["card"])
    if b.get("text") is not None:
        args["text"] = str(b["text"])
    if b.get("keys"):
        args["keys"] = [str(k) for k in b["keys"]]
    return ctx.call("overview.mod_action", **args)


@router.post("/overview/mods/{mod_id}/start")
def mod_start(mod_id: str):
    return ctx.call("overview.mod_start", mod=mod_id)


# ── SSE ──
_last = {"rev": None}


@ctx.poller(every=1.0)
def poll_overview() -> list:
    """"overview.changed" {rev}: the client re-reads /overview/state (only when something it shows changed)."""
    d = ctx.try_call("overview.rev")
    if not d:
        return []
    rev = d.get("rev")
    if rev == _last["rev"]:
        return []
    first = _last["rev"] is None
    _last["rev"] = rev
    return [] if first else [("overview.changed", {"rev": rev})]
