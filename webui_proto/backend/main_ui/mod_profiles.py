"""Web section of mod "profiles" (Пульт профилей) in the main window: /api/main/mod/profiles/... (#/mods/profiles).

The mod owns system_profiles.json and starts CLI / GUI / WSL-CLI / Chrome / agy, so every call goes to the mod:
live - `WEB <json>` to its control port 127.0.0.1:10198 (V2S_MOD_PORT_PROFILES; mods/profiles/web_api.py);
sandbox - main_ui/sandbox/mod_profiles.py over demo data in the sandbox host state. Not host ops (ctx.call): the
host_web <-> sandbox parity stays as it is. Errors: mod not running -> 503 code mod_down, a mod started from older
code (answers UNKNOWN) -> 501 code mod_old, refusals -> ctx.to_http (bad_args 422, not_found 404, other 409).
The section polls GET /state itself while it is open (no SSE poller: no load on the mod when the section is closed).
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException

from main_ui import ctx
from main_ui.ctx import HostError

router = APIRouter()
backup_router = APIRouter(prefix="/api/profiles/backup", tags=["profiles-backup"])

PORT_ENV = "V2S_MOD_PORT_PROFILES"
DEFAULT_PORT = 10198
CONNECT_S = 0.6
READ_S = 40.0                      # unpin / running checks ask WSL (up to 20 s in the mod)
MOD_DOWN = "мод «Профиль» не запущен - запустите его (Моды -> Профиль -> «Открыть окно мода») или включите автозапуск"
MOD_OLD = "мод «Профиль» запущен со старым кодом без веб-API - перезапустите мод («Открыть окно мода» перезапускает устаревший)"


def mod_port() -> int:
    try:
        return int(os.environ.get(PORT_ENV) or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT


def _send(line: str, timeout: float = READ_S) -> str:
    """One line to the mod control port -> the reply line; HostError mod_down when nobody answers."""
    try:
        with socket.create_connection(("127.0.0.1", mod_port()), timeout=CONNECT_S) as s:
            s.settimeout(timeout)
            s.sendall((line + "\n").encode("utf-8"))
            buf = bytearray()
            while not buf.endswith(b"\n") and len(buf) < 32 * 1024 * 1024:
                chunk = s.recv(262144)
                if not chunk:
                    break
                buf += chunk
    except OSError:
        raise HostError(MOD_DOWN, "mod_down") from None
    if not buf:
        raise HostError(MOD_DOWN, "mod_down")
    return buf.decode("utf-8", errors="replace").strip()


def live_call(op: str, args: dict, send=None) -> dict:
    line = "WEB " + json.dumps({"op": op, "args": args}, ensure_ascii=False, separators=(",", ":"))
    reply = (send or _send)(line)
    if reply.strip().upper() == "UNKNOWN":
        raise HostError(MOD_OLD, "mod_old")
    try:
        d = json.loads(reply)
    except ValueError:
        raise HostError(f"плохой ответ мода: {reply[:120]}") from None
    if not isinstance(d, dict):
        raise HostError("плохой ответ мода")
    if not d.get("ok"):
        raise HostError(str(d.get("error") or "ошибка"), str(d.get("code") or ""))
    d.pop("ok", None)
    return d


def op(name: str, /, **args: Any) -> dict:
    """One mod op: live -> the mod port, sandbox -> the demo module; refusals -> HTTPException."""
    try:
        if ctx.live():
            return live_call(name, args)
        from main_ui.sandbox import mod_profiles as sb
        h = ctx.host()
        with h.lock:
            d = sb.call(h.state, name, dict(args))
        d = dict(d)
        d["mock"] = True
        return d
    except HostError as e:
        if e.code == "mod_down":
            raise HTTPException(503, {"detail": e.text, "code": e.code})
        if e.code == "mod_old":
            raise HTTPException(501, {"detail": e.text, "code": e.code})
        raise ctx.to_http(e)


def _pid(pid: str) -> int:
    try:
        return int(pid)
    except ValueError:
        raise HTTPException(422, "id: номер профиля")


def _ids(body: dict) -> list:
    ids = body.get("ids")
    if not isinstance(ids, list) or not all(isinstance(x, int) or str(x).isdigit() for x in ids):
        raise HTTPException(422, "ids: список номеров профилей")
    return [int(x) for x in ids]


# ── read ──
@router.get("/mod/profiles/state")
def state():
    return op("state")


@router.get("/mod/profiles/candidates")
def candidates():
    return op("candidates")


@router.get("/mod/profiles/tails")
def tails():
    return op("tails")


@router.get("/mod/profiles/jobs/{jid}")
def job(jid: str):
    return op("job", id=jid)


@router.get("/mod/profiles/{pid}/names")
def names(pid: str):
    return op("service_names", id=_pid(pid))


@router.get("/mod/profiles/{pid}/repin")
def repin(pid: str, port: Optional[int] = None, now: Optional[str] = None):
    args: dict = {"id": _pid(pid)}
    if port is not None:
        args["port"] = port
    if now:
        args["now"] = now
    return op("repin", **args)


@router.post("/mod/profiles/{pid}/install_prompt")
def install_prompt(pid: str, body: dict = Body(...)):
    comps = body.get("components")
    if not isinstance(comps, list) or not comps:
        raise HTTPException(422, "components: выберите хотя бы один компонент")
    args: dict = {"id": _pid(pid), "components": [str(x) for x in comps]}
    if body.get("port") not in (None, ""):
        try:
            args["port"] = int(body["port"])
        except (TypeError, ValueError):
            raise HTTPException(422, "port: число")
    if body.get("now"):
        args["now"] = str(body["now"])
    return op("install_prompt", **args)


@router.get("/mod/profiles/{pid}/unpin_check")
def unpin_check(pid: str):
    return op("unpin_check", id=_pid(pid))


# ── view settings (shared with the Tk console: sort_default, button order, Desktop shortcuts) ──
@router.put("/mod/profiles/order")
def order(body: dict = Body(...)):
    return op("order", ids=_ids(body))


@router.put("/mod/profiles/view")
def view(body: dict = Body(...)):
    out: dict = {}
    if "sort_default" in body:
        out.update(op("sort_default", on=bool(body["sort_default"])))
    if "buttons" in body:
        if not isinstance(body["buttons"], list):
            raise HTTPException(422, "buttons: список")
        out.update(op("buttons", order=[str(x) for x in body["buttons"]]))
    if "desktop_shortcuts" in body:
        out.update(op("desktop_shortcuts", on=bool(body["desktop_shortcuts"])))
    if not out:
        raise HTTPException(422, "нечего менять: sort_default / buttons / desktop_shortcuts")
    return out


# ── profiles ──
@router.post("/mod/profiles/create")
def create(body: Optional[dict] = Body(None)):
    port = (body or {}).get("port")
    return op("create", **({"port": int(port)} if port not in (None, "") else {}))


@router.patch("/mod/profiles/{pid}")
def edit(pid: str, body: dict = Body(...)):
    """One field at a time: name | logical | email | manual_ip | agy."""
    i = _pid(pid)
    if "name" in body:
        return op("rename", id=i, name=str(body["name"] or ""))
    if "logical" in body:
        return op("logical", id=i, value=str(body["logical"]))
    if "email" in body:
        return op("email", id=i, text=str(body["email"] or ""))
    if "manual_ip" in body:
        return op("manual_ip", id=i, text=str(body["manual_ip"] or ""))
    if "agy" in body:
        return op("agy", id=i, on=bool(body["agy"]))
    raise HTTPException(422, "поле: name / logical / email / manual_ip / agy")


@router.post("/mod/profiles/{pid}/pin")
def pin(pid: str, body: dict = Body(...)):
    try:
        port = int(body.get("port"))
    except (TypeError, ValueError):
        raise HTTPException(422, "port: число")
    return op("pin", id=_pid(pid), port=port)


@router.post("/mod/profiles/{pid}/unpin")
def unpin(pid: str):
    return op("unpin", id=_pid(pid))


@router.post("/mod/profiles/{pid}/check_ip")
def check_ip(pid: str, body: Optional[dict] = Body(None)):
    return op("check_ip", id=_pid(pid), bridge=bool((body or {}).get("bridge")))


@router.post("/mod/profiles/{pid}/launch")
def launch(pid: str, body: dict = Body(...)):
    kind = str(body.get("kind") or "")
    if kind not in ("cli", "gui", "wslcli", "chrome", "agy"):
        raise HTTPException(422, "kind: cli / gui / wslcli / chrome / agy")
    return op("launch", id=_pid(pid), kind=kind)


@router.post("/mod/profiles/on_bridge")
def on_bridge(body: dict = Body(...)):
    sid = str(body.get("sid") or "")
    if not sid:
        raise HTTPException(422, "sid: служебное имя узла")
    return op("on_bridge", sid=sid, on=bool(body.get("on")))


@router.post("/mod/profiles/delete_prompt")
def delete_prompt(body: dict = Body(...)):
    return op("delete_prompt", ids=_ids(body))


@router.post("/mod/profiles/tails/recheck")
def tails_recheck():
    return op("tails_recheck")


@router.post("/mod/profiles/wsl_gui/confirm")
def wsl_gui_confirm(body: dict = Body(...)):
    return op("wsl_gui_confirm", ids=_ids(body))


@router.post("/mod/profiles/wsl_gui/update")
def wsl_gui_update(body: dict = Body(...)):
    return op("wsl_gui_update", ids=_ids(body))


@router.post("/mod/profiles/wsl_restart")
def wsl_restart():
    return op("wsl_restart")


def live_ipc_call(cmd: str, payload: dict, send=None) -> dict:
    """Send ``IPC <cmd> <json>`` directly to the running profiles mod control port."""
    line = f"IPC {cmd} " + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    reply = (send or _send)(line)
    if reply.strip().upper() == "UNKNOWN":
        raise HostError(MOD_OLD, "mod_old")
    try:
        d = json.loads(reply)
    except ValueError:
        raise HostError(f"плохой ответ мода: {reply[:120]}") from None
    if not isinstance(d, dict):
        raise HostError("плохой ответ мода")
    if not d.get("ok"):
        raise HostError(str(d.get("error") or "ошибка"), str(d.get("code") or ""))
    return d


def _load_profiles_backup_mod():
    """Load mods/profiles/profiles_backup.py directly for offline fallback or sandbox."""
    project_root = Path(__file__).resolve().parents[3]
    mod_path = project_root / "mods" / "profiles" / "profiles_backup.py"
    if not mod_path.is_file():
        raise HostError("модуль profiles_backup.py не найден", "mod_missing")
    spec = importlib.util.spec_from_file_location("_v2s_profiles_backup", mod_path)
    if spec is None or spec.loader is None:
        raise HostError("не удалось загрузить profiles_backup.py", "mod_missing")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _backup_http_error(e: HostError) -> HTTPException:
    if e.code in ("bad_args", "bad_payload", "bad_format", "password_required", "decrypt_failed"):
        return HTTPException(422, {"detail": e.text, "code": e.code})
    if e.code == "mod_down":
        return HTTPException(503, {"detail": e.text, "code": e.code})
    if e.code == "mod_old":
        return HTTPException(501, {"detail": e.text, "code": e.code})
    return ctx.to_http(e)


def _live_nodes_for_backup() -> Optional[list]:
    d = ctx.try_call("nodes.list")
    if isinstance(d, dict) and isinstance(d.get("nodes"), list):
        return d["nodes"]
    return None


def _do_backup_export(body: Optional[dict]) -> dict:
    b = body or {}
    password = str(b.get("password") or "")
    try:
        if ctx.live():
            try:
                res = live_ipc_call("SP_BACKUP_EXPORT", {"password": password})
                res.setdefault("ok", True)
                return res
            except HostError as e:
                if e.code not in ("mod_down", "mod_old"):
                    raise
                pb = _load_profiles_backup_mod()
                try:
                    return pb.export_profiles(password=password, source_app="vless2socks")
                except pb.ProfilesBackupError as be:
                    raise HostError(str(be), be.code) from None
        from main_ui.sandbox import mod_profiles as sb

        h = ctx.host()
        with h.lock:
            d = sb.call(h.state, "backup_export", {"password": password})
        d = dict(d)
        d["ok"] = True
        d["mock"] = True
        return d
    except HostError as e:
        raise _backup_http_error(e)


def _do_backup_import(body: dict) -> dict:
    b = body or {}
    data_b64 = str(b.get("data_b64") or "")
    password = str(b.get("password") or "")
    mode = str(b.get("mode") or "merge")
    if not data_b64.strip():
        raise HTTPException(422, {"detail": "data_b64: обязательное поле", "code": "bad_args"})
    if mode not in ("merge", "replace"):
        raise HTTPException(422, {"detail": "mode: merge или replace", "code": "bad_args"})
    try:
        if ctx.live():
            try:
                res = live_ipc_call(
                    "SP_BACKUP_IMPORT",
                    {"data_b64": data_b64, "password": password, "mode": mode},
                )
                res.setdefault("ok", True)
                return res
            except HostError as e:
                if e.code not in ("mod_down", "mod_old"):
                    raise
                pb = _load_profiles_backup_mod()
                try:
                    return pb.import_profiles(
                        data_b64,
                        password=password,
                        mode=mode,
                        nodes=_live_nodes_for_backup(),
                    )
                except pb.ProfilesBackupError as be:
                    raise HostError(str(be), be.code) from None
        from main_ui.sandbox import mod_profiles as sb

        h = ctx.host()
        with h.lock:
            d = sb.call(h.state, "backup_import", {"data_b64": data_b64, "password": password, "mode": mode})
        d = dict(d)
        d["ok"] = True
        d["mock"] = True
        return d
    except HostError as e:
        raise _backup_http_error(e)


@backup_router.post("/export")
def profiles_backup_export(body: Optional[dict] = Body(default=None)):
    return _do_backup_export(body)


@backup_router.post("/import")
def profiles_backup_import(body: dict = Body(...)):
    return _do_backup_import(body)


@router.post("/mod/profiles/backup/export")
def mod_profiles_backup_export(body: Optional[dict] = Body(default=None)):
    return _do_backup_export(body)


@router.post("/mod/profiles/backup/import")
def mod_profiles_backup_import(body: dict = Body(...)):
    return _do_backup_import(body)


@router.get("/mod/profiles/_sandbox")
def sandbox_info():
    """Sandbox only (e2e): what the demo "started" (CLI / GUI / Chrome / agy are never started for real)."""
    if ctx.live():
        raise HTTPException(409, "только в песочнице")
    from main_ui.sandbox import mod_profiles as sb
    h = ctx.host()
    with h.lock:
        st = sb._st(h.state)
        return {"launched": list(st["launched"]), "mock": True}
