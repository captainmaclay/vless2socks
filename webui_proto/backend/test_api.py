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
    # the sandbox copies the live settings: their "parallel_main_default" (the user's ⚙ switch) must not leak into
    # the tests - off in the sandbox, and chains_model reads it from the sandbox, not from the live settings.json
    server.B.set_(server.PARALLEL_DEFAULT_KEY, False)
    # the same for "parallel_nodes" ("Резервный узел", ⚙): on in the sandbox whatever the user switched
    server.B.set_(server.PARALLEL_NODES_KEY, True)
    # the reserve node (18.11.2026): no reserve chain / pool from the live settings - the tests make their own
    server.B.set_(server.RESERVE_POOL_KEY, {"nodes": [], "auto": False, "default_all": False})
    # "Резервный узел 2" off and "Донор прокси вне очереди" on (their defaults) whatever the live settings hold
    server.B.set_(server.RESERVE2_KEY, {"enabled": False, "default_all": False})
    server.B.set_(server.DONOR_KEY, True)
    server.B.set_(server.SPEED_KEY, "max")
    server.chain_speed.invalidate()
    _d = server.load_data()
    _d["chains"] = [ch for ch in _d["chains"] if not ch.get("reserve_node")]
    server.cm.save(_d, server.B.set_)
    orig_default = server.cm.parallel_main_default
    server.cm.parallel_main_default = lambda get=None: orig_default(get or server.B.get)
    from fastapi.testclient import TestClient
    try:
        yield TestClient(server.app), server
    finally:
        server.cm.parallel_main_default = orig_default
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


def test_next_in_order_wraps_and_skips_current():
    import chains_model as cm
    order = ["a", "b", "c"]
    assert cm.next_in_order(order, "a") == "b"
    assert cm.next_in_order(order, "c") == "a"                      # wraps around
    assert cm.next_in_order(order, "x") == "a"                      # current not in the sets - the first
    assert cm.next_in_order(order, "a", usable=["c"]) == "c"        # unusable ones are skipped
    assert cm.next_in_order(order, "b", usable=["a", "b"]) == "a"
    assert cm.next_in_order(["a"], "a") == ""                       # only the current one
    assert cm.next_in_order([], "a") == ""                          # empty set
    assert cm.next_in_order(order, "a", usable=[]) == ""


def test_next_set_node_of_hop():
    import chains_model as cm
    data = {"sets": [{"id": "set-1", "name": "S1", "types": ["vless"], "proxies": ["a", "b"]},
                     {"id": "set-2", "name": "S2", "types": ["vless"], "proxies": ["b", "c"]},
                     {"id": "set-0", "name": "E", "types": ["vless"], "proxies": []}]}
    chain = {"id": "c1", "hops": [{"kind": "proxy", "ref": "b", "sets": ["set-1", "set-2"], "set": "set-1",
                                   "auto": True, "pool": ["b", "a", "c"]}]}
    data["chains"] = [chain]
    assert cm.next_set_node(data, chain, 0) == "c"                  # union in the order of the sets: a, b, c
    chain["hops"][0]["ref"] = "c"
    assert cm.next_set_node(data, chain, 0) == "a"                  # wraps
    chain["hops"][0]["sets"], chain["hops"][0]["set"] = ["set-0"], "set-0"
    with pytest.raises(ValueError):
        cm.next_set_node(data, chain, 0)                            # an empty set - nothing to switch to
    chain["hops"][0].pop("sets"), chain["hops"][0].pop("set")
    with pytest.raises(ValueError):
        cm.next_set_node(data, chain, 0)                            # no sets bound
    with pytest.raises(IndexError):
        cm.next_set_node(data, chain, 5)


def test_hop_next_endpoint(client):
    c, _ = client
    v = _vless(c)
    if len(v) < 3:
        pytest.skip("not enough vless nodes in the copied instances")
    s = c.post("/api/sets", json={"name": "NX", "types": ["vless"], "proxies": v[:3]}).json()
    ch = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": v[0]}]}).json()
    cid = ch["id"]
    try:
        r = c.post(f"/api/chains/{cid}/hops/0/next")
        assert r.status_code == 409 and r.json()["detail"]          # no favorites bound
        assert c.post(f"/api/chains/{cid}/hops/0/sets", json={"set_ids": [s["id"]]}).status_code == 200
        seen = [v[0]]
        for _ in range(3):
            r = c.post(f"/api/chains/{cid}/hops/0/next")
            if r.status_code == 409:                                # the sandbox nodes may not fit as hop 1
                break
            j = r.json()
            assert r.status_code == 200 and j["picked"] in v[:3] and j["picked"] != seen[-1]
            assert j["hops"][0]["ref"] == j["picked"] and j["hops"][0]["sets"] == [s["id"]]
            seen.append(j["picked"])
        assert c.patch(f"/api/chains/{cid}/hops/0", json={"lock": True}).status_code == 200
        assert c.post(f"/api/chains/{cid}/hops/0/next").status_code == 409     # pinned
    finally:
        c.delete(f"/api/chains/{cid}")
        c.delete(f"/api/sets/{s['id']}")


def test_next_set_node_never_leaves_the_chosen_set():
    """Regression 16.11.2026: "→" walked other sets / direct proxies. Only the proxies of the hop's own sets."""
    import chains_model as cm
    nodes = [{"sid": f"P{i}", "name": f"P{i}", "proto": "vless", "port": 1100 + i, "running": True} for i in range(1, 9)]
    data = {"sets": [{"id": "set-1", "name": "top", "types": ["vless"], "proxies": ["P2", "P5", "P7"]},
                     {"id": "set-2", "name": "all mine", "types": ["vless"], "proxies": ["P1", "P2", "P3", "P4", "P5"]},
                     {"id": "set-5", "name": "Главный узел - прямые", "types": ["vless"], "service": "system_tun_direct",
                      "proxies": ["P6", "P8", "P3"]}]}
    # the hop's pool still holds an old wider range (other sets, direct proxies) - it must not matter
    chain = {"id": "c1", "hops": [{"kind": "proxy", "ref": "P2", "type": "vless", "sets": ["set-1"], "set": "set-1",
                                   "auto": True, "pool": ["P2", "P1", "P3", "P6", "P8"]}]}
    data["chains"] = [chain]
    seen = []
    for _ in range(7):
        sid = cm.next_set_node(data, chain, 0, nodes)
        assert sid in ("P2", "P5", "P7"), sid
        chain["hops"][0]["ref"] = sid
        seen.append(sid)
    assert seen[:4] == ["P5", "P7", "P2", "P5"]
    # the current proxy is outside the set (e.g. a direct one put there by someone else): the first of the set
    chain["hops"][0]["ref"] = "P6"
    assert cm.next_set_node(data, chain, 0, nodes) == "P2"
    # an unusable member is dropped, nothing from outside is added: only P2 left besides the current -> P2
    chain["hops"][0]["ref"] = "P5"
    nodes_dead = [dict(n, port=0) if n["sid"] == "P7" else n for n in nodes]
    assert cm.next_set_node(data, chain, 0, nodes_dead) == "P2"
    # a one-proxy set: nothing else to go to (no fall back to the pool / other sets)
    data["sets"][0]["proxies"] = ["P5"]
    with pytest.raises(ValueError):
        cm.next_set_node(data, chain, 0, nodes)


def test_next_set_node_bridge_hop_only_ticked_bridges():
    import chains_model as cm
    nodes = [{"sid": f"P{i}", "name": f"P{i}", "proto": "vless", "port": 1100 + i, "running": True,
              "bridge": i in (6, 7)} for i in range(1, 9)]
    data = {"sets": [{"id": "set-2", "name": "B", "types": ["vless"], "proxies": ["P1", "P2", "P3", "P4"]}]}
    first = {"kind": "proxy", "ref": "P1", "sets": ["set-2"], "set": "set-2", "auto": True,
             "pool": ["P1", "P2", "P3", "P4", "P6", "P7"], "pool_source": "bridge", "bridge_src": "sets",
             "pool_exclude": ["P2"], "pref": ""}
    chain = {"id": "c9", "service": cm.SERVICE_ONBRIDGE, "node": "P8",
             "hops": [first, {"kind": "proxy", "ref": "P8"}], "node_hop": 1}
    data["chains"] = [chain]
    assert cm.next_sets(chain, 0) == ["set-2"]
    seen = []
    for _ in range(4):
        sid = cm.next_set_node(data, chain, 0, nodes)
        assert sid in ("P1", "P3", "P4"), sid          # P2 is unticked, P6 / P7 are the group 🌉 Bridge
        first["ref"] = sid
        seen.append(sid)
    assert seen == ["P3", "P4", "P1", "P3"]
    # the bridge source is the group 🌉 Bridge: a leftover "sets" key is not a choice - no button, refused
    first.pop("bridge_src")
    assert cm.next_sets(chain, 0) == []
    with pytest.raises(ValueError):
        cm.next_set_node(data, chain, 0, nodes)


# ── "через главный узел": the main node as the first link of a chain (systun_via, 17.11.2026) ──
def _via_world():
    """The main node (hop 1 on the direct set D1/D2), an ordinary chain on T1 (dials through the TUN), a chain on D1
    (a direct node), a chain "↗ мимо TUN", a chain whose hop 1 has its own instances "tun_bypass", an AmneziaWG hop 1,
    a chain whose hop 1 rides another chain (chain_bridge)."""
    nodes = [{"sid": s, "name": s, "proto": p, "port": 1100 + i, "running": True}
             for i, (s, p) in enumerate([("D1", "vless"), ("D2", "vless"), ("T1", "vless"), ("T2", "vless"),
                                         ("F1", "vless"), ("A1", "amneziawg"), ("R1", "vless"), ("X1", "vless")])]
    nodes[4]["tun_bypass"] = True
    nodes[6]["chain_bridge"] = {"chain": "c-ok", "port": 2001, "name": "ok"}
    direct_set = {"id": "set-9", "name": "Главный узел - прямые", "types": ["vless"], "service": "system_tun_direct",
                  "proxies": ["D1", "D2"], "auto": ["D1", "D2"]}
    main = {"id": "c-main", "name": "Главный узел", "service": "system_tun", "port": 1888, "auto": True,
            "hops": [{"kind": "proxy", "ref": "D1", "type": "vless", "sets": ["set-9"], "set": "set-9", "auto": True,
                      "pool": ["D1", "D2"]}]}

    def ch(cid, ref, **kw):
        return {"id": cid, "name": cid, "port": 1950, "hops": [{"kind": "proxy", "ref": ref},
                                                              {"kind": "proxy", "ref": "X1"}], **kw}
    data = {"sets": [direct_set], "chains": [main, ch("c-ok", "T1"), ch("c-direct", "D2"),
                                             ch("c-bypass", "T2", tun_bypass=True), ch("c-flag", "F1"),
                                             ch("c-awg", "A1"), ch("c-rides", "R1")]}
    return data, nodes


def _via(server, monkeypatch, enabled=True, tun="running", awg=""):
    monkeypatch.setattr(server, "systun_settings", lambda: {"enabled": enabled, "port": 1888, "tun_name": "v2s-system"})
    monkeypatch.setattr(server, "systun_tun_state", lambda: tun)
    monkeypatch.setattr(server, "_bypass_nodes", lambda: [])
    get = server.B.get
    monkeypatch.setattr(server.B, "get", lambda k, d=None: awg if k == "awg_bind_interface" else get(k, d))
    data, nodes = _via_world()
    ctx = server.systun_via_ctx(data, nodes, {})
    return {c["id"]: server.systun_via(c, ctx) for c in data["chains"]}, ctx


def test_via_main_follows_the_routing_rules(client, monkeypatch):
    _, server = client
    v, ctx = _via(server, monkeypatch)
    assert ctx is not None and ctx["info"]["chain"] == "c-main"
    assert v["c-main"] is None                                   # the main node never shows itself
    ok = v["c-ok"]
    assert ok and ok["chain"] == "c-main" and ok["port"] == 1888 and ok["entry"]["sid"] == "T1"
    assert ok["current"] == {"sid": "D1", "name": "D1"} and ok["through"] is None and ok["tun"] == "running"
    assert ok["state"] in ("up", "down", "starting", "error")
    # hop 1 is only a CANDIDATE of the main node (a member of the direct set it does not ride) and this chain holds
    # it: through the main node (17.11.2026), the main node does not pick it (bridge_taken)
    d2 = v["c-direct"]
    assert d2 and d2["entry"]["sid"] == "D2" and d2["through"] is None
    assert "D2" not in ctx["direct"] and "D1" in ctx["direct"]
    assert v["c-bypass"] is None                                 # "↗ мимо TUN"
    assert v["c-flag"] is None                                   # the node's own instances "tun_bypass"
    assert v["c-awg"] and v["c-awg"]["entry"]["sid"] == "A1"      # AmneziaWG by the routes -> into the TUN
    rides = v["c-rides"]                                         # hop 1 rides c-ok -> c-ok's hop 1 decides
    assert rides and rides["through"] == "c-ok" and rides["entry"]["sid"] == "T1"


def test_via_main_onbridge_on_a_direct_set_bridge(client, monkeypatch):
    """17.11.2026: the On-Bridge chains whose bridge is in "Главный узел - прямые" go through the main node; only the
    main node's CURRENT hop 1 is direct (a chain on it goes past); "↗ мимо TUN" of a service chain - its bridge
    direct."""
    _, server = client
    import chains_model as cm
    monkeypatch.setattr(server, "systun_settings", lambda: {"enabled": True, "port": 1888, "tun_name": "v2s-system"})
    monkeypatch.setattr(server, "systun_tun_state", lambda: "running")
    monkeypatch.setattr(server, "_bypass_nodes", lambda: [])
    data, nodes = _via_world()
    nodes += [{"sid": s, "name": s, "proto": "vless", "port": 1200 + i, "running": True, "bridge": True}
              for i, s in enumerate(("B1", "B2"))]
    nodes += [{"sid": "N1", "name": "N1", "proto": "vless", "port": 1300, "running": True},
              {"sid": "N2", "name": "N2", "proto": "vless", "port": 1301, "running": True}]
    data["sets"][0]["proxies"] += ["B1", "B2"]
    data["chains"][0]["hops"][0]["pool"] += ["B1", "B2"]

    def ob(cid, node, bridge, **kw):
        return {"id": cid, "name": cid, "port": 1960, "service": cm.SERVICE_ONBRIDGE, "node": node, "node_hop": 1,
                "hops": [{"kind": "proxy", "ref": bridge, "auto": True, "pool_source": "bridge", "pool": [bridge]},
                         {"kind": "proxy", "ref": node}], **kw}
    data["chains"] += [ob("c-ob", "N1", "B1"), ob("c-ob-bypass", "N2", "B2", tun_bypass=True),
                       ob("c-ob-main", "X1", "D1")]
    ctx = server.systun_via_ctx(data, nodes, {})
    v = {c["id"]: server.systun_via(c, ctx) for c in data["chains"]}
    assert v["c-ob"] and v["c-ob"]["entry"]["sid"] == "B1"          # the bridge B1 dials through the TUN
    assert v["c-ob-bypass"] is None and "B2" in ctx["direct"]       # "Прямой режим" of the service chain
    assert v["c-ob-main"] is None                                   # D1 = hop 1 of the main node now: direct
    assert "B1" not in ctx["direct"]


def test_via_main_none_when_off_or_tun_down(client, monkeypatch):
    _, server = client
    assert _via(server, monkeypatch, enabled=False)[1] is None
    assert _via(server, monkeypatch, tun="stopped")[1] is None
    v, ctx = _via(server, monkeypatch, tun="starting")
    assert ctx is not None and v["c-ok"]["tun"] == "starting"
    v, _ = _via(server, monkeypatch, awg="auto-physical")         # AWG bound to the physical interface
    assert v["c-awg"] is None and v["c-ok"] is not None


def test_via_main_none_without_the_direct_set(client, monkeypatch):
    _, server = client
    monkeypatch.setattr(server, "systun_settings", lambda: {"enabled": True, "port": 1888, "tun_name": "v2s-system"})
    monkeypatch.setattr(server, "systun_tun_state", lambda: "running")
    data, nodes = _via_world()
    data["sets"][0]["proxies"], data["sets"][0]["auto"] = [], []
    assert server.systun_via_ctx(data, nodes, {}) is None      # system_tun_problem: the host keeps the option off


def test_via_main_in_state_and_tun_status_file(client, monkeypatch, tmp_path):
    c, server = client
    s = c.get("/api/state").json()
    assert all("via_main" in ch for ch in s["chains"])
    assert all(ch["via_main"] is None for ch in s["chains"] if ch.get("system_tun"))
    # live: runtime/system-tun/status.json of the helper; a stale heartbeat = stopped
    import time as _t
    f = tmp_path / "status.json"
    monkeypatch.setattr(server, "SYSTUN_STATUS_FILE", f)
    monkeypatch.setattr(server, "live", lambda: True)
    f.write_text(json.dumps({"state": "running", "ts": int(_t.time() * 1000)}), encoding="utf-8")
    assert server.systun_tun_state() == "running"
    f.write_text(json.dumps({"state": "running", "ts": int((_t.time() - 60) * 1000)}), encoding="utf-8")
    assert server.systun_tun_state() == "stopped"
    f.write_text(json.dumps({"state": "stopped", "ts": int(_t.time() * 1000)}), encoding="utf-8")
    assert server.systun_tun_state() == "stopped"
    f.unlink()
    assert server.systun_tun_state() == "stopped"


def test_patch_tun_bypass_of_a_service_onbridge_chain(client):
    """"Прямой режим" (17.11.2026): PATCH {tun_bypass} is accepted for a service On-Bridge chain (its hops stay
    locked), kept over a reload, the chain then goes past the main node (via_main None); the main node -> 409."""
    c, _ = client
    s = c.get("/api/state").json()
    svc = next((ch for ch in s["chains"]
                if ch.get("service") and not ch.get("system_tun") and not ch.get("parallel_main")
                and not ch.get("bridgeless")), None)
    if svc is None:
        pytest.skip("no service On-Bridge chain in the sandbox")
    cid, hops = svc["id"], [h["ref"] for h in svc["hops"]]
    try:
        r = c.patch(f"/api/chains/{cid}", json={"tun_bypass": True})
        assert r.status_code == 200, r.text
        ch = r.json()
        assert ch["tun_bypass"] is True and ch["service"] and ch["via_main"] is None
        assert [h["ref"] for h in ch["hops"]] == hops
        s2 = c.get("/api/state").json()
        again = next(x for x in s2["chains"] if x["id"] == cid)
        assert again["tun_bypass"] is True and again["service"] and again["via_main"] is None
        if (s2.get("system_tun") or {}).get("enabled"):           # in the whitelist "Идут напрямую"
            assert any(d.get("kind") == "chain" and d.get("id") == cid for d in s2["system_tun"].get("direct") or [])
        r = c.patch(f"/api/chains/{cid}", json={"tun_bypass": False})
        assert r.status_code == 200 and r.json()["tun_bypass"] is False and r.json()["service"]
    finally:
        c.patch(f"/api/chains/{cid}", json={"tun_bypass": False})
    main = next((ch for ch in s["chains"] if ch.get("system_tun")), None)
    if main is not None:
        assert c.patch(f"/api/chains/{main['id']}", json={"tun_bypass": False}).status_code == 409


def test_main_node_switch_is_the_setting_and_keeps_the_chain_up(client):
    """17.11.2026 (bug: the switch of the main node turned it "on" while ⚙ still said "выключен в настройках", and
    the switch-on put the running main node down): PATCH {enabled} of the main node writes settings "system_tun"
    "enabled" (GET /api/settings/system_tun agrees, the card shows it), and switching on / off never stops the
    already running chain (sandbox: B.rt.set_down only for a chain made just now)."""
    c, server = client
    if c.put("/api/settings/system_tun", json={"enabled": True}).status_code != 200:
        pytest.skip("no main node in the sandbox")
    main = next((ch for ch in c.get("/api/state").json()["chains"] if ch.get("system_tun")), None)
    if main is None:
        pytest.skip("no main node in the sandbox")
    cid = main["id"]
    c.post(f"/api/chains/{cid}/start")
    before = next(ch for ch in c.get("/api/state").json()["chains"] if ch["id"] == cid)["state"]
    assert before in ("up", "starting")
    try:
        r = c.patch(f"/api/chains/{cid}", json={"enabled": False})
        assert r.status_code == 200, r.text
        assert r.json()["enabled"] is False
        assert c.get("/api/settings/system_tun").json()["enabled"] is False
        r = c.patch(f"/api/chains/{cid}", json={"enabled": True})
        assert r.status_code == 200 and r.json()["enabled"] is True
        assert c.get("/api/settings/system_tun").json()["enabled"] is True
        after = next(ch for ch in c.get("/api/state").json()["chains"] if ch["id"] == cid)
        assert after["state"] in ("up", "starting") and after["enabled"] is True     # not put down by the switch
        assert c.patch(f"/api/chains/{cid}", json={"enabled": "yes"}).status_code == 422
    finally:
        c.put("/api/settings/system_tun", json={"enabled": True})


def _with_sub(server, cid, ref):
    """A failover sub-chain "unit-2" on bridge `ref` written straight into the sandbox (no free failover bridge
    needed): {"unit", "subs"} as chains_failover stores them."""
    data = server.load_data()
    ch = server.cm.find(data, cid)
    ch["unit"] = {"id": "unit-1", "port": 0, "bridge_port": 0}
    ch["subs"] = [{"id": "unit-2", "ref": ref, "port": 0, "bridge_port": 0, "hop": {"kind": "proxy", "ref": ref}}]
    server.cm.save(data, server.B.set_)


def test_unit_view_patch_and_promote(client):
    """17.11.2026: GET /units/{uid} - the chain as the sub-chain sees it; ?unit= on the hop endpoints and PATCH
    /units/{uid} edit ITS hop 1 only (hops 2..N - 409); POST /units/{uid}/promote swaps it with the main unit."""
    c, server = client
    v = _vless(c)
    if len(v) < 4:
        pytest.skip("not enough vless nodes in the copied instances")
    cid = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": v[0]}, {"kind": "proxy", "ref": v[1]}]}).json()["id"]
    try:
        _with_sub(server, cid, v[2])
        u = c.get(f"/api/chains/{cid}/units/unit-2")
        assert u.status_code == 200, u.text
        u = u.json()
        assert u["unit"] == "unit-2" and [h["ref"] for h in u["hops"]] == [v[2], v[1]] and len(u["units"]) == 2
        assert c.get(f"/api/chains/{cid}/units/unit-1").json()["hops"][0]["ref"] == v[0]
        assert c.get(f"/api/chains/{cid}/units/nope").status_code == 404
        # the hop endpoints with ?unit=
        r = c.put(f"/api/chains/{cid}/hops/0?unit=unit-2", json={"kind": "proxy", "ref": v[3]})
        assert r.status_code == 200, r.text
        assert r.json()["hops"][0]["ref"] == v[3]
        assert c.get(f"/api/chains/{cid}/subs").json()[1]["ref"] == v[3]
        # PATCH the unit: only its hop 1 changes
        r = c.patch(f"/api/chains/{cid}/units/unit-2", json={"lock": True})
        assert r.status_code == 200, r.text
        assert r.json()["unit"] == "unit-2" and r.json()["hops"][0]["lock"] is True
        assert next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)["hops"][0]["lock"] is False
        assert c.patch(f"/api/chains/{cid}/hops/1?unit=unit-2", json={"lock": True}).status_code == 409
        assert c.get(f"/api/chains/{cid}/hops/0/menu?unit=unit-2").status_code == 200
        assert c.get(f"/api/chains/{cid}/candidates?index=0&mode=replace&unit=unit-2").status_code == 200
        # promote: the sub's hop 1 -> hop 1 of the chain, the old main -> that sub
        r = c.post(f"/api/chains/{cid}/units/unit-2/promote")
        assert r.status_code == 200, r.text
        ch = r.json()
        assert [h["ref"] for h in ch["hops"]] == [v[3], v[1]] and ch["hops"][0]["lock"] is True
        assert [(x["id"], x["main"], x["ref"]) for x in ch["units"]] == [("unit-2", True, v[3]), ("unit-1", False, v[0])]
        old = c.get(f"/api/chains/{cid}/units/unit-1").json()
        assert old["hops"][0]["ref"] == v[0] and old["hops"][0]["lock"] is False
        assert c.post(f"/api/chains/{cid}/units/unit-2/promote").status_code == 409     # already the main one
        assert c.post(f"/api/chains/{cid}/units/nope/promote").status_code == 409
    finally:
        c.delete(f"/api/chains/{cid}")


def test_unit_globe_checks_sub_hop1(client):
    """17.11.2026: 🌐 of hop 1 in the sub-chain view (POST .../hops/0/globe?unit=uid) checks THAT sub-chain's hop-1
    node, not the main unit's; hops 2..N of a sub - 409, an unknown unit - 404; live: no running node - an error."""
    c, server = client
    v = _vless(c)
    if len(v) < 3:
        pytest.skip("not enough vless nodes in the copied instances")
    cid = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": v[0]}, {"kind": "proxy", "ref": v[1]}]}).json()["id"]
    try:
        _with_sub(server, cid, v[2])
        main = c.post(f"/api/chains/{cid}/hops/0/globe", json={})
        sub = c.post(f"/api/chains/{cid}/hops/0/globe?unit=unit-2", json={})
        assert main.status_code == 200 and sub.status_code == 200, sub.text
        assert main.json()["ip"] == server.rtm.fake_ip(v[0])
        assert sub.json()["ip"] == server.rtm.fake_ip(v[2]) != main.json()["ip"]
        # the main unit scoped by its own id - the chain itself
        assert c.post(f"/api/chains/{cid}/hops/0/globe?unit=unit-1", json={}).json()["ip"] == server.rtm.fake_ip(v[0])
        assert c.post(f"/api/chains/{cid}/hops/1/globe?unit=unit-2", json={}).status_code == 409
        assert c.post(f"/api/chains/{cid}/hops/0/globe?unit=nope", json={}).status_code == 404
        # nothing changed by the check (the sub's copy is never written back)
        assert c.get(f"/api/chains/{cid}/subs").json()[1]["ref"] == v[2]
        assert server._unit_hop1_probe([])["ok"] is False
    finally:
        c.delete(f"/api/chains/{cid}")


# ── "Главный ∥ мост" (parallel_main, active-active main node + bridge of a service On-Bridge chain, 17.11.2026) ──
def _make_service(server, cid, node):
    """Chain `cid` made a service On-Bridge chain of node `node` (hop 2) straight in the sandbox."""
    data = server.load_data()
    ch = server.cm.find(data, cid)
    ch["service"], ch["node"] = server.cm.SERVICE_ONBRIDGE, node
    server.cm.save(data, server.B.set_)


def test_parallel_main_patch_of_a_service_onbridge_chain(client):
    """PATCH {parallel_main} of a service On-Bridge chain: on - kept over a reload, the chain goes past the main node
    ("Прямой режим" forced: tun_bypass true, via_main None), parallel_paths {main, bridge} (sandbox: from the mock
    state); "Прямой режим" off while the mode is on - 409; off - parallel_paths None, tun_bypass back as it was."""
    c, server = client
    v = _vless(c)
    if len(v) < 2:
        pytest.skip("not enough vless nodes in the copied instances")
    cid = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": v[0]}, {"kind": "proxy", "ref": v[1]}]}).json()["id"]
    try:
        _make_service(server, cid, v[1])
        ch = next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)
        assert ch["service"] and ch["parallel_main"] is False and ch["parallel_paths"] is None
        assert ch["tun_bypass"] is False
        r = c.patch(f"/api/chains/{cid}", json={"parallel_main": True})
        assert r.status_code == 200, r.text
        ch = r.json()
        assert ch["parallel_main"] is True and ch["tun_bypass"] is True and ch["via_main"] is None
        pp = ch["parallel_paths"]
        assert set(pp) == {"main", "bridge"} and {"alive", "ms"} <= set(pp["main"])
        assert {"alive", "ms", "unit_id"} <= set(pp["bridge"])
        again = next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)
        assert again["parallel_main"] is True
        stored = server.cm.find(server.load_data(), cid)
        assert stored["parallel_main"] is True and "tun_bypass" not in stored      # tun_bypass is derived
        # "Прямой режим" cannot be switched off under the mode; on - accepted (no-op)
        assert c.patch(f"/api/chains/{cid}", json={"tun_bypass": False}).status_code == 409
        assert c.patch(f"/api/chains/{cid}", json={"tun_bypass": True}).status_code == 200
        # parallel_main goes first in one PATCH: off + bypass off together pass
        r = c.patch(f"/api/chains/{cid}", json={"parallel_main": False, "tun_bypass": False})
        assert r.status_code == 200, r.text
        ch = r.json()
        assert ch["parallel_main"] is False and ch["parallel_paths"] is None and ch["tun_bypass"] is False
        assert c.patch(f"/api/chains/{cid}", json={"parallel_main": "yes"}).status_code == 422
    finally:
        c.delete(f"/api/chains/{cid}")


def test_parallel_main_global_default(client):
    """settings "parallel_main_default": a service chain without its own "parallel_main" follows it (source
    "default"); an explicit false wins (source "chain"); PATCH {parallel_main: null} - back to the default; a plain
    chain is never touched; PUT 422 for a non-bool."""
    c, server = client
    v = _vless(c)
    if len(v) < 2:
        pytest.skip("not enough vless nodes in the copied instances")
    hops = [{"kind": "proxy", "ref": v[0]}, {"kind": "proxy", "ref": v[1]}]
    cid = c.post("/api/chains", json={"hops": hops}).json()["id"]
    plain = c.post("/api/chains", json={"hops": hops}).json()["id"]
    get = lambda x: next(ch for ch in c.get("/api/state").json()["chains"] if ch["id"] == x)  # noqa: E731
    try:
        _make_service(server, cid, v[1])
        assert c.get("/api/settings/parallel_main_default").json() == {"enabled": False}
        assert c.get("/api/state").json()["parallel_main_default"] is False
        ch = get(cid)
        assert ch["parallel_main"] is False and ch["parallel_main_source"] == "default"
        assert c.put("/api/settings/parallel_main_default", json={"enabled": "yes"}).status_code == 422
        r = c.put("/api/settings/parallel_main_default", json={"enabled": True})
        assert r.status_code == 200 and r.json() == {"enabled": True}
        assert c.get("/api/state").json()["parallel_main_default"] is True
        ch = get(cid)
        assert ch["parallel_main"] is True and ch["parallel_main_source"] == "default"
        assert ch["tun_bypass"] is True and ch["parallel_paths"] is not None
        assert "parallel_main" not in server.cm.find(server.load_data(), cid)
        # "Прямой режим" off under the default mode - 409, as under an own one
        assert c.patch(f"/api/chains/{cid}", json={"tun_bypass": False}).status_code == 409
        p = get(plain)                                            # not a service chain: never in the mode
        assert p["parallel_main"] is False and p["tun_bypass"] is False
        # an explicit false wins over the default and is kept
        r = c.patch(f"/api/chains/{cid}", json={"parallel_main": False})
        assert r.status_code == 200, r.text
        assert r.json()["parallel_main"] is False and r.json()["parallel_main_source"] == "chain"
        assert server.cm.find(server.load_data(), cid)["parallel_main"] is False
        assert get(cid)["parallel_main"] is False
        # null - back to the default
        r = c.patch(f"/api/chains/{cid}", json={"parallel_main": None})
        assert r.status_code == 200, r.text
        assert r.json()["parallel_main"] is True and r.json()["parallel_main_source"] == "default"
        assert "parallel_main" not in server.cm.find(server.load_data(), cid)
        # an ordinary chain: null is accepted (no own value - off: the default is of the service chains only)
        r = c.patch(f"/api/chains/{plain}", json={"parallel_main": None})
        assert r.status_code == 200 and r.json()["parallel_main"] is False
    finally:
        c.put("/api/settings/parallel_main_default", json={"enabled": False})
        c.delete(f"/api/chains/{cid}")
        c.delete(f"/api/chains/{plain}")


def test_parallel_main_of_a_socket_exit_riding_its_onbridge_chain(client):
    """18.11.2026 (live chain-29 "Discord · USA_SOCKS-1", the clone of On-Bridge chain-19): the exit hop is the node's
    own socket and that node is the node hop of its service On-Bridge chain - exit_node true, par_route = that chain,
    parallel_paths = ITS paths while both are on; on switches the On-Bridge chain on too (it was off), off leaves it
    on; the On-Bridge chain off by hand - par_route.parallel false, no paths. A plain dialled exit: no route."""
    c, server = client
    v = _vless(c)
    # the node: one no other chain has as its node hop (the sandbox copies the live chains; other tests leave some)
    held = {str(h.get("ref")) for x in server.load_data()["chains"] for h in (x.get("hops") or [])}
    free = [s for s in v if s not in held]
    if len(v) < 2 or not free:
        pytest.skip("not enough vless nodes in the copied instances")
    node = free[0]
    bridge = next(s for s in v if s != node)
    hops = [{"kind": "proxy", "ref": bridge}, {"kind": "proxy", "ref": node}]
    svc = c.post("/api/chains", json={"hops": hops}).json()["id"]
    rider = c.post("/api/chains", json={"hops": hops}).json()["id"]
    get = lambda x: next(ch for ch in c.get("/api/state").json()["chains"] if ch["id"] == x)  # noqa: E731
    try:
        data = server.load_data()
        s = server.cm.find(data, svc)
        s.update(service=server.cm.SERVICE_ONBRIDGE, node=node, node_hop=1, exit_node=True)
        server.cm.find(data, rider)["hops"][1]["socket"] = True
        server.cm.save(data, server.B.set_)
        r0 = get(rider)
        assert r0["exit_node"] is True
        assert {k: r0["par_route"][k] for k in ("id", "name", "parallel")} == \
            {"id": svc, "name": get(svc)["name"], "parallel": False}
        # the real first link (18.11.2026): the bridge of the node's On-Bridge chain, not the rider's own hop 1
        rb = r0["par_route"]["bridge"]
        assert rb["sid"] == bridge and rb["label"] == get(svc)["hops"][0]["label"] and rb["units"] == 0
        assert rb["unit_id"] is None and rb["parallel"] == [] and rb["status"] in ("ok", "slow", "dead", "unknown")
        assert r0["parallel_main"] is False and r0["parallel_paths"] is None
        assert not any(h["node_hop"] for h in r0["hops"])                  # not a node hop of its own
        assert get(svc)["exit_node"] is True and get(svc)["par_route"] is None
        r = c.patch(f"/api/chains/{rider}", json={"parallel_main": True})
        assert r.status_code == 200, r.text
        ch = r.json()
        assert ch["parallel_main"] is True and ch["tun_bypass"] is True and ch["par_route"]["parallel"] is True
        assert set(ch["parallel_paths"]) == {"main", "bridge"}
        assert server.cm.find(server.load_data(), svc)["parallel_main"] is True   # the node's chain switched on
        assert get(svc)["parallel_main"] is True
        r = c.patch(f"/api/chains/{rider}", json={"parallel_main": False})
        assert r.status_code == 200 and r.json()["parallel_paths"] is None
        assert get(svc)["parallel_main"] is True                              # off never touches it
        assert c.patch(f"/api/chains/{rider}", json={"parallel_main": True}).status_code == 200
        assert c.patch(f"/api/chains/{svc}", json={"parallel_main": False}).status_code == 200
        ch = get(rider)
        assert ch["parallel_main"] is True and ch["exit_node"] is True
        assert ch["par_route"]["parallel"] is False and ch["parallel_paths"] is None
        # a dialled exit (no socket): no route, no exit node of its own
        data = server.load_data()
        server.cm.find(data, rider)["hops"][1].pop("socket", None)
        server.cm.save(data, server.B.set_)
        ch = get(rider)
        assert ch["par_route"] is None and ch["exit_node"] is False
    finally:
        c.delete(f"/api/chains/{rider}")
        c.delete(f"/api/chains/{svc}")


def test_parallel_main_with_direct_mode_on_any_chain(client):
    """"Прямой режим" + "Главный ∥ мост" on ANY chain (18.11.2026, decision of the user): an ordinary chain takes
    PATCH {parallel_main: true} - kept over a reload and the sanitizer, "Прямой режим" (tun_bypass) on with it and
    not switched off under the mode (409); both off in one PATCH. The main node - 409, the flag never sticks."""
    c, server = client
    v = _vless(c)
    if len(v) < 2:
        pytest.skip("not enough vless nodes in the copied instances")
    for hops in ([{"kind": "proxy", "ref": v[0]}, {"kind": "proxy", "ref": v[1]}], [{"kind": "proxy", "ref": v[0]}]):
        cid = c.post("/api/chains", json={"hops": hops}).json()["id"]
        get = lambda: next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)  # noqa: E731
        try:
            ch = get()
            assert not ch["service"] and ch["parallel_main"] is False and ch["tun_bypass"] is False
            r = c.patch(f"/api/chains/{cid}", json={"tun_bypass": True})
            assert r.status_code == 200 and r.json()["tun_bypass"] is True, r.text
            r = c.patch(f"/api/chains/{cid}", json={"parallel_main": True})
            assert r.status_code == 200, r.text
            ch = r.json()
            assert ch["parallel_main"] is True and ch["parallel_main_source"] == "chain" and ch["tun_bypass"] is True
            ch = get()
            assert ch["parallel_main"] is True and ch["tun_bypass"] is True and ch["via_main"] is None
            stored = server.cm.find(server.load_data(), cid)
            assert stored["parallel_main"] is True
            # the sanitizer keeps it (a save + load round trip)
            data = server.load_data()
            server.cm.save(data, server.B.set_)
            assert server.cm.find(server.load_data(), cid)["parallel_main"] is True
            # "Прямой режим" cannot be switched off under the mode
            assert c.patch(f"/api/chains/{cid}", json={"tun_bypass": False}).status_code == 409
            r = c.patch(f"/api/chains/{cid}", json={"parallel_main": False, "tun_bypass": False})
            assert r.status_code == 200, r.text
            assert r.json()["parallel_main"] is False and r.json()["tun_bypass"] is False
        finally:
            c.delete(f"/api/chains/{cid}")
    main = next((ch for ch in c.get("/api/state").json()["chains"] if ch.get("system_tun")), None)
    if main is not None:
        assert c.patch(f"/api/chains/{main['id']}", json={"parallel_main": True}).status_code == 409
        assert "parallel_main" not in (server.cm.find(server.load_data(), main["id"]) or {})


def test_parallel_paths_from_the_live_state(client):
    """Live: STATE "parallel" of the chains mod (chains_units._par_state) -> rt "parallel_paths" (runtime.from_view)
    -> Chain.parallel_paths; alive only for a verdict "works" (unknown - false, its ms dropped)."""
    _, server = client
    rtm = server.rtm
    chain = {"id": "c-p", "service": "on_bridge", "node": "N1", "parallel_main": True,
             "hops": [{"kind": "proxy", "ref": "B1"}, {"kind": "proxy", "ref": "N1"}]}
    st = {"running": True, "parallel": {"main": {"alive": True, "ms": 41, "port": 1888, "in_front": True},
                                        "bridge": {"alive": None, "ms": 77, "unit_id": "unit-2"}}}
    rt = rtm.from_view(chain, {"ok": True, "running": True, "hops": []}, st)
    assert rt["parallel_paths"] == {"main": {"alive": True, "ms": 41},
                                    "bridge": {"alive": False, "ms": None, "unit_id": "unit-2"}}
    assert server.parallel_paths_json(chain, rt) == rt["parallel_paths"]
    assert rtm.from_view(chain, {"ok": True}, {"running": True})["parallel_paths"] is None
    assert rtm.unknown(chain)["parallel_paths"] is None
    # the mode off: never shown, whatever the mod still says
    assert server.parallel_paths_json(dict(chain, parallel_main=False), rt) is None
    # an ordinary chain in the mode (18.11.2026: any chain) - shown; the main node - never
    assert server.parallel_paths_json(dict(chain, service=None), rt) == rt["parallel_paths"]
    assert server.parallel_paths_json(dict(chain, service=server.cm.SERVICE_SYSTEM_TUN), rt) is None


def test_parallel_main_chain_goes_past_the_main_node(client, monkeypatch):
    """The bridge path of "Главный ∥ мост" is the SECOND path next to the main node: its bridge goes out directly
    (tun_bypass derived, in the direct plan), the chain has no via_main."""
    _, server = client
    import chains_model as cm
    monkeypatch.setattr(server, "systun_settings", lambda: {"enabled": True, "port": 1888, "tun_name": "v2s-system"})
    monkeypatch.setattr(server, "systun_tun_state", lambda: "running")
    monkeypatch.setattr(server, "_bypass_nodes", lambda: [])
    data, nodes = _via_world()
    nodes += [{"sid": "B1", "name": "B1", "proto": "vless", "port": 1200, "running": True, "bridge": True},
              {"sid": "B2", "name": "B2", "proto": "vless", "port": 1201, "running": True, "bridge": True},
              {"sid": "N1", "name": "N1", "proto": "vless", "port": 1300, "running": True},
              {"sid": "N2", "name": "N2", "proto": "vless", "port": 1301, "running": True}]

    def ob(cid, node, bridge, **kw):
        return {"id": cid, "name": cid, "port": 1960, "service": cm.SERVICE_ONBRIDGE, "node": node, "node_hop": 1,
                "hops": [{"kind": "proxy", "ref": bridge, "auto": True, "pool_source": "bridge", "pool": [bridge]},
                         {"kind": "proxy", "ref": node}], **kw}
    data["chains"] += [ob("c-par", "N1", "B1", parallel_main=True), ob("c-plain", "N2", "B2")]
    assert cm.tun_bypass(cm.find(data, "c-par")) and not cm.tun_bypass(cm.find(data, "c-plain"))
    ctx = server.systun_via_ctx(data, nodes, {})
    v = {c["id"]: server.systun_via(c, ctx) for c in data["chains"]}
    assert v["c-par"] is None and "B1" in ctx["direct"]
    assert v["c-plain"] and "B2" not in ctx["direct"]


# ── "Дублирование через VPS" (dup_vps.json "chains", udp_dup of the chain's runner, 17.11.2026) ──
def _dup_chain(c, server, v, subs=True):
    cid = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": v[0]}, {"kind": "proxy", "ref": v[1]}]}).json()["id"]
    _make_service(server, cid, v[1])
    if subs:
        _with_sub(server, cid, v[2])
    return cid


def test_dup_vps_patch_of_a_service_chain_with_subs(client):
    """PATCH {dup_vps}: on - the chain id in the sandbox dup_vps.json "chains" (enabled), Chain.dup_vps.enabled; off -
    removed; a non-bool - 422. The sandbox has a ready demo VPS (never the live dup_vps.json)."""
    c, server = client
    v = _vless(c)
    if len(v) < 3:
        pytest.skip("not enough vless nodes in the copied instances")
    assert server.B.dup_file == server.SANDBOX_DUP and Path(os.environ["PROTO_DATA_DIR"]) in server.SANDBOX_DUP.parents
    cid = _dup_chain(c, server, v)
    try:
        ch = next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)
        assert ch["has_subchains"] is True
        assert ch["dup_vps"]["enabled"] is False and ch["dup_vps"]["ready"] is True and ch["dup_vps"]["problems"] == []
        r = c.patch(f"/api/chains/{cid}", json={"dup_vps": True})
        assert r.status_code == 200, r.text
        assert r.json()["dup_vps"]["enabled"] is True
        stored = server.dvm.load(server.SANDBOX_DUP)
        assert stored["enabled"] is True and cid in stored["chains"]
        assert c.patch(f"/api/chains/{cid}", json={"dup_vps": True}).json()["dup_vps"]["enabled"] is True   # idempotent
        assert server.dvm.load(server.SANDBOX_DUP)["chains"].count(cid) == 1
        assert c.patch(f"/api/chains/{cid}", json={"dup_vps": "yes"}).status_code == 422
        r = c.patch(f"/api/chains/{cid}", json={"dup_vps": False})
        assert r.status_code == 200 and r.json()["dup_vps"]["enabled"] is False
        assert cid not in server.dvm.load(server.SANDBOX_DUP)["chains"]
    finally:
        c.patch(f"/api/chains/{cid}", json={"dup_vps": False})
        c.delete(f"/api/chains/{cid}")


def test_dup_vps_refused(client):
    """409: an ordinary chain, a service chain without sub-chains (has_subchains false), VPS settings not ready (the
    text names the problems); off is always accepted."""
    c, server = client
    v = _vless(c)
    if len(v) < 3:
        pytest.skip("not enough vless nodes in the copied instances")
    plain = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": v[0]}, {"kind": "proxy", "ref": v[1]}]}).json()["id"]
    bare = _dup_chain(c, server, v, subs=False)
    full = _dup_chain(c, server, v)
    saved = server.SANDBOX_DUP.read_bytes()
    try:
        r = c.patch(f"/api/chains/{plain}", json={"dup_vps": True})
        assert r.status_code == 409 and "On-Bridge" in r.json()["detail"]
        ch = next(x for x in c.get("/api/state").json()["chains"] if x["id"] == bare)
        assert ch["has_subchains"] is False
        r = c.patch(f"/api/chains/{bare}", json={"dup_vps": True})
        assert r.status_code == 409 and "сабцепочк" in r.json()["detail"]
        assert c.patch(f"/api/chains/{bare}", json={"dup_vps": False}).status_code == 200
        server.dup_save({})                                       # no VPS, no keys
        ch = next(x for x in c.get("/api/state").json()["chains"] if x["id"] == full)
        assert ch["dup_vps"]["ready"] is False and "не задан адрес VPS" in ch["dup_vps"]["problems"]
        r = c.patch(f"/api/chains/{full}", json={"dup_vps": True})
        assert r.status_code == 409 and "не задан адрес VPS" in r.json()["detail"]
        assert server.dvm.load(server.SANDBOX_DUP)["chains"] == []
    finally:
        server.SANDBOX_DUP.write_bytes(saved)
        server._DUP_CACHE.clear()
        for cid in (plain, bare, full):
            c.delete(f"/api/chains/{cid}")


def test_dup_vps_stats_from_the_live_state(client):
    """Live: STATE "dup_vps" of the chains mod (chains_units._dup_state) -> rt "dup_vps" (runtime.from_view) ->
    Chain.dup_vps {running, error, stats}; the mode off for the chain - no stats whatever the mod says."""
    _, server = client
    rtm = server.rtm
    chain = {"id": "c-d", "service": "on_bridge", "node": "N1",
             "hops": [{"kind": "proxy", "ref": "B1"}, {"kind": "proxy", "ref": "N1"}]}
    stats = {"alive": 1, "paths": [{"name": "p1", "alive": True}, {"name": "p2", "alive": False}]}
    st = {"running": True, "dup_vps": {"running": True, "error": "", "stats": stats}}
    rt = rtm.from_view(chain, {"ok": True, "running": True, "hops": []}, st)
    assert rt["dup_vps"] == {"running": True, "error": None, "stats": stats}
    assert rtm.unknown(chain)["dup_vps"] is None
    assert rtm.from_view(chain, {"ok": True}, {"running": True})["dup_vps"] is None
    cfg = dict(server.dvm.gen_keys({"vps_host": "203.0.113.10", "chains": ["c-d"]}), enabled=True)
    out = server.dup_vps_json(chain, rt, cfg)
    assert out["enabled"] is True and out["ready"] is True and out["running"] is True and out["stats"] == stats
    off = server.dup_vps_json(chain, rt, dict(cfg, chains=["other"]))
    assert off["enabled"] is False and off["stats"] is None and off["ready"] is True


# ── "Резервный узел" in parallel with a hop (decision of the user 18.11.2026) ──
_PAR_NODES = [
    {"sid": f"PV-{i}", "name": f"PV {i}", "proto": "vless", "port": 21000 + i, "flag": "", "running": False,
     "bridge": False, "host": f"10.0.0.{i}"} for i in range(1, 8)
] + [{"sid": "PA-1", "name": "PA 1", "proto": "amneziawg", "port": 21100, "flag": "", "running": False,
      "bridge": False, "host": "10.0.1.1"}]


@pytest.fixture()
def par_client(client, monkeypatch):
    """The sandbox client with its OWN node list (never the user's instances.json) and no geo rule."""
    c, server = client
    monkeypatch.setattr(server, "load_nodes", lambda: [dict(n) for n in _PAR_NODES])
    monkeypatch.setattr(server.cm, "geo_block_on", lambda get=None: False)
    made = []
    try:
        yield c, server, made
    finally:
        for cid in made:
            c.delete(f"/api/chains/{cid}")


def _par_chain(c, made, refs=("PV-1", "PV-2", "PV-3")):
    ch = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": r} for r in refs]}).json()
    made.append(ch["id"])
    return ch


def test_parallel_add_remove_and_persist(par_client):
    c, server, made = par_client
    cid = _par_chain(c, made)["id"]
    assert c.get("/api/state").json()["meta"]["max_parallel"] == 3
    r = c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "PV-4"})
    assert r.status_code == 200, r.text
    h = r.json()["hops"][1]
    assert [p["sid"] for p in h["parallel"]] == ["PV-4"] and h["parallel"][0]["label"] == "PV 4"
    assert h["parallel_problem"] is None
    # stored per hop in the settings (sandbox copy) and seen after a reload of the state
    stored = server.cm.find(server.load_data(), cid)["hops"][1]
    assert stored["parallel"] == ["PV-4"]
    again = next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)
    assert [p["sid"] for p in again["hops"][1]["parallel"]] == ["PV-4"]
    assert again["hops"][0]["parallel"] == [] and again["hops"][2]["parallel"] == []
    # remove
    r = c.delete(f"/api/chains/{cid}/hops/1/parallel/PV-4")
    assert r.status_code == 200 and r.json()["hops"][1]["parallel"] == []
    assert "parallel" not in server.cm.find(server.load_data(), cid)["hops"][1]
    assert c.delete(f"/api/chains/{cid}/hops/1/parallel/PV-4").status_code == 404


def test_parallel_refusals_and_cap(par_client):
    c, server, made = par_client
    cid = _par_chain(c, made)["id"]
    cands = {n["id"]: n["problem"] for n in c.get(f"/api/chains/{cid}/candidates?index=1&mode=parallel").json()}
    assert cands["PV-4"] is None
    assert cands["PV-2"] == "это сам узел звена"
    assert cands["PV-3"].startswith("уже в цепочке")
    assert "своём процессе" in cands["PA-1"]                    # AmneziaWG cannot be dialled as hop 2..N
    assert c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "PA-1"}).status_code == 409
    for sid in ("PV-4", "PV-5", "PV-6"):
        assert c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": sid}).status_code == 200
    r = c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "PV-7"})
    assert r.status_code == 409 and "больше нельзя" in r.json()["detail"]
    h = next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)["hops"][1]
    assert h["parallel_problem"] == server.cm.PAR_FULL and len(h["parallel"]) == 3
    # the same node cannot be a reserve of two hops
    assert c.post(f"/api/chains/{cid}/hops/2/parallel", json={"sid": "PV-4"}).status_code == 409


def test_parallel_patch_list_and_hop_kinds(par_client):
    c, server, made = par_client
    cid = _par_chain(c, made)["id"]
    r = c.patch(f"/api/chains/{cid}/hops/2", json={"parallel": ["PV-5", "PV-6"]})
    assert r.status_code == 200 and [p["sid"] for p in r.json()["hops"][2]["parallel"]] == ["PV-5", "PV-6"]
    bad = c.patch(f"/api/chains/{cid}/hops/2", json={"parallel": ["PV-5", "PA-1"]})
    assert bad.status_code == 409                               # nothing changed on a refusal
    assert server.cm.find(server.load_data(), cid)["hops"][2]["parallel"] == ["PV-5", "PV-6"]
    assert c.patch(f"/api/chains/{cid}/hops/2", json={"parallel": []}).json()["hops"][2]["parallel"] == []
    # hop 1 of a plain chain: running nodes through their sockets - allowed
    assert c.post(f"/api/chains/{cid}/hops/0/parallel", json={"sid": "PV-7"}).status_code == 200
    # a socket hop (18.11.2026, second round): reserve nodes next to the node's socket - allowed and active
    c.patch(f"/api/chains/{cid}/hops/1", json={"parallel": ["PV-4"]})
    h = c.patch(f"/api/chains/{cid}/hops/1", json={"socket": True}).json()["hops"][1]
    assert h["parallel_problem"] is None and h["parallel"][0]["active"] is True
    assert c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "PV-5"}).status_code == 200
    c.patch(f"/api/chains/{cid}/hops/1", json={"parallel": ["PV-4"]})
    # replacing the hop's proxy keeps the place's reserve nodes (minus the new proxy itself)
    c.patch(f"/api/chains/{cid}/hops/1", json={"socket": False})
    c.patch(f"/api/chains/{cid}/hops/2", json={"parallel": ["PV-5", "PV-6"]})
    h = c.put(f"/api/chains/{cid}/hops/2", json={"kind": "proxy", "ref": "PV-5"}).json()["hops"][2]
    assert h["ref"] == "PV-5" and [p["sid"] for p in h["parallel"]] == ["PV-6"]
    # the copy of a chain keeps them
    cp = c.post(f"/api/chains/{cid}/clone").json()
    made.append(cp["id"])
    assert [p["sid"] for p in cp["hops"][2]["parallel"]] == ["PV-6"]


def test_parallel_any_hop_and_own_process_members(par_client):
    """Any hop of the row (18.11.2026, second round): a socket hop / the node hop take reserve nodes, also a node of
    its own process (AmneziaWG) through its socket; an ordinary dialled hop 2..N - only VLESS / WireGuard / SOCKS5;
    hop 1 of a chain with a sub-chain - allowed, never the sub-chain's bridge."""
    c, server, made = par_client
    cid = _par_chain(c, made)["id"]
    c.patch(f"/api/chains/{cid}/hops/1", json={"socket": True})
    cands = {n["id"]: n["problem"] for n in c.get(f"/api/chains/{cid}/candidates?index=1&mode=parallel").json()}
    assert cands["PA-1"] is None and cands["PV-4"] is None
    r = c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "PA-1"})
    assert r.status_code == 200, r.text
    assert [p["sid"] for p in r.json()["hops"][1]["parallel"]] == ["PA-1"]
    bad = c.post(f"/api/chains/{cid}/hops/2/parallel", json={"sid": "PV-4"})
    assert bad.status_code == 200                              # a VLESS next to the ordinary exit
    c.delete(f"/api/chains/{cid}/hops/1/parallel/PA-1")
    r = c.post(f"/api/chains/{cid}/hops/2/parallel", json={"sid": "PA-1"})
    assert r.status_code == 409 and "своём процессе" in r.json()["detail"]
    # the node hop of a chain (stored node_hop): allowed, an AmneziaWG through its socket too
    cm = server.cm
    chain = {"id": "c-n", "node_hop": 1, "hops": [{"kind": "proxy", "ref": "PV-1"}, {"kind": "proxy", "ref": "PV-2"},
                                                  {"kind": "proxy", "ref": "PV-3"}]}
    assert cm.parallel_problem(chain, 1, enabled=True) == ""
    assert cm.own_process_member(chain, 1) and not cm.own_process_member(chain, 2)
    assert cm.parallel_candidate_problem(chain, 1, "PA-1", _PAR_NODES, None, enabled=True) == ""
    assert "своём процессе" in cm.parallel_candidate_problem(chain, 2, "PA-1", _PAR_NODES, None, enabled=True)
    # hop 1 with a sub-chain: allowed (every unit gets the member next to its own bridge); not the sub's bridge
    sub = dict(chain, subs=[{"id": "unit-2", "ref": "PV-5"}])
    assert cm.parallel_problem(sub, 0, front=True, enabled=True) == ""
    assert cm.parallel_candidate_problem(sub, 0, "PV-5", _PAR_NODES, None, front=True, enabled=True) \
        == "уже мост сабцепочки этой цепочки"
    # an app group hop 1 keeps its reserve nodes through the store
    g = cm._clean_hops([{"kind": "group", "ref": "app:x", "parallel": ["PV-6", "PV-6", "PV-7"]},
                        {"kind": "proxy", "ref": "PV-1"}])
    assert g[0]["parallel"] == ["PV-6", "PV-7"] and cm.hop_parallel(g[0]) == ["PV-6", "PV-7"]
    assert cm.parallel_problem({"hops": g}, 0, enabled=True) == ""


def test_parallel_nodes_switch(par_client):
    """⚙ / chain card "Резервный узел" (settings "parallel_nodes", no key - on): off - the members stay stored, but
    every hop says PAR_OFF, the cards are inactive, adding answers 409, the candidates all carry the reason; on -
    back. 422 - not a bool."""
    c, server, made = par_client
    cid = _par_chain(c, made)["id"]
    assert c.get("/api/settings/parallel_nodes").json() == {"enabled": True}
    assert c.get("/api/state").json()["parallel_nodes"] is True
    assert c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "PV-4"}).status_code == 200
    assert c.put("/api/settings/parallel_nodes", json={"enabled": "no"}).status_code == 422
    try:
        assert c.put("/api/settings/parallel_nodes", json={"enabled": False}).json() == {"enabled": False}
        s = c.get("/api/state").json()
        assert s["parallel_nodes"] is False
        h = next(x for x in s["chains"] if x["id"] == cid)["hops"][1]
        assert h["parallel_problem"] == server.cm.PAR_OFF and h["parallel"][0]["active"] is False
        assert server.cm.find(server.load_data(), cid)["hops"][1]["parallel"] == ["PV-4"]   # kept
        r = c.post(f"/api/chains/{cid}/hops/2/parallel", json={"sid": "PV-5"})
        assert r.status_code == 409 and r.json()["detail"] == server.cm.PAR_OFF
        cands = c.get(f"/api/chains/{cid}/candidates?index=2&mode=parallel").json()
        assert cands and all(n["problem"] == server.cm.PAR_OFF for n in cands)
        assert c.delete(f"/api/chains/{cid}/hops/1/parallel/PV-4").status_code == 200   # removing still works
        c.put("/api/settings/parallel_nodes", json={"enabled": True})
        h = next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)["hops"][1]
        assert h["parallel_problem"] is None
    finally:
        c.put("/api/settings/parallel_nodes", json={"enabled": True})
    # chains_model reads the settings: no key / not false - on
    assert server.cm.parallel_nodes_enabled(lambda k, d=None: d) is True
    assert server.cm.parallel_nodes_enabled(lambda k, d=None: False) is False


def _par_subs(server, cid, subs):
    """Failover sub-chains of chain `cid` stored directly (the sandbox has no free favorites bridges to add them)."""
    data = server.load_data()
    ch = server.cm.find(data, cid)
    ch["unit"] = {"id": "unit-1", "port": 0, "bridge_port": 0}
    ch["subs"] = subs
    server.cm.save(data, server.B.set_)


def test_parallel_own_list_of_every_unit(par_client):
    """"Резервный узел" of hop 1 per failover unit (decision of the user 18.11.2026, third round): the main unit - hop 1
    of the chain, a sub - its own hop 1 (?unit=<uid>); Unit.parallel / parallel_problem in the chain; a sub's list
    never touches the main one; the bridge of another unit is refused; the same proxy may be a reserve of two units;
    emptied - stays empty after a reload (par_own)."""
    c, server, made = par_client
    cid = _par_chain(c, made)["id"]
    _par_subs(server, cid, [{"id": "unit-2", "ref": "PV-5", "par_own": True, "hop": {"kind": "proxy", "ref": "PV-5"}}])
    get = lambda: next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)  # noqa: E731
    units = {u["id"]: u for u in get()["units"]}
    assert units["unit-1"]["parallel"] == [] and units["unit-2"]["parallel"] == []
    assert units["unit-2"]["parallel_problem"] is None
    # the main unit = hop 1 of the chain
    r = c.post(f"/api/chains/{cid}/hops/0/parallel", json={"sid": "PV-6"})
    assert r.status_code == 200, r.text
    units = {u["id"]: u for u in r.json()["units"]}
    assert [p["sid"] for p in units["unit-1"]["parallel"]] == ["PV-6"] and units["unit-2"]["parallel"] == []
    # the sub's own list
    cands = {n["id"]: n["problem"] for n in
             c.get(f"/api/chains/{cid}/candidates?index=0&mode=parallel&unit=unit-2").json()}
    assert cands["PV-1"] == "уже мост основной единицы этой цепочки"
    assert cands["PV-5"] == "это сам узел звена"
    assert cands["PV-6"] is None and cands["PV-7"] is None              # another unit's reserve - allowed
    bad = c.post(f"/api/chains/{cid}/hops/0/parallel?unit=unit-2", json={"sid": "PV-1"})
    assert bad.status_code == 409 and bad.json()["detail"] == "уже мост основной единицы этой цепочки"
    r = c.post(f"/api/chains/{cid}/hops/0/parallel?unit=unit-2", json={"sid": "PV-7"})
    assert r.status_code == 200, r.text
    assert r.json()["unit"] == "unit-2" and [p["sid"] for p in r.json()["hops"][0]["parallel"]] == ["PV-7"]
    st = server.cm.find(server.load_data(), cid)
    assert st["hops"][0]["parallel"] == ["PV-6"] and st["subs"][0]["hop"]["parallel"] == ["PV-7"]
    units = {u["id"]: u for u in get()["units"]}
    assert [p["sid"] for p in units["unit-1"]["parallel"]] == ["PV-6"]
    assert [p["sid"] for p in units["unit-2"]["parallel"]] == ["PV-7"]
    assert [p["sid"] for p in get()["hops"][0]["parallel"]] == ["PV-6"]   # the chain's hop 1 = the main unit
    # the main unit refuses the sub's bridge
    assert c.post(f"/api/chains/{cid}/hops/0/parallel", json={"sid": "PV-5"}).status_code == 409
    # PATCH the whole list of the sub (the same proxy as the main unit's reserve - fine)
    r = c.patch(f"/api/chains/{cid}/hops/0?unit=unit-2", json={"parallel": ["PV-6", "PV-7"]})
    assert r.status_code == 200, r.text
    assert c.patch(f"/api/chains/{cid}/hops/0?unit=unit-2", json={"parallel": ["PV-1"]}).status_code == 409
    assert server.cm.find(server.load_data(), cid)["subs"][0]["hop"]["parallel"] == ["PV-6", "PV-7"]
    # emptied: stays empty (no copy of the main list after a reload)
    for sid in ("PV-6", "PV-7"):
        assert c.delete(f"/api/chains/{cid}/hops/0/parallel/{sid}?unit=unit-2").status_code == 200
    assert c.delete(f"/api/chains/{cid}/hops/0/parallel/PV-6?unit=unit-2").status_code == 404
    st = server.cm.find(server.load_data(), cid)
    assert "parallel" not in st["subs"][0]["hop"] and st["subs"][0]["par_own"] is True
    assert {u["id"]: u for u in get()["units"]}["unit-2"]["parallel"] == []
    assert server.cm.find(server.load_data(), cid)["hops"][0]["parallel"] == ["PV-6"]


def _chains_mods():
    root = str(Path(__file__).resolve().parents[2])
    for d in (root, str(Path(root) / "mods" / "chains")):
        if d not in sys.path:
            sys.path.insert(0, d)
    import chains_failover
    import chains_model
    import chains_units
    return chains_model, chains_failover, chains_units


def test_parallel_shared_list_migrates_to_every_unit():
    """An older record (before 18.11.2026 third round): hop 1's list ran in every unit - on read every sub without
    "par_own" gets it (merged with its own stored one, minus its own bridge, at most 3), marked par_own; a marked sub
    keeps its own (also an empty) list; a swapped one is marked; the runner gives every unit its own."""
    cm, cf, cu = _chains_mods()
    raw = {"chains": [{"id": "chain-m", "name": "m", "hops": [{"kind": "proxy", "ref": "A", "parallel": ["R1", "R2"]},
                                                                {"kind": "proxy", "ref": "B"}],
                       "unit": {"id": "unit-1"},
                       "subs": [{"id": "unit-2", "ref": "C", "hop": {"kind": "proxy", "ref": "C", "parallel": ["R3"]}},
                                {"id": "unit-3", "ref": "R1"},
                                {"id": "unit-4", "ref": "D", "par_own": True, "hop": {"kind": "proxy", "ref": "D"}}]}]}
    ch = cm.normalize(raw)["chains"][0]
    subs = {s["id"]: s for s in ch["subs"]}
    assert ch["hops"][0]["parallel"] == ["R1", "R2"]                      # the main unit keeps it
    assert subs["unit-2"]["hop"]["parallel"] == ["R1", "R2", "R3"] and subs["unit-2"]["par_own"] is True
    assert subs["unit-3"]["hop"]["parallel"] == ["R2"]                    # never its own bridge
    assert "parallel" not in subs["unit-4"]["hop"]                         # already its own: not copied
    assert cf.unit_parallel(ch, "unit-1") == ["R1", "R2"] and cf.unit_parallel(ch, "unit-3") == ["R2"]
    # a second read changes nothing (the migration runs once)
    again = cm.normalize({"chains": [ch]})["chains"][0]
    assert {s["id"]: s["hop"].get("parallel") for s in again["subs"]} == \
        {"unit-2": ["R1", "R2", "R3"], "unit-3": ["R2"], "unit-4": None}
    # swap: the lists go with the units, the former main one is marked
    cf.swap(again, "unit-4")
    assert "parallel" not in again["hops"][0]
    back = next(s for s in again["subs"] if s["id"] == "unit-1")
    assert back["hop"]["parallel"] == ["R1", "R2"] and back["par_own"] is True
    # bridge holders / entry refs of other chains see every unit's reserve
    assert "R3" in cm._entry_refs(again)
    assert "R3" in cm.bridge_holders({"chains": [again, {"id": "other", "hops": []}]}, {"id": "other"})

    # the runner: every unit's xray gets hops 2..N shared + ITS OWN hop 1 list
    class Run:
        build = {"parallel": {1: [("X", "vless://x")]},
                 "par1": {"unit-2": [("R1", "socket:1"), ("R3", "socket:3")]}}
    u2, u4 = cu._Unit("unit-2"), cu._Unit("unit-4")
    assert cu.Units._unit_par(Run, u2) == {1: [("X", "vless://x")], 0: [("R1", "socket:1"), ("R3", "socket:3")]}
    assert cu.Units._unit_par(Run, u4) == {1: [("X", "vless://x")]}


def test_watcher_stoplist_and_pauses_in_the_chains(par_client, tmp_path, monkeypatch):
    """The Watcher's stop-list / pauses (node_backoff, runtime/watcher_backoff.json, 18.11.2026): the auto-pick of a
    hop's pool never takes a held node (pool_candidates "why"), the lean start's spares skip it; a hop the user set
    keeps its node (not refused) and the API marks it - Hop.watcher_hold, ParallelNode.watcher_hold, Unit.watcher_hold.
    The state file is re-read when it changes."""
    import time as _t
    c, server, made = par_client
    cm = server.cm
    import node_backoff
    state = tmp_path / "watcher_backoff.json"
    monkeypatch.setattr(node_backoff, "state_path", lambda: state)
    now = _t.time()
    state.write_text(json.dumps({"version": 1, "stoplist": {"PV-2": {"name": "PV 2", "port": 21002}},
                                 "nodes": {"PV-5": {"level": 1, "until": now + 600},
                                           "PV-6": {"level": 1, "until": now - 5}}}), encoding="utf-8")
    assert cm.watcher_hold("PV-2") == cm.HOLD_STOP
    assert cm.watcher_hold("PV-5").startswith(cm.HOLD_PAUSE + " до ")
    assert cm.watcher_hold("PV-6") == "" and cm.watcher_hold("PV-1") == "" and cm.watcher_hold("") == ""
    # the auto-pick: an auto hop's pool - held nodes refused with the reason, even its current one
    chain = {"id": "c-h", "hops": [{"kind": "proxy", "ref": "PV-1"},
                                   {"kind": "proxy", "ref": "PV-2", "auto": True, "pool": ["PV-2", "PV-4", "PV-5"]},
                                   {"kind": "proxy", "ref": "PV-3"}]}
    why = {x["sid"]: x["why"] for x in cm.pool_candidates(chain, 1, nodes=_PAR_NODES)}
    assert why == {"PV-2": cm.HOLD_STOP, "PV-4": "", "PV-5": why["PV-5"]} and why["PV-5"].startswith(cm.HOLD_PAUSE)
    # a hop the user fixed keeps its node (never skipped silently)
    chain["hops"][1] = {"kind": "proxy", "ref": "PV-2"}
    assert {x["sid"]: x["why"] for x in cm.pool_candidates(chain, 1, sids=["PV-2"], nodes=_PAR_NODES)} == {"PV-2": ""}
    chain["hops"][1] = {"kind": "proxy", "ref": "PV-2", "auto": True, "lock": True, "pool": ["PV-2", "PV-4"]}
    assert {x["sid"]: x["why"] for x in cm.pool_candidates(chain, 1, nodes=_PAR_NODES)}["PV-2"] == ""
    # the lean start: spares skip held nodes
    tiers: dict = {}
    cm._add_spares(tiers, {"c-h": [(1, ["PV-2", "PV-5", "PV-4", "PV-7"])]}, 1)
    assert tiers == {"PV-4": 1}
    # the API marks the user's hop / reserve node / unit bridge
    cid = _par_chain(c, made)["id"]                                       # PV-1 -> PV-2 -> PV-3
    assert c.post(f"/api/chains/{cid}/hops/2/parallel", json={"sid": "PV-5"}).status_code == 200
    ch = next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)
    assert ch["hops"][1]["watcher_hold"] == cm.HOLD_STOP
    assert ch["hops"][0]["watcher_hold"] is None and ch["hops"][2]["watcher_hold"] is None
    assert ch["hops"][2]["parallel"][0]["watcher_hold"].startswith(cm.HOLD_PAUSE)
    _par_subs(server, cid, [{"id": "unit-2", "ref": "PV-2", "par_own": True, "hop": {"kind": "proxy", "ref": "PV-2"}}])
    units = {u["id"]: u for u in next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)["units"]}
    assert units["unit-2"]["watcher_hold"] == cm.HOLD_STOP and units["unit-1"]["watcher_hold"] is None
    # the file changes (the GUI took PV-2 off the list): re-read. chains_model._hold_state stats the file at most every
    # HOLD_STAT_S (0.5 s, the CPU fix of 18.11.2026): the API calls above often take less, then the old cache answered
    # and this check failed on a fast machine (a flake elsewhere) - the throttle is off for this re-read
    monkeypatch.setattr(cm, "HOLD_STAT_S", 0.0)
    _t.sleep(0.05)
    state.write_text(json.dumps({"version": 1, "stoplist": {}, "nodes": {}}), encoding="utf-8")
    os.utime(state, (now + 5, now + 5))
    assert cm.watcher_hold("PV-2") == "" and cm.watcher_hold("PV-5") == ""


def test_parallel_runtime_level_config():
    """chain_runtime: a hop with parallel members becomes a level - loopback hop<k> -> a PRIORITY ladder of one-member
    balancers (18.11.2026: the hop's own proxy first, reserves in order, the last falls back to the hop's own proxy),
    one observatory every 5 s (preset "max", 19.11.2026); hop 1 members are sockets of running nodes."""
    root = str(Path(__file__).resolve().parents[2])
    if root not in sys.path:
        sys.path.insert(0, root)
    from vless2socks import chain_runtime as rt
    chain = {"port": 1950, "hops": [{"kind": "proxy", "ref": "a"}, {"kind": "proxy", "ref": "b"},
                                     {"kind": "proxy", "ref": "c"}]}
    u = "socks://127.0.0.1:47102"
    plain = rt.build_chain_config(chain, 47101, [u, u], [1, 2, 3])
    assert "observatory" not in plain and "balancers" not in plain["routing"]
    cfg = rt.build_chain_config(chain, 47101, [u, u], [1, 2, 3],
                                parallel={0: {"probe": 10, "members": [("socket:47199", 11)]},
                                          1: {"probe": 20, "members": [(u, 21), (u, 22)]}})
    tags = {o["tag"]: o for o in cfg["outbounds"]}
    assert cfg["outbounds"][0]["tag"] == "hop1p0"                       # the default outbound: never the loopback
    assert tags["hop1"]["protocol"] == "loopback" and tags["hop2"]["protocol"] == "loopback"
    assert tags["hop1p1"]["settings"]["servers"][0]["port"] == 47199
    assert tags["hop2p1"]["streamSettings"]["sockopt"]["dialerProxy"] == "hop1"   # through the level before
    assert tags["hop3"]["streamSettings"]["sockopt"]["dialerProxy"] == "hop2"
    bal = {b["tag"]: b for b in cfg["routing"]["balancers"]}
    rnd = {"type": "random"}
    assert bal["lvl-2"] == {"tag": "lvl-2", "selector": ["hop2p0"], "strategy": rnd, "fallbackTag": "lvl-2-1"}
    assert bal["lvl-2-1"] == {"tag": "lvl-2-1", "selector": ["hop2p1"], "strategy": rnd, "fallbackTag": "lvl-2-2"}
    assert bal["lvl-2-2"] == {"tag": "lvl-2-2", "selector": ["hop2p2"], "strategy": rnd, "fallbackTag": "hop2p0"}
    assert bal["lvl-1"]["fallbackTag"] == "lvl-1-1" and bal["lvl-1-1"]["fallbackTag"] == "hop1p0"
    assert not any(b["strategy"]["type"] == "leastPing" for b in bal.values())     # never by speed
    assert tags["lvl-2-1"] == {"tag": "lvl-2-1", "protocol": "loopback", "settings": {"inboundTag": "lvl-2-1"}}
    assert cfg["observatory"]["subjectSelector"] == ["hop1p", "hop2p"]
    assert cfg["observatory"]["probeInterval"] == "5s" and cfg["observatory"]["enableConcurrency"] is True
    rules = cfg["routing"]["rules"]
    assert {"type": "field", "inboundTag": ["lvl-2"], "balancerTag": "lvl-2"} in rules
    assert {"type": "field", "inboundTag": ["lvl-2-2"], "balancerTag": "lvl-2-2"} in rules
    assert {"type": "field", "inboundTag": ["par-2-2"], "outboundTag": "hop2p2"} in rules
    with pytest.raises(rt.ChainError):                                  # hop 1 members: sockets only
        rt.build_chain_config(chain, 47101, [u, u], [1, 2, 3], parallel={0: {"members": [(u, 11)]}})
    # the node hop (18.11.2026, second round): its socket is member 0, a URL member dialled through the hop before,
    # an own-process node through its socket; bridge-in still goes to the hop before the node
    node = rt.build_chain_config(chain, 47101, [u], [1, 2, 3], exit_port=47150, bridge_port=47151, node_hop=1,
                                 bridge_dests={1: [("10.0.0.9", 443)]},
                                 parallel={1: {"probe": 20, "members": [(u, 21), ("socket:47160", 22)]}})
    nt = {o["tag"]: o for o in node["outbounds"]}
    assert nt["hop2p0"]["settings"]["servers"][0]["port"] == 47150 and nt["hop2"]["protocol"] == "loopback"
    assert nt["hop2p1"]["streamSettings"]["sockopt"]["dialerProxy"] == "hop1"
    assert nt["hop2p2"]["settings"]["servers"][0]["port"] == 47160 and "streamSettings" not in nt["hop2p2"]
    assert any(r.get("inboundTag") == ["bridge-in"] and r.get("outboundTag") == "hop1" for r in node["routing"]["rules"])
    # a socket hop: the same
    sock = rt.build_chain_config(chain, 47101, [u], [1, 2, 3], socket_ports={1: 47170},
                                 parallel={1: {"probe": 20, "members": [(u, 21)]}})
    st = {o["tag"]: o for o in sock["outbounds"]}
    assert st["hop2p0"]["settings"]["servers"][0]["port"] == 47170 and st["hop2"]["protocol"] == "loopback"
    # the members are in the signature: a member added restarts the chain once
    assert rt.signature(chain, 47101, [u, u]) != rt.signature(chain, 47101, [u, u], parallel_urls=["1:x:" + u])
    assert rt.signature(chain, 47101, [u, u]) == rt.signature(chain, 47101, [u, u], parallel_urls=[])


def test_parallel_health_from_the_live_state(client):
    """STATE "par" of the mod -> rt hop "par" -> Hop.parallel status / ping."""
    _, server = client
    chain = {"id": "c-p", "hops": [{"kind": "proxy", "ref": "A"}, {"kind": "proxy", "ref": "B", "parallel": ["C"]}]}
    st = {"running": True, "par": {"1": [{"sid": "B", "ok": True, "ms": 50, "main": True},
                                         {"sid": "C", "ok": False, "ms": None, "main": False}]}}
    rt = server.rtm.from_view(chain, {"ok": True, "running": True,
                                      "hops": [{"ref": "A", "ok": True}, {"ref": "B", "ok": True}]}, st)
    assert rt["hops"][1]["par"][1] == {"sid": "C", "ok": False, "ms": None, "main": False, "active": None}
    out = server.parallel_json(chain["hops"][1], [], {}, rt["hops"][1], None)
    assert out[0]["sid"] == "C" and out[0]["status"] == "dead" and out[0]["active"] is True
    assert out[0]["in_use"] is False                       # the main one answers: the reserve waits


def test_parallel_priority_failover_carrier(client):
    """Priority failover (18.11.2026): the first member alive carries the level - the main one while it answers, else
    reserve 1, 2 ... in order; STATE "par" "active" -> Hop.par_carrier, ParallelNode.in_use, Chain.par_reserve and the
    exit country of the last hop's reserve."""
    _, server = client
    cm = server.cm
    assert cm.par_active([{"ok": True}, {"ok": True}]) == 0          # never by speed: the main one first
    assert cm.par_active([{"ok": False}, {"ok": False}, {"ok": True}]) == 2
    assert cm.par_active([{"ok": False}, {"ok": None}]) == 0         # none alive: the hop's own proxy (xray ladder)
    assert cm.par_active([]) == 0
    chain = {"id": "c-pf", "hops": [{"kind": "proxy", "ref": "A"}, {"kind": "proxy", "ref": "B", "parallel": ["C", "D"]}]}
    st = {"running": True, "par": {"1": [{"sid": "B", "ok": False, "ms": None, "main": True, "active": False},
                                         {"sid": "C", "ok": False, "ms": None, "main": False, "active": False},
                                         {"sid": "D", "ok": True, "ms": 70, "main": False, "active": True}]}}
    rt = server.rtm.from_view(chain, {"ok": True, "running": True, "ip": "5.6.7.8", "flag": "🇺🇸",
                                      "hops": [{"ref": "A", "ok": True}, {"ref": "B", "ok": False}]}, st)
    assert server.par_carrier(rt["hops"][1]) == 2
    nodes = [{"sid": "D", "name": "KZ 4", "flag": "🇰🇿", "proto": "vless"}]
    out = server.parallel_json(chain["hops"][1], nodes, {}, rt["hops"][1], None)
    assert [r["in_use"] for r in out] == [False, True]
    hops_out = [{"index": 1, "parallel": out}]
    pr = server.par_reserve_json(chain, hops_out)
    assert len(pr) == 1 and pr[0]["index"] == 1 and pr[0]["sid"] == "D" and pr[0]["country"] == "KZ"
    # an older mod without "active": the same order computed here
    old = {"par": [{"sid": "B", "ok": True, "main": True}, {"sid": "C", "ok": True, "main": False}]}
    assert server.par_carrier(old) == 0
    assert server.par_carrier({"par": []}) is None


def _rsv_reset(server, pool=None):
    """The reserve node of the sandbox from scratch: no reserve chain stored, settings "reserve_pool" = `pool` (empty
    by default), "Резервный узел" on - the tests never depend on what the live settings.json copied in."""
    data = server.load_data()
    data["chains"] = [ch for ch in data["chains"] if not ch.get("reserve_node")]
    server.cm.save(data, server.B.set_)
    server.B.set_(server.RESERVE_POOL_KEY, pool or {"nodes": [], "auto": False, "default_all": False})
    server.B.set_(server.PARALLEL_NODES_KEY, True)


def _rsv_state(c):
    return c.get("/api/state").json()


def test_reserve_chain_created_migrated_and_hidden(par_client):
    """The reserve node as a service chain (RESERVE_CHAIN_CONTRACT.md): made at the first sight while "Резервный
    узел" is on, the old pool migrates (hop 1 - the first node, "auto" - an auto hop over all, a sub-chain per next
    node, the pool's nodes cleared), its own port from CHAIN_PORTS, second in the list after the main node,
    "reserve_node": true, Прямой режим on; off - hidden and stopped (never removed), PATCH {enabled} of it = settings
    "parallel_nodes"; DELETE - 409."""
    c, server, made = par_client
    _rsv_reset(server, {"nodes": ["PV-5", "PV-6", "PV-9", "PV-7"], "auto": True, "default_all": True})
    try:
        s = _rsv_state(c)
        rid = s["reserve_chain"]
        assert rid and s["parallel_nodes"] is True
        idx = {ch["id"]: k for k, ch in enumerate(s["chains"])}
        first = [ch for ch in s["chains"] if not ch.get("system_tun")][0]
        assert first["id"] == rid and first["reserve_node"] is True and first["name"] == "Резервный узел"
        n_main = sum(1 for ch in s["chains"] if ch.get("system_tun"))
        assert idx[rid] <= max(1, n_main)
        assert first["local_socks"] in range(1900, 2000) and first["tun_bypass"] is True and first["enabled"] is True
        stored = server.cm.find(server.load_data(), rid)
        assert stored["hops"] == [{"kind": "proxy", "ref": "PV-5", "auto": True, "pool": ["PV-5", "PV-6", "PV-7"]}]
        assert [x["ref"] for x in stored["subs"]] == ["PV-6", "PV-7"]           # PV-9 is no proxy: dropped
        assert [u["id"] for u in first["units"]] == ["unit-1", "unit-2", "unit-3"]
        assert server.B.get(server.RESERVE_POOL_KEY) == {"nodes": [], "auto": False, "default_all": True}
        assert sum(1 for ch in server.load_data()["chains"] if ch.get("reserve_node")) == 1
        _rsv_state(c)                                                           # made once
        assert sum(1 for ch in server.load_data()["chains"] if ch.get("reserve_node")) == 1
        # ordinary endpoints work on it: rename, sub-chain view, hops
        assert c.post(f"/api/chains/{rid}/rename", json={"name": "Мой резерв"}).json()["name"] == "Мой резерв"
        assert c.get(f"/api/chains/{rid}/units/unit-2").json()["hops"][0]["ref"] == "PV-6"
        assert c.delete(f"/api/chains/{rid}").status_code == 409
        # off: hidden, stopped, stored; PATCH {enabled} is the same switch
        r = c.patch(f"/api/chains/{rid}", json={"enabled": False})
        assert r.status_code == 200 and r.json()["enabled"] is False
        assert server.B.get(server.PARALLEL_NODES_KEY) is False
        s = _rsv_state(c)
        assert s["reserve_chain"] is None and rid not in [ch["id"] for ch in s["chains"]]
        assert server.cm.find(server.load_data(), rid) is not None
        assert rid not in server.cm.needed(server.load_data(), None)
        assert c.put("/api/settings/parallel_nodes", json={"enabled": True}).json() == {"enabled": True}
        s = _rsv_state(c)
        assert s["reserve_chain"] == rid
        assert rid in server.cm.needed(server.load_data(), None)
    finally:
        _rsv_reset(server)


def test_reserve_member_api_candidates_apply_and_default_all(par_client):
    """"@reserve" in hop.parallel: the candidates put it first (with the reserve chain's state), POST .../parallel
    takes it at any level (several levels of one chain too), the reserve chain refuses itself (409), GET /api/reserve
    names where it is applied (via reserve / pool / own), POST / DELETE /api/reserve/apply add / remove it at a hop,
    at every hop + unit, at a unit; PUT /api/reserve {default_all} gives the levels without their own list "@reserve"
    (nothing stored); the old pool fields - 422."""
    c, server, made = par_client
    _rsv_reset(server)
    try:
        rid = _rsv_state(c)["reserve_chain"]
        assert rid
        cid = _par_chain(c, made)["id"]
        cands = c.get(f"/api/chains/{cid}/candidates?index=1&mode=parallel").json()
        assert cands[0]["id"] == "@reserve" and cands[0]["reserve"] is True and cands[0]["chain"] == rid
        assert cands[0]["problem"] is None and cands[0]["proto"] == "chain"
        # the reserve chain itself: never its own reserve (an ordinary hop added to it first)
        r = c.post(f"/api/chains/{rid}/hops", json={"index": 0, "kind": "proxy", "ref": "PV-7"})
        assert r.status_code == 200, r.text
        own = c.get(f"/api/chains/{rid}/candidates?index=0&mode=parallel").json()
        assert own[0]["problem"] == server.cm.RESERVE_SELF
        bad = c.post(f"/api/chains/{rid}/hops/0/parallel", json={"sid": "@reserve"})
        assert bad.status_code == 409 and bad.json()["detail"] == server.cm.RESERVE_SELF
        assert c.post("/api/reserve/apply", json={"cid": rid}).status_code == 409
        # at hop 2 and hop 3 of one chain
        r = c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "@reserve"})
        assert r.status_code == 200, r.text
        row = r.json()["hops"][1]["parallel"][0]
        assert row["sid"] == "@reserve" and row["type"] == "chain" and row["chain"] == rid and row["reserve"] is True
        assert row["label"] == "Резервный узел"
        assert c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "@reserve"}).status_code == 409
        r = c.post(f"/api/chains/{cid}/hops/2/parallel", json={"sid": "PV-6"})
        assert r.status_code == 200
        assert server.cm.find(server.load_data(), cid)["hops"][1]["parallel"] == ["@reserve"]
        g = c.get("/api/reserve").json()
        assert g["chain"] == rid and g["enabled"] is True and g["default_all"] is False and g["mode"] == "failover"
        mine = {a["hop"]: a for a in g["applied"] if a["cid"] == cid}
        assert mine[1]["via"] == "reserve" and mine[2]["via"] == "own" and 0 not in mine
        assert mine[1]["state"] in ("standby", "active", "dead") and mine[1]["unit"] is None
        # apply to every hop: hop 1 and 3 get it, hop 2 has it already
        r = c.post("/api/reserve/apply", json={"cid": cid})
        assert r.status_code == 200, r.text
        assert r.json()["applied"] == [{"hop": 0, "unit": None}, {"hop": 2, "unit": None}]
        assert r.json()["skipped"] == [{"hop": 1, "unit": None, "reason": server.cm.RESERVE_TWICE}]
        st = server.cm.find(server.load_data(), cid)
        assert st["hops"][2]["parallel"] == ["PV-6", "@reserve"]
        # remove at one hop, then at all
        r = c.request("DELETE", "/api/reserve/apply", json={"cid": cid, "hop": 2})
        assert r.status_code == 200 and r.json()["applied"] == [{"hop": 2, "unit": None}]
        assert server.cm.find(server.load_data(), cid)["hops"][2]["parallel"] == ["PV-6"]
        r = c.request("DELETE", "/api/reserve/apply", json={"cid": cid})
        assert [a["hop"] for a in r.json()["applied"]] == [0, 1]
        assert c.post("/api/reserve/apply", json={"cid": cid, "hop": 7}).status_code == 404
        assert c.post("/api/reserve/apply", json={"cid": "chain-999999"}).status_code == 404
        # default_all: every level without its own list takes "@reserve" (marked pool, nothing stored)
        assert c.put("/api/reserve", json={"nodes": ["PV-1"]}).status_code == 422
        assert c.put("/api/reserve", json={"default_all": "yes"}).status_code == 422
        g = c.put("/api/reserve", json={"default_all": True}).json()
        assert g["default_all"] is True
        ch = next(x for x in _rsv_state(c)["chains"] if x["id"] == cid)
        assert [[p["sid"] for p in h["parallel"]] for h in ch["hops"]] == [["@reserve"], ["@reserve"], ["PV-6"]]
        assert ch["hops"][0]["parallel"][0]["pool"] is True
        assert "parallel" not in server.cm.find(server.load_data(), cid)["hops"][0]
        rc = next(x for x in _rsv_state(c)["chains"] if x["id"] == rid)
        assert all(p["sid"] != "@reserve" for h in rc["hops"] for p in h["parallel"])   # never itself
        vias = {a["hop"]: a["via"] for a in c.get("/api/reserve").json()["applied"] if a["cid"] == cid}
        assert vias == {0: "pool", 1: "pool", 2: "own"}
        # off: "@reserve" refused
        c.put("/api/settings/parallel_nodes", json={"enabled": False})
        assert c.post("/api/reserve/apply", json={"cid": cid}).status_code == 409
    finally:
        _rsv_reset(server)


def test_reserve_member_per_unit(par_client):
    """"@reserve" in a failover unit's own list: ?unit=<sub> / POST /api/reserve/apply {unit}; the whole-chain apply
    reaches every unit's hop 1; GET /api/reserve has one row per unit of hop 1."""
    c, server, made = par_client
    _rsv_reset(server)
    try:
        assert _rsv_state(c)["reserve_chain"]
        cid = _par_chain(c, made)["id"]
        _par_subs(server, cid, [{"id": "unit-2", "ref": "PV-5", "par_own": True,
                                 "hop": {"kind": "proxy", "ref": "PV-5"}}])
        r = c.post(f"/api/chains/{cid}/hops/0/parallel?unit=unit-2", json={"sid": "@reserve"})
        assert r.status_code == 200, r.text
        st = server.cm.find(server.load_data(), cid)
        assert st["subs"][0]["hop"]["parallel"] == ["@reserve"] and "parallel" not in st["hops"][0]
        rows = [a for a in c.get("/api/reserve").json()["applied"] if a["cid"] == cid]
        assert [(a["hop"], a["unit"], a["via"]) for a in rows] == [(0, "unit-2", "reserve")]
        r = c.post("/api/reserve/apply", json={"cid": cid, "unit": "unit-1"})
        assert r.json()["applied"] == [{"hop": 0, "unit": None}]
        assert c.post("/api/reserve/apply", json={"cid": cid, "unit": "unit-9"}).status_code == 404
        r = c.request("DELETE", "/api/reserve/apply", json={"cid": cid, "unit": "unit-2"})
        assert r.json()["applied"] == [{"hop": 0, "unit": "unit-2"}]
        r = c.post("/api/reserve/apply", json={"cid": cid}).json()
        assert {"hop": 0, "unit": "unit-2"} in r["applied"]
        units = {u["id"]: u for u in next(x for x in _rsv_state(c)["chains"] if x["id"] == cid)["units"]}
        assert [p["sid"] for p in units["unit-2"]["parallel"]] == ["@reserve"]
        assert [p["sid"] for p in units["unit-1"]["parallel"]] == ["@reserve"]
    finally:
        _rsv_reset(server)


def test_reserve_no_cycle_through_the_main_node(par_client):
    """The main node may take "@reserve" only while the reserve chain goes past it (Прямой режим on, no «Главный ∥
    мост»); while it has it, the reserve chain cannot switch Прямой режим off / «Главный ∥ мост» on (409);
    default_all skips the main node in a cycle."""
    c, server, made = par_client
    _rsv_reset(server)
    data = server.load_data()
    keep = [ch for ch in data["chains"] if ch.get("service") == "system_tun"]
    try:
        rid = _rsv_state(c)["reserve_chain"]
        data = server.load_data()
        main = next((ch for ch in data["chains"] if ch.get("service") == "system_tun"), None)
        if main is None:
            main = server.cm.new_chain(data, hops=[{"kind": "proxy", "ref": "PV-1"}], name="Главный узел")
            main["service"] = "system_tun"
            server.cm.save(data, server.B.set_)
            data = server.load_data()
            main = next(ch for ch in data["chains"] if ch.get("service") == "system_tun")
        # the copied live main node may hold "@reserve" already: the test starts from a clean one
        for h in list(main.get("hops") or []) + [s.get("hop") or {} for s in main.get("subs") or []]:
            h.pop("parallel", None)
        server.cm.save(data, server.B.set_)
        mid = main["id"]
        r = c.post(f"/api/chains/{mid}/hops/0/parallel", json={"sid": "@reserve"})
        assert r.status_code == 200, r.text
        bad = c.patch(f"/api/chains/{rid}", json={"tun_bypass": False})
        assert bad.status_code == 409 and bad.json()["detail"] == server.cm.RESERVE_CYCLE_OFF
        assert c.patch(f"/api/chains/{rid}", json={"parallel_main": True}).status_code == 409
        assert c.delete(f"/api/chains/{mid}/hops/0/parallel/@reserve").status_code == 200
        assert c.patch(f"/api/chains/{rid}", json={"tun_bypass": False}).status_code == 200
        bad = c.post(f"/api/chains/{mid}/hops/0/parallel", json={"sid": "@reserve"})
        assert bad.status_code == 409 and bad.json()["detail"] == server.cm.RESERVE_CYCLE
        c.put("/api/reserve", json={"default_all": True})
        st = next(x for x in _rsv_state(c)["chains"] if x["id"] == mid)
        assert all(p["sid"] != "@reserve" for p in st["hops"][0]["parallel"])
        assert c.patch(f"/api/chains/{rid}", json={"tun_bypass": True}).status_code == 200
        st = next(x for x in _rsv_state(c)["chains"] if x["id"] == mid)
        assert [p["sid"] for p in st["hops"][0]["parallel"]] == ["@reserve"]
    finally:
        data = server.load_data()
        data["chains"] = [ch for ch in data["chains"] if ch.get("service") != "system_tun"] + keep
        server.cm.save(data, server.B.set_)
        _rsv_reset(server)


def test_reserve_model_and_runner():
    """chains_model: ensure_reserve_chain (made once, migration, never removed), normalize keeps one flag and drops
    "@reserve" from the reserve chain's own lists, pool_levels -> "@reserve", hop_parallel_nodes never names it,
    needed follows "parallel_nodes"; the watcher's parallel_members dials the reserve chain's port ("socket:<port>"),
    never for itself / in a cycle / without a port; chain_runtime makes it a socks outbound without dialerProxy."""
    cm, _cf, _cu = _chains_mods()
    import chains_watcher as cw
    from vless2socks import chain_runtime as rt
    d = cm.empty()
    assert cm.ensure_reserve_chain(d, enabled=False, pool={"nodes": ["a"]}) == (None, False)
    rc, made = cm.ensure_reserve_chain(d, enabled=True, pool={"nodes": ["a", "b"], "auto": False})
    assert made and rc["hops"] == [{"kind": "proxy", "ref": "a"}] and rc["subs"][0]["ref"] == "b"
    assert cm.ensure_reserve_chain(d, enabled=True, pool={"nodes": ["c"]}) == (rc, False)
    rc["hops"][0]["parallel"] = ["@reserve", "z"]
    dup = cm.new_chain(d, hops=[{"kind": "proxy", "ref": "x"}])
    dup["reserve_node"] = True
    n = cm.normalize(d)
    assert [ch.get("reserve_node", False) for ch in n["chains"]] == [True, False]
    assert n["chains"][0]["hops"][0]["parallel"] == ["z"]
    assert cm.remove_chain(n, n["chains"][0]["id"]) is False
    other = {"id": "chain-7", "hops": [{"kind": "proxy", "ref": "x", "parallel": ["@reserve", "y"]},
                                       {"kind": "proxy", "ref": "w"}]}
    assert cm.hop_parallel_nodes(other["hops"][0]) == ["y"]
    assert cm.pool_levels(other, (), None, {"default_all": True}, enabled=True, rsv=n["chains"][0]) == {1: ["@reserve"]}
    assert cm.pool_levels(other, (), None, {"default_all": True}, enabled=True, rsv=False) == {}
    assert cm.pool_levels(n["chains"][0], (), None, {"default_all": True}, enabled=True, rsv=n["chains"][0]) == {}
    # the runner
    w = cw.Watcher.__new__(cw.Watcher)
    w.log = lambda *_a: None
    w.reserve_rc = {"id": "chain-9", "reserve_node": True, "tun_bypass": True, "port": 1955, "hops": []}
    orig = cm.parallel_nodes_enabled
    cm.parallel_nodes_enabled = lambda get=None: True
    try:
        ch = {"id": "chain-3", "hops": [{"kind": "group", "ref": "app1.vless", "parallel": ["@reserve"]},
                                        {"kind": "proxy", "ref": "C", "parallel": ["@reserve"]}]}
        assert w.parallel_members(ch, [], None, 0) == {0: [("@reserve", "socket:1955")],
                                                      1: [("@reserve", "socket:1955")]}
        main = {"id": "chain-1", "service": "system_tun", "hops": [{"kind": "proxy", "ref": "B",
                                                                   "parallel": ["@reserve"]}]}
        assert w.parallel_members(main, [], None, 0) == {0: [("@reserve", "socket:1955")]}
        w.reserve_rc = dict(w.reserve_rc, tun_bypass=False)
        assert w.parallel_members(main, [], None, 0) == {}                     # a cycle: left out
        w.reserve_rc = dict(w.reserve_rc, tun_bypass=True, port=0)
        assert w.parallel_members(ch, [], None, 0) == {}                       # no port yet
        w.reserve_rc = {"id": "chain-9", "reserve_node": True, "tun_bypass": True, "port": 1955,
                        "hops": [{"kind": "proxy", "ref": "A", "parallel": ["@reserve"]}]}
        assert w.parallel_members(w.reserve_rc, [], None, 0) == {}             # never itself
    finally:
        cm.parallel_nodes_enabled = orig
    u = "vless://11111111-2222-3333-4444-555555555555@203.0.113.7:443?encryption=none&type=tcp#t"
    chain = {"id": "chain-3", "port": 1903, "hops": [{"kind": "proxy", "ref": "B"}, {"kind": "proxy", "ref": "C"}]}
    cfg = rt.build_chain_config(chain, 21001, [u], [31000, 31001],
                                parallel={1: {"probe": 31010, "members": [("socket:1955", 31011)]}})
    tags = {o["tag"]: o for o in cfg["outbounds"]}
    assert tags["hop2p1"]["protocol"] == "socks" and tags["hop2p1"]["settings"]["servers"][0]["port"] == 1955
    assert "streamSettings" not in tags["hop2p1"]


# ── "Резервный узел 2" and "Донор прокси вне очереди" (docs/RESERVE2_DONOR_CONTRACT.md 1.2, 2.4) ──
def _rsv2_reset(server):
    """_rsv_reset + "Резервный узел 2" off (no chain stored) + "donor_nodes" on + no mock donors / dead levels."""
    _rsv_reset(server)
    server.B.set_(server.RESERVE2_KEY, {"enabled": False, "default_all": False})
    server.B.set_(server.DONOR_KEY, True)
    server.B.rt.donors.clear()
    server.B.rt.dead_levels.clear()


def _mock_up(server, cid, n_hops):
    """The mock chain `cid` up now (no START_DELAY_S) with every hop "ok" (no random dead hop)."""
    c = server.cm.find(server.load_data(), cid)
    server.B.rt.start_chain(cid, c)
    server.B.rt.m[cid].update(state="up", since=0.0, pings={i: ("ok", 50 + i) for i in range(n_hops)}, checked=1.0)


def _main_clean(server):
    """The main node of the sandbox (made when the copy has none) without any reserve -> (its id, the main chains to
    put back after)."""
    data = server.load_data()
    keep = [ch for ch in data["chains"] if ch.get("service") == "system_tun"]
    main = next((ch for ch in data["chains"] if ch.get("service") == "system_tun"), None)
    if main is None:
        main = server.cm.new_chain(data, hops=[{"kind": "proxy", "ref": "PV-1"}], name="Главный узел")
        main["service"] = "system_tun"
    for h in list(main.get("hops") or []) + [s.get("hop") or {} for s in main.get("subs") or []]:
        h.pop("parallel", None)
    server.cm.save(data, server.B.set_)
    return main["id"], keep


def _main_back(server, keep):
    data = server.load_data()
    data["chains"] = [ch for ch in data["chains"] if ch.get("service") != "system_tun"] + keep
    server.cm.save(data, server.B.set_)


def test_reserve2_switch_state_order_and_lock(par_client):
    """⚙ "Резервный узел 2": GET / PUT /api/settings/reserve2 ({enabled}, 422 not a bool); on - the chain is made
    ("reserve_node": 2 stored, reserve_node true / reserve_slot 2 in the view, Прямой режим, a port), third in
    state.chains after the main node and Р1; state reserve_chain2 / reserve2; off - hidden, kept, reserve_chain2 null;
    the final switch needs "parallel_nodes"; PATCH {enabled} of it = the setting; DELETE - 409 RESERVE2_LOCKED."""
    c, server, made = par_client
    _rsv2_reset(server)
    try:
        assert c.get("/api/settings/reserve2").json() == {"enabled": False}
        s = _rsv_state(c)
        assert s["reserve_chain2"] is None and s["reserve2"] == {"enabled": False, "default_all": False}
        assert s["donor_nodes"] is True and s["reserve_chain"]
        assert not any(ch.get("reserve_slot") == 2 for ch in s["chains"])
        for bad in ({"enabled": "yes"}, {"enabled": 1}, {}):
            assert c.put("/api/settings/reserve2", json=bad).status_code == 422
        r = c.put("/api/settings/reserve2", json={"enabled": True})
        assert r.status_code == 200 and r.json() == {"enabled": True}
        assert c.get("/api/settings/reserve2").json() == {"enabled": True}
        s = _rsv_state(c)
        r1, r2 = s["reserve_chain"], s["reserve_chain2"]
        assert r2 and r2 != r1 and s["reserve2"]["enabled"] is True
        ids = [ch["id"] for ch in s["chains"]]
        rest = [ch for ch in s["chains"] if not ch.get("system_tun")]
        assert [ch["id"] for ch in rest[:2]] == [r1, r2] and ids.index(r2) == ids.index(r1) + 1
        v1, v2 = rest[0], rest[1]
        assert v1["reserve_node"] is True and v1["reserve_slot"] == 1
        assert v2["reserve_node"] is True and v2["reserve_slot"] == 2 and v2["name"] == "Резервный узел 2"
        assert v2["enabled"] is True and v2["tun_bypass"] is True and v2["local_socks"] in range(1900, 2000)
        assert v2["donors"] == [] and v2["lent"] == []
        assert all(ch["reserve_slot"] is None for ch in rest[2:])
        stored = server.cm.find(server.load_data(), r2)
        assert stored["reserve_node"] == 2 and stored["hops"] == []
        assert sum(1 for ch in server.load_data()["chains"] if ch.get("reserve_node") == 2) == 1
        _rsv_state(c)                                                          # made once
        assert sum(1 for ch in server.load_data()["chains"] if ch.get("reserve_node") == 2) == 1
        # DELETE - locked
        r = c.delete(f"/api/chains/{r2}")
        assert r.status_code == 409 and r.json()["detail"] == server.cm.RESERVE2_LOCKED
        # PATCH {enabled} of Р2 = the setting "reserve2" (never "parallel_nodes")
        r = c.patch(f"/api/chains/{r2}", json={"enabled": False})
        assert r.status_code == 200 and r.json()["enabled"] is False
        assert server.B.get(server.RESERVE2_KEY)["enabled"] is False
        assert server.B.get(server.PARALLEL_NODES_KEY) is True
        s = _rsv_state(c)
        assert s["reserve_chain2"] is None and r2 not in [ch["id"] for ch in s["chains"]]
        assert s["reserve_chain"] == r1
        assert server.cm.find(server.load_data(), r2) is not None              # kept
        assert r2 not in server.cm.needed(server.load_data(), None)
        assert c.patch(f"/api/chains/{r2}", json={"enabled": True}).status_code == 200
        assert _rsv_state(c)["reserve_chain2"] == r2
        # the final switch: "parallel_nodes" off hides both (the stored "reserve2" stays on)
        c.put("/api/settings/parallel_nodes", json={"enabled": False})
        s = _rsv_state(c)
        assert s["reserve_chain"] is None and s["reserve_chain2"] is None and s["reserve2"]["enabled"] is True
        assert c.get("/api/settings/reserve2").json() == {"enabled": True}
        c.put("/api/settings/parallel_nodes", json={"enabled": True})
        assert _rsv_state(c)["reserve_chain2"] == r2
    finally:
        _rsv2_reset(server)


def test_reserve2_member_candidates_two_reserves_and_refusals(par_client):
    """"@reserve2": the candidates name it second (only while "reserve2" is stored on) with slot; one hop takes both
    "@reserve" and "@reserve2" (decision 18.11.2026); the same id twice - 409 RESERVE2_TWICE, Р2 on itself - 409
    RESERVE2_SELF; Р2 off - RESERVE2_OFF; ParallelNode "@reserve2" - reserve, chain, slot 2."""
    c, server, made = par_client
    _rsv2_reset(server)
    try:
        cid = _par_chain(c, made)["id"]
        cands = c.get(f"/api/chains/{cid}/candidates?index=1&mode=parallel").json()
        assert cands[0]["id"] == "@reserve" and cands[0]["slot"] == 1
        assert all(x["id"] != "@reserve2" for x in cands)
        assert c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "@reserve2"}).status_code == 409
        c.put("/api/settings/reserve2", json={"enabled": True})
        s = _rsv_state(c)
        r1, r2 = s["reserve_chain"], s["reserve_chain2"]
        cands = c.get(f"/api/chains/{cid}/candidates?index=1&mode=parallel").json()
        assert [x["id"] for x in cands[:2]] == ["@reserve", "@reserve2"]
        assert cands[1]["slot"] == 2 and cands[1]["chain"] == r2 and cands[1]["reserve"] is True
        assert cands[1]["proto"] == "chain" and cands[1]["problem"] is None and cands[1]["name"] == "Резервный узел 2"
        # two reserves on one hop
        r = c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "@reserve"})
        assert r.status_code == 200, r.text
        r = c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "@reserve2"})
        assert r.status_code == 200, r.text
        rows = r.json()["hops"][1]["parallel"]
        assert [p["sid"] for p in rows] == ["@reserve", "@reserve2"]
        assert [p["slot"] for p in rows] == [1, 2] and [p["chain"] for p in rows] == [r1, r2]
        assert all(p["reserve"] is True and p["type"] == "chain" for p in rows)
        assert rows[1]["label"] == "Резервный узел 2"
        assert server.cm.find(server.load_data(), cid)["hops"][1]["parallel"] == ["@reserve", "@reserve2"]
        bad = c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "@reserve2"})
        assert bad.status_code == 409 and bad.json()["detail"] == server.cm.RESERVE2_TWICE
        # the third member still fits (<= 3 per level), the fourth - PAR_FULL
        assert c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "PV-5"}).status_code == 200
        bad = c.post(f"/api/chains/{cid}/hops/1/parallel", json={"sid": "PV-6"})
        assert bad.status_code == 409 and bad.json()["detail"] == server.cm.PAR_FULL
        # PATCH {parallel} with both
        r = c.patch(f"/api/chains/{cid}/hops/2", json={"parallel": ["@reserve2", "@reserve"]})
        assert r.status_code == 200, r.text
        assert [p["sid"] for p in r.json()["hops"][2]["parallel"]] == ["@reserve2", "@reserve"]
        # Р2 itself: never its own reserve
        r = c.post(f"/api/chains/{r2}/hops", json={"index": 0, "kind": "proxy", "ref": "PV-7"})
        assert r.status_code == 200, r.text
        bad = c.post(f"/api/chains/{r2}/hops/0/parallel", json={"sid": "@reserve2"})
        assert bad.status_code == 409 and bad.json()["detail"] == server.cm.RESERVE2_SELF
        own = c.get(f"/api/chains/{r2}/candidates?index=0&mode=parallel").json()
        assert next(x for x in own if x["id"] == "@reserve2")["problem"] == server.cm.RESERVE2_SELF
        # Р2 off: "@reserve2" refused (RESERVE2_OFF), the stored one stays
        c.put("/api/settings/reserve2", json={"enabled": False})
        cid2 = _par_chain(c, made, ("PV-4", "PV-6"))["id"]
        bad = c.post(f"/api/chains/{cid2}/hops/1/parallel", json={"sid": "@reserve2"})
        assert bad.status_code == 409 and bad.json()["detail"] == server.cm.RESERVE2_OFF, bad.text
        assert "@reserve2" in server.cm.find(server.load_data(), cid)["hops"][1]["parallel"]
    finally:
        _rsv2_reset(server)


def test_reserve2_cycle_through_the_main_node_and_loop(par_client):
    """The main node takes "@reserve2" only while Р2 goes past it; then Р2 cannot switch Прямой режим off / «Главный
    ∥ мост» on (409 RESERVE2_CYCLE_OFF); Р1 <-> Р2 - only one way (RESERVE_LOOP); the transitive Главный -> Р1 -> Р2:
    Р2 cannot ride the main node either (409)."""
    c, server, made = par_client
    _rsv2_reset(server)
    mid, keep = _main_clean(server)
    try:
        c.put("/api/settings/reserve2", json={"enabled": True})
        s = _rsv_state(c)
        r1, r2 = s["reserve_chain"], s["reserve_chain2"]
        assert r1 and r2
        for rid, ref in ((r1, "PV-6"), (r2, "PV-7")):
            assert c.post(f"/api/chains/{rid}/hops", json={"index": 0, "kind": "proxy", "ref": ref}).status_code == 200
        # Главный -> Р2 directly
        r = c.post(f"/api/chains/{mid}/hops/0/parallel", json={"sid": "@reserve2"})
        assert r.status_code == 200, r.text
        bad = c.patch(f"/api/chains/{r2}", json={"tun_bypass": False})
        assert bad.status_code == 409 and bad.json()["detail"] == server.cm.RESERVE2_CYCLE_OFF
        bad = c.patch(f"/api/chains/{r2}", json={"parallel_main": True})
        assert bad.status_code == 409 and bad.json()["detail"] == server.cm.RESERVE2_CYCLE_OFF
        assert c.delete(f"/api/chains/{mid}/hops/0/parallel/@reserve2").status_code == 200
        # Р1 -> Р2 allowed, then Р2 -> Р1 is a loop
        r = c.post(f"/api/chains/{r1}/hops/0/parallel", json={"sid": "@reserve2"})
        assert r.status_code == 200, r.text
        bad = c.post(f"/api/chains/{r2}/hops/0/parallel", json={"sid": "@reserve"})
        assert bad.status_code == 409 and bad.json()["detail"].startswith("цикл резервов:"), bad.text
        assert "Резервный узел 2" in bad.json()["detail"]
        # Главный -> Р1 -> Р2: Р2 cannot go through the main node (transitive)
        r = c.post(f"/api/chains/{mid}/hops/0/parallel", json={"sid": "@reserve"})
        assert r.status_code == 200, r.text
        bad = c.patch(f"/api/chains/{r2}", json={"tun_bypass": False})
        assert bad.status_code == 409, bad.text
        assert bad.json()["detail"] == server.cm.RESERVE2_CYCLE_OFF or bad.json()["detail"].startswith("цикл")
        # nothing holds Р2 any more: it may ride the main node
        assert c.delete(f"/api/chains/{r1}/hops/0/parallel/@reserve2").status_code == 200
        assert c.patch(f"/api/chains/{r2}", json={"tun_bypass": False}).status_code == 200
        bad = c.post(f"/api/chains/{mid}/hops/0/parallel", json={"sid": "@reserve2"})
        assert bad.status_code == 409 and bad.json()["detail"] == server.cm.RESERVE2_CYCLE
    finally:
        _main_back(server, keep)
        _rsv2_reset(server)


def test_reserve2_card_api_n_and_apply(par_client):
    """GET /api/reserve?n=2 (n, sid "@reserve2", donors; applied via reserve / pool / own of slot 2, Р2 itself not
    listed); no n = n 1; n=3 / n=x - 422 "n: 1 или 2"; PUT ?n=2 {default_all} -> "reserve2" "default_all"
    (nodes - 422); POST / DELETE /api/reserve/apply?n=2 (n in the body too); 409 RESERVE2_OFF / RESERVE2_SELF."""
    c, server, made = par_client
    _rsv2_reset(server)
    try:
        for q in ("?n=3", "?n=0", "?n=x"):
            r = c.get("/api/reserve" + q)
            assert r.status_code == 422 and r.json()["detail"] == "n: 1 или 2", q
        assert c.put("/api/reserve?n=3", json={"default_all": True}).status_code == 422
        assert c.post("/api/reserve/apply?n=3", json={"cid": "x"}).status_code == 422
        g1 = c.get("/api/reserve").json()
        assert g1["n"] == 1 and g1["sid"] == "@reserve" and g1["donors"] == []
        assert c.get("/api/reserve?n=1").json()["n"] == 1
        cid = _par_chain(c, made)["id"]
        # Р2 off: apply - 409 RESERVE2_OFF
        bad = c.post("/api/reserve/apply?n=2", json={"cid": cid})
        assert bad.status_code == 409 and bad.json()["detail"] == server.cm.RESERVE2_OFF
        g = c.get("/api/reserve?n=2").json()
        assert g["n"] == 2 and g["sid"] == "@reserve2" and g["enabled"] is False and g["chain"] is None
        c.put("/api/settings/reserve2", json={"enabled": True})
        r2 = _rsv_state(c)["reserve_chain2"]
        g = c.get("/api/reserve?n=2").json()
        assert g["chain"] == r2 and g["enabled"] is True and g["name"] == "Резервный узел 2"
        assert g["default_all"] is False and g["donors"] == []
        # apply at hop 2 (?n=2), then at every hop (n in the body)
        r = c.post("/api/reserve/apply?n=2", json={"cid": cid, "hop": 1})
        assert r.status_code == 200, r.text
        assert r.json()["applied"] == [{"hop": 1, "unit": None}] and r.json()["reserve"]["n"] == 2
        assert server.cm.find(server.load_data(), cid)["hops"][1]["parallel"] == ["@reserve2"]
        assert c.post(f"/api/chains/{cid}/hops/2/parallel", json={"sid": "@reserve"}).status_code == 200
        r = c.post("/api/reserve/apply", json={"cid": cid, "n": 2})
        assert r.status_code == 200, r.text
        assert r.json()["applied"] == [{"hop": 0, "unit": None}, {"hop": 2, "unit": None}]
        assert r.json()["skipped"] == [{"hop": 1, "unit": None, "reason": server.cm.RESERVE2_TWICE}]
        assert server.cm.find(server.load_data(), cid)["hops"][2]["parallel"] == ["@reserve", "@reserve2"]
        # the query wins over the body
        r = c.request("DELETE", "/api/reserve/apply?n=2", json={"cid": cid, "hop": 2, "n": 1})
        assert r.status_code == 200 and r.json()["applied"] == [{"hop": 2, "unit": None}]
        assert server.cm.find(server.load_data(), cid)["hops"][2]["parallel"] == ["@reserve"]
        # applied of slot 2: "reserve" where "@reserve2" stands, "own" - the hop with only "@reserve"
        mine = {a["hop"]: a["via"] for a in c.get("/api/reserve?n=2").json()["applied"] if a["cid"] == cid}
        assert mine == {0: "reserve", 1: "reserve", 2: "own"}
        mine1 = {a["hop"]: a["via"] for a in c.get("/api/reserve").json()["applied"] if a["cid"] == cid}
        assert mine1 == {0: "own", 1: "own", 2: "reserve"}
        assert all(a["cid"] != r2 for a in c.get("/api/reserve?n=2").json()["applied"])
        # Р2 itself
        bad = c.post("/api/reserve/apply?n=2", json={"cid": r2})
        assert bad.status_code == 409 and bad.json()["detail"] == server.cm.RESERVE2_SELF
        r = c.request("DELETE", "/api/reserve/apply?n=2", json={"cid": cid})
        assert [a["hop"] for a in r.json()["applied"]] == [0, 1]
        # PUT ?n=2 {default_all}: "reserve2" "default_all", never "reserve_pool"
        assert c.put("/api/reserve?n=2", json={"nodes": ["PV-1"]}).status_code == 422
        assert c.put("/api/reserve?n=2", json={"auto": True}).status_code == 422
        assert c.put("/api/reserve?n=2", json={"default_all": "yes"}).status_code == 422
        g = c.put("/api/reserve?n=2", json={"default_all": True}).json()
        assert g["n"] == 2 and g["default_all"] is True
        r2_saved = server.B.get(server.RESERVE2_KEY)
        assert r2_saved["enabled"] is True and r2_saved["default_all"] is True
        assert server.B.get(server.RESERVE_POOL_KEY)["default_all"] is False
        r2_state = _rsv_state(c)["reserve2"]
        assert r2_state["enabled"] is True and r2_state["default_all"] is True
        ch = next(x for x in _rsv_state(c)["chains"] if x["id"] == cid)
        assert [[p["sid"] for p in h["parallel"]] for h in ch["hops"]] == [["@reserve2"], ["@reserve2"], ["@reserve"]]
        assert ch["hops"][0]["parallel"][0]["pool"] is True and ch["hops"][0]["parallel"][0]["slot"] == 2
        vias = {a["hop"]: a["via"] for a in c.get("/api/reserve?n=2").json()["applied"] if a["cid"] == cid}
        assert vias == {0: "pool", 1: "pool", 2: "own"}
        for rid in (_rsv_state(c)["reserve_chain"], r2):                       # default_all never on a reserve node
            rc = next(x for x in _rsv_state(c)["chains"] if x["id"] == rid)
            assert all(not p.get("pool") for h in rc["hops"] for p in h["parallel"])
    finally:
        _rsv2_reset(server)


def test_donor_settings_and_live_guard(par_client):
    """⚙ "Донор прокси вне очереди": GET / PUT /api/settings/donor_nodes ({enabled}, no key - true, 422 not a bool),
    state donor_nodes; GET /api/donors {enabled, hold_s, release_s, rows}; POST /api/sandbox/donor - 422 on a bad
    body, 404 no chain / hop, a non-recipient -> problem DONOR_NOT_RECIPIENT; 409 in live."""
    c, server, made = par_client
    _rsv2_reset(server)
    try:
        assert c.get("/api/settings/donor_nodes").json() == {"enabled": True}
        for bad in ({"enabled": "no"}, {"enabled": None}, {}):
            assert c.put("/api/settings/donor_nodes", json=bad).status_code == 422
        g = c.get("/api/donors").json()
        assert g["enabled"] is True and g["hold_s"] == server.cm.DONOR_HOLD_S
        assert g["release_s"] == server.cm.DONOR_RELEASE_S and g["rows"] == []
        assert c.put("/api/settings/donor_nodes", json={"enabled": False}).json() == {"enabled": False}
        assert server.B.get(server.DONOR_KEY) is False
        assert _rsv_state(c)["donor_nodes"] is False and c.get("/api/donors").json()["enabled"] is False
        assert c.put("/api/settings/donor_nodes", json={"enabled": True}).json() == {"enabled": True}
        cid = _par_chain(c, made)["id"]
        for bad in ({"cid": cid, "hop": 0}, {"cid": cid, "hop": "0", "dead": True}, {"hop": 0, "dead": True},
                    {"cid": cid, "hop": 1, "unit": 5, "dead": True}):
            assert c.post("/api/sandbox/donor", json=bad).status_code == 422, bad
        assert c.post("/api/sandbox/donor", json={"cid": "chain-999999", "hop": 0, "dead": True}).status_code == 404
        assert c.post("/api/sandbox/donor", json={"cid": cid, "hop": 9, "dead": True}).status_code == 404
        r = c.post("/api/sandbox/donor", json={"cid": cid, "hop": 1, "dead": True}).json()
        assert r == {"donor": None, "problem": server.cm.DONOR_NOT_RECIPIENT}
        assert c.post("/api/sandbox/donor", json={"cid": cid, "hop": 1, "dead": False}).json() == \
            {"donor": None, "problem": None}
        # live: no sandbox
        live = server.live
        server.live = lambda: True
        try:
            r = c.post("/api/sandbox/donor", json={"cid": cid, "hop": 1, "dead": True})
            assert r.status_code == 409 and "песочницы нет" in r.json()["detail"]
        finally:
            server.live = live
    finally:
        _rsv2_reset(server)


def test_donor_sandbox_pick_views_and_release(par_client):
    """POST /api/sandbox/donor {dead: true} on a level of Р1: chains_model.donor_pick over the mock states lends the
    working proxy of another chain -> DonorRow; Hop.donor / Chain.donors of Р1 (in_use, the last ladder row),
    par_carrier = len(stored) + 1, par_reserve with donor true, Chain.lent of the donor chain, GET /api/donors and
    /api/reserve donors; donor_nodes off -> no donor (problem), the held ones dropped; dead false - released."""
    c, server, made = par_client
    _rsv2_reset(server)
    try:
        rid = _rsv_state(c)["reserve_chain"]
        for i, ref in enumerate(("PV-6", "PV-7")):
            assert c.post(f"/api/chains/{rid}/hops", json={"index": i, "kind": "proxy", "ref": ref}).status_code == 200
        assert c.post(f"/api/chains/{rid}/hops/1/parallel", json={"sid": "PV-5"}).status_code == 200
        src = _par_chain(c, made, ("PV-1", "PV-2", "PV-3"))["id"]
        _mock_up(server, rid, 2)
        _mock_up(server, src, 3)
        r = c.post("/api/sandbox/donor", json={"cid": rid, "hop": 1, "dead": True})
        assert r.status_code == 200, r.text
        got = r.json()
        assert got["problem"] is None, got
        d = got["donor"]
        assert d["key"] == "1" and d["hop"] == 1 and d["unit"] is None and d["from_chain"] == src
        assert d["sid"] in ("PV-2", "PV-3") and d["from_hop"] in (1, 2) and d["mode"] == "member"
        assert d["status"] == "ok" and d["label"] and d["type"] == "vless"
        assert set(d) >= {"key", "hop", "unit", "sid", "label", "type", "country", "flag", "from_chain", "from_name",
                          "from_hop", "mode", "since", "status", "ping_ms", "in_use"}
        s = _rsv_state(c)
        rc = next(x for x in s["chains"] if x["id"] == rid)
        h = rc["hops"][1]
        assert h["donor"]["sid"] == d["sid"] and h["donor"]["in_use"] is True
        assert rc["hops"][0]["donor"] is None
        assert [x["sid"] for x in rc["donors"]] == [d["sid"]]
        assert h["par_carrier"] == len(h["parallel"]) + 1 == 2                 # the donor - after the stored list
        assert all(p["sid"] != d["sid"] for p in h["parallel"])                # never shown as a stored reserve
        assert any(x.get("donor") is True and x["index"] == 1 and x["sid"] == d["sid"] for x in rc["par_reserve"])
        sc = next(x for x in s["chains"] if x["id"] == src)
        assert sc["donors"] == []
        assert sc["lent"] == [{"hop": d["from_hop"], "sid": d["sid"], "to_chain": rid, "to_name": rc["name"],
                               "to_hop": 1, "to_unit": None, "in_use": True}]
        rows = c.get("/api/donors").json()["rows"]
        assert [(x["cid"], x["sid"]) for x in rows] == [(rid, d["sid"])] and rows[0]["name"] == rc["name"]
        assert [x["sid"] for x in c.get("/api/reserve").json()["donors"]] == [d["sid"]]
        # a second dead level never gets the same proxy (one sid is lent once)
        r = c.post("/api/sandbox/donor", json={"cid": rid, "hop": 0, "dead": True}).json()
        assert r["donor"] is None or r["donor"]["sid"] != d["sid"]
        c.post("/api/sandbox/donor", json={"cid": rid, "hop": 0, "dead": False})
        # dead false: released
        assert c.post("/api/sandbox/donor", json={"cid": rid, "hop": 1, "dead": False}).json() == \
            {"donor": None, "problem": None}
        rc = next(x for x in _rsv_state(c)["chains"] if x["id"] == rid)
        assert rc["donors"] == [] and rc["hops"][1]["donor"] is None
        assert next(x for x in _rsv_state(c)["chains"] if x["id"] == src)["lent"] == []
        # donor_nodes off: the held ones dropped, no donor (the reason)
        assert c.post("/api/sandbox/donor", json={"cid": rid, "hop": 1, "dead": True}).json()["donor"]
        c.put("/api/settings/donor_nodes", json={"enabled": False})
        assert c.get("/api/donors").json()["rows"] == []
        r = c.post("/api/sandbox/donor", json={"cid": rid, "hop": 1, "dead": True}).json()
        assert r["donor"] is None and r["problem"]
        c.put("/api/settings/donor_nodes", json={"enabled": True})
        assert c.post("/api/sandbox/donor", json={"cid": rid, "hop": 1, "dead": True}).json()["donor"]
    finally:
        _rsv2_reset(server)


def test_donor_sandbox_reserve_never_takes_from_main_and_main_preempts(par_client):
    """POST /api/sandbox/donor: Reserve (R1/R2) never borrows from Main 1 (or Main 2), Main's `lent` stays [],
    and when Main requests a donor that R1 holds from an ordinary chain, Main preempts R1's donor."""
    c, server, made = par_client
    _rsv2_reset(server)
    main_id, keep = _main_clean(server)
    try:
        rid = _rsv_state(c)["reserve_chain"]
        for i, ref in enumerate(("PV-6", "PV-7")):
            assert c.post(f"/api/chains/{rid}/hops", json={"index": i, "kind": "proxy", "ref": ref}).status_code == 200
        # Ensure Main 1 has 2 hops (PV-1, PV-2), and ONLY Main 1 + R1 are up (no ordinary chains running)
        d0 = server.load_data()
        mc = server.cm.find(d0, main_id)
        mc["hops"] = [server.cm.hop("proxy", "PV-1"), server.cm.hop("proxy", "PV-2")]
        server.cm.save(d0, server.B.set_)
        server.B.rt.m.clear()
        _mock_up(server, main_id, 2)
        _mock_up(server, rid, 2)

        # 1. Only Main 1 is up -> R1 gets NO donor on hop 1, Main 1's lent stays []
        r_rsv = c.post("/api/sandbox/donor", json={"cid": rid, "hop": 1, "dead": True})
        assert r_rsv.status_code == 200, r_rsv.text
        assert r_rsv.json()["donor"] is None
        st1 = _rsv_state(c)
        assert next(x for x in st1["chains"] if x["id"] == main_id)["lent"] == []

        # 2. Add ONE ordinary chain (PV-3, PV-4) with only hop 1 up -> R1 takes PV-4 -> Main 1 preempts PV-4!
        src = _par_chain(c, made, ("PV-3", "PV-4"))["id"]
        _mock_up(server, src, 2)
        server.B.rt.m[src]["pings"] = {0: ("dead", None), 1: ("ok", 45)}
        r_rsv2 = c.post("/api/sandbox/donor", json={"cid": rid, "hop": 1, "dead": True}).json()
        assert r_rsv2["donor"] is not None and r_rsv2["donor"]["sid"] == "PV-4"
        assert r_rsv2["donor"]["from_chain"] == src

        r_main = c.post("/api/sandbox/donor", json={"cid": main_id, "hop": 1, "dead": True}).json()
        assert r_main["donor"] is not None and r_main["donor"]["sid"] == "PV-4"
        st2 = _rsv_state(c)
        assert [x["sid"] for x in next(x for x in st2["chains"] if x["id"] == main_id)["donors"]] == ["PV-4"]
        assert next(x for x in st2["chains"] if x["id"] == rid)["donors"] == []
        assert next(x for x in st2["chains"] if x["id"] == main_id)["lent"] == []
    finally:
        _main_back(server, keep)
        _rsv2_reset(server)


def test_shared_vless_settings_state_and_sharing(par_client):
    """⚙ "Общие VLESS-прокси Главного и Резервного узла": GET / PUT /api/settings/main_reserve_shared_vless
    ({enabled}, default True, 422 on non-bool), state main_reserve_shared_vless, Chain.shared_vless passthrough
    from runtime STATE[cid]["shared_vless"], /api/sandbox/reset restores True, and Main+Р1 VLESS sharing behavior."""
    c, server, made = par_client
    _rsv2_reset(server)
    main_id, keep = _main_clean(server)
    try:
        # default True
        assert c.get("/api/settings/main_reserve_shared_vless").json() == {"enabled": True}
        s = _rsv_state(c)
        assert s["main_reserve_shared_vless"] is True
        assert all(ch.get("shared_vless") is None for ch in s["chains"])

        # strict bool validation -> 422
        for bad in ({"enabled": "yes"}, {"enabled": 1}, {"enabled": None}, {}):
            assert c.put("/api/settings/main_reserve_shared_vless", json=bad).status_code == 422, bad

        # toggle False / True reflected in settings and /api/state
        assert c.put("/api/settings/main_reserve_shared_vless", json={"enabled": False}).json() == {"enabled": False}
        assert server.B.get(server.SHARED_VLESS_KEY) is False
        assert _rsv_state(c)["main_reserve_shared_vless"] is False
        assert c.put("/api/settings/main_reserve_shared_vless", json={"enabled": True}).json() == {"enabled": True}
        assert server.B.get(server.SHARED_VLESS_KEY) is True
        assert _rsv_state(c)["main_reserve_shared_vless"] is True

        # Chain.shared_vless populated from runtime STATE[cid]["shared_vless"]
        rid = _rsv_state(c)["reserve_chain"]
        assert c.post(f"/api/chains/{rid}/hops", json={"index": 0, "kind": "proxy", "ref": "PV-6"}).status_code == 200
        _mock_up(server, rid, 1)
        server.B.rt.shared_vless[rid] = {
            "stable_since": "2026-11-24T00:10:00Z", "signaled_at": "2026-11-24T00:10:15Z",
            "signaled_sid": "PV-6", "converging_to": None, "state": "signaled",
        }
        rc_view = next(x for x in _rsv_state(c)["chains"] if x["id"] == rid)
        assert rc_view["shared_vless"] == {
            "stable_since": "2026-11-24T00:10:00Z", "signaled_at": "2026-11-24T00:10:15Z",
            "signaled_sid": "PV-6", "converging_to": None, "state": "signaled",
        }
        # live from_view passthrough (ISO string timestamps + numeric fallback + empty string -> None)
        rt_live = server.rtm.from_view(
            {"id": rid, "hops": [{"kind": "proxy", "ref": "PV-6"}]},
            {"id": rid, "running": True, "ok": True, "hops": [{"ref": "PV-6", "ok": True}]},
            {"running": True, "shared_vless": {
                "stable_since": "2026-11-24T00:10:00Z", "signaled_at": "2026-11-24T00:10:15Z",
                "signaled_sid": "PV-6", "converging_to": None, "state": "signaled",
            }},
        )
        assert rt_live["shared_vless"] == {
            "stable_since": "2026-11-24T00:10:00Z", "signaled_at": "2026-11-24T00:10:15Z",
            "signaled_sid": "PV-6", "converging_to": None, "state": "signaled",
        }
        rt_live_num = server.rtm.from_view(
            {"id": rid, "hops": [{"kind": "proxy", "ref": "PV-6"}]},
            {"id": rid, "running": True, "ok": True, "hops": [{"ref": "PV-6", "ok": True}]},
            {"running": True, "shared_vless": {
                "stable_since": 10.0, "signaled_at": "",
                "signaled_sid": "PV-6", "converging_to": "PV-1", "state": "converging",
            }},
        )
        assert rt_live_num["shared_vless"] == {
            "stable_since": 10.0, "signaled_at": None,
            "signaled_sid": "PV-6", "converging_to": "PV-1", "state": "converging",
        }
        assert server.rtm.from_view(
            {"id": rid, "hops": [{"kind": "proxy", "ref": "PV-6"}]},
            {"id": rid, "running": True, "ok": True, "hops": [{"ref": "PV-6", "ok": True}]},
            {"running": True},
        )["shared_vless"] is None

        # Main + Р1 VLESS candidate sharing behavior when enabled vs disabled
        assert c.put(f"/api/chains/{main_id}/hops/0", json={"kind": "proxy", "ref": "PV-1"}).status_code == 200
        sv_set = c.post("/api/sets", json={"name": "SV-Test", "types": ["vless"], "proxies": ["PV-1", "PV-6"]})
        assert sv_set.status_code == 200, sv_set.text
        sv_set_id = sv_set.json()["id"]
        assert c.post(f"/api/chains/{rid}/hops/0/sets", json={"set_ids": [sv_set_id]}).status_code == 200
        data = server.load_data()
        nodes = server.load_nodes()
        r_chain = server.cm.find(data, rid)
        # Main holds PV-1; Р1 (favorites bridge hop 1) can share PV-1 when enabled, blocked when disabled
        assert c.put("/api/settings/main_reserve_shared_vless", json={"enabled": True}).status_code == 200
        assert server.cm.bridge_taken(data, r_chain, "PV-1", nodes=nodes) == ""
        assert c.put("/api/settings/main_reserve_shared_vless", json={"enabled": False}).status_code == 200
        assert server.cm.bridge_taken(data, r_chain, "PV-1", nodes=nodes) != ""

        # /api/sandbox/reset restores main_reserve_shared_vless back to True and clears mock shared_vless
        assert c.post("/api/sandbox/reset").status_code == 200
        assert c.get("/api/settings/main_reserve_shared_vless").json() == {"enabled": True}
        assert server.B.rt.shared_vless == {}
    finally:
        server.B.set_(server.SHARED_VLESS_KEY, True)
        server.B.rt.shared_vless.clear()
        _main_back(server, keep)
        _rsv2_reset(server)


# ── ⚙ "Скорость проверок" (speed presets, 19.11.2026) ──
def _speed_paths():
    root = Path(__file__).resolve().parents[2]
    for p in (str(root), str(root / "mods" / "chains")):
        if p not in sys.path:
            sys.path.append(p)


def test_chains_speed_presets_table():
    """chain_speed: "max" = the original constants but the observatory 5s (19.11.2026); the summary is derived from
    the table."""
    _speed_paths()
    from vless2socks import chain_speed as sp
    import chains_failover
    assert sp.ORDER == ("max", "fast", "eco", "min") and sp.DEFAULT == "max"
    m = sp.PRESETS["max"]
    assert (m["probe_every_s"], m["reserve_every_s"], m["observatory"], m["front_observatory"], m["watcher_s"]) ==         (10.0, 10.0, "5s", "10s", 20.0)
    assert sp.summary(m)["observatory_exclusion_s"] == 5 + 5
    assert sp.FAIL_SPAN_S == chains_failover.FAIL_SPAN_S
    mn = sp.PRESETS["min"]
    assert (mn["probe_every_s"], mn["reserve_every_s"], mn["observatory"], mn["front_observatory"],
            mn["watcher_s"]) == (60.0, 600.0, "30s", "30s", 60.0)
    rows = sp.presets_json()
    det = [r["summary"]["detect_silent_s"] for r in rows]
    assert det == sorted(det) and det[0] == 10 + 20 + 6 + 2
    assert rows[0]["summary"]["cpu_text"] == "5–22 %" and rows[0]["summary"]["instant"]
    assert sp.normalize("nope") == "max" and sp.normalize("eco") == "eco"
    cfg = {"observatory": {"probeInterval": "5s"}, "burstObservatory": {"pingConfig": {"interval": "10s"}}}
    assert not sp.config_stale(cfg, sp.PRESETS["max"]) and sp.config_stale(cfg, sp.PRESETS["eco"])
    old = {"observatory": {"probeInterval": "2s"}}           # started before 19.11.2026 (max was 2s): stale now
    assert sp.config_stale(old, sp.PRESETS["max"])
    assert not sp.config_stale({"inbounds": []}, sp.PRESETS["min"])


def test_chains_speed_live_readers(tmp_path):
    """The mod reads the preset live: Units cadences, the watcher step, the observatory of a new config."""
    _speed_paths()
    from vless2socks import chain_speed as sp, chain_runtime, chain_front
    import chains_units
    import chains_watcher
    box = {"v": "eco"}
    sp.set_reader(lambda: box["v"])
    try:
        assert sp.current_id() == "eco"
        assert chain_runtime._par_probe_interval() == "10s" and chain_front._front_probe_interval() == "20s"
        assert chains_watcher.step_interval() == 30.0
        u = chains_units.Units.__new__(chains_units.Units)
        u._probe_fixed = u._reserve_fixed = None
        assert (u.probe_every_s, u.reserve_every_s) == (30.0, 150.0)
        box["v"] = "min"
        sp.invalidate()
        assert (u.probe_every_s, u.reserve_every_s) == (60.0, 600.0)
        u._probe_fixed = 0.0                       # tests' fixed cadence wins
        assert (u.probe_every_s, u.reserve_every_s) == (0.0, 0.0)
        # a running xray (live pid = this process) with another preset's observatory is stale
        d = tmp_path / "chain-7.unit-1"
        d.mkdir()
        (d / "config.json").write_text(json.dumps({"observatory": {"probeInterval": "5s"}}), encoding="utf-8")
        (d / "pid").write_text(str(os.getpid()), encoding="utf-8")
        (tmp_path / "chain-8").mkdir()               # stopped: no config
        assert sp.stale_chains(tmp_path, sp.PRESETS["min"]) == ["chain-7"]
        assert sp.stale_chains(tmp_path, sp.PRESETS["max"]) == []
    finally:
        sp.set_reader(None)


def test_chains_speed_api(client):
    """GET / PUT / POST apply of /api/settings/chains_speed (sandbox: in-memory "running" preset)."""
    c, server = client
    orig = server.speed_preset()
    try:
        c.put("/api/settings/chains_speed", json={"preset": "max"})
        c.post("/api/settings/chains_speed/apply")
        g = c.get("/api/settings/chains_speed").json()
        assert g["preset"] == "max" and g["default"] == "max" and g["pending_restart"] is False
        assert [p["id"] for p in g["presets"]] == ["max", "fast", "eco", "min"]
        p0 = g["presets"][0]
        assert {"label", "probe_every_s", "reserve_every_s", "observatory", "front_observatory", "watcher_s",
                "cpu_pct", "summary"} <= set(p0)
        assert {"detect_silent_s", "reserve_stale_s", "observatory_exclusion_s", "front_exclusion_s",
                "cpu_text", "instant"} <= set(p0["summary"])
        assert c.put("/api/settings/chains_speed", json={"preset": "turbo"}).status_code == 422
        assert c.put("/api/settings/chains_speed", json={}).status_code == 422
        # a running mock chain: pending after a change, cleared by apply
        v = _vless(c)
        cid = None
        if v:
            cid = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": v[0]}]}).json()["id"]
            c.post(f"/api/chains/{cid}/start")
        r = c.put("/api/settings/chains_speed", json={"preset": "eco"}).json()
        assert r["preset"] == "eco" and server.B.get(server.SPEED_KEY) == "eco"
        if cid:
            assert r["pending_restart"] is True and cid in r["stale"]
        a = c.post("/api/settings/chains_speed/apply").json()
        assert a["pending_restart"] is False and a["stale"] == []
        if cid:
            assert cid in a["restarted"]
            c.delete(f"/api/chains/{cid}")
    finally:
        server.B.set_(server.SPEED_KEY, orig)
        server._SPEED_RUNNING.clear()


# ── "Through Главный TUN" & "Параллельный Главный узел" automation (25.11.2026) ──
def test_through_main_automation_from_systun_off(client):
    """PATCH {through_main: true} when system_tun is off: auto-enables system_tun, clears parallel_main & tun_bypass,
    sets auto=true, starts main + target chain, returns via_main non-null and automation.actions;
    PATCH {through_main: false}: sets tun_bypass=true, via_main becomes null; 422 on non-bool, 409 on contradictions."""
    c, server = client
    v = _vless(c)
    if len(v) < 3:
        pytest.skip("not enough vless nodes in the copied instances")
    orig_st = server.systun_settings()
    cid = None
    try:
        assert c.put("/api/settings/system_tun", json={"enabled": False}).status_code == 200
        # pick a proxy not held by main node hop 1 so via_main is active
        main_c = server.systun_chain(server.load_data())
        main_ref = str(((main_c or {}).get("hops") or [{}])[0].get("ref") or "")
        entry = next((s for s in v if s != main_ref), v[0])
        cid = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": entry}]}).json()["id"]
        assert c.patch(f"/api/chains/{cid}", json={"tun_bypass": True, "enabled": False}).status_code == 200
        before = next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)
        assert before["through_main"] is False and before["via_main"] is None and before["through_main_blockers"] == []
        # validation: 422 non-bool, 409 contradictions
        assert c.patch(f"/api/chains/{cid}", json={"through_main": "yes"}).status_code == 422
        assert c.patch(f"/api/chains/{cid}", json={"through_main": None}).status_code == 422
        assert c.patch(f"/api/chains/{cid}", json={"through_main": True, "parallel_main": True}).status_code == 409
        assert c.patch(f"/api/chains/{cid}", json={"through_main": True, "tun_bypass": True}).status_code == 409
        # enable through_main from system_tun OFF + tun_bypass ON + auto OFF
        r = c.patch(f"/api/chains/{cid}", json={"through_main": True})
        assert r.status_code == 200, r.text
        ch = r.json()
        assert c.get("/api/settings/system_tun").json()["enabled"] is True
        assert ch["through_main"] is True and ch["tun_bypass"] is False and ch["parallel_main"] is False
        assert ch["enabled"] is True and ch["state"] == "up"
        assert ch["via_main"] is not None and ch["via_main"]["state"] == "up"
        assert ch["through_main_blockers"] == []
        auto = ch["automation"]
        assert isinstance(auto["actions"], list) and isinstance(auto["warnings"], list)
        assert "включён Главный узел (System TUN)" in auto["actions"]
        assert "снят прямой режим (мимо TUN)" in auto["actions"]
        assert "включён автозапуск цепочки" in auto["actions"]
        # turn off through_main -> direct mode (tun_bypass=True), via_main None
        r2 = c.patch(f"/api/chains/{cid}", json={"through_main": False})
        assert r2.status_code == 200, r2.text
        ch2 = r2.json()
        assert ch2["through_main"] is False and ch2["tun_bypass"] is True and ch2["via_main"] is None
        assert ch2["through_main_blockers"] == []
    finally:
        if cid:
            c.delete(f"/api/chains/{cid}")
        c.put("/api/settings/system_tun", json={"enabled": orig_st["enabled"]})


def test_parallel_main_automation_and_mutual_exclusivity(client):
    """PATCH {parallel_main: true} on an ordinary 1-hop chain when system_tun is off: auto-enables system_tun,
    sets parallel_main=true, tun_bypass=true, through_main=false, starts chain & main node, returns parallel_paths
    and automation.actions; mutually exclusive with through_main."""
    c, server = client
    v = _vless(c)
    if len(v) < 2:
        pytest.skip("not enough vless nodes in the copied instances")
    orig_st = server.systun_settings()
    cid = None
    try:
        assert c.put("/api/settings/system_tun", json={"enabled": False}).status_code == 200
        main_c = server.systun_chain(server.load_data())
        main_ref = str(((main_c or {}).get("hops") or [{}])[0].get("ref") or "")
        entry = next((s for s in v if s != main_ref), v[0])
        cid = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": entry}]}).json()["id"]
        # parallel_main ON from systun OFF on an ordinary 1-hop chain
        r = c.patch(f"/api/chains/{cid}", json={"parallel_main": True})
        assert r.status_code == 200, r.text
        ch = r.json()
        assert c.get("/api/settings/system_tun").json()["enabled"] is True
        assert ch["parallel_main"] is True and ch["tun_bypass"] is True and ch["through_main"] is False
        assert ch["via_main"] is None and ch["state"] == "up" and ch["enabled"] is True
        pp = ch["parallel_paths"]
        assert pp is not None and pp["main"]["alive"] is True and pp["bridge"]["alive"] is True
        assert "включён Главный узел (System TUN)" in ch["automation"]["actions"]
        # switch to through_main ON -> automatically turns off parallel_main
        r2 = c.patch(f"/api/chains/{cid}", json={"through_main": True})
        assert r2.status_code == 200, r2.text
        ch2 = r2.json()
        assert ch2["through_main"] is True and ch2["parallel_main"] is False and ch2["tun_bypass"] is False
        assert ch2["via_main"] is not None and ch2["parallel_paths"] is None
        assert "выключен параллельный режим" in ch2["automation"]["actions"]
        # switch back to parallel_main ON -> turns off through_main
        r3 = c.patch(f"/api/chains/{cid}", json={"parallel_main": True})
        assert r3.status_code == 200, r3.text
        ch3 = r3.json()
        assert ch3["parallel_main"] is True and ch3["through_main"] is False and ch3["tun_bypass"] is True
        assert ch3["via_main"] is None and ch3["parallel_paths"] is not None
    finally:
        if cid:
            c.delete(f"/api/chains/{cid}")
        c.put("/api/settings/system_tun", json={"enabled": orig_st["enabled"]})


def test_through_main_main_node_and_reserve_cycle_refused(par_client):
    """Main node refuses through_main true/false (409); reserve chain in a cycle with main node refuses
    through_main: true and parallel_main: true (409) without toggling system_tun on."""
    c, server, _made = par_client
    _rsv2_reset(server)
    mid, keep = _main_clean(server)
    orig_st = server.systun_settings()
    try:
        assert c.patch(f"/api/chains/{mid}", json={"through_main": True}).status_code == 409
        assert c.patch(f"/api/chains/{mid}", json={"through_main": False}).status_code == 409
        r1 = _rsv_state(c)["reserve_chain"]
        assert c.post(f"/api/chains/{mid}/hops/0/parallel", json={"sid": "@reserve"}).status_code == 200
        assert c.put("/api/settings/system_tun", json={"enabled": False}).status_code == 200
        bad = c.patch(f"/api/chains/{r1}", json={"through_main": True})
        assert bad.status_code == 409, bad.text
        assert c.get("/api/settings/system_tun").json()["enabled"] is False
        bad2 = c.patch(f"/api/chains/{r1}", json={"parallel_main": True})
        assert bad2.status_code == 409, bad2.text
        assert c.get("/api/settings/system_tun").json()["enabled"] is False
    finally:
        c.put("/api/settings/system_tun", json={"enabled": orig_st["enabled"]})
        _main_back(server, keep)
        _rsv2_reset(server)


def test_through_main_blockers_and_main_parallel_filtering(client, monkeypatch):
    """through_main_blockers reports tun_stopped / node_tun_bypass / awg_bound / main_conflict when through_main is
    active; parallel_json & par_carrier strip internal '@main' so it is never duplicated as a reserve card;
    live parallel_paths_json synthesizes ordinary chain paths from hop 0 par '@main' or main chain state."""
    _, server = client
    monkeypatch.setattr(server, "systun_settings", lambda: {"enabled": True, "port": 1888, "tun_name": "v2s-system"})
    monkeypatch.setattr(server, "_bypass_nodes", lambda: [])
    data, nodes = _via_world()
    c_ok = server.cm.find(data, "c-ok")
    c_flag = server.cm.find(data, "c-flag")
    c_awg = server.cm.find(data, "c-awg")
    c_bypass = server.cm.find(data, "c-bypass")
    # tun_stopped blocker
    monkeypatch.setattr(server, "systun_tun_state", lambda: "stopped")
    codes = {b["code"] for b in server.through_main_blockers_json(c_ok, data, nodes, {})}
    assert "tun_stopped" in codes
    # running TUN: no blockers for c-ok, node_tun_bypass for c-flag, empty for c-bypass (through_main is False)
    monkeypatch.setattr(server, "systun_tun_state", lambda: "running")
    assert server.through_main_blockers_json(c_ok, data, nodes, {}) == []
    assert any(b["code"] == "node_tun_bypass" for b in server.through_main_blockers_json(c_flag, data, nodes, {}))
    assert server.through_main_blockers_json(c_bypass, data, nodes, {}) == []
    # awg_bound blocker
    get = server.B.get
    monkeypatch.setattr(server.B, "get", lambda k, d=None: "auto-physical" if k == "awg_bind_interface" else get(k, d))
    assert any(b["code"] == "awg_bound" and not b["fixable"]
               for b in server.through_main_blockers_json(c_awg, data, nodes, {}))
    # parallel_json & par_carrier filter out "@main"
    h0 = {"kind": "proxy", "ref": "T1", "parallel": ["@main", "T2"]}
    p_both_ok = {"par": [{"sid": "T1", "ok": True, "ms": 30, "main": True, "active": True},
                         {"sid": "@main", "ok": True, "ms": 40, "main": False, "active": True},
                         {"sid": "T2", "ok": True, "ms": 55, "main": False, "active": False}]}
    rows = server.parallel_json(h0, nodes, {}, p_both_ok, None)
    assert [r["sid"] for r in rows] == ["T2"] and rows[0]["in_use"] is False
    assert server.par_carrier(p_both_ok) == 0
    # when own proxy is dead and @main carries traffic, reserve T2 must NOT be in_use
    p_main_only = {"par": [{"sid": "T1", "ok": False, "ms": None, "main": True, "active": False},
                           {"sid": "@main", "ok": True, "ms": 42, "main": False, "active": True},
                           {"sid": "T2", "ok": True, "ms": 55, "main": False, "active": False}]}
    rows_m = server.parallel_json(h0, nodes, {}, p_main_only, None)
    assert rows_m[0]["in_use"] is False and server.par_carrier(p_main_only) == 0
    # when BOTH own proxy and @main are dead, reserve T2 (index 1 after filtering @main) IS in_use
    p_rsv = {"par": [{"sid": "T1", "ok": False, "ms": None, "main": True, "active": False},
                     {"sid": "@main", "ok": False, "ms": None, "main": False, "active": False},
                     {"sid": "T2", "ok": True, "ms": 55, "main": False, "active": True}]}
    rows_r = server.parallel_json(h0, nodes, {}, p_rsv, None)
    assert rows_r[0]["in_use"] is True and server.par_carrier(p_rsv) == 1
    # live parallel_paths_json synthesis for an ordinary 1-hop chain from hop 0 par "@main"
    plain_par = {"id": "c-ord", "parallel_main": True, "hops": [{"kind": "proxy", "ref": "T1"}]}
    rt_live = {"state": "up", "mock": False, "parallel_paths": None,
               "hops": [{"index": 0, "status": "ok", "ping_ms": 30, "par": p_both_ok["par"]}]}
    pp = server.parallel_paths_json(plain_par, rt_live, data)
    assert pp == {"main": {"alive": True, "ms": 40}, "bridge": {"alive": True, "ms": 30, "unit_id": None}}


def test_through_main_live_automation_graceful(client, monkeypatch):
    """Live mode PATCH {through_main: true}: calls host IPC settings.system_tun_retry and mod start/restart;
    host/mod failures never return 500 and are reported in automation.warnings."""
    c, server = client
    v = _vless(c)
    if len(v) < 2:
        pytest.skip("not enough vless nodes in the copied instances")
    orig_st = server.systun_settings()
    cid = None
    try:
        assert c.put("/api/settings/system_tun", json={"enabled": True}).status_code == 200
        main_c = server.systun_chain(server.load_data())
        main_ref = str(((main_c or {}).get("hops") or [{}])[0].get("ref") or "")
        entry = next((s for s in v if s != main_ref), v[0])
        cid = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": entry}]}).json()["id"]
        assert c.patch(f"/api/chains/{cid}", json={"tun_bypass": True}).status_code == 200

        calls = []

        class _FakeHost:
            def __init__(self, fail=False):
                self.fail = fail

            def call(self, op, args):
                calls.append(("host", op, args))
                if self.fail:
                    from main_ui import ctx as mctx
                    raise mctx.HostError("down", "host_down")
                return {"ok": True, "cleared_bypass": list(args.get("clear_node_bypass") or [])}

        class _FakeMod:
            def __init__(self, fail=False):
                self.fail = fail

            def refresh(self):
                calls.append(("mod", "refresh"))
                return True

            def start(self, x):
                calls.append(("mod", "start", x))
                if self.fail:
                    raise server.ModError("down")
                return ""

            def restart(self, xs):
                calls.append(("mod", "restart", xs))
                if self.fail:
                    raise server.ModError("down")
                return {"ok": True, "queued": xs}

        from main_ui import ctx as mctx
        monkeypatch.setattr(server, "live", lambda: True)
        monkeypatch.setattr(server, "systun_tun_state", lambda: "stopped")
        monkeypatch.setattr(server, "_instances_flags", lambda: ({entry}, set()))
        monkeypatch.setattr(server, "after_write", lambda: None)
        monkeypatch.setattr(server.cm, "save_merged",
                            lambda base, mine, prefer="theirs", get=None, set_=None: server.cm.save(mine, server.B.set_))
        monkeypatch.setattr(mctx, "host", lambda: _FakeHost(fail=False))
        monkeypatch.setattr(server.B, "mod", _FakeMod(fail=False))

        r = c.patch(f"/api/chains/{cid}", json={"through_main": True})
        assert r.status_code == 200, r.text
        auto = r.json()["automation"]
        host_calls = [x for x in calls if x[0] == "host"]
        assert len(host_calls) == 1 and host_calls[0][1] == "settings.system_tun_retry"
        assert host_calls[0][2]["clear_node_bypass"] == [entry]
        assert host_calls[0][2]["urgent_sids"] == [entry]
        assert any("перезапущен адаптер TUN" in a for a in auto["actions"])
        assert any("мимо TUN" in a for a in auto["actions"])
        assert any(x[0] == "mod" and x[1] in ("start", "restart") and (x[2] == cid or x[2] == [cid]) for x in calls)

        # host + mod unreachable -> still 200, never 500, warnings populated
        monkeypatch.setattr(mctx, "host", lambda: _FakeHost(fail=True))
        monkeypatch.setattr(server.B, "mod", _FakeMod(fail=True))
        r2 = c.patch(f"/api/chains/{cid}", json={"through_main": True})
        assert r2.status_code == 200, r2.text
        w = r2.json()["automation"]["warnings"]
        assert any("vless2socks" in s for s in w) and any("Цепочек" in s for s in w)
    finally:
        monkeypatch.undo()
        if cid:
            c.delete(f"/api/chains/{cid}")
        c.put("/api/settings/system_tun", json={"enabled": orig_st["enabled"]})


def test_tun_allow_tethering_adapters_setting(par_client, monkeypatch):
    """⚙ System TUN tethering adapters: GET/PUT /api/settings/tun_allow_tethering_adapters
    (default False, 422 on non-bool), state.tun_allow_tethering_adapters, live retry IPC
    (never 500 on host error), and /api/sandbox/reset returning False."""
    c, server, _ = par_client
    orig = server.B.get(server.TUN_TETHERING_KEY, False)
    try:
        # ensure clean default False
        server.B.set_(server.TUN_TETHERING_KEY, False)
        assert c.get("/api/settings/tun_allow_tethering_adapters").json() == {"enabled": False}
        assert c.get("/api/state").json()["tun_allow_tethering_adapters"] is False

        # strict bool validation -> 422
        for bad in ({"enabled": "yes"}, {"enabled": 1}, {"enabled": None}, {}):
            assert c.put("/api/settings/tun_allow_tethering_adapters", json=bad).status_code == 422, bad

        # toggle True / False reflected in settings and /api/state
        assert c.put("/api/settings/tun_allow_tethering_adapters", json={"enabled": True}).json() == {"enabled": True}
        assert server.B.get(server.TUN_TETHERING_KEY) is True
        assert c.get("/api/settings/tun_allow_tethering_adapters").json() == {"enabled": True}
        assert c.get("/api/state").json()["tun_allow_tethering_adapters"] is True

        assert c.put("/api/settings/tun_allow_tethering_adapters", json={"enabled": False}).json() == {"enabled": False}
        assert server.B.get(server.TUN_TETHERING_KEY) is False
        assert c.get("/api/state").json()["tun_allow_tethering_adapters"] is False

        # live mode: enabling while system_tun enabled & TUN stopped triggers settings.system_tun_retry
        calls = []

        class _FakeHost:
            def __init__(self, fail=False):
                self.fail = fail

            def call(self, op, args=None):
                calls.append((op, args))
                if self.fail:
                    raise RuntimeError("host down")
                return {"ok": True}

        from main_ui import ctx as mctx
        monkeypatch.setattr(server, "live", lambda: True)
        monkeypatch.setattr(server, "after_write", lambda: None)
        monkeypatch.setattr(server, "systun_settings", lambda: {"enabled": True, "port": 1888, "tun_name": "v2s-system"})
        monkeypatch.setattr(server, "systun_tun_state", lambda: "stopped")
        monkeypatch.setattr(mctx, "host", lambda: _FakeHost(fail=False))

        r_live = c.put("/api/settings/tun_allow_tethering_adapters", json={"enabled": True})
        assert r_live.status_code == 200 and r_live.json() == {"enabled": True}
        assert calls == [("settings.system_tun_retry", {"force_tick": True})]

        # host error -> still 200, never 500
        monkeypatch.setattr(mctx, "host", lambda: _FakeHost(fail=True))
        r_err = c.put("/api/settings/tun_allow_tethering_adapters", json={"enabled": True})
        assert r_err.status_code == 200 and r_err.json() == {"enabled": True}
        monkeypatch.undo()

        # /api/sandbox/reset returns tun_allow_tethering_adapters to False
        assert c.put("/api/settings/tun_allow_tethering_adapters", json={"enabled": True}).json() == {"enabled": True}
        assert c.post("/api/sandbox/reset").status_code == 200
        assert c.get("/api/settings/tun_allow_tethering_adapters").json() == {"enabled": False}
        assert c.get("/api/state").json()["tun_allow_tethering_adapters"] is False
    finally:
        monkeypatch.undo()
        server.B.set_(server.TUN_TETHERING_KEY, orig)


def test_chain_telegram_proxy_flag_and_overview_group(par_client):
    """PATCH /api/chains/{cid} {telegram_proxy} + read-only chain card in Overview sys:telegram."""
    c, _server, made = par_client
    r = c.post("/api/chains", json={"name": "TG Chain Test", "hops": [{"kind": "proxy", "ref": "PV-1"}]})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    made.append(cid)
    assert r.json()["telegram_proxy"] is False

    try:
        # 422 on non-bool values
        for bad in ("yes", 1, 0, None, []):
            rb = c.patch(f"/api/chains/{cid}", json={"telegram_proxy": bad})
            assert rb.status_code == 422, (bad, rb.status_code, rb.text)

        # Open sys:telegram tab and capture baseline counts + rev
        assert c.post("/api/main/overview/tabs", json={"open": ["sys:telegram"]}).status_code == 200
        st0 = c.get("/api/main/overview/state").json()
        assert st0["view"]["mode"] == "group:sys:telegram"
        hdr0 = next(row for row in st0["rows"] if row.get("kind") == "header" and row.get("key") == "sys:telegram")
        base_count = hdr0["count"]
        base_members = list(hdr0["members"])
        base_visible = list(st0["visible"])
        base_rev = st0["rev"]
        tp0 = next(x for x in c.get("/api/main/overview/tab_picker").json()["system"] if x["id"] == "sys:telegram")
        base_tp_count = tp0["count"]

        # Enable telegram_proxy on chain -> 200 & flag True
        r_on = c.patch(f"/api/chains/{cid}", json={"telegram_proxy": True})
        assert r_on.status_code == 200, r_on.text
        assert r_on.json()["telegram_proxy"] is True

        # Overview sys:telegram now shows the read-only chain card, updates count/tab_picker/rev,
        # and keeps visible + header.members strictly plain node sids
        st1 = c.get("/api/main/overview/state").json()
        assert st1["rev"] != base_rev
        chain_rows = [row for row in st1["rows"] if row.get("kind") == "card" and row.get("is_chain") is True]
        card = next((row for row in chain_rows if row.get("chain_id") == cid), None)
        assert card is not None, st1["rows"]
        assert card["sid"] == f"chain:{cid}"
        assert card["section"] == "sec:sys:telegram"
        assert card["name"] == "TG Chain Test"
        assert f"chain:{cid}" not in st1["visible"]
        assert st1["visible"] == base_visible
        hdr1 = next(row for row in st1["rows"] if row.get("kind") == "header" and row.get("key") == "sys:telegram")
        assert f"chain:{cid}" not in hdr1["members"]
        assert hdr1["members"] == base_members
        assert hdr1["count"] == base_count + 1
        tp1 = next(x for x in c.get("/api/main/overview/tab_picker").json()["system"] if x["id"] == "sys:telegram")
        assert tp1["count"] == base_tp_count + 1

        # Guard: passing chain:* sid to node ops never crashes (422 bad_args, never 500)
        r_guard = c.post("/api/main/overview/nodes/set", json={"sids": [f"chain:{cid}"], "set": {"killswitch": False}})
        assert r_guard.status_code == 422, r_guard.text
        r_menu_guard = c.get(f"/api/main/overview/nodes/chain:{cid}/menu")
        assert r_menu_guard.status_code == 422, r_menu_guard.text

        # Clone does not inherit telegram_proxy
        r_clone = c.post(f"/api/chains/{cid}/clone")
        assert r_clone.status_code == 200, r_clone.text
        clone_id = r_clone.json()["id"]
        made.append(clone_id)
        assert r_clone.json()["telegram_proxy"] is False

        # Disable telegram_proxy -> disappears from Overview sys:telegram
        r_off = c.patch(f"/api/chains/{cid}", json={"telegram_proxy": False})
        assert r_off.status_code == 200, r_off.text
        assert r_off.json()["telegram_proxy"] is False

        st2 = c.get("/api/main/overview/state").json()
        assert not any(row.get("chain_id") == cid for row in st2["rows"])
        hdr2 = next(row for row in st2["rows"] if row.get("kind") == "header" and row.get("key") == "sys:telegram")
        assert hdr2["count"] == base_count
        tp2 = next(x for x in c.get("/api/main/overview/tab_picker").json()["system"] if x["id"] == "sys:telegram")
        assert tp2["count"] == base_tp_count
    finally:
        c.delete("/api/main/overview/tabs/sys:telegram")


def test_onbridge_bridgeless_api(par_client, monkeypatch):
    """Bridgeless On-Bridge API: DELETE hops/0 (with Main TUN, with @reserve, refusal without carrier),
    DELETE hops/1 still 409 SERVICE_LOCKED, PUT carrier/proxy switch, PATCH through_main on @reserve,
    POST bridge/restore, MockRuntime carrier status/ping."""
    c, server, _made = par_client
    orig_st = server.systun_settings()
    orig_pn = server.parallel_nodes()
    nodes = [dict(n, bridge=(n["sid"] in ("PV-1", "PV-2", "PV-3"))) for n in _PAR_NODES]
    monkeypatch.setattr(server, "load_nodes", lambda: [dict(n) for n in nodes])

    svc_id = None
    rsv_id = None
    try:
        # Ensure Main Node (System TUN) and Reserve Node 1 exist and are up
        assert c.put("/api/settings/parallel_nodes", json={"enabled": True}).status_code == 200
        st0 = c.get("/api/state").json()
        rsv_id = st0["reserve_chain"]
        assert rsv_id
        # Give reserve chain a hop so it can be up
        r_rc = next(ch for ch in st0["chains"] if ch["id"] == rsv_id)
        if not r_rc["hops"]:
            assert c.post(f"/api/chains/{rsv_id}/hops", json={"index": 0, "kind": "proxy", "ref": "PV-6"}).status_code == 200
        d_rsv = server.load_data()
        rc_obj = server.cm.find(d_rsv, rsv_id)
        if not rc_obj.get("port"):
            server.cm.allocate_port(d_rsv, rsv_id, nodes, is_free=lambda _p: True)
            server.cm.save(d_rsv, server.B.set_)
        rc_obj = server.cm.find(server.load_data(), rsv_id)
        rsv_port = int(rc_obj["port"])
        server.B.rt.set_up(rsv_id, rc_obj)

        # Ensure System TUN is enabled and its main chain is up
        assert c.put("/api/settings/system_tun", json={"enabled": True}).status_code == 200
        d_st = server.load_data()
        mc = server.systun_chain(d_st)
        if mc is None:
            mc = server.cm.new_chain(d_st, hops=[server.cm.hop("proxy", "PV-7")], name="Главный узел", nodes=nodes)
            mc["service"] = server.SYSTUN_SERVICE
            mc["port"] = server.systun_settings()["port"]
            server.cm.save(d_st, server.B.set_)
        mc = server.systun_chain(server.load_data())
        server.B.rt.set_up(mc["id"], mc)
        systun_port = server.systun_settings()["port"]

        # Create a service On-Bridge chain (bridge PV-1 -> exit PA-1) with a sub-chain and @reserve parallel
        d = server.load_data()
        svc = server.cm.new_chain(
            d,
            hops=[
                {"kind": "proxy", "ref": "PV-1", "auto": True, "pool_source": server.cm.POOL_BRIDGE,
                 "pool": ["PV-1", "PV-2", "PV-3"], "pref": "PV-1", "parallel": ["@reserve"]},
                {"kind": "proxy", "ref": "PA-1"},
            ],
            name="OnBridge Test",
            nodes=nodes,
        )
        svc["service"] = server.cm.SERVICE_ONBRIDGE
        svc["node"] = "PA-1"
        svc["node_hop"] = 1
        svc["exit_node"] = True
        svc["parallel_main"] = False
        svc["subs"] = [{"id": "unit-2", "hop": {"kind": "proxy", "ref": "PV-2", "auto": True,
                                                "pool_source": server.cm.POOL_BRIDGE, "pool": ["PV-2", "PV-3"]}}]
        svc_id = svc["id"]
        server.cm.save(d, server.B.set_)
        server.B.rt.set_up(svc_id, server.cm.find(server.load_data(), svc_id))

        # 1. DELETE /api/chains/{svc}/hops/1 (exit node) -> 409 SERVICE_LOCKED
        r_exit = c.delete(f"/api/chains/{svc_id}/hops/1")
        assert r_exit.status_code == 409
        assert server.cm.SERVICE_LOCKED in r_exit.json()["detail"]

        # 2. DELETE /api/chains/{svc}/hops/0 with through_main ON -> bridgeless @main, keeps @reserve, clears subs
        r_del = c.delete(f"/api/chains/{svc_id}/hops/0")
        assert r_del.status_code == 200, r_del.text
        ch = r_del.json()
        assert ch["bridgeless"] is True
        assert ch["via_main"] is None
        assert ch["parallel_paths"] is None
        assert ch["units"] == []
        assert ch["bridge"]["bridgeless"] is True and ch["bridge"]["carrier"] == "@main"
        h0 = ch["hops"][0]
        assert h0["ref"] == "@main" and h0["carrier"] == "@main"
        assert h0["type"] == "tun" and h0["port"] == systun_port
        assert h0["label"] == "Главный узел (TUN)"
        assert [p["sid"] for p in h0["parallel"]] == ["@reserve"]
        assert h0["status"] == "ok" and isinstance(h0["ping_ms"], int) and h0["ping_ms"] > 0

        # MockRuntime: when Main Node is down, carrier hop 0 shows status "dead"
        server.B.rt.set_down(mc["id"])
        ch_down = next(x for x in c.get("/api/state").json()["chains"] if x["id"] == svc_id)
        assert ch_down["hops"][0]["status"] == "dead" and ch_down["hops"][0]["ping_ms"] is None
        server.B.rt.set_up(mc["id"], mc)

        # 3. PUT hops/0 with @reserve switches carrier to @reserve
        r_sw = c.put(f"/api/chains/{svc_id}/hops/0", json={"kind": "proxy", "ref": "@reserve"})
        assert r_sw.status_code == 200, r_sw.text
        ch_sw = r_sw.json()
        assert ch_sw["bridgeless"] is True
        assert ch_sw["hops"][0]["ref"] == "@reserve" and ch_sw["hops"][0]["carrier"] == "@reserve"
        assert ch_sw["hops"][0]["type"] == "chain" and ch_sw["hops"][0]["port"] == rsv_port
        assert ch_sw["hops"][0]["status"] == "ok" and isinstance(ch_sw["hops"][0]["ping_ms"], int)

        # 4. PATCH {through_main: true} on bridgeless @reserve switches carrier to @main & keeps @reserve in parallel
        r_tm = c.patch(f"/api/chains/{svc_id}", json={"through_main": True})
        assert r_tm.status_code == 200, r_tm.text
        ch_tm = r_tm.json()
        assert ch_tm["bridgeless"] is True
        assert ch_tm["hops"][0]["ref"] == "@main"
        assert ch_tm["via_main"] is None
        assert "@reserve" in [p["sid"] for p in ch_tm["hops"][0]["parallel"]]
        assert "automation" in ch_tm

        # 5. POST /api/chains/{svc}/bridge/restore -> restores bridgeless: False and normal bridge proxy
        r_res = c.post(f"/api/chains/{svc_id}/bridge/restore", json={})
        assert r_res.status_code == 200, r_res.text
        ch_res = r_res.json()
        assert ch_res["bridgeless"] is False
        assert ch_res["hops"][0]["ref"] == "PV-1"
        assert ch_res["hops"][0]["carrier"] is None
        assert not ch_res["bridge"].get("bridgeless")

        # 6. DELETE hops/0 with tun_bypass: True (and parallel_main: False) and @reserve on hop 0 -> promotes @reserve
        assert c.patch(f"/api/chains/{svc_id}", json={"tun_bypass": True, "parallel_main": False}).status_code == 200
        r_rsv = c.delete(f"/api/chains/{svc_id}/hops/0")
        assert r_rsv.status_code == 200, r_rsv.text
        ch_rsv = r_rsv.json()
        assert ch_rsv["bridgeless"] is True
        assert ch_rsv["hops"][0]["ref"] == "@reserve" and ch_rsv["hops"][0]["carrier"] == "@reserve"
        assert ch_rsv["hops"][0]["port"] == rsv_port

        # PUT hops/0 with a proxy ref on a bridgeless chain restores the bridge to that proxy
        r_put_b = c.put(f"/api/chains/{svc_id}/hops/0", json={"kind": "proxy", "ref": "PV-2"})
        assert r_put_b.status_code == 200, r_put_b.text
        assert r_put_b.json()["bridgeless"] is False and r_put_b.json()["hops"][0]["ref"] == "PV-2"

        # 7. DELETE hops/0 with tun_bypass: True (and parallel_main: False) and NO reserves -> 409 conflict
        assert c.delete(f"/api/chains/{svc_id}/hops/0/parallel/@reserve").status_code in (200, 404)
        assert c.patch(f"/api/chains/{svc_id}", json={"tun_bypass": True, "parallel_main": False}).status_code == 200
        r_refuse = c.delete(f"/api/chains/{svc_id}/hops/0")
        assert r_refuse.status_code == 409, r_refuse.text
    finally:
        monkeypatch.undo()
        if svc_id:
            d_end = server.load_data()
            d_end["chains"] = [x for x in d_end["chains"] if x["id"] != svc_id]
            server.cm.save(d_end, server.B.set_)
        c.put("/api/settings/system_tun", json={"enabled": orig_st["enabled"]})
        c.put("/api/settings/parallel_nodes", json={"enabled": orig_pn})


def test_parallel_sets_add_and_remove_api(par_client):
    """POST /hops/{i}/parallel with {sets} binds favorites sets to parallel reserve slot (incl. unit-scoped),
    returns sets & set_names in ParallelNode, and DELETE /parallel/{sid} cleans up parallel_sets."""
    c, server, made = par_client
    s_ok = c.post("/api/sets", json={"name": "ParFav", "types": ["vless"], "proxies": ["PV-3", "PV-4"]}).json()
    s_bad = c.post("/api/sets", json={"name": "ParUsed", "types": ["vless"], "proxies": ["PV-1"]}).json()
    ch = c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": "PV-1"}, {"kind": "proxy", "ref": "PV-2"}]}).json()
    cid = ch["id"]
    made.append(cid)
    try:
        # 422 validation
        assert c.post(f"/api/chains/{cid}/hops/0/parallel", json={}).status_code == 422
        assert c.post(f"/api/chains/{cid}/hops/0/parallel", json={"sets": "not-a-list"}).status_code == 422
        assert c.post(f"/api/chains/{cid}/hops/0/parallel", json={"sets": [123]}).status_code == 422
        # 409 nonexistent set / no fitting proxy
        assert c.post(f"/api/chains/{cid}/hops/0/parallel", json={"sets": ["set-nope"]}).status_code == 409
        assert c.post(f"/api/chains/{cid}/hops/0/parallel", json={"sets": [s_bad["id"]]}).status_code == 409

        # Add parallel reserve from favorites set on hop 0
        r = c.post(f"/api/chains/{cid}/hops/0/parallel", json={"sets": [s_ok["id"]]})
        assert r.status_code == 200, r.text
        par0 = r.json()["hops"][0]["parallel"]
        assert len(par0) == 1
        picked = par0[0]["sid"]
        assert picked in ("PV-3", "PV-4")
        assert par0[0]["sets"] == [s_ok["id"]]
        assert par0[0]["set_names"] == ["ParFav"]

        # Persists across /api/state reload
        st = next(x for x in c.get("/api/state").json()["chains"] if x["id"] == cid)
        assert st["hops"][0]["parallel"][0]["sid"] == picked
        assert st["hops"][0]["parallel"][0]["sets"] == [s_ok["id"]]
        assert st["hops"][0]["parallel"][0]["set_names"] == ["ParFav"]

        # Unit-scoped POST /hops/0/parallel?unit=unit-2 with {sets}
        _with_sub(server, cid, "PV-5")
        ru = c.post(f"/api/chains/{cid}/hops/0/parallel?unit=unit-2", json={"sets": [s_ok["id"]]})
        assert ru.status_code == 200, ru.text
        up0 = ru.json()["hops"][0]["parallel"]
        assert any(p["sets"] == [s_ok["id"]] and p["set_names"] == ["ParFav"] for p in up0)

        # DELETE cleans up both parallel and parallel_sets
        rd = c.delete(f"/api/chains/{cid}/hops/0/parallel/{picked}")
        assert rd.status_code == 200, rd.text
        assert rd.json()["hops"][0]["parallel"] == []
        stored_h0 = server.cm.find(server.load_data(), cid)["hops"][0]
        assert not (stored_h0.get("parallel_sets") or {}).get(picked)
    finally:
        c.delete(f"/api/sets/{s_ok['id']}")
        c.delete(f"/api/sets/{s_bad['id']}")


def test_service_onbridge_midhop_api(par_client, monkeypatch):
    """Intermediate hops on service On-Bridge chains (bridgeless & bridged):
    candidates(mode=insert), POST /hops at index=1 -> 3 hops with node_hop=2, PUT/PATCH/sets/next/menu on hop 1,
    DELETE /hops/1 restores 2 hops; exit hop and index=0/len still return 409 SERVICE_LOCKED."""
    c, server, _made = par_client
    orig_st = server.systun_settings()
    orig_pn = server.parallel_nodes()
    nodes = [dict(n, bridge=(n["sid"] in ("PV-1", "PV-2", "PV-3"))) for n in _PAR_NODES]
    monkeypatch.setattr(server, "load_nodes", lambda: [dict(n) for n in nodes])

    svc_id = None
    mid_set_id = None
    try:
        assert c.put("/api/settings/system_tun", json={"enabled": True}).status_code == 200
        d_st = server.load_data()
        mc = server.systun_chain(d_st)
        if mc is None:
            mc = server.cm.new_chain(d_st, hops=[server.cm.hop("proxy", "PV-7")], name="Главный узел", nodes=nodes)
            mc["service"] = server.SYSTUN_SERVICE
            mc["port"] = server.systun_settings()["port"]
            server.cm.save(d_st, server.B.set_)
        mc = server.systun_chain(server.load_data())
        server.B.rt.set_up(mc["id"], mc)

        mid_set = c.post("/api/sets", json={"name": "MidSet", "types": ["vless"], "proxies": ["PV-4", "PV-5"]}).json()
        mid_set_id = mid_set["id"]

        # Create a bridgeless On-Bridge chain (@main -> PA-1)
        d = server.load_data()
        svc = server.cm.new_chain(
            d,
            hops=[
                {"kind": "proxy", "ref": "@main"},
                {"kind": "proxy", "ref": "PA-1"},
            ],
            name="OnBridge MidHop Test",
            nodes=nodes,
        )
        svc["service"] = server.cm.SERVICE_ONBRIDGE
        svc["node"] = "PA-1"
        svc["node_hop"] = 1
        svc["exit_node"] = True
        svc["parallel_main"] = False
        svc_id = svc["id"]
        server.cm.save(d, server.B.set_)
        server.B.rt.set_up(svc_id, server.cm.find(server.load_data(), svc_id))

        # Candidates for insert at index=1 allow VLESS proxies (not SERVICE_LOCKED), exclude exit node PA-1
        cands1 = c.get(f"/api/chains/{svc_id}/candidates?index=1&mode=insert").json()
        by_id = {x["id"]: x["problem"] for x in cands1}
        assert by_id["PV-4"] is None and by_id["PV-5"] is None
        assert by_id["PA-1"] is not None

        # Candidates for insert at index=0 or index=2 are SERVICE_LOCKED
        cands0 = c.get(f"/api/chains/{svc_id}/candidates?index=0&mode=insert").json()
        cands2 = c.get(f"/api/chains/{svc_id}/candidates?index=2&mode=insert").json()
        assert all(x["problem"] == server.cm.SERVICE_LOCKED for x in cands0)
        assert all(x["problem"] == server.cm.SERVICE_LOCKED for x in cands2)

        # POST /hops at index=0 or index=2 -> 409 SERVICE_LOCKED
        assert c.post(f"/api/chains/{svc_id}/hops", json={"index": 0, "kind": "proxy", "ref": "PV-4"}).status_code == 409
        assert c.post(f"/api/chains/{svc_id}/hops", json={"index": 2, "kind": "proxy", "ref": "PV-4"}).status_code == 409

        # POST /hops at index=1 -> 3 hops (@main -> PV-4 -> PA-1), node_hop shifts to 2
        r_ins = c.post(f"/api/chains/{svc_id}/hops", json={"index": 1, "kind": "proxy", "ref": "PV-4"})
        assert r_ins.status_code == 200, r_ins.text
        ch = r_ins.json()
        assert ch["bridgeless"] is True
        assert [h["ref"] for h in ch["hops"]] == ["@main", "PV-4", "PA-1"]
        assert ch["hops"][0]["node_hop"] is False
        assert ch["hops"][1]["node_hop"] is False
        assert ch["hops"][2]["node_hop"] is True
        # MockRuntime cleanly handles all 3 hops
        assert ch["hops"][0]["status"] == "ok"
        assert ch["hops"][1]["status"] == "ok" and isinstance(ch["hops"][1]["ping_ms"], int)
        assert ch["hops"][2]["status"] == "ok" and isinstance(ch["hops"][2]["ping_ms"], int)

        # POST /hops at index=0 or index=3 (after exit) -> still 409 SERVICE_LOCKED
        assert c.post(f"/api/chains/{svc_id}/hops", json={"index": 0, "kind": "proxy", "ref": "PV-6"}).status_code == 409
        assert c.post(f"/api/chains/{svc_id}/hops", json={"index": 3, "kind": "proxy", "ref": "PV-6"}).status_code == 409

        # PUT / PATCH / sets / next / menu on intermediate hop 1 all work
        assert c.put(f"/api/chains/{svc_id}/hops/1", json={"kind": "proxy", "ref": "PV-5"}).json()["hops"][1]["ref"] == "PV-5"
        assert c.patch(f"/api/chains/{svc_id}/hops/1", json={"lock": True}).json()["hops"][1]["lock"] is True
        assert c.patch(f"/api/chains/{svc_id}/hops/1", json={"lock": False}).json()["hops"][1]["lock"] is False
        assert c.patch(f"/api/chains/{svc_id}/hops/1", json={"fast": True}).json()["hops"][1]["fast"] is True
        r_sets = c.post(f"/api/chains/{svc_id}/hops/1/sets", json={"set_ids": [mid_set_id]})
        assert r_sets.status_code == 200, r_sets.text
        assert r_sets.json()["hops"][1]["sets"] == [mid_set_id]
        r_next = c.post(f"/api/chains/{svc_id}/hops/1/next")
        assert r_next.status_code == 200, r_next.text
        assert r_next.json()["picked"] == "PV-4" and r_next.json()["hops"][1]["ref"] == "PV-4"
        menu1 = c.get(f"/api/chains/{svc_id}/hops/1/menu").json()
        assert menu1["remove"] is None and menu1["lock"] is None

        # Exit hop (index=2) stays SERVICE_LOCKED on DELETE / PUT / sets
        r_del_exit = c.delete(f"/api/chains/{svc_id}/hops/2")
        assert r_del_exit.status_code == 409 and server.cm.SERVICE_LOCKED in r_del_exit.json()["detail"]
        assert c.put(f"/api/chains/{svc_id}/hops/2", json={"kind": "proxy", "ref": "PV-6"}).status_code == 409
        assert c.post(f"/api/chains/{svc_id}/hops/2/sets", json={"set_ids": [mid_set_id]}).status_code == 409

        # DELETE intermediate hop 1 -> back to 2 hops (@main -> PA-1), node_hop shifts back to 1
        r_del1 = c.delete(f"/api/chains/{svc_id}/hops/1")
        assert r_del1.status_code == 200, r_del1.text
        ch2 = r_del1.json()
        assert [h["ref"] for h in ch2["hops"]] == ["@main", "PA-1"]
        assert ch2["hops"][1]["node_hop"] is True
    finally:
        monkeypatch.undo()
        if mid_set_id:
            c.delete(f"/api/sets/{mid_set_id}")
        if svc_id:
            d_end = server.load_data()
            d_end["chains"] = [x for x in d_end["chains"] if x["id"] != svc_id]
            server.cm.save(d_end, server.B.set_)
        c.put("/api/settings/system_tun", json={"enabled": orig_st["enabled"]})
        c.put("/api/settings/parallel_nodes", json={"enabled": orig_pn})


def test_dual_main_node_api(par_client, monkeypatch):
    """Dual Main Node API: enable Main 2, port2 validation/update, independent tun_slot & chains_slot switching,
    via_main & @main carrier following chains_slot, PATCH enabled / 409 on DELETE Main 2, hide + reset slots on disable."""
    c, server, _made = par_client
    orig_st = server.systun_settings()
    orig_pn = server.parallel_nodes()
    nodes = [dict(n, bridge=(n["sid"] in ("PV-1", "PV-2", "PV-3"))) for n in _PAR_NODES]
    monkeypatch.setattr(server, "load_nodes", lambda: [dict(n) for n in nodes])

    ord_id = None
    svc_id = None
    c2_id = None
    try:
        # Ensure Main 1 exists, direct_set contains test VLESS nodes, System TUN is enabled, and Main 2 starts disabled
        d_init = server.load_data()
        if callable(getattr(server.cm, "direct_set_add", None)):
            server.cm.direct_set_add(d_init, "PV-7", nodes)
            server.cm.direct_set_add(d_init, "PV-6", nodes)
            server.cm.save(d_init, server.B.set_)
        assert c.put("/api/settings/system_tun", json={"enabled": True, "main2_enabled": False}).status_code == 200
        d_st = server.load_data()
        mc1 = server.systun_chain(d_st, slot=1)
        if mc1 is None:
            mc1 = server.cm.new_chain(d_st, hops=[server.cm.hop("proxy", "PV-7")], name="Главный узел", nodes=nodes)
            mc1["service"] = server.SYSTUN_SERVICE
            mc1["port"] = server.systun_settings()["port"]
            server.cm.save(d_st, server.B.set_)
        mc1 = server.systun_chain(server.load_data(), slot=1)
        server.B.rt.set_up(mc1["id"], mc1)
        p1 = server.systun_settings()["port"]

        # 1. Default dual main settings & validation (422 / 409)
        st0 = c.get("/api/settings/system_tun").json()
        assert st0["main2_enabled"] is False
        assert st0["tun_slot"] == 1 and st0["chains_slot"] == 1
        assert st0["tun_chain"] == mc1["id"] and st0["chains_chain"] == mc1["id"]

        assert c.put("/api/settings/system_tun", json={"main2_enabled": "yes"}).status_code == 422
        assert c.put("/api/settings/system_tun", json={"tun_slot": 3}).status_code == 422
        assert c.put("/api/settings/system_tun", json={"tun_slot": True}).status_code == 422
        assert c.put("/api/settings/system_tun", json={"chains_slot": 0}).status_code == 422
        assert c.put("/api/settings/system_tun", json={"port2": "bad"}).status_code == 422

        r_dis_tun = c.put("/api/settings/system_tun", json={"tun_slot": 2})
        assert r_dis_tun.status_code == 409
        assert "Сначала включите Главный узел 2" in r_dis_tun.json()["detail"]
        r_dis_ch = c.put("/api/settings/system_tun", json={"chains_slot": 2})
        assert r_dis_ch.status_code == 409
        assert "Сначала включите Главный узел 2" in r_dis_ch.json()["detail"]

        # 2. Enable Main 2 -> created, up in MockRuntime, listed right after Main 1, included in direct whitelist
        r_on = c.put("/api/settings/system_tun", json={"main2_enabled": True})
        assert r_on.status_code == 200, r_on.text
        st_on = r_on.json()
        assert st_on["main2_enabled"] is True
        c2_id = st_on["chain2"]
        assert c2_id and c2_id != mc1["id"]
        assert st_on["current2"] and st_on["current2"]["sid"]
        assert st_on["state2"] == "up"
        assert st_on["tun_slot"] == 1 and st_on["chains_slot"] == 1
        assert any(d["kind"] == "main" and d["id"] == mc1["id"] and d["socket"] == p1 for d in st_on["direct"])
        assert any(d["kind"] == "main" and d["id"] == c2_id and d["socket"] == st_on["port2"] for d in st_on["direct"])

        state_on = c.get("/api/state").json()
        cids_on = [ch["id"] for ch in state_on["chains"]]
        assert cids_on[0] == mc1["id"] and cids_on[1] == c2_id
        ch1 = state_on["chains"][0]
        ch2 = state_on["chains"][1]
        assert ch1["system_tun"] is True and ch1["main_slot"] == 1 and ch1["enabled"] is True
        assert ch2["system_tun"] is True and ch2["main_slot"] == 2 and ch2["enabled"] is True
        assert ch2["local_socks"] == st_on["port2"]

        # 3. port2 validation: refuse port2 == port (409), allow valid port2 change & sync chain port
        assert c.put("/api/settings/system_tun", json={"port2": p1}).status_code == 409
        new_p2 = 1895 if p1 != 1895 else 1896
        r_p2 = c.put("/api/settings/system_tun", json={"port2": new_p2})
        assert r_p2.status_code == 200, r_p2.text
        assert r_p2.json()["port2"] == new_p2
        assert any(d["kind"] == "main" and d["id"] == c2_id and d["socket"] == new_p2 for d in r_p2.json()["direct"])
        ch2_p2 = next(ch for ch in c.get("/api/state").json()["chains"] if ch["id"] == c2_id)
        assert ch2_p2["local_socks"] == new_p2

        # Create an ordinary chain (hop 0 = PV-5, not main1/main2 hop) + a bridgeless On-Bridge chain riding @main
        m1_ref = (mc1.get("hops") or [{}])[0].get("ref")
        m2_ref = (server.systun_chain(server.load_data(), slot=2).get("hops") or [{}])[0].get("ref")
        free_ref = next(s for s in ("PV-5", "PV-4", "PV-3", "PV-2", "PV-1") if s not in (m1_ref, m2_ref))
        r_ord = c.post("/api/chains", json={"name": "DualMainOrd", "hops": [{"kind": "proxy", "ref": free_ref},
                                                                            {"kind": "proxy", "ref": "PV-6"}]})
        assert r_ord.status_code == 200, r_ord.text
        ord_id = r_ord.json()["id"]
        assert c.patch(f"/api/chains/{ord_id}", json={"through_main": True}).status_code == 200

        d_svc = server.load_data()
        svc = server.cm.new_chain(
            d_svc,
            hops=[{"kind": "proxy", "ref": "@main"}, {"kind": "proxy", "ref": "PA-1"}],
            name="DualMainBridgeless",
            nodes=nodes,
        )
        svc["service"] = server.cm.SERVICE_ONBRIDGE
        svc["node"] = "PA-1"
        svc["node_hop"] = 1
        svc["exit_node"] = True
        svc["parallel_main"] = False
        svc_id = svc["id"]
        server.cm.save(d_svc, server.B.set_)
        server.B.rt.set_up(svc_id, server.cm.find(server.load_data(), svc_id))

        # Before switching chains_slot: via_main and @main carrier point to Main 1 (p1)
        st_s1 = c.get("/api/state").json()
        ord_s1 = next(ch for ch in st_s1["chains"] if ch["id"] == ord_id)
        svc_s1 = next(ch for ch in st_s1["chains"] if ch["id"] == svc_id)
        assert ord_s1["via_main"] and ord_s1["via_main"]["chain"] == mc1["id"] and ord_s1["via_main"]["port"] == p1
        assert svc_s1["hops"][0]["port"] == p1 and svc_s1["hops"][0]["status"] == "ok"

        # 4. Switch tun_slot=2 & chains_slot=2 -> via_main & @main carrier follow Main 2 (new_p2)
        r_sw = c.put("/api/settings/system_tun", json={"tun_slot": 2, "chains_slot": 2})
        assert r_sw.status_code == 200, r_sw.text
        sw = r_sw.json()
        assert sw["tun_slot"] == 2 and sw["chains_slot"] == 2
        assert sw["tun_chain"] == c2_id and sw["chains_chain"] == c2_id
        assert server.tun_main_port() == new_p2 and server.chains_main_port() == new_p2
        assert server.B.rt.main_cid == c2_id

        st_s2 = c.get("/api/state").json()
        ord_s2 = next(ch for ch in st_s2["chains"] if ch["id"] == ord_id)
        svc_s2 = next(ch for ch in st_s2["chains"] if ch["id"] == svc_id)
        assert ord_s2["via_main"] and ord_s2["via_main"]["chain"] == c2_id and ord_s2["via_main"]["port"] == new_p2
        assert svc_s2["hops"][0]["port"] == new_p2 and svc_s2["hops"][0]["status"] == "ok"
        assert svc_s2["hops"][0]["running"] is True and isinstance(svc_s2["hops"][0]["ping_ms"], int)

        # When Main 2 goes down while Main 1 is still up, @main carrier reflects Main 2 (dead)
        server.B.rt.set_down(c2_id)
        svc_m2_down = next(ch for ch in c.get("/api/state").json()["chains"] if ch["id"] == svc_id)
        assert svc_m2_down["hops"][0]["status"] == "dead" and svc_m2_down["hops"][0]["running"] is False
        server.B.rt.set_up(c2_id, server.systun_chain(server.load_data(), slot=2))

        # 5. Independent role switch: chains_slot back to 1 while tun_slot stays 2
        r_ind = c.put("/api/settings/system_tun", json={"chains_slot": 1})
        assert r_ind.status_code == 200, r_ind.text
        ind = r_ind.json()
        assert ind["tun_slot"] == 2 and ind["chains_slot"] == 1
        assert ind["tun_chain"] == c2_id and ind["chains_chain"] == mc1["id"]
        assert server.tun_main_port() == new_p2 and server.chains_main_port() == p1
        ord_ind = next(ch for ch in c.get("/api/state").json()["chains"] if ch["id"] == ord_id)
        assert ord_ind["via_main"] and ord_ind["via_main"]["chain"] == mc1["id"] and ord_ind["via_main"]["port"] == p1

        # 6. DELETE Main 2 -> 409; PATCH tun_bypass/parallel_main on Main 2 -> 409
        assert c.delete(f"/api/chains/{c2_id}").status_code == 409
        assert c.patch(f"/api/chains/{c2_id}", json={"tun_bypass": False}).status_code == 409
        assert c.patch(f"/api/chains/{c2_id}", json={"parallel_main": True}).status_code == 409

        # 7. PATCH Main 2 {enabled: false} -> disables main2_enabled, resets tun_slot/chains_slot to 1, hides Main 2
        assert c.put("/api/settings/system_tun", json={"chains_slot": 2}).status_code == 200
        r_p_off = c.patch(f"/api/chains/{c2_id}", json={"enabled": False})
        assert r_p_off.status_code == 200, r_p_off.text
        assert r_p_off.json()["enabled"] is False and r_p_off.json()["main_slot"] == 2

        st_off = c.get("/api/settings/system_tun").json()
        assert st_off["main2_enabled"] is False
        assert st_off["tun_slot"] == 1 and st_off["chains_slot"] == 1
        assert st_off["tun_chain"] == mc1["id"] and st_off["chains_chain"] == mc1["id"]
        assert not any(d["id"] == c2_id for d in st_off["direct"])

        state_off = c.get("/api/state").json()
        assert not any(ch["id"] == c2_id for ch in state_off["chains"])

        # Re-enabling reuses the same chain2 id
        r_re = c.put("/api/settings/system_tun", json={"main2_enabled": True})
        assert r_re.status_code == 200 and r_re.json()["chain2"] == c2_id
    finally:
        monkeypatch.undo()
        c.put("/api/settings/system_tun", json={"main2_enabled": False, "port2": orig_st.get("port2", 1889)})
        if ord_id or svc_id or c2_id:
            d_end = server.load_data()
            drop = {x for x in (ord_id, svc_id, c2_id) if x}
            d_end["chains"] = [x for x in d_end["chains"] if x["id"] not in drop]
            server.cm.save(d_end, server.B.set_)
        c.put("/api/settings/system_tun", json={"enabled": orig_st["enabled"], "port": orig_st["port"]})
        c.put("/api/settings/parallel_nodes", json={"enabled": orig_pn})


def test_hop_any_favorites_sets_api(client):
    """Any favorites set (including different protocol or mixed protocols) can be bound to hop 0 (Main Node 2 /
    ordinary chains) and any compatible sets to hops 2..N; GET /hops/{i}/menu sets_for returns all allowed sets."""
    c, server = client
    orig_st = c.get("/api/settings/system_tun").json()
    made_sets: list[str] = []
    made_chains: list[str] = []
    try:
        ctx0 = server.Ctx()
        nodes = ctx0.nodes
        apps = ctx0.apps
        vless_sids = [n["sid"] for n in nodes if n.get("proto") == "vless" and n.get("port")]
        awg_sids = [n["sid"] for n in nodes if n.get("proto") == "amneziawg" and n.get("port")]
        wg_sids = [n["sid"] for n in nodes if n.get("proto") == "wireguard" and n.get("port")]
        if not vless_sids or not (awg_sids or wg_sids):
            pytest.skip("sandbox needs vless and wireguard/amneziawg nodes")

        s_v = c.post("/api/sets", json={"name": "AnySet-V", "type": "vless", "proxies": vless_sids[:2]}).json()
        made_sets.append(s_v["id"])
        alt_proto = "amneziawg" if awg_sids else "wireguard"
        alt_sids = awg_sids if awg_sids else wg_sids
        s_alt = c.post("/api/sets", json={"name": "AnySet-Alt", "type": alt_proto, "proxies": alt_sids[:2]}).json()
        made_sets.append(s_alt["id"])

        # Ordinary 2-hop chain starting with VLESS on both hops
        ch = c.post("/api/chains", json={
            "name": "AnySetsTest",
            "hops": [{"kind": "proxy", "ref": vless_sids[0]}, {"kind": "proxy", "ref": vless_sids[1]}],
        }).json()
        cid = ch["id"]
        made_chains.append(cid)

        # Hop 0 menu must allow BOTH VLESS and AmneziaWG/WireGuard sets (and built-ins)
        m0 = c.get(f"/api/chains/{cid}/hops/0/menu").json()
        assert s_v["id"] in m0["sets_for"]
        assert s_alt["id"] in m0["sets_for"]
        assert f"all:{alt_proto}" in m0["sets_for"]
        assert "all:openvpn" in m0["sets_for"]

        # Hop 1 menu must also allow VLESS + WireGuard + AmneziaWG (not locked to current VLESS type),
        # while excluding OpenVPN on a non-socket hop 2
        m1 = c.get(f"/api/chains/{cid}/hops/1/menu").json()
        assert s_v["id"] in m1["sets_for"]
        assert s_alt["id"] in m1["sets_for"]
        assert "all:openvpn" not in m1["sets_for"]

        # Bind ONLY the alt-protocol set onto hop 0 (currently VLESS) -> switches ref & type cleanly
        r_alt = c.post(f"/api/chains/{cid}/hops/0/sets", json={"set_ids": [s_alt["id"]]})
        assert r_alt.status_code == 200, r_alt.text
        h0 = r_alt.json()["hops"][0]
        assert h0["sets"] == [s_alt["id"]]
        assert h0["ref"] == alt_sids[0]
        assert h0["type"] == alt_proto

        # Bind MIXED sets (VLESS + alt_proto) onto hop 0 -> succeeds, pool has both, next_set_node walks both
        r_mix = c.post(f"/api/chains/{cid}/hops/0/sets", json={"set_ids": [s_alt["id"], s_v["id"]]})
        assert r_mix.status_code == 200, r_mix.text
        h0m = r_mix.json()["hops"][0]
        assert h0m["sets"] == [s_alt["id"], s_v["id"]]
        d_now = server.load_data()
        raw_ch = server.cm.find(d_now, cid)
        assert "type" not in raw_ch["hops"][0]
        assert alt_sids[0] in raw_ch["hops"][0]["pool"] and vless_sids[0] in raw_ch["hops"][0]["pool"]
        assert not server.cm.sync_sets(d_now, nodes)

        # Next node walks into the VLESS set even though current ref is alt_proto
        raw_ch["hops"][0]["ref"] = alt_sids[0]
        nxt = server.cm.next_set_node(d_now, raw_ch, 0, nodes, apps)
        assert nxt in set(alt_sids[:2] + vless_sids[:2]) - {alt_sids[0]}

        # On Main Node 2: menu allows alt_proto set, binding it works and persists across ensure_system_tun_chain
        r_m2 = c.put("/api/settings/system_tun", json={"enabled": True, "main2_enabled": True})
        assert r_m2.status_code == 200, r_m2.text
        c2_id = r_m2.json()["chain2"]
        assert c2_id
        m2_menu = c.get(f"/api/chains/{c2_id}/hops/0/menu").json()
        assert s_alt["id"] in m2_menu["sets_for"] and s_v["id"] in m2_menu["sets_for"]
        r_bind_m2 = c.post(f"/api/chains/{c2_id}/hops/0/sets", json={"set_ids": [s_alt["id"]]})
        assert r_bind_m2.status_code == 200, r_bind_m2.text
        assert r_bind_m2.json()["hops"][0]["sets"] == [s_alt["id"]]
        assert r_bind_m2.json()["hops"][0]["ref"] == alt_sids[0]
        # ensure_system_tun_chain must keep user's chosen AmneziaWG/WG set on Main Node 2
        d_m2 = server.load_data()
        c2_after, _ = server.cm.ensure_system_tun_chain(d_m2, nodes, enabled=True, slot=2)
        assert c2_after["hops"][0]["sets"] == [s_alt["id"]]
    finally:
        c.put("/api/settings/system_tun", json={
            "enabled": orig_st["enabled"], "port": orig_st["port"],
            "main2_enabled": orig_st.get("main2_enabled", False),
        })
        for cid in made_chains:
            c.delete(f"/api/chains/{cid}")
        for sid in made_sets:
            c.delete(f"/api/sets/{sid}")


def test_reserve_member_json_reflects_up_state_immediately(client):
    """Regression (25.11.2026): when Reserve Node 2 (`@reserve2`) is itself `state == "up"`, its parallel card in
    other chains must report `status == "ok"` (using its own ping_ms if `par` probe is stale/missing) rather than
    stale `"dead"` ("не отвечает"), and `"dead"` when the reserve chain itself is not `up`."""
    _c, server = client
    rsv_up = {"cid": "chain-35", "name": "Резервный узел 2", "port": 1906, "state": "up",
              "running": True, "ping_ms": 219, "exit_country": "RU", "exit_flag": "🇷🇺", "enabled": True, "slot": 2}
    # Stale par probe (ok=False) while reserve chain 2 is UP -> must show ok + fallback ping_ms 219
    stale = server.reserve_member_json({"sid": "@reserve2", "ok": False, "ms": None}, rsv_up, True, 0, 1, False, slot=2)
    assert stale["status"] == "ok" and stale["ping_ms"] == 219 and stale["state"] == "up"
    # Fresh par probe (ok=True, ms=185) -> uses par probe ms
    fresh = server.reserve_member_json({"sid": "@reserve2", "ok": True, "ms": 185}, rsv_up, True, 0, 1, False, slot=2)
    assert fresh["status"] == "ok" and fresh["ping_ms"] == 185
    # Empty par probe while UP -> still ok + fallback ping_ms 219
    empty = server.reserve_member_json({}, rsv_up, True, 0, 1, False, slot=2)
    assert empty["status"] == "ok" and empty["ping_ms"] == 219
    # Reserve chain 2 down/error -> dead, no ping
    rsv_err = dict(rsv_up, state="error", ping_ms=None)
    dead = server.reserve_member_json({"sid": "@reserve2", "ok": True, "ms": 185}, rsv_err, True, 0, 1, False, slot=2)
    assert dead["status"] == "dead" and dead["ping_ms"] is None


def test_service_onbridge_chain_apps_attach_detach(client):
    """Service On-Bridge chains allow attaching and detaching apps via /api/chains/{cid}/apps."""
    c, _server = client
    st = c.get("/api/state").json()
    svc = next(x["id"] for x in st["chains"] if x.get("service"))
    r_add = c.post(f"/api/chains/{svc}/apps", json={"exe": "WorkApp.exe"})
    assert r_add.status_code == 200, r_add.text
    rows = c.get(f"/api/chains/{svc}/apps").json()
    match = [r for r in rows if r["exe"].lower() == "workapp.exe"]
    assert len(match) == 1
    sys_name = match[0]["sys"]
    assert any(a["sys"] == sys_name for a in r_add.json()["apps"])
    r_del = c.delete(f"/api/chains/{svc}/apps/{sys_name}")
    assert r_del.status_code == 200, r_del.text
    rows_after = c.get(f"/api/chains/{svc}/apps").json()
    assert not any(r["sys"] == sys_name for r in rows_after)


# the model (part A) and the watcher (part C) tests of RESERVE2_DONOR_CONTRACT.md ride in this run
try:
    from test_reserve2_donor_model import *  # noqa
except Exception:
    pass
try:
    from test_donor_watcher import *  # noqa
except Exception:
    pass

# the model and watcher tests of SHARED_VLESS_MAIN_RESERVE_CONTRACT.md ride in this run
from test_shared_vless_model import *  # noqa: F401, F403
from test_shared_vless_watcher import *  # noqa: F401, F403

# Through Главный TUN + Parallel Main Node on hop 1 (25.11.2026)
from test_through_main_model import *  # noqa: F401, F403
from test_parallel_hop1_runtime import *  # noqa: F401, F403

# Bridgeless On-Bridge chains (25.11.2026)
from test_onbridge_bridgeless import *  # noqa: F401, F403

# Parallel favorites sets + intermediate hops on service On-Bridge chains (25.11.2026)
try:
    from test_parallel_sets_and_midhop import *  # noqa: F401, F403
except ImportError:
    pass
