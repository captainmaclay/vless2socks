"""Options, Localization and tray of the main window web UI: /api/main/options, /localization, /tray
(docs/main/api_settings.md). Every write goes through the host (settings.apply = the Tk handlers), never to
settings.json directly.

SSE: "options" {keys:[...]} after a successful PATCH /options, POST /options/reset, PATCH /tray - the other open shells
refetch (the Options page and the tray menu of every window agree)."""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from main_ui import ctx

router = APIRouter()


@router.get("/options")
def options_get():
    return ctx.call("settings.get")


@router.patch("/options")
def options_patch(body: dict = Body(...)):
    """{<key>: value, ..., confirm_geo_off?: true} -> {values, meta, parsed, tg, applied, tg_port?}"""
    body = dict(body or {})
    confirm = bool(body.pop("confirm_geo_off", False))
    if "values" in body and isinstance(body["values"], dict) and len(body) == 1:
        body = body["values"]
    if not body:
        raise HTTPException(422, "нет значений")
    d = ctx.call("settings.apply", values=body, confirm_geo_off=confirm)
    ctx.emit("options", {"keys": sorted(body)})
    return d


@router.post("/options/reset")
def options_reset(body: dict = Body(...)):
    key = str((body or {}).get("key") or "")
    d = ctx.call("settings.reset", key=key)
    ctx.emit("options", {"keys": [key]})
    return d


@router.get("/options/tg_link")
def options_tg_link():
    return ctx.call("settings.tg_link")


@router.get("/options/onbridge/plan")
def onbridge_plan():
    return ctx.call("settings.onbridge_plan")


@router.post("/options/onbridge/migrate")
def onbridge_migrate(body: dict = Body(default={})):
    if (body or {}).get("confirm") is not True:
        raise HTTPException(422, "нужно подтверждение: {confirm: true}")
    return ctx.call("settings.onbridge_migrate", confirm=True)


@router.get("/localization")
def localization_get():
    return ctx.call("localization.get")


@router.put("/localization")
def localization_put(body: dict = Body(...)):
    return ctx.call("localization.set", lang=str((body or {}).get("lang") or ""))


@router.get("/tray")
def tray_get():
    return ctx.call("tray.get")


@router.patch("/tray")
def tray_patch(body: dict = Body(...)):
    vals = dict(body or {})
    d = ctx.call("tray.set", values=vals)
    ctx.emit("options", {"keys": sorted(vals)})
    return d


@router.post("/tray/action")
def tray_action(body: dict = Body(...)):
    aid = str((body or {}).get("id") or "")
    if aid == "exit":
        if (body or {}).get("confirm") is not True:
            raise HTTPException(422, "нужно подтверждение: {confirm: true}")
        return ctx.call("app.exit", danger=True, confirm=True)
    return ctx.call("tray.action", id=aid)
