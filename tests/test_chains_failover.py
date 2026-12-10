"""Failover sub-chains (SYSTEM_PROFILE_SPEC.md 15.8 C, MODS_CONTRACT.md "Failover sub-chains (10.11.2026)"):
the model (chains_failover + the chains_model hooks), the front and unit configs (vless2socks.chain_front), the
runner (mods/chains/chains_units.py) driven by the Watcher with a fake host / runtime and no threads, the window
(chains_subs_ui in chains_console, built withdrawn) and - when bin/xray.exe is there - the real xray: the front
switched through its API, a unit in killswitch, the 15.7 lock of probe-node. The real xray listens only on free
ports of 127.0.0.1 (outside the ranges of the running app) and is stopped by its own handle."""

import copy
import json
import os
import random
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

if not os.environ.get("V2S_MOD_PORT_CHAINS"):        # never the running app's 10196
    with socket.socket() as _s:
        _s.bind(("127.0.0.1", 0))
        os.environ["V2S_MOD_PORT_CHAINS"] = str(_s.getsockname()[1])

ROOT = Path(__file__).resolve().parent.parent
MOD_DIR = ROOT / "mods" / "chains"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))

import apps_model  # noqa: E402
import chains_failover as cf  # noqa: E402
import chains_model  # noqa: E402
try:
    import chains_subs_ui  # noqa: E402
except ImportError:
    chains_subs_ui = None  # removed with Tkinter UI
import chains_units  # noqa: E402
import chains_watcher  # noqa: E402
from vless2socks import chain_front, chain_runtime  # noqa: E402

# the scenarios below are written for a switch after 2 failed probes; the real threshold is 3 (11.11.2026) and is
# checked by tests/test_chains_drain.py - here the old threshold keeps the scenarios as they are
_OLD_FAILS = cf.FAILS_TO_SWITCH


_OLD_PARALLEL = chains_watcher.PARALLEL


def setUpModule():
    cf.FAILS_TO_SWITCH = 2
    chains_watcher.PARALLEL = False      # scenarios check the order of starts; parallel: tests/test_chains_parallel.py


def tearDownModule():
    cf.FAILS_TO_SWITCH = _OLD_FAILS
    chains_watcher.PARALLEL = _OLD_PARALLEL


def node(sid, port, name, proto="vless", running=True, **kw):
    return dict({"sid": sid, "port": port, "name": name, "running": running, "transitioning": False,
                 "proto": proto}, **kw)


NODES = [node("Proxy-1", 1262, "Финляндия", bridge=True),
         node("Proxy-2", 1310, "Нидерланды", bridge=True),
         node("Proxy-3", 1263, "Германия", bridge=True),
         node("Proxy-77", 1377, "us-socks-5", proto="socks5", running=True),
         node("Proxy-240", 1340, "wg-NL", proto="wireguard", running=True)]
URLS = {"Proxy-77": "socks5://u:p@5.6.7.8:1080", "Proxy-240": "wireguard://secret@1.2.3.4:51820"}
POOL = ["Proxy-1", "Proxy-2", "Proxy-3", "Proxy-4"]          # Proxy-4: not in NODE_LIST until a test adds it


def plain_chains(port=1904):
    d = chains_model.empty()
    c = chains_model.new_chain(d, hops=[{"kind": "proxy", "ref": "Proxy-1", "auto": True, "pool": list(POOL)},
                                        chains_model.hop("proxy", "Proxy-77")], nodes=NODES, auto=True)
    c["port"] = port
    # hop 2 is a SOCKS5 proxy dialled by its URL: a stopped node there (the chain is not in node mode)
    chains_model.set_failover_sets(d, ["all:vless"])         # new subs take Proxy-1..3 (10.11.2026)
    return chains_model.normalize(d)


def service_chains(node_sid="Proxy-77"):
    d = chains_model.empty()
    chains_model.make_onbridge_chain(d, node_sid, NODES)
    chains_model.set_failover_sets(d, ["all:vless"])         # new subs take Proxy-1..3 (10.11.2026)
    return chains_model.normalize(d)


# ── fakes ──
class FakeHost:
    def __init__(self, nodes=NODES):
        self.nodes = [dict(n) for n in nodes]
        self.urls = dict(URLS)
        self.started, self.restarts, self.bridges = [], [], []

    def node_list(self):
        return [dict(n) for n in self.nodes]

    def node_start(self, port):
        self.started.append(port)
        return {"ok": True}

    def node_restart(self, port):
        self.restarts.append(port)
        return {"ok": True}

    def node_conf(self, sid):
        if sid not in self.urls:
            return {"ok": False, "error": "no such node"}
        return {"ok": True, "sid": sid, "url": self.urls[sid]}

    def node_chain_bridge(self, sid, cid, port):
        self.bridges.append((sid, cid, port))
        for n in self.nodes:
            if n["sid"] == sid:
                n["chain_bridge"] = {"chain": cid, "port": port, "name": cid} if port else None
        return {"ok": True}

    def clear_chain_bridge(self, sid):
        return self.node_chain_bridge(sid, "-", 0)

    def node_reserve(self, sid, cid):
        return {"ok": True}


class FakeProcess:
    def __init__(self, rt, pid):
        self.rt, self.id = rt, pid
        self.up = False
        self.config = None

    def start(self, config):
        if self.id in self.rt.fail_start:
            raise chain_runtime.ChainError("xray цепочки завершился")
        self.config = config
        self.up = True
        via = config.get("via")
        for p in config.get("probes") or []:
            self.rt.probe_via[p] = via
        for inb in config.get("inbounds") or []:
            if inb.get("tag") == chain_front.PROBE_NODE:
                self.rt.probe_via[inb["port"]] = via
        self.rt.started.append((self.id, config))

    def stop(self):
        if self.up:
            self.rt.stopped.append(self.id)
        self.up = False

    def running(self):
        return self.up


class FakeRuntime:
    """chain_runtime without xray: a probe through a unit answers as its bridge (`alive`: bridge port -> ms)."""

    ChainError = chain_runtime.ChainError

    def __init__(self):
        self.alive = {1262: 50, 1310: 60, 1263: 70, 1904: 100, 1377: 30, 1340: 30}
        self.started, self.stopped = [], []
        self.probe_via: dict[int, int] = {}
        self.fail_start: set = set()
        self._next = 31000
        self.procs: dict[str, FakeProcess] = {}

    def free_port(self):
        self._next += 1
        return self._next

    def signature(self, chain, via, urls, **kw):
        return json.dumps([chain.get("hops"), via, chain.get("port"), chain.get("bridge_port"), urls,
                           {k: str(v) for k, v in kw.items()}], sort_keys=True, ensure_ascii=False)

    def build_chain_config(self, chain, hop1_port, urls, probe_ports, **kw):
        return {"via": hop1_port, "port": chain.get("port"), "bridge_port": kw.get("bridge_port"),
                "ref": chain["hops"][0]["ref"], "probes": list(probe_ports), "n_urls": len(urls),
                "exit_port": kw.get("exit_port"), "dests": kw.get("bridge_dests"),
                "inbounds": [{"tag": "chain-in", "port": chain.get("port")}], "outbounds": [{"tag": "hop1"}],
                "routing": {"rules": []}}

    def ChainProcess(self, pid, runtime_dir):
        self.procs[pid] = FakeProcess(self, pid)
        return self.procs[pid]

    def probe(self, port, timeout=8.0):
        via = self.probe_via.get(port, port)
        return (True, self.alive[via]) if via in self.alive else (False, None)

    def exit_ip(self, port, timeout=10.0):
        return {"ip": "185.1.1.1", "country": "Netherlands", "flag": "🇳🇱"}

    def kill_orphans(self, runtime_dir):
        return 0

    # the running process of `pid` and its config
    def config(self, pid):
        p = self.procs.get(pid)
        return p.config if p is not None and p.up else None


class FakeHandler:
    """chain_front.add_unit / remove_unit of the running front (HandlerService): records the calls."""

    def __init__(self):
        self.ok = True
        self.calls = []

    def add_unit(self, xray, api_port, uid, port, bridge_port=0, bridge=False, replace=False):
        self.calls.append(("ado", api_port, uid, port, bridge_port, bridge, replace))
        return self.ok

    def remove_unit(self, xray, api_port, uid, bridge=False):
        self.calls.append(("rmo", api_port, uid, bridge))
        return self.ok


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class RunnerBase(unittest.TestCase):
    def make(self, chains=None, nodes=NODES, switch_ok=True, threads=False, warmup_s=0):
        self.data = chains or plain_chains()
        self.host = FakeHost(nodes)
        self.rt = FakeRuntime()
        self.clock = Clock()
        self.switches = []
        self.saved_state = []
        self.saved = []

        def switch(xray, api_port, active, bridge):
            self.switches.append((api_port, active, bridge))
            return switch_ok

        def measure(port, host, sport, sni, tls, timeout, socks=False):
            via = self.rt.probe_via.get(port, port)
            self.measured.append((port, host, sport, socks))
            return self.rt.alive[via] / 1000.0 if via in self.rt.alive else None

        self.measured = []
        self.handler = FakeHandler()
        self.logs = []
        self.w = chains_watcher.Watcher(
            self.host, load=lambda: json.loads(json.dumps(self.data)), load_apps=lambda: apps_model.empty(),
            rt=self.rt, runtime_dir=lambda: Path("rt"), save=self.save,
            save_state=lambda st: self.saved_state.append(json.loads(json.dumps(st))), load_state=lambda: {},
            notify=lambda src: None, clock=self.clock, now_text=lambda: "2026-11-10T12:00:00",
            port_free=lambda p: True, sleep=lambda s: None,
            units={"threads": threads, "switch": switch, "measure": measure, "xray": "xray.exe", "tick_s": 0.05,
                   "handler": self.handler, "warmup_s": warmup_s,     # warm-up: tests/test_chains_warmup.py
                   # no real socket (a refused connect takes ~1 s on Windows) / no real system_profiles.json
                   "port_open": lambda p: True, "profiles": lambda p: {1377: [5], 1340: [6]}.get(p, [])})
        self.u = self.w.units
        self.u.log = self.logs.append
        return self.w

    def save(self, data):
        self.data = chains_model.normalize(data)
        self.saved.append(self.data)
        return self.data

    def chain(self):
        return self.data["chains"][0]

    def cid(self):
        return self.chain()["id"]

    def add_subs(self, n=1):
        for _ in range(n):
            cf.add_sub(self.data["chains"][0], NODES, None, self.data)
        self.data = chains_model.normalize(self.data)

    def unit_cfg(self, uid):
        return self.rt.config(chain_front.unit_dir(self.cid(), uid))

    def front_cfg(self):
        return self.rt.config(chain_front.front_dir(self.cid()))

    def state(self):
        return self.w.state_of(self.cid())

    def fronts(self):
        return sum(1 for s in self.rt.started if s[0].endswith(".front"))


# ── the model ──
class ModelTest(unittest.TestCase):
    def test_add_up_to_three_with_different_bridges(self):
        d = plain_chains()
        c = d["chains"][0]
        refs = [cf.add_sub(c, NODES, None, d)["ref"] for _ in range(2)]
        self.assertEqual(refs, ["Proxy-2", "Proxy-3"])                # every unit its own bridge
        before = copy.deepcopy(c)
        with self.assertRaises(ValueError):                           # failover sets used up: never shared
            cf.add_sub(c, NODES, None, d)
        self.assertEqual(c, before)
        more = NODES + [node("Proxy-5", 1390, "Швеция")]
        self.assertEqual(cf.add_sub(c, more, None, d)["ref"], "Proxy-5")
        self.assertEqual(len(c["subs"]), 3)
        self.assertEqual([u["id"] for u in cf.units(c)], ["unit-1", "unit-2", "unit-3", "unit-4"])
        # no limit on the count (17.11.2026): a 4th, 5th sub - as long as a free bridge is there
        more += [node("Proxy-6", 1391, "Норвегия"), node("Proxy-7", 1392, "Дания")]
        self.assertEqual([cf.add_sub(c, more, None, d)["ref"] for _ in range(2)], ["Proxy-6", "Proxy-7"])
        self.assertEqual(len(c["subs"]), 5)
        n = chains_model.normalize(json.loads(json.dumps(d)))["chains"][0]      # normalize keeps them all
        self.assertEqual([s["id"] for s in n["subs"]], ["unit-2", "unit-3", "unit-4", "unit-5", "unit-6"])

    def test_sub_problem(self):
        d = plain_chains()
        c = d["chains"][0]
        self.assertEqual(cf.sub_problem(c, NODES), "")
        c["hops"][0]["lock"] = True
        self.assertIn("🔒", cf.sub_problem(c, NODES))
        c["hops"][0].pop("lock")
        c["hops"][1]["reserve"] = True
        self.assertIn("резервные", cf.sub_problem(c, NODES))
        g = {"hops": [{"kind": "group", "ref": "discord1.vless"}, {"kind": "proxy", "ref": "Proxy-77"}]}
        self.assertIn("группа", cf.sub_problem(g, NODES))
        self.assertIn("нет звеньев", cf.sub_problem({"hops": []}))

    def test_service_chain_gets_a_manual_sub_and_the_onbridge_sync_keeps_it(self):
        """Any chain may get a sub-chain, the service On-Bridge one too (17.11.2026): add_sub has no service gate,
        and neither make_onbridge_chain (the existing chain is returned), set_onbridge_pool (only hop 1) nor
        normalize drop the user's units."""
        d = service_chains()
        c = d["chains"][0]
        self.assertTrue(chains_model.is_service(c))
        self.assertEqual(cf.sub_problem(c, NODES), "")
        sub = cf.add_sub(c, NODES, None, d)
        self.assertTrue(sub["ref"])
        self.assertNotEqual(sub["ref"], c["hops"][0]["ref"])
        self.assertIs(chains_model.make_onbridge_chain(d, "Proxy-77", NODES), c)
        chains_model.set_onbridge_pool(d, "Proxy-77", nodes=NODES)
        n = chains_model.normalize(json.loads(json.dumps(d)))["chains"][0]
        self.assertEqual(n.get("service"), chains_model.SERVICE_ONBRIDGE)
        self.assertEqual([s["id"] for s in n["subs"]], [sub["id"]])
        self.assertEqual(n["subs"][0]["ref"], sub["ref"])

    def test_normalize_keeps_and_cleans(self):
        d = plain_chains()
        c = d["chains"][0]
        cf.add_sub(c, NODES, None, d)
        c["unit"]["port"], c["subs"][0]["port"] = 1950, 1951
        c["subs"].append({"id": "unit-2", "ref": "Proxy-3", "port": 1952})        # a repeated id: dropped
        c["subs"].append({"id": "junk", "ref": "Proxy-3"})                         # a bad id: dropped
        c["subs"].append({"id": "unit-9", "ref": "", "port": 1953})                # no ref: dropped
        c["subs"].append({"id": "unit-7", "ref": "Proxy-3", "port": 1904})         # the chain's port: cleared
        n = chains_model.normalize(d)["chains"][0]
        self.assertEqual(n["unit"], {"id": "unit-1", "port": 1950, "bridge_port": 0})
        self.assertEqual([{k: v for k, v in s.items() if k != "hop"} for s in n["subs"]],
                         [{"id": "unit-2", "ref": "Proxy-2", "port": 1951, "bridge_port": 0},
                                     {"id": "unit-7", "ref": "Proxy-3", "port": 0, "bridge_port": 0}])
        self.assertEqual(n["port"], 1904)                              # the public port is never the one cleared
        # a broken "subs" never costs the chain
        d2 = json.loads(json.dumps(d))
        d2["chains"][0]["subs"] = "junk"
        n2 = chains_model.normalize(d2)["chains"][0]
        self.assertNotIn("subs", n2)
        self.assertNotIn("unit", n2)
        self.assertEqual(n2["hops"][0]["ref"], "Proxy-1")

    def test_remove_and_swap(self):
        d = plain_chains()
        c = d["chains"][0]
        cf.add_sub(c, NODES, None, d)
        cf.add_sub(c, NODES, None, d)
        c["unit"]["port"], c["subs"][0]["port"], c["subs"][1]["port"] = 1950, 1951, 1952
        self.assertTrue(cf.swap(c, "unit-3"))
        self.assertEqual(c["hops"][0]["ref"], "Proxy-3")
        self.assertEqual(c["unit"], {"id": "unit-3", "port": 1952, "bridge_port": 0})
        self.assertEqual({k: v for k, v in c["subs"][1].items() if k != "hop"},
                         {"id": "unit-1", "ref": "Proxy-1", "port": 1950, "bridge_port": 0})
        self.assertFalse(cf.swap(c, "unit-1-nope"))
        self.assertTrue(cf.remove_sub(c, "unit-2"))
        self.assertFalse(cf.remove_sub(c, "unit-3"))                    # the main unit is not a sub
        self.assertTrue(cf.remove_sub(c, "unit-1"))
        self.assertNotIn("subs", c)                                     # the last one: a plain chain again
        self.assertNotIn("unit", c)

    def test_unit_ports_and_chain_ports(self):
        d = plain_chains()
        c = d["chains"][0]
        cf.add_sub(c, NODES, None, d)
        self.assertTrue(cf.allocate_unit_ports(d, c["id"], [1900], is_free=lambda p: True))
        self.assertEqual((c["unit"]["port"], c["subs"][0]["port"]), (1901, 1902))   # not 1900 (node), not 1904
        self.assertFalse(cf.allocate_unit_ports(d, c["id"], [1900], is_free=lambda p: True))   # stable
        other = chains_model.new_chain(d, hops=[chains_model.hop("proxy", "Proxy-2")], nodes=NODES)
        self.assertEqual(chains_model.allocate_port(d, other["id"], [1900], lambda p: True), 1903)
        # node mode: the units' bridge ports, and a chain's bridge port never takes them
        self.assertTrue(cf.allocate_unit_ports(d, c["id"], [], is_free=lambda p: True, node_mode=True))
        self.assertEqual((c["unit"]["bridge_port"], c["subs"][0]["bridge_port"]), (2000, 2001))
        self.assertEqual(chains_model.allocate_bridge_port(d, other["id"], lambda p: True), 2002)

    def test_merge_by_unit_id(self):
        """The runner swaps the roles while the window adds a sub: both stay (merge3 by `unit-` id)."""
        d = plain_chains()
        c = d["chains"][0]
        cf.add_sub(c, NODES, None, d)
        base = chains_model.normalize(d)
        theirs = copy.deepcopy(base)
        cf.swap(theirs["chains"][0], "unit-2")                          # the runner
        mine = copy.deepcopy(base)
        cf.add_sub(mine["chains"][0], NODES, None, mine)                # the window
        out = chains_model.normalize(chains_model.merge3(base, mine, theirs, prefer="mine"))["chains"][0]
        self.assertEqual(out["unit"]["id"], "unit-2")
        self.assertEqual(out["hops"][0]["ref"], "Proxy-2")
        self.assertEqual([s["id"] for s in out["subs"]], ["unit-1", "unit-3"])

    def test_health_machine(self):
        a, b = cf.UnitHealth("unit-1"), cf.UnitHealth("unit-2")
        health = {"unit-1": a, "unit-2": b}
        self.assertEqual(cf.choose_active("unit-1", health), "unit-1")    # not checked yet: the main one stays
        self.assertFalse(cf.record(a, False, None))                       # one lost probe is not a failure
        self.assertFalse(cf.record(b, True, 80))
        self.assertEqual(cf.choose_active("unit-1", health), "unit-1")
        self.assertTrue(cf.record(a, False, None))                        # two in a row: killswitch
        self.assertTrue(a.kill)
        self.assertFalse(cf.record(a, True, 10))                          # a closed unit is not probed open
        self.assertEqual(cf.choose_active("unit-1", health), "unit-2")
        cf.record(b, False, None)
        cf.record(b, False, None)
        self.assertIsNone(cf.choose_active("unit-2", health))             # all down: block
        cf.lift(a, 40)
        self.assertEqual(cf.choose_active(None, health), "unit-1")


# ── the front / unit configs ──
class FrontConfigTest(unittest.TestCase):
    UNITS = [{"id": "unit-1", "port": 1950, "bridge_port": 2010}, {"id": "unit-2", "port": 1951, "bridge_port": 2011}]

    def test_ordinary_front(self):
        cfg = chain_front.build_front_config(1904, self.UNITS, "unit-2", 41000)
        self.assertEqual(cfg["outbounds"][0]["tag"], "block")             # what no rule takes is dropped
        self.assertEqual([o["tag"] for o in cfg["outbounds"]], ["block", "unit-1.c", "unit-2.c"])
        self.assertEqual(cfg["outbounds"][2]["settings"]["servers"][0], {"address": "127.0.0.1", "port": 1951})
        self.assertEqual(cfg["routing"]["balancers"], [{"tag": "bal-chain", "selector": ["unit-2.c"]}])
        self.assertEqual(cfg["routing"]["rules"], [{"type": "field", "inboundTag": ["chain-in", "chain-http"],
                                                    "balancerTag": "bal-chain"}])
        self.assertEqual(cfg["api"], {"tag": "api", "listen": "127.0.0.1:41000", "services": ["RoutingService", "HandlerService"]})
        self.assertEqual([(i["tag"], i["port"]) for i in cfg["inbounds"]], [("chain-in", 1904), ("chain-http", 11904)])
        self.assertTrue(all("sniffing" not in i for i in cfg["inbounds"]))
        self.assertEqual(chain_front.front_units(cfg), {"unit-1": (1950, 0), "unit-2": (1951, 0)})

    def test_node_front_keeps_the_lock(self):
        cfg = chain_front.build_front_config(1904, self.UNITS, None, 41000, 2005, [("5.6.7.8", 1080)])
        self.assertEqual(cfg["routing"]["balancers"], [{"tag": "bal-chain", "selector": ["block"]},
                                                       {"tag": "bal-bridge", "selector": ["block"]}])
        rules = [r for r in cfg["routing"]["rules"] if r["inboundTag"] == ["bridge-in"]]
        self.assertEqual(rules, [{"type": "field", "inboundTag": ["bridge-in"], "ip": ["5.6.7.8"], "port": "1080",
                                  "balancerTag": "bal-bridge"},
                                 {"type": "field", "inboundTag": ["bridge-in"], "outboundTag": "block"}])
        bridge_in = next(i for i in cfg["inbounds"] if i["tag"] == "bridge-in")
        self.assertEqual((bridge_in["port"], bridge_in["settings"]["udp"]), (2005, True))
        self.assertNotIn("sniffing", bridge_in)
        self.assertEqual(chain_front.front_units(cfg), {"unit-1": (1950, 2010), "unit-2": (1951, 2011)})
        with self.assertRaises(chain_runtime.ChainError):               # fail closed: no server, no bridge port
            chain_front.build_front_config(1904, self.UNITS, None, 41000, 2005, [])

    def test_unit_config_killswitch_and_probe_node(self):
        base = chain_runtime.build_chain_config(
            {"port": 1950, "hops": [{"kind": "proxy", "ref": "Proxy-1"}, {"kind": "proxy", "ref": "Proxy-77"}]},
            1262, [], [41001, 41002], exit_port=1377, bridge_port=2010, node_hop=1,
            bridge_dests={1: [("5.6.7.8", 1080)]})
        before = json.dumps(base, sort_keys=True)
        cfg = chain_front.unit_config(base, kill=True, probe_node=(41003, "hop1", [("5.6.7.8", 1080)]))
        self.assertEqual(json.dumps(base, sort_keys=True), before)       # a copy
        self.assertEqual(cfg["routing"]["rules"][0], {"type": "field", "outboundTag": "block",
                                                      "inboundTag": ["chain-in", "chain-http", "bridge-in"]})
        self.assertTrue(chain_front.killed(cfg))
        pn = next(i for i in cfg["inbounds"] if i["tag"] == "probe-node")
        self.assertEqual(pn["port"], 41003)
        self.assertNotIn("sniffing", pn)
        lock = [r for r in cfg["routing"]["rules"] if r["inboundTag"] == ["probe-node"]]
        self.assertEqual(lock, [{"type": "field", "inboundTag": ["probe-node"], "ip": ["5.6.7.8"], "port": "1080",
                                 "outboundTag": "hop1"},
                                {"type": "field", "inboundTag": ["probe-node"], "outboundTag": "block"}])
        self.assertEqual(sum(o["tag"] == "block" for o in cfg["outbounds"]), 1)
        opened = chain_front.unit_config(base, kill=False, probe_node=(41003, "hop1", [("5.6.7.8", 1080)]))
        self.assertFalse(chain_front.killed(opened))
        plain = chain_runtime.build_chain_config({"port": 1950, "hops": [{"kind": "proxy", "ref": "Proxy-1"}]},
                                                 1262, [], [41001])
        killed = chain_front.unit_config(plain, kill=True)
        self.assertEqual(killed["routing"]["rules"][0]["inboundTag"], ["chain-in", "chain-http"])
        self.assertIn("block", [o["tag"] for o in killed["outbounds"]])
        self.assertEqual(killed["outbounds"][0]["tag"], "hop1")         # the default outbound stays

    def test_api_bo(self):
        self.assertEqual(chain_front.api_bo_args("x.exe", 41000, "bal-chain", "unit-2.c"),
                         ["x.exe", "api", "bo", "--server=127.0.0.1:41000", "-b", "bal-chain", "unit-2.c"])
        calls = []

        class R:
            def __init__(self, code):
                self.returncode = code

        def run(args, **kw):
            calls.append(args[-1])
            return R(0)
        self.assertTrue(chain_front.switch("x.exe", 41000, "unit-2", True, run=run))
        self.assertEqual(calls, ["unit-2.c", "unit-2.b"])
        self.assertFalse(chain_front.switch("x.exe", 41000, None, False, run=lambda a, **k: R(1)))

        def boom(args, **kw):
            raise OSError("no xray")
        self.assertFalse(chain_front.switch("x.exe", 41000, None, True, run=boom))

    def test_api_ado_rmo(self):
        self.assertEqual(chain_front.api_ado_args("x.exe", 41000),
                         ["x.exe", "api", "ado", "--server=127.0.0.1:41000", "stdin:"])
        self.assertEqual(chain_front.api_rmo_args("x.exe", 41000, ["unit-2.c", "unit-2.b"]),
                         ["x.exe", "api", "rmo", "--server=127.0.0.1:41000", "unit-2.c", "unit-2.b"])
        calls = []

        class R:
            def __init__(self, code):
                self.returncode = code

        def run(args, **kw):
            calls.append((args[2], args[4:], json.loads(kw["input"]) if kw.get("input") else None))
            return R(0)
        self.assertTrue(chain_front.add_unit("x.exe", 41000, "unit-3", 1952, 2012, bridge=True, run=run))
        self.assertEqual(calls, [("ado", ["stdin:"],
                                  {"outbounds": chain_front.unit_outbounds("unit-3", 1952, 2012, True)})])
        self.assertEqual([o["tag"] for o in calls[0][2]["outbounds"]], ["unit-3.c", "unit-3.b"])
        calls.clear()
        self.assertTrue(chain_front.add_unit("x.exe", 41000, "unit-3", 1953, 0, replace=True, run=run))
        self.assertEqual([(c[0], c[1]) for c in calls], [("rmo", ["unit-3.c"]), ("ado", ["stdin:"])])
        calls.clear()
        self.assertTrue(chain_front.remove_unit("x.exe", 41000, "unit-3", bridge=True, run=run))
        self.assertEqual(calls, [("rmo", ["unit-3.c", "unit-3.b"], None)])
        calls.clear()
        self.assertFalse(chain_front.add_unit("x.exe", 41000, "unit-3", 0, run=run))       # no port: never sent
        self.assertEqual(calls, [])
        self.assertFalse(chain_front.remove_unit("x.exe", 41000, "unit-3", run=lambda a, **k: R(1)))

        def boom(args, **kw):
            raise OSError("no xray")
        self.assertFalse(chain_front.add_unit("x.exe", 41000, "unit-3", 1952, run=boom))


# ── the runner ──
class RunnerTest(RunnerBase):
    def test_starts_the_front_and_the_units(self):
        self.make()
        self.add_subs(2)
        self.assertEqual(self.w.step(), "done")
        c = self.chain()
        ports = [c["unit"]["port"]] + [s["port"] for s in c["subs"]]
        self.assertEqual(len(set(ports)), 3)
        self.assertNotIn(1904, ports)
        for uid, via in (("unit-1", 1262), ("unit-2", 1310), ("unit-3", 1263)):
            cfg = self.unit_cfg(uid)
            self.assertEqual(cfg["via"], via)                            # every unit its own bridge
            self.assertFalse(chain_front.killed(cfg))
            self.assertEqual(cfg["n_urls"], 1)                           # hop 2 dialled by its URL
        front = self.front_cfg()
        self.assertEqual(front["inbounds"][0]["port"], 1904)            # the public port is the front's
        self.assertEqual(front["routing"]["balancers"][0]["selector"], ["unit-1.c"])
        self.assertNotIn(self.cid(), self.w.procs)                      # no plain process of the chain
        self.assertTrue(self.w.is_running(self.cid()))
        self.u.tick(self.cid())
        st = self.state()
        self.assertEqual((st["ok"], st["ping_ms"], st["active"]), (True, 50, "unit-1"))
        self.assertEqual([(u["id"], u["ok"], u["kill"]) for u in st["units"]],
                         [("unit-1", True, False), ("unit-2", True, False), ("unit-3", True, False)])
        self.assertEqual(self.switches, [])

    def test_one_hop_chain_with_subs_runs(self):
        """A chain of ONE hop gets subs too (17.11.2026): a sub is an alternative hop 1 alone (no hops 2..N); every
        unit its own bridge, its own ports, the front on the public port; the real xray config of such a unit builds."""
        d = chains_model.empty()
        c = chains_model.new_chain(d, hops=[{"kind": "proxy", "ref": "Proxy-1", "auto": True, "pool": list(POOL)}],
                                   nodes=NODES, auto=True)
        c["port"] = 1904
        chains_model.set_failover_sets(d, ["all:vless"])
        d = chains_model.normalize(d)
        c = d["chains"][0]
        self.assertEqual(cf.sub_problem(c, NODES), "")
        self.assertEqual([cf.add_sub(c, NODES, None, d)["ref"] for _ in range(2)], ["Proxy-2", "Proxy-3"])
        self.make(chains=chains_model.normalize(d))
        self.assertEqual(self.w.step(), "done")
        c = self.chain()
        self.assertEqual(len(c["hops"]), 1)
        ports = [c["unit"]["port"]] + [s["port"] for s in c["subs"]]
        self.assertEqual(len(set(ports)), 3)
        self.assertNotIn(1904, ports)
        for uid, via in (("unit-1", 1262), ("unit-2", 1310), ("unit-3", 1263)):
            cfg = self.unit_cfg(uid)
            self.assertEqual((cfg["via"], cfg["n_urls"], len(cfg["probes"])), (via, 0, 1))
        self.assertEqual(self.front_cfg()["inbounds"][0]["port"], 1904)
        self.u.tick(self.cid())
        self.assertEqual([(u["id"], u["ok"]) for u in self.state()["units"]],
                         [("unit-1", True), ("unit-2", True), ("unit-3", True)])
        # the real config of a one-hop unit: hop 1 - its own bridge socket, no dialled hops
        uc = cf.unit_chain(c, "unit-2")
        uc["port"] = c["subs"][0]["port"]
        real = chain_runtime.build_chain_config(uc, 1310, [], [41001])
        unit = chain_front.unit_config(real, kill=False)
        self.assertIn("chain-in", [i.get("tag") for i in unit["inbounds"]])

    def test_more_subs_than_the_old_limit_run(self):
        """No limit on the count (17.11.2026): 5 subs - 6 units, every one its own bridge and ports."""
        more = NODES + [node(f"Proxy-{k}", 1390 + k, f"B{k}", bridge=True) for k in (5, 6, 7)]
        d = plain_chains()
        c = d["chains"][0]
        refs = [cf.add_sub(c, more, None, d)["ref"] for _ in range(5)]
        self.assertEqual(len(set(refs) | {c["hops"][0]["ref"]}), 6)
        self.make(chains=chains_model.normalize(d), nodes=more)
        self.assertEqual(self.w.step(), "done")
        c = self.chain()
        self.assertEqual(len(c["subs"]), 5)
        ports = [c["unit"]["port"]] + [s["port"] for s in c["subs"]]
        self.assertEqual(len(set(ports)), 6)
        self.assertTrue(all(ports))
        self.assertEqual(len({u["id"] for u in cf.units(c)}), 6)
        for u in cf.units(c):
            self.assertTrue(self.unit_cfg(u["id"]))

    def test_two_failures_switch_to_the_lowest_ping_and_swap_roles(self):
        self.make()
        self.add_subs(2)
        self.w.step()
        self.u.tick(self.cid())
        api = self.u.runs[self.cid()].api_port
        front_starts = sum(1 for s in self.rt.started if s[0].endswith(".front"))
        del self.rt.alive[1262]                                         # the bridge of the main unit dies
        self.u.tick(self.cid())
        self.assertEqual(self.switches, [])                             # one lost probe: nothing yet
        self.u.tick(self.cid())
        self.assertEqual(self.switches, [(api, "unit-2", False)])       # 60 ms < 70 ms: unit-2
        c = self.chain()                                                # roles swapped and stored
        self.assertEqual((c["unit"]["id"], c["hops"][0]["ref"]), ("unit-2", "Proxy-2"))
        self.assertEqual([(s["id"], s["ref"]) for s in c["subs"]], [("unit-1", "Proxy-1"), ("unit-3", "Proxy-3")])
        self.assertTrue(chain_front.killed(self.unit_cfg("unit-1")))     # the broken one is closed at once
        self.assertEqual(sum(1 for s in self.rt.started if s[0].endswith(".front")), front_starts)   # no restart
        st = self.state()
        self.assertEqual((st["active"], st["ok"], st["ping_ms"]), ("unit-2", True, 60))
        self.assertTrue(next(u for u in st["units"] if u["id"] == "unit-1")["kill"])
        # the re-pick: Proxy-1 is dead, Proxy-3 is used by unit-3 - the free running ones first, then the used
        self.rt.alive[1264] = 40
        self.host.nodes.append(node("Proxy-4", 1264, "Польша", bridge=True))
        self.u.runs[self.cid()].nodes = self.host.node_list()
        self.assertTrue(self.u.repick(self.cid(), "unit-1"))
        self.assertEqual(next(s for s in self.chain()["subs"] if s["id"] == "unit-1")["ref"], "Proxy-4")
        cfg = self.unit_cfg("unit-1")
        self.assertEqual(cfg["via"], 1264)
        self.assertFalse(chain_front.killed(cfg))                        # lifted after the end-to-end probe
        self.assertEqual(self.switches[-1][1], "unit-2")                # the active one stays
        self.assertEqual(self.chain()["unit"]["id"], "unit-2")

    def test_killswitch_is_lifted_only_after_the_end_to_end_probe(self):
        self.make()
        self.add_subs(1)
        self.w.step()
        del self.rt.alive[1262]
        self.u.tick(self.cid())
        self.u.tick(self.cid())
        self.assertTrue(chain_front.killed(self.unit_cfg("unit-1")))
        # a bridge answers its own probe, but the unit through it does not (e.g. hop 2 refuses it)
        real_probe = self.rt.probe
        self.rt.alive[1264] = 40
        self.host.nodes.append(node("Proxy-4", 1264, "Польша", bridge=True))
        self.u.runs[self.cid()].nodes = self.host.node_list()
        self.rt.probe = lambda port, timeout=8.0: (False, None) if port in self.unit_cfg("unit-1")["probes"] \
            else real_probe(port, timeout)
        self.assertFalse(self.u.repick(self.cid(), "unit-1"))
        self.assertTrue(chain_front.killed(self.unit_cfg("unit-1")))     # still closed
        self.assertTrue(self.u.runs[self.cid()].health["unit-1"].kill)
        self.assertIn("не довозит", self.u.runs[self.cid()].health["unit-1"].error)
        self.rt.probe = real_probe
        self.assertTrue(self.u.repick(self.cid(), "unit-1"))
        self.assertFalse(chain_front.killed(self.unit_cfg("unit-1")))

    def test_all_down_sends_the_front_to_block_and_comes_back(self):
        self.make()
        self.add_subs(1)
        self.w.step()
        api = self.u.runs[self.cid()].api_port
        for port in (1262, 1310, 1263):
            del self.rt.alive[port]
        self.u.tick(self.cid())
        self.u.tick(self.cid())
        self.assertEqual(self.switches[-1], (api, None, False))          # blackhole: nobody goes direct
        st = self.state()
        self.assertFalse(st["ok"])
        self.assertIn("killswitch цепочки", st["error"])
        self.assertTrue(all(u["kill"] for u in st["units"]))
        self.assertFalse(self.u.repick(self.cid(), "unit-1"))           # no live bridge: stays closed
        self.rt.alive[1310] = 60                                        # a bridge is back - but unit-2 holds it:
        self.assertFalse(self.u.repick(self.cid(), "unit-1"))           # never shared (17.11.2026)
        self.rt.alive[1262] = 50                                        # its own bridge is back
        self.assertTrue(self.u.repick(self.cid(), "unit-1"))
        self.assertEqual(self.switches[-1], (api, "unit-1", False))
        self.assertEqual(self.unit_cfg("unit-1")["via"], 1262)
        self.assertTrue(self.state()["ok"])

    def test_api_failure_restarts_the_front_with_the_new_selector(self):
        self.make(switch_ok=False)
        self.add_subs(1)
        self.w.step()
        del self.rt.alive[1262]
        self.u.tick(self.cid())
        self.u.tick(self.cid())
        self.assertEqual(self.front_cfg()["routing"]["balancers"][0]["selector"], ["unit-2.c"])

    def test_add_and_remove_change_the_running_front_without_a_restart(self):
        self.make()
        self.add_subs(1)
        self.w.step()
        run = self.u.runs[self.cid()]
        api = run.api_port
        self.assertEqual(self.fronts(), 1)
        self.w.check()
        self.w.step()
        self.assertEqual((self.fronts(), self.handler.calls), (1, []))  # nothing changed: nothing done
        self.add_subs(1)
        self.w.check()
        self.w.step()
        self.assertEqual(self.fronts(), 1)                              # added through the API: no restart
        port3 = next(s for s in self.chain()["subs"] if s["id"] == "unit-3")["port"]
        self.assertEqual(self.handler.calls, [("ado", api, "unit-3", port3, 0, False, False)])
        self.assertEqual(run.front_units["unit-3"], (port3, 0))
        self.assertIsNotNone(self.unit_cfg("unit-3"))                   # its own xray runs
        self.handler.calls.clear()
        cf.remove_sub(self.chain(), "unit-3")
        self.w.check()
        self.w.step()
        self.assertEqual(self.fronts(), 1)                              # removed through the API: no restart
        self.assertEqual(self.handler.calls, [("rmo", api, "unit-3", False)])
        self.assertNotIn("unit-3", run.front_units)
        self.assertIn(chain_front.unit_dir(self.cid(), "unit-3"), self.rt.stopped)
        self.assertEqual(self.switches, [])

    def test_a_removed_active_unit_is_switched_away_first_then_removed(self):
        self.make()
        self.add_subs(2)
        self.w.step()
        self.u.tick(self.cid())
        run = self.u.runs[self.cid()]
        api = run.api_port
        run.active = run.front_target = "unit-3"    # (as after a switch not stored yet: the front routes there)
        cf.remove_sub(self.chain(), "unit-3")
        self.w.check()
        self.w.step()
        self.assertEqual(self.fronts(), 1)
        self.assertEqual(self.switches, [(api, "unit-1", False)])      # the override first ...
        self.assertEqual(self.handler.calls, [("rmo", api, "unit-3", False)])   # ... then its outbound goes

    def test_api_failure_on_add_or_remove_restarts_the_front_as_before(self):
        self.make()
        self.add_subs(1)
        self.w.step()
        self.handler.ok = False
        self.add_subs(1)
        self.w.check()
        self.w.step()
        self.assertEqual(self.fronts(), 2)                              # ado failed: restarted with unit-3
        self.assertIn("unit-3.c", [o["tag"] for o in self.front_cfg()["outbounds"]])
        self.assertTrue(any("api ado unit-3 failed" in m for m in self.logs))
        cf.remove_sub(self.chain(), "unit-3")
        self.w.check()
        self.w.step()
        self.assertEqual(self.fronts(), 3)                              # rmo failed: restarted without unit-3
        self.assertNotIn("unit-3.c", [o["tag"] for o in self.front_cfg()["outbounds"]])
        self.assertTrue(any("api rmo unit-3 failed" in m for m in self.logs))

    def test_removing_the_last_sub_goes_back_to_the_plain_chain(self):
        self.make()
        self.add_subs(1)
        self.w.step()
        cf.remove_sub(self.chain(), "unit-2")
        self.w.check()
        self.w.step()
        self.assertFalse(self.u.has(self.cid()))
        self.assertIn(chain_front.front_dir(self.cid()), self.rt.stopped)
        self.assertIn(self.cid(), self.w.procs)                         # the plain process on the public port
        self.assertEqual(self.rt.procs[self.cid()].config["port"], 1904)

    def test_manual_stop_and_stop_all(self):
        self.make()
        self.add_subs(1)
        self.w.step()
        self.w.manual_stop(self.cid())
        self.assertFalse(self.w.is_running(self.cid()))
        self.assertEqual(sorted(s for s in self.rt.stopped if s.startswith(self.cid())),
                         sorted([chain_front.front_dir(self.cid()), chain_front.unit_dir(self.cid(), "unit-1"),
                                 chain_front.unit_dir(self.cid(), "unit-2")]))
        self.w.manual_start(self.cid())
        self.w.step()
        self.assertTrue(self.w.is_running(self.cid()))
        self.w.stop()
        self.assertFalse(self.u.has(self.cid()))

    def test_a_unit_whose_bridge_left_the_pool_is_closed_and_repicked(self):
        self.make()
        self.add_subs(1)
        self.w.step()
        for n in self.host.nodes:                                       # Proxy-2 stops
            if n["sid"] == "Proxy-2":
                n["running"] = False
        self.w.check()
        self.w.step()
        self.assertTrue(self.u.runs[self.cid()].health["unit-2"].kill)
        self.assertIn(1310, self.host.started)                          # its node is started (NODE_START)
        self.assertTrue(self.u.repick(self.cid(), "unit-2"))
        self.assertEqual(self.chain()["subs"][0]["ref"], "Proxy-3")


class ThreadsTest(RunnerBase):
    def test_probe_thread_switches_and_repicks_by_itself(self):
        self.make(threads=True)
        self.add_subs(1)
        self.w.step()
        cid = self.cid()
        run = self.u.runs[cid]
        self.assertTrue(run.thread.is_alive())
        self.rt.alive[1264] = 40
        self.host.nodes.append(node("Proxy-4", 1264, "Польша", bridge=True))
        run.nodes = self.host.node_list()
        del self.rt.alive[1262]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            st = self.w.state_of(cid)
            units = {u["id"]: u for u in st.get("units") or []}
            if st.get("active") == "unit-2" and units.get("unit-1", {}).get("ok") and not units["unit-1"]["kill"]:
                break
            time.sleep(0.05)
        self.assertEqual(self.w.state_of(cid)["active"], "unit-2")
        self.assertEqual(self.chain()["subs"][0]["ref"], "Proxy-4")     # re-picked by its worker, lifted
        self.w.stop()
        run.thread.join(3)
        self.assertFalse(run.thread.is_alive())
        self.assertFalse(self.w.is_running(cid))


class ServiceRunnerTest(RunnerBase):
    """The service chain of a node (On-Bridge, node mode): the node rides the PUBLIC bridge port of the front."""

    def test_node_mode(self):
        self.make(chains=service_chains())
        self.add_subs(1)
        self.w.step()
        c = self.chain()
        cid = c["id"]
        self.assertEqual(self.host.bridges, [("Proxy-77", cid, c["bridge_port"])])
        units = cf.units(c)
        self.assertEqual(len({u["bridge_port"] for u in units} | {c["bridge_port"]}), 3)
        front = self.front_cfg()
        bin_ = next(i for i in front["inbounds"] if i["tag"] == "bridge-in")
        self.assertEqual(bin_["port"], c["bridge_port"])
        self.assertIn({"type": "field", "inboundTag": ["bridge-in"], "ip": ["5.6.7.8"], "port": "1080",
                       "balancerTag": "bal-bridge"}, front["routing"]["rules"])
        cfg = self.unit_cfg("unit-1")
        self.assertEqual((cfg["exit_port"], cfg["bridge_port"]), (1377, units[0]["bridge_port"]))
        self.assertEqual(cfg["dests"], {1: [("5.6.7.8", 1080)]})
        self.assertIn("probe-node", [i["tag"] for i in cfg["inbounds"]])
        # the front started: a TCP (SOCKS5) node is NOT restarted (its next connections dial the same bridge
        # port, 11.11.2026), only watched; a WireGuard node is (test_wireguard_node_...)
        self.assertEqual(self.host.restarts, [])
        self.assertIsNotNone(self.u.runs[cid].node_watch)
        self.u.tick(cid)
        # the probe of a unit: a SOCKS5 greeting with the node's server through probe-node
        self.assertTrue(self.measured)
        self.assertTrue(all(m[1:] == ("5.6.7.8", 1080, True) for m in self.measured))
        del self.rt.alive[1262]
        self.u.tick(cid)
        self.u.tick(cid)
        api = self.u.runs[cid].api_port
        self.assertEqual(self.switches, [(api, "unit-2", True)])        # both balancers
        self.assertEqual(self.host.restarts, [])                         # a switch never restarts the node
        self.assertEqual(self.host.bridges[-1][2], c["bridge_port"])     # bridgeVia of the node unchanged
        # the re-pick measures the candidates through their own sockets (the handshake with the node's server)
        self.measured.clear()
        self.assertTrue(self.u.repick(cid, "unit-1"))
        self.assertIn((1263, "5.6.7.8", 1080, True), self.measured)
        self.assertEqual(self.unit_cfg("unit-1")["via"], 1263)

    def test_node_mode_add_and_remove_without_node_restart(self):
        self.make(chains=service_chains())
        self.add_subs(1)
        self.w.step()
        cid = self.cid()
        api = self.u.runs[cid].api_port
        self.assertEqual((self.fronts(), self.host.restarts), (1, []))    # a TCP node: never restarted
        self.add_subs(1)
        self.w.check()
        self.w.step()
        s3 = next(s for s in self.chain()["subs"] if s["id"] == "unit-3")
        self.assertEqual(self.handler.calls, [("ado", api, "unit-3", s3["port"], s3["bridge_port"], True, False)])
        self.assertEqual((self.fronts(), self.host.restarts), (1, []))   # no front restart, no NODE_RESTART
        cf.remove_sub(self.chain(), "unit-3")
        self.w.check()
        self.w.step()
        self.assertEqual(self.handler.calls[-1], ("rmo", api, "unit-3", True))
        self.assertEqual((self.fronts(), self.host.restarts), (1, []))
        # the API fails: the front restarts; the TCP node is not restarted (watched; WireGuard: test_chains_reasons)
        self.handler.ok = False
        self.add_subs(1)
        self.w.check()
        self.w.step()
        self.assertEqual((self.fronts(), self.host.restarts), (2, []))
        bin_ = next(i for i in self.front_cfg()["inbounds"] if i["tag"] == "bridge-in")
        self.assertEqual(bin_["port"], self.chain()["bridge_port"])     # the public bridge port and its lock
        self.assertEqual([r for r in self.front_cfg()["routing"]["rules"] if r["inboundTag"] == ["bridge-in"]][-1],
                         {"type": "field", "inboundTag": ["bridge-in"], "outboundTag": "block"})

    def test_wireguard_node_is_restarted_only_when_it_does_not_come_back(self):
        nodes = [dict(n, running=True) for n in NODES]
        self.make(chains=service_chains("Proxy-240"), nodes=nodes)
        self.add_subs(1)
        self.w.step()
        cid = self.cid()
        run = self.u.runs[cid]
        self.assertEqual(run.target, ("probe", 0))                       # WireGuard: generate_204 up to the bridge
        self.assertEqual(self.host.restarts, [1340])
        del self.rt.alive[1262]
        self.u.tick(cid)
        self.u.tick(cid)
        self.assertEqual(self.switches[-1][1], "unit-2")
        self.u.tick(cid)                                                 # the node answers: no restart
        self.assertEqual(self.host.restarts, [1340])
        self.assertIsNone(run.node_watch)
        self.rt.alive[1262] = 50
        self.assertTrue(self.u.repick(cid, "unit-1"))
        del self.rt.alive[1310]
        self.u.tick(cid)
        del self.rt.alive[1340]                                          # the node does not come back by itself
        self.u.tick(cid)                                                 # back to unit-1
        self.assertEqual(self.switches[-1][1], "unit-1")
        self.assertIsNotNone(run.node_watch)
        self.assertEqual(self.host.restarts, [1340])
        self.clock.now += chains_units.NODE_WATCH_S + 1
        self.u.tick(cid)
        self.assertEqual(self.host.restarts, [1340, 1340])


# ── the window ──
class UnitRowsTest(unittest.TestCase):
    def test_rows(self):
        import settings_manager
        settings_manager.set_setting("language", "ru")
        d = plain_chains()
        c = d["chains"][0]
        cf.add_sub(c, NODES, None, d)
        cf.add_sub(c, NODES, None, d)
        st = {"units": [{"id": "unit-1", "ok": True, "ms": 50, "kill": False, "active": True},
                        {"id": "unit-2", "ok": False, "ms": None, "kill": True, "error": "x"}]}
        rows = chains_subs_ui.unit_rows(c, st, lambda sid: {"Proxy-1": "Финляндия"}.get(sid, sid))
        self.assertEqual([(r["role"], r["status"], r["bridge"], r["ping"], r["removable"]) for r in rows],
                         [("★ основная", "● работает", "мост: Финляндия", "50 мс", False),
                          ("сабцепочка 1", "⛔ killswitch - подбирает мост", "мост: Proxy-2", "", True),
                          ("сабцепочка 2", "… проверка", "мост: Proxy-3", "", True)])
        self.assertTrue(rows[0]["active"])
        ok, text = chains_subs_ui.add_state(c, NODES)
        self.assertTrue(ok)
        cf.add_sub(c, NODES + [node("Proxy-5", 1390, "Швеция")], None, d)
        ok, text = chains_subs_ui.add_state(c, NODES)                   # no limit on the count (17.11.2026)
        self.assertTrue(ok)
        self.assertNotIn("не больше", text)


class ConsoleSubsTest(unittest.TestCase):
    def setUp(self):
        import tests.test_chains_mod as tm
        tm._tk_patches(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        apps_model.save(apps_model.empty())
        chains_model.save(plain_chains())
        self.cid = chains_model.load()["chains"][0]["id"]
        self.watcher = tm.FakeWatcher()
        import chains_console
        self.app = chains_console.ChainsConsole(background=True, host=FakeHost(), watcher=self.watcher)
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app.nodes = NODES
        self.app.render()
        self.fire = tm.fire

    def test_add_show_and_remove(self):
        btn = self.app.widgets[f"sub_add:{self.cid}"]
        self.assertEqual(btn.cget("text"), "＋ Сабцепочка")
        self.assertNotIn(f"units:{self.cid}", self.app.widgets)          # no subs: no rows
        self.fire(btn, "<Button-1>")
        saved = chains_model.find(chains_model.load(), self.cid)
        self.assertEqual([(s["id"], s["ref"]) for s in saved["subs"]], [("unit-2", "Proxy-2")])
        self.assertIn("мост Нидерланды", self.app.lbl_status.cget("text"))
        panel = self.app.widgets[f"units:{self.cid}"]
        self.assertEqual([w["role"].cget("text") for w in panel.rows.values()], ["★ основная", "сабцепочка 1"])
        self.assertEqual(panel.rows["unit-2"]["status"].cget("text"), "… проверка")
        self.assertIsNone(panel.rows["unit-1"]["remove"])                 # the main one cannot be removed
        # the Watcher writes a probe: redrawn in place
        self.watcher.state = {self.cid: {"ok": True, "units": [
            {"id": "unit-1", "ok": False, "kill": True, "ms": None},
            {"id": "unit-2", "ok": True, "kill": False, "ms": 61, "active": True}]}}
        self.app.update_states()
        self.assertIs(self.app.widgets[f"units:{self.cid}"], panel)
        self.assertEqual(panel.rows["unit-1"]["status"].cget("text"), "⛔ killswitch - подбирает мост")
        self.assertEqual(panel.rows["unit-2"]["ping"].cget("text"), "61 мс")
        self.assertFalse(self.app.remove_sub(self.cid, "unit-2", ask=lambda text: False))
        self.assertTrue(self.app.remove_sub(self.cid, "unit-2", ask=lambda text: "сабцепочку 1" in text))
        self.assertNotIn("subs", chains_model.find(chains_model.load(), self.cid))
        self.assertNotIn(f"units:{self.cid}", self.app.widgets)

    def test_gray_with_the_reason(self):
        c = chains_model.find(self.app.data, self.cid)
        c["hops"][0]["lock"] = True
        self.app.commit()
        btn = self.app.widgets[f"sub_add:{self.cid}"]
        self.assertEqual(btn.cget("fg"), self.app.tk.Label(self.app.root, fg="#6c7086").cget("fg"))
        self.assertIsNone(self.app.add_sub(self.cid))
        self.assertIn("🔒", self.app.lbl_status.cget("text"))
        self.assertNotIn("subs", chains_model.find(chains_model.load(), self.cid))


# ── the real xray (bin/xray.exe) ──
def _xray() -> Path | None:
    for p in (os.environ.get("V2S_TEST_XRAY"), ROOT / "bin" / "xray.exe", Path(r"C:\proj\vless2socks\bin\xray.exe")):
        if p and Path(p).is_file():
            return Path(p)
    return None


_BUSY = [(1000, 1400), (2000, 2099), (10000, 11400)]       # the running app


def _free_pair() -> int:
    """A port p free together with p + 10000 (the HTTP inbound), outside the ranges of the running app."""
    for _ in range(200):
        p = random.randint(30000, 45000)
        if any(lo <= q <= hi for q in (p, p + 10000) for lo, hi in _BUSY):
            continue
        ok = True
        for q in (p, p + 10000):
            with socket.socket() as s:
                try:
                    s.bind(("127.0.0.1", q))
                except OSError:
                    ok = False
        if ok:
            return p
    raise RuntimeError("no free port")


class _FakeSocks:
    """A SOCKS5 server on a free port of 127.0.0.1 that answers every CONNECT and then sends its mark."""

    def __init__(self, mark: bytes):
        self.mark = mark
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(16)
        self.port = self.srv.getsockname()[1]
        self.targets = []
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        try:
            c.settimeout(3)
            c.recv(16)
            c.sendall(b"\x05\x00")
            req = c.recv(512)
            self.targets.append(req)
            c.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00" + self.mark)
            time.sleep(0.3)
        except OSError:
            pass
        finally:
            c.close()

    def close(self):
        self.srv.close()


class _EchoSocks(_FakeSocks):
    """A SOCKS5 server that keeps the connection: its mark after CONNECT, then every chunk back after the mark."""

    def _one(self, c):
        try:
            c.settimeout(30)
            c.recv(16)
            c.sendall(b"\x05\x00")
            self.targets.append(c.recv(512))
            c.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00" + self.mark)
            while True:
                d = c.recv(64)
                if not d:
                    return
                c.sendall(self.mark + d)
        except OSError:
            pass
        finally:
            c.close()


def _hold(port: int):
    """A SOCKS5 connection through 127.0.0.1:port kept open: (socket, the mark of the server it reached)."""
    s = socket.create_connection(("127.0.0.1", port), 3)
    s.settimeout(3)
    s.sendall(b"\x05\x01\x00")
    s.recv(2)
    s.sendall(b"\x05\x01\x00\x03\x0bexample.com\x00\x50")
    s.recv(10)
    return s, s.recv(4)


def _echo(s, data: bytes = b"ping") -> bytes:
    try:
        s.sendall(data)
        return s.recv(16)
    except OSError:
        return b""


def _ask(port: int, host: str = "example.com", dport: int = 80) -> bytes:
    try:
        with socket.create_connection(("127.0.0.1", port), 3) as s:
            s.settimeout(3)
            s.sendall(b"\x05\x01\x00")
            s.recv(2)
            if all(c.isdigit() or c == "." for c in host):
                addr = b"\x01" + socket.inet_aton(host)
            else:
                addr = b"\x03" + bytes([len(host)]) + host.encode()
            s.sendall(b"\x05\x01\x00" + addr + dport.to_bytes(2, "big"))
            s.recv(10)
            return s.recv(16) or b""
    except OSError:
        return b""


@unittest.skipUnless(_xray(), "no bin/xray.exe")
class RealXrayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s-failover-"))
        self.procs = []
        self.fakes = []

    def tearDown(self):
        for p in self.procs:
            p.stop()                                                     # by its own handle (pid of this test)
        for f in self.fakes:
            f.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self, name, config):
        proc = chain_runtime.ChainProcess(name, self.tmp, xray=_xray())
        proc.start(config)
        self.procs.append(proc)
        return proc

    def fake(self, mark):
        f = _FakeSocks(mark)
        self.fakes.append(f)
        return f

    def fake_echo(self, mark):
        f = _EchoSocks(mark)
        self.fakes.append(f)
        return f

    def test_front_switches_and_unit_killswitch(self):
        a, b = self.fake(b"BR-A"), self.fake(b"BR-B")
        node_dest = ("127.0.0.1", 47123)
        units = []
        for uid, br in (("unit-1", a), ("unit-2", b)):
            port, bport = _free_pair(), _free_pair()
            probes = [chain_runtime.free_port(), chain_runtime.free_port()]
            node_sock = self.fake(b"NODE")
            base = chain_runtime.build_chain_config(
                {"port": port, "hops": [{"kind": "proxy", "ref": "b"}, {"kind": "proxy", "ref": "n"}]},
                br.port, [], probes, exit_port=node_sock.port, bridge_port=bport, node_hop=1,
                bridge_dests={1: [node_dest]})
            pnode = chain_runtime.free_port()
            cfg = chain_front.unit_config(base, kill=False, probe_node=(pnode, "hop1", [node_dest]))
            units.append({"id": uid, "port": port, "bridge_port": bport, "probe": pnode, "base": base,
                          "proc": self.start(f"u-{uid}", cfg)})
        fport, fbridge, api = _free_pair(), _free_pair(), _free_pair()
        front = chain_front.build_front_config(fport, units, "unit-1", api, fbridge, [node_dest])
        self.start("front", front)
        # the public bridge port: to the node's server through unit-1's bridge; anything else - blackhole (15.7)
        self.assertEqual(_ask(fbridge, *node_dest), b"BR-A")
        self.assertEqual(_ask(fbridge, "example.com", 443), b"")
        self.assertEqual(_ask(fport), b"NODE")                          # chain-in -> unit -> the node's socket
        self.assertTrue(chain_front.switch(_xray(), api, "unit-2", True))
        self.assertEqual(_ask(fbridge, *node_dest), b"BR-B")            # new connections: at once
        # unit-1 in killswitch: its own ports are blackhole, its probe-node still reaches only the node's server
        u1 = units[0]
        u1["proc"].stop()
        u1["proc"] = self.start("u-unit-1k", chain_front.unit_config(u1["base"], kill=True,
                                                                     probe_node=(u1["probe"], "hop1", [node_dest])))
        self.assertEqual(_ask(u1["bridge_port"], *node_dest), b"")
        self.assertEqual(_ask(u1["port"]), b"")
        self.assertEqual(_ask(u1["probe"], *node_dest), b"BR-A")
        self.assertEqual(_ask(u1["probe"], "example.com", 80), b"")
        # all down: the front to blackhole
        self.assertTrue(chain_front.switch(_xray(), api, None, True))
        self.assertEqual(_ask(fbridge, *node_dest), b"")
        self.assertEqual(_ask(fport), b"")
        self.assertTrue(chain_front.switch(_xray(), api, "unit-1", True))
        self.assertEqual(_ask(fbridge, *node_dest), b"")                # unit-1 is closed: nothing goes out

    def test_units_added_and_removed_through_the_api_without_a_restart(self):
        a, b, c = (self.fake_echo(m) for m in (b"BR-A", b"BR-B", b"BR-C"))
        node_dest = ("127.0.0.1", 47123)
        bc = self.fake_echo(b"BB-C")                                     # the bridge port of the new unit
        units = [{"id": "unit-1", "port": a.port, "bridge_port": a.port},
                 {"id": "unit-2", "port": b.port, "bridge_port": b.port}]
        fport, fbridge, api = _free_pair(), _free_pair(), _free_pair()
        front = chain_front.build_front_config(fport, units, "unit-1", api, fbridge, [node_dest])
        self.assertIn("HandlerService", front["api"]["services"])
        proc = self.start("front", front)
        pid = proc.pid
        held, mark = _hold(fport)                                        # a connection through unit-1 runs
        self.assertEqual((mark, _echo(held)), (b"BR-A", b"BR-Aping"))
        # a new unit: ado, then the override takes it at once (the selector stays the exact tag of unit-1)
        self.assertTrue(chain_front.add_unit(_xray(), api, "unit-3", c.port, bc.port, bridge=True))
        self.assertEqual(_ask(fport), b"BR-A")                           # added, not active yet
        self.assertTrue(chain_front.switch(_xray(), api, "unit-3", True))
        self.assertEqual(_ask(fport), b"BR-C")                           # new connections: the new unit
        self.assertEqual(_ask(fbridge, *node_dest), b"BB-C")             # bridge-in: the lock of 15.7 holds
        self.assertEqual(_ask(fbridge, "example.com", 443), b"")
        self.assertEqual(_echo(held), b"BR-Aping")                      # the running one is not broken
        # an existing tag cannot be added twice (the runner replaces: rmo + ado)
        self.assertFalse(chain_front.add_unit(_xray(), api, "unit-3", c.port, bc.port, bridge=True))
        self.assertTrue(chain_front.add_unit(_xray(), api, "unit-3", c.port, bc.port, bridge=True, replace=True))
        # rmo of a unit that is not active: its outbounds are gone, the rest runs
        self.assertTrue(chain_front.remove_unit(_xray(), api, "unit-2", bridge=True))
        self.assertTrue(chain_front.switch(_xray(), api, "unit-2", True))
        self.assertEqual(_ask(fport), b"")                               # override to a missing tag: dropped
        self.assertTrue(chain_front.switch(_xray(), api, "unit-3", True))
        self.assertEqual(_ask(fport), b"BR-C")
        self.assertEqual(_echo(held), b"BR-Aping")
        # rmo of the unit the selector names (unit-1): the override still works, the running one still runs
        self.assertTrue(chain_front.remove_unit(_xray(), api, "unit-1", bridge=True))
        self.assertEqual(_ask(fport), b"BR-C")
        self.assertEqual(_echo(held), b"BR-Aping")
        self.assertTrue(chain_front.remove_unit(_xray(), api, "unit-1", bridge=True))   # missing: no error
        self.assertTrue(chain_front.switch(_xray(), api, None, True))
        self.assertEqual(_ask(fport), b"")                               # block
        self.assertTrue(proc.running())                                  # one front process all the way
        self.assertEqual(proc.pid, pid)
        held.close()


if __name__ == "__main__":
    unittest.main()
