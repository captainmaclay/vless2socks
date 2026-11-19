"""Context of the main window web API: which host answers the ops (live IPC or the sandbox), errors -> HTTP.

    from main_ui import ctx
    ctx.call("proxies.list", page=1)        # -> dict (ok stripped); refusals raise HTTPException

live: `WEB <json>` to the vless2socks host IPC (127.0.0.1:V2S_IPC_PORT or 10199) -> host_web/<tab>.py.
sandbox: SandboxHost -> main_ui/sandbox/<tab>.py handlers over in-memory demo data (never the user's files,
nothing started, no network). The mode follows server.B.mode (configure()); tests may set_host() a fake.

Errors: code "unknown_op" -> 501 (the running vless2socks is older: restart it to get the new web ops),
"bad_args" -> 422, "token" -> 403, "not_found" -> 404, other refusals -> 409 {detail}; host down -> 503.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import HTTPException

PROJECT = Path(__file__).resolve().parents[3]
HOST_DOWN = "vless2socks не отвечает (хост не запущен)"
HOST_OLD = "запущенный vless2socks не знает эту команду - нужен перезапуск vless2socks"


class HostError(Exception):
    def __init__(self, text: str, code: str = ""):
        super().__init__(text)
        self.text, self.code = text, code


class IpcHost:
    """The live host: one `WEB <json>` line per call."""

    mode = "live"

    def __init__(self, port: Optional[int] = None, timeout: float = 20.0, send=None):
        self.port = port
        self.timeout = timeout
        self._send = send

    def _token(self) -> str:
        try:
            return (PROJECT / "runtime" / "web_token").read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def call(self, op: str, args: dict, danger: bool = False) -> dict:
        req: dict[str, Any] = {"op": op, "args": args}
        if danger:
            tok = self._token()
            if not tok:                                  # web.hello creates it
                self._raw({"op": "web.hello", "args": {}})
                tok = self._token()
            req["token"] = tok
        return self._raw(req)

    def _raw(self, req: dict) -> dict:
        line = "WEB " + json.dumps(req, ensure_ascii=False, separators=(",", ":"))
        if self._send is not None:
            reply = self._send(line)
        else:
            from vless2socks.ipc_server import DEFAULT_IPC_PORT, send_ipc_request
            reply = send_ipc_request(line, port=self.port or DEFAULT_IPC_PORT, timeout=self.timeout)
        if reply is None or reply == "":
            raise HostError(HOST_DOWN, "host_down")
        if reply.strip().upper() in ("UNKNOWN", "NOT SUPPORTED"):
            raise HostError(HOST_OLD, "unknown_op")
        try:
            d = json.loads(reply)
        except ValueError:
            raise HostError(f"плохой ответ хоста: {reply[:120]}")
        if not isinstance(d, dict):
            raise HostError("плохой ответ хоста")
        if not d.get("ok", False):
            raise HostError(str(d.get("error") or "ошибка"), str(d.get("code") or ""))
        return d

    def up(self) -> bool:
        try:
            self._raw({"op": "app.ping", "args": {}})
            return True
        except HostError as e:
            return e.code != "host_down"


class SandboxHost:
    """Demo host: handlers registered by main_ui/sandbox/<tab>.py with @sb_op over SANDBOX.state."""

    mode = "sandbox"

    def __init__(self):
        self.state: dict[str, Any] = {}
        self.lock = threading.RLock()
        self.seed()

    def seed(self) -> None:
        from main_ui import sandbox
        with self.lock:
            self.state = sandbox.seed_all()

    def call(self, op: str, args: dict, danger: bool = False) -> dict:
        from main_ui import sandbox
        fn = sandbox.OPS.get(op)
        if fn is None:
            raise HostError(f"sandbox: нет операции {op}", "unknown_op")
        with self.lock:
            res = fn(self.state, dict(args))
        if not isinstance(res, dict):
            res = {"value": res}
        res.setdefault("ok", True)
        res.setdefault("mock", True)
        return res

    def up(self) -> bool:
        return True


_host_override = None
_hosts: dict[str, Any] = {}


def mode() -> str:
    try:
        import server
        return getattr(server.B, "mode", "sandbox")
    except Exception:
        return os.environ.get("WEBUI_MODE", "sandbox")


def host():
    if _host_override is not None:
        return _host_override
    m = mode()
    if m not in _hosts:
        _hosts[m] = IpcHost() if m == "live" else SandboxHost()
    return _hosts[m]


def set_host(h) -> None:
    """Tests: a fake / fresh host; None - back to the mode's default."""
    global _host_override
    _host_override = h


def reset_sandbox() -> None:
    h = _hosts.get("sandbox")
    if h is not None:
        h.seed()


def live() -> bool:
    return getattr(host(), "mode", "sandbox") == "live"


_STATUS = {"unknown_op": 501, "bad_args": 422, "token": 403, "not_found": 404, "host_down": 503}


def to_http(e: HostError) -> HTTPException:
    return HTTPException(_STATUS.get(e.code, 409), {"detail": e.text, "code": e.code} if e.code else e.text)


def call(op: str, danger: bool = False, **args) -> dict:
    """One op on the current host; the reply without "ok"; refusals -> HTTPException."""
    try:
        d = host().call(op, args, danger=danger)
    except HostError as e:
        raise to_http(e)
    d = dict(d)
    d.pop("ok", None)
    return d


def try_call(op: str, default: Any = None, **args) -> Any:
    """Like call() but None/default instead of raising (pollers, optional data)."""
    try:
        d = host().call(op, args)
        d.pop("ok", None)
        return d
    except HostError:
        return default


# ── SSE: pollers of the tabs -> /api/main/events ──
Poller = Callable[[], list]          # -> [(event name, data dict)]
POLLERS: list[dict] = []


def poller(every: float = 1.0) -> Callable:
    """Register a function () -> [(event, data)] run by the SSE loop every `every` s (in a worker thread).
    It should emit only CHANGES (keep its own last state)."""
    def deco(fn: Poller) -> Poller:
        POLLERS.append({"fn": fn, "every": float(every), "next": 0.0})
        return fn
    return deco


_QUEUES: list = []                    # [(loop, asyncio.Queue)]

#: 19.11.2026 (CPU): the page closes its stream while hidden (minimized / tray); a "navigate" sent with no stream open
#: (a second start shows the window, then navigates) is kept REPLAY_S and handed to the next stream that opens
REPLAY_EVENTS = ("navigate",)
REPLAY_S = 15.0
_PENDING: dict[str, tuple] = {}


def take_pending() -> list:
    """[(event, data)] kept for the next stream (fresh ones only); cleared."""
    import time
    now = time.monotonic()
    out = [(n, d) for n, (at, d) in list(_PENDING.items()) if now - at <= REPLAY_S]
    _PENDING.clear()
    return out


def emit(name: str, data: dict) -> None:
    """From any thread: push one event to every open /api/main/events stream."""
    if name in REPLAY_EVENTS and not _QUEUES:
        import time
        _PENDING[name] = (time.monotonic(), data)
    for loop, q in list(_QUEUES):
        try:
            loop.call_soon_threadsafe(q.put_nowait, (name, data))
        except RuntimeError:
            pass
