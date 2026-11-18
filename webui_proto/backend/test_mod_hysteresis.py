"""17.11.2026 (CHECKPOINT_chains_diag_20261117_0315.xml, finding 2 / H4 and finding 1 / H3, the web side):
- LiveRuntime.poll_once: the mod's port refuses (nothing listens) -> mod_up False at once; the mod took the connection
  but timed out (busy: 40 probe threads, the GIL) -> mod_up False only after DOWN_AFTER_SOFT_MISSES polls in a row;
- ModClient: a failed connect is ModError.refused, a read timeout is not;
- POST /api/mod/start (non-blocking start of a stopped mod; mods_disabled / mods_watchdog), POST /api/mod/show_tk
  starts a stopped mod first instead of 503.

    webui_proto\\.venv\\Scripts\\python.exe -m pytest webui_proto\\backend\\test_mod_hysteresis.py -q
"""

from __future__ import annotations

import socket
import threading
import time

import pytest

import runtime as rtm
import server
from mod_client import ModClient, ModError
from test_live import live  # noqa: F401  (the fixture: a fake mod + live backend on a temp settings.json)


class _Client:
    """ModClient stand-in: raises what `plan` says per poll (None - answers)."""

    def __init__(self, plan):
        self.plan = list(plan)

    def _next(self):
        e = self.plan.pop(0) if self.plan else None
        if e is not None:
            raise e

    def views(self):
        self._next()
        return [{"id": "chain-1"}]

    def state(self):
        return {"chain-1": {"running": True}}

    def version(self):
        return "1"


def _soft():
    return ModError("TimeoutError: timed out")


def _hard():
    return ModError("ConnectionRefusedError", refused=True)


def test_timeouts_need_three_in_a_row():
    rt = rtm.LiveRuntime(_Client([None, _soft(), _soft(), _soft()]))
    rt.poll_once()
    assert rt.mod_up is True
    rt.poll_once()
    rt.poll_once()
    assert rt.mod_up is True and "chain-1" in rt.views            # the last answer kept
    rt.poll_once()
    assert rt.mod_up is False and rt.views == {}


def test_an_answer_resets_the_count():
    rt = rtm.LiveRuntime(_Client([None, _soft(), _soft(), None, _soft(), _soft()]))
    for _ in range(6):
        rt.poll_once()
    assert rt.mod_up is True


def test_refused_is_down_at_once():
    rt = rtm.LiveRuntime(_Client([None, _hard()]))
    rt.poll_once()
    rt.poll_once()
    assert rt.mod_up is False


def test_down_mod_stays_down_on_timeouts():
    rt = rtm.LiveRuntime(_Client([_soft()]))
    rt.poll_once()
    assert rt.mod_up is False


def test_client_connect_failure_is_refused_read_timeout_is_not():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    port = s.getsockname()[1]
    s.close()
    with pytest.raises(ModError) as e:
        ModClient(port=port, connect_s=3.0).request("PING")
    assert e.value.refused is True
    srv = socket.socket()                                      # takes the connection, never answers
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        with pytest.raises(ModError) as e:
            ModClient(port=srv.getsockname()[1], read_s=0.3).request("PING")
        assert e.value.refused is False
    finally:
        srv.close()


def test_defaults_are_raised():
    import mod_client
    assert mod_client.CONNECT_S >= 2.0 and mod_client.READ_S >= 6.0 and mod_client.VIEWS_S >= 8.0


# ── POST /api/mod/start, /api/mod/show_tk ──
@pytest.fixture()
def starter(monkeypatch):
    calls = []
    ev = threading.Event()

    def start():
        calls.append(time.time())
        ev.set()
        return True
    monkeypatch.setattr(server, "MOD_STARTER", start)
    return calls, ev


def test_start_when_down(live, starter):  # noqa: F811
    calls, ev = starter
    live.mod.close()
    server.B.rt.poll_once()
    assert server.B.rt.mod_up is False
    r = live.c.post("/api/mod/start", json={}).json()
    assert r["ok"] is True and r["started"] is True
    assert ev.wait(10) and len(calls) == 1


def test_start_when_up_does_nothing(live, starter):  # noqa: F811
    calls, _ev = starter
    server.B.rt.poll_once()
    r = live.c.post("/api/mod/start", json={"auto": True}).json()
    assert r["started"] is False and r.get("up") is True and calls == []


def test_start_refused_when_disabled_or_watchdog_off(live, starter):  # noqa: F811
    calls, _ev = starter
    live.mod.close()
    server.B.rt.poll_once()
    live.set_("mods_watchdog", False)
    assert live.c.post("/api/mod/start", json={"auto": True}).json()["reason"] == "watchdog_off"
    live.set_("mods_disabled", ["chains"])
    assert live.c.post("/api/mod/start", json={}).json()["reason"] == "disabled"
    assert live.c.post("/api/mod/show_tk").status_code == 503
    assert calls == []


def test_show_tk_starts_a_stopped_mod_first(live, monkeypatch):  # noqa: F811
    port = live.mod.port
    live.mod.close()
    server.B.rt.poll_once()
    assert server.B.rt.mod_up is False
    from test_live import FakeMod
    holder = {}

    def start():                                               # the mod comes up on its port
        m = FakeMod.__new__(FakeMod)
        m.lines, m.views, m.state = [], {}, {}
        m.sock = socket.socket()
        m.sock.bind(("127.0.0.1", port))
        m.sock.listen(16)
        m.port, m.alive = port, True
        threading.Thread(target=m._serve, daemon=True).start()
        holder["m"] = m
        return True
    monkeypatch.setattr(server, "MOD_STARTER", start)
    r = live.c.post("/api/mod/show_tk")
    try:
        assert r.status_code == 200, r.text
        assert "SHOW_TK" in holder["m"].lines
    finally:
        holder["m"].close()
