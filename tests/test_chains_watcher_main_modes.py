"""Unit tests for `mods/chains/chains_watcher.py` supporting Main Node multi-slot modes:
- 3xVLESS -> AWG (hop 1: lvl-1 with 3 VLESS sockets -> bridge-in -> PrivateAWG on hop 2)
- 3xAWG -> AWG (hop 1: lvl-1 with 3 AWG sockets, starting stopped entries -> bridge-in -> PrivateAWG on hop 2)
- 2xAWG -> 2xAWG (hop 1: lvl-1 with 2 AWG sockets -> bridge-in whitelisting BOTH exit AWG servers ->
  2 PrivateAWG copies 2-0 and 2-p1 on hop 2 with lvl-2 hop2p0/hop2p1, reservation & release of both exits,
  no duplicate key launch when exit_2 is also in pool, signature updates, graceful degradation on exit_2 failure)
- _sync_system_tun sync for slot 1 & slot 2 and live mode switching (manual <-> 2xAWG -> 2xAWG).

Uses real `vless2socks.chain_runtime.build_chain_config` and `signature`, with fake host/processes/PrivateAWG
(no xray, no mihomo, no network, no live files).
"""

import json
import unittest
from pathlib import Path
from unittest import mock

from tests import test_chains_mod as tcm  # noqa: F401 (sets mods/chains on sys.path)

import chains_model  # noqa: E402
import chains_watcher  # noqa: E402
from vless2socks import chain_runtime  # noqa: E402

_PARALLEL0 = chains_watcher.PARALLEL


def setUpModule():
    chains_watcher.PARALLEL = False


def tearDownModule():
    chains_watcher.PARALLEL = _PARALLEL0


def _awg_url(host: str, port: int = 51830, key: str = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=") -> str:
    return (
        f"amneziawg://{key}@{host}:{port}"
        f"?publickey=BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB="
        f"&address=10.8.0.2/32&jc=4&jmin=40&jmax=70&s1=15&s2=25"
        f"&h1=100&h2=200&h3=300&h4=400"
    )


def _base_nodes():
    n = tcm.node
    return [
        n("VLESS-1", 1401, "vless-1", proto="vless", running=True),
        n("VLESS-2", 1402, "vless-2", proto="vless", running=True),
        n("VLESS-3", 1403, "vless-3", proto="vless", running=True),
        n("AWG-In-1", 1501, "awg-in-1", proto="amneziawg", running=True),
        n("AWG-In-2", 1502, "awg-in-2", proto="amneziawg", running=True),
        n("AWG-In-3", 1503, "awg-in-3", proto="amneziawg", running=True),
        n("AWG-Exit-1", 1601, "awg-exit-1", proto="amneziawg", running=True),
        n("AWG-Exit-2", 1602, "awg-exit-2", proto="amneziawg", running=True),
        n("AWG-Exit-3", 1603, "awg-exit-3", proto="amneziawg", running=False),
    ]


def _base_urls():
    return {
        "VLESS-1": "vless://11111111-1111-1111-1111-111111111111@10.10.0.1:443?security=none&type=tcp",
        "VLESS-2": "vless://22222222-2222-2222-2222-222222222222@10.10.0.2:443?security=none&type=tcp",
        "VLESS-3": "vless://33333333-3333-3333-3333-333333333333@10.10.0.3:443?security=none&type=tcp",
        "AWG-In-1": _awg_url("10.15.0.1", 51820),
        "AWG-In-2": _awg_url("10.15.0.2", 51820),
        "AWG-In-3": _awg_url("10.15.0.3", 51820),
        "AWG-Exit-1": _awg_url("10.20.0.1", 51830),
        "AWG-Exit-2": _awg_url("10.20.0.2", 51830),
        "AWG-Exit-3": _awg_url("10.20.0.3", 51830),
    }


class FakeHost(tcm.FakeHost):
    def __init__(self, nodes=None, urls=None):
        super().__init__(_base_nodes() if nodes is None else nodes)
        self.urls = dict(_base_urls() if urls is None else urls)
        self.reserves: list[tuple[str, str]] = []
        self.refuse_reserve: set[str] = set()

    def node_reserve(self, sid, cid="-"):
        self.reserves.append((sid, cid))
        if cid != "-" and sid in self.refuse_reserve:
            return {"ok": False, "error": "reserve refused"}
        for n in self.nodes or []:
            if n["sid"] == sid:
                if cid == "-":
                    n["reserved"] = None
                else:
                    n["reserved"] = {"chain": cid, "name": cid}
                    n["running"] = False
                return {"ok": True}
        return {"ok": False, "error": "no such node"}


class RealConfigRuntime(tcm.FakeRuntime):
    """Uses real `chain_runtime.signature` and `chain_runtime.build_chain_config`,
    while keeping process execution and network probes fake."""

    def __init__(self):
        super().__init__()
        self.alive: dict[int, int] = {
            1401: 20, 1402: 25, 1403: 30,
            1501: 35, 1502: 40, 1503: 45,
            1888: 60, 1889: 65,
        }
        self.built_kw: list[dict] = []
        self.par_ports_alive: set[int] = set()
        self.par_ports_dead: set[int] = set()

    def signature(self, chain, via, urls, **kw):
        return chain_runtime.signature(chain, via, urls, **kw)

    def build_chain_config(self, chain, hop1_port, urls, probe_ports, **kw):
        self.built_kw.append(dict(kw))
        cfg = chain_runtime.build_chain_config(chain, hop1_port, urls, probe_ports, **kw)
        self.probe_hop.update({int(p): k for k, p in enumerate(probe_ports)})
        for spec in (kw.get("parallel") or {}).values():
            if spec.get("probe"):
                self.par_ports_alive.add(int(spec["probe"]))
            for _u, pp in spec.get("members") or []:
                self.par_ports_alive.add(int(pp))
        return cfg

    def probe(self, port, timeout=8.0, hosts=()):
        self.probed.append(port)
        if port in self.par_ports_dead:
            return False, None
        if port in self.par_ports_alive:
            return True, 42
        return super().probe(port, timeout)


class FakeAWG:
    def __init__(self, log: list, chain_dir: Path, name: str, *,
                 fail_launch: set[str] = (), fail_wait: set[str] = ()):
        self.log = log
        self.dir = chain_dir
        self.name = name
        self._fail_launch = set(fail_launch)
        self._fail_wait = set(fail_wait)
        self.up = False
        self.stopped_count = 0
        self.url = None
        self.via = None
        self.port = None

    def launch(self, url, via_port, port=0):
        self.url, self.via, self.port = url, via_port, port
        self.log.append(self)
        if self.name in self._fail_launch:
            raise RuntimeError(f"launch failed for {self.name}")
        self.up = True
        return port

    def wait(self, timeout=15.0):
        if self.name in self._fail_wait:
            raise RuntimeError(f"wait failed for {self.name}")

    def stop(self):
        self.up = False
        self.stopped_count += 1

    def running(self):
        return self.up


def _main_chain_data(hops, port=1888, slot=1, extra_chains=None):
    d = chains_model.empty()
    svc = chains_model.SERVICE_SYSTEM_TUN_2 if slot == 2 else chains_model.SERVICE_SYSTEM_TUN
    c = chains_model.new_chain(d, hops=hops, name="Главный узел" if slot == 1 else "Главный узел 2", auto=True)
    c["port"] = port
    c["service"] = svc
    c["named"] = True
    for ec in (extra_chains or []):
        d["chains"].append(ec)
    return chains_model.normalize(d)


class Base(unittest.TestCase):
    def make(self, data, nodes=None, urls=None, *, fail_launch=(), fail_wait=(),
             port1=1888):
        self.data = data
        self.host = FakeHost(nodes=nodes, urls=urls)
        self.rt = RealConfigRuntime()
        self.clock = tcm.Clock()
        self.logs: list[str] = []
        self.saved_state: list[dict] = []
        self.awgs: list[FakeAWG] = []
        self.w = chains_watcher.Watcher(
            self.host,
            load=lambda: json.loads(json.dumps(self.data)),
            load_apps=lambda: {"apps": []},
            rt=self.rt,
            runtime_dir=lambda: Path("rt"),
            save=self.save,
            save_state=lambda st: self.saved_state.append(json.loads(json.dumps(st))),
            load_state=lambda: {},
            notify=lambda src: None,
            clock=self.clock,
            now_text=lambda: "2026-12-03T00:00:00",
            port_free=lambda p: True,
            sleep=lambda s: None,
            log=self.logs.append,
            awg_factory=lambda d, name: FakeAWG(
                self.awgs, d, name, fail_launch=fail_launch, fail_wait=fail_wait),
            system_tun_port=lambda: port1,
            parallel=False,
        )
        # Keep _sync_system_tun from overwriting hand-crafted test hops unless a test explicitly enables it
        self._orig_sync_st = self.w._sync_system_tun
        self.w._sync_system_tun = lambda data, nodes: None
        return self.w

    def _run_step(self, w):
        with mock.patch.object(chains_model, "parallel_nodes_enabled", return_value=True), \
             mock.patch.object(chains_model, "system_tun_problem", return_value=""):
            return w.step()

    def save(self, data):
        self.data = chains_model.normalize(data)
        return self.data

    def reserved_on_host(self):
        return {n["sid"]: (n.get("reserved") or {}).get("chain") for n in self.host.nodes if n.get("reserved")}


class MainModesRuntimeTest(Base):
    def test_triple_vless_to_awg_config_and_private_awg(self):
        hops = [
            {"kind": "proxy", "ref": "VLESS-1", "auto": True,
             "pool": ["VLESS-1", "VLESS-2", "VLESS-3"],
             "parallel": ["VLESS-2", "VLESS-3"]},
            {"kind": "proxy", "ref": "AWG-Exit-1", "auto": True, "reserve": True,
             "pool": ["AWG-Exit-1"]},
        ]
        d = _main_chain_data(hops, port=1888)
        cid = d["chains"][0]["id"]
        w = self.make(d)

        self.assertEqual(self._run_step(w), "done")

        # Exit AWG reserved and stopped on host; 1 PrivateAWG launched
        self.assertEqual(self.reserved_on_host(), {"AWG-Exit-1": cid})
        exit1_node = next(n for n in self.host.nodes if n["sid"] == "AWG-Exit-1")
        self.assertFalse(exit1_node["running"])
        self.assertEqual(len(self.awgs), 1)
        awg = self.awgs[0]
        self.assertEqual(awg.name, "2-0")
        self.assertEqual(awg.url, self.host.urls["AWG-Exit-1"])
        self.assertTrue(awg.up)

        # Inspect real xray config built by chain_runtime
        cfg = self.rt.started[-1][1]
        out_by_tag = {o["tag"]: o for o in cfg["outbounds"]}
        self.assertEqual(out_by_tag["hop1"]["protocol"], "loopback")
        self.assertEqual(out_by_tag["hop1"]["settings"]["inboundTag"], "lvl-1")
        self.assertEqual(out_by_tag["hop1p0"]["settings"]["servers"][0]["port"], 1401)
        self.assertEqual(out_by_tag["hop1p1"]["settings"]["servers"][0]["port"], 1402)
        self.assertEqual(out_by_tag["hop1p2"]["settings"]["servers"][0]["port"], 1403)
        self.assertEqual(out_by_tag["hop2"]["settings"]["servers"][0]["port"], awg.port)

        # bridge-in routes AWG-Exit-1 server to hop1 (lvl-1) and blocks everything else
        b_rules = [r for r in cfg["routing"]["rules"] if "bridge-in" in (r.get("inboundTag") or [])]
        self.assertTrue(any(r.get("ip") == ["10.20.0.1"] and r.get("port") == "51830"
                            and r.get("outboundTag") == "hop1" for r in b_rules), b_rules)
        self.assertEqual(b_rules[-1]["outboundTag"], "block")
        self.assertEqual(self.rt.built_kw[-1]["bridge_dests"], {1: [("10.20.0.1", 51830)]})
        self.assertEqual(awg.via, self.rt.built_kw[-1]["reserve_bridges"][1])

        st = self.saved_state[-1][cid]
        self.assertTrue(st["ok"])
        self.assertEqual(st["reserved"], ["AWG-Exit-1"])
        self.assertEqual([r["sid"] for r in st["par"]["0"]], ["VLESS-1", "VLESS-2", "VLESS-3"])

        # Steady step: no spurious restart
        self.assertEqual(self._run_step(w), "done")
        self.assertEqual(len(self.rt.started), 1)
        self.assertEqual(len(self.awgs), 1)

    def test_triple_awg_to_awg_starts_all_stopped_entries_and_runs_private_exit(self):
        nodes = _base_nodes()
        for n in nodes:
            if n["sid"] in ("AWG-In-1", "AWG-In-2", "AWG-In-3"):
                n["running"] = False
        hops = [
            {"kind": "proxy", "ref": "AWG-In-1", "auto": True,
             "pool": ["AWG-In-1", "AWG-In-2", "AWG-In-3"],
             "parallel": ["AWG-In-2", "AWG-In-3"]},
            {"kind": "proxy", "ref": "AWG-Exit-1", "auto": True, "reserve": True,
             "pool": ["AWG-Exit-1"]},
        ]
        d = _main_chain_data(hops, port=1888)
        cid = d["chains"][0]["id"]
        w = self.make(d, nodes=nodes)

        # Step 1: all 3 AWG entries are stopped -> all 3 receive NODE_START in one step; exit is reserved, not started
        self._run_step(w)
        self.assertEqual(sorted(self.host.started), [1501, 1502, 1503])
        self.assertNotIn(1601, self.host.started)
        self.assertEqual(self.reserved_on_host(), {"AWG-Exit-1": cid})
        self.assertEqual(len(self.rt.started), 0)

        # Step 2: host brings up the 3 entry AWGs -> chain starts with lvl-1 (3 AWG sockets) + PrivateAWG exit
        for n in self.host.nodes:
            if n["sid"] in ("AWG-In-1", "AWG-In-2", "AWG-In-3"):
                n["running"] = True
        w.check(cid)
        self._run_step(w)

        self.assertEqual(len(self.rt.started), 1)
        self.assertEqual(len(self.awgs), 1)
        awg = self.awgs[0]
        self.assertEqual(awg.name, "2-0")
        self.assertEqual(awg.url, self.host.urls["AWG-Exit-1"])

        cfg = self.rt.started[-1][1]
        out_by_tag = {o["tag"]: o for o in cfg["outbounds"]}
        self.assertEqual(out_by_tag["hop1p0"]["settings"]["servers"][0]["port"], 1501)
        self.assertEqual(out_by_tag["hop1p1"]["settings"]["servers"][0]["port"], 1502)
        self.assertEqual(out_by_tag["hop1p2"]["settings"]["servers"][0]["port"], 1503)
        self.assertEqual(out_by_tag["hop2"]["settings"]["servers"][0]["port"], awg.port)
        self.assertEqual(self.rt.built_kw[-1]["bridge_dests"], {1: [("10.20.0.1", 51830)]})
        st = self.saved_state[-1][cid]
        self.assertTrue(st["ok"])
        self.assertEqual([r["sid"] for r in st["par"]["0"]], ["AWG-In-1", "AWG-In-2", "AWG-In-3"])

    def test_dual_awg_to_dual_awg_two_private_awgs_both_whitelisted_no_key_dup(self):
        hops = [
            {"kind": "proxy", "ref": "AWG-In-1", "auto": True,
             "pool": ["AWG-In-1", "AWG-In-2"],
             "parallel": ["AWG-In-2"]},
            {"kind": "proxy", "ref": "AWG-Exit-1", "auto": True, "reserve": True,
             "pool": ["AWG-Exit-1", "AWG-Exit-2"],
             "parallel": ["AWG-Exit-2"]},
        ]
        d = _main_chain_data(hops, port=1888)
        cid = d["chains"][0]["id"]
        w = self.make(d)

        self.assertEqual(self._run_step(w), "done")

        # Both AWG exits are reserved and stopped on host; neither is NODE_STARTed
        self.assertEqual(self.reserved_on_host(), {"AWG-Exit-1": cid, "AWG-Exit-2": cid})
        for sid in ("AWG-Exit-1", "AWG-Exit-2"):
            node = next(n for n in self.host.nodes if n["sid"] == sid)
            self.assertFalse(node["running"])
        self.assertEqual(self.host.started, [])

        # Exactly 2 PrivateAWG instances (2-0 and 2-p1): NO duplicate candidate 2-1 for AWG-Exit-2!
        self.assertEqual([(a.name, a.url) for a in self.awgs], [
            ("2-0", self.host.urls["AWG-Exit-1"]),
            ("2-p1", self.host.urls["AWG-Exit-2"]),
        ])
        awg1, awg2 = self.awgs
        self.assertTrue(awg1.up and awg2.up)
        self.assertEqual(awg1.via, awg2.via)
        self.assertEqual(awg1.via, self.rt.built_kw[-1]["reserve_bridges"][1])

        # bridge_dests[1] contains servers of BOTH exits
        self.assertEqual(self.rt.built_kw[-1]["bridge_dests"], {
            1: [("10.20.0.1", 51830), ("10.20.0.2", 51830)],
        })

        # Real xray config has lvl-1 (2 AWG entries), lvl-2 (hop2p0=awg1, hop2p1=awg2),
        # par-2-0/par-2-1 probe inbounds, and bridge-in whitelisting BOTH exit IPs
        cfg = self.rt.started[-1][1]
        out_by_tag = {o["tag"]: o for o in cfg["outbounds"]}
        self.assertEqual(out_by_tag["hop1"]["protocol"], "loopback")
        self.assertEqual(out_by_tag["hop1"]["settings"]["inboundTag"], "lvl-1")
        self.assertEqual(out_by_tag["hop1p0"]["settings"]["servers"][0]["port"], 1501)
        self.assertEqual(out_by_tag["hop1p1"]["settings"]["servers"][0]["port"], 1502)

        self.assertEqual(out_by_tag["hop2"]["protocol"], "loopback")
        self.assertEqual(out_by_tag["hop2"]["settings"]["inboundTag"], "lvl-2")
        self.assertEqual(out_by_tag["hop2p0"]["settings"]["servers"][0]["port"], awg1.port)
        self.assertEqual(out_by_tag["hop2p1"]["settings"]["servers"][0]["port"], awg2.port)

        in_tags = {inb["tag"] for inb in cfg["inbounds"]}
        self.assertTrue({"chain-in", "bridge-in", "par-1-0", "par-1-1", "par-2-0", "par-2-1"} <= in_tags, in_tags)

        b_rules = [r for r in cfg["routing"]["rules"] if "bridge-in" in (r.get("inboundTag") or [])]
        allowed_ips = {ip for r in b_rules if r.get("outboundTag") == "hop1" for ip in (r.get("ip") or [])}
        self.assertEqual(allowed_ips, {"10.20.0.1", "10.20.0.2"})
        self.assertEqual(b_rules[-1]["outboundTag"], "block")

        st = self.saved_state[-1][cid]
        self.assertTrue(st["ok"])
        self.assertEqual(st["reserved"], ["AWG-Exit-1", "AWG-Exit-2"])
        self.assertEqual([r["sid"] for r in st["par"]["0"]], ["AWG-In-1", "AWG-In-2"])
        self.assertEqual([r["sid"] for r in st["par"]["1"]], ["AWG-Exit-1", "AWG-Exit-2"])

        # Steady step: no restart
        self.assertEqual(self._run_step(w), "done")
        self.assertEqual(len(self.rt.started), 1)
        self.assertEqual(len(self.awgs), 2)

    def test_dual_awg_parallel_exit_outside_pool_is_reserved_and_released(self):
        hops = [
            {"kind": "proxy", "ref": "AWG-In-1", "auto": True, "pool": ["AWG-In-1", "AWG-In-2"],
             "parallel": ["AWG-In-2"]},
            {"kind": "proxy", "ref": "AWG-Exit-1", "auto": False, "reserve": True,
             "pool": ["AWG-Exit-1"], "parallel": ["AWG-Exit-2"]},
        ]
        d = _main_chain_data(hops, port=1888)
        cid = d["chains"][0]["id"]
        w = self.make(d)

        self._run_step(w)
        self.assertEqual(self.reserved_on_host(), {"AWG-Exit-1": cid, "AWG-Exit-2": cid})
        self.assertEqual([a.name for a in self.awgs], ["2-0", "2-p1"])

        # Remove AWG-Exit-2 from parallel -> released on host, chain restarts with only 2-0
        self.data["chains"][0]["hops"][1].pop("parallel", None)
        self._run_step(w)
        self.assertEqual(self.reserved_on_host(), {"AWG-Exit-1": cid})
        self.assertEqual(len(self.rt.started), 2)
        self.assertEqual([a.name for a in self.awgs[2:]], ["2-0"])
        self.assertEqual(self.rt.built_kw[-1]["bridge_dests"], {1: [("10.20.0.1", 51830)]})

    def test_dual_awg_sig_rebuilds_when_exit2_url_or_member_changes(self):
        hops = [
            {"kind": "proxy", "ref": "AWG-In-1", "auto": True, "pool": ["AWG-In-1", "AWG-In-2"],
             "parallel": ["AWG-In-2"]},
            {"kind": "proxy", "ref": "AWG-Exit-1", "auto": True, "reserve": True,
             "pool": ["AWG-Exit-1", "AWG-Exit-2"], "parallel": ["AWG-Exit-2"]},
        ]
        d = _main_chain_data(hops, port=1888)
        cid = d["chains"][0]["id"]
        w = self.make(d)

        self._run_step(w)
        self.assertEqual(len(self.rt.started), 1)

        # Change exit_2 URL -> signature changes -> chain restarts with new bridge_dests
        self.host.urls["AWG-Exit-2"] = _awg_url("10.20.0.99", 51839)
        self._run_step(w)
        self.assertEqual(len(self.rt.started), 2)
        self.assertEqual(self.rt.built_kw[-1]["bridge_dests"], {
            1: [("10.20.0.1", 51830), ("10.20.0.99", 51839)],
        })

        # Swap exit_2 -> exit_3 -> exit_2 released, exit_3 reserved and started as 2-p1
        self.data["chains"][0]["hops"][1]["parallel"] = ["AWG-Exit-3"]
        self.data["chains"][0]["hops"][1]["pool"] = ["AWG-Exit-1", "AWG-Exit-3"]
        self._run_step(w)
        self.assertEqual(len(self.rt.started), 3)
        self.assertEqual(self.reserved_on_host(), {"AWG-Exit-1": cid, "AWG-Exit-3": cid})
        self.assertEqual(self.rt.built_kw[-1]["bridge_dests"], {
            1: [("10.20.0.1", 51830), ("10.20.0.3", 51830)],
        })

    def test_dual_awg_graceful_degradation_when_exit2_fails_launch(self):
        hops = [
            {"kind": "proxy", "ref": "AWG-In-1", "auto": True, "pool": ["AWG-In-1", "AWG-In-2"],
             "parallel": ["AWG-In-2"]},
            {"kind": "proxy", "ref": "AWG-Exit-1", "auto": True, "reserve": True,
             "pool": ["AWG-Exit-1", "AWG-Exit-2"], "parallel": ["AWG-Exit-2"]},
        ]
        d = _main_chain_data(hops, port=1888)
        cid = d["chains"][0]["id"]
        w = self.make(d, fail_launch={"2-p1"})

        self.assertEqual(self._run_step(w), "done")
        st = self.saved_state[-1][cid]
        self.assertTrue(st["ok"])
        self.assertTrue(st["running"])
        self.assertEqual([p.name for p in w.privates[cid]], ["2-0"])
        self.assertFalse(w._privates_dead(cid))

        # Next step stays up without restart loop
        self.assertEqual(self._run_step(w), "done")
        self.assertEqual(len(self.rt.started), 1)

    def test_dual_awg_graceful_degradation_when_exit2_fails_wait(self):
        hops = [
            {"kind": "proxy", "ref": "AWG-In-1", "auto": True, "pool": ["AWG-In-1", "AWG-In-2"],
             "parallel": ["AWG-In-2"]},
            {"kind": "proxy", "ref": "AWG-Exit-1", "auto": True, "reserve": True,
             "pool": ["AWG-Exit-1", "AWG-Exit-2"], "parallel": ["AWG-Exit-2"]},
        ]
        d = _main_chain_data(hops, port=1888)
        cid = d["chains"][0]["id"]
        w = self.make(d, fail_wait={"2-p1"})

        self.assertEqual(self._run_step(w), "done")
        st = self.saved_state[-1][cid]
        self.assertTrue(st["ok"])
        self.assertTrue(st["running"])
        # Failed 2-p1 was stopped and dropped from w.privates[cid]
        self.assertEqual([p.name for p in w.privates[cid]], ["2-0"])
        self.assertFalse(self.awgs[1].up)
        self.assertFalse(w._privates_dead(cid))

    def test_dual_awg_own_exit1_failure_stops_chain_cleanly(self):
        hops = [
            {"kind": "proxy", "ref": "AWG-In-1", "auto": True, "pool": ["AWG-In-1", "AWG-In-2"],
             "parallel": ["AWG-In-2"]},
            {"kind": "proxy", "ref": "AWG-Exit-1", "auto": True, "reserve": True,
             "pool": ["AWG-Exit-1", "AWG-Exit-2"], "parallel": ["AWG-Exit-2"]},
        ]
        d = _main_chain_data(hops, port=1888)
        cid = d["chains"][0]["id"]
        w = self.make(d, fail_launch={"2-0"})

        self._run_step(w)
        st = self.saved_state[-1][cid]
        self.assertFalse(st["ok"])
        self.assertFalse(st["running"])
        self.assertIn("AmneziaWG", st["error"])
        self.assertIn(cid, self.rt.stopped)

    def test_dual_awg_unreserved_exit2_is_skipped_and_never_started(self):
        hops = [
            {"kind": "proxy", "ref": "AWG-In-1", "auto": True, "pool": ["AWG-In-1", "AWG-In-2"],
             "parallel": ["AWG-In-2"]},
            {"kind": "proxy", "ref": "AWG-Exit-1", "auto": True, "reserve": True,
             "pool": ["AWG-Exit-1", "AWG-Exit-2"], "parallel": ["AWG-Exit-2"]},
        ]
        d = _main_chain_data(hops, port=1888)
        cid = d["chains"][0]["id"]
        w = self.make(d)
        self.host.refuse_reserve.add("AWG-Exit-2")

        self._run_step(w)
        # AWG-Exit-2 was not reserved -> NOT used via host socket, NOT started, only 2-0 runs
        self.assertEqual(self.reserved_on_host(), {"AWG-Exit-1": cid})
        self.assertEqual([a.name for a in self.awgs], ["2-0"])
        self.assertNotIn(1, self.rt.built_kw[-1].get("parallel") or {})
        self.assertTrue(self.saved_state[-1][cid]["ok"])

    def test_sync_system_tun_slots_and_live_mode_switch_manual_to_dual_awg_and_back(self):
        # Start with Main 1 (manual 1-hop VLESS) and Main 2 (manual 1-hop VLESS)
        c2 = {
            "id": "chain-2", "name": "Главный узел 2", "named": True, "auto": True,
            "port": 1889, "service": chains_model.SERVICE_SYSTEM_TUN_2,
            "hops": [{"kind": "proxy", "ref": "VLESS-2", "auto": True, "pool": ["VLESS-2"]}],
        }
        d = _main_chain_data(
            [{"kind": "proxy", "ref": "VLESS-1", "auto": True, "pool": ["VLESS-1"]}],
            port=1888, extra_chains=[c2],
        )
        c1_id = d["chains"][0]["id"]
        w = self.make(d)
        # Restore real _sync_system_tun
        w._sync_system_tun = self._orig_sync_st

        slot_modes = {1: "manual", 2: "manual"}
        sync_calls: list[tuple[int, int]] = []

        def fake_ensure(data, nodes=(), port=None, create=False, slot=1, **_kw):
            sync_calls.append((slot, int(port)))
            ch = chains_model.system_tun_chain(data, slot=slot)
            if ch is None:
                return None, False
            mode = slot_modes[slot]
            if mode == "dual_awg_dual_awg":
                target = [
                    {"kind": "proxy", "ref": "AWG-In-1", "auto": True,
                     "pool": ["AWG-In-1", "AWG-In-2"], "parallel": ["AWG-In-2"]},
                    {"kind": "proxy", "ref": "AWG-Exit-1", "auto": True, "reserve": True,
                     "pool": ["AWG-Exit-1", "AWG-Exit-2"], "parallel": ["AWG-Exit-2"]},
                ]
            else:
                ref = "VLESS-1" if slot == 1 else "VLESS-2"
                target = [{"kind": "proxy", "ref": ref, "auto": True, "pool": [ref]}]
            if ch.get("hops") != target:
                ch["hops"] = target
                return ch, True
            return ch, False

        with mock.patch.object(chains_model, "ensure_system_tun_chain", side_effect=fake_ensure), \
             mock.patch.object(chains_model, "system_tun_port", side_effect=lambda slot=1: 1889 if slot == 2 else 1888), \
             mock.patch.object(chains_model, "system_tun_problem", return_value=""), \
             mock.patch.object(chains_model, "main2_enabled", return_value=True), \
             mock.patch.object(chains_model, "parallel_nodes_enabled", return_value=True):
            # Step 1: both slots manual -> no PrivateAWG, no reserves
            w.step()
            self.assertEqual(sync_calls, [(1, 1888), (2, 1889)])
            self.assertEqual(len(self.awgs), 0)
            self.assertEqual(self.reserved_on_host(), {})

            # Switch slot 1 to dual_awg_dual_awg -> rebuilds xray + reserves & launches 2 PrivateAWGs
            slot_modes[1] = "dual_awg_dual_awg"
            w.step()
            self.assertEqual(self.reserved_on_host(), {"AWG-Exit-1": c1_id, "AWG-Exit-2": c1_id})
            self.assertEqual([a.name for a in self.awgs], ["2-0", "2-p1"])
            self.assertTrue(all(a.up for a in self.awgs))
            self.assertTrue(self.saved_state[-1][c1_id]["ok"])

            # Switch slot 1 back to manual -> stops both PrivateAWGs and releases both AWG reserves
            slot_modes[1] = "manual"
            w.step()
            self.assertEqual(self.reserved_on_host(), {})
            self.assertTrue(all(not a.up for a in self.awgs))
            self.assertTrue(self.saved_state[-1][c1_id]["ok"])

    def test_real_chains_model_integration_all_three_modes_even_with_parallel_nodes_off(self):
        """Full integration with real chains_model.ensure_system_tun_chain, system_tun_problem,
        needed(), and parallel_problem() (even when global parallel_nodes=False)."""
        d = chains_model.empty()
        nodes = _base_nodes()
        with mock.patch.object(chains_model, "system_tun_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "system_tun_mode_sets", return_value=([], [])), \
             mock.patch.object(chains_model, "parallel_nodes_enabled", return_value=False):
            ch, changed = chains_model.ensure_system_tun_chain(
                d, nodes, port=1888, enabled=True, create=True, slot=1)
            self.assertIsNotNone(ch)
            self.assertTrue(changed)
            cid = ch["id"]
            w = self.make(chains_model.normalize(d), nodes=nodes)
            w._sync_system_tun = self._orig_sync_st

            # 1) 3xVLESS -> AWG (even with global parallel_nodes_enabled=False!)
            self.assertEqual(w.step(), "done")
            live1 = [p for p in w.privates[cid] if p.up]
            self.assertEqual(len(live1), 1)  # only the 1 picked exit AWG is reserved (no greedy whole-pool lock!)
            self.assertEqual(live1[0].name, "2-0")
            self.assertTrue(self.saved_state[-1][cid]["ok"])
            self.assertEqual(len(self.saved_state[-1][cid]["par"]["0"]), 3)

        # 2) Switch live to 2xAWG -> 2xAWG via real _sync_system_tun + ensure_system_tun_chain
        # Unused AWGs stayed running; any stopped entry AWG is released & NODE_STARTed
        with mock.patch.object(chains_model, "system_tun_mode", return_value="dual_awg_dual_awg"), \
             mock.patch.object(chains_model, "system_tun_mode_sets", return_value=([], [])), \
             mock.patch.object(chains_model, "parallel_nodes_enabled", return_value=False):
            w.step()
            ch_now = chains_model.find(self.data, cid)
            entry_sids = [ch_now["hops"][0]["ref"]] + list(ch_now["hops"][0].get("parallel") or [])
            self.assertEqual(len(entry_sids), 2)
            res_now = self.reserved_on_host()
            for es in entry_sids:
                self.assertNotIn(es, res_now)
            for n in self.host.nodes:
                if n["sid"] in entry_sids and not n["running"]:
                    self.assertIn(n["port"], self.host.started)
                    n["running"] = True
            w.check(cid)
            self.assertEqual(w.step(), "done")
            live_awgs = [p for p in w.privates[cid] if p.up]
            names = [p.name for p in live_awgs]
            self.assertIn("2-0", names)
            self.assertIn("2-p1", names)
            self.assertEqual(len({p.url for p in live_awgs}), len(live_awgs))  # zero WG key collisions
            self.assertGreaterEqual(len(self.rt.built_kw[-1]["bridge_dests"][1]), 2)
            self.assertTrue(self.saved_state[-1][cid]["ok"])
            self.assertEqual(len(self.saved_state[-1][cid]["par"]["0"]), 2)
            self.assertEqual(len(self.saved_state[-1][cid]["par"]["1"]), 2)

    def test_managed_modes_no_shared_vless_converge_or_deprio_pingpong(self):
        """Regression for live 30s restart ping-pong on Main (chain-22) & Reserve 2 (chain-35):
        1) `_shared_vless_converge` must NOT restart a healthy managed chain (triple_vless_awg) to chase a peer's VLESS.
        2) `apply_reserve_mode` must NOT evict an already-configured running VLESS ref solely due to `deprio_sids`."""
        nodes = [
            tcm.node(f"VLESS-{i}", 1400 + i, f"vless-{i}", proto="vless", running=True)
            for i in range(1, 7)
        ] + [
            tcm.node(f"AWG-Exit-{i}", 1600 + i, f"awg-exit-{i}", proto="amneziawg", running=False)
            for i in range(1, 5)
        ]
        urls = {
            f"AWG-Exit-{i}": _awg_url(f"198.51.100.{20 + i}", 51820 + i, key=f"{chr(64 + i) * 43}=")
            for i in range(1, 5)
        }
        d = chains_model.empty()
        with mock.patch.object(chains_model, "system_tun_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "system_tun_mode_sets", return_value=([], [])), \
             mock.patch.object(chains_model, "reserve_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "reserve_mode_sets", return_value=([], [])), \
             mock.patch.object(chains_model, "reserve_settings",
                               side_effect=lambda slot=1, get=None: {"enabled": True, "stored": True, "default_all": False}), \
             mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
             mock.patch.object(chains_model, "parallel_nodes_enabled", return_value=True):
            c_main, _ = chains_model.ensure_system_tun_chain(d, nodes, port=1888, enabled=True, create=True, slot=1)
            c_rsv1, _ = chains_model.ensure_reserve_chain(d, nodes, enabled=True, create=True, slot=1)
            c_rsv2, _ = chains_model.ensure_reserve_chain(d, nodes, enabled=True, create=True, slot=2)
            self.assertIsNotNone(c_main)
            self.assertIsNotNone(c_rsv1)
            self.assertIsNotNone(c_rsv2)
            cid_m, cid_r1, cid_r2 = c_main["id"], c_rsv1["id"], c_rsv2["id"]
            # Simulate Reserve 2 having picked Reserve 1's active VLESS via _repick_hop1
            r1_ref = c_rsv1["hops"][0]["ref"]
            c_rsv2["hops"][0]["ref"] = r1_ref
            # Re-applying reserve mode must NOT evict the already-running VLESS ref -> no ping-pong
            changed = chains_model.apply_reserve_mode(d, c_rsv2, nodes, slot=2)
            self.assertEqual(c_rsv2["hops"][0]["ref"], r1_ref)

            w = self.make(chains_model.normalize(d), nodes=nodes, urls=urls)
            w._sync_system_tun = self._orig_sync_st
            self.rt.par_ports_alive.update({1401, 1402, 1403, 1404, 1405, 1406, 1888, 1900, 1901})
            self.assertEqual(w.step(), "done")
            starts_after_boot = len(self.rt.built_kw)
            main_ref_before = chains_model.find(self.data, cid_m)["hops"][0]["ref"]
            rsv2_ref_before = chains_model.find(self.data, cid_r2)["hops"][0]["ref"]

            # Advance clock well past Reserve stability threshold & run multiple watcher steps
            for _ in range(5):
                self.clock.now += 40.0
                self.assertEqual(w.step(), "done")

            # Neither Main nor Reserve 2 may have restarted or switched ref due to shared_vless_converge / sync
            self.assertEqual(len(self.rt.built_kw), starts_after_boot)
            self.assertEqual(chains_model.find(self.data, cid_m)["hops"][0]["ref"], main_ref_before)
            self.assertEqual(chains_model.find(self.data, cid_r2)["hops"][0]["ref"], rsv2_ref_before)


if __name__ == "__main__":
    unittest.main()
