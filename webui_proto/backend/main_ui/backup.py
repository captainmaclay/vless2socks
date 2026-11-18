"""Backup tab: /api/main/backup... -> host ops backup.* (host_web/backup.py; sandbox/backup.py).

The password never comes back (has_password + fingerprint). Restore / wipe are danger ops (token), the wipe
also needs {"confirm": "DELETE"}. Upload of a .hbak (instead of a file dialog): JSON {filename, data_b64} - live:
written to a private temp file for the host to read, removed after; sandbox: handed to the mock as bytes.
SSE "backup" {event: exported|restored|wiped|changed, ...}.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import shutil
import tempfile

from fastapi import APIRouter, Body, HTTPException

from main_ui import ctx

router = APIRouter()
MAX_UPLOAD = 64 * 1024 * 1024


def fingerprint(password: str) -> str:
    """backup_manager.compute_password_fingerprint (pure; no host needed)."""
    if not password:
        return ""
    d = hashlib.sha256(password.encode("utf-8")).hexdigest()
    return f"{d[:4]} {d[4:8]} {d[8:12]} {d[12:16]}".upper()


def _interval(v) -> float:
    try:
        h = float(str(v).replace(",", ".").strip())
    except (TypeError, ValueError):
        raise HTTPException(422, "Интервал - число часов больше 0")
    if not h > 0 or h > 24 * 365:
        raise HTTPException(422, "Интервал - число часов больше 0")
    return h


@router.get("/backup")
def backup_get():
    return ctx.call("backup.get")


@router.patch("/backup")
def backup_patch(body: dict = Body(...)):
    args = {}
    if "dir" in body:
        d = str(body.get("dir") or "").strip()
        if not d:
            raise HTTPException(422, "Укажите папку для бэкапов")
        args["dir"] = d
    if "auto_enabled" in body:
        args["auto_enabled"] = bool(body["auto_enabled"])
    if "interval_hours" in body:
        args["interval_hours"] = _interval(body["interval_hours"])
    if not args:
        raise HTTPException(422, "нечего менять")
    return ctx.call("backup.set", **args)


@router.put("/backup/password")
def backup_password(body: dict = Body(...)):
    pwd = str(body.get("password") or "").strip()
    if not pwd:
        raise HTTPException(422, "Введите пароль перед сохранением")
    return ctx.call("backup.set_password", password=pwd)


@router.post("/backup/fingerprint")
def backup_fingerprint(body: dict = Body(...)):
    return {"fingerprint": fingerprint(str(body.get("password") or "").strip())}


@router.get("/backup/list")
def backup_list(dir: str = ""):
    return ctx.call("backup.list", **({"dir": dir} if dir.strip() else {}))


@router.post("/backup/export")
def backup_export(body: dict = Body(default={})):
    args = {k: str(body[k]).strip() for k in ("dir", "password") if str(body.get(k) or "").strip()}
    d = ctx.call("backup.export", **args)
    ctx.emit("backup", {"event": "exported", "path": d.get("path", "")})
    return d


def _restored(d: dict) -> dict:
    ctx.emit("backup", {"event": "restored", "count": d.get("count", 0)})
    ctx.emit("nodes.changed", {"reason": "backup_restored"})
    return d


@router.post("/backup/restore")
def backup_restore(body: dict = Body(...)):
    path = str(body.get("path") or "").strip()
    if not path:
        raise HTTPException(422, "Укажите файл .hbak")
    args = {"path": path}
    if str(body.get("password") or "").strip():
        args["password"] = str(body["password"]).strip()
    return _restored(ctx.call("backup.restore", danger=True, **args))


@router.post("/backup/restore_upload")
def backup_restore_upload(body: dict = Body(...)):
    """{filename, data_b64, password?}: restore a .hbak picked in the browser."""
    name = os.path.basename(str(body.get("filename") or "upload.hbak")) or "upload.hbak"
    try:
        data = base64.b64decode(str(body.get("data_b64") or ""), validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "плохой файл")
    if not data:
        raise HTTPException(422, "пустой файл")
    if len(data) > MAX_UPLOAD:
        raise HTTPException(422, "файл больше 64 МБ")
    pwd = str(body.get("password") or "").strip()
    extra = {"password": pwd} if pwd else {}
    if not ctx.live():
        return _restored(ctx.call("backup.restore", danger=True, path=name,
                                  data_b64=base64.b64encode(data).decode(), **extra))
    tmp = tempfile.mkdtemp(prefix="v2s_web_restore_")
    try:
        p = os.path.join(tmp, name if name.lower().endswith(".hbak") else name + ".hbak")
        with open(p, "wb") as f:
            f.write(data)
        return _restored(ctx.call("backup.restore", danger=True, path=p, **extra))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@router.post("/backup/wipe")
def backup_wipe(body: dict = Body(...)):
    if str(body.get("confirm") or "") != "DELETE":
        raise HTTPException(422, "Для сброса введите слово DELETE")
    d = ctx.call("backup.wipe", danger=True, confirm="DELETE")
    ctx.emit("backup", {"event": "wiped"})
    ctx.emit("nodes.changed", {"reason": "factory_reset"})
    return d


_last: dict = {}


@ctx.poller(every=3.0)
def poll_backup() -> list:
    """SSE "backup" {event: "changed"} when last_backup_time / password / dir change (auto-backup, Tk side)."""
    d = ctx.try_call("backup.get")
    if not d:
        return []
    key = {k: d.get(k) for k in ("last_backup_time", "has_password", "fingerprint", "dir", "auto_enabled",
                                  "interval_hours")}
    if _last and key != _last:
        ctx.emit("backup", {"event": "changed", **key})
    _last.clear()
    _last.update(key)
    return []


@router.post("/backup/sandbox")
def backup_sandbox(body: dict = Body(default={})):
    """Sandbox only: {reset: true} - this tab's demo state (e2e)."""
    if ctx.live():
        raise HTTPException(409, "только в песочнице")
    return ctx.call("backup.sandbox", reset=bool(body.get("reset")))
