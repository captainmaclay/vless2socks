"""Tests for chain socket policy (connIdle), false warmup prevention, and concurrent repick pool fairness."""

import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT / "mods" / "chains")):
    if p not in sys.path:
        sys.path.insert(0, p)

from vless2socks import chain_front, chain_runtime  # noqa: E402
import chains_units  # noqa: E402
import tests.test_chains_failover as tf  # noqa: E402

setUpModule, tearDownModule = tf.setUpModule, tf.tearDownModule


class ChainPolicyTest(unittest.TestCase):
    def test_build_chain_config_includes_idle_policy_and_probe_user_level(self):
        chain = {
            "id": "chain-30",
            "port": 1914,
            "hops": [
                {"kind": "proxy", "ref": "Proxy-106"},
                {"kind": "proxy", "ref": "Proxy-77"},
            ],
        }
        cfg = chain_runtime.build_chain_config(
            chain,
            1177,
            ["socks5://1.2.3.4:1080"],
            [51914, 51915],
            parallel={0: {"members": [("socket:1278", 51921)], "probe": 51917}},
        )
        pol = cfg.get("policy", {}).get("levels", {})
        self.assertEqual(pol["0"]["connIdle"], chain_runtime.CHAIN_CONN_IDLE_S)
        self.assertEqual(pol[str(chain_runtime.PROBE_USER_LEVEL)]["connIdle"], chain_runtime.PROBE_CONN_IDLE_S)
        by_tag = {ib["tag"]: ib for ib in cfg["inbounds"]}
        self.assertNotIn("userLevel", by_tag["chain-in"]["settings"])
        for tag in ("probe-1", "probe-2", "par-1-0", "par-1-1"):
            self.assertEqual(by_tag[tag]["settings"].get("userLevel"), chain_runtime.PROBE_USER_LEVEL)

    def test_build_front_config_includes_idle_policy(self):
        units = [{"id": "unit-1", "port": 1919, "bridge_port": 2018}]
        cfg = chain_front.build_front_config(1909, units, "unit-1", 40000, 2008, [("72.56.180.46", 8000)])
        pol = cfg.get("policy", {}).get("levels", {})
        self.assertEqual(pol["0"]["connIdle"], chain_runtime.CHAIN_CONN_IDLE_S)
        self.assertEqual(pol[str(chain_runtime.PROBE_USER_LEVEL)]["connIdle"], chain_runtime.PROBE_CONN_IDLE_S)


class WarmupAfterOkTest(tf.RunnerBase):
    def setUp(self):
        self.make(warmup_s=chains_units.WARMUP_S)
        self.add_subs(1)
        self.w.step()
        self.run_ = self.u.runs[self.cid()]

    def test_already_worked_unit_is_not_treated_as_warmup_when_bridge_dies(self):
        # First tick: unit-1 answers -> last_ok is recorded.
        self.u.tick(self.cid())
        ur = self.run_.units["unit-1"]
        self.assertIsNotNone(ur.last_ok)
        self.assertTrue(self.run_.health["unit-1"].ok)

        # Bridge dies while still well inside WARMUP_S (180 s): must count as real failure, NOT warm-up.
        del self.rt.alive[1262]
        self.clock.now += chains_units.PROBE_EVERY_S + 1
        self.u.tick(self.cid())
        self.clock.now += self.u.fail_span_s + 1
        self.u.tick(self.cid())
        h = self.run_.health["unit-1"]
        self.assertTrue(h.kill)
        self.assertNotIn("стартует", h.error)


class ConcurrentRepickNoStarvationTest(tf.RunnerBase):
    def test_queued_unit_repick_sees_freed_pool_instead_of_0_of_1(self):
        nodes = list(tf.NODES) + [tf.node("Proxy-4", 1264, "Швеция", bridge=True)]
        self.make(nodes=nodes, warmup_s=0)
        self.rt.alive[1264] = 45
        self.add_subs(1)
        self.w.step()
        cid = self.cid()
        run = self.u.runs[cid]

        # Put both units in killswitch with dead bridges; 2 free bridges remain alive (Proxy-3, Proxy-4).
        for uid in ("unit-1", "unit-2"):
            ur = run.units[uid]
            self.rt.alive.pop(ur.via, None)
            run.health[uid].kill = True
            run.health[uid].ok = False

        # Force overlap: unit-1 enters _POOL_SWEEP, signals unit-2 to start repick while
        # unit-1 is probing, then finishes so unit-2 runs immediately after.
        entered = threading.Event()
        proceed = threading.Event()
        orig_many = self.u._many
        seen_counts: list[int] = []
        call_n = 0
        lock = threading.Lock()

        def slow_many(ports, target, workers=None):
            nonlocal call_n
            with lock:
                call_n += 1
                idx = call_n
                seen_counts.append(len(ports))
            if idx == 1:
                entered.set()
                proceed.wait(timeout=2.0)
            return orig_many(ports, target, workers=workers)

        self.u._many = slow_many
        results: dict[str, bool] = {}

        t1 = threading.Thread(target=lambda: results.__setitem__("unit-1", self.u.repick(cid, "unit-1")))
        t2 = threading.Thread(target=lambda: results.__setitem__("unit-2", self.u.repick(cid, "unit-2")))
        t1.start()
        self.assertTrue(entered.wait(timeout=2.0))
        t2.start()
        time.sleep(0.05)  # let t2 reach _POOL_SWEEP while t1 is inside it
        proceed.set()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        self.assertTrue(results.get("unit-1"))
        self.assertTrue(results.get("unit-2"))
        # Both sweeps saw real free pool candidates (not starved to 0/1) and picked distinct bridges.
        self.assertEqual(len(seen_counts), 2)
        self.assertGreaterEqual(seen_counts[1], 2)
        self.assertFalse(run.health["unit-1"].kill)
        self.assertFalse(run.health["unit-2"].kill)
        self.assertNotEqual(run.units["unit-1"].ref, run.units["unit-2"].ref)


if __name__ == "__main__":
    unittest.main()
