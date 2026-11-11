"""On-Bridge only by service chains and favorites bridges (SYSTEM_PROFILE_SPEC.md 15.8 A and B, MODS_CONTRACT.md
"Favorites bridges of service chains and On-Bridge only by chains"): the model of hop 1 (the group 🌉 Bridge or
favorites sets, exclusions, the current bridge removed, the last source refused), AmneziaWG / OpenVPN, and the
host paths (no classic flag anywhere, OpenVPN grayed with the reason and refused over IPC, the move at the GUI
start, the bridge setup window with the source and the sets). Windows are built withdrawn (never shown)."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chains_model as cm
import gui
import onbridge_dialog
import onbridge_migrate
from tests.test_onbridge_host import VLESS, _OnBridgeBase


def n(sid, port, proto="vless", running=True, **kw):
    return dict({"sid": sid, "name": sid.lower(), "port": port, "proto": proto, "running": running}, **kw)


NODES = [n("N", 1300, "wireguard"),
         n("B1", 1301, bridge=True),
         n("B2", 1302, bridge=True, running=False),
         n("F1", 1311, running=False),
         n("F2", 1312, "socks5"),
         n("OV", 1313, "openvpn"),
         n("OB", 1314, on_bridge=True),                                       # On-Bridge itself
         n("RC", 1315, chain_bridge={"chain": "chain-9", "port": 2009}),      # rides a chain
         n("RU", 1316, country="Russia", flag="🇷🇺")]


class FavoritesModelTest(unittest.TestCase):
    def setUp(self):
        self.d = cm.empty()
        self.chain = cm.make_onbridge_chain(self.d, "N", NODES)
        self.a = cm.new_set(self.d, "A", "vless", ["F1", "OB", "RC", "N", "B1"])["id"]
        self.b = cm.new_set(self.d, "B", "socks5", ["F2"])["id"]
        self.o = cm.new_set(self.d, "O", "openvpn", ["OV"])["id"]

    def first(self):
        return cm.onbridge_chain(self.d, "N")["hops"][0]

    def test_default_is_the_group_and_sets_are_allowed_on_hop_1(self):
        self.assertEqual(cm.bridge_source(self.first()), cm.BRIDGE_SRC_GROUP)
        for sid in (self.a, self.b, self.o):                                   # any proxy type may be a bridge
            self.assertEqual(cm.sets_problem(self.chain, 0, [sid], self.d, NODES), "")
        self.assertEqual(cm.sets_problem(self.chain, 0, [self.a, self.b, self.o], self.d, NODES), "")
        self.assertEqual(cm.sets_problem(self.chain, 1, [self.a], self.d, NODES), cm.SERVICE_LOCKED)

    def test_union_without_the_node_on_bridge_and_chain_riders(self):
        h = cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [self.a, self.b], NODES)
        self.assertEqual((h["bridge_src"], h["sets"], h["set"]), ("sets", [self.a, self.b], self.a))
        self.assertEqual(h["pool"], ["F1", "B1", "F2"])
        self.assertEqual(h["ref"], "B1")                     # the current bridge stays: it is in the sets
        self.assertEqual(cm.effective_pool(h, NODES, "N"), ["F1", "B1", "F2"])
        self.assertEqual(cm.onbridge_sources(self.d, self.chain, NODES), ["F1", "B1", "F2"])
        self.assertTrue(cm.hop_auto(h))
        cands = {c["sid"]: c["why"] for c in cm.pool_candidates(self.chain, 0, nodes=NODES, data=self.d)}
        self.assertEqual(cands, {"F1": "", "B1": "", "F2": ""})
        self.assertIn("On-Bridge", cm.bridge_unfit(cm._node(NODES, "OB"), "N"))
        self.assertIn("цепочке", cm.bridge_unfit(cm._node(NODES, "RC"), "N"))
        self.assertTrue(cm.hop_problem(self.chain["hops"], 0, cm.hop("proxy", "N"), NODES))
        self.assertIn("On-Bridge", cm.hop_problem(self.chain["hops"], 0, cm.hop("proxy", "OB"), NODES))
        self.assertEqual(cm.hop_problem(self.chain["hops"], 0, cm.hop("proxy", "F2"), NODES), "")

    def test_ref_moves_to_a_running_member_when_the_current_is_out(self):
        h = cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [self.b, self.o], NODES)
        self.assertEqual((h["pool"], h["ref"]), (["F2", "OV"], "F2"))
        h = cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [self.a], NODES)
        self.assertEqual(h["ref"], "B1")                     # F1 stopped: the running member first

    def test_pref_and_exclude_work_for_both_sources(self):
        cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [self.a, self.b], NODES)
        h = cm.set_onbridge_pool(self.d, "N", pref="F2", exclude=["F1"], nodes=NODES)["hops"][0]
        self.assertEqual((h["pool"], h["ref"], h["pref"]), (["F2", "B1"], "F2", "F2"))
        h = cm.exclude_onbridge_bridge(self.d, "N", "F2", True, NODES)
        self.assertEqual((h["pool"], h["ref"], h["pref"]), (["B1"], "B1", ""))   # excluded pref stops being one
        with self.assertRaises(ValueError) as e:
            cm.exclude_onbridge_bridge(self.d, "N", "B1", True, NODES)
        self.assertEqual(str(e.exception), cm.LAST_BRIDGE)
        self.assertEqual(self.first()["pool_exclude"], ["F1", "F2"])           # nothing changed
        h = cm.exclude_onbridge_bridge(self.d, "N", "F1", False, NODES)
        self.assertEqual(h["pool"], ["F1", "B1"])
        # the group source keeps pref / pool_exclude as before
        h = cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_GROUP, nodes=NODES)
        self.assertEqual((h.get("sets"), h.get("bridge_src")), (None, None))
        h = cm.set_onbridge_pool(self.d, "N", pref="B2", exclude=[], nodes=NODES)["hops"][0]
        self.assertEqual((h["pool"], h["ref"]), (["B2", "B1"], "B2"))

    def test_drop_current_bridge_takes_the_next_at_once(self):
        cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [self.a, self.b], NODES)
        self.assertEqual(cm.drop_current_bridge(self.d, "N", NODES), ("B1", "F2"))   # F2 runs, F1 does not
        self.assertEqual(self.first()["pool_exclude"], ["B1"])
        self.assertEqual(cm.drop_current_bridge(self.d, "N", NODES), ("F2", "F1"))
        with self.assertRaises(ValueError):
            cm.drop_current_bridge(self.d, "N", NODES)                         # the last bridge stays
        self.assertEqual(self.first()["ref"], "F1")

    def test_sets_added_removed_last_source_refused(self):
        cm.add_onbridge_sets(self.d, "N", [self.b], NODES)
        self.assertEqual(cm.hop_sets(self.first()), [self.b])
        cm.add_onbridge_sets(self.d, "N", [self.o, self.b], NODES)
        self.assertEqual(cm.hop_sets(self.first()), [self.b, self.o])
        cm.remove_onbridge_set(self.d, "N", self.b, NODES)
        self.assertEqual((cm.hop_sets(self.first()), self.first()["ref"]), ([self.o], "OV"))
        with self.assertRaises(ValueError) as e:
            cm.remove_onbridge_set(self.d, "N", self.o, NODES)
        self.assertEqual(str(e.exception), cm.LAST_SET)
        with self.assertRaises(ValueError):
            cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [], NODES)
        empty = cm.new_set(self.d, "E", "vless", ["OB", "N"])["id"]            # nothing fit to be a bridge
        with self.assertRaises(ValueError) as e:
            cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [empty], NODES)
        self.assertEqual(str(e.exception), cm.NO_SET_BRIDGES)
        self.assertEqual(cm.hop_sets(self.first()), [self.o])                  # unchanged
        cm.add_onbridge_sets(self.d, "N", [self.b], NODES)
        cm.exclude_onbridge_bridge(self.d, "N", "F2", True, NODES)
        with self.assertRaises(ValueError) as e:                               # left: only the excluded F2
            cm.remove_onbridge_set(self.d, "N", self.o, NODES)
        self.assertEqual(str(e.exception), cm.LAST_SOURCE)
        with self.assertRaises(KeyError):
            cm.set_onbridge_source(self.d, "nobody", cm.BRIDGE_SRC_GROUP)

    def test_group_without_bridges_is_refused(self):
        cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [self.b], NODES)
        nodes = [dict(x, bridge=False) for x in NODES]
        with self.assertRaises(ValueError) as e:
            cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_GROUP, nodes=nodes)
        self.assertEqual(str(e.exception), cm.NO_BRIDGES)
        self.assertEqual(cm.bridge_source(self.first()), cm.BRIDGE_SRC_SETS)

    def test_stored_normalized_refresh_is_stable(self):
        cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [self.a, self.b], NODES)
        d = cm.normalize(self.d)
        first = cm.onbridge_chain(d, "N")["hops"][0]
        self.assertEqual((first["bridge_src"], first["sets"], first["pool_source"]), ("sets", [self.a, self.b],
                                                                                         "bridge"))
        self.assertFalse(cm.refresh(d, NODES))                                 # nothing to rewrite every step
        cm.update_set(d, self.a, proxies=["F1", "B1", "RU"])                   # a member joins the set
        self.assertTrue(cm.refresh(d, NODES))
        self.assertEqual(cm.onbridge_chain(d, "N")["hops"][0]["pool"], ["F1", "B1", "RU", "F2"])
        self.assertFalse(cm.refresh(d, NODES))
        # a "bridge_src" on a hop that is not a service hop 1 is dropped
        raw = {"chains": [{"id": "chain-1", "name": "x", "hops": [{"kind": "proxy", "ref": "B1",
                                                                     "bridge_src": "sets"}]}]}
        self.assertNotIn("bridge_src", cm.normalize(raw)["chains"][0]["hops"][0])

    def test_removed_set_leaves_the_node_without_a_bridge(self):
        # decision of the user 10.11.2026: no fall back to the group 🌉 Bridge - the node waits without a bridge
        cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [self.b], NODES)
        self.assertEqual(cm.remove_set(self.d, self.b), 1)
        cm.refresh(self.d, NODES)
        first = self.first()
        self.assertEqual(cm.bridge_source(first), cm.BRIDGE_SRC_SETS)
        self.assertEqual((first["bridge_src"], cm.hop_sets(first), first["pool"]), ("sets", [], []))
        self.assertEqual(cm.effective_pool(first, NODES, "N"), [])
        self.assertEqual(cm.pool_candidates(self.chain, 0, nodes=NODES, data=self.d), [])
        self.assertTrue(cm.hop_auto(first))
        self.assertFalse(cm.refresh(self.d, NODES))                            # stable
        d = cm.normalize(self.d)                                               # stored that way
        self.assertEqual(cm.onbridge_chain(d, "N")["hops"][0]["bridge_src"], "sets")
        h = cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_GROUP, nodes=NODES)   # the user picks the group
        self.assertEqual(cm.effective_pool(h, NODES, "N"), ["B1", "B2"])

    def test_system_profile_node_never_gets_a_russian_bridge(self):
        nodes = [dict(x, system_proxy=True) if x["sid"] == "N" else dict(x, country="Germany", flag="🇩🇪")
                 if x["sid"] != "RU" else x for x in NODES]
        st = cm.new_set(self.d, "R", "vless", ["RU", "F1"])["id"]
        cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [st], nodes)
        with mock.patch.object(cm, "geo_block_on", return_value=True):
            cands = {c["sid"]: c["why"] for c in cm.pool_candidates(self.chain, 0, nodes=nodes, data=self.d)}
        self.assertIn("Russia", cands["RU"] + cm.blocked_country(cm._node(nodes, "RU")))
        self.assertTrue(cands["RU"])
        self.assertEqual(cands["F1"], "")

    def test_amneziawg_rides_the_chain_openvpn_does_not(self):
        nodes = NODES + [n("AW", 1320, "amneziawg"), n("OP", 1321, "openvpn")]
        chain = cm.make_onbridge_chain(self.d, "AW", nodes)
        self.assertEqual((chain["node_hop"], chain["hops"][1]["ref"]), (1, "AW"))
        self.assertEqual(cm.decide_node_hop(chain, nodes), 1)
        with self.assertRaises(ValueError) as e:
            cm.make_onbridge_chain(self.d, "OP", nodes)
        self.assertIn("OpenVPN", str(e.exception))
        self.assertIn("недоступен", str(e.exception))


class AmneziaMigrateTest(unittest.TestCase):
    def test_amneziawg_is_moved_openvpn_is_skipped(self):
        awg = "[Interface]\nPrivateKey = x\nJc = 4\nS1 = 1\n[Peer]\nEndpoint = 1.2.3.4:51820\n"
        cfgs = [{"sid": "Proxy-1", "listen": "127.0.0.1:1301", "url": VLESS, "bridge": True},
                {"sid": "Proxy-2", "listen": "127.0.0.1:1302", "url": awg, "on_bridge": True},
                {"sid": "Proxy-3", "listen": "127.0.0.1:1303", "url": "openvpn://x", "on_bridge": True}]
        data = cm.empty()
        rows = onbridge_migrate.migrate(cfgs, data, onbridge_migrate.nodes_from_cfgs(cfgs))
        res = {r["sid"]: r["result"] for r in rows}
        self.assertEqual(res["Proxy-2"], "done")
        self.assertEqual(res["Proxy-3"], "skip")
        self.assertIn("недоступен", next(r["why"] for r in rows if r["sid"] == "Proxy-3"))
        self.assertFalse(cfgs[1]["on_bridge"])
        self.assertEqual(cm.onbridge_chain(data, "Proxy-2")["node_hop"], 1)


class HostOnlyChainsTest(_OnBridgeBase):
    """15.8 A1 / A3 in the host: no path sets the classic flag; OpenVPN is grayed with the reason and refused."""

    def setUp(self):
        super().setUp()
        self.ovpn = self.add_proxy(1400, "ovpn-1", system=False)
        self.ovpn.cfg.update(sid="Proxy-9", url="openvpn://x")

    def test_every_on_path_makes_the_chain_never_the_flag(self):
        self.node.set_on_bridge(True)                                          # the proxy tab / old callers
        self.assertTrue(self.node.has_onbridge_chain())
        self.assertFalse(self.node.cfg.get("on_bridge"))
        self.node.set_on_bridge(False)
        self.assertFalse(self.node.has_onbridge_chain())
        self.app._set_on_bridge_many([self.node], True)                        # selection (old entry)
        self.assertTrue(self.node.has_onbridge_chain())
        self.assertFalse(self.node.cfg.get("on_bridge"))
        r = self.command("NODE_SET_ON_BRIDGE", "Proxy-5", "0")
        self.assertTrue(r["ok"])
        r = self.command("NODE_SET_ON_BRIDGE", "Proxy-5", "1")
        self.assertTrue(r["ok"] and r["on_bridge"])
        self.assertFalse(self.node.cfg.get("on_bridge"))
        self.node.cfg["on_bridge"] = True                                      # an old flag: off clears it too
        self.app._set_on_bridge_many([self.node], False)
        self.assertFalse(self.node.has_onbridge_chain() or self.node.cfg.get("on_bridge"))

    def test_openvpn_menu_gray_with_the_reason_and_ipc_error(self):
        why = gui.t("onbridge_openvpn")
        self.assertEqual(self.ovpn.onbridge_refusal(), why)
        self.assertEqual(self.node.onbridge_refusal(), "")
        menu = self.card_menu(self.ovpn)
        label = f"⛓ {gui.t('ctx_onbridge_unavailable', why=why)}"
        self.assertEqual(str(menu.entrycget(self.menu_index(menu, label), "state")), "disabled")
        r = self.command("NODE_SET_ON_BRIDGE", "Proxy-9", "1")
        self.assertEqual((r["ok"], r["error"]), (False, why))
        self.assertFalse(self.ovpn.cfg.get("on_bridge"))                       # no classic fall back
        res = self.app._onbridge_set_many([self.ovpn, self.node], True)
        self.assertEqual(res["changed"], [self.node])
        self.assertEqual(res["errors"], [(self.ovpn, why)])
        self.ovpn.set_on_bridge(True)
        self.assertFalse(self.ovpn.cfg.get("on_bridge") or self.ovpn.has_onbridge_chain())


class StartMigrateTest(_OnBridgeBase):
    """15.8 A2: a classic "on_bridge": true found at the GUI start moves to its service chain (backup first)."""

    def setUp(self):
        super().setUp()
        self.tmp2 = Path(tempfile.mkdtemp(prefix="vless_onbridge_start_"))
        self.inst_file = self.tmp2 / "instances.json"
        self.inst_file.write_text("[]", encoding="utf-8")
        self.p = [mock.patch.object(gui, "INSTANCES_FILE", self.inst_file),
                  mock.patch.object(onbridge_migrate, "BACKUP_ROOT", self.tmp2 / "backups")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in reversed(self.p):
            p.stop()
        shutil.rmtree(self.tmp2, ignore_errors=True)
        super().tearDown()

    def test_moved_once_with_a_backup_and_logged(self):
        self.node.cfg.update(on_bridge=True, bridge_pref=1192)
        ovpn = self.add_proxy(1400, "ovpn-1", system=False)
        ovpn.cfg.update(sid="Proxy-9", url="openvpn://x", on_bridge=True)
        logs = []
        with mock.patch.object(self.app, "_log", side_effect=logs.append):
            res = self.app._onbridge_auto_migrate()
        self.assertEqual((res["ok"], res["done"], res["skip"]), (True, 1, 1))
        self.assertFalse(self.node.cfg["on_bridge"])
        self.assertTrue(self.node.cfg.get("on_bridge_migrated"))
        self.assertEqual(self.node.onbridge_chain()["hops"][0]["pref"], "Proxy-2")
        self.assertEqual(len(list((self.tmp2 / "backups").iterdir())), 1)
        self.assertTrue(any("при старте" in x or "at start" in x for x in logs), logs)
        with mock.patch.object(self.app, "_log", side_effect=logs.append):
            self.assertEqual(self.app._onbridge_auto_migrate(), {})            # only OpenVPN left: nothing to move
        self.assertEqual(len(list((self.tmp2 / "backups").iterdir())), 1)
        self.assertTrue(any("OpenVPN" in x for x in logs))

    def test_called_from_the_load_of_the_data(self):
        import inspect
        self.assertIn("self._onbridge_auto_migrate()", inspect.getsource(gui.VlessApp._load_saved_data))

    def test_nothing_classic_nothing_done(self):
        with mock.patch.object(onbridge_migrate, "backup") as backup:
            self.assertEqual(self.app._onbridge_auto_migrate(), {})
        backup.assert_not_called()


class BridgeSetupFavoritesTest(_OnBridgeBase):
    """15.8 B4 in "🌉 Настройка bridge…": the source (group / sets), the sets with ticks, remove the current bridge."""

    def setUp(self):
        super().setUp()
        self.free = self.add_proxy(1180, "free", system=False)
        self.free.cfg.update(sid="Proxy-7", url=VLESS)
        self.free.running = True
        data = cm.load()
        self.sa = cm.new_set(data, "Свои мосты", "vless", ["Proxy-7", "Proxy-1"])["id"]
        self.sb = cm.new_set(data, "Только узел", "vless", ["Proxy-5"])["id"]
        cm.save(data)
        self.app._onbridge_set_many([self.node], True)

    def first(self):
        return cm.onbridge_chain(cm.load(), "Proxy-5")["hops"][0]

    def dialog(self):
        return self.app._onbridge_open_dialog(self.node, show=False)

    def test_switch_to_sets_and_back(self):
        d = self.dialog()
        self.assertEqual(d.src_var.get(), "group")
        self.assertEqual(set(d.set_vars), {self.sa, self.sb} | {x for x in d.set_vars if x.startswith("all:")})
        self.assertEqual(str(d.set_checks[self.sb].cget("state")), "normal")
        d.src_var.set("sets")
        self.assertFalse(d._on_source())                                       # nothing ticked yet
        self.assertEqual(d.warn_label.cget("text"), gui.t("onbridge_sets_pick"))
        self.assertEqual(d.src_var.get(), "group")
        d.set_vars[self.sb].set(True)                                          # only the node itself: no bridge
        d.src_var.set("sets")
        self.assertFalse(d._on_source())
        self.assertEqual(d.warn_label.cget("text"), cm.NO_SET_BRIDGES)
        d.set_vars[self.sb].set(False)
        d.set_vars[self.sa].set(True)
        d.src_var.set("sets")
        with mock.patch.object(self.app, "_onbridge_open_dialog") as reopen:
            self.assertTrue(d._on_source())
        reopen.assert_called_once_with(self.node, show=False)
        first = self.first()
        self.assertEqual((first["bridge_src"], first["sets"], first["pool"]), ("sets", [self.sa],
                                                                              ["Proxy-7", "Proxy-1"]))
        d = self.dialog()
        self.assertEqual(d.src_var.get(), "sets")
        self.assertEqual(list(d.pool_vars), ["Proxy-7", "Proxy-1"])           # the set members, in the set order
        self.assertTrue(d.set_vars[self.sa].get())
        d.set_vars[self.sa].set(False)                                         # the last set: refused
        self.assertFalse(d._on_set(self.sa))
        self.assertEqual(d.warn_label.cget("text"), cm.LAST_SET)
        self.assertTrue(d.set_vars[self.sa].get())                             # the tick goes back
        d.src_var.set("group")
        with mock.patch.object(self.app, "_onbridge_open_dialog"):
            self.assertTrue(d._on_source())
        self.assertEqual(cm.bridge_source(self.first()), cm.BRIDGE_SRC_GROUP)

    def test_remove_the_current_bridge(self):
        d = self.dialog()
        self.assertEqual(str(d.btn_drop.cget("state")), "normal")
        before = self.first()["ref"]
        with mock.patch.object(self.app, "_onbridge_open_dialog"):
            self.assertTrue(d.drop())
        first = self.first()
        self.assertEqual(first["pool_exclude"], [before])
        self.assertNotEqual(first["ref"], before)
        d = self.dialog()
        self.assertEqual(str(d.btn_drop.cget("state")), "disabled")            # one bridge left
        self.assertIn(gui.t("onbridge_drop_last"), d.btn_drop.cget("text"))
        d.update_idletasks()
        self.assertGreater(d.winfo_reqheight(), 150)
        d.destroy()

    def test_dialog_without_host_callbacks_still_works(self):
        chain = self.node.onbridge_chain()
        d = onbridge_dialog.OnBridgeDialog(self.app, "x", 1, chain, self.app._onbridge_bridges(self.node),
                                           on_save=lambda *a: None, show=False)
        self.assertEqual(str(d.src_radios["sets"].cget("state")), "disabled")
        self.assertEqual(str(d.btn_drop.cget("state")), "disabled")
        d.destroy()


if __name__ == "__main__":
    unittest.main()
