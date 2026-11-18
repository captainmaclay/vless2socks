"""Decision of the user 17.11.2026: a new failover sub-chain inherits the favorites sets of hop 1 of ITS chain
(chains_failover.unit_sets / new_unit_hop); the global failover sets ("Bridge отказоустойчивости") are an addition
after them; a hop 1 without favorites sets - the failover sets only (as before)."""

import unittest

import chains_failover as cf
import chains_model as cm


def n(sid, port, proto="vless", running=True, **kw):
    return dict({"sid": sid, "name": sid.lower(), "port": port, "proto": proto, "running": running}, **kw)


NODES = [n("N", 1300, "wireguard"), n("B1", 1310, bridge=True),
         n("D1", 1311, running=False), n("D2", 1312, running=False),          # the "dead" set
         n("L1", 1321), n("L2", 1322), n("L3", 1323),                         # the "live" set
         n("A1", 1331, "amneziawg"), n("A2", 1332, "amneziawg"),
         n("P1", 1341), n("X", 1350, "socks5")]


class ServiceChainUnitSetsTest(unittest.TestCase):
    """On-Bridge (service) chain with favorites bridges: the case of chain-14/16/21."""

    def setUp(self):
        self.d = cm.empty()
        cm.make_onbridge_chain(self.d, "N", NODES)
        self.dead = cm.new_set(self.d, "dead", "vless", ["D1", "D2"])["id"]
        self.live = cm.new_set(self.d, "live", "vless", ["L1", "L2", "L3"])["id"]
        self.awg = cm.new_set(self.d, "awg", "amneziawg", ["A1", "A2"])["id"]
        cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [self.dead, self.live], NODES)
        self.c = cm.onbridge_chain(self.d, "N")

    def test_own_sets_first_then_failover(self):
        cm.set_failover_sets(self.d, [self.dead, self.awg])
        self.assertEqual(cf.unit_sets(self.c, self.d), [self.dead, self.live, self.awg])

    def test_new_unit_hop_inherits_the_chain_sets(self):
        cm.set_failover_sets(self.d, [self.dead])          # the old global failover: only the dead set
        h = cf.new_unit_hop(self.c, NODES, self.d)
        self.assertEqual(cm.hop_sets(h), [self.dead, self.live])
        self.assertEqual(h["bridge_src"], cm.BRIDGE_SRC_SETS)
        for sid in ("L1", "L2", "L3"):
            self.assertIn(sid, h["pool"])

    def test_add_sub_rides_a_live_bridge_of_the_chain_sets(self):
        cm.set_failover_sets(self.d, [self.dead])
        main = self.c["hops"][0]["ref"]
        sub = cf.add_sub(self.c, NODES, None, self.d)
        self.assertIn(sub["ref"], {"L1", "L2", "L3"} - {main})   # running first, not the main bridge
        self.assertEqual(cm.hop_sets(sub["hop"]), [self.dead, self.live])

    def test_service_chain_takes_failover_sets_of_any_type(self):
        cm.set_failover_sets(self.d, [self.awg])
        self.assertEqual(cf.unit_sets(self.c, self.d), [self.dead, self.live, self.awg])

    def test_group_bridge_takes_failover_only(self):
        d = cm.empty()
        cm.make_onbridge_chain(d, "N", NODES)               # the group 🌉 Bridge: no favorites sets
        st = cm.new_set(d, "fo", "vless", ["L1"])["id"]
        cm.set_failover_sets(d, [st])
        self.assertEqual(cf.unit_sets(cm.onbridge_chain(d, "N"), d), [st])


class PlainChainUnitSetsTest(unittest.TestCase):
    def chain(self, d, sets=()):
        c = cm.new_chain(d, hops=[{"kind": "proxy", "ref": "L1", "auto": True, "pool": ["L1"]},
                                  cm.hop("proxy", "X")], nodes=NODES, auto=True)
        if sets:
            cm.bind_sets(d, c, 0, list(sets), NODES)
        return c

    def test_own_vless_sets_skip_failover_of_other_types(self):
        d = cm.empty()
        live = cm.new_set(d, "live", "vless", ["L1", "L2", "L3"])["id"]
        more = cm.new_set(d, "more", "vless", ["P1"])["id"]
        awg = cm.new_set(d, "awg", "amneziawg", ["A1", "A2"])["id"]
        c = self.chain(d, [live])
        cm.set_failover_sets(d, [awg, more])
        self.assertEqual(cf.unit_sets(c, d), [live, more])   # a plain hop 1 never mixes types
        h = cf.new_unit_hop(c, NODES, d)
        self.assertEqual(h.get("type"), "vless")
        self.assertEqual(h["pool"], ["L1", "L2", "L3", "P1"])

    def test_no_own_sets_failover_only(self):
        d = cm.empty()
        awg = cm.new_set(d, "awg", "amneziawg", ["A1", "A2"])["id"]
        c = self.chain(d)
        cm.set_failover_sets(d, [awg])
        self.assertEqual(cf.unit_sets(c, d), [awg])
        self.assertEqual(cf.unit_sets(c, cm.empty()), list(cm.FAILOVER_DEFAULT_SETS))

    def test_no_repeats(self):
        d = cm.empty()
        live = cm.new_set(d, "live", "vless", ["L1", "L2"])["id"]
        c = self.chain(d, [live])
        cm.set_failover_sets(d, [live])
        self.assertEqual(cf.unit_sets(c, d), [live])


if __name__ == "__main__":
    unittest.main()
