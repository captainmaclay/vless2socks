"""The main window web API: /api/main/... (docs/main/API_MAIN.md).

Each tab: main_ui/<tab>.py with `router = APIRouter()` (paths relative to /api/main, e.g. "/proxies/{sid}") and
optional @ctx.poller functions for SSE. This module includes every tab router present and serves:
    GET  /api/main/meta     {mode, sandbox, host_up, tabs:[...]}
    GET  /api/main/events   SSE: the pollers' events + ctx.emit(); "host" {up} on change
    POST /api/main/sandbox/reset
"""

from __future__ import annotations

import asyncio
import importlib
import json
import threading
import time

from fastapi import APIRouter, HTTPException, Request
from sse_starlette.sse import EventSourceResponse

from main_ui import ctx

TABS = ("nodes", "app", "overview", "proxies", "mods", "settings", "backup", "wsl", "update",
        "mod_profiles", "mod_apps")    # web sections of the mods "Профиль" / "Приложения" (#/mods/profiles|apps)

router = APIRouter(prefix="/api/main", tags=["main"])
_loaded: list[str] = []

for _tab in TABS:
    try:
        _m = importlib.import_module(f"main_ui.{_tab}")
    except ModuleNotFoundError as _e:
        if _e.name != f"main_ui.{_tab}":
            raise
        continue
    if hasattr(_m, "router"):
        router.include_router(_m.router)
        _loaded.append(_tab)


@router.get("/meta")
def meta():
    h = ctx.host()
    return {"mode": h.mode, "sandbox": h.mode == "sandbox", "host_up": h.up(), "tabs": _loaded}


@router.post("/sandbox/reset")
def sandbox_reset():
    if ctx.live():
        raise HTTPException(409, "только в песочнице")
    ctx.reset_sandbox()
    return {"ok": True}


#: the loop tick and the host liveness ping period: 0.25 s both, as before 19.11.2026 (the UI is as fresh as before
#: while it is shown; the loop runs only while a /api/main/events stream is open, and the page closes its streams
#: while hidden - frontend lib/visibility.ts)
LOOP_TICK_S = 0.25
HOST_EVERY_S = 0.25

_loop_lock = threading.Lock()
_loop_thread: threading.Thread | None = None


def _run_pollers(now: float) -> list:
    out = []
    for p in ctx.POLLERS:
        if now < p["next"]:
            continue
        p["next"] = now + p["every"]
        try:
            out.extend(p["fn"]() or [])
        except Exception as e:                      # noqa: BLE001 - one bad poller must not kill the stream
            out.append(("poller_error", {"poller": getattr(p["fn"], "__name__", "?"), "error": str(e)}))
    return out


def _poll_loop() -> None:
    """ONE background loop for all streams: pollers return only changes, so they must run once and be
    broadcast via ctx.emit to every open queue (a per-stream loop would hand each change to one stream only)."""
    global _loop_thread
    last_up = None
    ping_at = 0.0
    while True:
        with _loop_lock:
            if not ctx._QUEUES:
                _loop_thread = None
                return
        now = time.monotonic()
        if now >= ping_at:                          # app.ping every HOST_EVERY_S
            ping_at = now + HOST_EVERY_S
            try:
                up = ctx.host().up()
            except Exception:                       # noqa: BLE001
                up = False
            if up != last_up:
                last_up = up
                ctx.emit("host", {"up": up})
        for name, data in _run_pollers(time.monotonic()):
            ctx.emit(name, data)
        time.sleep(LOOP_TICK_S)


def _ensure_loop() -> None:
    global _loop_thread
    with _loop_lock:
        if _loop_thread is None:
            _loop_thread = threading.Thread(target=_poll_loop, name="main-ui-pollers", daemon=True)
            _loop_thread.start()


@router.get("/events")
async def events(request: Request):
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue()
    entry = (loop, q)

    async def gen():
        with _loop_lock:
            ctx._QUEUES.append(entry)
        _ensure_loop()
        try:
            up = await asyncio.to_thread(lambda: ctx.host().up())
            yield {"event": "host", "data": json.dumps({"up": up})}
            for name, data in ctx.take_pending():
                yield {"event": name, "data": json.dumps(data, ensure_ascii=False, default=str)}
            while True:
                if await request.is_disconnected():
                    break
                try:
                    name, data = await asyncio.wait_for(q.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                yield {"event": name, "data": json.dumps(data, ensure_ascii=False, default=str)}
        finally:
            with _loop_lock:
                if entry in ctx._QUEUES:
                    ctx._QUEUES.remove(entry)
    return EventSourceResponse(gen())
