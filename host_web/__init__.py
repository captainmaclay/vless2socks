"""Host side of the main window web UI (webui_proto, docs/main/SPEC.md, API_MAIN.md).

One IPC command: `WEB <json>` (vless2socks/ipc_server.py, gui.py _ipc_on_command) with
    {"op": "<tab>.<name>", "args": {...}, "token": "<runtime/web_token>"?}
-> one line of JSON: {"ok": true, ...} or {"ok": false, "error": "<text>", "code"?: "<code>"}.

Handlers live one module per tab (overview.py, proxies.py, mods.py, settings.py, backup.py, wsl.py, update.py) and
register with @op. By default a handler runs on the Tk thread (app._ipc_on_gui, waits up to 15 s); tk=False - in
the IPC thread (only for reads that touch no Tk state). danger=True - the request must carry the token from
runtime/web_token (written by the host on the first WEB call; readable by the local user only, the port itself has
no auth). Handlers never return proxy links, keys or passwords unless the op is documented as a secret one.
"""

from __future__ import annotations

import importlib
import json
import os
import secrets
import threading
from pathlib import Path
from typing import Any, Callable, Optional

API_VERSION = 1
TABS = ("nodes", "app", "overview", "proxies", "mods", "settings", "backup", "wsl", "update")

_OPS: dict[str, dict] = {}
_loaded = False
_lock = threading.Lock()


class WebError(Exception):
    """A refusal with a user-facing (Russian) text: -> {"ok": false, "error": text, "code": code}."""

    def __init__(self, text: str, code: str = ""):
        super().__init__(text)
        self.text = text
        self.code = code


def op(name: str, *, tk: bool = True, danger: bool = False) -> Callable:
    """Register handler(app, args: dict) -> dict (the "ok" key is added when missing)."""
    def deco(fn: Callable) -> Callable:
        _OPS[name] = {"fn": fn, "tk": tk, "danger": danger}
        return fn
    return deco


def _load() -> None:
    global _loaded
    with _lock:
        if _loaded:
            return
        for tab in TABS:
            try:
                importlib.import_module(f"host_web.{tab}")
            except ModuleNotFoundError as e:
                if e.name != f"host_web.{tab}":
                    raise
        _loaded = True


def token_path() -> Path:
    from vless2socks.paths import APP_DIR
    return Path(APP_DIR) / "runtime" / "web_token"


def token(create: bool = True) -> str:
    """The danger-op token (runtime/web_token); created on first use."""
    p = token_path()
    try:
        t = p.read_text(encoding="utf-8").strip()
        if t:
            return t
    except OSError:
        pass
    if not create:
        return ""
    t = secrets.token_hex(16)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(t, encoding="utf-8")
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    except OSError:
        pass
    return t


def ops() -> list[str]:
    _load()
    return sorted(_OPS)


def _reply(obj: Any) -> str:
    if not isinstance(obj, dict):
        obj = {"value": obj}
    obj.setdefault("ok", True)
    return json.dumps(obj, ensure_ascii=False, default=str)


def _err(text: str, code: str = "") -> str:
    d = {"ok": False, "error": text}
    if code:
        d["code"] = code
    return json.dumps(d, ensure_ascii=False)


def call(app, name: str, args: Optional[dict] = None) -> dict:
    """Run one op in the CURRENT thread (tests, and handlers calling each other)."""
    _load()
    spec = _OPS.get(name)
    if spec is None:
        raise WebError(f"unknown op {name}", "unknown_op")
    res = spec["fn"](app, dict(args or {}))
    if not isinstance(res, dict):
        res = {"value": res}
    res.setdefault("ok", True)
    return res


#: 19.11.2026 (CPU): the read-only ops the web view polls / re-reads (overview.state ~450 ms on the Tk thread with
#: ~160 nodes; py-spy: a stat of settings.json per get_setting per card, several per card) run in one
#: settings_manager.read_scope: a write of another process is seen by the next request, of this process at once.
READ_SCOPE_OPS = frozenset({"overview.state", "overview.rev", "nodes.states", "app.state", "mods.state"})


def handle(app, raw: str) -> str:
    """The WEB command: parse, check, run (Tk thread unless tk=False), reply one JSON line."""
    try:
        req = json.loads(raw or "{}")
    except ValueError:
        return _err("bad json", "bad_args")
    if not isinstance(req, dict) or not isinstance(req.get("op"), str):
        return _err("bad arguments", "bad_args")
    name = req["op"]
    args = req.get("args") or {}
    if not isinstance(args, dict):
        return _err("bad arguments", "bad_args")
    if name == "web.hello":                      # also creates runtime/web_token for the local backend to read
        token()
        return _reply({"api": API_VERSION, "ops": ops()})
    _load()
    spec = _OPS.get(name)
    if spec is None:
        return _err(f"unknown op {name}", "unknown_op")
    if spec["danger"] and not secrets.compare_digest(str(req.get("token") or ""), token()):
        return _err("нужно подтверждение (token)", "token")

    def run() -> str:
        try:
            if name in READ_SCOPE_OPS:            # one stat of settings.json per reply (settings_manager.read_scope)
                import settings_manager
                with settings_manager.read_scope():
                    return _reply(spec["fn"](app, args))
            return _reply(spec["fn"](app, args))
        except WebError as e:
            return _err(e.text, e.code)
        except (KeyError, ValueError, TypeError) as e:
            return _err(f"bad arguments: {e}", "bad_args")

    if spec["tk"] and hasattr(app, "_ipc_on_gui"):
        return app._ipc_on_gui(run)
    try:
        return run()
    except Exception as e:                       # noqa: BLE001 - the IPC thread must answer
        return _err(str(e) or type(e).__name__)
