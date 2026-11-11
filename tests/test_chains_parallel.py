"""Mod "chains": one Watcher step keeps the wanted chains up in PARALLEL (a slow chain no longer delays the others),
a shared pick (an exclusive favorites bridge) never goes to two chains at once, and the startup timing lines of the
log ("startup: ..."). Fakes of tests.test_chains_mod: no xray, no network, temp data (tests/__init__)."""

import copy
import json
import threading
import time
import unittest
from pathlib import Path

from tests import test_chains_mod as tm

chains_model = tm.chains_model
chains_watcher = tm.chains_watcher


class SlowRuntime(tm.FakeRuntime):
    """A probe of a port in `slow` takes that many seconds (real time)."""

    def __init__(self):
        super().__init__()
        self.slow: dict[int, float] = {}

    def probe(self, port, timeout=8.0):
        if port in self.slow:
            time.sleep(self.slow[port])
        return super().probe(port, timeout)


def two_auto_chains():
    d = tm.demo_chains()                                  # c1 auto (:1903), c2 not auto (:1904)
    d["chains"][1]["auto"] = True
    return chains_model.normalize(d)


class Base(unittest.TestCase):
    def make(self, data, parallel=True, rt=None):
        self.data = data
        self.host = tm.FakeHost(tm.NODES)
        self.rt = rt or tm.FakeRuntime()
        self.clock = tm.Clock()
        self.logs = []
        self.saved_state = []
        self.w = chains_watcher.Watcher(
            self.host, load=lambda: json.loads(json.dumps(self.data)), load_apps=lambda: tm.demo_apps(), rt=self.rt,
            runtime_dir=lambda: Path("rt"), save=self.save, save_state=self.saved_state.append,
            load_state=lambda: {}, notify=lambda src: None, clock=self.clock, now_text=lambda: "t",
            port_free=lambda p: True, sleep=lambda s: None, log=self.logs.append, parallel=parallel)
        return self.w

    def save(self, data):
        self.data = chains_model.normalize(data)
        return self.data

    def ids(self):
        return [c["id"] for c in self.data["chains"]]


class ParallelStepTest(Base):
    def test_default_is_parallel(self):
        self.assertTrue(chains_watcher.PARALLEL)
        self.assertGreaterEqual(chains_watcher.CHAIN_WORKERS, 2)
        self.assertTrue(self.make(two_auto_chains()).parallel)

    def timed_step(self, parallel):
        rt = SlowRuntime()
        rt.alive.update({1903: 100, 1904: 120})
        rt.slow.update({1903: 0.6, 1904: 0.6})          # the check of each chain takes 0.6 s
        w = self.make(two_auto_chains(), parallel=parallel, rt=rt)
        t0 = time.monotonic()
        self.assertEqual(w.step(), "done")
        took = time.monotonic() - t0
        st = w.snapshot()["chains"]
        self.assertTrue(all(st[c]["ok"] for c in self.ids()), st)
        self.assertEqual(sorted(s[0] for s in rt.started), sorted(self.ids()))
        return took

    def test_two_slow_chains_take_the_max_not_the_sum(self):
        par = self.timed_step(True)
        seq = self.timed_step(False)
        self.assertLess(par, 1.0, par)                    # ~0.6 s: both at once
        self.assertGreaterEqual(seq, 1.2, seq)            # ~1.2 s: one after the other

    def test_one_failing_chain_never_stops_the_other(self):
        self.make(two_auto_chains())
        self.rt.alive[1904] = 100
        c1, c2 = self.ids()
        orig = self.w._keep_up

        def keep_up(data, chain, nodes, apps):
            if chain["id"] == c1:
                raise RuntimeError("boom")
            return orig(data, chain, nodes, apps)
        self.w._keep_up = keep_up
        self.assertEqual(self.w.step(), "done")
        st = self.w.snapshot()["chains"]
        self.assertTrue(st[c2]["ok"])
        self.assertEqual(st[c1]["error"], "boom")

    def test_saves_of_parallel_chains_merge(self):
        # both chains get a port in one parallel step (each on its own copy): both ports are stored, distinct
        d = two_auto_chains()
        for c in d["chains"]:
            c["port"] = None
        self.make(chains_model.normalize(d))
        self.w.step()
        ports = [c.get("port") for c in self.data["chains"]]
        self.assertTrue(all(ports), ports)
        self.assertEqual(len(set(ports)), 2, ports)


class SharedPickTest(Base):
    """Two favorites chains whose bridges are dead and one free live bridge: probed by both at once, given to one."""

    NODES = [tm.node("N", 1300, "n", proto="wireguard"), tm.node("M", 1301, "m", proto="wireguard"),
             tm.node("B1", 1310, "b1", bridge=True),
             tm.node("F1", 1311, "f1"), tm.node("F2", 1312, "f2"), tm.node("F3", 1313, "f3")]

    def test_a_free_bridge_goes_to_one_chain_only(self):
        d = chains_model.empty()
        for sid in ("N", "M"):
            chains_model.make_onbridge_chain(d, sid, self.NODES)
        sid_set = chains_model.new_set(d, "A", ["vless"], ["F1", "F2", "F3"])["id"]
        for sid in ("N", "M"):
            chains_model.set_onbridge_source(d, sid, chains_model.BRIDGE_SRC_SETS, [sid_set], self.NODES)
        refs = {s: chains_model.onbridge_chain(d, s)["hops"][0]["ref"] for s in ("N", "M")}
        self.assertEqual(sorted(refs.values()), ["F1", "F2"], refs)
        rt = SlowRuntime()
        rt.alive = {1313: 40}                             # only F3 answers, slowly: both chains probe it at once
        rt.slow = {1313: 0.3}
        w = self.make(chains_model.normalize(d), rt=rt)
        cids = {s: chains_model.onbridge_chain(self.data, s)["id"] for s in ("N", "M")}
        copies = {}
        for s, cid in cids.items():
            mine = copy.deepcopy(self.data)
            w._remember(mine)
            copies[s] = mine
        w._copies = {id(x) for x in copies.values()}
        got = {}
        barrier = threading.Barrier(2)

        def run(s):
            mine = copies[s]
            barrier.wait()
            got[s] = w._repick_hop1(mine, chains_model.find(mine, cids[s]), self.NODES, None)
        threads = [threading.Thread(target=run, args=(s,)) for s in ("N", "M")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(sorted(got.values(), key=str), [1313, None], got)   # one chain got F3, the other none
        stored = [chains_model.onbridge_chain(self.data, s)["hops"][0]["ref"] for s in ("N", "M")]
        self.assertEqual(stored.count("F3"), 1, stored)


class StartupLogTest(Base):
    def lines(self):
        return [x for x in self.logs if x.startswith("startup: ")]

    def test_started_up_and_all_up(self):
        w = self.make(tm.demo_chains())
        self.rt.alive[1903] = 400
        c1 = self.ids()[0]
        self.clock.now += 7
        w.step()
        self.assertEqual(self.lines(), [f"startup: {c1} started in 7 s", f"startup: {c1} up in 7 s",
                                        "startup: all 1 wanted chains up in 7 s"])
        w.step()                                          # once only
        self.assertEqual(len(self.lines()), 3)

    def test_not_all_up_after_300_s(self):
        w = self.make(two_auto_chains())
        self.rt.alive[1904] = 100                         # c1 never answers
        c1, c2 = self.ids()
        w.step()
        self.assertIn(f"startup: {c2} up in 0 s", self.lines())
        self.assertFalse([x for x in self.lines() if "all" in x or " of " in x])
        self.clock.now += chains_watcher.STARTUP_REPORT_S
        w.check()
        w.step()
        self.assertIn("startup: 1 of 2 up after 300 s", self.lines())
        self.assertNotIn(f"startup: {c1} up in 0 s", self.lines())

    def test_run_loop_resets_the_start(self):
        w = self.make(tm.demo_chains())
        self.rt.alive[1903] = 400
        self.clock.now += 50
        w._stop.set()                                     # the loop ends at once: only the reset
        w.run_loop()
        self.assertEqual(w._boot_at, self.clock.now)
        self.assertIn("startup: watcher started", self.logs)


if __name__ == "__main__":
    unittest.main()
