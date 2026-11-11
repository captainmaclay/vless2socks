"""The downtime in chains.log (11.11.2026): the switch of a chain from a failed unit to a working one carries the time
the traffic did not work (from the first failed probe of the active unit); ok: False -> True of a chain carries the
time since ok: True -> False."""

import unittest

import tests.test_chains_failover as tf
import chains_units


class UnitDowntimeTest(tf.RunnerBase):
    def setUp(self):
        self.make()
        self.add_subs(2)
        self.w.step()
        self.u.tick(self.cid())
        self.run_ = self.u.runs[self.cid()]
        self.assertEqual(self.run_.active, "unit-1")

    def switch_lines(self):
        return [line for line in self.logs if ": switch " in line]

    def test_switch_logs_downtime_from_first_failed_probe(self):
        self.rt.probe_via[self.run_.units["unit-1"].probes[-1]] = 1   # the end-to-end probe of unit-1 fails
        self.u.tick(self.cid())                                       # first failed probe: the outage starts
        self.clock.now += 2.0
        self.u.tick(self.cid())
        self.clock.now += 2.5
        self.u.tick(self.cid())                                       # third one: the switch
        self.assertEqual(self.run_.active, "unit-2")
        line = self.switch_lines()[-1]
        self.assertIn("switch unit-1 -> unit-2, downtime 4.5 s", line)
        self.assertIn("no traffic since", line)
        self.assertIsNone(self.run_.down_since)

    def test_blip_does_not_count(self):
        port = self.run_.units["unit-1"].probes[-1]
        good = self.rt.probe_via[port]
        self.rt.probe_via[port] = 1
        self.u.tick(self.cid())
        self.assertIsNotNone(self.run_.down_since)
        self.rt.probe_via[port] = good                                # answers again
        self.u.tick(self.cid())
        self.assertIsNone(self.run_.down_since)

    def test_plain_switch_has_no_downtime(self):
        self.u._switch_to(self.run_, "unit-2")
        self.assertNotIn("downtime", self.switch_lines()[-1])


class FormatTest(unittest.TestCase):
    def test_format(self):
        self.assertEqual(chains_units.fmt_downtime(3.04), "3.0 s")
        self.assertEqual(chains_units.fmt_downtime(128), "2 min 08 s")


class WatcherDowntimeTest(tf.RunnerBase):
    def test_ok_back_logs_downtime(self):
        self.make()
        self.w.log = self.logs.append
        self.w._put("chain-x", ok=True)
        self.w._put("chain-x", ok=False, error="boom")
        self.clock.now += 128
        self.w._put("chain-x", ok=True, error="", ping_ms=250)
        line = [x for x in self.logs if "chain-x: ok: False -> True" in x][-1]
        self.assertTrue(line.endswith("(250 ms), downtime 2 min 08 s"), line)


if __name__ == "__main__":
    unittest.main()
