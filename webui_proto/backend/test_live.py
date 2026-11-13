"""Live mode of the web UI backend against FAKES only: a temp settings file (get / set injected, the real
settings_manager is replaced by a guard that refuses writes), a fake chains mod control port, a fake host API.
Never touches the live settings.json, never starts / stops / checks real chains."""

import copy
import json
import socket
import sys
import threading
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import server  # noqa: E402
import chains_failover  # noqa: E402
import runtime as rtm  # noqa: E402
from mod_client import ModClient  # noqa: E402

cm = server.cm


# ── fakes ──
def _nodes():
    out = []
    for i in range(1, 7):
        out.append({"sid": f"P-{i}", "name": f"🇫🇮 FIN {i}", "proto": "vless", "port": 1100 + i, "running": False,
                    "flag": "🇫🇮", "country": "Finland", "listen": f"127.0.0.1:{1100 + i}", "bridge": i >= 5,
                    "bridge_node": i >= 5})
    out.append({"sid": "S-1", "name": "DE SOCKS", "proto": "socks5", "port": 1201, "running": True, "flag": "🇩🇪",
                "country": "Germany", "listen": "127.0.0.1:1201"})
    for i, kh in ((7, "k1"), (8, "k1"), (9, "k2")):
        out.append({"sid": f"P-{i}", "name": f"WG {i}", "proto": "amneziawg", "port": 1100 + i, "running": i == 8,
                    "flag": "🇩🇪", "country": "Germany", "key_hash": kh, "listen": f"127.0.0.1:{1100 + i}"})
    return out


class FakeHost:
    def __init__(self):
        self.nodes = _nodes()
        self.calls = []

    def node_list(self):
        return copy.deepcopy(self.nodes)

    def node_stop(self, port):
        self.calls.append(("stop", port))
        return {"ok": True}

    def node_delete(self, sids):
        self.calls.append(("delete", list(sids)))
        return {"ok": True, "deleted": list(sids), "refused": []}


class FakeMod:
    """A control port like ChainsConsole.control_reply: one line in, one line out."""

    def __init__(self):
        self.lines = []
        self.views = {}
        self.state = {}
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.alive = True
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                buf = b""
                while b"\n" not in buf:
                    c = conn.recv(4096)
                    if not c:
                        break
                    buf += c
                line = buf.decode().strip()
                self.lines.append(line)
                conn.sendall((self.reply(line) + "\n").encode())

    def reply(self, line):
        verb, _, rest = line.partition(" ")
        if verb == "PING":
            return "OK"
        if verb == "VERSION":
            return "12345"
        if verb == "REFRESH":
            return "OK"
        if verb == "FOCUS":
            return "OK"
        if verb in ("START", "STOP"):
            if rest == "nope":
                return "ERR no such chain"
            v = self.views.setdefault(rest, {"id": rest, "hops": []})
            v["running"] = verb == "START"
            self.state.setdefault(rest, {})["running"] = verb == "START"
            return "OK"
        if verb == "STATE":
            return json.dumps(self.state)
        if verb == "VIEWS":
            return json.dumps({"ok": True, "views": list(self.views.values())})
        if verb == "CHECK":
            time.sleep(0.05)
            return json.dumps({"ok": True})
        return "UNKNOWN"

    def close(self):
        self.sock.close()


@pytest.fixture()
def live(tmp_path, monkeypatch):
    store = tmp_path / "settings.json"
    store.write_text(json.dumps({"chains": cm.empty(), "apps": {"instances": []}}), encoding="utf-8")

    def get(key, default=None):
        return copy.deepcopy(json.loads(store.read_text(encoding="utf-8")).get(key, default))

    def set_(key, value):
        s = json.loads(store.read_text(encoding="utf-8"))
        s[key] = copy.deepcopy(value)
        store.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")

    guard = types.ModuleType("settings_manager")
    guard.get_setting = get

    def refuse(*_a, **_k):
        raise AssertionError("the real settings_manager.set_setting must never be called in tests")
    guard.set_setting = refuse
    sent = []
    monkeypatch.setattr(cm, "_default_send", lambda target, line: sent.append((target, line)))
    mod, host, opened = FakeMod(), FakeHost(), []
    server.configure("live", get=get, set_=set_, mod=ModClient(port=mod.port, read_s=2.0), host=host,
                     opener=lambda p: opened.append(p) or True, poll=False,
                     path_resolve=lambda exe, stored: types.SimpleNamespace(path=f"C:\\Apps\\{exe}", found=True,
                                                                             source="registry"))
    monkeypatch.setitem(sys.modules, "settings_manager", guard)
    from fastapi.testclient import TestClient
    c = TestClient(server.app)
    yield types.SimpleNamespace(c=c, mod=mod, host=host, store=store, get=get, set_=set_, sent=sent, opened=opened)
    server.B.rt.stop_polling()
    mod.close()
    server.configure("sandbox", get=server.sb_get, set_=server.sb_set)


def _wait(cond, t=3.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def _new(L, refs=("P-1", "P-2")):
    r = L.c.post("/api/chains", json={"hops": [{"kind": "proxy", "ref": x} for x in refs]})
    assert r.status_code == 200, r.text
    return r.json()


# ── tests ──
def test_meta_live_and_mod_up(live):
    s = live.c.get("/api/state").json()
    assert s["meta"]["mode"] == "live" and s["meta"]["mod_up"] is True and s["meta"]["sandbox"] is False
    assert s["meta"]["mod_version"] == "12345" and s["meta"]["host_up"] is True
    assert {n["id"] for n in s["nodes"]} >= {"P-1", "P-9"}
    assert all("key_hash" not in n for n in s["nodes"])
    assert live.c.get("/api/mod").json()["up"] is True


def test_write_goes_to_injected_store_merged_and_refreshes(live):
    ch = _new(live)
    stored = json.loads(live.store.read_text(encoding="utf-8"))["chains"]["chains"]
    assert [c["id"] for c in stored] == [ch["id"]]
    assert _wait(lambda: "REFRESH" in live.mod.lines)
    assert _wait(lambda: ("host", "REFRESH") in live.sent and ("apps", "REFRESH") in live.sent)
    assert ("chains", "REFRESH") not in live.sent           # the chains mod got it through our own client


def test_three_way_merge_keeps_concurrent_edit(live):
    a, b = _new(live)["id"], _new(live, ("P-3",))["id"]
    ctx = server.Ctx()                                     # the web request loaded its base
    data = live.get("chains")                              # meanwhile the Tk window renames chain b
    cm.find(data, b)["name"] = "TK-NAME"
    cm.find(data, b)["named"] = True
    live.set_("chains", data)
    cm.rename(ctx.data, a, "WEB-NAME")                     # the web edit of chain a
    ctx.save()
    got = live.get("chains")
    assert cm.find(got, a)["name"] == "WEB-NAME" and cm.find(got, b)["name"] == "TK-NAME"


def test_views_mapping(live):
    cid = _new(live)["id"]
    live.mod.views[cid] = {
        "id": cid, "ok": True, "ping_ms": 812, "ip": "1.2.3.4", "flag": "🇩🇪", "at": "01:00", "error": "",
        "port": 1905, "running": True, "users": ["Inst › App"], "auto": True,
        "hops": [{"ref": "P-1", "ok": True, "note": "через :1101", "error": "", "nested": None,
                  "cands": [{"sid": "P-1", "name": "x", "ok": True, "ms": 99}], "fav": "", "fav_n": 0,
                  "reserve_n": 0, "reserve_ok": 0},
                 {"ref": "P-2", "ok": False, "note": "", "error": "dead", "nested": ["chain-1", "N", "A → B"],
                  "cands": [], "fav": "Набор", "fav_n": 3, "reserve_n": 0, "reserve_ok": 0}]}
    live.mod.state[cid] = {"running": True, "ok": True, "country": "Germany", "retry_in": 0, "via": 1101,
                           "cands": {"0": [{"sid": "P-1", "ok": True, "ms": 99}]}}
    server.B.rt.poll_once()
    ch = next(x for x in live.c.get("/api/state").json()["chains"] if x["id"] == cid)
    assert ch["state"] == "up" and ch["running"] is True and ch["mock"] is False
    assert ch["exit_ip"] == "1.2.3.4" and ch["exit_country"] == "DE" and ch["exit_country_name"] == "Germany"
    assert ch["ping_ms"] == 812 and ch["checked_at"] == "01:00" and ch["via"] == 1101 and ch["retry_in"] == 0
    h0, h1 = ch["hops"]
    assert (h0["status"], h0["ping_ms"], h0["note"]) == ("ok", 99, "через :1101")
    assert (h1["status"], h1["ping_ms"], h1["error"], h1["nested"]) == ("dead", None, "dead", ["chain-1", "N", "A → B"])
    live.mod.views[cid]["hops"][1]["ref"] = "P-5"              # the mod has an older hop there: no verdict
    server.B.rt.poll_once()
    ch = next(x for x in live.c.get("/api/state").json()["chains"] if x["id"] == cid)
    assert ch["hops"][1]["status"] == "unknown"


def test_state_derivation():
    assert rtm.chain_state(True, True, "") == "up"
    assert rtm.chain_state(True, False, "") == "error"
    assert rtm.chain_state(True, None, "") == "starting"
    assert rtm.chain_state(False, None, "") == "down"
    assert rtm.chain_state(False, None, "boom", auto=True) == "error"


def test_start_stop_check_call_the_mod(live):
    cid = _new(live)["id"]
    assert live.c.post(f"/api/chains/{cid}/start").status_code == 200
    assert f"START {cid}" in live.mod.lines
    assert live.c.post(f"/api/chains/{cid}/stop").status_code == 200
    assert f"STOP {cid}" in live.mod.lines
    r = live.c.post(f"/api/chains/{cid}/hops/1/globe", json={"wait": True}).json()
    assert r["ok"] is True and r["chain"]["id"] == cid and f"CHECK {cid} 1" in live.mod.lines
    assert live.c.post(f"/api/chains/{cid}/check").json()["ok"] is True
    assert _wait(lambda: f"CHECK {cid} -1" in live.mod.lines)
    assert live.c.post(f"/api/chains/{cid}/focus").json()["ok"] is True


def test_mod_down_banner_and_editing_still_works(live):
    cid = _new(live)["id"]
    live.mod.close()
    server.B.rt.poll_once()
    s = live.c.get("/api/state").json()
    assert s["meta"]["mod_up"] is False
    ch = next(x for x in s["chains"] if x["id"] == cid)
    assert ch["state"] == "unknown" and ch["exit_ip"] is None and all(h["status"] == "unknown" for h in ch["hops"])
    assert live.c.post(f"/api/chains/{cid}/rename", json={"name": "Z"}).json()["name"] == "Z"
    assert live.c.post(f"/api/chains/{cid}/start").status_code == 503


def test_reserve_preview_and_node_stop(live):
    cid = _new(live, ("P-1", "P-8"))["id"]
    r = live.c.get(f"/api/chains/{cid}/hops/1/reserve_preview").json()
    assert set(r) == {"problem", "nodes_to_stop"}
    if r["problem"] is None:
        assert [x["sid"] for x in r["nodes_to_stop"]] == ["P-8"]
    m = live.c.get(f"/api/chains/{cid}/hops/1/menu").json()
    assert "wg_conflict_items" in m
    assert live.c.post("/api/nodes/stop", json={"port": 1108}).json() == {"ok": True}
    assert ("stop", 1108) in live.host.calls


def test_dedupe_awg(live):
    cid = _new(live, ("P-1", "P-7"))["id"]
    p = live.c.get("/api/dedupe_awg").json()
    assert len(p["plan"]) == 1 and "key" not in p["plan"][0]
    drop = p["plan"][0]["drop"]
    r = live.c.post("/api/dedupe_awg").json()
    assert r["ok"] and r["deleted"] == drop and ("delete", drop) in live.host.calls
    refs = [h["ref"] for h in cm.find(live.get("chains"), cid)["hops"]]
    assert not set(drop) & set(refs)


def test_apps_page_and_open_path(live):
    cid = _new(live)["id"]
    ch = live.c.post(f"/api/chains/{cid}/apps", json={"exe": "Foo.exe"})
    assert ch.status_code == 200, ch.text
    rows = live.c.get(f"/api/chains/{cid}/apps").json()
    assert len(rows) == 1 and rows[0]["path"] == "C:\\Apps\\Foo.exe" and rows[0]["found"] is True
    assert live.c.post("/api/open_path", json={"path": rows[0]["path"]}).json() == {"ok": True}
    assert live.opened == ["C:\\Apps\\Foo.exe"]
    assert live.c.post("/api/open_path", json={"path": "C:\\Windows\\evil.exe"}).status_code == 403
    assert live.c.delete(f"/api/chains/{cid}/apps/{rows[0]['sys']}").status_code == 200
    assert live.c.get(f"/api/chains/{cid}/apps").json() == []


def test_subs_failover_sets_and_sandbox_reset_refused(live):
    cid = _new(live)["id"]
    assert isinstance(live.c.get(f"/api/chains/{cid}/subs").json(), list)
    assert live.c.post("/api/sandbox/reset").status_code == 409
    s = live.c.post("/api/sets", json={"name": "S", "types": ["vless"], "proxies": ["P-1", "P-2"]}).json()
    assert live.c.put("/api/settings/failover", json={"sets": [s["id"]]}).json()["sets"] == [s["id"]]
    assert cm.failover_sets(live.get("chains")) == [s["id"]]
    assert live.c.get("/api/select/system_profile").status_code == 200


def test_sse_snapshot_diff_payload(live):
    cid = _new(live)["id"]
    meta, items, fp = server._snapshot()
    assert meta == {"up": True, "version": "12345"} and cid in items
    assert {"cid", "state", "hops", "exit_ip", "units", "retry_in"} <= set(items[cid])
    live.c.post(f"/api/chains/{cid}/rename", json={"name": "Q"})
    assert server._snapshot()[2] != fp


def _with_units(L, cid):
    data = L.get("chains")
    c = cm.find(data, cid)
    c["unit"] = {"id": "unit-1", "port": 0, "bridge_port": 0}
    c["subs"] = [{"id": "unit-2", "ref": "P-3", "port": 0, "bridge_port": 0, "hop": {"kind": "proxy", "ref": "P-3"}}]
    L.set_("chains", data)


def test_unit_hop_put(live):
    cid = _new(live)["id"]
    _with_units(live, cid)
    units = {u["id"]: u for u in live.c.get(f"/api/chains/{cid}/subs").json()}
    assert set(units) == {"unit-1", "unit-2"} and units["unit-2"]["ref"] == "P-3"
    r = live.c.put(f"/api/chains/{cid}/subs/unit-2/hop", json={"kind": "proxy", "ref": "P-4"})
    assert r.status_code == 200, r.text
    assert {u["id"]: u["ref"] for u in r.json()["units"]}["unit-2"] == "P-4"
    c = cm.find(live.get("chains"), cid)
    assert c["hops"][0]["ref"] == "P-1"                         # the chain's own hop 1 untouched
    assert chains_failover.unit_of(c, "unit-2")["ref"] == "P-4"
    r = live.c.put(f"/api/chains/{cid}/subs/unit-1/hop", json={"kind": "proxy", "ref": "P-6"})   # main unit
    assert r.status_code == 200 and r.json()["hops"][0]["ref"] == "P-6"
    assert live.c.put(f"/api/chains/{cid}/subs/unit-9/hop", json={"kind": "proxy", "ref": "P-4"}).status_code == 404
    assert live.c.put(f"/api/chains/{cid}/subs/unit-2/hop", json={"kind": "proxy", "ref": ""}).status_code == 422
    r = live.c.put(f"/api/chains/{cid}/subs/unit-2/hop", json={"kind": "proxy", "ref": "P-2"})   # the exit itself
    assert r.status_code == 409 and r.json()["detail"]
    assert chains_failover.unit_of(cm.find(live.get("chains"), cid), "unit-2")["ref"] == "P-4"   # nothing changed


def test_bridge_json_service_chain(live):
    data = live.get("chains")
    ch = cm.make_onbridge_chain(data, "S-1", live.host.nodes)
    live.set_("chains", data)
    plain = _new(live)
    assert plain["bridge"] is None
    st = {c["id"]: c for c in live.c.get("/api/state").json()["chains"]}
    b = st[ch["id"]]["bridge"]
    assert b["source"] == "group" and b["sets"] == [] and b["current"]["sid"] in b["pool"]
    assert {x["sid"] for x in b["sources"]} >= {"P-5", "P-6"}
    victim = next(x["sid"] for x in b["sources"] if x["sid"] != b["current"]["sid"])
    r = live.c.post(f"/api/chains/{ch['id']}/bridge/exclude", json={"sid": victim, "on": True})
    assert r.status_code == 200, r.text
    b = r.json()["bridge"]
    assert victim in b["excluded"] and next(x for x in b["sources"] if x["sid"] == victim)["excluded"] is True
    assert victim not in b["pool"]
    r = live.c.put(f"/api/chains/{ch['id']}/hops/0", json={"kind": "proxy", "ref": "P-1"})      # not a bridge
    assert r.status_code == 409 and "источника" in r.json()["detail"]
