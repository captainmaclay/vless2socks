"""Mod "chains": "Удалить копии AmneziaWG" (⚙) - WireGuard / AmneziaWG proxies sharing one private key (NODE_LIST
"key_hash") knock each other off; one node per key stays, every reference moves to it, the copies are deleted
(NODE_DELETE). The model helpers (key_copies, replace_node_refs, replace_app_refs) and the window flow with a fake
host; the window is built withdrawn, temp data of tests/__init__."""

import unittest
from unittest import mock

from tests.test_chains_mod import FakeHost, FakeWatcher, _tk_patches, fire, node  # noqa: E402  (sets the mod port first)

import apps_model  # noqa: E402
import chains_console  # noqa: E402
import chains_model  # noqa: E402
import chains_picker  # noqa: E402

NODES_K = [node("Proxy-1", 1262, "Финляндия"),
           node("Proxy-10", 1410, "warp-1", proto="amneziawg", running=False, key_hash="aaa111aaa111"),
           node("Proxy-11", 1411, "warp-2", proto="amneziawg", running=True, key_hash="aaa111aaa111"),
           node("Proxy-12", 1412, "warp-3", proto="wireguard", running=False, key_hash="aaa111aaa111"),
           node("Proxy-20", 1420, "wg-b1", proto="wireguard", running=False, key_hash="bbb222bbb222"),
           node("Proxy-21", 1421, "wg-b2", proto="wireguard", running=False, key_hash="bbb222bbb222"),
           node("Proxy-30", 1430, "solo", proto="amneziawg", key_hash="ccc333ccc333"),
           node("Proxy-40", 1440, "vl-a", key_hash="ddd444ddd444"),             # not a key proto: ignored
           node("Proxy-41", 1441, "vl-b", key_hash="ddd444ddd444"),
           node("Proxy-50", 1450, "awg-nokey", proto="amneziawg", key_hash=""),
           node("Proxy-51", 1451, "awg-nokey2", proto="amneziawg")]


def raw_chains():
    return {"version": 1, "counter": 2, "chains": [
        {"id": "chain-1", "name": "A", "port": 1903, "hops": [
            {"kind": "proxy", "ref": "Proxy-1"},
            {"kind": "proxy", "ref": "Proxy-12", "auto": True, "pool": ["Proxy-12", "Proxy-10", "Proxy-11"]}]},
        {"id": "chain-2", "name": "B", "port": 1904, "hops": [
            {"kind": "proxy", "ref": "Proxy-1"}, {"kind": "proxy", "ref": "Proxy-21"}]}],
        "set_counter": 1,
        "sets": [{"id": "set-1", "name": "WARP", "type": "amneziawg", "types": ["amneziawg", "wireguard"],
                  "proxies": ["Proxy-10", "Proxy-12", "Proxy-21", "Proxy-20"]}]}


class KeyCopiesTest(unittest.TestCase):
    def test_groups_two_plus_of_key_protos_only(self):
        plan = chains_model.key_copies(NODES_K, chains_model.empty())
        self.assertEqual([g["key"] for g in plan], ["aaa111aaa111", "bbb222bbb222"])
        a, b = plan
        self.assertEqual(a["keep"], "Proxy-11")                 # no refs: the running one
        self.assertEqual(a["keep_name"], "warp-2")
        self.assertEqual(a["drop"], ["Proxy-10", "Proxy-12"])
        self.assertEqual(a["drop_names"], ["warp-1", "warp-3"])
        self.assertEqual((b["keep"], b["drop"]), ("Proxy-20", ["Proxy-21"]))   # none running: the first

    def test_the_most_referenced_wins(self):
        plan = chains_model.key_copies(NODES_K, raw_chains())
        a, b = plan
        self.assertEqual(a["keep"], "Proxy-12")                 # hop ref + pool + set beat "running"
        self.assertEqual(sorted(a["drop"]), ["Proxy-10", "Proxy-11"])
        self.assertEqual(b["keep"], "Proxy-21")                 # hop ref + set
        self.assertEqual(b["drop"], ["Proxy-20"])

    def test_apps_count_too(self):
        apps = apps_model.empty()
        inst = apps_model.add_instance(apps)
        app = apps_model.add_app(apps, inst["id"], r"C:\Apps\Discord.exe", "Discord")
        apps_model.set_proxies(app, "wireguard", ["Proxy-20"])
        app["subs"].append({"proto": "chain", "proxies": ["Proxy-21"]})    # chain ids: never counted
        counts = chains_model.node_ref_counts(chains_model.empty(), apps)
        self.assertEqual(counts, {"Proxy-20": 1})
        self.assertEqual(chains_model.key_copies(NODES_K, chains_model.empty(), apps)[1]["keep"], "Proxy-20")

    def test_nothing_without_copies(self):
        self.assertEqual(chains_model.key_copies(NODES_K[:1] + NODES_K[6:], chains_model.empty()), [])
        self.assertEqual(chains_model.key_copies(None, None), [])


class ReplaceRefsTest(unittest.TestCase):
    def test_refs_pools_sets_without_duplicates(self):
        d = raw_chains()
        mapping = {"Proxy-10": "Proxy-11", "Proxy-12": "Proxy-11", "Proxy-21": "Proxy-20"}
        n = chains_model.replace_node_refs(d, mapping)
        c1, c2 = d["chains"]
        self.assertEqual(c1["hops"][1]["ref"], "Proxy-11")
        self.assertEqual(c1["hops"][1]["pool"], ["Proxy-11"])
        self.assertEqual(c1["hops"][0]["ref"], "Proxy-1")
        self.assertEqual(c2["hops"][1]["ref"], "Proxy-20")
        self.assertEqual(d["sets"][0]["proxies"], ["Proxy-11", "Proxy-20"])
        self.assertEqual(n, 1 + 2 + 1 + 3)                     # ref, pool x2, ref, set x3
        self.assertEqual(chains_model.replace_node_refs(d, mapping), 0)     # nothing left
        self.assertEqual(chains_model.replace_node_refs(d, {}), 0)
        self.assertEqual(chains_model.normalize(d)["chains"][0]["hops"][1]["pool"], ["Proxy-11"])

    def test_bridge_hop_pref_exclude_subs_and_service_node(self):
        d = {"chains": [
            {"id": "chain-1", "service": "on_bridge", "node": "Proxy-10", "hops": [
                {"kind": "proxy", "ref": "Proxy-12", "auto": True, "pool": [], "pool_source": "bridge",
                 "pool_exclude": ["Proxy-12", "Proxy-1"], "pref": "Proxy-12"},
                {"kind": "proxy", "ref": "Proxy-10"}]},
            {"id": "chain-2", "service": "on_bridge", "node": "Proxy-11", "hops": [
                {"kind": "proxy", "ref": "Proxy-1"}, {"kind": "proxy", "ref": "Proxy-11"}]},
            {"id": "chain-3", "hops": [{"kind": "group", "ref": "Proxy-12"}],
             "subs": [{"id": "unit-2", "ref": "Proxy-12", "hop": {"kind": "proxy", "ref": "Proxy-12"}}]}]}
        chains_model.replace_node_refs(d, {"Proxy-10": "Proxy-11", "Proxy-12": "Proxy-11"})
        c1, c2, c3 = d["chains"]
        h = c1["hops"][0]
        self.assertEqual((h["ref"], h["pref"], h["pool_exclude"]), ("Proxy-11", "Proxy-11", ["Proxy-1"]))
        self.assertEqual(c1["node"], "Proxy-10")               # the keeper has its own service chain already
        self.assertEqual(c1["hops"][1]["ref"], "Proxy-11")
        self.assertEqual(c3["hops"][0]["ref"], "Proxy-12")     # a group ref is not a sid
        self.assertEqual((c3["subs"][0]["ref"], c3["subs"][0]["hop"]["ref"]), ("Proxy-11", "Proxy-11"))

    def test_apps_proxies(self):
        apps = apps_model.empty()
        inst = apps_model.add_instance(apps)
        app = apps_model.add_app(apps, inst["id"], r"C:\Apps\Discord.exe", "Discord")
        apps_model.set_proxies(app, "amneziawg", ["Proxy-10", "Proxy-11", "Proxy-30"])
        app["subs"].append({"proto": "chain", "proxies": ["Proxy-10"]})
        self.assertEqual(chains_model.replace_app_refs(apps, {"Proxy-10": "Proxy-11"}), 1)
        subs = {s["proto"]: s["proxies"] for s in app["subs"]}
        self.assertEqual(subs["amneziawg"], ["Proxy-11", "Proxy-30"])
        self.assertEqual(subs["chain"], ["Proxy-10"])
        self.assertEqual(chains_model.replace_app_refs(None, {"a": "b"}), 0)


class DeleteHost(FakeHost):
    def __init__(self, nodes=NODES_K, reply="ok"):
        super().__init__(nodes)
        self.deleted = []
        self.reply = reply

    def node_delete(self, sids):
        self.deleted.append(list(sids))
        if self.reply == "ok":
            self.nodes = [n for n in self.nodes if n["sid"] not in sids]
            return {"ok": True, "deleted": list(sids), "refused": []}
        if self.reply == "refuse":
            return {"ok": True, "deleted": list(sids[1:]),
                    "refused": [{"sid": sids[0], "reason": "used by a running chain"}]}
        if self.reply == "error":
            return {"ok": False, "error": "busy"}
        return None


class OldHost(FakeHost):
    pass                                          # no node_delete at all


class DedupeConsoleTest(unittest.TestCase):
    def setUp(self):
        _tk_patches(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        apps = apps_model.empty()
        inst = apps_model.add_instance(apps)
        app = apps_model.add_app(apps, inst["id"], r"C:\Apps\Discord.exe", "Discord")
        apps_model.set_proxies(app, "amneziawg", ["Proxy-11", "Proxy-30"])
        apps_model.save(apps)
        chains_model.save(chains_model.normalize(raw_chains()))

    def make(self, host):
        self.app = chains_console.ChainsConsole(background=True, host=host, watcher=FakeWatcher())
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app.nodes = [dict(n) for n in NODES_K]
        self.app.render()
        return self.app

    def run_it(self, a, answer=True):
        asked = []
        with mock.patch.object(a, "_bg", side_effect=lambda fn, name="": fn()):
            res = a.dedupe_awg(ask=lambda text: asked.append(text) or answer)
            a.run_jobs()
        return res, asked

    def status(self):
        return self.app.lbl_status.cget("text")

    def test_confirmed_moves_refs_and_deletes(self):
        host = DeleteHost()
        a = self.make(host)
        res, asked = self.run_it(a)
        self.assertTrue(res["ok"])
        text = asked[0]
        self.assertTrue(text.startswith("Прокси AmneziaWG / WireGuard с одним ключом: групп 2, к удалению 3."))
        self.assertIn("- оставить warp-3, удалить 2: warp-1, warp-2", text)
        self.assertIn("- оставить wg-b2, удалить 1: wg-b1", text)
        self.assertIn("нельзя отменить", text)
        self.assertEqual(host.deleted, [["Proxy-10", "Proxy-11", "Proxy-20"]])
        saved = chains_model.load()
        c1, c2 = saved["chains"]
        self.assertEqual(c1["hops"][1]["pool"], ["Proxy-12"])
        self.assertEqual(c2["hops"][1]["ref"], "Proxy-21")
        self.assertEqual(saved["sets"][0]["proxies"], ["Proxy-12", "Proxy-21"])
        subs = {s["proto"]: s["proxies"] for s in apps_model.load()["instances"][0]["apps"][0]["subs"]}
        self.assertEqual(subs["amneziawg"], ["Proxy-12", "Proxy-30"])
        self.assertEqual(self.status(), "Копии AmneziaWG: удалено 3")
        self.assertNotIn("Proxy-10", [n["sid"] for n in a.nodes])        # NODE_LIST read again

    def test_cancel_changes_nothing(self):
        host = DeleteHost()
        a = self.make(host)
        before = chains_model.load()
        res, asked = self.run_it(a, answer=False)
        self.assertTrue(res.get("cancelled"))
        self.assertEqual(len(asked), 1)
        self.assertEqual(host.deleted, [])
        self.assertEqual(chains_model.load(), before)

    def test_no_copies(self):
        host = DeleteHost(nodes=NODES_K[:1])
        a = self.make(host)
        a.nodes = NODES_K[:1]
        res, asked = self.run_it(a)
        self.assertEqual((asked, host.deleted, res["plan"]), ([], [], []))
        self.assertEqual(self.status(), "Копии AmneziaWG: копий нет")

    def test_refusals_are_named(self):
        a = self.make(DeleteHost(reply="refuse"))
        self.run_it(a)
        self.assertEqual(self.status(), "Копии AmneziaWG: удалено 2; отказано 1: warp-1: used by a running chain")

    def test_host_error(self):
        a = self.make(DeleteHost(reply="error"))
        self.run_it(a)
        self.assertEqual(self.status(), "Копии AmneziaWG: не удалено: busy")

    def test_host_down_or_old_keeps_the_refs_moved(self):
        for host in (DeleteHost(reply="none"), OldHost(NODES_K)):
            with self.subTest(host=type(host).__name__):
                chains_model.save(chains_model.normalize(raw_chains()))
                a = self.make(host)
                self.run_it(a)
                self.assertIn("не умеет удалять", self.status())
                self.assertEqual(chains_model.load()["chains"][1]["hops"][1]["ref"], "Proxy-21")
                self.assertEqual(chains_model.load()["chains"][0]["hops"][1]["pool"], ["Proxy-12"])

    def test_long_lists_are_capped(self):
        nodes = [node(f"Proxy-{i}", 1500 + i, f"w{i}", proto="amneziawg", key_hash=f"k{i // 8:011d}")
                 for i in range(8 * 12)]
        plan = chains_model.key_copies(nodes, chains_model.empty())
        text = chains_console.dedupe_text(plan)
        self.assertIn("групп 12, к удалению 84", text)
        self.assertIn("… и ещё групп: 2", text)
        self.assertIn(" … ещё 2", text)                    # 7 copies, 5 named
        self.assertEqual(text.count("- оставить"), chains_console.DEDUPE_GROUPS_SHOWN)


class DedupeSettingsTest(unittest.TestCase):
    def setUp(self):
        _tk_patches(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        chains_model.save(chains_model.empty())
        self.app = chains_console.ChainsConsole(background=True, host=DeleteHost(nodes=NODES_K[:1]),
                                                watcher=FakeWatcher())
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app.nodes = NODES_K[:1]

    def test_no_button_without_on_dedupe(self):
        dlg = chains_picker.ChainsSettings(self.app.root, lambda: "", on_choose=lambda: None, on_save=lambda ids: "")
        self.addCleanup(dlg.win.destroy)
        self.assertIsNone(dlg.btn_dedupe)
        self.assertIsNone(dlg.box_dedupe)
        self.assertIsNone(dlg.dedupe())

    def test_the_window_wires_the_button(self):
        dlg = self.app.open_settings(show=False)
        self.addCleanup(dlg.win.destroy)
        self.assertEqual(dlg.win.state(), "withdrawn")
        self.assertEqual(dlg.btn_dedupe.cget("text"), "Удалить копии AmneziaWG")
        self.assertIn("Один ключ - одна сессия", dlg.lbl_dd_hint.cget("text"))
        with mock.patch.object(self.app, "dedupe_awg", wraps=self.app.dedupe_awg) as dd:
            fire(dlg.btn_dedupe, "<Button-1>")
        dd.assert_called_once_with(parent=dlg.win)
        self.assertEqual(dlg.lbl_dedupe.cget("text"), "Копии AmneziaWG: копий нет")


if __name__ == "__main__":
    unittest.main()
