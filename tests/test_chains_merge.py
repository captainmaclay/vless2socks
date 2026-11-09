"""Fix 09.11.2026: the Watcher stored its step snapshot (loaded minutes before) over the whole "chains" key and
reverted what the user changed meanwhile - a hop replaced and pinned (🔒) came back as the old proxy, the lock gone.
Now every store is a three-way merge (chains_model.merge3 / save_merged), and the auto-pick never changes a hop that
was pinned or changed since the step loaded it."""

import json
import unittest

from tests import test_chains_mod as tcm  # noqa: F401 (sets the mod path)
from tests.test_chains_mod import NODES, URLS, demo_chains

import chains_model  # noqa: E402


class Merge3Test(unittest.TestCase):
    def test_only_my_changes_go_over_theirs(self):
        base = demo_chains()
        mine = json.loads(json.dumps(base))
        theirs = json.loads(json.dumps(base))
        c1, c2 = [c["id"] for c in base["chains"]]
        chains_model.find(mine, c1)["name"] = "авто-имя сторожа"                 # the Watcher: c1 renamed
        h = chains_model.find(theirs, c2)["hops"][0]                             # the user: c2 hop 1 + lock
        h.update(ref="Proxy-1", lock=True)
        out = chains_model.merge3(base, mine, theirs)
        self.assertEqual(chains_model.find(out, c1)["name"], "авто-имя сторожа")
        self.assertEqual(chains_model.find(out, c2)["hops"][0], {"kind": "proxy", "ref": "Proxy-1", "lock": True})

    def test_conflict_prefer_and_add_delete(self):
        base = demo_chains()
        c1, c2 = [c["id"] for c in base["chains"]]
        mine = json.loads(json.dumps(base))
        theirs = json.loads(json.dumps(base))
        chains_model.find(mine, c2)["hops"][1]["ref"] = "Proxy-240"
        chains_model.find(theirs, c2)["hops"][1]["ref"] = "Proxy-1"
        self.assertEqual(chains_model.find(chains_model.merge3(base, mine, theirs), c2)["hops"][1]["ref"], "Proxy-1")
        self.assertEqual(chains_model.find(chains_model.merge3(base, mine, theirs, "mine"), c2)["hops"][1]["ref"],
                         "Proxy-240")
        # mine deletes c1, theirs adds a chain: both kept
        mine2 = json.loads(json.dumps(base))
        mine2["chains"] = [c for c in mine2["chains"] if c["id"] != c1]
        theirs2 = json.loads(json.dumps(base))
        chains_model.new_chain(theirs2, [chains_model.hop("proxy", "Proxy-1")], nodes=NODES)
        out = chains_model.merge3(base, mine2, theirs2)
        self.assertEqual([c["id"] for c in out["chains"]], [c2, "chain-3"])
        self.assertEqual(out["counter"], 3)
        # nothing changed by me: theirs as it is
        self.assertEqual(chains_model.merge3(base, base, theirs2), theirs2)

    def test_hops_of_another_length_conflict(self):
        base = demo_chains()
        c2 = base["chains"][1]["id"]
        mine = json.loads(json.dumps(base))
        theirs = json.loads(json.dumps(base))
        chains_model.find(mine, c2)["hops"][0]["ref"] = "Proxy-1"
        chains_model.find(theirs, c2)["hops"].append(chains_model.hop("proxy", "Proxy-240"))
        out = chains_model.merge3(base, mine, theirs)                            # the user added a hop: theirs
        self.assertEqual(len(chains_model.find(out, c2)["hops"]), 3)


class WatcherKeepsUserEditsTest(unittest.TestCase):
    make, save, ids = tcm.WatcherTest.make, tcm.WatcherTest.save, tcm.WatcherTest.ids

    def user_edits_during_the_step(self, edit):
        """`edit(self.data)` runs right after the step loaded "chains" (the first host call of the step)."""
        orig = self.host.node_list
        done = []

        def node_list():
            if not done:
                done.append(1)
                data = json.loads(json.dumps(self.data))
                edit(data)
                self.data = chains_model.normalize(data)
            return orig()
        self.host.node_list = node_list

    def test_store_during_a_step_keeps_the_hop_the_user_replaced_and_locked(self):
        chains = demo_chains()
        chains["chains"][0]["port"] = 0                     # the step gives chain 1 a port and stores
        w = self.make(chains=chains)
        c1, c2 = self.ids()

        def edit(data):
            chains_model.find(data, c2)["hops"][0].update(ref="Proxy-1", lock=True)
        self.user_edits_during_the_step(edit)
        w.step()
        self.assertTrue(self.saved)                          # the Watcher did store (the port)
        self.assertTrue(chains_model.find(self.data, c1)["port"])
        h = chains_model.find(self.data, c2)["hops"][0]
        self.assertEqual((h["ref"], h.get("lock")), ("Proxy-1", True))   # not reverted to Proxy-2

    def test_auto_pick_leaves_a_hop_pinned_meanwhile(self):
        w = self.make()
        c1 = self.ids()[0]
        chains_model.find(self.data, c1)["hops"][1] = {"kind": "proxy", "ref": "Proxy-240", "auto": True,
                                                      "pool": ["Proxy-240", "Proxy-77", "Proxy-2"]}
        self.rt.hop_alive = {0: 50}                          # bridge1 answers, the exit does not
        self.rt.cand_alive = {URLS["Proxy-77"]: 300, URLS["Proxy-2"]: 90}

        def edit(data):
            chains_model.find(data, c1)["hops"][1]["lock"] = True
        self.user_edits_during_the_step(edit)
        w.step()
        h = chains_model.find(self.data, c1)["hops"][1]
        self.assertEqual(h["ref"], "Proxy-240")              # pinned meanwhile: not repicked
        self.assertTrue(h["lock"])


class StepBaseTest(unittest.TestCase):
    """Fix 09.11.2026 (live: On-Bridge of Profile-3 switched itself off): a repick in the middle of a step dropped
    the step's merge base, the next store of the step wrote its old snapshot whole and removed the service chain
    the Overview had just made (and the chains counter)."""
    make, save, ids = tcm.WatcherTest.make, tcm.WatcherTest.save, tcm.WatcherTest.ids

    def test_store_after_a_repick_keeps_a_chain_made_meanwhile(self):
        w = self.make()
        c1 = self.ids()[0]
        step = w.load()
        w._bases = {}
        w._remember(step)
        other = w.load()                                   # what _set_hop_ref loads and stores mid-step
        w._remember(other)
        chains_model.find(other, c1)["name"] = "переподбор"
        w._save_data(other)
        made = json.loads(json.dumps(self.data))           # the Overview makes a service chain now
        chains_model.new_chain(made, [chains_model.hop("proxy", "Proxy-1")], nodes=NODES, name="новая")
        self.data = chains_model.normalize(made)
        chains_model.find(step, c1)["port"] = 1999          # a later store of the step itself
        w._save_data(step)
        names = [c["name"] for c in self.data["chains"]]
        self.assertIn("новая", names)
        self.assertEqual(self.data["counter"], 3)
        self.assertEqual(chains_model.find(self.data, c1)["port"], 1999)
        self.assertEqual(chains_model.find(self.data, c1)["name"], "переподбор")

    def test_data_without_a_base_is_never_stored_whole(self):
        w = self.make()
        stray = w.load()
        stray["chains"] = []
        before = list(self.saved)
        w._save_data(stray)
        self.assertEqual(self.saved, before)                # nothing stored
        self.assertEqual(len(self.data["chains"]), 2)
        self.assertEqual(len(stray["chains"]), 2)            # it became what is stored


if __name__ == "__main__":
    unittest.main()
