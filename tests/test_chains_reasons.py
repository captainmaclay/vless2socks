"""Failover runner (11.11.2026): the front's real target (a chain left in block is never shown OK while the front
still drops everything), `api bo` only on a change and retried before a front restart, NODE_RESTART only for
WireGuard / AmneziaWG nodes and never while the front routes to block, and the cause of every outage / restart in
chains.log (`reason=<code>` + the data)."""

import json
import os
import tempfile
import unittest
from pathlib import Path

import tests.test_chains_failover as tf
import chains_failover as cf
import chains_units
from vless2socks import chain_front


def lines(logs, part):
    return [x for x in logs if part in x]


class StaleActiveTest(tf.RunnerBase):
    """Regression (repro_stale_active.py): keep() reset `active` to the main unit while the front stayed in block;
    a re-pick that lifted that unit before the next tick never switched the front back - state OK, traffic dropped."""

    def setUp(self):
        self.make()
        self.add_subs(1)
        self.w.step()
        self.cid_ = self.cid()
        self.run_ = self.u.runs[self.cid_]
        for p in (1262, 1310, 1263):
            del self.rt.alive[p]
        for _ in range(3):
            self.u.tick(self.cid_)
        self.assertEqual(self.switches[-1][1], None)
        self.assertIsNone(self.run_.front_target)

    def keep(self):
        self.w._retry_at.pop(self.cid_, None)
        self.u.keep(self.data, self.chain(), self.host.node_list(), None)

    def test_keep_does_not_hide_the_block(self):
        self.keep()
        self.assertIsNone(self.run_.active)                          # the front still routes to block
        self.assertFalse(self.state()["ok"])
        self.assertIn("killswitch цепочки", self.state()["error"])    # the block error is not wiped by keep
        n = len(self.switches)
        self.rt.alive[self.run_.units[self.run_.order[0]].via] = 60     # its own bridge (never another unit's)
        self.assertTrue(self.u.repick(self.cid_, self.run_.order[0]))
        self.u.tick(self.cid_)
        self.assertEqual(len(self.switches), n + 1)                   # the front really goes back
        self.assertEqual(self.switches[-1][1], self.run_.order[0])
        self.assertEqual(self.run_.front_target, self.run_.order[0])
        self.assertTrue(self.state()["ok"])

    def test_no_repeated_switch_to_block(self):
        before = len(lines(self.logs, "-> block"))
        for _ in range(3):                                           # every Watcher step (~36 s on a busy machine)
            self.keep()
            self.u.tick(self.cid_)
        self.assertEqual(len(lines(self.logs, "-> block")), before)
        self.assertEqual(self.switches[-1][1], None)

    def test_a_desynced_front_is_switched(self):
        # whatever `active` says, the decision is made against what the front routes to
        self.run_.active = "unit-1"
        cf.lift(self.run_.health["unit-1"], 40)
        self.u.tick(self.cid_)
        self.assertEqual(self.switches[-1][1], "unit-1")
        self.assertEqual(self.run_.front_target, "unit-1")


class ApiTest(tf.RunnerBase):
    def test_no_api_bo_when_the_front_already_routes_there(self):
        self.make()
        self.add_subs(1)
        self.w.step()
        run = self.u.runs[self.cid()]
        self.assertEqual(run.front_target, "unit-1")
        self.u._switch_to(run, "unit-1")
        self.assertEqual(self.switches, [])
        self.assertEqual(lines(self.logs, ": switch "), [])

    def test_retry_before_a_front_restart(self):
        self.make()
        self.add_subs(1)
        self.w.step()
        answers = iter([(False, "rc=1, stderr: context deadline exceeded"), True])
        self.u._switch = lambda *a: next(answers)
        run = self.u.runs[self.cid()]
        fronts = self.fronts()
        self.u._switch_to(run, "unit-2")
        self.assertEqual(self.fronts(), fronts)                      # the 2nd try answered: no front restart
        self.assertEqual(run.front_target, "unit-2")
        line = lines(self.logs, "answered on try 2")[-1]
        self.assertIn("context deadline exceeded", line)

    def test_failed_api_restarts_the_front_with_the_reason(self):
        self.make()
        self.add_subs(1)
        self.w.step()
        calls = []
        self.u._switch = lambda *a: (calls.append(a), (False, "bal-chain -> unit-2.c: rc=1, stderr: boom"))[1]
        run = self.u.runs[self.cid()]
        self.u._switch_to(run, "unit-2")
        self.assertEqual(len(calls), 1 + len(chains_units.API_RETRY_S))
        self.assertEqual(self.fronts(), 2)
        front = lines(self.logs, ": front on :")[-1]
        self.assertIn("reason=api_failed", front)
        self.assertIn("stderr: boom", front)
        self.assertIn("3 tries", front)
        self.assertEqual(run.front_target, "unit-2")

    def test_chain_front_reports_rc_and_stderr(self):
        class R:
            def __init__(self, code, err=b""):
                self.returncode, self.stderr = code, err
        self.assertFalse(chain_front.switch("x.exe", 41000, None, True,
                                            run=lambda a, **k: R(1, b"failed to dial: timeout\n")))
        err = chain_front.last_error()
        self.assertIn("bal-chain -> block: rc=1, stderr: failed to dial: timeout", err)
        self.assertIn("bal-bridge -> block", err)
        self.assertTrue(chain_front.switch("x.exe", 41000, "unit-1", False, run=lambda a, **k: R(0)))
        self.assertEqual(chain_front.last_error(), "")

        def slow(args, **kw):
            raise chain_front.subprocess.TimeoutExpired(args, 5)
        self.assertFalse(chain_front.add_unit("x.exe", 41000, "unit-2", 1908, run=slow))
        self.assertIn("timeout", chain_front.last_error())


class NodeRestartTest(tf.RunnerBase):
    def wg(self):
        nodes = [dict(n, running=True) for n in tf.NODES]
        self.make(chains=tf.service_chains("Proxy-240"), nodes=nodes)
        self.w.log = self.logs.append
        self.add_subs(1)
        self.w.step()
        self.run_ = self.u.runs[self.cid()]

    def test_wireguard_first_start_restarts_the_node_with_the_profile(self):
        self.wg()
        self.assertEqual(self.host.restarts, [1340])
        line = lines(self.logs, "NODE_RESTART Proxy-240")[-1]
        self.assertTrue(line.startswith(f"{self.cid()}: NODE_RESTART Proxy-240 :1340 ("), line)
        self.assertIn("UDP session died", line)
        self.assertIn("affects profile 6 (:1340)", line)
        self.assertIn("reason=start", line)

    def test_front_restart_in_block_defers_the_node_restart(self):
        self.wg()
        for p in (1262, 1310, 1263):
            del self.rt.alive[p]
        for _ in range(3):
            self.u.tick(self.cid())
        self.assertIsNone(self.run_.front_target)
        self.run_.front_sig = ""
        self.run_.front_why = "reason=sig_changed: test"
        self.u._ensure_front(self.run_)                             # the front restarts while in block
        self.assertEqual(self.host.restarts, [1340])                 # no NODE_RESTART in block
        self.assertTrue(lines(self.logs, "NODE_RESTART Proxy-240 deferred"))
        self.rt.alive[1262] = 60                                     # its own bridge (never another unit's)
        self.assertTrue(self.u.repick(self.cid(), "unit-1"))         # leaves block: the node once
        self.assertEqual(self.run_.front_target, "unit-1")
        self.assertEqual(self.host.restarts, [1340, 1340])
        self.assertIn("deferred while the front was in block", lines(self.logs, "NODE_RESTART Proxy-240 :1340")[-1])
        self.u.tick(self.cid())
        self.assertEqual(self.host.restarts, [1340, 1340])

    def test_tcp_node_is_watched_not_restarted(self):
        self.make(chains=tf.service_chains())
        self.w.log = self.logs.append
        self.add_subs(1)
        self.w.step()
        run = self.u.runs[self.cid()]
        self.assertEqual(self.host.restarts, [])
        self.assertIn("(socks5, TCP) not restarted", lines(self.logs, "node Proxy-77")[-1])
        self.u.tick(self.cid())
        self.assertIsNone(run.node_watch)                            # the node answers: nothing to do
        # the node does not answer after a front restart while the chain works: NODE_RESTART with the reason
        run.front_sig = ""
        self.u._ensure_front(run)
        del self.rt.alive[1377]
        self.u.tick(self.cid())
        self.assertEqual(self.host.restarts, [])
        self.clock.now += chains_units.NODE_WATCH_S + 1
        self.u.tick(self.cid())
        self.assertEqual(self.host.restarts, [1377])
        line = lines(self.logs, "NODE_RESTART Proxy-77 :1377")[-1]
        self.assertIn("reason=node_watch", line)
        self.assertIn("affects profile 5 (:1377)", line)

    def test_no_node_watch_restart_while_in_block(self):
        self.make(chains=tf.service_chains())
        self.add_subs(1)
        self.w.step()
        run = self.u.runs[self.cid()]
        for p in (1262, 1310, 1263, 1377):
            del self.rt.alive[p]
        for _ in range(3):
            self.u.tick(self.cid())
        self.assertIsNone(run.front_target)
        self.clock.now += 10 * chains_units.NODE_WATCH_S
        self.u.tick(self.cid())
        self.assertEqual(self.host.restarts, [])


class DeathReasonTest(tf.RunnerBase):
    def setUp(self):
        self.make()
        self.add_subs(2)
        self.w.step()
        self.u.tick(self.cid())
        self.run_ = self.u.runs[self.cid()]

    def test_bridge_dead(self):
        del self.rt.alive[1262]
        for _ in range(3):
            self.u.tick(self.cid())
        line = lines(self.logs, "unit-1 failed 3 probes - killswitch")[-1]
        self.assertIn("reason=bridge_dead: bridge (hop 1, Proxy-1 :1262) dead", line)
        self.assertIn("fails 3/3, last OK ", line)
        self.assertIn("reason=bridge_dead", lines(self.logs, ": switch unit-1 -> unit-2")[-1])
        self.assertIn("repair now (its bridge is dead)", lines(self.logs, "unit-1 killswitch ->")[-1])

    def test_bridge_alive_path_dead_timeout(self):
        port = self.run_.units["unit-1"].probes[-1]
        self.rt.probe_via[port] = 1
        self.u._failed_in[port] = chains_units.PROBE_S               # (the fake answers at once: as a timeout)
        orig = self.u.measure

        def measure(p, target, timeout=chains_units.PROBE_S):
            ok, ms = orig(p, target, timeout)
            if not ok and p == port:
                self.u._failed_in[p] = timeout
            return ok, ms
        self.u.measure = measure
        for _ in range(3):
            self.u.tick(self.cid())
        line = lines(self.logs, "unit-1 failed 3 probes")[-1]
        self.assertIn("reason=e2e_timeout: bridge alive (hop 1, Proxy-1 :1262, 50 ms), path past it dead", line)
        self.assertIn("no answer in 6 s (timeout)", line)
        self.assertIn("killswitch -> draining", lines(self.logs, "unit-1 killswitch")[-1])

    def test_port_closed(self):
        self.u._port_open = lambda p: False
        self.rt.probe_via[self.run_.units["unit-1"].probes[-1]] = 1
        for _ in range(3):
            self.u.tick(self.cid())
        self.assertIn("reason=port_closed", lines(self.logs, "unit-1 failed 3 probes")[-1])

    def test_unit_process_exit_and_restart_reason(self):
        self.run_.units["unit-2"].proc.up = False
        self.u.tick(self.cid())
        self.u.tick(self.cid())
        self.assertEqual(len(lines(self.logs, "unit-2 xray process exited")), 1)   # once, not every tick
        self.assertIn("reason=proc_exit", lines(self.logs, "unit-2 xray process exited")[-1])
        self.w._retry_at.pop(self.cid(), None)
        self.u.keep(self.data, self.chain(), self.host.node_list(), None)
        self.assertIn("reason=proc_exit: its xray exited", lines(self.logs, "unit-2 started via")[-1])

    def test_signature_change_names_the_field(self):
        ur = self.run_.units["unit-2"]
        self.run_.build["urls"] = ["vless://changed"]
        self.u._start_unit(self.run_, ur, False)
        line = lines(self.logs, "unit-2 started via")[-1]
        self.assertIn("reason=sig_changed: config changed: hop URLs", line)

    def test_repick_logs(self):
        for p in (1262, 1310, 1263):
            del self.rt.alive[p]
        for _ in range(3):
            self.u.tick(self.cid())
        for _ in range(3):
            self.assertFalse(self.u.repick(self.cid(), "unit-1"))
        silent = lines(self.logs, "unit-1 repick: pool silent")
        self.assertEqual(len(silent), 1)                                # transitions only
        self.assertIn("0/1 candidates answered", silent[0])          # Proxy-2 / Proxy-3: held by unit-2 / unit-3
        self.assertIn("reason=pool_silent", silent[0])
        self.host.nodes.append(tf.node("Proxy-4", 1264, "Польша", bridge=True))   # a free bridge (17.11.2026)
        self.u.runs[self.cid()].nodes = self.host.node_list()
        self.rt.alive[1264] = 70
        self.assertTrue(self.u.repick(self.cid(), "unit-1"))
        line = lines(self.logs, "killswitch lifted")[-1]
        self.assertIn("reason=repick: Proxy-1 -> Proxy-4 (Proxy-1 dropped: bridge (hop 1, Proxy-1 :1262) dead", line)
        self.assertIn("1/2 pool candidates answered", line)
        self.assertIn("reason=repick: unit-1 works again", lines(self.logs, ": switch block -> unit-1")[-1])

    def test_warmup_reason(self):
        self.make(warmup_s=100)
        self.add_subs(1)
        self.w.step()
        del self.rt.alive[1262]
        self.u.tick(self.cid())
        self.assertIn("reason=warmup", lines(self.logs, "not up yet (warm-up)")[-1])


class PlainChainReasonTest(tf.RunnerBase):
    def test_plain_restart_reasons(self):
        self.make()
        self.w.log = self.logs.append
        self.w.step()
        cid = self.cid()
        self.assertIn("reason=start", lines(self.logs, f"{cid}: started via")[-1])
        self.w.procs[cid].up = False                                # the chain xray exited by itself
        self.w.check()
        self.w.step()
        self.assertIn("reason=proc_exit: the chain xray exited", lines(self.logs, f"{cid}: started via")[-1])
        self.data["chains"][0]["hops"][1]["note"] = "x"             # a stored field of hop 2 changed
        self.w.check()
        self.w.step()
        self.assertIn("reason=sig_changed: hop 2: note", lines(self.logs, f"{cid}: started via")[-1])


class ProfilesTest(unittest.TestCase):
    def test_profiles_of_port(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "system_profiles.json"
            p.write_text(json.dumps({"profiles": [{"id": 5, "logical": 5, "pinned_port": 1313},
                                                  {"id": 9, "logical": 2, "pinned_port": 1313},
                                                  {"id": 6, "logical": 6, "pinned_port": 1306}]}), encoding="utf-8")
            self.assertEqual(chains_units.profiles_of_port(1313, p), [2, 5])
            self.assertEqual(chains_units.profiles_of_port(1400, p), [])
            os.utime(p, None)
        self.assertEqual(chains_units.profiles_of_port(1313, Path("no/such/file.json")), [])
        self.assertEqual(chains_units.affects_text(1313, [5]), "affects profile 5 (:1313)")
        self.assertEqual(chains_units.affects_text(1313, [2, 5]), "affects profiles 2, 5 (:1313)")
        self.assertEqual(chains_units.affects_text(1313, []), "affects no system profile (:1313)")

    def test_diff(self):
        self.assertEqual(chains_units._diff({"via": 1, "hop 2": {"ref": "a", "x": 1}},
                                            {"via": 2, "hop 2": {"ref": "b", "x": 1}}), "hop 2: ref; via 1 -> 2")


if __name__ == "__main__":
    unittest.main()
