"""The main node (service "system_tun") on the user's own favorites sets, all of them dead: hop 1 rides a member of
the service direct set "Главный узел - прямые" meanwhile (decision of the user 17.11.2026) - in memory only, the
user's sets are tried again every FALLBACK_RECHECK_S; ensure_direct_set takes back a set of that name that lost its
service mark. Fakes of tests.test_chains_mod: no xray, no network, temp data (tests/__init__)."""

import copy
import json
import unittest
from pathlib import Path

from tests import test_chains_mod as tm

chains_model = tm.chains_model
chains_watcher = tm.chains_watcher

NODES = [tm.node("U1", 1501, "u1"), tm.node("U2", 1502, "u2"),
         tm.node("D1", 1511, "d1"), tm.node("D2", 1512, "d2"), tm.node("D3", 1513, "d3", running=False)]


def main_node_data():
    """The main node on the user's set {U1, U2}; the direct set {D1, D2, D3}."""
    d = chains_model.empty()
    direct, _ = chains_model.ensure_direct_set(d)
    direct["proxies"] = ["D1", "D2", "D3"]
    top = chains_model.new_set(d, "vless-top", "vless", ["U1", "U2"])
    chain = chains_model.new_chain(d, hops=[{"kind": "proxy", "ref": "U1", "auto": True, "pool": ["U1", "U2"],
                                             "sets": [top["id"]], "set": top["id"], "type": "vless"}],
                                   name="Главный узел", auto=True)
    chain.update(named=True, service=chains_model.SERVICE_SYSTEM_TUN, port=1888)
    return chains_model.normalize(d)


class FallbackTest(unittest.TestCase):
    def setUp(self):
        self.data = main_node_data()
        self.host = tm.FakeHost(NODES)
        self.rt = tm.FakeRuntime()
        self.rt.alive = {1511: 80, 1512: 40, 1888: 100}       # the user's U1 / U2 dead, D1 / D2 alive
        self.clock = tm.Clock()
        self.logs = []
        self.w = chains_watcher.Watcher(
            self.host, load=lambda: json.loads(json.dumps(self.data)), load_apps=lambda: None, rt=self.rt,
            runtime_dir=lambda: Path("rt"), save=self.save, save_state=lambda s: None, load_state=lambda: {},
            notify=lambda src: None, clock=self.clock, now_text=lambda: "t", port_free=lambda p: True,
            sleep=lambda s: None, log=self.logs.append, parallel=False)
        self.cid = chains_model.system_tun_chain(self.data)["id"]

    def save(self, data):
        self.data = chains_model.normalize(data)
        return self.data

    def keep_up(self):
        mine = copy.deepcopy(self.data)
        self.w._remember(mine)
        self.w._keep_up(mine, chains_model.find(mine, self.cid), NODES, None)
        return self.w.snapshot()["chains"].get(self.cid) or {}

    def via(self):
        return self.rt.started[-1][1]["via"] if self.rt.started else None

    def ref(self):
        return chains_model.system_tun_chain(self.data)["hops"][0]["ref"]

    def test_dead_own_sets_ride_the_direct_set_ref_kept(self):
        st = self.keep_up()
        self.assertEqual(self.via(), 1512)                     # the lowest ping of the direct set
        self.assertEqual(self.w._fb_sid.get(self.cid), "D2")
        self.assertEqual(self.ref(), "U1")                     # settings.json: the user's ref stays
        self.assertTrue(st.get("ok"), st)
        self.assertIn("D2", st.get("error", ""))
        self.assertEqual(st["error"], chains_watcher._text("main_fallback", sid="D2"))
        self.assertTrue(any("reason=fallback_direct" in x for x in self.logs), self.logs)
        self.assertNotIn(1513, self.host.started)              # D3 is started only when no running member answers

    def test_back_on_own_sets_after_recheck(self):
        self.keep_up()
        self.rt.alive[1501] = 50                               # U1 comes back
        self.clock.now += 30                                   # within the hold: still on the fallback
        self.keep_up()
        self.assertEqual(self.via(), 1512)
        self.assertEqual(self.w._fb_sid.get(self.cid), "D2")
        self.clock.now += chains_watcher.FALLBACK_RECHECK_S
        st = self.keep_up()
        self.assertEqual(self.via(), 1501)
        self.assertNotIn(self.cid, self.w._fb_sid)
        self.assertEqual(st.get("error"), "")
        self.assertEqual(self.ref(), "U1")

    def test_failed_fallback_marked_bad_next_taken(self):
        self.keep_up()
        self.rt.alive.pop(1888)                                # the chain stops answering through D2
        st = self.keep_up()
        self.assertFalse(st.get("ok"))
        self.assertIn("запасной набор прямых: D2", st.get("error", ""))
        self.assertIn("D2", self.w._bad(self.cid))
        self.assertIn(self.cid, self.w._force)
        self.rt.alive[1888] = 100
        self.keep_up()                                         # forced: the next member at once
        self.assertEqual(self.via(), 1511)
        self.assertEqual(self.w._fb_sid.get(self.cid), "D1")
        self.assertEqual(self.ref(), "U1")

    def test_stopped_members_started_on_demand(self):
        self.rt.alive = {1888: 100}                            # nothing running answers
        st = self.keep_up()
        self.assertFalse(st.get("ok"))
        self.assertNotIn(self.cid, self.w._fb_sid)
        self.assertIn(1513, self.host.started)                 # D3 started for the next step

    def test_default_direct_hop_has_no_fallback(self):
        h = chains_model.system_tun_chain(self.data)["hops"][0]
        d = chains_model.direct_set(self.data)
        chains_model._store_sets(h, [d["id"]])                 # hop 1 on the direct set alone: not "own sets"
        self.rt.alive = {1888: 100}
        self.keep_up()
        self.assertNotIn(self.cid, self.w._fb_sid)


class ModelTest(unittest.TestCase):
    def test_direct_sids_with_own_sets_add_direct_members(self):
        data = main_node_data()
        self.assertEqual(chains_model.system_tun_direct_sids(data, NODES), ["U1", "U2", "D1", "D2", "D3"])

    def test_ensure_direct_set_takes_back_the_named_set(self):
        d = chains_model.empty()
        old = chains_model.new_set(d, chains_model.DIRECT_SET_NAME, "vless", ["P1", "P2"])
        n = len(d["sets"])
        s, changed = chains_model.ensure_direct_set(d)
        self.assertIs(s, old)
        self.assertTrue(changed)
        self.assertEqual((s["service"], s["auto"], s["proxies"]),
                         (chains_model.SERVICE_DIRECT_SET, [], ["P1", "P2"]))
        self.assertEqual(len(d["sets"]), n)                    # no twin "... 2"
        self.assertEqual(chains_model.ensure_direct_set(d), (s, False))
        got = chains_model.direct_set(chains_model.normalize(d))
        self.assertEqual((got["id"], got["auto"]), (old["id"], []))

    def test_ensure_direct_set_ignores_other_types(self):
        d = chains_model.empty()
        wg = chains_model.new_set(d, chains_model.DIRECT_SET_NAME, "wireguard")
        s, made = chains_model.ensure_direct_set(d)
        self.assertTrue(made)
        self.assertIsNot(s, wg)
        self.assertNotIn("service", wg)


if __name__ == "__main__":
    unittest.main()
