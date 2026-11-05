"""node_tags.py + TagsPusher of mod "profiles" (MODS_STAGE4_PLAN.md 5.B step 4, 5.E 1): what the host gets, and that
a store error can never unprotect a pinned node. No port is touched: send and the clock are injected."""

import json
import unittest

import mod_nodes
import node_tags
import profiles_console as pc
import proxy_groups
import system_profiles as sp


def _reply(error=None):
    return {"ok": True, "error": error, "profiles": [
        {"id": 6, "logical": 6, "name": "", "pinned_port": 1306, "email": "a@b.c", "email_manual": ""},
        {"id": 7, "logical": 2, "name": "Work", "pinned_port": 1307, "email": "", "email_manual": ""},
        {"id": 8, "logical": 3, "name": "", "pinned_port": None, "email": "", "email_manual": ""}]}


class BuildTagsTest(unittest.TestCase):
    def test_every_pin_and_nothing_else(self):
        d = node_tags.build_tags(_reply(), "ru", 5)
        self.assertEqual((d["api"], d["mod"], d["rev"], d["complete"]), (2, "profiles", 5, True))
        self.assertEqual(set(d["nodes"]), {"1306", "1307"})

    def test_entry_texts(self):
        e = node_tags.build_tags(_reply(), "ru", 1)["nodes"]["1306"]
        self.assertEqual(e["label"], "SystemProfile {6} · Profile-6: a@b.c")
        self.assertEqual(e["label_color"], "peach")
        self.assertEqual([b["text"] for b in e["badges"]], [" 🧩 SystemProfile {6} · Profile-6 ", " 👤 a@b.c "])
        self.assertEqual(e["links"][0][1], "Profile-6")
        self.assertIn("SystemProfile {6} · Profile-6", e["protected"])
        self.assertTrue(e["keep_fresh"])

    def test_not_signed_in_is_muted(self):
        e = node_tags.build_tags(_reply(), "ru", 1)["nodes"]["1307"]
        self.assertEqual(e["label_color"], "muted")
        self.assertIn("Work", e["label"])

    def test_menu_actions(self):
        menu = node_tags.build_tags(_reply(), "ru", 1)["nodes"]["1306"]["menu"]
        self.assertEqual(menu[0]["action"], {"kind": "host", "cmd": "view.section",
                                             "args": [proxy_groups.PROFILE_CATEGORY_ID]})
        self.assertEqual(menu[1]["action"], {"kind": "mod", "id": "unpin", "args": [6]})

    def test_default_entry_for_free_system_proxies(self):
        d = node_tags.build_tags(_reply(), "ru", 1)["default"]
        self.assertEqual(d["when"], "system_proxy")
        self.assertNotIn("protected", d)
        self.assertNotIn("keep_fresh", d)
        self.assertEqual(d["menu"][0]["action"], {"kind": "mod", "id": "node_menu", "args": []})

    def test_store_error_builds_nothing(self):
        with self.assertRaises(ValueError):
            node_tags.build_tags(_reply(error="bad json"), "ru", 1)

    def test_no_pins_is_a_complete_empty_set(self):
        d = node_tags.build_tags({"profiles": []}, "de", 1)
        self.assertEqual(d["nodes"], {})
        self.assertTrue(d["complete"])

    def test_the_host_accepts_the_push(self):
        for lang in ("ru", "en"):
            parsed = mod_nodes.parse(json.dumps(node_tags.build_tags(_reply(), lang, 3), ensure_ascii=False), "profiles")
            self.assertTrue(parsed["complete"])
            self.assertEqual(set(parsed["nodes"]), {"1306", "1307"})
            self.assertIsNotNone(parsed["default"])


class Clock:
    t = 100.0

    def __call__(self):
        return self.t


class TagsPusherTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.clock = Clock()
        self.p = pc.TagsPusher(send=self._send, clock=self.clock, lang=lambda: "ru")

    def _send(self, line):
        self.sent.append(json.loads(line))
        return True

    def test_every_push_is_complete(self):
        self.p.feed(_reply())
        self.assertTrue(self.p.step())
        self.clock.t += pc.CARDS_HEARTBEAT
        self.p.feed(_reply())
        self.assertTrue(self.p.step())                             # heartbeat
        self.assertEqual([m["complete"] for m in self.sent], [True, True])

    def test_a_store_error_pushes_nothing_at_all(self):
        self.p.feed(_reply())
        self.p.step()
        self.assertFalse(self.p.feed(_reply(error="bad json")))
        self.clock.t += pc.CARDS_HEARTBEAT * 5
        self.assertFalse(self.p.step())                            # no heartbeat either
        self.assertEqual(len(self.sent), 1)

    def test_force_after_an_error_sends_nothing(self):
        self.p.feed(_reply())
        self.p.step()
        self.p.feed(_reply(error="bad json"))
        self.p.force()
        self.assertFalse(self.p.step())
        self.assertEqual(len(self.sent), 1)

    def test_pushes_again_when_the_store_is_good_again(self):
        self.p.feed(_reply(error="bad json"))
        self.assertFalse(self.p.step())
        self.p.feed(_reply())
        self.assertTrue(self.p.step())
        self.assertEqual(set(self.sent[-1]["nodes"]), {"1306", "1307"})

    def test_an_unpin_reaches_the_host_as_a_port_missing_from_a_complete_set(self):
        self.p.feed(_reply())
        self.p.step()
        r = _reply()
        r["profiles"][0]["pinned_port"] = None
        self.p.feed(r)
        self.assertTrue(self.p.step())
        self.assertEqual(set(self.sent[-1]["nodes"]), {"1307"})
        self.assertEqual(self.sent[-1]["rev"], 2)

    def test_default_send_builds_the_line(self):
        from unittest import mock
        with mock.patch.object(pc, "send_ipc_request", return_value='{"ok": true}') as req:
            self.assertTrue(pc.send_tags('{"a":1}'))
        self.assertEqual(req.call_args[0][0], 'MOD_NODE_TAGS profiles {"a":1}')


class FeedBothTest(unittest.TestCase):
    """fetch_and_feed: cards always (the error is their hint), tags only from a store that loaded."""

    def setUp(self):
        self.cards, self.tags = [], []
        self.cp = pc.CardsPusher(send=lambda l: self.cards.append(json.loads(l)) or True, lang=lambda: "ru")
        self.tp = pc.TagsPusher(send=lambda l: self.tags.append(json.loads(l)) or True, lang=lambda: "ru")

    def _data(self):
        d = sp.empty()
        sp.create(d, pid=1, logical=1)
        d["profiles"][0]["pinned_port"] = 1015
        return d

    def test_good_store_feeds_both(self):
        d = self._data()
        pc.fetch_and_feed((self.cp, self.tp), nodes=lambda: [], load=lambda: d)
        self.cp.step()
        self.tp.step()
        self.assertEqual(len(self.cards), 1)
        self.assertEqual(set(self.tags[0]["nodes"]), {"1015"})

    def test_broken_store_keeps_the_hosts_tags(self):
        d = self._data()
        pc.fetch_and_feed((self.cp, self.tp), nodes=lambda: [], load=lambda: d)
        self.cp.step()
        self.tp.step()

        def boom():
            raise sp.SystemProfileError("bad_json")
        rows, live, err = pc.fetch_and_feed((self.cp, self.tp), nodes=lambda: [], load=boom)
        self.assertTrue(err)
        self.cp.step()
        self.assertFalse(self.tp.step())
        self.assertEqual(len(self.tags), 1)                        # no empty set that would unprotect the node
        self.assertTrue(self.cards[-1]["section"]["hint"])         # the cards say why


if __name__ == "__main__":
    unittest.main()
