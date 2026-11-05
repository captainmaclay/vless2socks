"""Node tags pushed by a mod (mod_nodes.py, MODS_STAGE4_PLAN.md 5.0): schema, the rule "tags never expire", the
cache that keeps pinned nodes protected without the mod, merging of several mods. Pure module: no tkinter, no
sockets; the clock is injected and the cache lives in a temp folder."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import mod_cards
import mod_nodes


def _doc(**over):
    data = {
        "api": 2, "mod": "profiles", "rev": 5, "complete": True,
        "nodes": {"1306": {
            "label": "SystemProfile {6}", "label_color": "peach",
            "badges": [{"text": " 🧩 P ", "color": "yellow"}],
            "links": [["Профиль", "Profile-6"]],
            "protected": "Узел закреплён",
            "keep_fresh": True,
            "menu": [{"text": "Открыть", "action": {"kind": "host", "cmd": "view.section", "args": ["sys:profile"]}},
                     {"text": "Открепить", "action": {"kind": "mod", "id": "unpin", "args": [6]}}],
        }},
        "default": {"when": "system_proxy", "label": "не привязан", "label_color": "muted",
                    "menu": [{"text": "Привязать", "action": {"kind": "mod", "id": "node_menu", "args": []}}]},
    }
    data.update(over)
    return data


def _raw(data):
    return json.dumps(data, ensure_ascii=False)


def _parsed(mod="profiles", **over):
    return mod_nodes.parse(_raw(_doc(mod=mod, **over)), mod)


class Parse(unittest.TestCase):
    def test_valid(self):
        data = _parsed()
        self.assertEqual(data["rev"], 5)
        self.assertEqual(data["nodes"]["1306"]["protected"], "Узел закреплён")
        self.assertEqual(data["nodes"]["1306"]["menu"][1]["action"], {"kind": "mod", "id": "unpin", "args": [6]})
        self.assertEqual(data["default"]["when"], "system_proxy")

    def test_complete_is_required(self):
        for over in ({"complete": False}, {"complete": 1}):
            with self.subTest(over=over), self.assertRaises(mod_nodes.TagsError):
                mod_nodes.parse(_raw(_doc(**over)), "profiles")
        doc = _doc()
        del doc["complete"]
        with self.assertRaises(mod_nodes.TagsError):
            mod_nodes.parse(_raw(doc), "profiles")

    def test_refused(self):
        for raw, mod in (("{bad", "profiles"), ("[]", "profiles"), (_raw(_doc()), "other"),
                         (_raw(_doc(api=99)), "profiles"), (_raw(_doc(nodes={"abc": {}})), "profiles"),
                         (_raw(_doc(nodes={"70000": {}})), "profiles"), (_raw(_doc(nodes=[])), "profiles"),
                         (_raw(_doc(nodes={"1": {"keep_fresh": "yes"}})), "profiles"),
                         (_raw(_doc(nodes={"1": {"links": [["only one"]]}})), "profiles"),
                         ("x" * (mod_nodes.MAX_BYTES + 1), "profiles")):
            with self.subTest(raw=raw[:40]), self.assertRaises(mod_nodes.TagsError):
                mod_nodes.parse(raw, mod)

    def test_menu_with_an_sp_host_command_is_refused(self):
        bad = {"1": {"menu": [{"text": "x", "action": {"kind": "host", "cmd": "sp.chrome", "args": [1]}}]}}
        with self.assertRaises(mod_nodes.TagsError):
            mod_nodes.parse(_raw(_doc(nodes=bad)), "profiles")

    def test_default_entry_never_protects_nor_keeps_fresh(self):
        data = _parsed(default={"protected": "x", "keep_fresh": True})
        self.assertEqual(data["default"]["protected"], "")
        self.assertFalse(data["default"]["keep_fresh"])

    def test_empty_set_is_valid(self):
        self.assertEqual(_parsed(nodes={}, default=None)["nodes"], {})


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_tags_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.now = 1000.0
        self.store = self.make()

    def make(self):
        return mod_nodes.NodeTagsStore(self.tmp, clock=lambda: self.now)

    def test_put_reports_a_change_once(self):
        self.assertTrue(self.store.put("profiles", _parsed()))
        self.assertFalse(self.store.put("profiles", _parsed()))
        self.assertTrue(self.store.put("profiles", _parsed(nodes={})))

    def test_put_refuses_an_incomplete_set(self):
        with self.assertRaises(mod_nodes.TagsError):
            self.store.put("profiles", {"nodes": {}})

    def test_own_entry_beats_default_and_default_needs_the_flag(self):
        self.store.put("profiles", _parsed())
        self.assertEqual(self.store.for_port(1306, {})[0][1]["label"], "SystemProfile {6}")
        self.assertEqual(self.store.for_port(1400, {"system_proxy": False}), [])
        self.assertEqual(self.store.for_port(1400, {"system_proxy": True})[0][1]["label"], "не привязан")

    def test_tags_never_expire(self):
        self.store.put("profiles", _parsed())
        self.now += mod_nodes.LIVE_SECONDS * 1000
        self.assertFalse(self.store.live("profiles"))
        self.assertEqual(self.store.lock_reason(1306), "Узел закреплён")

    def test_port_missing_from_a_new_push_loses_its_tags(self):
        self.store.put("profiles", _parsed())
        self.store.put("profiles", _parsed(nodes={}))
        self.assertEqual(self.store.lock_reason(1306), "")

    def test_keep_fresh_only_while_live(self):
        self.store.put("profiles", _parsed())
        self.assertEqual(self.store.keep_fresh_ports(), {1306})
        self.now += mod_nodes.LIVE_SECONDS + 1
        self.assertEqual(self.store.keep_fresh_ports(), set())

    def test_cache_protects_after_a_restart_and_is_never_live(self):
        self.store.put("profiles", _parsed())
        fresh = self.make()
        fresh.load_cached(["profiles"])
        self.assertEqual(fresh.lock_reason(1306), "Узел закреплён")
        self.assertFalse(fresh.live("profiles"))
        self.assertEqual(fresh.keep_fresh_ports(), set())

    def test_cache_of_a_mod_not_installed_is_ignored(self):
        self.store.put("profiles", _parsed())
        fresh = self.make()
        fresh.load_cached([])
        self.assertEqual(fresh.lock_reason(1306), "")

    def test_cached_set_does_not_replace_a_live_one(self):
        self.store.put("profiles", _parsed())
        live = self.make()
        live.put("profiles", _parsed(nodes={}))
        (self.tmp / "profiles" / mod_nodes.CACHE_FILE).unlink()
        mod_cards.write_cache(self.tmp / "profiles" / mod_nodes.CACHE_FILE, _parsed(), 1.0)
        live.load_cached(["profiles"])
        self.assertEqual(live.lock_reason(1306), "")

    def test_broken_cache_is_ignored_with_a_log_line(self):
        d = self.tmp / "profiles"
        d.mkdir()
        (d / mod_nodes.CACHE_FILE).write_text("{broken", encoding="utf-8")
        said = []
        store = mod_nodes.NodeTagsStore(self.tmp, log=said.append)
        store.load_cached(["profiles"])
        self.assertEqual(store.mods(), [])
        self.assertEqual(len(said), 1)

    def test_several_mods_are_merged_by_id(self):
        self.store.put("zeta", _parsed("zeta", nodes={"1306": {"label": "Z", "protected": "z-reason",
                                                               "badges": [{"text": "z", "color": "red"}]}}))
        self.store.put("alpha", _parsed("alpha", nodes={"1306": {"label": "A", "label_color": "green",
                                                                 "badges": [{"text": "a", "color": "blue"}]}}))
        merged = self.store.merged(1306, {})
        self.assertEqual(merged["label"], "A · Z")
        self.assertEqual(merged["label_color"], "green")
        self.assertEqual([b["text"] for b in merged["badges"]], ["a", "z"])
        self.assertEqual(merged["protected"], "z-reason")

    def test_merged_menu_carries_the_mod_id(self):
        self.store.put("profiles", _parsed())
        self.assertEqual([m for m, _item in self.store.merged(1306, {})["menu"]], ["profiles", "profiles"])

    def test_bad_port_is_nothing(self):
        self.assertEqual(self.store.for_port("x"), [])
        self.assertEqual(self.store.lock_reason(None), "")


if __name__ == "__main__":
    unittest.main()
