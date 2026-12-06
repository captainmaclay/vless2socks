"""Pytest API tests for Main Node TUN modes (slot 1 & slot 2) in webui_proto/backend/server.py."""

import importlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND_DIR = Path(__file__).resolve().parent
REPO_ROOT = BACKEND_DIR.parent.parent
for _p in (str(BACKEND_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _make_nodes():
    """Synthetic isolated nodes: 4 VLESS + 5 AmneziaWG with distinct hosts."""
    nodes = []
    for i in range(1, 5):
        nodes.append({
            "sid": f"vless-{i}",
            "name": f"VLESS-{i}",
            "proto": "vless",
            "port": 10810 + i,
            "host": f"198.51.100.{i}",
            "running": True,
        })
    for i in range(1, 6):
        nodes.append({
            "sid": f"awg-{i}",
            "name": f"AWG-{i}",
            "proto": "amneziawg",
            "port": 10820 + i,
            "host": f"203.0.113.{i}",
            "running": True,
        })
    return nodes


@pytest.fixture()
def env(tmp_path):
    """Isolated sandbox TestClient with synthetic VLESS + AWG nodes."""
    os.environ["PROTO_DATA_DIR"] = str(tmp_path)
    import chains_model
    importlib.reload(chains_model)
    import server
    server = importlib.reload(server)
    server.configure("sandbox")

    # Replace copied sandbox nodes with deterministic synthetic nodes
    nodes = _make_nodes()
    server.NODES_FILE.write_text(json.dumps(nodes, ensure_ascii=False), encoding="utf-8")

    # Clean sandbox settings & chains so tests never depend on live state
    server.B.set_(server.PARALLEL_DEFAULT_KEY, False)
    server.B.set_(server.PARALLEL_NODES_KEY, True)
    server.B.set_(server.RESERVE_POOL_KEY, {"nodes": [], "auto": False, "default_all": False})
    server.B.set_(server.RESERVE2_KEY, {"enabled": False, "default_all": False})
    server.B.set_(server.DONOR_KEY, True)
    server.B.set_(server.SPEED_KEY, "max")
    server.B.set_(server.SYSTUN_KEY, dict(server.SYSTUN_DEFAULTS))
    server.chain_speed.invalidate()

    data = server.cm.empty()
    server.cm.save(data, server.B.set_)

    orig_default = server.cm.parallel_main_default
    server.cm.parallel_main_default = lambda get=None: orig_default(get or server.B.get)

    from fastapi.testclient import TestClient
    try:
        yield TestClient(server.app), server
    finally:
        server.cm.parallel_main_default = orig_default


def _get_chain(client, cid):
    st = client.get("/api/state").json()
    return next((c for c in st["chains"] if c["id"] == cid), None)


def test_defaults_and_mode_info_shape(env):
    c, _ = env
    st = c.get("/api/settings/system_tun").json()
    assert st["mode"] == "manual"
    assert st["entry_sets"] == []
    assert st["exit_sets"] == []
    assert st["mode2"] == "manual"
    assert st["entry_sets2"] == []
    assert st["exit_sets2"] == []

    for key in ("mode_info", "mode_info2"):
        info = st[key]
        assert info["mode"] == "manual"
        assert info["vless_count"] == 4
        assert info["awg_count"] == 5
        assert set(info["modes"]) == {
            "manual",
            "triple_vless_awg",
            "triple_awg_awg",
            "dual_awg_dual_awg",
        }
        for m, opt in info["modes"].items():
            assert opt["ready"] is True, f"mode {m} should be ready with 4 VLESS + 5 AWG"
            assert opt["degraded"] is False
        assert isinstance(info["entries"], list)
        assert isinstance(info["exits"], list)
        assert isinstance(info["warning"], str)

    state_st = c.get("/api/state").json()["system_tun"]
    assert state_st["mode"] == "manual"
    assert state_st["mode2"] == "manual"
    assert "mode_info" in state_st and "mode_info2" in state_st


@pytest.mark.parametrize("payload", [
    {"mode": "invalid_mode"},
    {"mode": 123},
    {"mode": True},
    {"mode": None},
    {"mode2": "bogus"},
    {"mode2": []},
    {"entry_sets": "set-1"},
    {"entry_sets": [1, 2]},
    {"exit_sets": {"a": 1}},
    {"entry_sets2": "not-a-list"},
    {"exit_sets2": [None]},
])
def test_put_validation_422(env, payload):
    c, _ = env
    r = c.put("/api/settings/system_tun", json=payload)
    assert r.status_code == 422


def test_sets_normalization_and_corrupted_raw(env):
    c, server = env
    r = c.put("/api/settings/system_tun", json={
        "entry_sets": [" set-a ", "", "set-a", "set-b", "  "],
        "exit_sets": ["set-x", " set-x "],
        "entry_sets2": [" set-2a ", "set-2b", "set-2a"],
        "exit_sets2": ["  ", "set-2x"],
    })
    assert r.status_code == 200
    j = r.json()
    assert j["entry_sets"] == ["set-a", "set-b"]
    assert j["exit_sets"] == ["set-x"]
    assert j["entry_sets2"] == ["set-2a", "set-2b"]
    assert j["exit_sets2"] == ["set-2x"]

    # Corrupt raw settings and ensure systun_settings() normalizes safely
    raw = server.B.get(server.SYSTUN_KEY, {})
    raw["mode"] = "unknown"
    raw["mode2"] = 999
    raw["entry_sets"] = "broken"
    raw["exit_sets2"] = [" ok ", 42, "", "ok"]
    server.B.set_(server.SYSTUN_KEY, raw)

    norm = server.systun_settings()
    assert norm["mode"] == "manual"
    assert norm["mode2"] == "manual"
    assert norm["entry_sets"] == []
    assert norm["exit_sets2"] == ["ok"]


def test_preconfigure_mode_while_disabled_then_enable(env):
    c, _ = env
    # Chain 1 does not exist yet; choosing mode while disabled just stores it
    r = c.put("/api/settings/system_tun", json={"mode": "triple_awg_awg"})
    assert r.status_code == 200
    j = r.json()
    assert j["enabled"] is False
    assert j["mode"] == "triple_awg_awg"
    assert j["chain"] is None

    # Enabling builds slot 1 chain in triple_awg_awg mode
    r2 = c.put("/api/settings/system_tun", json={"enabled": True})
    assert r2.status_code == 200
    j2 = r2.json()
    assert j2["enabled"] is True
    assert j2["mode"] == "triple_awg_awg"
    assert j2["chain"] is not None

    ch = _get_chain(c, j2["chain"])
    assert ch is not None
    assert len(ch["hops"]) == 2
    h0, h1 = ch["hops"][0], ch["hops"][1]
    assert h0["ref"].startswith("awg-")
    assert len(h0.get("parallel") or []) == 2
    assert h1["ref"].startswith("awg-")
    assert h1["reserve"] is True
    entry_sids = {h0["ref"], *(p["sid"] for p in h0["parallel"])}
    assert len(entry_sids) == 3
    assert h1["ref"] not in entry_sids


def test_all_four_modes_slot1_and_runtime_sync(env):
    c, server = env
    # Start enabled in triple_vless_awg
    r = c.put("/api/settings/system_tun", json={"enabled": True, "mode": "triple_vless_awg"})
    assert r.status_code == 200
    j = r.json()
    cid = j["chain"]
    assert cid is not None
    assert j["mode"] == "triple_vless_awg"
    assert j["mode_info"]["mode"] == "triple_vless_awg"
    assert len(j["mode_info"]["entries"]) == 3
    assert len(j["mode_info"]["exits"]) == 1

    ch = _get_chain(c, cid)
    assert len(ch["hops"]) == 2
    assert ch["hops"][0]["ref"].startswith("vless-")
    assert len(ch["hops"][0].get("parallel") or []) == 2
    assert ch["hops"][1]["ref"].startswith("awg-")
    assert ch["hops"][1]["reserve"] is True

    # Bring chain up in sandbox runtime and switch mode -> must rebuild & stay up
    raw_c1 = server.systun_chain(server.load_data(), slot=1)
    server.B.rt.set_up(cid, raw_c1)
    assert server.B.rt.rt(raw_c1)["state"] == "up"

    # Switch to triple_awg_awg
    r2 = c.put("/api/settings/system_tun", json={"mode": "triple_awg_awg"})
    assert r2.status_code == 200
    j2 = r2.json()
    assert j2["mode"] == "triple_awg_awg"
    assert len(j2["mode_info"]["entries"]) == 3
    assert len(j2["mode_info"]["exits"]) == 1
    ch2 = _get_chain(c, cid)
    assert ch2["state"] == "up"
    assert ch2["hops"][0]["ref"].startswith("awg-")
    assert len(ch2["hops"][0].get("parallel") or []) == 2
    assert ch2["hops"][1]["ref"].startswith("awg-")
    assert len(ch2["hops"][1].get("parallel") or []) == 0

    # Switch to dual_awg_dual_awg
    r3 = c.put("/api/settings/system_tun", json={"mode": "dual_awg_dual_awg"})
    assert r3.status_code == 200
    j3 = r3.json()
    assert j3["mode"] == "dual_awg_dual_awg"
    assert len(j3["mode_info"]["entries"]) == 2
    assert len(j3["mode_info"]["exits"]) == 2
    ch3 = _get_chain(c, cid)
    assert ch3["state"] == "up"
    assert len(ch3["hops"]) == 2
    h0, h1 = ch3["hops"][0], ch3["hops"][1]
    e_sids = {h0["ref"], *(p["sid"] for p in h0.get("parallel") or [])}
    x_sids = {h1["ref"], *(p["sid"] for p in h1.get("parallel") or [])}
    assert len(e_sids) == 2
    assert len(x_sids) == 2
    assert e_sids.isdisjoint(x_sids)

    # Switch back to manual: setting stored, existing hops preserved
    r4 = c.put("/api/settings/system_tun", json={"mode": "manual"})
    assert r4.status_code == 200
    j4 = r4.json()
    assert j4["mode"] == "manual"
    assert j4["mode_info"]["mode"] == "manual"
    ch4 = _get_chain(c, cid)
    assert len(ch4["hops"]) == 2


def test_slot1_and_slot2_independent_modes_and_sets(env):
    c, _ = env
    # Create user sets for VLESS and AWG
    s_vless = c.post("/api/sets", json={
        "name": "MyVLESS", "types": ["vless"], "proxies": ["vless-2", "vless-3", "vless-4"],
    }).json()["id"]
    s_awg_in = c.post("/api/sets", json={
        "name": "AwgIn", "types": ["amneziawg"], "proxies": ["awg-1", "awg-2"],
    }).json()["id"]
    s_awg_out = c.post("/api/sets", json={
        "name": "AwgOut", "types": ["amneziawg"], "proxies": ["awg-4", "awg-5"],
    }).json()["id"]

    # Configure slot 1 = triple_vless_awg with sets, slot 2 = dual_awg_dual_awg with sets
    r = c.put("/api/settings/system_tun", json={
        "enabled": True,
        "mode": "triple_vless_awg",
        "entry_sets": [s_vless],
        "exit_sets": [s_awg_out],
        "main2_enabled": True,
        "mode2": "dual_awg_dual_awg",
        "entry_sets2": [s_awg_in],
        "exit_sets2": [s_awg_out],
    })
    assert r.status_code == 200
    j = r.json()
    assert j["mode"] == "triple_vless_awg"
    assert j["entry_sets"] == [s_vless]
    assert j["exit_sets"] == [s_awg_out]
    assert j["mode2"] == "dual_awg_dual_awg"
    assert j["entry_sets2"] == [s_awg_in]
    assert j["exit_sets2"] == [s_awg_out]
    assert j["chain"] is not None and j["chain2"] is not None
    assert j["chain"] != j["chain2"]

    # Verify slot 1 respected sets
    e1 = {x["sid"] for x in j["mode_info"]["entries"]}
    x1 = {x["sid"] for x in j["mode_info"]["exits"]}
    assert e1 == {"vless-2", "vless-3", "vless-4"}
    assert x1 <= {"awg-4", "awg-5"} and len(x1) == 1

    # Verify slot 2 respected sets and avoided slot 1's reserved AWG exit (no key collision!)
    e2 = {x["sid"] for x in j["mode_info2"]["entries"]}
    x2 = {x["sid"] for x in j["mode_info2"]["exits"]}
    assert e2 == {"awg-1", "awg-2"}
    assert x2 <= {"awg-4", "awg-5"} and len(x2) >= 1 and x2.isdisjoint(x1)


def test_live_side_effects_on_mode_change(env, monkeypatch):
    c, server = env
    # Create slot 1 chain first in sandbox
    r = c.put("/api/settings/system_tun", json={"enabled": True, "mode": "triple_vless_awg"})
    assert r.status_code == 200
    c1_id = r.json()["chain"]
    assert c1_id is not None

    # Simulate live mode side effects
    calls = []

    class FakeMod:
        def refresh(self):
            calls.append(("refresh",))

        def restart(self, cids):
            calls.append(("restart", list(cids)))

        def start(self, cid):
            calls.append(("start", cid))

        def stop(self, cid):
            calls.append(("stop", cid))

    class FakeHost:
        def call(self, op, args):
            calls.append(("host", op, dict(args)))
            return {"ok": True}

    monkeypatch.setattr(server, "live", lambda: True)
    monkeypatch.setattr(server, "load_nodes", lambda: _make_nodes())
    monkeypatch.setattr(server, "nodes_of_instances", lambda _inst: _make_nodes())
    monkeypatch.setattr(server.B, "mod", FakeMod())
    monkeypatch.setattr(server.B, "rt", SimpleNamespace(
        client=None,
        rt=lambda ch: {"state": "up", "running": True},
        wake=lambda: calls.append(("wake",)),
    ))
    from main_ui import ctx as mctx
    monkeypatch.setattr(mctx, "host", lambda: FakeHost())

    r2 = c.put("/api/settings/system_tun", json={"mode": "triple_awg_awg"})
    assert r2.status_code == 200
    assert ("host", "settings.system_tun_retry", {"force_tick": True}) in calls
    assert ("refresh",) in calls
    assert ("restart", [c1_id]) in calls
    assert ("wake",) in calls


def test_reserve_slots_1_and_2_modes_and_sets_api(env):
    c, server = env
    # Enable Reserve 1 (parallel_nodes) and Reserve 2 (reserve2)
    assert c.put("/api/settings/parallel_nodes", json={"enabled": True}).status_code == 200
    assert c.put("/api/settings/reserve2", json={"enabled": True}).status_code == 200

    # Invalid chain_mode / entry_sets -> 422
    assert c.put("/api/reserve", json={"chain_mode": "bogus"}).status_code == 422
    assert c.put("/api/reserve?n=2", json={"entry_sets": "not-a-list"}).status_code == 422

    # Reserve 1 -> 3×VLESS → AWG
    r1 = c.put("/api/reserve", json={"chain_mode": "triple_vless_awg"})
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["mode"] == "failover"
    assert b1["chain_mode"] == "triple_vless_awg"
    assert len(b1["mode_info"]["entries"]) == 3
    assert len(b1["mode_info"]["exits"]) == 1

    # Reserve 2 -> 2×AWG → 2×AWG + toggle default_all & enabled preserves chain_mode
    r2 = c.put("/api/reserve?n=2", json={"chain_mode": "dual_awg_dual_awg"})
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["mode"] == "failover"
    assert b2["chain_mode"] == "dual_awg_dual_awg"
    assert len(b2["mode_info"]["entries"]) == 2
    assert len(b2["mode_info"]["exits"]) == 2

    # Toggling reserve2 enabled off & on must preserve stored mode
    assert c.put("/api/settings/reserve2", json={"enabled": False}).status_code == 200
    assert c.put("/api/settings/reserve2", json={"enabled": True}).status_code == 200
    st = c.get("/api/state").json()
    assert st["reserve_modes"]["1"]["mode"] == "triple_vless_awg"
    assert st["reserve_modes"]["2"]["mode"] == "dual_awg_dual_awg"

    # Switching Reserve 1 to 3×AWG → AWG avoids Reserve 2's 2 reserved AWG exits (5 total - 2 reserved = 3 free -> 2 entries + 1 exit)
    r1_awg = c.put("/api/reserve", json={"chain_mode": "triple_awg_awg"})
    assert r1_awg.status_code == 200
    b1_awg = r1_awg.json()
    assert b1_awg["chain_mode"] == "triple_awg_awg"
    r1_e = {e["sid"] for e in b1_awg["mode_info"]["entries"]}
    r1_x = {e["sid"] for e in b1_awg["mode_info"]["exits"]}
    r2_x = {e["sid"] for e in b2["mode_info"]["exits"]}
    assert len(r1_e) >= 2 and len(r1_x) == 1
    assert (r1_e | r1_x).isdisjoint(r2_x)
    assert all(e["proto"] == "amneziawg" for e in b1_awg["mode_info"]["entries"])
