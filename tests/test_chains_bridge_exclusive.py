"""Exclusive bridges at run time (decision of the user 17.11.2026, chains_units.BridgeClaims): one bridge (hop 1 proxy,
its sid) belongs to at most ONE unit over every chain the mod keeps up - two chains on a common pool never get one
bridge, two units of one chain neither (a unit in killswitch keeps its bridge), a conflict that is already there is
settled in favour of the holder / the main node / a manual hop / the active unit (the loser re-picks, the holder never
gets bridge_gone), no free bridge - on-demand starts of free pool bridges, never a held one; a manual hop 1 of a
plain chain is held too. The fakes of tests.test_chains_failover (no xray, no network, no threads)."""

import unittest
from unittest import mock

import tests.test_chains_failover as tf

setUpModule, tearDownModule = tf.setUpModule, tf.tearDownModule     # the 2-failure scenarios (see tf)
cf = tf.cf
chains_model = tf.chains_model
chains_units = tf.chains_units
node = tf.node

P4 = node("Proxy-4", 1264, "Польша", bridge=True)
P5 = node("Proxy-5", 1265, "Швеция", bridge=True)
MORE = tf.NODES + [P4, P5]                                   # Proxy-5 does not answer until a test says so


def two_chains(nodes=MORE):
    """Chain A (:1904): unit-1 Proxy-1, unit-2 Proxy-2; chain B (:1905): unit-1 Proxy-3, unit-2 Proxy-4 - one pool."""
    d = tf.plain_chains()
    b = chains_model.new_chain(d, hops=[{"kind": "proxy", "ref": "Proxy-3", "auto": True, "pool": list(tf.POOL)},
                                        chains_model.hop("proxy", "Proxy-77")], nodes=nodes, auto=True)
    b["port"] = 1905
    d = chains_model.normalize(d)
    a, b = d["chains"]
    cf.add_sub(a, nodes, None, d)
    cf.add_sub(b, nodes, None, d)
    d = chains_model.normalize(d)
    assert [u["ref"] for u in cf.units(d["chains"][0])] == ["Proxy-1", "Proxy-2"]
    assert [u["ref"] for u in cf.units(d["chains"][1])] == ["Proxy-3", "Proxy-4"]
    return d


class Base(tf.RunnerBase):
    def make2(self, data=None, nodes=MORE):
        self.make(chains=data or two_chains(nodes), nodes=nodes)
        self.rt.alive[1264] = 80
        return self.w

    def cids(self):
        return [c["id"] for c in self.data["chains"]]

    def run_of(self, k):
        return self.u.runs[self.cids()[k]]

    def ref(self, k, uid):
        return next(u["ref"] for u in cf.units(self.data["chains"][k]) if u["id"] == uid)

    def kill(self, k, uid, port):
        """Bridge `port` of unit `uid` of chain k dies: two failed ticks - killswitch."""
        self.rt.alive.pop(port, None)
        for _ in range(2):
            self.u.tick(self.cids()[k])
        self.assertTrue(self.run_of(k).health[uid].kill)

    def holders(self):
        return self.w.bridges.snapshot()

    def assert_exclusive(self):
        """No two running units / plain hops of the mod ride one bridge."""
        seen = {}
        for cid, run in self.u.runs.items():
            for uid, ur in run.units.items():
                if ur.ref:
                    self.assertNotIn(ur.ref, seen, f"{cid}/{uid} and {seen.get(ur.ref)} share {ur.ref}")
                    seen[ur.ref] = (cid, uid)


class RegistryTest(unittest.TestCase):
    def test_claim_rank_steal_release(self):
        c = chains_units.BridgeClaims(clock=lambda: 1.0)
        self.assertEqual(c.claim("P1", "chain-2", "unit-2", "B", (1, 1, 1)), (True, None))
        got, other = c.claim("P1", "chain-3", "unit-1", "C", (1, 1, 1))
        self.assertFalse(got)                                       # a tie: the holder keeps it (it took it first)
        self.assertEqual((other.cid, other.uid), ("chain-2", "unit-2"))
        self.assertEqual(c.busy("P1", "chain-3", "unit-1"), "мост занят: B")
        self.assertEqual(c.busy("P1", "chain-2", "unit-2"), "")     # its own
        got, other = c.claim("P1", "chain-3", "unit-1", "C", (1, 1, 0), steal=False)
        self.assertFalse(got)                                       # a pick never takes it, whatever the rank
        got, other = c.claim("P1", "chain-22", "unit-4", "Главный узел", (0, 1, 1))
        self.assertTrue(got)                                        # the main node outranks: the conflict is its
        self.assertEqual(other.cid, "chain-2")
        self.assertEqual(c.owned("chain-22", "unit-4"), "P1")
        self.assertEqual(c.owned("chain-2", "unit-2"), "")
        self.assertTrue(c.claim("P2", "chain-22", "unit-4", "Главный узел", (0, 1, 1))[0])
        self.assertIsNone(c.holder("P1"))                           # one owner - one bridge: the old one is free
        self.assertEqual(c.busy_set("chain-2", "unit-2"), {"P2"})
        c.release("chain-22")
        self.assertEqual(c.snapshot(), {})

    def test_rank(self):
        auto = {"kind": "proxy", "ref": "P1", "auto": True, "pool": ["P1"]}
        manual = {"kind": "proxy", "ref": "P1"}
        tun = {"service": chains_model.SERVICE_SYSTEM_TUN} if hasattr(chains_model, "SERVICE_SYSTEM_TUN") else None
        self.assertEqual(chains_units.claim_rank({}, auto, False), (1, 1, 1))
        self.assertEqual(chains_units.claim_rank({}, manual, True), (1, 0, 0))
        self.assertTrue(chains_units.manual_hop(dict(auto, lock=True)))
        self.assertFalse(chains_units.manual_hop({"kind": "proxy", "ref": "P1", "pool_source": "bridge"}))
        if tun is not None and chains_model.is_system_tun(tun):
            self.assertEqual(chains_units.claim_rank(tun, auto, False)[0], 0)


class TwoChainsTest(Base):
    def test_two_chains_on_one_pool_never_share_a_bridge(self):
        self.make2()
        self.assertEqual(self.w.step(), "done")
        self.assert_exclusive()
        self.assertEqual(len(self.holders()), 4)
        a, b = self.cids()
        # unit-2 of B loses Proxy-4: the live Proxy-1..3 are held by A and B/unit-1 - none is taken
        self.kill(1, "unit-2", 1264)
        self.assertFalse(self.u.repick(b, "unit-2"))
        self.assertEqual(self.ref(1, "unit-2"), "Proxy-4")
        self.assertTrue(self.run_of(1).health["unit-2"].kill)
        self.assertFalse(any(h.kill for h in self.run_of(0).health.values()))     # A untouched
        self.assert_exclusive()
        # a free bridge answers: it is taken
        self.rt.alive[1265] = 90
        self.assertTrue(self.u.repick(b, "unit-2"))
        self.assertEqual(self.ref(1, "unit-2"), "Proxy-5")
        self.assertEqual(self.holders()["Proxy-5"], (b, "unit-2"))
        self.assertNotIn("Proxy-4", self.holders())                  # its old one is free again
        self.assert_exclusive()

    def test_all_bridges_held_by_others_says_so_and_takes_none(self):
        self.make2()
        self.w.step()
        b = self.cids()[1]
        self.kill(1, "unit-2", 1264)
        self.host.nodes = [n for n in self.host.nodes if n["sid"] not in ("Proxy-4", "Proxy-5")]   # gone
        self.run_of(1).nodes = self.host.node_list()
        self.assertFalse(self.u.repick(b, "unit-2"))
        h = self.run_of(1).health["unit-2"]
        self.assertIn(chains_units.ALL_BUSY, h.error)
        self.assertTrue(any("held by other chains" in x for x in self.logs), self.logs[-5:])
        self.assert_exclusive()

    def test_no_free_running_bridge_starts_free_ones_on_demand_never_a_held_one(self):
        nodes = tf.NODES + [P4, dict(P5, running=False)]
        self.make2(nodes=nodes)
        self.rt.alive[1265] = 90
        self.w.step()
        b = self.cids()[1]
        self.kill(1, "unit-2", 1264)
        self.host.started.clear()
        with mock.patch.object(chains_model, "lean_reserve", lambda *a, **k: 2):
            self.assertFalse(self.u.repick(b, "unit-2"))
        self.assertIn(1265, self.host.started)                        # the free stopped Proxy-5 on demand
        self.assertFalse({1262, 1310, 1263} & set(self.host.started))
        self.assertEqual(self.ref(1, "unit-2"), "Proxy-4")            # nothing held was taken
        self.assert_exclusive()
        # it runs now: the next re-pick takes it
        for n in self.host.nodes:
            if n["sid"] == "Proxy-5":
                n["running"] = True
        self.run_of(1).nodes = self.host.node_list()
        self.assertTrue(self.u.repick(b, "unit-2"))
        self.assertEqual(self.ref(1, "unit-2"), "Proxy-5")


class OneChainTest(Base):
    def test_two_units_in_killswitch_never_take_one_bridge(self):
        """chain-14 14:08 17.11.2026: unit-3 and unit-1 both in killswitch, both took Proxy-215; unit-1 then got
        bridge_gone. Now the bridge stays with the unit that holds it."""
        self.make()
        self.add_subs(2)
        self.w.step()
        cid = self.cid()
        self.rt.alive.pop(1262)
        self.rt.alive.pop(1310)
        for _ in range(2):
            self.u.tick(cid)
        run = self.u.runs[cid]
        self.assertTrue(run.health["unit-1"].kill and run.health["unit-2"].kill)
        self.rt.alive[1310] = 60                                      # unit-2's bridge is back
        self.assertFalse(self.u.repick(cid, "unit-1"))               # never unit-2's one
        self.assertEqual(next(u["ref"] for u in cf.units(self.chain()) if u["id"] == "unit-1"), "Proxy-1")
        self.assertTrue(self.u.repick(cid, "unit-2"))                # its holder gets it back
        self.assertFalse(run.health["unit-2"].kill)
        self.w.step()                                                 # no bridge_gone of the holder afterwards
        self.assertFalse(run.health["unit-2"].kill)
        self.assertFalse(any("bridge_gone" in x and "unit-2" in x for x in self.logs), self.logs)
        self.assert_exclusive()

    def test_stored_twin_refs_in_one_chain_one_unit_repicks(self):
        self.make(nodes=MORE)
        self.rt.alive[1264] = 80
        self.add_subs(2)
        c = self.data["chains"][0]
        cf.set_ref(c, "unit-3", "Proxy-2")                            # the stored data: unit-2 and unit-3 on Proxy-2
        self.data = chains_model.normalize(self.data)
        self.w.step()
        run = self.u.runs[self.cid()]
        self.assertFalse(run.health["unit-2"].kill)                   # the first one keeps it
        self.assertTrue(run.health["unit-3"].kill)
        self.assertTrue(any("reason=bridge_taken" in x and "unit-3" in x for x in self.logs), self.logs)
        self.assertTrue(self.u.repick(self.cid(), "unit-3"))
        self.assertEqual(next(u["ref"] for u in cf.units(self.chain()) if u["id"] == "unit-3"), "Proxy-3")
        self.assert_exclusive()


class ConflictTest(Base):
    def conflict_data(self):
        d = two_chains()
        cf.set_ref(d["chains"][1], "unit-2", "Proxy-2")               # B/unit-2 stored on A/unit-2's bridge
        return chains_model.normalize(d)

    def test_the_holder_keeps_it_the_other_repicks(self):
        self.make2(self.conflict_data())
        self.w.step()                                                 # A is kept first: it holds Proxy-2
        a, b = self.cids()
        self.assertEqual(self.holders()["Proxy-2"], (a, "unit-2"))
        self.assertFalse(self.run_of(0).health["unit-2"].kill)
        self.assertTrue(self.run_of(1).health["unit-2"].kill)
        self.assertTrue(self.u.repick(b, "unit-2"))
        self.assertEqual(self.ref(1, "unit-2"), "Proxy-4")
        for _ in range(3):                                            # no killswitch loop of the holder
            self.w.step()
            self.u.tick(a)
            self.u.tick(b)
        self.assertFalse(self.run_of(0).health["unit-2"].kill)
        self.assertFalse(any(x.startswith(f"{a}:") and ("bridge_gone" in x or "bridge_taken" in x)
                             for x in self.logs), self.logs)
        self.assert_exclusive()

    def test_holder_at_run_time_is_not_killed_by_the_stored_ref_of_another(self):
        """B is kept first and holds Proxy-2; A (earlier in the data - by the stored rule it outranks B) is the
        loser at run time: B is not killed by A's stored ref (keep_taken), A re-picks."""
        self.make2(self.conflict_data())
        a, b = self.cids()
        chain_b = next(c for c in self.data["chains"] if c["id"] == b)
        self.u.keep(self.data, chain_b, self.host.node_list(), None)
        self.assertEqual(self.holders()["Proxy-2"], (b, "unit-2"))
        self.w.step()
        self.assertFalse(self.run_of(1).health["unit-2"].kill)        # the holder runs on
        self.assertTrue(self.run_of(0).health["unit-2"].kill)         # A/unit-2 re-picks
        self.assertTrue(self.u.repick(a, "unit-2"))
        self.assertEqual(self.ref(0, "unit-2"), "Proxy-4")
        self.w.step()
        self.assertFalse(self.run_of(1).health["unit-2"].kill)
        self.assert_exclusive()

    def test_the_main_node_outranks_the_holder(self):
        """chain-22 (System TUN) and chain-26/unit-2 on :1017 at once: the main node keeps it, the other re-picks
        (its next tick) - not the main node."""
        self.make2(self.conflict_data())
        a, b = self.cids()
        chain_b = next(c for c in self.data["chains"] if c["id"] == b)
        self.u.keep(self.data, chain_b, self.host.node_list(), None)     # B holds Proxy-2 first
        real = chains_units.claim_rank

        def rank(chain, hop, active):                                 # chain A plays the main node (System TUN)
            r = real(chain, hop, active)
            return (0,) + tuple(r[1:]) if str((chain or {}).get("id")) == a else r
        with mock.patch.object(chains_units, "claim_rank", rank):
            self.w.step()
            self.u.tick(b)
        self.assertEqual(self.holders()["Proxy-2"], (a, "unit-2"))
        self.assertFalse(self.run_of(0).health["unit-2"].kill)
        self.assertTrue(self.run_of(1).health["unit-2"].kill)
        self.assertTrue(any(x.startswith(f"{b}: unit-2 killswitch; reason=bridge_taken") for x in self.logs),
                        self.logs)
        self.assertTrue(self.u.repick(b, "unit-2"))
        self.assertEqual(self.ref(1, "unit-2"), "Proxy-4")
        self.assert_exclusive()


class PlainChainTest(Base):
    def plain_data(self, ref):
        d = tf.plain_chains()
        cf.add_sub(d["chains"][0], MORE, None, d)                     # A: Proxy-1, Proxy-2
        p = chains_model.new_chain(d, hops=[{"kind": "proxy", "ref": ref, "auto": True, "pool": list(tf.POOL)},
                                            chains_model.hop("proxy", "Proxy-77")], nodes=MORE, auto=True)
        p["port"] = 1905
        return chains_model.normalize(d)

    def test_plain_auto_hop1_never_picks_a_unit_bridge(self):
        """A plain chain (no subs) on the same pool: its dead auto hop 1 re-picks a FREE bridge - not the faster
        Proxy-1 / Proxy-2 the units of chain A ride."""
        self.make2(self.plain_data("Proxy-3"))
        self.rt.alive.pop(1263)                                       # its bridge is dead
        self.w.step()
        a, pid = self.cids()
        hop1 = self.data["chains"][1]["hops"][0]["ref"]
        self.assertEqual(hop1, "Proxy-4")
        self.assertEqual(self.holders()["Proxy-4"], (pid, ""))
        self.assertEqual(self.holders()["Proxy-1"], (a, "unit-1"))
        self.assertEqual(self.holders()["Proxy-2"], (a, "unit-2"))

    def test_plain_chain_on_a_spare_unit_bridge_keeps_it_the_spare_repicks(self):
        """A stored conflict between the hop 1 of a plain chain (its only path - "active") and a spare unit: the
        plain chain keeps it, the spare goes to killswitch at its next tick and re-picks a free one."""
        self.make2(self.plain_data("Proxy-2"))
        self.w.step()
        a, pid = self.cids()
        self.assertEqual(self.holders()["Proxy-2"], (pid, ""))
        self.u.tick(a)
        self.assertTrue(self.u.runs[a].health["unit-2"].kill)
        self.assertTrue(self.u.repick(a, "unit-2"))
        self.assertNotIn(self.ref(0, "unit-2"), ("Proxy-1", "Proxy-2"))
        self.assertEqual(self.data["chains"][1]["hops"][0]["ref"], "Proxy-2")

    def test_manual_hop1_is_held_and_never_picked_by_others(self):
        d = two_chains()
        m = chains_model.new_chain(d, hops=[chains_model.hop("proxy", "Proxy-5"), chains_model.hop("proxy", "Proxy-77")],
                                   nodes=MORE + [P5], auto=True)
        m["port"] = 1906
        nodes = MORE + [P5]
        self.make2(chains_model.normalize(d), nodes=nodes)
        self.w.step()
        mid = self.cids()[2]
        self.assertEqual(self.holders().get("Proxy-5"), (mid, ""))
        b = self.cids()[1]
        self.kill(1, "unit-2", 1264)
        self.assertFalse(self.u.repick(b, "unit-2"))                  # Proxy-5 is alive - but the manual hop's
        self.assertEqual(self.ref(1, "unit-2"), "Proxy-4")
        self.assert_exclusive()


if __name__ == "__main__":
    unittest.main()
