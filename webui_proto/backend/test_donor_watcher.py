"""The chains mod (part C of webui_proto/docs/RESERVE2_DONOR_CONTRACT.md, §1.3 / §2.3): "Резервный узел 2" as a member
of a level and the donor "вне очереди" in mods/chains/chains_watcher.Watcher. No network, no xray, no settings.json:
the settings are a dict, the host / runtime / probes are fakes, the time is the Watcher's own clock (no sleeps)."""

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
import chains_units as _cu  # noqa: E402
import chains_watcher as _cw  # noqa: E402
import settings_manager as _sm  # noqa: E402
from vless2socks import chain_runtime as _crt  # noqa: E402

_HOLD, _RELEASE, _BAD = _cm.DONOR_HOLD_S, _cm.DONOR_RELEASE_S, _cm.DONOR_BAD_S


def _node(sid, port, n, country="DE", running=True, proto="vless"):
    return {"sid": sid, "name": sid, "proto": proto, "port": port, "running": running, "bridge": False,
            "host": f"203.0.113.{n}", "flag": "", "country": country}


_DW_NODES = [
    _node("M0", 21001, 1), _node("M1", 21002, 2), _node("X1", 21003, 3),
    _node("R1a", 21004, 4), _node("R2a", 21005, 5), _node("U2", 21006, 6),
    _node("D0", 21010, 10), _node("D1", 21011, 11),
    _node("E0", 21020, 20), _node("E1", 21021, 21),
    _node("F0", 21030, 30), _node("F1", 21031, 31),
]
_DW_PORT = {n["sid"]: n["port"] for n in _DW_NODES}


def _px(ref, **kw):
    return dict({"kind": "proxy", "ref": ref}, **kw)


def _dw_data():
    """main (chain-1), Р1 (chain-2), Р2 (chain-3), three ordinary chains - the donors (chain-4, chain-5, chain-6)."""
    return {"version": 1, "counter": 6, "chains": [
        {"id": "chain-1", "name": "Главный узел", "service": "system_tun", "auto": True, "port": 1888,
         "hops": [_px("M0"), _px("M1")]},
        {"id": "chain-2", "name": "Резервный узел", "reserve_node": True, "tun_bypass": True, "auto": True,
         "port": 1901, "hops": [_px("R1a")]},
        {"id": "chain-3", "name": "Резервный узел 2", "reserve_node": 2, "tun_bypass": True, "auto": True,
         "port": 1902, "hops": [_px("R2a")]},
        {"id": "chain-4", "name": "Донор D", "auto": True, "port": 1903, "hops": [_px("D0"), _px("D1")]},
        {"id": "chain-5", "name": "Донор E", "auto": True, "port": 1904, "hops": [_px("E0"), _px("E1")]},
        {"id": "chain-6", "name": "Обычная", "auto": True, "port": 1905, "hops": [_px("F0"), _px("F1")]},
    ]}


def _url(sid):
    n = next(x for x in _DW_NODES if x["sid"] == sid)
    return f"vless://11111111-2222-3333-4444-555555555555@{n['host']}:443?encryption=none&type=tcp#{sid}"


class _Clock:
    def __init__(self, t=1000.0):
        self.t = float(t)

    def __call__(self):
        return self.t

    def tick(self, s):
        self.t += float(s)


class _Host:
    """vless2socks over IPC 10199 - a fake: NODE_LIST / NODE_CONF; every other call is recorded and answered ok."""

    def __init__(self, nodes):
        self.nodes = nodes
        self.calls = []

    def node_list(self):
        return [dict(n) for n in self.nodes]

    def node_conf(self, sid):
        if any(n["sid"] == sid for n in self.nodes):
            return {"ok": True, "url": _url(sid)}
        return {"ok": False}

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*a, **kw):
            self.calls.append((name, a))
            return {"ok": True}
        return call


class _Proc:
    def __init__(self, cid):
        self.cid = cid
        self.up = True

    def start(self, config):
        self.config = config

    def running(self):
        return self.up

    def stop(self):
        self.up = False


class _Rt:
    """vless2socks.chain_runtime with a fake process / probe: the config and the signature are the real ones."""
    ChainError = _crt.ChainError

    def __init__(self):
        self._ports = itertools.count(40000)
        self.alive = lambda port: False
        self.configs = []
        self.sig_kw = []

    def __getattr__(self, name):
        return getattr(_crt, name)

    def free_port(self):
        return next(self._ports)

    def signature(self, *a, **kw):
        self.sig_kw.append(kw)
        return _crt.signature(*a, **kw)

    def build_chain_config(self, *a, **kw):
        cfg = _crt.build_chain_config(*a, **kw)
        self.configs.append(cfg)
        return cfg

    def ChainProcess(self, cid, _dir):          # noqa: N802 - the runtime's name
        return _Proc(cid)

    def probe(self, port, _t, hosts=()):
        ok = bool(self.alive(int(port)))
        return ok, (40 if ok else None)

    def exit_ip(self, _port):
        return {}


class _World:
    def __init__(self, w, clock, rt, host, box, settings, logs):
        self.w, self.clock, self.rt, self.host, self.box, self.settings, self.logs = \
            w, clock, rt, host, box, settings, logs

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
        """The donor chains run and answer end to end (the sources of chains_model.donor_pick)."""
        for cid in cids:
            n = len(self.chain(cid)["hops"])
            self.w.chain_state[cid] = {"running": True, "ok": True, "hops": [True] * n}

    def keep(self, cid, forced=True):
        if forced:
            self.w.check(cid)
        data = copy.deepcopy(self.box["data"])
        self.w._step_data = data
        self.w._donor_step(data)
        self.w.nodes = self.host.node_list()
        self.w._keep_up(data, _cm.find(data, cid), self.w.nodes, {})

    def log_has(self, text):
        if any(text in m for m in self.logs):
            return True
        print("\n".join(self.logs))                         # shown by pytest on a failure
        return False


@pytest.fixture()
def donor_world(monkeypatch, tmp_path):
    """A Watcher with its own settings (a dict - never the user's settings.json), host, runtime and clock."""
    settings = {_cm.PARALLEL_NODES_KEY: True, _cm.DONOR_KEY: True, _cm.GEO_BLOCK_KEY: False,
                _cm.RESERVE2_KEY: {"enabled": True, "default_all": False},
                _cm.RESERVE_POOL_KEY: {"nodes": [], "auto": False, "default_all": False}}
    # an own settings_manager in sys.modules for the test (chains_model imports it lazily, at every call): never the
    # real one, never another test's stub left there (webui_proto/backend/server.py puts its sandbox stub into
    # sys.modules["settings_manager"] - patching the module object imported here would miss it, 19.11.2026)
    fake = types.ModuleType("settings_manager")
    fake.get_setting = lambda k, d=None: copy.deepcopy(settings.get(k, d))
    fake.set_setting = lambda k, v: settings.__setitem__(k, v)
    fake.SYSTEM_TUN_KEY = getattr(_sm, "SYSTEM_TUN_KEY", "system_tun")
    fake.normalize_system_tun = _sm.normalize_system_tun
    fake.get_system_tun = lambda: _sm.normalize_system_tun(settings.get(fake.SYSTEM_TUN_KEY))
    fake.SETTINGS_FILE = str(tmp_path / "settings.json")
    monkeypatch.setitem(sys.modules, "settings_manager", fake)
    monkeypatch.setattr(_cm, "watcher_hold", lambda sid, now=None: "")
    box = {"data": _dw_data()}
    clock = _Clock()
    rt = _Rt()
    host = _Host([dict(n) for n in _DW_NODES])
    logs = []

    def save(d, *_a, **_k):
        box["data"] = copy.deepcopy(d)

    w = _cw.Watcher(host, load=lambda: copy.deepcopy(box["data"]), load_apps=lambda: {}, rt=rt,
                    runtime_dir=lambda: tmp_path, save=save, save_state=lambda d: None, load_state=lambda: {},
                    notify=lambda *a, **k: None, clock=clock, now_text=lambda: "2026-11-18T12:00:00",
                    log=logs.append, port_free=lambda p: True, sleep=lambda s: None,
                    units={"threads": False}, parallel=False, system_tun_port=lambda: 1888)
    w.wake = lambda: None
    w.nodes = host.node_list()
    data = box["data"]
    w._step_data = data
    w.reserve_rcs = {k: (copy.deepcopy(v) or False) for k, v in _cm.rsvs_of(data).items()}
    w.reserve_rc = w.reserve_rcs[1]
    w._donor_step(data)
    yield _World(w, clock, rt, host, box, settings, logs)


def _rows(*oks, sids=None):
    sids = sids or [f"S{j}" for j in range(len(oks))]
    return [{"sid": s, "ok": ok, "ms": 40 if ok else None, "main": j == 0} for j, (s, ok) in enumerate(zip(sids, oks))]


def _probe_level(world, cid, level_sids, oks):
    """One round of _probe_parallel of level 1 (hop 2) of `cid`: members `level_sids` with these results."""
    w = world.w
    ports = {1: [(sid, 45000 + j) for j, sid in enumerate(level_sids)]}
    res = {45000 + j: ((True, 40) if ok else (False, None)) for j, ok in enumerate(oks)}
    w._probe_many = lambda ps, timeout=None: {int(p): res.get(int(p), (False, None)) for p in ps}
    w._probe_parallel(cid, ports)


# ── §1.3 "Резервный узел 2" - a member of a level ──
def test_dw_reserve2_member_of_a_level(donor_world):
    """parallel_members: "@reserve2" -> socket:<port of Р2>; both reserve chains on one hop in their order; left out
    without a port of its slot or while reserve_member_problem says so (switched off, a cycle, itself)."""
    w = donor_world.w
    ch = {"id": "chain-6", "hops": [_px("F0", parallel=["@reserve2"]), _px("F1", parallel=["@reserve", "@reserve2"])]}
    assert w.parallel_members(ch, _DW_NODES, None, 0) == {0: [("@reserve2", "socket:1902")],
                                                         1: [("@reserve", "socket:1901"), ("@reserve2", "socket:1902")]}
    # the order of the list is the order of the ladder
    ch["hops"][1]["parallel"] = ["@reserve2", "X1", "@reserve"]
    assert w.parallel_members(ch, _DW_NODES, None, 0)[1] == [("@reserve2", "socket:1902"), ("X1", _url("X1")),
                                                             ("@reserve", "socket:1901")]
    # no port of slot 2 yet: only that member is left out
    w.reserve_rcs[2] = dict(w.reserve_rcs[2], port=0)
    assert w.parallel_members(ch, _DW_NODES, None, 0) == {1: [("X1", _url("X1")), ("@reserve", "socket:1901")]}
    w.reserve_rcs[2] = dict(w.reserve_rcs[2], port=1902)
    # switched off (rsvs_of on={2: False} -> RSV_OFF): reserve_member_problem "off"
    w.reserve_rcs[2] = _cm.RSV_OFF
    assert w.parallel_members(ch, _DW_NODES, None, 0) == {1: [("X1", _url("X1")), ("@reserve", "socket:1901")]}
    w.reserve_rcs[2] = False                                              # never created
    assert w.parallel_members(ch, _DW_NODES, None, 0)[1] == [("X1", _url("X1")), ("@reserve", "socket:1901")]
    w.reserve_rcs[2] = copy.deepcopy(donor_world.chain("chain-3"))
    # the main node while Р2 rides the main node (no "Прямой режим"): a cycle - left out, Р1 stays
    main = {"id": "chain-1", "service": "system_tun", "hops": [_px("M0", parallel=["@reserve", "@reserve2"])]}
    assert w.parallel_members(main, _DW_NODES, None, 0) == {0: [("@reserve", "socket:1901"),
                                                                ("@reserve2", "socket:1902")]}
    w.reserve_rcs[2] = dict(w.reserve_rcs[2], tun_bypass=False)
    assert _cm.reserve_member_problem(main, w.reserve_rcs[2], 2, None)
    assert w.parallel_members(main, _DW_NODES, None, 0) == {0: [("@reserve", "socket:1901")]}
    w.reserve_rcs[2] = copy.deepcopy(donor_world.chain("chain-3"))
    # never itself: Р2 with "@reserve2" of its own (normalize drops it; the runner too), Р1 on Р2 stays
    r2 = copy.deepcopy(donor_world.chain("chain-3"))
    r2["hops"][0]["parallel"] = ["@reserve2", "@reserve"]
    assert w.parallel_members(r2, _DW_NODES, None, 0) == {0: [("@reserve", "socket:1901")]}
    # Р1 <-> Р2: Р2 holds "@reserve" - Р1 cannot take "@reserve2" (reserve_loop with the step's data)
    donor_world.edit("chain-3", lambda c: c["hops"][0].__setitem__("parallel", ["@reserve"]))
    w._step_data = donor_world.data
    w.reserve_rcs = {k: copy.deepcopy(v) or False for k, v in _cm.rsvs_of(donor_world.data).items()}
    r1 = copy.deepcopy(donor_world.chain("chain-2"))
    r1["hops"][0]["parallel"] = ["@reserve2"]
    assert _cm.reserve_member_problem(r1, w.reserve_rcs[2], 2, donor_world.data)
    assert w.parallel_members(r1, _DW_NODES, None, 0) == {}


def test_dw_reserve2_default_all_and_step_slots(donor_world, monkeypatch):
    """pool_levels with rsvs / data: default_all of slot 2 gives "@reserve2" to a level without its own list (after
    "@reserve" when both are on); Watcher.step keeps reserve_rcs {1, 2} and reserve_rc = slot 1; Р2 switched off
    in the settings - its member is left out."""
    world = donor_world
    w = world.w
    ch = {"id": "chain-6", "hops": [_px("F0"), _px("F1")]}
    world.settings[_cm.RESERVE2_KEY] = {"enabled": True, "default_all": True}
    assert w.parallel_members(ch, _DW_NODES, None, 0) == {0: [("@reserve2", "socket:1902")],
                                                         1: [("@reserve2", "socket:1902")]}
    world.settings[_cm.RESERVE_POOL_KEY] = {"nodes": [], "auto": False, "default_all": True}
    assert w.parallel_members(ch, _DW_NODES, None, 0)[1] == [("@reserve", "socket:1901"), ("@reserve2", "socket:1902")]
    # default_all never gives reserves to a reserve chain
    assert w.parallel_members(copy.deepcopy(world.chain("chain-3")), _DW_NODES, None, 0) == {}
    # one step: nothing is kept up (needed - none), the slots are read
    monkeypatch.setattr(_cm, "needed", lambda data, apps: [])
    w.reserve_rcs, w.reserve_rc = {}, None
    w.step()
    assert w.reserve_rc["id"] == "chain-2" and w.reserve_rcs[1]["id"] == "chain-2"
    assert w.reserve_rcs[2]["id"] == "chain-3"
    world.settings[_cm.RESERVE2_KEY] = {"enabled": False, "default_all": True}
    w.step()
    assert w.reserve_rcs[2] == _cm.RSV_OFF and w.reserve_rc["id"] == "chain-2"
    ch["hops"][1]["parallel"] = ["@reserve2", "X1"]
    assert w.parallel_members(ch, _DW_NODES, None, 0) == {0: [("@reserve", "socket:1901")],
                                                         1: [("X1", _url("X1"))]}
    assert w.host.calls == [] or all(c[0] not in ("node_start", "node_stop") for c in w.host.calls)


# ── §2.3 the donor: (а) a level with members, end to end through _keep_up ──
def test_dw_donor_level_with_members_dead_end_to_end(donor_world):
    """(а) the main node, hop 2 with a member: own proxy and the member dead -> nothing before DONOR_HOLD_S, then a
    live proxy of another chain is the LAST member of the ladder (parallel_urls "1:donor:<sid>:<url>"), STATE par
    marks its row, STATE donor names it; the own proxy answers DONOR_RELEASE_S -> released (reason=donor_release),
    one restart without it. No settings write, no hop ref change, no NODE_START / NODE_STOP of the donor."""
    world = donor_world
    w, rt, cid = world.w, world.rt, "chain-1"
    world.edit(cid, lambda c: c["hops"][1].__setitem__("parallel", ["X1"]))
    world.donor_up("chain-4")
    stored = copy.deepcopy(world.data)
    alive_sids = {"M0"}                                     # hop 1 answers, hop 2 (M1) and its member (X1) do not

    def alive(port):
        if port == _DW_PORT["M0"]:
            return True
        probes = w.probe_ports.get(cid) or []
        if probes and port == probes[0]:
            return True                                     # probe-1: hop 1 alive
        for _i, items in (w.par_ports.get(cid) or {}).items():
            for sid, p in items:
                if p == port:
                    return sid in alive_sids
        return False
    rt.alive = alive
    world.keep(cid)
    assert len(rt.configs) == 1 and w._donor_of(cid, "1") is None
    assert w.chain_state[cid]["hops"][1] is False
    world.clock.tick(_HOLD - 1)
    world.keep(cid)
    assert w._donor_of(cid, "1") is None                     # still within the hold
    world.clock.tick(1.5)
    world.keep(cid)
    d = w._donor_of(cid, "1")
    assert d is not None and d["sid"] == "D1" and d["from"] == "chain-4" and d["from_hop"] == 1
    assert d["mode"] == "member"
    assert world.log_has("chain-1: donor hop 2: D1 from chain-4 (level dead 6 s); reason=donor")
    assert w._restart_why.get(cid, "").startswith("reason=donor: hop 2 D1 from chain-4") and cid not in w.sigs
    # the next keep: started again with the donor as the LAST member of level 1
    n_cfg = len(rt.configs)
    world.keep(cid)
    assert len(rt.configs) == n_cfg + 1
    assert world.log_has("reason=donor: hop 2 D1 from chain-4")
    assert rt.sig_kw[-1]["parallel_urls"] == [f"1:X1:{_url('X1')}", f"1:donor:D1:{_url('D1')}"]
    cfg = rt.configs[-1]
    bal = {b["tag"]: b for b in cfg["routing"]["balancers"]}
    assert bal["lvl-2"]["selector"] == ["hop2p0"] and bal["lvl-2-1"]["selector"] == ["hop2p1"]
    assert bal["lvl-2-2"]["selector"] == ["hop2p2"] and bal["lvl-2-2"]["fallbackTag"] == "hop2p0"
    tags = {o["tag"]: o for o in cfg["outbounds"]}
    assert "203.0.113.11" in repr(tags["hop2p2"]) and "203.0.113.3" in repr(tags["hop2p1"])   # D1 - the last one
    assert [s for s, _p in w.par_ports[cid][1]] == ["M1", "X1", "D1"]
    # STATE: the donor's row in par["1"] and STATE donor
    alive_sids.add("D1")
    world.keep(cid)
    par = w.chain_state[cid]["par"]["1"]
    assert [r["sid"] for r in par] == ["M1", "X1", "D1"] and par[-1]["donor"] is True and par[-1]["active"] is True
    assert not any(r.get("donor") for r in par[:-1])
    st = w.chain_state[cid]["donor"]
    assert set(st) == {"1"} and st["1"]["sid"] == "D1" and st["1"]["from"] == "chain-4"
    assert st["1"]["from_name"] == "Донор D" and st["1"]["from_hop"] == 1 and st["1"]["mode"] == "member"
    assert st["1"]["ok"] is True and st["1"]["active"] is True and st["1"]["since"] == "2026-11-18T12:00:00"
    assert set(st["1"]) == {"sid", "from", "from_name", "from_hop", "mode", "since", "ok", "ms", "active"}
    # the donor's own rows are never a source of another donor
    assert all(not r.get("donor") for r in w._donor_states()[cid]["par"]["1"])
    # rule (1): the own proxy answers DONOR_RELEASE_S -> released, one restart without the donor
    alive_sids.add("M1")
    world.keep(cid)
    world.clock.tick(_RELEASE - 1)
    world.keep(cid)
    assert w._donor_of(cid, "1") is not None
    world.clock.tick(1.5)
    world.keep(cid)
    assert w._donor_of(cid, "1") is None and "donor" not in w.chain_state[cid]
    assert world.log_has("chain-1: donor hop 2: D1 from chain-4 left (своё звено отвечает 60 s); reason=donor_release")
    world.keep(cid)
    assert rt.sig_kw[-1]["parallel_urls"] == [f"1:X1:{_url('X1')}"]
    assert [s for s, _p in w.par_ports[cid][1]] == ["M1", "X1"]
    assert world.log_has("reason=donor_release: hop 2 D1")
    # memory only: the stored chains are as they were, the donor's node was never started / stopped
    assert world.data == stored
    assert not [c for c in world.host.calls if c[0] in ("node_start", "node_stop", "node_chain_bridge")]


def test_dw_donor_not_while_own_or_reserve_alive(donor_world):
    """A level is dead only when EVERY member is: the own proxy alive, a reserve alive, "@reserve" / "@reserve2"
    alive - never a donor; the hold timer restarts after a live round."""
    world = donor_world
    w, cid = world.w, "chain-1"
    world.donor_up("chain-4")
    for oks in [(True, False, False), (False, True, False), (False, False, True)]:
        for _ in range(4):
            _probe_level(world, cid, ["M1", "X1", "@reserve2"], oks)
            world.clock.tick(_RELEASE)
        assert w._donor_of(cid, "1") is None, oks
    # dead 5 s, one live round, dead 5 s again: the timer started over - no donor
    _probe_level(world, cid, ["M1", "@reserve"], (False, False))
    world.clock.tick(_HOLD - 1)
    _probe_level(world, cid, ["M1", "@reserve"], (False, True))
    world.clock.tick(1)
    _probe_level(world, cid, ["M1", "@reserve"], (False, False))
    world.clock.tick(_HOLD - 1)
    _probe_level(world, cid, ["M1", "@reserve"], (False, False))
    assert w._donor_of(cid, "1") is None
    world.clock.tick(1.5)
    _probe_level(world, cid, ["M1", "@reserve"], (False, False))
    assert w._donor_of(cid, "1")["sid"] == "D1"


def test_dw_donor_level_without_members_check(donor_world):
    """(б) Р1, a level without members: _check finds hop 2 dead (no auto-pick) -> after DONOR_HOLD_S the donor is
    the only member of that level; the back-off waits at most DONOR_HOLD_S meanwhile."""
    world = donor_world
    w, cid = world.w, "chain-2"
    world.edit(cid, lambda c: c["hops"].append(_px("R2a")))
    world.edit("chain-3", lambda c: c["hops"].__setitem__(0, _px("U2")))
    world.donor_up("chain-4")
    chain = world.chain(cid)
    w.probe_ports[cid] = [46000, 46001]
    w._probe = lambda port, timeout=None, hosts=(): ((True, 30) if port == 46000 else (False, None))
    w._check(cid, chain, _DW_PORT["R1a"], False)
    assert w._donor_of(cid, "1") is None
    assert w._retry_at[cid] - world.clock() <= _HOLD                       # waits for the donor, not 30-300 s
    world.clock.tick(_HOLD + 0.5)
    w._check(cid, chain, _DW_PORT["R1a"], False)
    d = w._donor_of(cid, "1")
    assert d is not None and d["sid"] == "D1" and d["mode"] == "member"
    assert "донор вне очереди" in w.chain_state[cid]["error"]
    assert w._restart_why[cid].startswith("reason=donor: hop 2 D1 from chain-4")
    w.reserve_rcs = {k: copy.deepcopy(v) or False for k, v in _cm.rsvs_of(world.data).items()}
    assert w.parallel_members(world.chain(cid), world.host.node_list(), None, 0) == {1: [("D1", _url("D1"))]}


def test_dw_donor_hop1_via(donor_world):
    """(в) hop 1 of the main node without a live via (not auto, no own sets): after DONOR_HOLD_S hop 1 goes through
    the donor's running node socket (mode "via", never a member of the ladder); its own via back for
    DONOR_RELEASE_S -> released."""
    world = donor_world
    w, rt, cid = world.w, world.rt, "chain-1"
    world.donor_up("chain-4")
    own = {"M0": False}

    def alive(port):
        if port == _DW_PORT["M0"]:
            return own["M0"]
        return True
    rt.alive = alive
    world.keep(cid)
    assert w._donor_of(cid, "0") is None and not rt.configs
    world.clock.tick(_HOLD + 0.5)
    world.keep(cid)
    d = w._donor_of(cid, "0")
    assert d is not None and d["sid"] == "D0" and d["mode"] == "via" and d["from_hop"] == 0
    assert rt.configs and world.log_has(f"chain-1: started via :{_DW_PORT['D0']} on :1888")
    assert world.log_has("reason=donor: hop 1 D0 from chain-4")
    assert "parallel_urls" not in rt.sig_kw[-1]                                  # not a member of a ladder
    assert w.parallel_members(world.chain(cid), world.host.node_list(), None, 0) == {}
    assert w.chain_state[cid]["donor"]["0"]["mode"] == "via" and w.chain_state[cid]["ok"] is True
    assert w.chain_state[cid]["donor"]["0"]["active"] is True
    # its own via back: the donor stays DONOR_RELEASE_S, then one restart on its own via
    own["M0"] = True
    world.keep(cid)
    assert w.via[cid] == _DW_PORT["D0"]
    world.clock.tick(_RELEASE + 0.5)
    world.keep(cid)
    assert w._donor_of(cid, "0") is None
    assert world.log_has("reason=donor_release")
    world.keep(cid)
    assert w.via[cid] == _DW_PORT["M0"] and "donor" not in w.chain_state[cid]


def test_dw_donor_hop1_via_rotation_waits_the_hold(donor_world):
    """Rule (2) for a "via" donor: hop 1 through it does not answer - not rotated at the first failed check, only
    after DONOR_HOLD_S of failures (reason=donor_rotate, the next donor's socket); a check that passes in between
    starts the hold over."""
    world = donor_world
    w, rt, cid = world.w, world.rt, "chain-1"
    world.donor_up("chain-4", "chain-5")
    path = {"ok": True}
    node_ports = set(_DW_PORT.values()) - {_DW_PORT["M0"]}
    rt.alive = lambda port: port in node_ports or (port not in _DW_PORT.values() and path["ok"])
    world.keep(cid)
    world.clock.tick(_HOLD + 0.5)
    world.keep(cid)
    assert w._donor_of(cid, "0")["sid"] == "D0" and w.chain_state[cid]["ok"] is True
    path["ok"] = False                                             # the donor's socket answers, the path past it not
    world.clock.tick(1)
    world.keep(cid)
    assert w._donor_of(cid, "0")["sid"] == "D0" and w.chain_state[cid]["ok"] is False
    assert "донор D0 не отвечает" in w.chain_state[cid]["error"]
    assert w._retry_at[cid] - world.clock() <= _HOLD
    path["ok"] = True                                              # it carries again: the hold starts over
    world.clock.tick(_HOLD - 1)
    world.keep(cid)
    path["ok"] = False
    world.clock.tick(_HOLD - 1)
    world.keep(cid)
    assert w._donor_of(cid, "0")["sid"] == "D0"
    world.clock.tick(_HOLD)
    world.keep(cid)
    d = w._donor_of(cid, "0")
    assert d is not None and d["sid"] == "E0" and d["mode"] == "via"
    assert w._restart_why[cid].startswith("reason=donor_rotate: hop 1 D0 does not answer -> E0 from chain-5")
    assert "D0" in w._donor_bad[(cid, "0")]
    world.keep(cid)
    assert w.via[cid] == _DW_PORT["E0"]


def test_dw_donor_front_units(donor_world):
    """(г) Р1 with failover units: no unit eligible -> after DONOR_HOLD_S the donor is the LAST member of the main
    unit's own hop-1 list (key "u:<main>"), the main unit's killswitch is lifted; another unit eligible for
    DONOR_RELEASE_S -> released. No donor while a unit is eligible or the main unit's bridge is down."""
    world = donor_world
    w, cid = world.w, "chain-2"
    world.edit(cid, lambda c: c.update(unit={"id": "unit-1"}, subs=[{"id": "unit-2", "ref": "U2", "par_own": True,
                                                                      "hop": _px("U2", parallel=["X1"])}]))
    world.donor_up("chain-4")
    chain = world.chain(cid)
    assert _cf.runs_front(chain) and _cf.main_id(chain) == "unit-1"
    run = _cu._Run(cid)
    run.order = ["unit-1", "unit-2"]
    run.health = {u: _cf.UnitHealth(u) for u in run.order}
    for h in run.health.values():
        h.kill = True
    main_unit = _cu._Unit("unit-1")
    main_unit.via = _DW_PORT["R1a"]
    run.units = {"unit-1": main_unit}
    w.units._donor_tick(run)
    world.clock.tick(_HOLD + 0.5)
    run.units = {}                                                               # the main bridge is not up
    w.units._donor_tick(run)
    assert w._donor_of(cid, "u:unit-1") is None
    run.units = {"unit-1": main_unit}
    w.units._donor_tick(run)
    assert w._donor_of(cid, "u:unit-1") is None                                  # the timer started over
    world.clock.tick(_HOLD + 0.5)
    w.units._donor_tick(run)
    d = w._donor_of(cid, "u:unit-1")
    assert d is not None and d["sid"] == "D0" and d["unit"] == "unit-1" and d["mode"] == "member"
    assert run.health["unit-1"].kill is False and run.health["unit-2"].kill is True
    assert world.log_has("chain-2: donor hop 1 (unit-1): D0 from chain-4")
    assert world.log_has("unit-1 opened with the donor D0 of hop 1")
    # the main unit's own list: the donor LAST (chains_units.keep - first_only, donor_key)
    nodes = world.host.node_list()
    got = w.parallel_members(_cf.unit_chain(chain, "unit-1"), nodes, None, 0, hop1=True, first_only=True,
                             donor_key="u:unit-1")
    assert got == {0: [("D0", f"socket:{_DW_PORT['D0']}")]}
    chain["hops"][0]["parallel"] = ["X1"]
    got = w.parallel_members(_cf.unit_chain(chain, "unit-1"), nodes, None, 0, hop1=True, first_only=True,
                             donor_key="u:unit-1")
    assert got == {0: [("X1", f"socket:{_DW_PORT['X1']}"), ("D0", f"socket:{_DW_PORT['D0']}")]}
    other = w.parallel_members(_cf.unit_chain(chain, "unit-2"), nodes, None, 0, hop1=True, first_only=True,
                               donor_key="u:unit-2")
    assert other == {0: [("X1", f"socket:{_DW_PORT['X1']}")]}                    # never in another unit's list
    assert w.parallel_members(chain, nodes, None, 0, hop1=False) == {}          # nor in the shared hops 2..N
    # another unit eligible DONOR_RELEASE_S -> released
    run.health["unit-2"].kill = False
    run.health["unit-2"].ok = True
    w.units._donor_tick(run)
    world.clock.tick(_RELEASE + 0.5)
    w.units._donor_tick(run)
    assert w._donor_of(cid, "u:unit-1") is None
    assert world.log_has("reason=donor_release")
    # a unit eligible: never a donor
    world.clock.tick(_RELEASE * 3)
    w.units._donor_tick(run)
    assert w._donor_of(cid, "u:unit-1") is None


def _dw_front(world, cid="chain-2"):
    world.edit(cid, lambda c: c.update(unit={"id": "unit-1"}, subs=[{"id": "unit-2", "ref": "U2", "par_own": True,
                                                                      "hop": _px("U2")}]))
    run = _cu._Run(cid)
    run.order = ["unit-1", "unit-2"]
    run.health = {u: _cf.UnitHealth(u) for u in run.order}
    for h in run.health.values():
        h.kill = True
    main_unit = _cu._Unit("unit-1")
    main_unit.via = _DW_PORT["R1a"]
    run.units = {"unit-1": main_unit}
    return run


def test_dw_donor_front_units_release_needs_a_continuous_minute(donor_world):
    """(г) rule (1) "непрерывно": another unit eligible 40 s, a break, 40 s again - the donor stays; 60 s in a row -
    released."""
    world = donor_world
    w, cid = world.w, "chain-2"
    world.donor_up("chain-4")
    run = _dw_front(world)
    w.units._donor_tick(run)
    world.clock.tick(_HOLD + 0.5)
    w.units._donor_tick(run)
    assert w._donor_of(cid, "u:unit-1")["sid"] == "D0"
    other = run.health["unit-2"]
    other.kill, other.ok = False, True
    w.units._donor_tick(run)
    world.clock.tick(40)
    w.units._donor_tick(run)
    other.ok = False                                              # a break
    w.units._donor_tick(run)
    other.ok = True
    world.clock.tick(1)
    w.units._donor_tick(run)
    world.clock.tick(40)
    w.units._donor_tick(run)
    assert w._donor_of(cid, "u:unit-1") is not None
    world.clock.tick(_RELEASE - 40 + 0.5)
    w.units._donor_tick(run)
    assert w._donor_of(cid, "u:unit-1") is None and world.log_has("reason=donor_release")


def test_dw_donor_front_units_rotation(donor_world):
    """(г) rule (2): with the donor the main unit falls into its killswitch again and nothing is eligible for
    DONOR_HOLD_S -> the next donor, the main unit opened again; while it is only being probed (opened, not yet
    eligible) the donor stays."""
    world = donor_world
    w, cid = world.w, "chain-2"
    world.donor_up("chain-4", "chain-5")
    run = _dw_front(world)
    w.units._donor_tick(run)
    world.clock.tick(_HOLD + 0.5)
    w.units._donor_tick(run)
    main = run.health["unit-1"]
    assert w._donor_of(cid, "u:unit-1")["sid"] == "D0" and main.kill is False
    world.clock.tick(_RELEASE)                                    # opened, probed: never eligible - not the donor's
    w.units._donor_tick(run)                                      # fault yet
    assert w._donor_of(cid, "u:unit-1")["sid"] == "D0"
    main.kill = True                                              # the killswitch again, with the donor
    w.units._donor_tick(run)
    world.clock.tick(_HOLD - 1)
    w.units._donor_tick(run)
    assert w._donor_of(cid, "u:unit-1")["sid"] == "D0"
    world.clock.tick(1.5)
    w.units._donor_tick(run)
    d = w._donor_of(cid, "u:unit-1")
    assert d is not None and d["sid"] == "E0" and main.kill is False
    assert world.log_has("unit-1 opened with the donor E0 of hop 1")
    assert w._restart_why[cid].startswith("reason=donor_rotate: hop 1 (unit-1) D0 does not answer -> E0")


def test_dw_donor_goes_with_a_stopped_recipient(donor_world, monkeypatch):
    """A recipient no longer kept up (stopped by the step) / "Резервный узел 2" switched off gives its donor back
    (the proxy may be lent again); "parallel_nodes" off does not stop the main node's donor (it bypasses PAR_OFF)."""
    world = donor_world
    w = world.w
    world.edit("chain-3", lambda c: c["hops"].append(_px("U2")))          # Р2 with a hop 2
    world.donor_up("chain-4", "chain-5")
    for cid in ("chain-1", "chain-3"):
        _probe_level(world, cid, ["X"], (False,))
    world.clock.tick(_HOLD + 0.5)
    for cid in ("chain-1", "chain-3"):
        _probe_level(world, cid, ["X"], (False,))
    assert w._donor_of("chain-1", "1")["sid"] == "D1" and w._donor_of("chain-3", "1")["sid"] == "E1"
    assert w._donor_lent() == {"D1", "E1"}
    # "parallel_nodes" off: the main node keeps its donor, a level of its own without members still gets it
    world.settings[_cm.PARALLEL_NODES_KEY] = False
    w._donor_step(world.data)
    assert w._donor_of("chain-1", "1") is not None
    assert w.parallel_members(world.chain("chain-1"), world.host.node_list(), None, 0) == {1: [("D1", _url("D1"))]}
    assert w._donor_of("chain-3", "1") is None                         # Р2 is off with the common switch
    world.settings[_cm.PARALLEL_NODES_KEY] = True
    # "Резервный узел 2" switched off: its donor goes
    w._donor_step(world.data)
    _probe_level(world, "chain-3", ["X"], (False,))
    world.clock.tick(_HOLD + 0.5)
    _probe_level(world, "chain-3", ["X"], (False,))
    assert w._donor_of("chain-3", "1") is not None
    world.settings[_cm.RESERVE2_KEY] = {"enabled": False, "default_all": False}
    w._donor_step(world.data)
    assert w._donor_of("chain-3", "1") is None and world.log_has("цепочка не получает доноров); reason=donor_drop")
    for _ in range(3):
        _probe_level(world, "chain-3", ["X"], (False,))
        world.clock.tick(_RELEASE)
    assert w._donor_of("chain-3", "1") is None
    # the main node stopped by the step (not needed any more): its donor goes, D1 may be lent again
    monkeypatch.setattr(_cm, "needed", lambda data, apps: [])
    w.procs["chain-1"] = _Proc("chain-1")
    w.step()
    assert w._donor_of("chain-1", "1") is None and "D1" not in w._donor_lent()
    assert world.log_has("chain-1: donor hop 2: D1 from chain-4 left (цепочка остановлена); reason=donor_drop")


def test_dw_donor_rotation(donor_world):
    """Rule (2): the donor dead too for DONOR_HOLD_S while the rest is dead -> it is bad for DONOR_BAD_S, the next
    one at once (reason=donor_rotate); after DONOR_BAD_S the first one may come back."""
    world = donor_world
    w, cid = world.w, "chain-1"
    world.donor_up("chain-4", "chain-5")
    for c in ("chain-4", "chain-5"):                                     # only hops 2 are sources here
        w.chain_state[c]["hops"] = [None, True]
    _probe_level(world, cid, ["M1"], (False,))
    world.clock.tick(_HOLD + 0.5)
    _probe_level(world, cid, ["M1"], (False,))
    assert w._donor_of(cid, "1")["sid"] == "D1"
    _probe_level(world, cid, ["M1", "D1"], (False, False))
    world.clock.tick(_HOLD - 1)
    _probe_level(world, cid, ["M1", "D1"], (False, False))
    assert w._donor_of(cid, "1")["sid"] == "D1"
    world.clock.tick(1.5)
    _probe_level(world, cid, ["M1", "D1"], (False, False))
    d = w._donor_of(cid, "1")
    assert d is not None and d["sid"] == "E1" and d["from"] == "chain-5"
    assert world.log_has("chain-1: donor hop 2: D1 from chain-4 left (донор не отвечает); reason=donor_rotate")
    assert w._restart_why[cid].startswith("reason=donor_rotate: hop 2 D1") and "E1" in w._restart_why[cid]
    assert "D1" in w._donor_bad[(cid, "1")]
    # E1 dead too: no other donor -> none, D1 still bad
    _probe_level(world, cid, ["M1", "E1"], (False, False))
    world.clock.tick(_HOLD + 0.5)
    _probe_level(world, cid, ["M1", "E1"], (False, False))
    assert w._donor_of(cid, "1") is None
    assert w._restart_why[cid].startswith("reason=donor_rotate: hop 2 E1")
    world.clock.tick(_HOLD + 0.5)
    _probe_level(world, cid, ["M1"], (False,))
    assert w._donor_of(cid, "1") is None                                  # both bad within DONOR_BAD_S
    world.clock.tick(_BAD)
    _probe_level(world, cid, ["M1"], (False,))
    world.clock.tick(_HOLD + 0.5)
    _probe_level(world, cid, ["M1"], (False,))
    assert w._donor_of(cid, "1")["sid"] == "D1"


def test_dw_donor_dropped_by_switch_and_hops(donor_world):
    """Rule (5) "donor_nodes" false - every donor goes (donor_drop), none is given; rule (4) the recipient's hops
    changed (_hops_key) - every donor goes; rule (3) donor_problem - dropped at once."""
    world = donor_world
    w, cid = world.w, "chain-1"
    world.donor_up("chain-4")

    def give():
        _probe_level(world, cid, ["M1"], (False,))
        world.clock.tick(_HOLD + 0.5)
        _probe_level(world, cid, ["M1"], (False,))
        assert w._donor_of(cid, "1") is not None
    give()
    world.settings[_cm.DONOR_KEY] = False
    w._donor_step(world.data)
    assert w._donor_of(cid, "1") is None and "donor" not in w.chain_state[cid]
    assert world.log_has("выключен «Донор прокси вне очереди»); reason=donor_drop")
    assert w._restart_why[cid].startswith("reason=donor_drop")
    for _ in range(3):
        _probe_level(world, cid, ["M1"], (False,))
        world.clock.tick(_RELEASE)
    assert w._donor_of(cid, "1") is None
    world.settings[_cm.DONOR_KEY] = True
    w._donor_step(world.data)
    give()
    # the switch at the keep of the chain (between steps)
    world.settings[_cm.DONOR_KEY] = False
    w._donor_sync(cid, world.chain(cid))
    assert w._donor_of(cid, "1") is None
    world.settings[_cm.DONOR_KEY] = True
    give()
    # rule (4): the hops changed
    w._donor_sync(cid, world.chain(cid))
    assert w._donor_of(cid, "1") is not None                              # the same hops: kept
    world.edit(cid, lambda c: c["hops"][1].__setitem__("ref", "X1"))
    w._donor_sync(cid, world.chain(cid))
    assert w._donor_of(cid, "1") is None
    assert world.log_has("звенья цепочки изменились); reason=donor_drop")
    # rule (3): donor_problem not empty (the donor's node rides a chain) - dropped at once in parallel_members
    world.edit(cid, lambda c: c["hops"][1].__setitem__("ref", "M1"))
    w._step_data = world.data
    give()
    nodes = world.host.node_list()
    assert w.parallel_members(world.chain(cid), nodes, None, 0) == {1: [("D1", _url("D1"))]}
    for n in nodes:
        if n["sid"] == "D1":
            n["chain_bridge"] = {"chain": "chain-6", "name": "Обычная", "port": 1955}
    assert _cm.donor_problem(world.chain(cid), 1, "D1", nodes, None, world.data)
    assert w.parallel_members(world.chain(cid), nodes, None, 0) == {}
    assert w._donor_of(cid, "1") is None and world.log_has("reason=donor_drop")
    # a chain gone: its donors and timers go
    give()
    gone = copy.deepcopy(world.data)
    gone["chains"] = [c for c in gone["chains"] if c["id"] != cid]
    w._donor_step(gone)
    assert w._donor_of(cid, "1") is None and not [k for k in w._dead_since if k[0] == cid]


def test_dw_donor_only_for_main_and_reserve_chains(donor_world):
    """An ordinary chain never gets a donor (dead for minutes); Р1 / Р2 / the main node do."""
    world = donor_world
    w = world.w
    world.donor_up("chain-4")
    for cid in ("chain-6", "chain-5"):
        for _ in range(5):
            _probe_level(world, cid, ["X"], (False,))
            world.clock.tick(_RELEASE)
        assert w._donor_of(cid, "1") is None and not w.donors_of(cid)
        assert not w._donor_cap(cid)
    assert not _cm.donor_recipient(world.chain("chain-6"))
    for cid in ("chain-1", "chain-2", "chain-3"):
        assert _cm.donor_recipient(world.chain(cid))
    # Р2 (level 0 of a one-hop chain, a member) gets one
    _probe_level(world, "chain-3", ["R2a"], (False,))
    ports = {0: [("R2a", 47000), ("X1", 47001)]}
    w._probe_many = lambda ps, timeout=None: {int(p): (False, None) for p in ps}
    w._probe_parallel("chain-3", ports)
    world.clock.tick(_HOLD + 0.5)
    w._probe_parallel("chain-3", ports)
    d = w._donor_of("chain-3", "0")
    assert d is not None and d["sid"] == "D0" and d["mode"] == "member"


def test_dw_ladder_donor_last_and_cap():
    """chain_runtime._add_levels: the own proxy, reserves 1..3 and the donor (member 4) - the donor is the last step
    of the ladder before the fallback to the own proxy; more than 9 members of a level - AssertionError."""
    chain = {"port": 1888, "hops": [{"kind": "proxy", "ref": "a"}, {"kind": "proxy", "ref": "b"}]}
    u = "socks://127.0.0.1:47102"
    members = [(u, 31), ("socket:1901", 32), ("socket:1902", 33), (u, 34)]
    cfg = _crt.build_chain_config(chain, 47101, [u], [1, 2], parallel={1: {"probe": 30, "members": members}})
    bal = {b["tag"]: b for b in cfg["routing"]["balancers"]}
    assert [bal[f"lvl-2-{r}" if r else "lvl-2"]["selector"] for r in range(5)] == \
        [["hop2p0"], ["hop2p1"], ["hop2p2"], ["hop2p3"], ["hop2p4"]]
    assert bal["lvl-2-3"]["fallbackTag"] == "lvl-2-4" and bal["lvl-2-4"]["fallbackTag"] == "hop2p0"
    nine = [(u, 40 + j) for j in range(9)]
    _crt.build_chain_config(chain, 47101, [u], [1, 2], parallel={1: {"probe": 30, "members": nine}})
    with pytest.raises(AssertionError):
        _crt.build_chain_config(chain, 47101, [u], [1, 2],
                                parallel={1: {"probe": 30, "members": nine + [(u, 49)]}})


__all__ = [n for n in list(globals()) if n.startswith("test_dw_") or n == "donor_world"]
