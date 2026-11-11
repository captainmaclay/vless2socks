"""Mod "chains": fastest favorites with reserved exits (decision of the user 09.11.2026) in the Watcher - "fast" hop 1
and hops 2..N with the hysteresis (FAST_GAIN 30 % and 100 ms, FAST_HOLD_S), reserved hops (NODE_RESERVE for the
pool, release on a change / hand stop / reserve off, an old host without the command) and the private AmneziaWG
copies (a fake launcher - no mihomo, no xray, no network). The fakes come from tests/test_chains_mod."""

import json
import unittest
from pathlib import Path

from tests import test_chains_mod as tcm  # noqa: F401 (sets the mod path)

import apps_model  # noqa: E402
import chains_model  # noqa: E402
import chains_watcher  # noqa: E402

_PARALLEL0 = chains_watcher.PARALLEL


def setUpModule():                       # scenarios check the order of starts; parallel: test_chains_parallel
    chains_watcher.PARALLEL = False


def tearDownModule():
    chains_watcher.PARALLEL = _PARALLEL0


node = tcm.node
NODES = [node("Proxy-1", 1262, "Финляндия"),
         node("Proxy-3", 1263, "Швеция"),
         node("Proxy-2", 1310, "Нидерланды"),
         node("Proxy-77", 1377, "us-socks-5", proto="socks5", running=False),
         node("Proxy-240", 1340, "wg-NL", proto="wireguard", running=True),
         node("Proxy-241", 1341, "wg-DE", proto="wireguard", running=False),
         node("Proxy-5", 1345, "awg-PL", proto="amneziawg", running=False),
         node("Proxy-9", 1349, "wg-SP", proto="wireguard", running=False, work_proxy=True)]
URLS = dict(tcm.URLS, **{"Proxy-241": "wireguard://secret2@1.2.3.6:51820",
                         "Proxy-5": "amneziawg://secret3@1.2.3.7:51820",
                         "Proxy-9": "wireguard://secret4@1.2.3.8:51820"})


class Host(tcm.FakeHost):
    def __init__(self, nodes=NODES):
        super().__init__(nodes)
        self.urls = dict(URLS)
        self.reserves = []
        self.reserve_old = False

    def node_reserve(self, sid, cid="-"):
        self.reserves.append((sid, cid))
        if self.reserve_old:
            return {"ok": False, "old": True, "error": "UNKNOWN"}
        for n in self.nodes or []:
            if n["sid"] == sid:
                if cid == "-":
                    n["reserved"] = None
                else:
                    n["reserved"] = {"chain": cid, "name": cid}
                    n["running"] = False                    # the host stops the node
                return {"ok": True}
        return {"ok": False, "error": "no such node"}


class RT(tcm.FakeRuntime):
    """FakeRuntime that takes every keyword of the real one and records socket_ports / reserve_bridges."""

    def signature(self, chain, via, urls, **kw):
        return json.dumps([chain["hops"], via, chain.get("port"), urls, sorted((k, str(v)) for k, v in kw.items())])

    def build_chain_config(self, chain, hop1_port, urls, probe_ports, exit_port=None, bridge_port=None,
                           node_hop=None, candidates=None, socket_ports=None, reserve_bridges=None,
                           bridge_dests=None):
        config = super().build_chain_config(chain, hop1_port, urls, probe_ports, exit_port, bridge_port, node_hop,
                                            candidates, bridge_dests)
        config.update(socket_ports=dict(socket_ports or {}), reserve_bridges=dict(reserve_bridges or {}),
                      urls=list(urls), candidates={i: list(v) for i, v in (candidates or {}).items()})
        return config


class FakeAWG:
    def __init__(self, log, chain_dir, name):
        self.log, self.dir, self.name = log, chain_dir, name
        self.up = False
        self.url = self.via = self.port = None

    def launch(self, url, via_port, port=0):
        self.url, self.via, self.port, self.up = url, via_port, port, True
        self.log.append(self)
        return port

    def wait(self, timeout=15.0):
        pass

    def stop(self):
        self.up = False

    def running(self):
        return self.up


def hop1(ref="Proxy-1", **kw):
    return dict({"kind": "proxy", "ref": ref}, **kw)


class Base(unittest.TestCase):
    def make(self, hops, nodes=NODES, apps=None, port=1905):
        d = chains_model.empty()
        c = chains_model.new_chain(d, hops=[], nodes=nodes, auto=True)
        c["hops"] = chains_model.normalize({"chains": [{"id": "chain-1", "hops": hops}]})["chains"][0]["hops"]
        c["port"] = port
        self.data = chains_model.normalize(d)
        self.cid = self.data["chains"][0]["id"]
        self.apps = apps if apps is not None else tcm.demo_apps()
        self.host = Host(nodes)
        self.rt = RT()
        self.rt.alive[port] = 50
        self.clock = tcm.Clock()
        self.saved_state = []
        self.awgs = []
        self.w = chains_watcher.Watcher(
            self.host, load=lambda: json.loads(json.dumps(self.data)), load_apps=lambda: self.apps, rt=self.rt,
            runtime_dir=lambda: Path("rt"), save=self.save, save_state=lambda st: self.saved_state.append(
                json.loads(json.dumps(st))), load_state=lambda: {}, notify=lambda src: None, clock=self.clock,
            now_text=lambda: "2026-11-09T12:00:00", port_free=lambda p: True, sleep=lambda s: None,
            awg_factory=lambda d, name: FakeAWG(self.awgs, d, name))
        return self.w

    def save(self, data):
        self.data = chains_model.normalize(data)
        return self.data

    def chain(self):
        return chains_model.find(self.data, self.cid)

    def state(self):
        return self.saved_state[-1][self.cid]


class FastHop1Test(Base):
    def test_switches_to_a_much_faster_bridge_with_the_hold(self):
        w = self.make([hop1(auto=True, pool=["Proxy-1", "Proxy-3"], fast=True), {"kind": "proxy", "ref": "Proxy-77"}])
        self.rt.alive.update({1262: 400, 1263: 100})
        w.step()
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-3")          # 100 ms vs 400 ms: switched
        self.assertEqual(self.rt.started[-1][1]["via"], 1263)
        self.assertEqual({r["sid"]: r["ms"] for r in self.state()["cands"]["0"]}, {"Proxy-1": 400, "Proxy-3": 100})
        self.rt.alive.update({1262: 10, 1263: 300})                           # the old one is faster now
        self.clock.now += 60
        w.step()
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-3")          # FAST_HOLD_S: not yet
        self.clock.now += chains_watcher.FAST_HOLD_S
        w.step()
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-1")
        self.assertEqual(self.rt.started[-1][1]["via"], 1262)

    def test_a_small_gain_never_switches(self):
        w = self.make([hop1(auto=True, pool=["Proxy-1", "Proxy-3"], fast=True), {"kind": "proxy", "ref": "Proxy-77"}])
        self.rt.alive.update({1262: 180, 1263: 100})                          # 80 ms faster: < 100 ms
        w.step()
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-1")
        self.rt.alive.update({1262: 1000, 1263: 750})                         # 250 ms, but 25 % < 30 %
        self.clock.now += 1000
        w.step()
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-1")

    def test_without_fast_a_working_bridge_stays(self):
        w = self.make([hop1(auto=True, pool=["Proxy-1", "Proxy-3"]), {"kind": "proxy", "ref": "Proxy-77"}])
        self.rt.alive.update({1262: 900, 1263: 10})
        w.step()
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-1")

    def test_locked_fast_hop_is_left_alone(self):
        w = self.make([hop1(auto=True, pool=["Proxy-1", "Proxy-3"], fast=True, lock=True),
                       {"kind": "proxy", "ref": "Proxy-77"}])
        self.rt.alive.update({1262: 900, 1263: 10})
        w.step()
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-1")


class FastHopNTest(Base):
    def test_exit_switches_by_the_probe_and_the_hold(self):
        w = self.make([hop1(), {"kind": "proxy", "ref": "Proxy-77", "auto": True, "fast": True,
                                "pool": ["Proxy-77", "Proxy-2"]}])
        self.rt.hop_alive = {0: 50, 1: 400}                                    # the exit now: 400 ms
        self.rt.cand_alive = {URLS["Proxy-2"]: 100}
        w.step()
        self.assertEqual(self.chain()["hops"][1]["ref"], "Proxy-2")
        self.assertIn(self.cid, w._force)                                      # restarts at once
        w.step()
        self.assertEqual(len(self.rt.started), 2)
        self.assertEqual([u for u, _p in self.rt.started[-1][1]["candidates"][1]], [URLS["Proxy-77"]])
        self.rt.cand_alive = {URLS["Proxy-77"]: 10}                            # the old exit is faster now
        self.clock.now += 20
        w.step()
        self.assertEqual(self.chain()["hops"][1]["ref"], "Proxy-2")           # hold
        self.clock.now += chains_watcher.FAST_HOLD_S
        w.step()
        self.assertEqual(self.chain()["hops"][1]["ref"], "Proxy-77")

    def test_slower_candidate_never_taken(self):
        w = self.make([hop1(), {"kind": "proxy", "ref": "Proxy-77", "auto": True, "fast": True,
                                "pool": ["Proxy-77", "Proxy-2"]}])
        self.rt.hop_alive = {0: 50, 1: 200}
        self.rt.cand_alive = {URLS["Proxy-2"]: 150}
        w.step()
        self.assertEqual(self.chain()["hops"][1]["ref"], "Proxy-77")
        self.assertEqual({r["sid"]: r["ms"] for r in self.state()["cands"]["1"]}, {"Proxy-77": 200, "Proxy-2": 150})

    def test_fast_switch_rule(self):
        w = self.make([hop1()])
        self.assertTrue(w._fast_switch("c", 1, None, 900))                     # a failure: at once
        self.assertFalse(w._fast_switch("c", 1, 290, 199))                     # 91 ms: < 100 ms
        self.assertTrue(w._fast_switch("c", 1, 300, 199))                      # 101 ms and 33 %
        self.assertFalse(w._fast_switch("c", 1, 400, 290))                     # 110 ms but 27 %
        w._fast_at[("c", 1)] = self.clock()
        self.assertFalse(w._fast_switch("c", 1, 900, 100))
        self.assertFalse(w._fast_switch("c", 1, 900, None))


RESERVE_HOP = {"kind": "proxy", "ref": "Proxy-240", "reserve": True, "auto": True,
               "pool": ["Proxy-240", "Proxy-241", "Proxy-5"]}


class ReserveTest(Base):
    def reserved(self):
        return {n["sid"]: (n.get("reserved") or {}).get("chain") for n in self.host.nodes if n.get("reserved")}

    def test_the_pool_is_reserved_and_the_private_copies_run(self):
        w = self.make([hop1(), dict(RESERVE_HOP)])
        self.assertEqual(w.step(), "done")
        self.assertEqual(self.reserved(), {"Proxy-240": self.cid, "Proxy-241": self.cid, "Proxy-5": self.cid})
        node240 = next(n for n in self.host.nodes if n["sid"] == "Proxy-240")
        self.assertFalse(node240["running"])                                   # the host stopped the original
        config = self.rt.started[-1][1]
        self.assertEqual(config["urls"], [URLS["Proxy-240"]])                  # WireGuard: dialled by the chain
        cands = [u for u, _p in config["candidates"][1]]
        self.assertEqual(cands[0], URLS["Proxy-241"])
        self.assertTrue(cands[1].startswith("socket:"))                        # AmneziaWG: its private mihomo
        self.assertEqual(len(self.awgs), 1)
        awg = self.awgs[0]
        self.assertEqual(awg.url, URLS["Proxy-5"])
        self.assertEqual(cands[1], f"socket:{awg.port}")
        self.assertEqual(config["reserve_bridges"], {1: 2000})                 # bridge-in -> hop 1
        self.assertEqual(awg.via, 2000)
        self.assertEqual(self.chain()["bridge_port"], 2000)
        self.assertEqual(self.state()["reserved"], ["Proxy-240", "Proxy-241", "Proxy-5"])
        n = len(self.host.reserves)
        w.step()                                                               # nothing new
        self.assertEqual(len(self.host.reserves), n)
        self.assertEqual(len(self.rt.started), 1)

    def test_removed_from_the_pool_released_and_reserve_off_releases_all(self):
        w = self.make([hop1(), dict(RESERVE_HOP)])
        w.step()
        self.chain()["hops"][1]["pool"] = ["Proxy-240", "Proxy-5"]
        w.step()
        self.assertIn(("Proxy-241", "-"), self.host.reserves)
        self.assertNotIn("Proxy-241", self.reserved())
        self.chain()["hops"][1].pop("reserve")
        self.chain()["hops"][1].update(ref="Proxy-77", pool=["Proxy-77"])
        w.step()
        self.assertEqual(self.reserved(), {})
        self.assertEqual(self.host.started, [])                                # released nodes are not started

    def test_hand_stop_and_deleted_chain_release(self):
        w = self.make([hop1(), dict(RESERVE_HOP)])
        w.step()
        w.manual_stop(self.cid)
        self.assertEqual(self.reserved(), {})
        self.assertFalse(any(a.up for a in self.awgs))                         # private copies stopped too
        w.manual_start(self.cid)
        w.step()
        self.assertEqual(len(self.reserved()), 3)
        self.data["chains"] = []
        w.step()
        self.assertEqual(self.reserved(), {})

    def test_old_host_reserves_nothing_and_does_not_run(self):
        w = self.make([hop1(), dict(RESERVE_HOP)])
        self.host.reserve_old = True
        w.step()
        self.assertEqual(self.rt.started, [])
        self.assertEqual(self.state()["error"], chains_model.OLD_HOST_RESERVE)
        self.assertEqual(self.reserved(), {})
        self.assertEqual(len(self.host.reserves), 1)                           # asked once, not for every proxy
        self.clock.now += 10
        w._retry_at.clear()
        w.step()
        self.assertEqual(len(self.host.reserves), 1)                           # not again within START_GAP

    def test_current_amnezia_runs_its_private_copy_as_the_hop(self):
        w = self.make([hop1(), dict(RESERVE_HOP, ref="Proxy-5", pool=["Proxy-5"])])
        w.step()
        config = self.rt.started[-1][1]
        self.assertEqual(config["urls"], [])
        own = next(a for a in self.awgs if a.name == "2-0")
        self.assertEqual(config["socket_ports"], {1: own.port})
        own.up = False                                                          # the private mihomo died
        w.step()
        self.assertEqual(len(self.rt.started), 2)                              # the chain started again
        self.assertTrue(self.awgs[-1].up)

    def test_not_reservable_proxies_are_skipped(self):
        apps = tcm.demo_apps()
        app = apps["instances"][0]["apps"][0]
        apps_model.set_proxies(app, "wireguard", ["Proxy-241"])
        apps = apps_model.normalize(apps)
        w = self.make([hop1(), dict(RESERVE_HOP, pool=["Proxy-240", "Proxy-241", "Proxy-9"])], apps=apps)
        w.step()
        self.assertEqual(self.reserved(), {"Proxy-240": self.cid})             # app subgroup / Work_Proxy: no
        self.assertNotIn(1, self.rt.started[-1][1]["candidates"])

    def test_current_not_reservable_takes_another_of_the_pool(self):
        w = self.make([hop1(), dict(RESERVE_HOP, ref="Proxy-9", pool=["Proxy-9", "Proxy-241"])])
        w.step()
        self.assertEqual(self.chain()["hops"][1]["ref"], "Proxy-241")
        self.assertEqual(self.rt.started[-1][1]["urls"], [URLS["Proxy-241"]])

    def test_current_not_reservable_without_auto_fails(self):
        w = self.make([hop1(), dict(RESERVE_HOP, ref="Proxy-9", pool=["Proxy-9"], lock=True)])
        w.step()
        self.assertEqual(self.rt.started, [])
        self.assertIn("Work_Proxy", self.state()["error"])

    def test_reserved_exit_is_switched_by_fast(self):
        w = self.make([hop1(), dict(RESERVE_HOP, fast=True)])
        self.rt.hop_alive = {0: 50, 1: 500}
        w.step()
        awg_url = next(u for u, _p in self.rt.started[-1][1]["candidates"][1] if u.startswith("socket:"))
        self.rt.cand_alive = {awg_url: 90, URLS["Proxy-241"]: 300}
        self.clock.now += 20
        w.step()
        self.assertEqual(self.chain()["hops"][1]["ref"], "Proxy-5")           # the fastest: AmneziaWG
        w.step()
        config = self.rt.started[-1][1]
        own = next(a for a in self.awgs if a.name == "2-0" and a.up)
        self.assertEqual(config["socket_ports"], {1: own.port})
        self.assertFalse(any(a.up for a in self.awgs if a not in (own,) and a.name == "2-2"))  # old ones stopped

    def test_urls_never_logged(self):
        logs = []
        w = self.make([hop1(), dict(RESERVE_HOP)])
        w.log = logs.append
        w.step()
        text = "\n".join(logs)
        for url in URLS.values():
            self.assertNotIn(url, text)
        self.assertNotIn("secret", text)


if __name__ == "__main__":
    unittest.main()
