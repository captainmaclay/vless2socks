"""Unit tests for:
1) Favorites sets on parallel reserve slots (`hop["parallel_sets"]`) — model & watcher auto-rotation
2) Intermediate hops on service On-Bridge chains (bridged & bridgeless) — model, failover, & watcher _keep_up/_check.
"""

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


_WG_URL = (
    "wireguard://privkey=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    "@198.51.100.10:51820"
    "?publickey=BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB="
    "&address=10.0.0.2/32"
)
_VLESS_1_URL = "vless://11111111-1111-1111-1111-111111111111@203.0.113.11:443?encryption=none&security=none&type=tcp#V1"
_VLESS_2_URL = "vless://22222222-2222-2222-2222-222222222222@203.0.113.12:443?encryption=none&security=none&type=tcp#V2"
_VLESS_3_URL = "vless://33333333-3333-3333-3333-333333333333@203.0.113.13:443?encryption=none&security=none&type=tcp#V3"


def _isolate(monkeypatch, *, systun_on: bool = True, systun_port: int = 1888,
             par_default: bool = False, rsv1_on: bool = True, rsv2_on: bool = True,
             held_sids=()) -> None:
    held = set(held_sids)
    monkeypatch.setattr(cm, "system_tun_on", lambda get=None: systun_on)
    monkeypatch.setattr(cm, "system_tun_port", lambda get=None: systun_port)
    monkeypatch.setattr(cm, "parallel_main_default", lambda get=None: par_default)
    monkeypatch.setattr(cm, "parallel_nodes_enabled", lambda get=None: rsv1_on)
    monkeypatch.setattr(cm, "reserve_pool_settings", lambda get=None, raw=None: {
        "nodes": [], "auto": False, "default_all": False,
    })
    monkeypatch.setattr(cm, "geo_block_on", lambda get=None: False)
    monkeypatch.setattr(cm, "watcher_hold", lambda sid, now=None: cm.HOLD_STOP if str(sid) in held else "")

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
        {"sid": "Bridge-3", "name": "Bridge Three", "proto": "vless", "port": 1103,
         "running": False, "bridge": True, "healthy": False, "country": "FI"},
        {"sid": "Vless-1", "name": "VLESS One", "proto": "vless", "port": 1201,
         "running": True, "bridge": False, "healthy": True, "country": "NL"},
        {"sid": "Vless-2", "name": "VLESS Two", "proto": "vless", "port": 1202,
         "running": True, "bridge": False, "healthy": True, "country": "SE"},
        {"sid": "Vless-3", "name": "VLESS Three", "proto": "vless", "port": 1203,
         "running": False, "bridge": False, "healthy": False, "country": "CH"},
        {"sid": "Wg-Free", "name": "WG Free", "proto": "wireguard", "port": 1301,
         "running": False, "bridge": False, "country": "NL"},
        {"sid": "Awg-1", "name": "AWG One", "proto": "amneziawg", "port": 1401,
         "running": True, "bridge": False, "country": "NL"},
        {"sid": "WorkProxy", "name": "WorkProxy", "proto": "wireguard", "port": 1030,
         "running": True, "bridge": False, "work_proxy": True, "country": "NL"},
        {"sid": "MainVless", "name": "Main Direct", "proto": "vless", "port": 1501,
         "running": True, "bridge": False, "country": "NL"},
    ]


def _make_data() -> dict:
    return {
        "version": 1,
        "counter": 4,
        "set_counter": 2,
        "sets": [
            {"id": "set-1", "name": "VLESS Pool", "type": "vless", "types": ["vless"],
             "proxies": ["Vless-3", "Vless-1", "Vless-2"]},
            {"id": "set-2", "name": "Bridges Pool", "type": "vless", "types": ["vless"],
             "proxies": ["Bridge-3", "Bridge-1", "Bridge-2"]},
        ],
        "chains": [
            {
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
            },
            {
                "id": "chain-2",
                "name": "Ordinary Chain",
                "named": True,
                "auto": True,
                "port": 1902,
                "owner": "",
                "hops": [
                    {"kind": "proxy", "ref": "Bridge-1"},
                    {"kind": "proxy", "ref": "Vless-1"},
                ],
                "exit_node": False,
                "node_hop": 0,
                "bridge_port": 0,
            },
            {
                "id": "chain-4",
                "name": "On-Bridge · WorkProxy",
                "named": True,
                "auto": True,
                "port": 1904,
                "owner": "",
                "hops": [
                    {
                        "id": "hop-1",
                        "kind": "proxy",
                        "ref": "Bridge-1",
                        "auto": True,
                        "pool": ["Bridge-1", "Bridge-2"],
                        "pool_source": cm.POOL_BRIDGE,
                        "pool_exclude": [],
                        "pref": "Bridge-1",
                    },
                    {"id": "hop-2", "kind": "proxy", "ref": "WorkProxy"},
                ],
                "exit_node": True,
                "node_hop": 1,
                "bridge_port": 2004,
                "service": cm.SERVICE_ONBRIDGE,
                "node": "WorkProxy",
            },
        ],
    }


# ═════════════════════════════════════════════════════════════════════════════
# FEATURE 1: Favorites Sets on Parallel Reserve Slots (Model)
# ═════════════════════════════════════════════════════════════════════════════

def test_parallel_sets_add_read_remove_set_parallel(monkeypatch):
    _isolate(monkeypatch)
    nodes = _sample_nodes()
    data = _make_data()
    chain = cm.find(data, "chain-2")

    # On hop 0, Bridge-1 is hop[0].ref, Bridge-3 is stopped, Bridge-2 is running -> running preferred first!
    cands = cm.parallel_set_candidates(data, chain, 0, ["set-2"], nodes=nodes)
    assert cands == ["Bridge-2", "Bridge-3"]

    # Add parallel slot backed by set-2 (auto-picks Bridge-2)
    h, sid = cm.add_parallel_sets(data, chain, 0, ["set-2"], nodes=nodes)
    assert sid == "Bridge-2"
    assert cm.hop_parallel(h) == ["Bridge-2"]
    assert cm.hop_parallel_sets(h) == {"Bridge-2": ["set-2"]}
    assert cm.hop_parallel_sets(h, "Bridge-2") == ["set-2"]
    assert cm.hop_parallel_sets(h, "Bridge-3") == []

    # Add second parallel slot with explicit sid + multiple sets
    h, sid2 = cm.add_parallel_sets(data, chain, 0, ["set-1", "set-2"], sid="Vless-2", nodes=nodes)
    assert sid2 == "Vless-2"
    assert cm.hop_parallel(h) == ["Bridge-2", "Vless-2"]
    assert cm.hop_parallel_sets(h, "Vless-2") == ["set-1", "set-2"]

    # Validation errors
    with pytest.raises(ValueError):
        cm.add_parallel_sets(data, chain, 0, [], nodes=nodes)
    with pytest.raises(ValueError, match="нет такого набора"):
        cm.add_parallel_sets(data, chain, 0, ["set-999"], nodes=nodes)

    # set_parallel prunes removed members from parallel_sets and keeps remaining
    cm.set_parallel(chain, 0, ["Bridge-2"], nodes=nodes)
    assert cm.hop_parallel_sets(h) == {"Bridge-2": ["set-2"]}

    # remove_parallel cleans parallel_sets and drops key when empty
    assert cm.remove_parallel(chain, 0, "Bridge-2") is True
    assert cm.PARALLEL_KEY not in h
    assert cm.PARALLEL_SETS_KEY not in h
    assert cm.hop_parallel_sets(h) == {}


def test_parallel_sets_normalize_and_sync_sets(monkeypatch):
    _isolate(monkeypatch)
    nodes = _sample_nodes()
    data = _make_data()
    chain = cm.find(data, "chain-2")
    h0 = chain["hops"][0]
    h0["parallel"] = ["Bridge-2", "Vless-2"]
    h0["parallel_sets"] = {
        "Bridge-2": ["set-2", "set-999", "all:vless"],
        "Orphan-Proxy": ["set-1"],
        "Vless-2": ["set-999"],
    }

    norm = cm.normalize(data)
    nh0 = cm.find(norm, "chain-2")["hops"][0]
    assert nh0["parallel"] == ["Bridge-2", "Vless-2"]
    # Orphan-Proxy dropped, set-999 dropped, Vless-2 empty list dropped, all:vless kept
    assert nh0["parallel_sets"] == {"Bridge-2": ["set-2", "all:vless"]}

    # sync_sets rotates member when removed from bound set
    data2 = _make_data()
    c2 = cm.find(data2, "chain-2")
    cm.add_parallel_sets(data2, c2, 1, ["set-1"], sid="Vless-2", nodes=nodes)
    assert c2["hops"][1]["parallel"] == ["Vless-2"]
    # Remove Vless-2 from set-1 -> sync_sets rotates Vless-2 -> Vless-3 (since Vless-1 is hops[1].ref)
    cm.find_set(data2, "set-1")["proxies"] = ["Vless-1", "Vless-3"]
    assert cm.sync_sets(data2, nodes=nodes) is True
    assert c2["hops"][1]["parallel"] == ["Vless-3"]
    assert cm.hop_parallel_sets(c2["hops"][1], "Vless-3") == ["set-1"]

    # sync_sets when member deleted from nodes and no replacement exists -> keeps sid
    cm.find_set(data2, "set-1")["proxies"] = ["Vless-1"]
    cm.sync_sets(data2, nodes=nodes)
    assert c2["hops"][1]["parallel"] == ["Vless-3"]

    # remove_set cleans up parallel_sets on all hops
    cm.remove_set(data2, "set-1")
    assert cm.PARALLEL_SETS_KEY not in c2["hops"][1]


def test_parallel_sets_rotate_respects_skip_and_watcher_hold(monkeypatch):
    _isolate(monkeypatch, held_sids={"Vless-3"})
    nodes = _sample_nodes()
    data = _make_data()
    chain = cm.find(data, "chain-2")
    # Hop 1 ref is Vless-1; set-1 has [Vless-3, Vless-1, Vless-2]
    cm.add_parallel_sets(data, chain, 1, ["set-1"], sid="Vless-2", nodes=nodes)
    # Vless-3 is on watcher_hold, Vless-1 is hops[1].ref -> no candidate fits
    assert cm.rotate_parallel_set_member(data, chain, 1, "Vless-2", nodes=nodes) is None
    assert chain["hops"][1]["parallel"] == ["Vless-2"]

    # Release watcher_hold -> rotates Vless-2 -> Vless-3
    _isolate(monkeypatch, held_sids=())
    new_sid = cm.rotate_parallel_set_member(data, chain, 1, "Vless-2", nodes=nodes)
    assert new_sid == "Vless-3"
    assert chain["hops"][1]["parallel"] == ["Vless-3"]
    assert cm.hop_parallel_sets(chain["hops"][1]) == {"Vless-3": ["set-1"]}

    # Respects skip -> returns None when Vless-2 is skipped
    assert cm.rotate_parallel_set_member(data, chain, 1, "Vless-3", nodes=nodes, skip=("Vless-2",)) is None


def test_parallel_sets_on_bridgeless_carrier_hop0_and_sync(monkeypatch):
    _isolate(monkeypatch)
    nodes = _sample_nodes()
    data = _make_data()
    svc = cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)
    h0, sid = cm.add_parallel_sets(data, svc, 0, ["set-2"], nodes=nodes)
    assert sid == "Bridge-1"
    assert cm.hop_parallel_sets(h0, "Bridge-1") == ["set-2"]

    norm = cm.normalize(data)
    nh0 = cm.find(norm, "chain-4")["hops"][0]
    assert nh0["parallel"] == ["Bridge-1"]
    assert nh0["parallel_sets"] == {"Bridge-1": ["set-2"]}

    # sync_sets works on carrier hop 0 too!
    cm.find_set(norm, "set-2")["proxies"] = ["Bridge-2"]
    assert cm.sync_sets(norm, nodes=nodes) is True
    assert nh0["parallel"] == ["Bridge-2"]
    assert nh0["parallel_sets"] == {"Bridge-2": ["set-2"]}


# ═════════════════════════════════════════════════════════════════════════════
# FEATURE 2: Intermediate Hops on Service On-Bridge Chains (Model & Failover)
# ═════════════════════════════════════════════════════════════════════════════

def test_service_onbridge_intermediate_hop_insert_edit_remove(monkeypatch):
    _isolate(monkeypatch)
    nodes = _sample_nodes()
    data = _make_data()
    svc = cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)
    assert cm.is_bridgeless_onbridge(svc) is True
    assert cm.decide_node_hop(svc, nodes) == 1

    # can_insert_between allows index=1 (between @main and WorkProxy), refuses 0 and 2
    assert cm.can_insert_between(svc, 1) == (True, "")
    assert cm.can_insert_between(svc, 0)[0] is False
    assert cm.can_insert_between(svc, 2)[0] is False

    # hop_problem for insert mode (placeholder inserted at index=1)
    base_ins = svc["hops"][:1] + [{"kind": "proxy", "ref": "<new>"}] + svc["hops"][1:]
    assert cm.hop_problem(base_ins, 1, cm.hop("proxy", "Vless-1"), nodes, chain_id="chain-4") == ""
    # Cannot insert own exit node
    assert cm.hop_problem(base_ins, 1, cm.hop("proxy", "WorkProxy"), nodes, chain_id="chain-4") != ""
    # Cannot insert AmneziaWG node-only intermediate hop (exit is already node hop)
    assert cm.hop_problem(base_ins, 1, cm.hop("proxy", "Awg-1"), nodes, chain_id="chain-4") != ""
    # Cannot insert after exit
    base_after = svc["hops"] + [{"kind": "proxy", "ref": "<new>"}]
    assert cm.hop_problem(base_after, 2, cm.hop("proxy", "Vless-1"), nodes, chain_id="chain-4") == cm.SERVICE_LOCKED

    # Insert intermediate Vless-1 at index=1
    cm.insert_service_hop(svc, 1, cm.hop("proxy", "Vless-1"))
    assert len(svc["hops"]) == 3
    assert [h["ref"] for h in svc["hops"]] == ["@main", "Vless-1", "WorkProxy"]
    assert svc["node_hop"] == 2
    assert svc["exit_node"] is True
    assert cm.decide_node_hop(svc, nodes) == 2
    assert cm.is_bridgeless_onbridge(svc) is True

    # Refuses insert at index=0 or index=3 (after exit)
    with pytest.raises(ValueError, match=cm.SERVICE_LOCKED):
        cm.insert_service_hop(svc, 0, cm.hop("proxy", "Vless-2"))
    with pytest.raises(ValueError, match=cm.SERVICE_LOCKED):
        cm.insert_service_hop(svc, 3, cm.hop("proxy", "Vless-2"))

    # normalize preserves 3 hops and node_hop == 2
    norm = cm.normalize(data)
    nsvc = cm.find(norm, "chain-4")
    assert len(nsvc["hops"]) == 3
    assert nsvc["node_hop"] == 2
    assert nsvc["exit_node"] is True

    # Lock/edit rules: intermediate hop 1 unlocked; exit hop 2 locked
    assert cm.lock_reason(nsvc, 1) == ""
    assert cm.lock_reason(nsvc, 2) != ""
    assert cm.sets_problem(nsvc, 1, ["set-1"], norm, nodes) == ""
    assert cm.sets_problem(nsvc, 2, ["set-1"], norm, nodes) == cm.SERVICE_LOCKED

    # bind_sets, set_hop_fast, set_hop_lock, set_hop_socket, set_hop_reserve allowed on hop 1, refused on hop 2
    cm.bind_sets(norm, nsvc, 1, ["set-1"], nodes=nodes)
    assert cm.hop_sets(nsvc["hops"][1]) == ["set-1"]
    assert nsvc["hops"][1]["auto"] is True
    cm.set_hop_fast(nsvc, 1, True)
    assert nsvc["hops"][1]["fast"] is True
    cm.set_hop_lock(nsvc, 1, True)
    assert nsvc["hops"][1]["lock"] is True
    cm.set_hop_lock(nsvc, 1, False)
    cm.set_hop_socket(nsvc, 1, True)
    assert nsvc["hops"][1]["socket"] is True
    cm.set_hop_socket(nsvc, 1, False)

    # Replace hop 1 with Wg-Free and enable reserve
    cm.replace_hop(nsvc, 1, cm.hop("proxy", "Wg-Free"))
    cm.set_hop_reserve(nsvc, 1, True, nodes=nodes)
    assert nsvc["hops"][1]["reserve"] is True
    cm.set_hop_reserve(nsvc, 1, False, nodes=nodes)

    for fn_call in (
        lambda: cm.set_hop_fast(nsvc, 2, True),
        lambda: cm.set_hop_lock(nsvc, 2, True),
        lambda: cm.set_hop_socket(nsvc, 2, True),
        lambda: cm.set_hop_reserve(nsvc, 2, True, nodes=nodes),
    ):
        with pytest.raises(ValueError, match=cm.SERVICE_LOCKED):
            fn_call()

    # restore_onbridge_bridge & remove_onbridge_bridge keep intermediate hops intact!
    cm.restore_onbridge_bridge(norm, "chain-4", nodes)
    assert [h["ref"] for h in nsvc["hops"]] == ["Bridge-1", "Wg-Free", "WorkProxy"]
    assert nsvc["node_hop"] == 2
    cm.remove_onbridge_bridge(norm, "chain-4", system_tun_on=True, default_par=False)
    assert [h["ref"] for h in nsvc["hops"]] == ["@main", "Wg-Free", "WorkProxy"]
    assert nsvc["node_hop"] == 2

    # remove_hop refuses hop 0 and exit hop 2, allows intermediate hop 1 and updates node_hop -> 1
    assert cm.remove_hop(nsvc, 0) is False
    assert cm.remove_hop(nsvc, 2) is False
    assert cm.remove_hop(nsvc, 1) is True
    assert [h["ref"] for h in nsvc["hops"]] == ["@main", "WorkProxy"]
    assert nsvc["node_hop"] == 1
    assert nsvc["exit_node"] is True


def test_service_onbridge_3hop_failover_clean_and_unit_chain(monkeypatch):
    _isolate(monkeypatch)
    nodes = _sample_nodes()
    data = _make_data()
    svc = cm.find(data, "chain-4")
    cm.insert_hop(svc, 1, cm.hop("proxy", "Vless-1"))
    assert svc["node_hop"] == 2
    svc["unit"] = {"id": "unit-1", "port": 1920, "bridge_port": 2020}
    svc["subs"] = [{
        "id": "unit-2", "ref": "Bridge-2", "port": 1921, "bridge_port": 2021,
        "hop": {"kind": "proxy", "ref": "Bridge-2", "auto": True, "pool": ["Bridge-2"],
                "pool_source": cm.POOL_BRIDGE, "pool_exclude": [], "pref": ""},
        "par_own": True,
    }]

    norm = cm.normalize(data)
    nsvc = cm.find(norm, "chain-4")
    assert chains_failover.has_subs(nsvc) is True
    assert nsvc["node_hop"] == 2
    uc = chains_failover.unit_chain(nsvc, "unit-2")
    assert [h["ref"] for h in uc["hops"]] == ["Bridge-2", "Vless-1", "WorkProxy"]
    assert uc["node_hop"] == 2
    assert cm.decide_node_hop(uc, nodes) == 2


# ═════════════════════════════════════════════════════════════════════════════
# WATCHER INTEGRATION TESTS (3-hop On-Bridge + Parallel Sets Auto-Rotation)
# ═════════════════════════════════════════════════════════════════════════════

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
    def __init__(self, dead_ports=()):
        self._port = 42000
        self.started_configs: list[tuple[str, dict]] = []
        self.dead_ports: set[int] = set(dead_ports)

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
        if int(port) in self.dead_ports:
            return False, None
        return True, 22

    def exit_ip(self, port: int):
        return {"ip": "203.0.113.5", "country": "NL", "flag": "NL"}


def _make_watcher(tmp_path: Path, data: dict, nodes: list[dict], rt: _FakeRuntime,
                  *, systun_port: int = 1888) -> tuple[chains_watcher.Watcher, dict]:
    store = {"data": copy.deepcopy(data)}
    confs = {
        "WorkProxy": _WG_URL,
        "Vless-1": _VLESS_1_URL,
        "Vless-2": _VLESS_2_URL,
        "Vless-3": _VLESS_3_URL,
    }
    host = _FakeHost(nodes, confs)
    now = [2000.0]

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
        now_text=lambda: "2026-11-25T15:00:00",
        port_free=lambda p: True,
        sleep=lambda s: None,
        parallel=False,
        system_tun_port=lambda: systun_port,
        on_demand_file=tmp_path / "od.json",
    )
    w._step_data = store["data"]
    w.nodes = nodes
    return w, store


def test_watcher_keep_up_3hop_bridgeless_onbridge_and_midhop_autopick(monkeypatch, tmp_path):
    _isolate(monkeypatch, systun_on=True, systun_port=1888)
    nodes = _sample_nodes()
    data = _make_data()
    svc = cm.remove_onbridge_bridge(data, "chain-4", system_tun_on=True, default_par=False)
    cm.insert_service_hop(svc, 1, cm.hop("proxy", "Vless-1"))
    cm.bind_sets(data, svc, 1, ["set-1"], nodes=nodes)

    rt = _FakeRuntime()
    w, store = _make_watcher(tmp_path, data, nodes, rt, systun_port=1888)
    chain = cm.find(data, "chain-4")
    w._remember(data)
    w._keep_up(data, chain, nodes, {})

    assert w.via["chain-4"] == 1888
    assert len(rt.started_configs) == 1
    cid, cfg = rt.started_configs[0]
    assert cid == "chain-4"

    inbounds = {i["tag"]: i for i in cfg["inbounds"]}
    outbounds = {o["tag"]: o for o in cfg["outbounds"]}
    # hop1 = @main (1888), hop2 = Vless-1 dialled through hop1, hop3 = WorkProxy socket (1030)
    assert outbounds["hop1"]["settings"]["servers"][0] == {"address": "127.0.0.1", "port": 1888}
    assert outbounds["hop2"]["protocol"] == "vless"
    assert outbounds["hop2"]["streamSettings"]["sockopt"]["dialerProxy"] == "hop1"
    assert outbounds["hop3"]["protocol"] == "socks"
    assert outbounds["hop3"]["settings"]["servers"][0] == {"address": "127.0.0.1", "port": 1030}
    # bridge-in routes WorkProxy's WG server to hop2 (the intermediate hop before exit!)
    assert "bridge-in" in inbounds
    bridge_rules = [r for r in cfg["routing"]["rules"] if r.get("inboundTag") == ["bridge-in"]]
    assert any(r.get("outboundTag") == "hop2" and r.get("port") == "51820" for r in bridge_rules)
    # Auto-pick candidates built for intermediate hop 1 (hop2c1 / cand-2-1)
    assert "cand-2-1" in inbounds
    assert 1 in w.cand_ports["chain-4"]
    assert w.state_of("chain-4").get("ok") is True

    # Simulate intermediate hop 1 failing probe -> _check auto-picks next candidate from set-1!
    p_chain = int(chain["port"])
    p_hop2 = w.probe_ports["chain-4"][1]
    p_hop3 = w.probe_ports["chain-4"][2]
    rt.dead_ports.update({p_chain, p_hop2, p_hop3})
    w._check("chain-4", chain, 1888, restarted=False)
    updated_chain = cm.find(store["data"], "chain-4")
    assert updated_chain["hops"][1]["ref"] in ("Vless-2", "Vless-3")
    assert updated_chain["hops"][1]["ref"] != "Vless-1"
    assert "chain-4" in w._force


def test_watcher_parallel_sets_auto_rotate_on_dead_probe_and_no_loop(monkeypatch, tmp_path):
    _isolate(monkeypatch, systun_on=True, systun_port=1888)
    nodes = _sample_nodes()
    data = _make_data()
    chain = cm.find(data, "chain-2")
    # Bind parallel_sets on hop 1: Vless-2 backed by set-1 ([Vless-3, Vless-1, Vless-2])
    cm.add_parallel_sets(data, chain, 1, ["set-1"], sid="Vless-2", nodes=nodes)

    rt = _FakeRuntime()
    w, store = _make_watcher(tmp_path, data, nodes, rt)
    w._remember(data)
    w._keep_up(data, chain, nodes, {})

    assert 1 in w.par_ports["chain-2"]
    par_members_1 = dict(w.par_ports["chain-2"][1])
    assert "Vless-2" in par_members_1

    # Mark Vless-2's parallel probe port dead -> _probe_parallel rotates Vless-2 -> Vless-3
    rt.dead_ports.add(par_members_1["Vless-2"])
    w._probe_parallel("chain-2")
    c_after = cm.find(store["data"], "chain-2")
    assert c_after["hops"][1]["parallel"] == ["Vless-3"]
    assert cm.hop_parallel_sets(c_after["hops"][1], "Vless-3") == ["set-1"]
    assert "chain-2" in w._force

    # Restart with Vless-3, then mark Vless-3 dead too -> Vless-2 is in _par_set_bad -> NO infinite loop!
    w._step_data = store["data"]
    w._keep_up(copy.deepcopy(store["data"]), copy.deepcopy(c_after), nodes, {})
    par_members_2 = dict(w.par_ports["chain-2"][1])
    assert "Vless-3" in par_members_2
    rt.dead_ports.add(par_members_2["Vless-3"])
    w._force.discard("chain-2")
    w._probe_parallel("chain-2")
    c_final = cm.find(store["data"], "chain-2")
    assert c_final["hops"][1]["parallel"] == ["Vless-3"]
    assert "chain-2" not in w._force


def test_watcher_hop0_parallel_sets_rotates_stopped_member_before_start(monkeypatch, tmp_path):
    _isolate(monkeypatch, systun_on=True, systun_port=1888)
    nodes = _sample_nodes()
    data = _make_data()
    chain = cm.find(data, "chain-2")
    # Explicitly attach stopped Bridge-3 backed by set-2 ([Bridge-3, Bridge-1, Bridge-2]) on hop 0
    cm.add_parallel_sets(data, chain, 0, ["set-2"], sid="Bridge-3", nodes=nodes)
    assert chain["hops"][0]["parallel"] == ["Bridge-3"]

    rt = _FakeRuntime()
    w, store = _make_watcher(tmp_path, data, nodes, rt)
    w._remember(data)
    w._keep_up(data, chain, nodes, {})

    # Bridge-3 was stopped while Bridge-2 is running and probes ok -> rotated to Bridge-2 before xray start!
    c_after = cm.find(store["data"], "chain-2")
    assert c_after["hops"][0]["parallel"] == ["Bridge-2"]
    assert cm.hop_parallel_sets(c_after["hops"][0], "Bridge-2") == ["set-2"]
    assert dict(w.par_ports["chain-2"][0]).get("Bridge-2") is not None
