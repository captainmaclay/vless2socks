"""Runtime / Watcher / Units tests for Main + Reserve shared VLESS coordination:
- BridgeClaims co-holding for Main + Р1 + Р2 on VLESS vs strict exclusivity for WG/AWG & ordinary chains.
- Working-VLESS preference in Units._repick, Watcher._repick_hop1, and Watcher._fallback_via.
- Donor sharing fallback when only 1 VLESS donor exists (vs distinct donors when 2 exist, never sharing WG).
- Gradual staggered convergence on donor-ready & subchain-switch (e2e hold, single in-flight, confirm + stagger,
  zero-downtime front/units convergence).
- Reserve stability signal after RESERVE_STABLE_SIGNAL_S continuous ok=True (blip resets, wakes dead subchains & donors).
- Setting main_reserve_shared_vless=False disables sharing, preference, convergence, and signals cleanly.

No network, no xray, no live settings.json, no sleeps.
"""

import copy
import itertools
import sys
import types
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _d in (str(_ROOT), str(_ROOT / "mods" / "chains")):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import chains_failover as _cf  # noqa: E402
import chains_model as _cm  # noqa: E402
import chains_shared_vless as _csv  # noqa: E402
import chains_units as _cu  # noqa: E402
import chains_watcher as _cw  # noqa: E402
import settings_manager as _sm  # noqa: E402
from vless2socks import chain_runtime as _crt  # noqa: E402

_HOLD = _cm.DONOR_HOLD_S
_CONV_HOLD = _cm.SHARED_VLESS_CONVERGE_HOLD_S
_STAGGER = _cm.SHARED_VLESS_STAGGER_S
_TIMEOUT = _cm.SHARED_VLESS_SWITCH_TIMEOUT_S
_RSV_STABLE = _cm.RESERVE_STABLE_SIGNAL_S


def _sv_node(sid, port, n, country="DE", running=True, proto="vless", bridge=True):
    return {"sid": sid, "name": sid, "proto": proto, "port": port, "running": running, "bridge": bridge,
            "host": f"198.51.100.{n}", "flag": "", "country": country}


_SV_NODES = [
    _sv_node("V1", 22001, 1),
    _sv_node("V2", 22002, 2),
    _sv_node("V3", 22003, 3),
    _sv_node("V4", 22004, 4),
    _sv_node("V5", 22005, 5),
    _sv_node("D0", 22010, 10),
    _sv_node("D1", 22011, 11),
    _sv_node("E0", 22020, 20),
    _sv_node("E1", 22021, 21),
    _sv_node("WG1", 22030, 30, proto="wireguard"),
    _sv_node("WG2", 22031, 31, proto="wireguard"),
    _sv_node("AWG1", 22032, 32, proto="amneziawg"),
    _sv_node("F0", 22040, 40),
    _sv_node("F1", 22041, 41),
]
_SV_PORT = {n["sid"]: n["port"] for n in _SV_NODES}


def _sv_px(ref, **kw):
    return dict({"kind": "proxy", "ref": ref}, **kw)


def _sv_url(sid):
    n = next(x for x in _SV_NODES if x["sid"] == sid)
    if n["proto"] == "wireguard":
        return f"wireguard://privkey@{n['host']}:51820?publickey=pubkey&address=10.0.0.2/32#{sid}"
    return f"vless://11111111-2222-3333-4444-555555555555@{n['host']}:443?encryption=none&type=tcp#{sid}"


def _sv_data():
    pool = ["V1", "V2", "V3", "V4", "V5", "D0", "E0"]
    return {
        "version": 1,
        "counter": 6,
        "sets": [
            {"id": "set-vless", "name": "VLESS Pool", "type": "vless", "proxies": list(pool)},
            {"id": "set-direct", "name": _cm.DIRECT_SET_NAME, "service": _cm.SERVICE_DIRECT_SET,
             "type": "vless", "proxies": ["V1", "V2", "V3", "V4", "V5"]},
        ],
        "chains": [
            {"id": "chain-1", "name": "Главный узел", "service": "system_tun", "auto": True, "port": 1888,
             "hops": [_sv_px("V1", auto=True, pool=list(pool), sets=["set-vless"])]},
            {"id": "chain-2", "name": "Резервный узел", "reserve_node": True, "tun_bypass": True, "auto": True,
             "port": 1901, "hops": [_sv_px("V2", auto=True, pool=list(pool), sets=["set-vless"])]},
            {"id": "chain-3", "name": "Резервный узел 2", "reserve_node": 2, "tun_bypass": True, "auto": True,
             "port": 1902, "hops": [_sv_px("V3", auto=True, pool=list(pool), sets=["set-vless"])]},
            {"id": "chain-4", "name": "Донор D", "auto": True, "port": 1903,
             "hops": [_sv_px("D0"), _sv_px("D1")]},
            {"id": "chain-5", "name": "Донор E", "auto": True, "port": 1904,
             "hops": [_sv_px("E0"), _sv_px("E1")]},
            {"id": "chain-6", "name": "Обычная", "auto": True, "port": 1905,
             "hops": [_sv_px("F0", auto=True, pool=["F0", "V1", "V2", "V3"]), _sv_px("F1")]},
        ],
    }


class _SvClock:
    def __init__(self, t=1000.0):
        self.t = float(t)

    def __call__(self):
        return self.t

    def tick(self, s):
        self.t += float(s)


class _SvHost:
    def __init__(self, nodes):
        self.nodes = nodes
        self.calls = []

    def node_list(self):
        return [dict(n) for n in self.nodes]

    def node_conf(self, sid):
        if any(n["sid"] == sid for n in self.nodes):
            return {"ok": True, "url": _sv_url(sid)}
        return {"ok": False}

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*a, **kw):
            self.calls.append((name, a))
            return {"ok": True}
        return call


class _SvProc:
    def __init__(self, cid):
        self.cid = cid
        self.up = True
        self.config = None

    def start(self, config):
        self.config = config
        self.up = True

    def running(self):
        return self.up

    def stop(self):
        self.up = False


class _SvRt:
    ChainError = _crt.ChainError

    def __init__(self):
        self._ports = itertools.count(42000)
        self.alive = lambda port: True
        self.ms_of = lambda port: 40
        self.configs = []

    def __getattr__(self, name):
        return getattr(_crt, name)

    def free_port(self):
        return next(self._ports)

    def build_chain_config(self, *a, **kw):
        cfg = _crt.build_chain_config(*a, **kw)
        self.configs.append(cfg)
        return cfg

    def ChainProcess(self, cid, _dir):  # noqa: N802
        return _SvProc(cid)

    def probe(self, port, _t, hosts=()):
        ok = bool(self.alive(int(port)))
        return ok, (int(self.ms_of(int(port))) if ok else None)

    def exit_ip(self, _port):
        return {}


class _SvWorld:
    def __init__(self, w, clock, rt, host, box, settings, logs, wakes):
        self.w, self.clock, self.rt, self.host, self.box, self.settings, self.logs, self.wakes = (
            w, clock, rt, host, box, settings, logs, wakes
        )

    @property
    def data(self):
        return self.box["data"]

    def chain(self, cid):
        return _cm.find(self.box["data"], cid)

    def edit(self, cid, fn):
        d = copy.deepcopy(self.box["data"])
        fn(_cm.find(d, cid))
        self.box["data"] = d

    def donor_up(self, *cids):
        for cid in cids:
            n = len(self.chain(cid)["hops"])
            self.w.chain_state[cid] = {"running": True, "ok": True, "hops": [True] * n, "ping_ms": 30}

    def log_has(self, text):
        if any(text in m for m in self.logs):
            return True
        print("\n".join(self.logs))
        return False


@pytest.fixture()
def sv_world(monkeypatch, tmp_path):
    settings = {
        _cm.SHARED_VLESS_KEY: True,
        _cm.PARALLEL_NODES_KEY: True,
        _cm.DONOR_KEY: True,
        _cm.GEO_BLOCK_KEY: False,
        _cm.RESERVE2_KEY: {"enabled": True, "default_all": False},
        _cm.RESERVE_POOL_KEY: {"nodes": [], "auto": False, "default_all": False},
    }
    fake = types.ModuleType("settings_manager")
    fake.get_setting = lambda k, d=None: copy.deepcopy(settings.get(k, d))
    fake.set_setting = lambda k, v: settings.__setitem__(k, v)
    fake.SYSTEM_TUN_KEY = getattr(_sm, "SYSTEM_TUN_KEY", "system_tun")
    fake.normalize_system_tun = _sm.normalize_system_tun
    fake.get_system_tun = lambda: _sm.normalize_system_tun(settings.get(fake.SYSTEM_TUN_KEY))
    fake.SETTINGS_FILE = str(tmp_path / "settings.json")
    monkeypatch.setitem(sys.modules, "settings_manager", fake)
    monkeypatch.setattr(_cm, "watcher_hold", lambda sid, now=None: "")

    box = {"data": _sv_data()}
    clock = _SvClock()
    rt = _SvRt()
    host = _SvHost([dict(n) for n in _SV_NODES])
    logs = []
    wakes = []

    def save(d, *_a, **_k):
        box["data"] = copy.deepcopy(d)

    w = _cw.Watcher(
        host,
        load=lambda: copy.deepcopy(box["data"]),
        load_apps=lambda: {},
        rt=rt,
        runtime_dir=lambda: tmp_path,
        save=save,
        save_state=lambda d: None,
        load_state=lambda: {},
        notify=lambda *a, **k: None,
        clock=clock,
        now_text=lambda: f"2026-11-23T12:{int(clock()) % 60:02d}:00",
        log=logs.append,
        port_free=lambda p: True,
        sleep=lambda s: None,
        units={"threads": False, "switch": lambda *a, **k: True},
        parallel=False,
        system_tun_port=lambda: 1888,
    )
    w.wake = lambda: wakes.append(clock())
    w.nodes = host.node_list()
    data = box["data"]
    w._step_data = data
    w._remember(data)
    w.reserve_rcs = {k: (copy.deepcopy(v) or False) for k, v in _cm.rsvs_of(data).items()}
    w.reserve_rc = w.reserve_rcs[1]
    w._donor_step(data)
    yield _SvWorld(w, clock, rt, host, box, settings, logs, wakes)


# ── 1. BridgeClaims co-holding vs strict exclusivity ──
def test_sv_bridge_claims_cohold_and_exclusivity(sv_world):
    world = sv_world
    w = world.w
    bc = _cu.BridgeClaims(world.clock)

    # Main, Р1, Р2 co-hold VLESS V1 with shared=True without evicting each other
    assert bc.claim("V1", "chain-1", "unit-1", "Main/u1", (0, 1, 0), shared=True) == (True, None)
    assert bc.claim("V1", "chain-2", "", "R1", (1, 1, 0), shared=True) == (True, None)
    assert bc.claim("V1", "chain-3", "unit-1", "R2/u1", (1, 1, 0), shared=True) == (True, None)
    assert len(bc.holders("V1")) == 3
    assert bc.owned("chain-1", "unit-1") == "V1"
    assert bc.owned("chain-2", "") == "V1"
    assert bc.owned("chain-3", "unit-1") == "V1"
    assert bc.busy("V1", "chain-2", "", shared=True) == ""
    assert "V1" not in bc.busy_set("chain-2", "", shared_sids={"V1"})

    # Same chain, different unit: strictly single-owner even with shared=True!
    got, other = bc.claim("V1", "chain-1", "unit-2", "Main/u2", (0, 1, 1), steal=False, shared=True)
    assert got is False and other.cid == "chain-1" and other.uid == "unit-1"
    assert "V1" in bc.busy_set("chain-1", "unit-2", shared_sids={"V1"})
    # Better rank within same chain evicts only same-chain unit while preserving peer co-holders!
    got, evicted = bc.claim("V1", "chain-1", "unit-2", "Main/u2", (0, 0, 0), steal=True, shared=True)
    assert got is True and evicted.cid == "chain-1" and evicted.uid == "unit-1"
    assert {(c.cid, c.uid) for c in bc.holders("V1")} == {("chain-2", ""), ("chain-3", "unit-1"), ("chain-1", "unit-2")}

    # Ordinary chain (shared=False) sees V1 as busy and cannot co-hold or steal
    assert bc.busy("V1", "chain-6", "", shared=False).startswith("мост занят:")
    assert "V1" in bc.busy_set("chain-6", "")
    got, holder = bc.claim("V1", "chain-6", "", "Ord", (1, 1, 0), steal=True, shared=False)
    assert got is False and holder is not None

    # WireGuard / non-shared claim between Main and Reserve stays strictly exclusive
    assert bc.claim("WG1", "chain-1", "", "Main", (0, 1, 0), shared=False) == (True, None)
    got, holder = bc.claim("WG1", "chain-2", "", "R1", (1, 1, 0), steal=True, shared=False)
    assert got is False and holder.cid == "chain-1"
    assert bc.busy("WG1", "chain-2", "", shared=False).startswith("мост занят:")
    assert _cu._shared_vless_ok(world.chain("chain-1"), "V1", w.nodes) is True
    assert _cu._shared_vless_ok(world.chain("chain-2"), "V1", w.nodes) is True
    assert _cu._shared_vless_ok(world.chain("chain-1"), "WG1", w.nodes) is False
    assert _cu._shared_vless_ok(world.chain("chain-1"), "AWG1", w.nodes) is False
    assert _cu._shared_vless_ok(world.chain("chain-6"), "V1", w.nodes) is False

    # Reservations: shared VLESS allows co-reserve across Main/Reserve, blocks ordinary & non-shared
    assert bc.reserve(["V2", "WG2"], "chain-1", "u1", "Main/u1", shared_sids={"V2"}) == ["V2", "WG2"]
    assert bc.reserve(["V2", "WG2"], "chain-2", "u1", "R1/u1", shared_sids={"V2"}) == ["V2"]
    assert bc.reserve(["V2", "WG2"], "chain-6", "", "Ord") == []
    assert "V2" not in bc.reserved_by_others("chain-2", "u1", shared_sids={"V2"})
    assert "WG2" in bc.reserved_by_others("chain-2", "u1", shared_sids={"V2"})

    # Releasing one co-holder keeps the others intact
    bc.release("chain-2")
    assert {(c.cid, c.uid) for c in bc.holders("V1")} == {("chain-3", "unit-1"), ("chain-1", "unit-2")}

    # Watcher._claim_hop1 lets Main and Р1 co-hold V1 while blocking ordinary chain-6
    world.edit("chain-2", lambda c: c["hops"][0].__setitem__("ref", "V1"))
    world.edit("chain-6", lambda c: c["hops"][0].__setitem__("ref", "V1"))
    assert w._claim_hop1(world.chain("chain-1")) == ""
    assert w._claim_hop1(world.chain("chain-2")) == ""
    assert w._claim_hop1(world.chain("chain-6")).startswith("мост занят:")
    assert "V1" not in w._held_by_others(world.chain("chain-3"), w.nodes)
    assert "V1" in w._held_by_others(world.chain("chain-6"), w.nodes)


# ── 2. Working-VLESS preference in _repick_hop1, Units._repick, _fallback_via ──
def test_sv_repick_and_repick_hop1_prefer_working_vless(sv_world):
    world = sv_world
    w = world.w

    # Р1 is running & ok on V2 (50ms); V4 has lower raw ping (10ms) but is NOT working on any peer.
    w.chain_state["chain-2"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 50}
    # Main (chain-1) currently on V1, repicks hop 1: both V2 (50ms) and V4 (10ms) answer locally
    pings = {_SV_PORT["V2"]: (True, 50), _SV_PORT["V4"]: (True, 10), _SV_PORT["V3"]: (False, None)}
    w._probe_many = lambda ports, timeout=None: {int(p): pings.get(int(p), (False, None)) for p in ports}
    d = copy.deepcopy(world.data)
    w._remember(d)
    picked_port = w._repick_hop1(d, _cm.find(d, "chain-1"), w.nodes, {})
    assert picked_port == _SV_PORT["V2"]
    assert world.chain("chain-1")["hops"][0]["ref"] == "V2"

    # Units._repick on Р2 (front chain): probes preferred V2 before full sweep & verifies e2e before lifting killswitch
    world.edit("chain-3", lambda c: c.update(
        unit={"id": "unit-1", "port": 1951, "bridge_port": 0},
        subs=[{"id": "unit-2", "ref": "V3", "port": 1952, "bridge_port": 0,
               "hop": _sv_px("V3", auto=True, pool=["V1", "V2", "V3", "V4"], sets=["set-vless"])}],
    ))
    run = _cu._Run("chain-3")
    run.chain = copy.deepcopy(world.chain("chain-3"))
    run.nodes = list(w.nodes)
    run.apps = {}
    run.order = ["unit-1", "unit-2"]
    run.active = "unit-1"
    run.target = ("probe", 0)
    run.port = 1902
    run.front = _SvProc("chain-3.front")
    run.build = {"urls": [], "sockets": {}, "exit_p": None, "ni": 0, "dests": [], "unit_dests": [], "parallel": {}, "par1": {}}
    u1 = _cu._Unit("unit-1")
    u1.ref, u1.via, u1.port, u1.proc = "V3", _SV_PORT["V3"], 1951, _SvProc("u1")
    u2 = _cu._Unit("unit-2")
    u2.ref, u2.via, u2.port, u2.kill = "V5", _SV_PORT["V5"], 1952, True
    run.units = {"unit-1": u1, "unit-2": u2}
    h1 = _cf.UnitHealth("unit-1")
    h1.ok, h1.ms = True, 35
    h2 = _cf.UnitHealth("unit-2")
    h2.kill = True
    run.health = {"unit-1": h1, "unit-2": h2}
    w.units.runs["chain-3"] = run

    probed_ports = []

    def fake_measure(port, target, timeout=_cu.PROBE_S):
        probed_ports.append(int(port))
        if int(port) == _SV_PORT["V2"]:
            return True, 55
        if int(port) == _SV_PORT["V4"]:
            return True, 10
        if int(port) >= 42000:  # unit's e2e probe port
            return True, 60
        return False, None

    w.units.measure = fake_measure
    assert w.units.repick("chain-3", "unit-2") is True
    assert u2.ref == "V2"
    assert h2.kill is False and h2.ok is True
    # Preferred V2 answered on pre-probe, so V4 was never even swept!
    assert _SV_PORT["V2"] in probed_ports
    assert _SV_PORT["V4"] not in probed_ports

    # _fallback_via prefers working VLESS V2 over lower-ping V4
    world.edit("chain-1", lambda c: c["hops"][0].__setitem__("pool", ["V5"]))
    world.edit("chain-1", lambda c: c["hops"][0].__setitem__("sets", ["set-vless"]))
    world.edit("chain-1", lambda c: c["hops"][0].__setitem__("ref", "V5"))
    # Direct set has V1..V5; own pool has only V5 (after clearing sets->own set to custom)
    d2 = copy.deepcopy(world.data)
    d2["sets"].append({"id": "set-own", "name": "My Own", "type": "vless", "proxies": ["V5"]})
    _cm.find(d2, "chain-1")["hops"][0]["sets"] = ["set-own"]
    w._probe_many = lambda ports, timeout=None: {
        int(p): (True, 55) if int(p) == _SV_PORT["V2"] else (True, 10) if int(p) == _SV_PORT["V4"] else (False, None)
        for p in ports
    }
    fb_port = w._fallback_via(d2, _cm.find(d2, "chain-1"), w.nodes, {})
    assert fb_port == _SV_PORT["V2"]
    assert w._fb_sid["chain-1"] == "V2"


# ── 3. Donor sharing fallback (1 VLESS donor vs 2 donors vs WG donor) ──
def test_sv_donor_sharing_fallback_and_distinct_donors(sv_world):
    world = sv_world
    w = world.w
    # Give Main and Р2 a hop 2 so they request hop-2 donors
    for cid in ("chain-1", "chain-3"):
        world.edit(cid, lambda c: c["hops"].append(_sv_px("V4")))
    w._step_data = world.data

    def probe_dead(cid):
        ports = {1: [("V4", 46100)]}
        w._probe_many = lambda ps, timeout=None: {int(p): (False, None) for p in ps}
        w._probe_parallel(cid, ports)

    # Case A: 2 VLESS donor chains up -> distinct donors preserved!
    world.donor_up("chain-4", "chain-5")
    for cid in ("chain-1", "chain-3"):
        probe_dead(cid)
    world.clock.tick(_HOLD + 0.5)
    for cid in ("chain-1", "chain-3"):
        probe_dead(cid)
    assert w._donor_of("chain-1", "1")["sid"] == "D1"
    assert w._donor_of("chain-3", "1")["sid"] == "E1"

    # Case B: ONLY 1 VLESS donor proxy (chain-4 hop 2 -> D1) is up:
    # Main gets D1 and Reserve NEVER shares Main's donor (gets None);
    # if Reserve holds D1 first and Main needs a donor, Main preempts D1 from Reserve!
    w._donor_drop("chain-1", restart=False)
    w._donor_drop("chain-3", restart=False)
    w.chain_state.pop("chain-5", None)
    w.chain_state["chain-4"]["hops"] = [None, True]
    probe_dead("chain-1")
    world.clock.tick(_HOLD + 0.5)
    probe_dead("chain-1")
    assert w._donor_of("chain-1", "1")["sid"] == "D1"
    probe_dead("chain-3")
    world.clock.tick(_HOLD + 0.5)
    probe_dead("chain-3")
    assert w._donor_of("chain-3", "1") is None

    # Reverse order: Reserve holds D1 first -> Main needs donor -> Main preempts D1 from Reserve!
    w._donor_drop("chain-1", restart=False)
    w._donor_drop("chain-3", restart=False)
    w._dead_since.clear()
    probe_dead("chain-3")
    world.clock.tick(_HOLD + 0.5)
    probe_dead("chain-3")
    assert w._donor_of("chain-3", "1")["sid"] == "D1"
    probe_dead("chain-1")
    world.clock.tick(_HOLD + 0.5)
    probe_dead("chain-1")
    assert w._donor_of("chain-1", "1")["sid"] == "D1"
    assert w._donor_of("chain-3", "1") is None
    assert world.log_has("reason=donor_preempted")

    # Case C: Sole donor is WireGuard -> NEVER shared!
    w._donor_drop("chain-1", restart=False)
    w._donor_drop("chain-3", restart=False)
    world.edit("chain-4", lambda c: c["hops"][1].__setitem__("ref", "WG1"))
    # Give chain-1 & chain-3 hop 0 (via) donor check since WG cannot be dialled by URL on hop 2 anyway;
    # test directly on hop 0 where WG socket IS valid as a single donor!
    world.edit("chain-4", lambda c: c["hops"][0].__setitem__("ref", "WG1"))
    w._step_data = world.data
    w.chain_state["chain-4"] = {"running": True, "ok": True, "hops": [True, False], "ping_ms": 20}
    d1 = w._donor_assign("chain-1", "0", 0, None, _HOLD + 1, "via", data=world.data, nodes=w.nodes, apps={})
    assert d1 is not None and d1["sid"] == "WG1"
    d2 = w._donor_assign("chain-3", "0", 0, None, _HOLD + 1, "via", data=world.data, nodes=w.nodes, apps={})
    assert d2 is None  # WireGuard donor is strictly exclusive


# ── 4. Gradual staggered convergence on donor-ready & subchain-switch ──
def test_sv_gradual_staggered_switch_donor_ready_and_subchain_switch(sv_world):
    world = sv_world
    w = world.w
    sv = w._sv()

    # Coordinator gate checks:
    # Blocked when chain itself is not e2e ok
    ok, why = sv.can_start_switch("chain-2", "V4", world.clock(), chain_e2e_ok=False, target_e2e_since=world.clock() - 30)
    assert ok is False and why == "chain_not_e2e_ready"

    # Arm subchain switch on Main (chain-1 switched front to unit-2 riding V4)
    w.chain_state["chain-1"] = {
        "running": True, "ok": True, "hops": [True], "ping_ms": 25, "active": "unit-2",
        "units": [
            {"id": "unit-1", "ref": "V1", "main": False, "active": False, "ok": False, "kill": True, "ms": None},
            {"id": "unit-2", "ref": "V4", "main": True, "active": True, "ok": True, "kill": False, "ms": 25},
        ],
    }
    w.chain_state["chain-2"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 40}
    w.chain_state["chain-3"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 45}
    w._on_subchain_switch("chain-1", "unit-2", "V4")
    assert any(a["sid"] == "V4" and a["kind"] == "subchain" for a in sv.armed_targets())

    # Before e2e hold (10s): convergence is blocked!
    world.clock.tick(_CONV_HOLD - 1)
    assert w._shared_vless_converge(world.data, w.nodes, {}) is None
    assert world.chain("chain-2")["hops"][0]["ref"] == "V2"
    assert world.chain("chain-3")["hops"][0]["ref"] == "V3"

    # After hold (10s): strictly ONE peer (chain-2) starts switching!
    world.clock.tick(1.5)
    w._probe = lambda port, timeout=None, hosts=(): (True, 25)
    res1 = w._shared_vless_converge(world.data, w.nodes, {})
    assert res1 is not None and res1["cid"] == "chain-2" and res1["target_sid"] == "V4"
    assert world.chain("chain-2")["hops"][0]["ref"] == "V4"
    assert world.chain("chain-3")["hops"][0]["ref"] == "V3"  # untouched!
    assert sv.in_flight["cid"] == "chain-2"
    assert w.chain_state["chain-2"]["shared_vless"]["state"] == "converging"
    assert w.chain_state["chain-2"]["shared_vless"]["converging_to"] == "V4"
    assert world.log_has("reason=shared_vless_converge")

    # While chain-2 is in-flight (not yet confirmed ok on V4): stale ok=True must NOT confirm it, chain-3 is blocked!
    w.chain_state["chain-2"]["via"] = _SV_PORT["V2"]  # still on old V2 before restart
    ok3, why3 = sv.can_start_switch("chain-3", "V4", world.clock(), chain_e2e_ok=True,
                                    target_e2e_since=sv.target_e2e_since("V4"), states=w.chain_state)
    assert ok3 is False and why3 == "in_flight:chain-2"
    assert w._shared_vless_converge(world.data, w.nodes, {}) is None
    assert sv.in_flight is not None and sv.in_flight["cid"] == "chain-2"

    # chain-2 finishes restart onto V4 and passes a fresh post-switch check -> confirmed, stagger timer starts!
    world.clock.tick(2.0)
    w.chain_state["chain-2"]["ok"] = True
    w.chain_state["chain-2"]["via"] = _SV_PORT["V4"]
    w._checked_at["chain-2"] = world.clock()
    # _shared_vless_converge confirms chain-2, but chain-3 must still wait STAGGER_S (15s)!
    assert w._shared_vless_converge(world.data, w.nodes, {}) is None
    assert sv.in_flight is None
    ok3, why3 = sv.can_start_switch("chain-3", "V4", world.clock(), chain_e2e_ok=True,
                                    target_e2e_since=sv.target_e2e_since("V4"), states=w.chain_state)
    assert ok3 is False and why3 == "stagger_wait"

    # After STAGGER_S elapses -> chain-3 converges onto V4!
    world.clock.tick(_STAGGER + 0.5)
    res2 = w._shared_vless_converge(world.data, w.nodes, {})
    assert res2 is not None and res2["cid"] == "chain-3" and res2["target_sid"] == "V4"
    assert world.chain("chain-3")["hops"][0]["ref"] == "V4"

    # Switch timeout auto-completes a stuck in_flight switch
    sv2 = _csv.SharedVlessCoordinator(clock=world.clock)
    sv2.begin_switch("chain-2", "V4", world.clock(), reason="test")
    world.clock.tick(_TIMEOUT - 1)
    assert sv2.can_start_switch("chain-3", "V4", world.clock(), chain_e2e_ok=True,
                                target_e2e_since=world.clock() - 60, states={"chain-2": {"ok": False}}) == (False, "in_flight:chain-2")
    world.clock.tick(2.0)
    # Timed out -> cleared and stagger starts
    assert sv2.can_start_switch("chain-3", "V4", world.clock(), chain_e2e_ok=True,
                                target_e2e_since=world.clock() - 60, states={"chain-2": {"ok": False}}) == (False, "stagger_wait")
    world.clock.tick(_STAGGER + 0.5)
    assert sv2.can_start_switch("chain-3", "V4", world.clock(), chain_e2e_ok=True,
                                target_e2e_since=world.clock() - 60) == (True, "")


def test_sv_donor_ready_arms_and_front_zero_downtime_converge(sv_world):
    """Donor ok=True on Main arms convergence; front/units Р1 converges onto D0 via standby unit with zero downtime."""
    world = sv_world
    w = world.w
    sv = w._sv()

    # Main (chain-1) has confirmed ok=True via donor D0 (from chain-4)
    world.donor_up("chain-4")
    d = w._donor_assign("chain-1", "0", 0, None, _HOLD + 1, "via", data=world.data, nodes=w.nodes, apps={})
    assert d is not None and d["sid"] == "D0"
    w.chain_state["chain-1"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 30}
    w._donor_ok("chain-1")
    assert any(a["sid"] == "D0" and a["kind"] == "donor" and a["cid"] == "chain-1" for a in sv.armed_targets())

    # Р1 (chain-2) is a front chain with 2 units: unit-1 active on V2, unit-2 standby in killswitch
    world.edit("chain-2", lambda c: c.update(
        unit={"id": "unit-1", "port": 1961, "bridge_port": 0},
        subs=[{"id": "unit-2", "ref": "V5", "port": 1962, "bridge_port": 0,
               "hop": _sv_px("V5", auto=True, pool=["V1", "V2", "V3", "D0"], sets=["set-vless"])}],
    ))
    run = _cu._Run("chain-2")
    run.chain = copy.deepcopy(world.chain("chain-2"))
    run.nodes = list(w.nodes)
    run.apps = {}
    run.order = ["unit-1", "unit-2"]
    run.active = "unit-1"
    run.front_target = "unit-1"
    run.target = ("probe", 0)
    run.port = 1901
    run.front = _SvProc("chain-2.front")
    run.build = {"urls": [], "sockets": {}, "exit_p": None, "ni": 0, "dests": [], "unit_dests": [], "parallel": {}, "par1": {}}
    u1 = _cu._Unit("unit-1")
    u1.ref, u1.via, u1.port, u1.proc = "V2", _SV_PORT["V2"], 1961, _SvProc("u1")
    u2 = _cu._Unit("unit-2")
    u2.ref, u2.via, u2.port, u2.kill = "V5", _SV_PORT["V5"], 1962, True
    run.units = {"unit-1": u1, "unit-2": u2}
    h1 = _cf.UnitHealth("unit-1")
    h1.ok, h1.ms = True, 40
    h2 = _cf.UnitHealth("unit-2")
    h2.kill = True
    run.health = {"unit-1": h1, "unit-2": h2}
    w.units.runs["chain-2"] = run
    w.units.measure = lambda port, target, timeout=_cu.PROBE_S: (True, 28)

    # Advance past hold -> Р1 converges via standby unit-2 with zero downtime!
    world.clock.tick(_CONV_HOLD + 1.0)
    # Set Main's hop 0 ref to D0 already so Main doesn't self-adopt first; we want Р1's front convergence tested
    world.edit("chain-1", lambda c: c["hops"][0].__setitem__("ref", "D0"))
    w._donor_drop("chain-1", restart=False)
    # Re-arm donor D0 directly to test peer convergence cleanly
    sv.note_donor_ready("chain-1", "D0", 0, None, now=world.clock() - _CONV_HOLD - 1)
    res = w._shared_vless_converge(world.data, w.nodes, {})
    assert res is not None and res["cid"] == "chain-2" and res["target_sid"] == "D0" and res["how"] == "converged_standby"
    assert run.active == "unit-2"
    assert u2.ref == "D0" and h2.kill is False and h2.ok is True
    # Zero-downtime standby switch already confirmed e2e -> in_flight cleared, stagger started
    assert sv.in_flight is None
    assert sv.last_switch_at is not None


# ── 5. Reserve stability signal & waking dead subchains + donors ──
def test_sv_reserve_stability_signal_and_wake(sv_world):
    world = sv_world
    w = world.w
    sv = w._sv()

    # Main (chain-1) has a front with a dead unit in killswitch waiting for a working VLESS
    world.edit("chain-1", lambda c: c.update(
        unit={"id": "unit-1", "port": 1971, "bridge_port": 0},
        subs=[{"id": "unit-2", "ref": "V5", "port": 1972, "bridge_port": 0,
               "hop": _sv_px("V5", auto=True, pool=["V1", "V2", "V5"], sets=["set-vless"])}],
    ))
    run = _cu._Run("chain-1")
    run.chain = copy.deepcopy(world.chain("chain-1"))
    run.nodes = list(w.nodes)
    run.order = ["unit-1", "unit-2"]
    run.active = "unit-1"
    run.front = _SvProc("chain-1.front")
    h1, h2 = _cf.UnitHealth("unit-1"), _cf.UnitHealth("unit-2")
    h1.ok, h1.ms, h2.kill = True, 40, True
    run.health = {"unit-1": h1, "unit-2": h2}
    w.units.runs["chain-1"] = run
    repick_triggered = []
    w.units._start_repick = lambda r, uid: repick_triggered.append((r.cid, uid))
    # Set a donor negative-pick throttle on Main that the signal must clear
    w._dd("_donor_none_at")[("chain-1", "0")] = world.clock()

    # Р1 (chain-2) is running & ok=True on VLESS V2
    w.chain_state["chain-2"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 30}
    assert w._shared_vless_signals(world.data, w.nodes) == []
    assert w.chain_state["chain-2"]["shared_vless"]["state"] == "stabilizing"
    assert sv.signaled_sids() == []

    # Blip at 12s (< 15s) resets stability timer!
    world.clock.tick(_RSV_STABLE - 3.0)
    assert w._shared_vless_signals(world.data, w.nodes) == []
    w.chain_state["chain-2"]["ok"] = False
    assert w._shared_vless_signals(world.data, w.nodes) == []
    assert "shared_vless" not in w.chain_state["chain-2"]
    w.chain_state["chain-2"]["ok"] = True
    assert w._shared_vless_signals(world.data, w.nodes) == []
    world.clock.tick(_RSV_STABLE - 2.0)
    assert w._shared_vless_signals(world.data, w.nodes) == []
    assert sv.signaled_sids() == []

    # Reach full continuous RESERVE_STABLE_SIGNAL_S -> emits ONCE and wakes subchains + donors!
    world.clock.tick(2.5)
    wakes_before = len(world.wakes)
    emitted = w._shared_vless_signals(world.data, w.nodes)
    assert len(emitted) == 1
    assert emitted[0]["cid"] == "chain-2" and emitted[0]["sid"] == "V2"
    assert emitted[0]["targets"] == ["donors", "subchains"]
    assert sv.signaled_sids() == ["V2"]
    assert sv.signaled_sids(exclude_cid="chain-2") == []
    assert w.chain_state["chain-2"]["shared_vless"]["state"] == "signaled"
    assert w.chain_state["chain-2"]["shared_vless"]["signaled_sid"] == "V2"
    assert run.kick.is_set()
    assert ("chain-1", "unit-2") in repick_triggered
    assert ("chain-1", "0") not in w._dd("_donor_none_at")
    assert len(world.wakes) > wakes_before
    assert world.log_has("reason=reserve_stable_signal")

    # Subsequent tick on the SAME V2 does NOT spam a duplicate signal
    world.clock.tick(5.0)
    assert w._shared_vless_signals(world.data, w.nodes) == []

    # Switching Р1's active VLESS to V4 emits a fresh signal with incremented seq
    world.edit("chain-2", lambda c: c["hops"][0].__setitem__("ref", "V4"))
    emitted2 = w._shared_vless_signals(world.data, w.nodes)
    assert len(emitted2) == 1 and emitted2[0]["sid"] == "V4" and emitted2[0]["seq"] == emitted[0]["seq"] + 1


# ── 6. Setting off disables sharing, preference, convergence, and signals cleanly ──
def test_sv_disabled_setting_disables_all(sv_world):
    world = sv_world
    w = world.w
    world.settings[_cm.SHARED_VLESS_KEY] = False

    # No VLESS co-holding between Main and Р1 when setting is off
    assert _cu._shared_vless_ok(world.chain("chain-1"), "V1", w.nodes) is False
    assert _cu._shared_vless_ok(world.chain("chain-2"), "V1", w.nodes) is False
    world.edit("chain-2", lambda c: c["hops"][0].__setitem__("ref", "V1"))
    assert w._claim_hop1(world.chain("chain-1")) == ""
    assert w._claim_hop1(world.chain("chain-2")).startswith("мост занят:")
    assert "V1" in w._held_by_others(world.chain("chain-2"), w.nodes)

    # No preferred VLESS sids
    w.chain_state["chain-2"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 20}
    assert w._preferred_vless_sids("chain-1", world.data, w.nodes) == []

    # No donor sharing fallback when sole VLESS donor is lent
    w.chain_state.pop("chain-2", None)
    world.edit("chain-1", lambda c: c["hops"].append(_sv_px("V4")))
    world.edit("chain-3", lambda c: c["hops"].append(_sv_px("V4")))
    world.donor_up("chain-4")
    w.chain_state["chain-4"]["hops"] = [None, True]
    d1 = w._donor_assign("chain-1", "1", 1, None, _HOLD + 1, "member", data=world.data, nodes=w.nodes, apps={})
    assert d1 is not None and d1["sid"] == "D1"
    d2 = w._donor_assign("chain-3", "1", 1, None, _HOLD + 1, "member", data=world.data, nodes=w.nodes, apps={})
    assert d2 is None

    # No Reserve stability signals & no convergence
    w.chain_state["chain-2"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 20}
    world.clock.tick(_RSV_STABLE + 5.0)
    assert w._shared_vless_signals(world.data, w.nodes) == []
    assert "shared_vless" not in w.chain_state["chain-2"]
    assert w._shared_vless_converge(world.data, w.nodes, {}) is None


# ── 7. Regression tests for verifier-code P0 / P1 findings (#15 / #16) ──
def test_sv_p0_no_premature_in_flight_confirm_plain_and_solo(sv_world):
    """P0 #1: stale ok=True never auto-confirms in-flight switches; solo front resets h.ok until a fresh tick probes."""
    world = sv_world
    w = world.w
    sv = w._sv()

    # Coordinator never auto-confirms from stale states[other_cid]["ok"] == True
    sv.begin_switch("chain-2", "V4", world.clock(), reason="test")
    ok, why = sv.try_begin_switch(
        "chain-3", "V4", world.clock() + 1.0,
        chain_e2e_ok=True, target_e2e_since=world.clock() - 30.0,
        states={"chain-2": {"running": True, "ok": True}},
    )
    assert ok is False and why == "in_flight:chain-2"
    assert sv.in_flight["cid"] == "chain-2"
    sv.cancel_switch("chain-2")

    # Solo front converge_unit resets h.ok=None and ur.probed_at=None so _shared_vless_tick waits for fresh e2e probe
    world.edit("chain-2", lambda c: c.update(unit={"id": "unit-1", "port": 1981, "bridge_port": 0}))
    run = _cu._Run("chain-2")
    run.chain = copy.deepcopy(world.chain("chain-2"))
    run.nodes = list(w.nodes)
    run.apps = {}
    run.order = ["unit-1"]
    run.active = "unit-1"
    run.front_target = "unit-1"
    run.target = ("probe", 0)
    run.port = 1901
    run.front = _SvProc("chain-2.front")
    run.build = {"urls": [], "sockets": {}, "exit_p": None, "ni": 0, "dests": [], "unit_dests": [], "parallel": {}, "par1": {}}
    u1 = _cu._Unit("unit-1")
    u1.ref, u1.via, u1.port, u1.proc, u1.probed_at = "V2", _SV_PORT["V2"], 1981, _SvProc("u1"), world.clock()
    h1 = _cf.UnitHealth("unit-1")
    h1.ok, h1.ms = True, 30
    run.units = {"unit-1": u1}
    run.health = {"unit-1": h1}
    w.units.runs["chain-2"] = run
    w.units.measure = lambda port, target, timeout=_cu.PROBE_S: (True, 22)

    sv.begin_switch("chain-2", "V4", world.clock(), reason="test")
    ok_sw, how = w.units.converge_unit("chain-2", "V4", _SV_PORT["V4"], w.nodes, {}, world.data)
    assert ok_sw is True and how == "converged_solo"
    assert h1.ok is None and u1.probed_at is None and run.kick.is_set()
    # Tick hook before fresh probe completes: must NOT confirm in_flight yet!
    w._shared_vless_tick("chain-2")
    assert sv.in_flight is not None and sv.in_flight["cid"] == "chain-2"
    # Once fresh probe confirms h1.ok = True: _shared_vless_tick confirms in_flight!
    h1.ok, h1.ms = True, 22
    w._shared_vless_tick("chain-2")
    assert sv.in_flight is None


def test_sv_p0_converge_unit_rollback_and_repicking_guard(sv_world):
    """P0 #2: converge_unit skips repicking units, rolls back healthy standby OPEN (was_kill=False) on e2e/start fail."""
    world = sv_world
    w = world.w
    world.edit("chain-2", lambda c: c.update(
        unit={"id": "unit-1", "port": 1961, "bridge_port": 0},
        subs=[{"id": "unit-2", "ref": "V5", "port": 1962, "bridge_port": 0,
               "hop": _sv_px("V5", auto=True, pool=["V1", "V2", "V4", "V5"], sets=["set-vless"])}],
    ))
    run = _cu._Run("chain-2")
    run.chain = copy.deepcopy(world.chain("chain-2"))
    run.nodes = list(w.nodes)
    run.apps = {}
    run.order = ["unit-1", "unit-2"]
    run.active = "unit-1"
    run.front_target = "unit-1"
    run.target = ("probe", 0)
    run.port = 1901
    run.front = _SvProc("chain-2.front")
    run.build = {"urls": [], "sockets": {}, "exit_p": None, "ni": 0, "dests": [], "unit_dests": [], "parallel": {}, "par1": {}}
    u1 = _cu._Unit("unit-1")
    u1.ref, u1.via, u1.port, u1.proc = "V2", _SV_PORT["V2"], 1961, _SvProc("u1")
    u2 = _cu._Unit("unit-2")
    u2.ref, u2.via, u2.port, u2.proc, u2.kill = "V5", _SV_PORT["V5"], 1962, _SvProc("u2"), False
    h1, h2 = _cf.UnitHealth("unit-1"), _cf.UnitHealth("unit-2")
    h1.ok, h1.ms = True, 35
    h2.ok, h2.ms, h2.kill = True, 45, False  # healthy standby!
    run.units = {"unit-1": u1, "unit-2": u2}
    run.health = {"unit-1": h1, "unit-2": h2}
    w.units.runs["chain-2"] = run
    w.units._claim(run, run.chain, "unit-2", "V5")

    # 1. If unit-2 is currently repicking, converge_unit skips it
    run.repicking.add("unit-2")
    assert w.units.converge_unit("chain-2", "V4", _SV_PORT["V4"], w.nodes, {}, world.data) == (False, "not_in_pool")
    run.repicking.discard("unit-2")

    # 2. Failed e2e probe rolls back ref/via/claim/settings AND restarts healthy standby OPEN (was_kill=False)!
    w.units.measure = lambda port, target, timeout=_cu.PROBE_S: (False, None)
    ok_sw, how = w.units.converge_unit("chain-2", "V4", _SV_PORT["V4"], w.nodes, {}, world.data)
    assert ok_sw is False and how == "e2e_failed"
    assert u2.ref == "V5" and u2.via == _SV_PORT["V5"]
    assert u2.kill is False and h2.kill is False
    assert _cf.unit_of(world.chain("chain-2"), "unit-2")["ref"] == "V5"
    assert w.bridges.owned("chain-2", "unit-2") == "V5"

    # 3. Failed _start_unit rolls back cleanly too
    orig_start = w.units._start_unit
    calls = {"n": 0}

    def fail_first_start(r, ur, kill):
        calls["n"] += 1
        if calls["n"] == 1:
            return False
        return orig_start(r, ur, kill)

    w.units._start_unit = fail_first_start
    ok_sw2, how2 = w.units.converge_unit("chain-2", "V4", _SV_PORT["V4"], w.nodes, {}, world.data)
    assert ok_sw2 is False and how2 == "start_failed"
    assert u2.ref == "V5" and u2.via == _SV_PORT["V5"] and u2.kill is False and h2.kill is False
    assert _cf.unit_of(world.chain("chain-2"), "unit-2")["ref"] == "V5"
    w.units._start_unit = orig_start

    # 4. Unit whose ref is already target_sid still calls _claim(steal=False): blocked if ordinary chain holds it!
    u2.ref = "V4"
    w.bridges.release("chain-2", "unit-2")
    w.bridges.claim("V4", "chain-6", "", "Ord", (1, 1, 0), shared=False)
    assert w.units.converge_unit("chain-2", "V4", _SV_PORT["V4"], w.nodes, {}, world.data) == (False, "claim_busy")


def test_sv_p0_reserve_signal_clears_bad_unblocks_backoff_and_wakes_repick(sv_world):
    """P0 #3: reserve_stable_signal clears V2 bad-marks, clears backoff/_retry_at + adds _force, wakes sleeping repicks."""
    world = sv_world
    w = world.w
    import threading

    # Dead Main plain chain stuck in backoff + V2 marked bad in _bad_bridges and _donor_bad
    w.chain_state["chain-1"] = {"running": True, "ok": False, "hops": [False]}
    w._retry_at["chain-1"] = world.clock() + 300.0
    w._bad_bridges["chain-1"] = {"V2": world.clock(), "V5": world.clock()}
    w._donor_bad[("chain-1", "0")] = {"V2": world.clock(), "V5": world.clock()}

    # Р2 front chain with a unit already sleeping in repick (in run.repicking + repick_events)
    run = _cu._Run("chain-3")
    run.chain = copy.deepcopy(world.chain("chain-3"))
    run.bad["unit-1"] = {"V2": world.clock(), "V5": world.clock()}
    run.health["unit-1"] = _cf.UnitHealth("unit-1")
    run.health["unit-1"].kill = True
    ev = threading.Event()
    run.repicking.add("unit-1")
    run.repick_events["unit-1"] = ev
    w.units.runs["chain-3"] = run

    # Stabilize Р1 on V2
    w.chain_state["chain-2"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 25}
    w._shared_vless_signals(world.data, w.nodes)
    world.clock.tick(_RSV_STABLE + 1.0)
    emitted = w._shared_vless_signals(world.data, w.nodes)
    assert len(emitted) == 1 and emitted[0]["sid"] == "V2"

    # Bad-marks cleared for V2 (V5 untouched)
    assert "V2" not in w._bad_bridges["chain-1"] and "V5" in w._bad_bridges["chain-1"]
    assert "V2" not in w._donor_bad[("chain-1", "0")] and "V5" in w._donor_bad[("chain-1", "0")]
    assert "V2" not in run.bad["unit-1"] and "V5" in run.bad["unit-1"]
    # Main plain chain unblocked from 300s backoff and forced for immediate re-check
    assert "chain-1" not in w._retry_at and "chain-1" in w._force
    # Sleeping repick worker woken immediately via repick_events & repick_wake
    assert run.repick_wake.is_set() and ev.is_set() and run.kick.is_set()


def test_sv_p0_donor_active_never_leaks_dead_ref_and_arms_on_tick(sv_world):
    """P0 #4: donor-carried front unit never advertises dead ur.ref; _shared_vless_tick marks donor ok=True & arms it."""
    world = sv_world
    w = world.w
    sv = w._sv()

    world.edit("chain-2", lambda c: c.update(
        unit={"id": "unit-1", "port": 1961, "bridge_port": 0},
        subs=[{"id": "unit-2", "ref": "V5", "port": 1962, "bridge_port": 0, "hop": _sv_px("V5")}],
    ))
    run = _cu._Run("chain-2")
    run.chain = copy.deepcopy(world.chain("chain-2"))
    run.nodes = list(w.nodes)
    run.order = ["unit-1", "unit-2"]
    run.active = "unit-1"
    run.api_port = 19999
    run.front = _SvProc("chain-2.front")
    u1 = _cu._Unit("unit-1")
    u1.ref, u1.via, u1.port, u1.proc = "V2", _SV_PORT["V2"], 1961, _SvProc("u1")
    h1 = _cf.UnitHealth("unit-1")
    h1.ok, h1.ms, h1.kill = True, 32, False
    run.units = {"unit-1": u1}
    run.health = {"unit-1": h1}
    w.units.runs["chain-2"] = run

    # Donor D0 assigned on u:unit-1 with ok=None (not yet verified)
    w._dd("_donors")["chain-2"] = {
        "u:unit-1": {"sid": "D0", "from": "chain-4", "from_name": "Донор D", "from_hop": 0,
                     "mode": "member", "since": "2026-11-23T12:00:00", "ok": None, "ms": None,
                     "active": False, "index": 0, "unit": "unit-1"}
    }
    # Before tick confirms donor: _active_vless_of must NOT leak dead ur.ref ("V2")!
    assert w._active_vless_of("chain-2", run.chain, {}, w.nodes)[0] == ""
    # _switch_to onto donor-carried unit must NOT arm dead ur.ref ("V2")!
    run.active = "unit-2"
    run.front_target = "unit-2"
    w.units._switch_to(run, "unit-1", ("test", "donor opened"))
    assert all(a["sid"] != "V2" for a in sv.armed_targets())

    # _shared_vless_tick sees unit-1 eligible -> marks donor D0 ok=True & arms D0 (NOT V2)!
    w._shared_vless_tick("chain-2")
    d = w._donor_of("chain-2", "u:unit-1")
    assert d["ok"] is True and d["active"] is True
    assert any(a["sid"] == "D0" and a["kind"] == "donor" for a in sv.armed_targets())
    assert all(a["sid"] != "V2" for a in sv.armed_targets())
    act = w._active_vless_of("chain-2", run.chain, w.state_of("chain-2"), w.nodes)
    assert act[0] == "D0" and act[4] is True


def test_sv_p0_front_converge_checks_standby_pool_and_only_sids(sv_world):
    """P0 #5: multi-unit front convergence checks standby units' pools and restricts to trigger_sids via only_sids."""
    world = sv_world
    w = world.w
    sv = w._sv()

    # Main (chain-1) runs on non-trigger V3 (which is in unit-1's pool), while Р1 (chain-2) stabilized on V4
    # (which is ONLY in chain-3's standby unit-2 failover pool, NOT in unit-1's pool!).
    world.edit("chain-1", lambda c: c["hops"][0].__setitem__("ref", "V3"))
    world.edit("chain-2", lambda c: c["hops"][0].__setitem__("ref", "V4"))
    w.chain_state["chain-1"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 15}
    w.chain_state["chain-2"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 40}
    world.data["sets"].append({"id": "set-u1", "name": "U1", "type": "vless", "proxies": ["V1", "V3"]})
    world.data["sets"].append({"id": "set-u2", "name": "U2", "type": "vless", "proxies": ["V4", "V5"]})
    world.edit("chain-3", lambda c: (
        c["hops"][0].update(ref="V1", sets=["set-u1"], pool=["V1", "V3"]),
        c.update(
            unit={"id": "unit-1", "port": 1991, "bridge_port": 0},
            subs=[{"id": "unit-2", "ref": "V5", "port": 1992, "bridge_port": 0,
                   "hop": _sv_px("V5", auto=True, pool=["V4", "V5"], sets=["set-u2"])}],
        ),
    ))
    run = _cu._Run("chain-3")
    run.chain = copy.deepcopy(world.chain("chain-3"))
    run.nodes = list(w.nodes)
    run.apps = {}
    run.order = ["unit-1", "unit-2"]
    run.active = "unit-1"
    run.front_target = "unit-1"
    run.target = ("probe", 0)
    run.port = 1902
    run.front = _SvProc("chain-3.front")
    run.build = {"urls": [], "sockets": {}, "exit_p": None, "ni": 0, "dests": [], "unit_dests": [], "parallel": {}, "par1": {}}
    u1, u2 = _cu._Unit("unit-1"), _cu._Unit("unit-2")
    u1.ref, u1.via, u1.port, u1.proc = "V1", _SV_PORT["V1"], 1991, _SvProc("u1")
    u2.ref, u2.via, u2.port, u2.kill = "V5", _SV_PORT["V5"], 1992, True
    h1, h2 = _cf.UnitHealth("unit-1"), _cf.UnitHealth("unit-2")
    h1.ok, h1.ms, h2.kill = True, 45, True
    run.units = {"unit-1": u1, "unit-2": u2}
    run.health = {"unit-1": h1, "unit-2": h2}
    w.units.runs["chain-3"] = run
    w.units.measure = lambda port, target, timeout=_cu.PROBE_S: (True, 28)

    # Emit Reserve signal for V4 from chain-2 (so V4 is the trigger, while V3 is a non-trigger peer)
    w._shared_vless_signals(world.data, w.nodes)
    world.clock.tick(_RSV_STABLE + 1.0)
    w._shared_vless_signals(world.data, w.nodes)
    assert sv.signaled_sids(exclude_cid="chain-3") == ["V4"]
    # Keep chain-1 already on V4 or locked so chain-3 is evaluated cleanly
    world.edit("chain-1", lambda c: c["hops"][0].__setitem__("lock", True))

    res = w._shared_vless_converge(world.data, w.nodes, {})
    assert res is not None and res["cid"] == "chain-3" and res["target_sid"] == "V4"
    assert run.active == "unit-2" and u2.ref == "V4" and h2.kill is False


def test_sv_p1_claim_reservation_and_stale_armed_and_clear_all(sv_world):
    """P1 #2/#3/#4 + P2: reservation enforced on shared VLESS, observe_e2e prunes stale armed, toggle-off clear_all,
    and _donor_restart preserves reason=shared_vless_converge."""
    world = sv_world
    w = world.w
    sv = w._sv()

    # P1 #3: chain-1 holds V1 shared; chain-2/unit-1 reserves V1; chain-2/unit-2 (same chain!) cannot claim(steal=False)
    bc = _cu.BridgeClaims(world.clock)
    assert bc.claim("V1", "chain-1", "u1", "Main/u1", (0, 1, 0), shared=True) == (True, None)
    assert bc.reserve(["V1"], "chain-2", "u1", "R1/u1", shared_sids={"V1"}) == ["V1"]
    got, blocker = bc.claim("V1", "chain-2", "u2", "R1/u2", (1, 1, 1), steal=False, shared=True)
    assert got is False and blocker.cid == "chain-2" and blocker.uid == "u1"

    # P1 #2: observe_e2e(cid, "", False) prunes stale armed triggers
    sv.note_subchain_switch("chain-1", "unit-2", "V4", now=world.clock())
    assert len(sv.armed_targets()) == 1
    sv.observe_e2e("chain-1", "", False, now=world.clock() + 1.0)
    assert sv.armed_targets() == []
    assert sv.state_for("chain-1") is None

    # P1 #4: toggle main_reserve_shared_vless True -> False clears stabilizing, armed, converging, signaled!
    sv.note_subchain_switch("chain-1", "unit-2", "V4", now=world.clock())
    sv.observe_reserve("chain-2", 1, running=True, chain_ok=True, active_sid="V2", now=world.clock())
    sv.begin_switch("chain-3", "V4", now=world.clock(), reason="test")
    for cid in ("chain-1", "chain-2", "chain-3"):
        w._sv_publish(cid)
        assert "shared_vless" in w.chain_state[cid]
    world.settings[_cm.SHARED_VLESS_KEY] = False
    w._shared_vless_signals(world.data, w.nodes)
    assert sv.in_flight is None and sv.armed_targets() == [] and sv.signals == {}
    for cid in ("chain-1", "chain-2", "chain-3"):
        assert "shared_vless" not in w.chain_state[cid]

    # P2: _donor_restart preserves reason=shared_vless_converge against donor_drop overwrite
    w._restart_why["chain-1"] = "reason=shared_vless_converge: hop 1 V1 -> V4"
    w._donor_restart("chain-1", "reason=donor_drop: hop 1 D0 (звенья цепочки изменились)")
    assert w._restart_why["chain-1"].startswith("reason=shared_vless_converge")


def test_sv_reserve_never_blocks_main_or_converges_onto_main_donor(sv_world):
    """Main (is_main=True) is never blocked by Reserve in_flight or Reserve stagger_wait (while R1<->R2 stagger
    stays intact); Reserve never converges onto a proxy currently active as Main's donor (from_donor=True)."""
    world = sv_world
    w = world.w
    sv = w._sv()

    # 1. Reserve in_flight does NOT block Main (is_main=True), while still blocking another Reserve (is_main=False)
    sv.begin_switch("chain-2", "V4", world.clock(), reason="r1_test", is_main=False)
    ok_r2, why_r2 = sv.can_start_switch("chain-3", "V4", world.clock() + 1.0, chain_e2e_ok=True,
                                        target_e2e_since=world.clock() - 30.0, is_main=False)
    assert ok_r2 is False and why_r2 == "in_flight:chain-2"
    ok_main, why_main = sv.can_start_switch("chain-1", "V4", world.clock() + 1.0, chain_e2e_ok=True,
                                            target_e2e_since=world.clock() - 30.0, is_main=True)
    assert ok_main is True and why_main == ""

    # 2. Reserve stagger_wait after Reserve completes does NOT block Main, while still blocking R2
    assert sv.confirm_switch("chain-2", True, world.clock() + 2.0) is True
    ok_r2_st, why_r2_st = sv.can_start_switch("chain-3", "V4", world.clock() + 3.0, chain_e2e_ok=True,
                                              target_e2e_since=world.clock() - 30.0, is_main=False)
    assert ok_r2_st is False and why_r2_st == "stagger_wait"
    ok_main_st, why_main_st = sv.can_start_switch("chain-1", "V4", world.clock() + 3.0, chain_e2e_ok=True,
                                                  target_e2e_since=world.clock() - 30.0, is_main=True)
    assert ok_main_st is True and why_main_st == ""

    # 3. Reserve NEVER converges onto Main's active donor (D0) even when armed past hold
    sv.clear_all()
    world.donor_up("chain-4")
    d = w._donor_assign("chain-1", "0", 0, None, _HOLD + 1, "via", data=world.data, nodes=w.nodes, apps={})
    assert d is not None and d["sid"] == "D0"
    w.chain_state["chain-1"] = {
        "running": True, "ok": True, "hops": [True], "ping_ms": 25,
        "donor": {"0": {"sid": "D0", "from": "chain-4", "ok": True, "active": True, "ms": 25}},
    }
    w.chain_state["chain-2"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 40}
    w.chain_state["chain-3"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 45}
    sv.note_donor_ready("chain-1", "D0", 0, None, now=world.clock() - _CONV_HOLD - 5.0)
    # Lock Main hop 0 so Main itself doesn't self-adopt D0; Reserve R1/R2 must NOT converge onto D0!
    world.edit("chain-1", lambda c: c["hops"][0].__setitem__("lock", True))
    w._probe = lambda port, timeout=None, hosts=(): (True, 20)
    assert w._shared_vless_converge(world.data, w.nodes, {}) is None
    assert world.chain("chain-2")["hops"][0]["ref"] == "V2"
    assert world.chain("chain-3")["hops"][0]["ref"] == "V3"
    # Model-level check: shared_vless_target for Reserve excludes Main's active donor D0
    assert _cm.shared_vless_target(world.data, world.chain("chain-2"), 0, w.chain_state, nodes=w.nodes,
                                   only_sids=["D0"]) is None


__all__ = [n for n in list(globals()) if n.startswith("test_sv_") or n == "sv_world"]
