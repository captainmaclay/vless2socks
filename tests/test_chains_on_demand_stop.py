"""Nodes the chains mod started on demand are stopped when no one uses them (17.11.2026, mods/chains/chains_on_demand):
an idle on-demand node is stopped, a used one is not, one the user started never, at most ON_DEMAND_MAX unused ones,
the book survives a restart (on_demand.json), the one-time cleanup CLI (dry run). Fakes only: no IPC, no xray."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tests.test_chains_failover as tf
import tests.test_chains_bridge_exclusive as tb

setUpModule, tearDownModule = tf.setUpModule, tf.tearDownModule
chains_model = tf.chains_model
node = tf.node

import chains_on_demand as od                                   # noqa: E402  (mods/chains is on sys.path via tf)


class Wall:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class StopHost:
    def __init__(self, nodes):
        self.nodes = [dict(n) for n in nodes]
        self.stopped = []

    def node_list(self):
        return [dict(n) for n in self.nodes]

    def node_stop(self, port):
        self.stopped.append(port)
        for n in self.nodes:
            if n["port"] == port:
                n["running"] = False
        return {"ok": True}


def book(path=None, wall=None, **kw):
    logs = []
    b = od.OnDemandBook(path, wall=wall or Wall(), log=logs.append, **kw)
    return b, logs


class BookTest(unittest.TestCase):
    def setUp(self):
        self.wall = Wall()
        self.b, self.logs = book(wall=self.wall)
        self.host = StopHost([node("Proxy-9", 1409, "x", running=False), node("Proxy-8", 1408, "y", running=True)])

    def start(self, sid):
        got = self.b.admit([(sid, next(n["port"] for n in self.host.nodes if n["sid"] == sid))],
                           self.host.node_list(), {}, self.host.node_stop, "chain-1/unit-1")
        for n in self.host.nodes:
            if n["sid"] in {g[0] for g in got}:
                n["running"] = True
        return got

    def test_idle_on_demand_node_is_stopped(self):
        self.assertEqual(len(self.start("Proxy-9")), 1)
        self.wall.t += od.ON_DEMAND_IDLE_S - 10
        self.assertEqual(self.b.sweep(self.host.node_list(), {}, self.host.node_stop), [])
        self.wall.t += 20
        self.assertEqual(self.b.sweep(self.host.node_list(), {}, self.host.node_stop), ["Proxy-9"])
        self.assertEqual(self.host.stopped, [1409])
        self.assertEqual(self.b.sids(), [])
        self.assertTrue(any("on-demand node Proxy-9 :1409 stopped: idle 5 min, not used by any chain" in x
                            for x in self.logs), self.logs)

    def test_used_node_is_not_stopped_and_its_idle_counts_from_the_last_use(self):
        self.start("Proxy-9")
        self.wall.t += 600
        busy = {"Proxy-9": "chain chain-1/unit-1"}
        self.assertEqual(self.b.sweep(self.host.node_list(), busy, self.host.node_stop), [])
        self.wall.t += od.ON_DEMAND_IDLE_S - 30                     # released 4.5 min ago: not yet
        self.assertEqual(self.b.sweep(self.host.node_list(), {}, self.host.node_stop), [])
        self.wall.t += 60
        self.assertEqual(self.b.sweep(self.host.node_list(), {}, self.host.node_stop), ["Proxy-9"])

    def test_node_the_user_runs_is_never_booked_or_stopped(self):
        self.assertEqual(self.start("Proxy-8"), [])                 # running already: not started, not booked
        self.wall.t += 3600
        self.assertEqual(self.b.sweep(self.host.node_list(), {}, self.host.node_stop), [])
        self.assertEqual(self.host.stopped, [])
        # booked, then stopped by the user (or the host) and started by the user again: never stopped by the mod
        self.start("Proxy-9")
        self.wall.t += od.GRACE_S + 1
        self.host.nodes[0]["running"] = False
        self.b.sweep(self.host.node_list(), {}, self.host.node_stop)
        self.assertEqual(self.b.sids(), [])
        self.host.nodes[0]["running"] = True
        self.wall.t += 3600
        self.assertEqual(self.b.sweep(self.host.node_list(), {}, self.host.node_stop), [])
        self.assertEqual(self.host.stopped, [])

    def test_just_started_node_not_running_yet_is_kept(self):
        self.b.admit([("Proxy-9", 1409)], self.host.node_list(), {}, self.host.node_stop)
        self.wall.t += 30                                            # NODE_LIST still shows it stopped
        self.b.sweep(self.host.node_list(), {}, self.host.node_stop)
        self.assertEqual(self.b.sids(), ["Proxy-9"])

    def test_limit_stops_the_oldest_idle_first_else_starts_none(self):
        nodes = [node(f"Proxy-{i}", 1500 + i, f"n{i}", running=False) for i in range(6)]
        host = StopHost(nodes)
        b, logs = book(wall=self.wall, max_n=3)

        def start(sids, busy):
            got = b.admit([(s, 1500 + int(s.split("-")[1])) for s in sids], host.node_list(), busy, host.node_stop)
            for n in host.nodes:
                if n["sid"] in {g[0] for g in got}:
                    n["running"] = True
            return [g[0] for g in got]
        self.assertEqual(start(["Proxy-0", "Proxy-1"], {}), ["Proxy-0", "Proxy-1"])
        self.wall.t += 10
        self.assertEqual(start(["Proxy-2", "Proxy-3"], {}), ["Proxy-2"])    # 3 unused booked: the limit
        self.assertEqual(host.stopped, [])                                  # none idle past the grace yet
        self.assertTrue(any("limit 3" in x and "Proxy-3" in x for x in logs), logs)
        self.wall.t += od.GRACE_S + 1
        # Proxy-0 (the oldest) is used by a unit (not counted): 2 unused + 2 wanted > 3 - the oldest idle one
        # (Proxy-1) is stopped first, then both start
        self.assertEqual(start(["Proxy-3", "Proxy-4"], {"Proxy-0": "chain-1/unit-1"}), ["Proxy-3", "Proxy-4"])
        self.assertEqual(host.stopped, [1501])
        self.assertTrue(any("on-demand node Proxy-1 :1501 stopped: limit 3 reached" in x for x in logs), logs)
        self.assertEqual(sorted(b.sids()), ["Proxy-0", "Proxy-2", "Proxy-3", "Proxy-4"])

    def test_book_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mods" / "chains" / od.FILE_NAME
            b1, _ = book(path, wall=self.wall)
            b1.admit([("Proxy-9", 1409)], self.host.node_list(), {}, self.host.node_stop, "chain-1/unit-1")
            self.assertFalse(path.with_name(path.name + ".tmp").exists())
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["nodes"]["Proxy-9"]["port"], 1409)
            self.host.nodes[0]["running"] = True
            self.wall.t += od.ON_DEMAND_IDLE_S + 1
            b2, logs = book(path, wall=self.wall)                   # the mod restarted
            self.assertEqual(b2.sids(), ["Proxy-9"])
            self.assertEqual(b2.sweep(self.host.node_list(), {}, self.host.node_stop), ["Proxy-9"])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["nodes"], {})

    def test_busy_reasons_sources(self):
        nodes = [node("A", 1, "a", chain_bridge={"chain": "chain-3"}), node("B", 2, "b", reserved={"chain": "c"}),
                 node("C", 3, "c"), node("D", 4, "d"), node("E", 5, "e"), node("F", 6, "f"), node("G", 7, "g"),
                 node("H", 8, "h", workspaces=["ws-1"], groups=["g1"])]
        data = {"chains": [{"id": "chain-1", "hops": [{"kind": "proxy", "ref": "C", "pool": ["H"]}],
                            "subs": [{"id": "unit-2", "hop": {"ref": "D"}}]}]}
        state = {"chain-2": {"running": True, "via": 6, "units": [{"id": "unit-1", "ref": "E", "via": 6}]}}
        apps = {"instances": [{"apps": [{"subs": [{"proto": "vless", "proxies": ["G"]}]}]}]}
        busy = od.busy_reasons(nodes, data=data, apps=apps, state=state, profiles=lambda p: [5] if p == 7 else [])
        self.assertEqual(set(busy), {"A", "B", "C", "D", "E", "F", "G"})
        self.assertNotIn("H", busy)                                   # only in a pool / groups: free


class WatcherTest(tb.Base):
    """The real Watcher + Units with the fakes of tests.test_chains_failover: an on-demand start is booked, and the
    sweep stops it only when no unit took it."""

    def setUp(self):
        nodes = tf.NODES + [tb.P4, dict(tb.P5, running=False)]
        self.make2(nodes=nodes)
        self.rt.alive[1265] = 90
        self.host.stopped = []

        def node_stop(port):
            self.host.stopped.append(port)
            for n in self.host.nodes:
                if n["port"] == port:
                    n["running"] = False
            return {"ok": True}
        self.host.node_stop = node_stop
        self.wall = Wall()
        self.w.on_demand = od.OnDemandBook(None, wall=self.wall, log=self.logs.append)
        self.w.step()
        self.b = self.cids()[1]
        self.kill(1, "unit-2", 1264)
        with mock.patch.object(chains_model, "lean_reserve", lambda *a, **k: 2):
            self.assertFalse(self.u.repick(self.b, "unit-2"))
        self.assertIn(1265, self.host.started)
        self.assertEqual(self.w.on_demand.sids(), ["Proxy-5"])
        for n in self.host.nodes:
            if n["sid"] == "Proxy-5":
                n["running"] = True

    def test_started_on_demand_and_not_taken_is_stopped_when_idle(self):
        self.rt.alive[1264] = 80                                      # its own bridge came back: Proxy-5 unused
        self.wall.t += 60
        self.assertEqual(self.w._od_tick(force=True), [])
        self.wall.t += od.ON_DEMAND_IDLE_S
        self.assertEqual(self.w._od_tick(force=True), ["Proxy-5"])
        self.assertEqual(self.host.stopped, [1265])
        self.assertTrue(any("on-demand node Proxy-5 :1265 stopped" in x for x in self.logs), self.logs[-5:])

    def test_taken_by_a_unit_is_not_stopped(self):
        self.run_of(1).nodes = self.host.node_list()
        self.assertTrue(self.u.repick(self.b, "unit-2"))
        self.assertEqual(self.ref(1, "unit-2"), "Proxy-5")
        self.wall.t += 3600
        self.assertEqual(self.w._od_tick(force=True), [])
        self.assertEqual(self.host.stopped, [])
        self.assertEqual(self.w.on_demand.sids(), ["Proxy-5"])        # still booked: stopped once it is let go

    def test_sweep_waits_for_the_first_interval(self):
        self.wall.t += 3600
        self.rt.alive[1264] = 80
        self.assertEqual(self.w._od_tick(), [])                       # the clock of the Watcher: not yet
        self.clock.now += od.FIRST_SWEEP_S + 1
        self.assertEqual(self.w._od_tick(), ["Proxy-5"])
        self.assertEqual(self.w._od_tick(), [])                       # the next one in SWEEP_S


class CleanupCliTest(unittest.TestCase):
    LOG = ("2026-11-16 23:59:00 chain-9: hop 1 has no working running candidate - starting on demand: Proxy-1;"
           " reason=pool_empty\n"
           "2026-11-17 10:00:00 chain-20: unit-1: no working running bridge in its pool - starting on demand:"
           " Proxy-2, Proxy-3; reason=pool_empty\n"
           "2026-11-17 10:05:00 chain-22: hop 1 has no working running candidate - starting on demand: Proxy-4,"
           " Proxy-5; reason=pool_empty\n"
           "2026-11-17 10:06:00 chain-22: NODE_START Proxy-6 :1606\n")

    def run_cli(self, *args):
        nodes = [node("Proxy-1", 1601, "old"), node("Proxy-2", 1602, "free"), node("Proxy-3", 1603, "unit ref"),
                 node("Proxy-4", 1604, "stopped", running=False), node("Proxy-5", 1605, "exit", chain_bridge={"c": 1}),
                 node("Proxy-6", 1606, "not on demand")]
        self.host = StopHost(nodes)
        out = []
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "chains.log"
            log.write_text(self.LOG, encoding="utf-8")
            rc = od.main(["--from-log", str(log), "--date", "2026-11-17", "--no-book", *args], host=self.host,
                         load=lambda: {"chains": []}, load_apps=lambda: {},
                         load_state=lambda: {"chain-20": {"units": [{"id": "unit-1", "ref": "Proxy-3"}]}},
                         profiles=lambda p: [], out=out.append, sleep=lambda s: None)
        return rc, out

    def test_dry_run_lists_and_stops_nothing(self):
        rc, out = self.run_cli("--dry-run")
        self.assertEqual(rc, 0)
        self.assertEqual(self.host.stopped, [])
        text = "\n".join(out)
        self.assertIn("to stop: 1", text)
        self.assertIn("Proxy-2", text)
        self.assertIn("chain chain-20/unit-1", text)                  # Proxy-3: a unit rides it
        self.assertIn("exit node of a chain", text)
        self.assertNotIn("Proxy-1 ", text)                            # yesterday's line
        self.assertNotIn("Proxy-6", text)                             # not an on-demand start
        self.assertIn("dry run - nothing stopped", text)

    def test_without_dry_run_stops_only_the_free_ones(self):
        rc, out = self.run_cli()
        self.assertEqual(rc, 0)
        self.assertEqual(self.host.stopped, [1602])
        self.assertIn("stopped 1 of 1", out[-1])

    def test_log_parse(self):
        got = od.log_sids(self.LOG.splitlines(), None)
        self.assertEqual(sorted(got), ["Proxy-1", "Proxy-2", "Proxy-3", "Proxy-4", "Proxy-5"])
        self.assertEqual(got["Proxy-2"], ("2026-11-17 10:00:00", "chain-20"))


if __name__ == "__main__":
    unittest.main()
