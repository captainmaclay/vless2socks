"""Unit tests for Bridgeless On-Bridge chains (chains_model, chains_failover, chains_watcher)."""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_MOD_CHAINS = _ROOT / "mods" / "chains"
for _p in (str(_ROOT), str(_MOD_CHAINS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import chains_failover
import chains_model as cm
import chains_watcher
from vless2socks import chain_runtime


def _isolate(monkeypatch, *, systun_on: bool = True, systun_port: int = 1888,
             par_default: bool = False, rsv1_on: bool = True, rsv2_on: bool = True) -> None:
    """Prevent tests from ever touching live settings.json / watcher_backoff.json."""
    monkeypatch.setattr(cm, "system_tun_on", lambda get=None: systun_on)
    monkeypatch.setattr(cm, "system_tun_port", lambda get=None: systun_port)
    monkeypatch.setattr(cm, "parallel_main_default", lambda get=None: par_default)
    monkeypatch.setattr(cm, "parallel_nodes_enabled", lambda get=None: rsv1_on)
    monkeypatch.setattr(cm, "reserve_pool_settings", lambda get=None, raw=None: {
        "nodes": [], "auto": False, "default_all": False,
    })
    monkeypatch.setattr(cm, "geo_block_on", lambda get=None: False)
    monkeypatch.setattr(cm, "watcher_hold", lambda sid, now=None: "")

    def _rsv_settings(slot: int, get=None):
        if slot == 1:
            return {"enabled": rsv1_on, "stored": rsv1_on, "default_all": False}
        if slot == 2:
            return {"enabled": rsv1_on and rsv2_on, "stored": rsv2_on, "default_all": False}
        raise ValueError(slot)

    monkeypatch.setattr(cm, "reserve_settings", _rsv_settings)


def _sample_nodes() -> list[dict]:
    return [
        {"sid": "Bridge-1", "name": "Bridge One", "proto": "vless", "port": 1101,
         "running": True, "bridge": True, "healthy": True, "country": "NL"},
        {"sid": "Bridge-2", "name": "Bridge Two", "proto": "vless", "port": 1102,
         "running": True, "bridge": True, "healthy": True, "country": "DE"},
        {"sid": "WorkProxy", "name": "WorkProxy", "proto": "wireguard", "port": 1030,
         "running": True, "bridge": False, "work_proxy": True, "country": "NL"},
        {"sid": "MainVless", "name": "Main Direct", "proto": "vless", "port": 1201,
         "running": True, "bridge": False, "country": "NL"},
    ]


def _make_data(*, tun_bypass: bool = False, parallel_main=None, parallel=None,
               with_subs: bool = False, bridge_src: str = "", sets=None,
               with_reserves: bool = True) -> dict:
    h0: dict = {
        "id": "hop-1",
        "kind": "proxy",
        "ref": "Bridge-1",
        "auto": True,
        "pool": ["Bridge-1", "Bridge-2"],
        "pool_source": cm.POOL_BRIDGE,
        "pool_exclude": ["Bridge-X"],
        "pref": "Bridge-1",
    }
    if bridge_src == cm.BRIDGE_SRC_SETS:
        h0["bridge_src"] = cm.BRIDGE_SRC_SETS
        h0["sets"] = list(sets or ["set-1"])
        h0["set"] = h0["sets"][0]
    if parallel:
        h0["parallel"] = list(parallel)

    svc: dict = {
        "id": "chain-4",
        "name": "On-Bridge · WorkProxy",
        "named": True,
        "auto": True,
        "port": 1904,
        "owner": "",
        "hops": [h0, {"id": "hop-2", "kind": "proxy", "ref": "WorkProxy"}],
        "exit_node": True,
        "node_hop": 1,
        "bridge_port": 2004,
        "service": cm.SERVICE_ONBRIDGE,
        "node": "WorkProxy",
    }
    if tun_bypass:
        svc["tun_bypass"] = True
    if parallel_main is not None:
        svc["parallel_main"] = parallel_main
    if with_subs:
        svc["unit"] = {"id": "unit-1", "port": 1920, "bridge_port": 2020}
        svc["subs"] = [{
            "id": "unit-2", "ref": "Bridge-2", "port": 1921, "bridge_port": 2021,
            "hop": {"kind": "proxy", "ref": "Bridge-2", "auto": True, "pool": ["Bridge-2"],
                    "pool_source": cm.POOL_BRIDGE, "pool_exclude": [], "pref": ""},
            "par_own": True,
        }]
        svc["failover"] = "standard"

    main_chain = {
        "id": "chain-1",
        "name": cm.SYSTEM_TUN_NAME,
        "named": True,
        "auto": True,
        "port": 1888,
        "owner": "",
        "hops": [{"kind": "proxy", "ref": "MainVless", "auto": True, "pool": ["MainVless"]}],
        "exit_node": False,
        "node_hop": 0,
        "bridge_port": 0,
        "service": cm.SERVICE_SYSTEM_TUN,
    }
    chains = [main_chain]
    if with_reserves:
        chains.append({
            "id": "chain-2",
            "name": cm.RESERVE_CHAIN_NAME,
            "named": True,
            "auto": True,
            "port": 1914,
            "owner": "",
            "hops": [{"kind": "proxy", "ref": "Bridge-2"}],
            "exit_node": False,
            "node_hop": 0,
            "bridge_port": 0,
            "tun_bypass": True,
            cm.RESERVE_NODE_KEY: True,
        })
        chains.append({
            "id": "chain-3",
            "name": cm.RESERVE2_CHAIN_NAME,
            "named": True,
            "auto": True,
            "port": 1915,
            "owner": "",
            "hops": [{"kind": "proxy", "ref": "Bridge-2"}],
            "exit_node": False,
            "node_hop": 0,
            "bridge_port": 0,
            "tun_bypass": True,
            cm.RESERVE_NODE_KEY: 2,
        })
    chains.append(svc)
    data: dict = {"version": 1, "counter": 4, "chains": chains}
    if sets or bridge_src == cm.BRIDGE_SRC_SETS:
        data["set_counter"] = 1
        data["sets"] = [{"id": "set-1", "name": "My Bridges", "type": "vless", "types": ["vless"],
                         "proxies": ["Bridge-1", "Bridge-2"]}]
    return data


def test_ob_bridgeless_remove_through_main_no_reserves(monkeypatch):
    _isolate(monkeypatch, systun_on=True)
    data = _make_data(tun_bypass=False, parallel_main=False)

    chain = cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)

    assert cm.is_bridgeless_onbridge(chain) is True
    assert cm.is_carrier_hop(chain["hops"][0]) is True
    assert chain["hops"][0]["ref"] == cm.MAIN_PARALLEL_ID
    assert chain["hops"][0]["id"] == "hop-1"
    assert chain["hops"][0]["auto"] is False
    assert chain["hops"][0]["pool"] == []
    assert "parallel" not in chain["hops"][0]
    assert chain.get("tun_bypass") is not True
    assert cm.tun_bypass(chain) is False
    assert cm.through_main_blockers(data, chain, systun_enabled=True, tun_state="running") == []
    assert chain["saved_bridge"]["ref"] == "Bridge-1"
    assert chain["saved_bridge"]["pool_source"] == cm.POOL_BRIDGE
    assert cm.hop_title(chain["hops"][0], _sample_nodes()) == "Главный узел (TUN)"
    assert cm.hop_type(chain["hops"][0], _sample_nodes()) == "tun"


def test_ob_bridgeless_remove_through_main_keeps_reserve_and_clears_subs(monkeypatch):
    _isolate(monkeypatch, systun_on=True)
    data = _make_data(tun_bypass=False, parallel_main=True, parallel=[cm.RESERVE_ID], with_subs=True)

    chain = cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)

    assert cm.is_bridgeless_onbridge(chain) is True
    assert chain["hops"][0]["ref"] == "@main"
    assert chain["hops"][0]["parallel"] == ["@reserve"]
    assert chain.get("tun_bypass") is not True
    assert cm.tun_bypass(chain) is False
    assert chain["parallel_main"] is False
    assert "subs" not in chain
    assert "unit" not in chain
    assert "failover" not in chain
    assert chains_failover._solo_candidate(chain) is False
    assert chains_failover.runs_front(chain) is False


def test_ob_bridgeless_remove_reserve_only_promotes_reserve(monkeypatch):
    _isolate(monkeypatch, systun_on=True)
    data = _make_data(tun_bypass=True, parallel_main=False, parallel=[cm.RESERVE_ID, cm.RESERVE2_ID])

    chain = cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)

    assert cm.is_bridgeless_onbridge(chain) is True
    assert chain["hops"][0]["ref"] == "@reserve"
    assert chain["hops"][0]["parallel"] == ["@reserve2"]
    assert cm.hop_title(chain["hops"][0], _sample_nodes()) == "Резервный узел"
    assert cm.hop_type(chain["hops"][0], _sample_nodes()) == "chain"
    assert cm.uses_reserve(chain, 1) is True
    assert cm.uses_reserve(chain, 2) is True


def test_ob_bridgeless_remove_refuses_without_main_or_reserve(monkeypatch):
    _isolate(monkeypatch, systun_on=True)
    data = _make_data(tun_bypass=True, parallel_main=False, parallel=[])

    with pytest.raises(ValueError, match="Нельзя убрать единственный мост"):
        cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)

    # Also refuses when System TUN is OFF even if tun_bypass is False
    data2 = _make_data(tun_bypass=False, parallel_main=False, parallel=[])
    with pytest.raises(ValueError, match="Нельзя убрать единственный мост"):
        cm.remove_onbridge_bridge(data2, "chain-4", system_tun_on=False, default_par=False)

    # Refuses removing twice
    cm.remove_onbridge_bridge(data2, "chain-4", system_tun_on=True, default_par=False)
    with pytest.raises(ValueError, match="уже убран мост"):
        cm.remove_onbridge_bridge(data2, "chain-4", system_tun_on=True, default_par=False)

    # Unknown chain -> KeyError; non-service chain -> ValueError
    with pytest.raises(KeyError):
        cm.remove_onbridge_bridge(data2, "chain-999")
    with pytest.raises(ValueError):
        cm.remove_onbridge_bridge(data2, "chain-1")


def test_ob_bridgeless_restore_bridge(monkeypatch):
    _isolate(monkeypatch, systun_on=True)
    nodes = _sample_nodes()
    data = _make_data(
        tun_bypass=False,
        parallel=[cm.RESERVE_ID],
        bridge_src=cm.BRIDGE_SRC_SETS,
        sets=["set-1"],
    )
    cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)
    assert cm.is_bridgeless_onbridge(cm.find(data, "chain-4")) is True

    restored = cm.restore_onbridge_bridge(data, "chain-4", nodes)
    assert cm.is_bridgeless_onbridge(restored) is False
    h0 = restored["hops"][0]
    assert h0["ref"] == "Bridge-1"
    assert h0["auto"] is True
    assert h0["pool_source"] == cm.POOL_BRIDGE
    assert h0["bridge_src"] == cm.BRIDGE_SRC_SETS
    assert h0["sets"] == ["set-1"]
    assert h0["pref"] == "Bridge-1"
    assert h0["pool_exclude"] == ["Bridge-X"]
    assert h0["parallel"] == ["@reserve"]
    assert h0["id"] == "hop-1"
    assert "saved_bridge" not in restored
    assert "tun_bypass" not in restored

    # No-op when already not bridgeless
    before = copy.deepcopy(restored)
    assert cm.restore_onbridge_bridge(data, "chain-4", nodes) == before

    # Explicit ref overrides saved_bridge; fallback picks from bridge_sids when saved_bridge absent
    cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)
    cm.restore_onbridge_bridge(data, "chain-4", nodes, ref="Bridge-2")
    assert restored["hops"][0]["ref"] == "Bridge-2"
    assert "tun_bypass" not in restored

    cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)
    restored.pop("saved_bridge", None)
    cm.restore_onbridge_bridge(data, "chain-4", nodes)
    assert restored["hops"][0]["ref"] in ("Bridge-1", "Bridge-2")

    restored.pop("tun_bypass", None)
    cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)
    restored.pop("saved_bridge", None)
    with pytest.raises(ValueError, match=cm.NO_BRIDGES):
        cm.restore_onbridge_bridge(data, "chain-4", [n for n in nodes if not n.get("bridge")])


def test_ob_bridgeless_set_carrier_and_cycle_guard(monkeypatch):
    _isolate(monkeypatch, systun_on=True)
    data = _make_data(tun_bypass=False, parallel=[cm.RESERVE_ID, cm.RESERVE2_ID])

    # Direct switch from normal On-Bridge to @reserve saves saved_bridge & strips @reserve from parallel
    c = cm.set_onbridge_carrier(data, "chain-4", cm.RESERVE_ID)
    assert c["hops"][0]["ref"] == "@reserve"
    assert c["hops"][0]["parallel"] == ["@reserve2"]
    assert c["saved_bridge"]["ref"] == "Bridge-1"

    # Switch to @reserve2 strips @reserve2 from parallel
    cm.set_onbridge_carrier(data, "chain-4", cm.RESERVE2_ID)
    assert c["hops"][0]["ref"] == "@reserve2"
    assert "parallel" not in c["hops"][0]
    assert cm.hop_title(c["hops"][0]) == "Резервный узел 2"
    assert cm.hop_type(c["hops"][0]) == "chain"

    # Invalid carrier rejected
    with pytest.raises(ValueError):
        cm.set_onbridge_carrier(data, "chain-4", "Proxy-99")

    # uses_reserve & reserve_loop recognize carrier hop 0
    assert cm.uses_reserve(c, 2) is True
    assert cm.uses_reserve(c, 1) is False
    assert cm.uses_reserve(c) is True


def test_ob_bridgeless_normalize_and_model_predicates(monkeypatch):
    _isolate(monkeypatch, systun_on=True)
    nodes = _sample_nodes()
    data = _make_data(tun_bypass=False, parallel=[cm.RESERVE_ID], with_subs=True)
    cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)

    # Inject stale fields that normalize() must clean up
    raw_c = cm.find(data, "chain-4")
    raw_c["hops"][0]["auto"] = True
    raw_c["hops"][0]["pool"] = ["Bridge-1"]
    raw_c["hops"][0]["parallel"] = ["@main", "@reserve"]
    raw_c["subs"] = [{"id": "unit-2", "ref": "Bridge-2", "port": 1921, "bridge_port": 2021}]

    norm = cm.normalize(data)
    c = cm.find(norm, "chain-4")
    assert cm.is_bridgeless_onbridge(c) is True
    assert c["hops"][0]["ref"] == "@main"
    assert c["hops"][0]["auto"] is False
    assert c["hops"][0]["pool"] == []
    assert c["hops"][0]["parallel"] == ["@reserve"]
    assert c["saved_bridge"]["ref"] == "Bridge-1"
    assert "subs" not in c
    assert "unit" not in c

    # Model predicates treat carrier hop cleanly (never proxy sid / claimed / geo-blocked / started)
    holders = cm.bridge_holders(norm, cm.find(norm, "chain-1"), nodes=nodes)
    assert "@main" not in holders
    assert "@reserve" not in holders
    assert cm.bridge_taken(norm, c, "@main", nodes=nodes) == ""
    assert "@main" not in cm._entry_refs(c)
    plan = cm.tun_direct_plan(norm, nodes=nodes)
    assert "@main" not in plan
    assert "@reserve" not in plan
    assert cm.geo_blocked_hops(c, nodes=nodes, on=True) == []
    assert cm.hop1_candidates(c, nodes) == []
    assert cm.pool_candidates(c, 0, nodes=nodes, data=norm) == []
    needed = cm.needed_nodes((), data=norm, apps_data={}, reserve=None)
    assert "@main" not in needed
    assert "@reserve" not in needed
    assert "WorkProxy" in needed


# ── Watcher._keep_up integration tests with lightweight fake host/runtime ──
_WG_URL = (
    "wireguard://privkey=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    "@198.51.100.10:51820"
    "?publickey=BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB="
    "&address=10.0.0.2/32"
)


class _FakeHost:
    def __init__(self, nodes: list[dict], confs: dict[str, str]):
        self._nodes = nodes
        self._confs = confs
        self.chain_bridges: list[tuple[str, str, int]] = []
        self.started: list[int] = []
        self.restarted: list[int] = []

    def node_list(self):
        return self._nodes

    def node_conf(self, sid: str):
        u = self._confs.get(sid)
        return {"ok": True, "url": u} if u else {"ok": False}

    def node_chain_bridge(self, sid: str, cid: str, port: int):
        self.chain_bridges.append((sid, cid, port))
        for n in self._nodes:
            if n.get("sid") == sid:
                n["chain_bridge"] = {"chain": cid, "port": port, "name": cid}
        return {"ok": True}

    def clear_chain_bridge(self, sid: str):
        for n in self._nodes:
            if n.get("sid") == sid:
                n.pop("chain_bridge", None)
        return {"ok": True}

    def node_start(self, port: int):
        self.started.append(port)
        return {"ok": True}

    def node_restart(self, port: int):
        self.restarted.append(port)
        return {"ok": True}


class _FakeProc:
    def __init__(self, cid: str, runtime_dir: Path, started_configs: list):
        self.chain_id = cid
        self.dir = runtime_dir
        self._started_configs = started_configs
        self._running = False
        self.config = None

    def start(self, config: dict) -> None:
        self.config = config
        self._running = True
        self._started_configs.append((self.chain_id, config))

    def stop(self) -> None:
        self._running = False

    def running(self) -> bool:
        return self._running


class _FakeRuntime:
    def __init__(self):
        self._port = 41000
        self.started_configs: list[tuple[str, dict]] = []

    def free_port(self) -> int:
        self._port += 1
        return self._port

    def build_chain_config(self, *args, **kwargs):
        return chain_runtime.build_chain_config(*args, **kwargs)

    def signature(self, *args, **kwargs):
        return chain_runtime.signature(*args, **kwargs)

    def ChainProcess(self, cid: str, runtime_dir: Path):
        return _FakeProc(cid, runtime_dir, self.started_configs)

    def probe(self, port: int, timeout: float = 1.0, hosts=()):
        return True, 25

    def exit_ip(self, port: int):
        return {"ip": "203.0.113.5", "country": "NL", "flag": "NL"}


def _make_watcher(tmp_path: Path, data: dict, nodes: list[dict], rt: _FakeRuntime,
                  *, systun_port: int = 1888) -> chains_watcher.Watcher:
    store = {"data": copy.deepcopy(data)}
    host = _FakeHost(nodes, {"WorkProxy": _WG_URL})
    now = [1000.0]

    def _load():
        return copy.deepcopy(store["data"])

    def _save(d):
        store["data"] = copy.deepcopy(d)
        return store["data"]

    w = chains_watcher.Watcher(
        host=host,
        load=_load,
        load_apps=lambda: {},
        rt=rt,
        runtime_dir=lambda: tmp_path,
        save=_save,
        save_state=lambda st: None,
        load_state=lambda: {},
        notify=lambda kind="": None,
        clock=lambda: now[0],
        now_text=lambda: "2026-11-25T13:30:00",
        port_free=lambda p: True,
        sleep=lambda s: None,
        parallel=False,
        system_tun_port=lambda: systun_port,
        on_demand_file=tmp_path / "od.json",
    )
    w._step_data = store["data"]
    w.reserve_rcs = {
        1: copy.deepcopy(cm.reserve_chain(store["data"], 1)) or False,
        2: copy.deepcopy(cm.reserve_chain(store["data"], 2)) or False,
    }
    w.reserve_rc = w.reserve_rcs[1]
    return w


def test_ob_bridgeless_watcher_keep_up_main_no_parallel(monkeypatch, tmp_path):
    _isolate(monkeypatch, systun_on=True, systun_port=1888)
    nodes = _sample_nodes()
    data = _make_data(tun_bypass=False, parallel=[])
    cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)

    rt = _FakeRuntime()
    w = _make_watcher(tmp_path, data, nodes, rt, systun_port=1888)
    chain = cm.find(data, "chain-4")
    w._remember(data)
    w._keep_up(data, chain, nodes, {})

    assert w.via["chain-4"] == 1888
    assert len(rt.started_configs) == 1
    cid, cfg = rt.started_configs[0]
    assert cid == "chain-4"

    inbounds = {i["tag"]: i for i in cfg["inbounds"]}
    outbounds = {o["tag"]: o for o in cfg["outbounds"]}
    assert "bridge-in" in inbounds
    assert inbounds["bridge-in"]["port"] == 2004
    assert outbounds["hop1"]["protocol"] == "socks"
    assert outbounds["hop1"]["settings"]["servers"][0] == {"address": "127.0.0.1", "port": 1888}
    assert outbounds["hop2"]["settings"]["servers"][0] == {"address": "127.0.0.1", "port": 1030}
    bridge_rules = [r for r in cfg["routing"]["rules"] if r.get("inboundTag") == ["bridge-in"]]
    assert any(r.get("outboundTag") == "hop1" and r.get("port") == "51820" for r in bridge_rules)
    assert w.state_of("chain-4").get("ok") is True


def test_ob_bridgeless_watcher_keep_up_main_with_reserve_ladder(monkeypatch, tmp_path):
    _isolate(monkeypatch, systun_on=True, systun_port=1888)
    nodes = _sample_nodes()
    data = _make_data(tun_bypass=False, parallel=[cm.RESERVE_ID])
    cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)

    rt = _FakeRuntime()
    w = _make_watcher(tmp_path, data, nodes, rt, systun_port=1888)
    chain = cm.find(data, "chain-4")
    w._remember(data)
    w._keep_up(data, chain, nodes, {})

    assert w.via["chain-4"] == 1888
    assert len(rt.started_configs) == 1
    _cid, cfg = rt.started_configs[0]
    outbounds = {o["tag"]: o for o in cfg["outbounds"]}
    assert outbounds["hop1"]["protocol"] == "loopback"
    assert outbounds["hop1"]["settings"]["inboundTag"] == "lvl-1"
    assert outbounds["hop1p0"]["settings"]["servers"][0] == {"address": "127.0.0.1", "port": 1888}
    assert outbounds["hop1p1"]["settings"]["servers"][0] == {"address": "127.0.0.1", "port": 1914}
    balancers = {b["tag"]: b for b in cfg["routing"]["balancers"]}
    assert balancers["lvl-1"]["selector"] == ["hop1p0"]
    assert balancers["lvl-1"]["fallbackTag"] == "lvl-1-1"
    assert balancers["lvl-1-1"]["selector"] == ["hop1p1"]
    assert balancers["lvl-1-1"]["fallbackTag"] == "hop1p0"


def test_ob_bridgeless_watcher_keep_up_reserve_and_parallel_main(monkeypatch, tmp_path):
    _isolate(monkeypatch, systun_on=True, systun_port=1888)
    nodes = _sample_nodes()
    data = _make_data(tun_bypass=True, parallel_main=False, parallel=[cm.RESERVE_ID])
    cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)

    # First: pure @reserve carrier (via=1914)
    rt = _FakeRuntime()
    w = _make_watcher(tmp_path, data, nodes, rt, systun_port=1888)
    chain = cm.find(data, "chain-4")
    w._remember(data)
    w._keep_up(data, chain, nodes, {})

    assert w.via["chain-4"] == 1914
    _cid, cfg = rt.started_configs[-1]
    outbounds = {o["tag"]: o for o in cfg["outbounds"]}
    assert outbounds["hop1"]["settings"]["servers"][0] == {"address": "127.0.0.1", "port": 1914}
    assert "balancers" not in cfg["routing"]

    # Second: @reserve + parallel_main=True -> roundRobin @reserve (1914) || @main (1888)
    chain["parallel_main"] = True
    w._force.add("chain-4")
    w._keep_up(data, chain, nodes, {})

    _cid, cfg2 = rt.started_configs[-1]
    out2 = {o["tag"]: o for o in cfg2["outbounds"]}
    assert out2["hop1p0"]["settings"]["servers"][0] == {"address": "127.0.0.1", "port": 1914}
    assert out2["hop1p1"]["settings"]["servers"][0] == {"address": "127.0.0.1", "port": 1888}
    bal2 = {b["tag"]: b for b in cfg2["routing"]["balancers"]}
    assert bal2["lvl-1"]["selector"] == ["hop1p0", "hop1p1"]
    assert bal2["lvl-1"]["strategy"] == {"type": "roundRobin"}


def test_ob_bridgeless_watcher_carrier_off_stops_and_fails(monkeypatch, tmp_path):
    # Main Node off -> error "Главный узел выключен / нет порта"
    _isolate(monkeypatch, systun_on=False, systun_port=1888)
    nodes = _sample_nodes()
    data = _make_data(tun_bypass=False)
    cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)

    rt = _FakeRuntime()
    w = _make_watcher(tmp_path, data, nodes, rt, systun_port=1888)
    chain = cm.find(data, "chain-4")
    w._remember(data)
    w._keep_up(data, chain, nodes, {})

    assert rt.started_configs == []
    assert "Главный узел выключен / нет порта" in w.state_of("chain-4").get("error", "")

    # Reserve 1 off -> error "Резервный узел выключен / нет порта"
    _isolate(monkeypatch, systun_on=True, systun_port=1888, rsv1_on=False)
    data2 = _make_data(tun_bypass=True, parallel=[cm.RESERVE_ID])
    cm.remove_onbridge_bridge(data2, "chain-4", system_tun_on=False, default_par=False)
    rt2 = _FakeRuntime()
    w2 = _make_watcher(tmp_path, data2, nodes, rt2, systun_port=1888)
    c2 = cm.find(data2, "chain-4")
    w2._remember(data2)
    w2._keep_up(data2, c2, nodes, {})

    assert rt2.started_configs == []
    assert "Резервный узел выключен / нет порта" in w2.state_of("chain-4").get("error", "")
