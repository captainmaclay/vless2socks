"""Failover units (11.11.2026): 3 failed probes to switch; the active unit whose own bridge still answers is
drained (no restart for DRAIN_S, live connections finish), a dead bridge is repaired at once; with no other unit
the drained one takes the traffic back instead of blocking the chain."""

import unittest

import tests.test_chains_failover as tf
import chains_failover as cf
import chains_units
from vless2socks import chain_front


class DrainTest(tf.RunnerBase):
    def setUp(self):
        self.make()
        self.add_subs(2)
        self.w.step()
        self.u.tick(self.cid())
        self.run_ = self.u.runs[self.cid()]
        self.assertEqual(self.run_.active, "unit-1")

    def unit(self, uid):
        return self.run_.units[uid]

    def fail_end_to_end(self, uid):
        """The probe through the whole unit fails, its own bridge (probe 1) still answers."""
        ur = self.unit(uid)
        self.rt.probe_via[ur.probes[-1]] = 1                       # no such bridge: the end-to-end probe fails

    def starts(self, uid):
        return sum(1 for s in self.rt.started if s[0] == chain_front.unit_dir(self.cid(), uid))

    def test_three_failures_to_switch(self):
        self.assertEqual(cf.FAILS_TO_SWITCH, 3)
        self.fail_end_to_end("unit-1")
        self.u.tick(self.cid())
        self.u.tick(self.cid())
        self.assertEqual(self.run_.active, "unit-1")                # two lost probes: nothing yet
        self.u.tick(self.cid())
        self.assertNotEqual(self.run_.active, "unit-1")

    def test_live_bridge_is_drained_then_repaired(self):
        before = self.starts("unit-1")
        self.fail_end_to_end("unit-1")
        for _ in range(3):
            self.u.tick(self.cid())
        self.assertEqual(self.run_.active, "unit-2")                # new connections go to the next unit
        self.assertEqual(self.starts("unit-1"), before)             # ... the old one is not restarted
        self.assertFalse(chain_front.killed(self.unit_cfg("unit-1")))
        self.assertIsNotNone(self.unit("unit-1").drain_until)
        self.assertTrue(any("draining" in line for line in self.logs))
        self.clock.now += chains_units.DRAIN_S + 1
        self.u.tick(self.cid())
        self.assertTrue(any("drain over" in line for line in self.logs))
        self.assertIsNone(self.unit("unit-1").drain_until)
        self.assertTrue(chain_front.killed(self.unit_cfg("unit-1")))  # repaired: restarted in killswitch

    def test_dead_bridge_is_repaired_at_once(self):
        del self.rt.alive[1262]                                     # the bridge of unit-1 dies
        for _ in range(3):
            self.u.tick(self.cid())
        self.assertEqual(self.run_.active, "unit-2")
        self.assertIsNone(self.unit("unit-1").drain_until)
        self.assertTrue(chain_front.killed(self.unit_cfg("unit-1")))
        self.assertFalse(any("draining" in line for line in self.logs))

    def test_alone_with_a_live_bridge_it_stays_active(self):
        del self.rt.alive[1310]                                     # the other units die first
        del self.rt.alive[1263]
        for _ in range(3):
            self.u.tick(self.cid())
        self.assertEqual(self.run_.active, "unit-1")
        self.fail_end_to_end("unit-1")
        for _ in range(3):
            self.u.tick(self.cid())
        self.assertEqual(self.run_.active, "unit-1")                # not blocked: its connections keep going
        self.assertFalse(chain_front.killed(self.unit_cfg("unit-1")))


if __name__ == "__main__":
    unittest.main()
