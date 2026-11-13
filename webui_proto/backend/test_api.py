"""Smoke tests of the prototype API on a temp sandbox (the live settings are only read)."""

import importlib
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    os.environ["PROTO_DATA_DIR"] = str(tmp_path_factory.mktemp("sandbox"))
    import server
    server = importlib.reload(server)
    server.configure("sandbox")
    from fastapi.testclient import TestClient
    yield TestClient(server.app), server
    assert Path(os.environ["PROTO_DATA_DIR"]) in server.SANDBOX.parents


def _vless(c):
    return [n["id"] for n in c.get("/api/state").json()["nodes"] if n["proto"] == "vless"]


def test_state_shape(client):
    c, _ = client
    s = c.get("/api/state").json()
    assert s["meta"]["sandbox"] is True and s["meta"]["mode"] == "sandbox"
    assert {"chains", "nodes", "sets"} <= set(s)
    for ch in s["chains"]:
        assert ch["state"] in ("up", "down", "starting", "error")
        for h in ch["hops"]:
            assert {"index", "kind", "ref", "label", "socket", "fast", "reserve", "lock", "auto", "status",
                    "ping_ms"} <= set(h)


def test_chain_lifecycle(client):
    c, server = client
    v = _vless(c)
    if len(v) < 4:
        pytest.skip("not enough vless nodes in the copied instances")
    ch = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": v[0]}]}).json()
    cid = ch["id"]
    assert ch["state"] == "down"
    r = c.post(f"/api/chains/{cid}/hops", json={"index": 1, "kind": "proxy", "ref": v[1]})
    assert r.status_code == 200 and len(r.json()["hops"]) == 2
    assert c.put(f"/api/chains/{cid}/hops/1", json={"kind": "proxy", "ref": v[2]}).json()["hops"][1]["ref"] == v[2]
    assert c.patch(f"/api/chains/{cid}/hops/1", json={"lock": True}).json()["hops"][1]["lock"] is True
    r = c.patch(f"/api/chains/{cid}/hops/1", json={"type": "openvpn"})
    assert r.status_code == 409 and r.json()["detail"]
    r = c.patch(f"/api/chains/{cid}/hops/0", json={"socket": True})
    assert r.status_code == 409
    assert c.post(f"/api/chains/{cid}/rename", json={"name": "T1"}).json()["name"] == "T1"
    clone = c.post(f"/api/chains/{cid}/clone").json()
    assert clone["id"] != cid
    assert c.post(f"/api/chains/{cid}/start").json()["state"] == "starting"
    assert c.post(f"/api/chains/{cid}/stop").json()["state"] == "down"
    assert c.delete(f"/api/chains/{cid}/hops/1").status_code == 200
    assert c.delete(f"/api/chains/{cid}/hops/0").status_code == 409          # the last hop stays
    stored = json.loads(server.SANDBOX.read_text(encoding="utf-8"))["chains"]["chains"]
    assert any(x["id"] == cid and x["name"] == "T1" for x in stored)
    assert c.delete(f"/api/chains/{cid}").json() == {"ok": True}
    assert c.delete(f"/api/chains/{clone['id']}").status_code == 200
    assert c.delete(f"/api/chains/{cid}").status_code == 404


def test_sets_and_failover(client):
    c, _ = client
    v = _vless(c)
    s = c.post("/api/sets", json={"name": "S", "types": ["vless"], "proxies": v[:2]}).json()
    assert s["id"].startswith("set-") and s["size"] == len(v[:2])
    assert c.put("/api/settings/failover", json={"sets": []}).status_code == 409
    assert c.put("/api/settings/failover", json={"sets": [s["id"]]}).json()["sets"] == [s["id"]]
    assert c.delete(f"/api/sets/{s['id']}").json()["ok"] is True


def test_sse_route_registered(client):
    _, server = client
    assert any(getattr(r, "path", "") == "/api/events" for r in server.app.routes)
    ch = server.load_data()["chains"]
    if ch:
        st = server.mock_status(ch[0])
        assert st["mock"] is True and {"cid", "state", "hops", "exit_ip"} <= set(st)
