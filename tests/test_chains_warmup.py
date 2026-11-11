"""Warm-up of failover units (11.11.2026): during WARMUP_S after the runner of a chain starts, a failed probe of a
unit whose own bridge does not answer yet is not counted (the pool of AmneziaWG mihomo is still starting) - no
killswitch at program start; a bridge that answers, or the end of the warm-up, counts as usual."""

import unittest

import tests.test_chains_failover as tf
import chains_units
from vless2socks import chain_front

setUpModule, tearDownModule = tf.setUpModule, tf.tearDownModule     # the 2-failure scenarios (see tf)


class WarmupTest(tf.RunnerBase):
    def setUp(self):
        self.make(warmup_s=chains_units.WARMUP_S)
        self.add_subs(1)
        self.w.step()
        self.run_ = self.u.runs[self.cid()]

    def ticks(self, n=3):
        for _ in range(n):
            self.u.tick(self.cid())

    def test_default_is_on(self):
        self.assertGreater(chains_units.WARMUP_S, 0)
        self.assertEqual(self.u.warmup_s, chains_units.WARMUP_S)

    def test_bridge_not_up_yet_is_not_counted(self):
        del self.rt.alive[1262]                                      # the bridge of unit-1 is still starting
        self.ticks()
        h = self.run_.health["unit-1"]
        self.assertFalse(h.kill)
        self.assertEqual(h.fails, 0)
        self.assertIn("стартует", h.error)
        self.assertFalse(chain_front.killed(self.unit_cfg("unit-1")))
        self.assertEqual(self.run_.active, "unit-2")                 # the front uses the unit that works
        self.assertEqual(sum("warm-up" in line for line in self.logs), 1)     # one line, not one per tick
        self.rt.alive[1262] = 50                                     # the bridge is up: the unit just works
        self.ticks(1)
        self.assertTrue(h.ok)
        self.assertEqual(h.error, "")

    def test_bridge_that_answers_counts_as_usual(self):
        ur = self.run_.units["unit-1"]
        self.rt.probe_via[ur.probes[-1]] = 1                         # the path fails past a live bridge
        self.ticks(2)
        self.assertTrue(self.run_.health["unit-1"].kill)

    def test_after_the_warm_up_it_counts(self):
        del self.rt.alive[1262]
        self.clock.now += chains_units.WARMUP_S + 1
        self.ticks(2)
        self.assertTrue(self.run_.health["unit-1"].kill)
        self.assertTrue(chain_front.killed(self.unit_cfg("unit-1")))


if __name__ == "__main__":
    unittest.main()
