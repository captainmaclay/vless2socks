"""Decisions of the user 10.11.2026 on failover sub-chains (SYSTEM_PROFILE_SPEC.md 15.8 C10, MODS_CONTRACT.md
"Per-unit hop 1, failover sets, standard failover (10.11.2026)"): every unit has its own hop 1 (unit_hop /
unit_chain / set_unit_hop, old records without "hop", normalize / merge3, swap moves it), the "Bridge
отказоустойчивости" sets (failover_sets, default "all:amneziawg"), never a Russian / Belarusian bridge, the
standard failover (3 units), the SystemProfile chains; the runner (keep / repick) takes the pool of the unit."""

import copy
import json
import unittest

import tests.test_chains_failover as tf
import chains_failover as cf

setUpModule, tearDownModule = tf.setUpModule, tf.tearDownModule     # the 2-failure scenarios (see tf)
import chains_model as cm
from vless2socks import chain_front

node = tf.node


def awg(sid, port, country, flag, running=True):
    return node(sid, port, country, proto="amneziawg", running=running, country=country, flag=flag)


AWG = [awg("A-1", 1401, "Finland", "🇫🇮"), awg("A-RU", 1402, "Russia", "🇷🇺"), awg("A-2", 1403, "Germany", "🇩🇪"),
       awg("A-BY", 1404, "Belarus", "🇧🇾"), awg("A-3", 1405, "Sweden", "🇸🇪")]
NODES = tf.NODES + AWG


def plain(nodes=NODES):
    d = cm.empty()
    c = cm.new_chain(d, hops=[{"kind": "proxy", "ref": "Proxy-1", "auto": True, "pool": list(tf.POOL)},
                              cm.hop("proxy", "Proxy-77")], nodes=nodes, auto=True)
    c["port"] = 1904
    return cm.normalize(d)


class UnitHopModelTest(unittest.TestCase):
    def setUp(self):
        self.d = plain()
        self.c = self.d["chains"][0]

    def test_failover_sets_default_and_set(self):
        self.assertEqual(cm.failover_sets(self.d), ["all:amneziawg"])
        self.assertEqual(cm.FAILOVER_DEFAULT_SETS, ["all:amneziawg"])
        st = cm.new_set(self.d, "Мосты", "vless", ["Proxy-2"])["id"]
        self.assertEqual(cm.set_failover_sets(self.d, [st, "all:amneziawg"]), [st, "all:amneziawg"])
        self.assertEqual(cm.failover_sets(cm.normalize(self.d)), [st, "all:amneziawg"])
        before = copy.deepcopy(self.d)
        for bad in ([], ["set-99"], ["all:nope"]):
            with self.assertRaises(ValueError):
                cm.set_failover_sets(self.d, bad)
        self.assertEqual(self.d, before)                                   # nothing changed
        cm.remove_set(self.d, st)                                          # a deleted set leaves them
        self.assertEqual(cm.failover_sets(self.d), ["all:amneziawg"])
        raw = json.loads(json.dumps(self.d))
        raw["failover"] = {"sets": ["set-42"]}                             # unknown only: the default
        self.assertNotIn("failover", cm.normalize(raw))
        self.assertEqual(cm.failover_sets(cm.normalize(raw)), ["all:amneziawg"])

    def test_unit_bridge_unfit(self):
        self.assertIn("России", cm.unit_bridge_unfit(AWG[1]))
        self.assertTrue(cm.unit_bridge_unfit(AWG[3]))
        self.assertTrue(cm.unit_bridge_unfit({"sid": "x", "country": "Российская", "flag": "🇷🇺"}))
        self.assertEqual(cm.unit_bridge_unfit(AWG[0]), "")
        self.assertEqual(cm.unit_bridge_unfit({"sid": "x"}), "")           # not checked yet: not refused here

    def test_add_sub_takes_the_failover_sets_never_ru_by(self):
        sub = cf.add_sub(self.c, NODES, None, self.d)
        h = sub["hop"]
        self.assertTrue(h["auto"])
        self.assertEqual(cm.hop_sets(h), ["all:amneziawg"])
        self.assertEqual(h.get("type"), "amneziawg")
        self.assertEqual(sub["ref"], "A-1")
        self.assertEqual(h["ref"], "A-1")
        self.assertEqual(h["pool"][0], "A-1")
        refs = [cf.add_sub(self.c, NODES, None, self.d)["ref"] for _ in range(2)]
        self.assertEqual(refs, ["A-2", "A-3"])                             # never A-RU / A-BY, every unit its own
        sids = {x["sid"] for x in cf.bridge_pool(self.c, NODES, None, self.d, uid=self.c["subs"][0]["id"])}
        self.assertFalse(sids & {"A-RU", "A-BY"})
        self.assertIn("A-1", sids)

    def test_only_ru_by_left_no_sub_nothing_changed(self):
        nodes = tf.NODES + [AWG[1], AWG[3]]
        before = copy.deepcopy(self.c)
        with self.assertRaises(ValueError) as e:
            cf.add_sub(self.c, nodes, None, self.d)
        self.assertIn("нет свободного моста", str(e.exception))
        self.assertEqual(self.c, before)

    def test_bridges_are_exclusive_across_chains(self):
        cf.add_sub(self.c, NODES, None, self.d)                            # chain 1 holds A-1
        c2 = cm.new_chain(self.d, hops=[{"kind": "proxy", "ref": "Proxy-2", "auto": True, "pool": ["Proxy-2"]},
                                        cm.hop("proxy", "Proxy-240")], nodes=NODES, auto=True)
        self.assertEqual(cf.add_sub(c2, NODES, None, self.d)["ref"], "A-2")
        self.assertIn("A-1", cm.bridge_holders(self.d, c2))
        why = {x["sid"]: x["why"] for x in cm.pool_candidates(cf.unit_chain(c2, c2["subs"][0]["id"]), 0,
                                                                nodes=NODES, data=self.d)}
        self.assertTrue(why["A-1"].startswith(cm.BRIDGE_TAKEN))

    def test_unit_hop_unit_chain_set_unit_hop(self):
        sub = cf.add_sub(self.c, NODES, None, self.d)
        uid = sub["id"]
        self.assertIs(cf.unit_hop(self.c, None), self.c["hops"][0])
        self.assertIs(cf.unit_hop(self.c, "unit-1"), self.c["hops"][0])
        self.assertIs(cf.unit_hop(self.c, uid), sub["hop"])                # the live dict
        with self.assertRaises(KeyError):
            cf.unit_hop(self.c, "unit-9")
        uc = cf.unit_chain(self.c, uid)
        self.assertNotIn("subs", uc)
        self.assertNotIn("unit", uc)
        self.assertEqual(uc["hops"][0]["ref"], "A-1")
        self.assertEqual(uc["hops"][1], self.c["hops"][1])
        uc["hops"][0]["ref"] = "zzz"                                       # a deep copy
        self.assertEqual(sub["hop"]["ref"], "A-1")
        cf.set_unit_hop(self.c, uid, {"kind": "proxy", "ref": "A-3", "lock": True, "junk": 1})
        self.assertEqual((sub["ref"], sub["hop"]["ref"], sub["hop"].get("lock")), ("A-3", "A-3", True))
        self.assertNotIn("junk", sub["hop"])
        cm.ensure_hop_id(self.d, self.c, 0)
        hid = self.c["hops"][0]["id"]
        cf.set_unit_hop(self.c, "unit-1", {"kind": "proxy", "ref": "Proxy-3"})
        self.assertEqual((self.c["hops"][0]["ref"], self.c["hops"][0]["id"]), ("Proxy-3", hid))   # id stays
        for bad in ({"kind": "group", "ref": "discord1.vless"}, {"kind": "proxy", "ref": ""}, "x"):
            with self.assertRaises(ValueError):
                cf.set_unit_hop(self.c, uid, bad)
        with self.assertRaises(ValueError):
            cf.set_unit_hop(self.c, "unit-9", {"kind": "proxy", "ref": "A-1"})
        self.assertTrue(cf.set_ref(self.c, uid, "A-2"))
        self.assertEqual((sub["ref"], sub["hop"]["ref"]), ("A-2", "A-2"))

    def test_old_record_without_hop(self):
        raw = json.loads(json.dumps(self.d))
        raw["chains"][0]["unit"] = {"id": "unit-1"}
        raw["chains"][0]["subs"] = [{"id": "unit-2", "ref": "Proxy-2"}]
        c = raw["chains"][0]
        h = cf.unit_hop(c, "unit-2")                                       # built from hop 1 of the main unit
        self.assertEqual(h["ref"], "Proxy-2")
        self.assertEqual(h["pool"], self.c["hops"][0]["pool"])
        n = cm.normalize(raw)["chains"][0]
        self.assertEqual(n["subs"][0]["hop"]["ref"], "Proxy-2")
        self.assertTrue(n["subs"][0]["hop"]["auto"])
        self.assertEqual(n["subs"][0]["ref"], "Proxy-2")

    def test_normalize_cleans_the_hop_and_merge3_keeps_it(self):
        cf.add_sub(self.c, NODES, None, self.d)
        raw = json.loads(json.dumps(self.d))
        s = raw["chains"][0]["subs"][0]
        s["hop"].update(junk=1, id="hop-5", sets=["all:amneziawg", "set-77"], set="all:amneziawg")
        s["ref"] = "A-2"                                                    # "ref" wins over hop["ref"]
        n = cm.normalize(raw)
        h = n["chains"][0]["subs"][0]["hop"]
        self.assertNotIn("junk", h)
        self.assertNotIn("id", h)
        self.assertEqual(cm.hop_sets(h), ["all:amneziawg"])                # unknown user set dropped
        self.assertEqual(h["ref"], "A-2")
        # merge3: the runner changed the main hop, the window the sub's favorites - both stay
        st = cm.new_set(n, "Мои", "amneziawg", ["A-1", "A-3"])["id"]
        base = cm.normalize(n)
        theirs = copy.deepcopy(base)
        theirs["chains"][0]["subs"][0]["hop"]["sets"] = [st]
        theirs["chains"][0]["subs"][0]["hop"]["set"] = st
        mine = copy.deepcopy(base)
        mine["chains"][0]["hops"][0]["ref"] = "Proxy-3"
        got = cm.normalize(cm.merge3(base, mine, theirs))
        self.assertEqual(got["chains"][0]["hops"][0]["ref"], "Proxy-3")
        self.assertEqual(cm.hop_sets(got["chains"][0]["subs"][0]["hop"]), [st])

    def test_swap_moves_the_hop(self):
        cm.ensure_hop_id(self.d, self.c, 0)
        main = copy.deepcopy(self.c["hops"][0])
        sub = cf.add_sub(self.c, NODES, None, self.d)
        sub_hop = copy.deepcopy(sub["hop"])
        self.assertTrue(cf.swap(self.c, sub["id"]))
        first = self.c["hops"][0]
        self.assertEqual(first["ref"], "A-1")
        self.assertEqual(cm.hop_sets(first), ["all:amneziawg"])            # the settings went with the unit
        self.assertEqual(first["id"], main["id"])                          # the hop service id stays in place
        old = self.c["subs"][0]
        self.assertEqual(old["id"], "unit-1")
        self.assertEqual(old["ref"], "Proxy-1")
        self.assertEqual(old["hop"]["pool"], main["pool"])
        self.assertNotIn("id", old["hop"])
        self.assertEqual({k: v for k, v in first.items() if k != "id"}, sub_hop)

    def test_promote_swaps_main_and_sub(self):
        """"★ сделать основной" (17.11.2026): the sub's hop 1 becomes hop 1 of the chain, the old main hop 1 becomes
        that sub at its place; hops 2..N and the standard flag unchanged; refusals change nothing."""
        cm.ensure_hop_id(self.d, self.c, 0)
        main = copy.deepcopy(self.c["hops"][0])
        cf.add_sub(self.c, NODES, None, self.d)
        sub = cf.add_sub(self.c, NODES, None, self.d)
        self.c["failover"] = cf.STANDARD
        sub_hop, rest = copy.deepcopy(sub["hop"]), copy.deepcopy(self.c["hops"][1:])
        cf.promote(self.c, sub["id"])
        self.assertEqual(cf.main_id(self.c), sub["id"])
        self.assertEqual({k: v for k, v in self.c["hops"][0].items() if k != "id"}, sub_hop)
        self.assertEqual(self.c["hops"][0]["id"], main["id"])
        self.assertEqual(self.c["hops"][1:], rest)
        self.assertEqual([s["id"] for s in self.c["subs"]], ["unit-2", "unit-1"])     # the old main at its place
        self.assertEqual(self.c["subs"][1]["hop"], {k: v for k, v in main.items() if k != "id"})
        self.assertTrue(cf.is_standard(self.c))
        before = copy.deepcopy(self.c)
        for bad in (sub["id"], "unit-9"):                                  # the main one / no such sub
            with self.assertRaises(ValueError):
                cf.promote(self.c, bad)
        self.assertEqual(self.c, before)
        cf.promote(self.c, "unit-1")                                       # and back
        self.assertEqual(self.c["hops"][0]["ref"], main["ref"])
        with self.assertRaises(ValueError):
            cf.promote(plain()["chains"][0], "unit-2")                     # no subs

    def test_sync_sets_refreshes_the_sub_hop(self):
        sub = cf.add_sub(self.c, NODES, None, self.d)
        sub["hop"]["pool"] = ["A-1"]
        self.assertTrue(cm.sync_sets(self.d, NODES))
        self.assertEqual(sub["hop"]["pool"], ["A-1", "A-RU", "A-2", "A-BY", "A-3"])   # bridge_pool filters RU / BY
        st = cm.new_set(self.d, "x", "amneziawg", ["A-3"])["id"]
        cf.set_unit_hop(self.c, sub["id"], dict(sub["hop"], sets=[st], set=st))
        cm.remove_set(self.d, st)                                          # the sub hop loses it too
        self.assertEqual(cm.hop_sets(sub["hop"]), [])

    def test_service_chain_sub_hop(self):
        d = cm.empty()
        cm.make_onbridge_chain(d, "Proxy-77", NODES)
        d = cm.normalize(d)
        c = d["chains"][0]
        sub = cf.add_sub(c, NODES, None, d)
        h = sub["hop"]
        self.assertEqual((h["pool_source"], h["bridge_src"]), (cm.POOL_BRIDGE, cm.BRIDGE_SRC_SETS))
        self.assertEqual(cm.hop_sets(h), ["all:amneziawg"])
        self.assertEqual(sub["ref"], "A-1")
        n = cm.normalize(d)["chains"][0]["subs"][0]["hop"]
        self.assertEqual((n["pool_source"], n["bridge_src"], n["ref"]), (cm.POOL_BRIDGE, cm.BRIDGE_SRC_SETS, "A-1"))


class StandardTest(unittest.TestCase):
    def setUp(self):
        self.d = plain()
        self.c = self.d["chains"][0]

    def test_apply_gives_three_units_with_different_bridges(self):
        self.assertFalse(cf.is_standard(self.c))
        self.assertEqual(cf.standard_problem(self.c, NODES), "")
        added = cf.apply_standard(self.d, self.c, NODES)
        self.assertEqual(len(added), 2)
        self.assertTrue(cf.is_standard(self.c))
        self.assertEqual(self.c["failover"], cf.STANDARD)
        refs = [u["ref"] for u in cf.units(self.c)]
        self.assertEqual(len(refs), cf.STANDARD_UNITS)
        self.assertEqual(len(set(refs)), 3)
        self.assertEqual(cf.apply_standard(self.d, self.c, NODES), [])     # already 3: nothing added
        n = cm.normalize(self.d)["chains"][0]
        self.assertEqual(n["failover"], cf.STANDARD)                        # stored

    def test_more_subs_stay(self):
        for _ in range(3):
            cf.add_sub(self.c, NODES, None, self.d)
        self.assertEqual(cf.apply_standard(self.d, self.c, NODES), [])
        self.assertEqual(len(self.c["subs"]), 3)

    def test_not_enough_bridges_nothing_changed(self):
        nodes = tf.NODES + [AWG[0], AWG[1]]                                # one free bridge (A-RU never)
        before = copy.deepcopy(self.c)
        with self.assertRaises(ValueError):
            cf.apply_standard(self.d, self.c, nodes)
        self.assertEqual(self.c, before)
        self.c["hops"][0]["lock"] = True
        self.assertIn("🔒", cf.standard_problem(self.c, NODES))
        with self.assertRaises(ValueError):
            cf.apply_standard(self.d, self.c, NODES)

    def test_clear_and_remove(self):
        cf.apply_standard(self.d, self.c, NODES)
        cf.clear_standard(self.c)
        for k in ("failover", "subs", "unit"):
            self.assertNotIn(k, self.c)
        cf.apply_standard(self.d, self.c, NODES)
        self.assertTrue(cf.remove_sub(self.c, self.c["subs"][0]["id"]))
        self.assertFalse(cf.is_standard(self.c))                            # removing a sub drops the flag
        self.assertEqual(len(self.c["subs"]), 1)                            # nothing added back
        raw = json.loads(json.dumps(self.d))
        raw["chains"][0]["failover"] = "standard"                          # by hand with 2 units: dropped
        self.assertNotIn("failover", cm.normalize(raw)["chains"][0])


class SystemProfileChainsTest(unittest.TestCase):
    def test_system_profile_chains(self):
        nodes = [dict(n) for n in NODES]
        next(n for n in nodes if n["sid"] == "Proxy-240")["system_proxy"] = True
        d = plain(nodes)
        c2 = cm.new_chain(d, hops=[cm.hop("proxy", "Proxy-2"), cm.hop("proxy", "Proxy-240")], nodes=nodes)
        cm.make_onbridge_chain(d, "Proxy-240", nodes)
        ids = cm.system_profile_chains(d, nodes)
        self.assertNotIn(d["chains"][0]["id"], ids)
        self.assertIn(c2["id"], ids)
        self.assertIn(cm.onbridge_chain(d, "Proxy-240")["id"], ids)
        self.assertTrue(cm.is_system_profile_chain(c2, nodes))
        self.assertFalse(cm.is_system_profile_chain(d["chains"][0], nodes))
        self.assertFalse(cm.is_system_profile_chain(None, nodes))


class RunnerUnitPoolTest(tf.RunnerBase):
    def setUp(self):
        self.make(chains=plain(), nodes=NODES)
        for sid, port in (("A-1", 1401), ("A-2", 1403), ("A-3", 1405), ("A-RU", 1402)):
            self.rt.alive[port] = 40
        cf.add_sub(self.chain(), NODES, None, self.data)
        self.data = cm.normalize(self.data)

    def test_keep_uses_the_pool_of_the_unit(self):
        self.w.step()
        self.assertEqual(self.unit_cfg("unit-1")["via"], 1262)             # main: its own hop 1 (Proxy-1)
        cfg = self.unit_cfg("unit-2")
        self.assertEqual(cfg["via"], 1401)                                 # the sub: A-1 from the failover sets
        self.assertFalse(chain_front.killed(cfg))
        self.assertEqual(cfg["ref"], "A-1")

    def test_a_sub_on_a_ru_bridge_is_closed_and_repicked_from_its_pool(self):
        cf.set_ref(self.data["chains"][0], "unit-2", "A-RU")               # e.g. stored before the rule
        self.w.step()
        run = self.u.runs[self.cid()]
        self.assertTrue(run.health["unit-2"].kill)                         # never a Russian bridge
        self.assertTrue(self.u.repick(self.cid(), "unit-2"))
        sub = self.chain()["subs"][0]
        self.assertIn(sub["ref"], ("A-1", "A-2", "A-3"))                   # from its OWN pool, not Proxy-*
        self.assertEqual(sub["hop"]["ref"], sub["ref"])                    # stored in its hop
        self.assertEqual(self.unit_cfg("unit-2")["via"], {"A-1": 1401, "A-2": 1403, "A-3": 1405}[sub["ref"]])
        self.assertFalse(chain_front.killed(self.unit_cfg("unit-2")))

    def test_promote_moves_the_front_to_the_new_main_unit(self):
        self.w.step()
        self.u.tick(self.cid())
        run = self.u.runs[self.cid()]
        self.assertEqual(run.active, "unit-1")
        cf.promote(self.data["chains"][0], "unit-2")                       # POST .../units/unit-2/promote
        self.data = cm.normalize(self.data)
        self.w.step()
        self.assertEqual(run.order[0], "unit-2")
        self.assertEqual(run.active, "unit-2")                             # the front followed the new main one
        self.assertTrue(any("made the main one by the user" in x for x in self.logs))
        self.assertEqual(self.chain()["unit"]["id"], "unit-2")             # not swapped back

    def test_repick_of_the_main_unit_uses_the_main_pool(self):
        self.w.step()
        del self.rt.alive[1262]
        self.u.tick(self.cid())
        self.u.tick(self.cid())                                            # unit-1 down: unit-2 active, swapped
        c = self.chain()
        self.assertEqual(c["unit"]["id"], "unit-2")
        self.assertEqual(cm.hop_sets(c["hops"][0]), ["all:amneziawg"])     # its hop 1 went with it
        old = next(s for s in c["subs"] if s["id"] == "unit-1")
        self.assertEqual(old["hop"]["pool"][0], "Proxy-1")
        self.assertTrue(self.u.repick(self.cid(), "unit-1"))
        ref = next(s for s in self.chain()["subs"] if s["id"] == "unit-1")["ref"]
        self.assertIn(ref, ("Proxy-2", "Proxy-3"))                         # the pool of ITS hop 1 (old main)


if __name__ == "__main__":
    unittest.main()
