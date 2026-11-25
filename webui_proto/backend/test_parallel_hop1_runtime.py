"""Unit tests for hop-1 Parallel Main Node (`parallel_main` on ordinary 1-hop / multi-hop / sub-chain chains).

Covers:
- vless2socks.chain_runtime.build_chain_config / _add_levels with `parallel_main: True` on level 1
- mods.chains.chains_watcher.Watcher.parallel_members, _keep_up, signature, and _probe_parallel
- mods.chains.chains_units.Units on ordinary sub-chain chains vs node-mode On-Bridge chains

No network, no xray, no live settings.json / instances.json / IPC 10199.
"""

from __future__ import annotations

import copy
import itertools
import sys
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
from vless2socks import chain_runtime as _crt  # noqa: E402


_VLESS_2 = "vless://11111111-2222-3333-4444-555555555555@203.0.113.2:443?encryption=none&type=tcp#Hop2"


def _node(sid: str, port: int, idx: int, proto: str = "vless", running: bool = True, bridge: bool = False) -> dict:
    return {
        "sid": sid,
        "name": sid,
        "proto": proto,
        "port": port,
        "running": running,
        "bridge": bridge,
        "host": f"203.0.113.{idx}",
        "flag": "",
        "country": "DE",
    }


def _url_for(sid: str, nodes: list[dict]) -> str:
    n = next(x for x in nodes if x["sid"] == sid)
    return f"vless://11111111-2222-3333-4444-555555555555@{n['host']}:443?encryption=none&type=tcp#{sid}"


class _Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = float(t)

    def __call__(self) -> float:
        return self.t

    def tick(self, s: float) -> None:
        self.t += float(s)


class _Host:
    def __init__(self, nodes: list[dict]) -> None:
        self.nodes = nodes
        self.calls: list = []

    def node_list(self):
        return [dict(n) for n in self.nodes]

    def node_conf(self, sid: str):
        if any(n["sid"] == sid for n in self.nodes):
            return {"ok": True, "url": _url_for(sid, self.nodes)}
        return {"ok": False}

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)

        def _call(*a, **kw):
            self.calls.append((name, a, kw))
            return {"ok": True}

        return _call


class _Proc:
    def __init__(self, cid: str) -> None:
        self.cid = cid
        self.up = True
        self.config = None

    def start(self, config: dict) -> None:
        self.config = config
        self.up = True

    def running(self) -> bool:
        return self.up

    def stop(self) -> None:
        self.up = False


class _Rt:
    ChainError = _crt.ChainError

    def __init__(self) -> None:
        self._ports = itertools.count(41000)
        self.alive = lambda port: True
        self.ms_of = lambda port: 35
        self.configs: list[dict] = []
        self.sig_kw: list[dict] = []
        self.procs: dict[str, _Proc] = {}

    def __getattr__(self, name: str):
        return getattr(_crt, name)

    def free_port(self) -> int:
        return next(self._ports)

    def signature(self, *a, **kw):
        self.sig_kw.append(dict(kw))
        return _crt.signature(*a, **kw)

    def build_chain_config(self, *a, **kw):
        cfg = _crt.build_chain_config(*a, **kw)
        self.configs.append(cfg)
        return cfg

    def ChainProcess(self, cid: str, _dir: Path):  # noqa: N802
        p = _Proc(cid)
        self.procs[cid] = p
        return p

    def probe(self, port: int, _t: float, hosts=()):
        ok = bool(self.alive(int(port)))
        return ok, (int(self.ms_of(int(port))) if ok else None)

    def exit_ip(self, _port: int):
        return {"ip": "203.0.113.99", "country": "DE", "flag": ""}


def _patch_settings(monkeypatch, *, systun_on=True, systun_port=1888, parallel_nodes=True, default_all=False):
    monkeypatch.setattr(_cm, "system_tun_on", lambda get=None: bool(systun_on))
    monkeypatch.setattr(_cm, "system_tun_port", lambda get=None: int(systun_port))
    monkeypatch.setattr(_cm, "parallel_nodes_enabled", lambda get=None: bool(parallel_nodes))
    monkeypatch.setattr(_cm, "reserve_pool_settings",
                        lambda get=None, raw=None: {"nodes": [], "auto": False, "default_all": bool(default_all)})
    monkeypatch.setattr(_cm, "reserve_settings",
                        lambda slot, get=None: {"enabled": bool(parallel_nodes) if slot == 1 else False,
                                                "stored": bool(parallel_nodes) if slot == 1 else False,
                                                "default_all": bool(default_all) if slot == 1 else False})
    monkeypatch.setattr(_cm, "donor_enabled", lambda get=None: False)
    monkeypatch.setattr(_cm, "lean_reserve", lambda get=None: None)
    monkeypatch.setattr(_cm, "parallel_main_default", lambda get=None: False)


# ── 1. chain_runtime.build_chain_config / _add_levels ──


def test_build_chain_config_parallel_main_with_reserve_1hop():
    chain = {"id": "chain-37", "port": 1937, "hops": [{"kind": "proxy", "ref": "P1"}]}
    cfg = _crt.build_chain_config(
        chain,
        hop1_port=1081,
        urls=[],
        probe_ports=[30001],
        parallel={
            0: {
                "probe": 31000,
                "members": [("socket:1888", 31001), ("socket:1914", 31002)],
                "parallel_main": True,
            }
        },
    )

    out_by_tag = {o["tag"]: o for o in cfg["outbounds"]}
    in_by_tag = {i["tag"]: i for i in cfg["inbounds"]}
    bal_by_tag = {b["tag"]: b for b in cfg["routing"]["balancers"]}

    # hop1p0 = own proxy (:1081), hop1p1 = Main Node (:1888), hop1p2 = reserve (:1914)
    assert out_by_tag["hop1p0"]["settings"]["servers"][0]["port"] == 1081
    assert out_by_tag["hop1p1"]["settings"]["servers"][0]["port"] == 1888
    assert out_by_tag["hop1p2"]["settings"]["servers"][0]["port"] == 1914

    # hop1 loopback wires into lvl-1, and chain-in routes to hop1
    assert out_by_tag["hop1"] == {"tag": "hop1", "protocol": "loopback", "settings": {"inboundTag": "lvl-1"}}
    assert any(r.get("inboundTag") == ["chain-in", "chain-http"] and r.get("outboundTag") == "hop1"
               for r in cfg["routing"]["rules"])

    # lvl-1 roundRobin over ["hop1p0", "hop1p1"] with fallbackTag -> lvl-1-2
    assert set(bal_by_tag) == {"lvl-1", "lvl-1-2"}
    assert bal_by_tag["lvl-1"] == {
        "tag": "lvl-1",
        "selector": ["hop1p0", "hop1p1"],
        "strategy": {"type": "roundRobin"},
        "fallbackTag": "lvl-1-2",
    }
    assert out_by_tag["lvl-1-2"] == {"tag": "lvl-1-2", "protocol": "loopback", "settings": {"inboundTag": "lvl-1-2"}}
    assert bal_by_tag["lvl-1-2"] == {
        "tag": "lvl-1-2",
        "selector": ["hop1p2"],
        "strategy": {"type": _crt.PAR_STRATEGY},
        "fallbackTag": "hop1p0",
    }
    assert "lvl-1-1" not in bal_by_tag
    assert "lvl-1-1" not in out_by_tag

    # Independent probe inbounds par-1-0, par-1-1, par-1-2 work normally
    assert in_by_tag["par-1-0"]["port"] == 31000
    assert in_by_tag["par-1-1"]["port"] == 31001
    assert in_by_tag["par-1-2"]["port"] == 31002
    rules_by_in = {tuple(r.get("inboundTag") or []): r for r in cfg["routing"]["rules"]}
    assert rules_by_in[("par-1-0",)]["outboundTag"] == "hop1p0"
    assert rules_by_in[("par-1-1",)]["outboundTag"] == "hop1p1"
    assert rules_by_in[("par-1-2",)]["outboundTag"] == "hop1p2"
    assert rules_by_in[("lvl-1",)]["balancerTag"] == "lvl-1"
    assert rules_by_in[("lvl-1-2",)]["balancerTag"] == "lvl-1-2"
    assert cfg["observatory"]["subjectSelector"] == ["hop1p"]


def test_build_chain_config_parallel_main_no_reserves_and_2hop():
    # 1-hop with ONLY Main Node (m == 1) -> fallbackTag is hop1p0, no lvl-1-2 loopback
    chain1 = {"id": "chain-37", "port": 1937, "hops": [{"kind": "proxy", "ref": "P1"}]}
    cfg1 = _crt.build_chain_config(
        chain1,
        hop1_port=1081,
        urls=[],
        probe_ports=[30001],
        parallel={0: {"probe": 31000, "members": [("socket:1888", 31001)], "parallel_main": True}},
    )
    bals1 = cfg1["routing"]["balancers"]
    assert bals1 == [{
        "tag": "lvl-1",
        "selector": ["hop1p0", "hop1p1"],
        "strategy": {"type": "roundRobin"},
        "fallbackTag": "hop1p0",
    }]
    assert all(o["tag"] != "lvl-1-2" for o in cfg1["outbounds"])

    # 2-hop VLESS -> VLESS: hop2 dials through hop1 (loopback -> lvl-1)
    chain2 = {"id": "chain-38", "port": 1938, "hops": [{"kind": "proxy", "ref": "P1"}, {"kind": "proxy", "ref": "P2"}]}
    cfg2 = _crt.build_chain_config(
        chain2,
        hop1_port=1081,
        urls=[_VLESS_2],
        probe_ports=[30001, 30002],
        parallel={
            0: {
                "probe": 31000,
                "members": [("socket:1888", 31001), ("socket:1914", 31002), ("socket:1915", 31003)],
                "parallel_main": True,
            }
        },
    )
    out2 = {o["tag"]: o for o in cfg2["outbounds"]}
    bal2 = {b["tag"]: b for b in cfg2["routing"]["balancers"]}
    assert out2["hop1"] == {"tag": "hop1", "protocol": "loopback", "settings": {"inboundTag": "lvl-1"}}
    assert out2["hop2"]["streamSettings"]["sockopt"]["dialerProxy"] == "hop1"
    assert bal2["lvl-1"]["selector"] == ["hop1p0", "hop1p1"]
    assert bal2["lvl-1"]["strategy"] == {"type": "roundRobin"}
    assert bal2["lvl-1"]["fallbackTag"] == "lvl-1-2"
    assert bal2["lvl-1-2"]["selector"] == ["hop1p2"]
    assert bal2["lvl-1-2"]["fallbackTag"] == "lvl-1-3"
    assert bal2["lvl-1-3"]["selector"] == ["hop1p3"]
    assert bal2["lvl-1-3"]["fallbackTag"] == "hop1p0"


def test_build_chain_config_without_parallel_main_unchanged():
    chain = {"id": "chain-39", "port": 1939, "hops": [{"kind": "proxy", "ref": "P1"}]}
    cfg = _crt.build_chain_config(
        chain,
        hop1_port=1081,
        urls=[],
        probe_ports=[30001],
        parallel={0: {"probe": 31000, "members": [("socket:1914", 31001)]}},
    )
    bals = {b["tag"]: b for b in cfg["routing"]["balancers"]}
    assert bals["lvl-1"] == {
        "tag": "lvl-1",
        "selector": ["hop1p0"],
        "strategy": {"type": _crt.PAR_STRATEGY},
        "fallbackTag": "lvl-1-1",
    }
    assert bals["lvl-1-1"] == {
        "tag": "lvl-1-1",
        "selector": ["hop1p1"],
        "strategy": {"type": _crt.PAR_STRATEGY},
        "fallbackTag": "hop1p0",
    }


# ── 2. Watcher.parallel_members & _keep_up & _probe_parallel ──


def _make_watcher(data: dict, nodes: list[dict], tmp_path: Path, rt: _Rt | None = None,
                  clock: _Clock | None = None, systun_port: int = 1888):
    store = {"data": copy.deepcopy(data), "state": {}}
    rt = rt or _Rt()
    clock = clock or _Clock()
    w = _cw.Watcher(
        host=_Host(nodes),
        load=lambda: copy.deepcopy(store["data"]),
        load_apps=lambda: {},
        rt=rt,
        runtime_dir=lambda: tmp_path,
        save=lambda d: store.__setitem__("data", copy.deepcopy(d)),
        save_state=lambda s: store.__setitem__("state", copy.deepcopy(s)),
        load_state=lambda: copy.deepcopy(store["state"]),
        notify=lambda *_a: None,
        clock=clock,
        now_text=lambda: "2026-11-25T12:00:00",
        port_free=lambda _p: True,
        sleep=lambda _s: None,
        units={"threads": False},
        parallel=False,
        system_tun_port=lambda: systun_port,
    )
    return w, store, rt, clock


def test_watcher_parallel_members_ordinary_even_when_parallel_nodes_off(monkeypatch, tmp_path):
    _patch_settings(monkeypatch, systun_on=True, systun_port=1888, parallel_nodes=False)
    nodes = [_node("M0", 21001, 1), _node("P1", 21002, 2), _node("P2", 21003, 3), _node("R1", 21004, 4)]
    data = {
        "version": 1,
        "counter": 3,
        "chains": [
            {"id": "chain-1", "name": "Главный узел", "service": "system_tun", "auto": True, "port": 1888,
             "hops": [{"kind": "proxy", "ref": "M0"}]},
            {"id": "chain-2", "name": "Обычная 1-hop", "auto": True, "port": 1937, "parallel_main": True,
             "hops": [{"kind": "proxy", "ref": "P1"}]},
            {"id": "chain-3", "name": "On-Bridge", "service": "on_bridge", "node": "P2", "node_hop": 1,
             "exit_node": True, "auto": True, "port": 1938, "parallel_main": True,
             "hops": [{"kind": "proxy", "ref": "P1"}, {"kind": "proxy", "ref": "P2"}]},
        ],
    }
    w, _store, _rt, _clock = _make_watcher(data, nodes, tmp_path)

    # Ordinary chain (ni=0) gets @main FIRST even though parallel_nodes=False and hop has no reserves
    par_ord = w.parallel_members(data["chains"][1], nodes, {}, ni=0)
    assert par_ord == {0: [("@main", "socket:1888")]}

    # Node-mode chain (ni=1) does NOT get @main (keeps using chain_front.py)
    par_node = w.parallel_members(data["chains"][2], nodes, {}, ni=1)
    assert par_node == {}

    # Main Node itself never gets @main
    par_main = w.parallel_members(data["chains"][0], nodes, {}, ni=0)
    assert par_main == {}

    # System TUN OFF -> no @main
    _patch_settings(monkeypatch, systun_on=False, systun_port=1888, parallel_nodes=False)
    assert w.parallel_members(data["chains"][1], nodes, {}, ni=0) == {}


def test_watcher_parallel_members_prepends_main_before_reserves_and_blocks_cycle(monkeypatch, tmp_path):
    _patch_settings(monkeypatch, systun_on=True, systun_port=1888, parallel_nodes=True)
    nodes = [_node("M0", 21001, 1), _node("P1", 21002, 2), _node("R1", 21004, 4), _node("P_RSV", 21005, 5)]
    data = {
        "version": 1,
        "counter": 3,
        "chains": [
            {"id": "chain-1", "name": "Главный узел", "service": "system_tun", "auto": True, "port": 1888,
             "hops": [{"kind": "proxy", "ref": "M0", "parallel": ["@reserve"]}]},
            {"id": "chain-2", "name": "Резервный узел", "reserve_node": True, "auto": True, "port": 1901,
             "parallel_main": True, "hops": [{"kind": "proxy", "ref": "R1"}]},
            {"id": "chain-3", "name": "С резервом", "auto": True, "port": 1937, "parallel_main": True,
             "hops": [{"kind": "proxy", "ref": "P1", "parallel": ["P_RSV", "@reserve"]}]},
        ],
    }
    w, _store, _rt, _clock = _make_watcher(data, nodes, tmp_path)
    w._step_data = data
    w.reserve_rc = data["chains"][1]
    w.reserve_rcs = {1: data["chains"][1]}

    # Ordinary chain with reserves: @main is FIRST, then own reserve and @reserve
    par3 = w.parallel_members(data["chains"][2], nodes, {}, ni=0)
    assert par3[0] == [("@main", "socket:1888"), ("P_RSV", "socket:21005"), ("@reserve", "socket:1901")]

    # Reserve chain R1 when Main Node holds @reserve -> cycle blocked by _main_reach_problem!
    par2 = w.parallel_members(data["chains"][1], nodes, {}, ni=0)
    assert par2 == {}


def test_watcher_step_and_probe_parallel_ordinary_chain(monkeypatch, tmp_path):
    _patch_settings(monkeypatch, systun_on=True, systun_port=1888, parallel_nodes=True)
    nodes = [_node("M0", 21001, 1), _node("P1", 21002, 2), _node("P2", 21003, 3), _node("P_RSV", 21005, 5)]
    data = {
        "version": 1,
        "counter": 2,
        "chains": [
            {"id": "chain-1", "name": "Главный узел", "service": "system_tun", "auto": True, "port": 1888,
             "hops": [{"kind": "proxy", "ref": "M0"}]},
            {"id": "chain-37", "name": "Обычная 2-hop", "auto": True, "port": 1937, "parallel_main": True,
             "hops": [{"kind": "proxy", "ref": "P1", "parallel": ["P_RSV"]}, {"kind": "proxy", "ref": "P2"}]},
        ],
    }
    w, store, rt, _clock = _make_watcher(data, nodes, tmp_path)
    assert w.step() == "done"

    # Config for chain-37 has lvl-1 roundRobin over hop1p0 & hop1p1 with fallback to lvl-1-2
    cfg37 = rt.procs["chain-37"].config
    bals = {b["tag"]: b for b in cfg37["routing"]["balancers"]}
    assert bals["lvl-1"] == {
        "tag": "lvl-1",
        "selector": ["hop1p0", "hop1p1"],
        "strategy": {"type": "roundRobin"},
        "fallbackTag": "lvl-1-2",
    }
    assert bals["lvl-1-2"]["selector"] == ["hop1p2"]

    # Signature included "0:main:@main:socket:1888"
    assert any("0:main:@main:socket:1888" in (kw.get("parallel_urls") or []) for kw in rt.sig_kw)

    # Probe results when BOTH hop1p0 and @main are alive
    st = w.state_of("chain-37")
    par0 = st["par"]["0"]
    assert [r["sid"] for r in par0] == ["P1", "@main", "P_RSV"]
    assert par0[1]["main_parallel"] is True
    assert [r["active"] for r in par0] == [True, True, False]
    assert st["parallel"] == {
        "main": {"alive": True, "ms": 35, "port": 1888, "in_front": True, "off": None},
        "bridge": {"alive": True, "ms": 35, "unit_id": None},
    }

    # If hop1p0 dies while @main is alive -> only @main active, reserve stays inactive
    p_own, p_main, p_rsv = [p for _s, p in w.par_ports["chain-37"][0]]
    rt.alive = lambda port: port != p_own
    w._probe_parallel("chain-37")
    st2 = w.state_of("chain-37")
    assert [r["active"] for r in st2["par"]["0"]] == [False, True, False]
    assert st2["parallel"]["main"]["alive"] is True
    assert st2["parallel"]["bridge"]["alive"] is False

    # If BOTH hop1p0 and @main die -> reserve becomes active
    rt.alive = lambda port: port == p_rsv
    w._probe_parallel("chain-37")
    st3 = w.state_of("chain-37")
    assert [r["active"] for r in st3["par"]["0"]] == [False, False, True]
    assert st3["parallel"]["main"]["alive"] is False
    assert st3["parallel"]["bridge"]["alive"] is False

    # Turning parallel_main OFF changes signature and restarts chain cleanly without @main
    rt.alive = lambda _port: True
    store["data"]["chains"][1]["parallel_main"] = False
    old_sig = w.sigs["chain-37"]
    assert w.step() == "done"
    assert w.sigs["chain-37"] != old_sig
    cfg37_off = rt.procs["chain-37"].config
    bals_off = {b["tag"]: b for b in cfg37_off["routing"]["balancers"]}
    assert bals_off["lvl-1"]["selector"] == ["hop1p0"]
    assert bals_off["lvl-1"]["strategy"] == {"type": _crt.PAR_STRATEGY}
    assert "parallel" not in w.state_of("chain-37")


# ── 3. chains_units.py: ordinary chain with sub-chains vs node-mode On-Bridge ──


def test_units_ordinary_subchain_parallel_main_and_publish(monkeypatch, tmp_path):
    _patch_settings(monkeypatch, systun_on=True, systun_port=1888, parallel_nodes=False)
    nodes = [_node("M0", 21001, 1), _node("U1", 21002, 2), _node("U2", 21003, 3), _node("P2", 21004, 4)]
    data = {
        "version": 1,
        "counter": 2,
        "chains": [
            {"id": "chain-1", "name": "Главный узел", "service": "system_tun", "auto": True, "port": 1888,
             "hops": [{"kind": "proxy", "ref": "M0"}]},
            {
                "id": "chain-40",
                "name": "Обычная с сабцепочкой",
                "auto": True,
                "port": 1940,
                "parallel_main": True,
                "hops": [{"kind": "proxy", "ref": "U1"}, {"kind": "proxy", "ref": "P2"}],
                "unit": {"id": "unit-1", "port": 1941, "bridge_port": 0},
                "subs": [{"id": "unit-2", "ref": "U2", "port": 1942, "bridge_port": 0,
                          "hop": {"kind": "proxy", "ref": "U2"}, "par_own": True}],
            },
        ],
    }
    w, _store, rt, _clock = _make_watcher(data, nodes, tmp_path)
    w._step_data = data
    chain = data["chains"][1]

    # keep() starts both units with parallel_main=True on hop 1, while front stays non-parallel (not node mode)
    w.units.keep(data, chain, nodes, {})
    run = w.units.runs["chain-40"]
    assert run.parallel is False
    assert run.bridge == 0
    assert run.build["par1"]["unit-1"] == [("@main", "socket:1888")]
    assert run.build["par1"]["unit-2"] == [("@main", "socket:1888")]

    for uid in ("unit-1", "unit-2"):
        u = run.units[uid]
        bals = {b["tag"]: b for b in u.config["routing"]["balancers"]}
        assert bals["lvl-1"] == {
            "tag": "lvl-1",
            "selector": ["hop1p0", "hop1p1"],
            "strategy": {"type": "roundRobin"},
            "fallbackTag": "hop1p0",
        }

    # Probe active unit's par_ports directly (simulating _probe_parallel thread completion) and re-publish
    act_uid = run.active
    w._probe_parallel("chain-40", run.units[act_uid].par_ports, unit=act_uid)
    w.units._publish(run, store=True)
    st = w.state_of("chain-40")
    assert st["parallel"] == {
        "main": {"alive": True, "ms": 35, "port": 1888, "in_front": True, "off": None},
        "bridge": {"alive": True, "ms": 35, "unit_id": act_uid},
    }


def test_units_node_mode_preserves_chain_front_parallel_main(monkeypatch, tmp_path):
    _patch_settings(monkeypatch, systun_on=True, systun_port=1888, parallel_nodes=False)
    nodes = [_node("M0", 21001, 1), _node("B1", 21002, 2, bridge=True), _node("EXIT", 21003, 3)]
    data = {
        "version": 1,
        "counter": 2,
        "chains": [
            {"id": "chain-1", "name": "Главный узел", "service": "system_tun", "auto": True, "port": 1888,
             "hops": [{"kind": "proxy", "ref": "M0"}]},
            {
                "id": "chain-50",
                "name": "On-Bridge · EXIT",
                "service": "on_bridge",
                "node": "EXIT",
                "node_hop": 1,
                "exit_node": True,
                "auto": True,
                "port": 1950,
                "bridge_port": 2005,
                "parallel_main": True,
                "hops": [
                    {"kind": "proxy", "ref": "B1", "auto": True, "pool": ["B1"], "pool_source": "bridge"},
                    {"kind": "proxy", "ref": "EXIT"},
                ],
                "unit": {"id": "unit-1", "port": 1951, "bridge_port": 2006},
            },
        ],
    }
    w, _store, _rt, _clock = _make_watcher(data, nodes, tmp_path)
    w._step_data = data
    chain = data["chains"][1]

    w.units.keep(data, chain, nodes, {})
    run = w.units.runs["chain-50"]
    # Node mode keeps existing chain_front parallel_main behavior: run.parallel=True, no @main in unit par1
    assert run.parallel is True
    assert run.par_main_port == 1888
    assert run.build["par1"] == {}
    assert "balancers" not in run.units["unit-1"].config["routing"]
