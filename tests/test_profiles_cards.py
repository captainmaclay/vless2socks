"""Mod "profiles" overview cards (mods/profiles/cards.py, MODS_CONTRACT.md Stage 3 - MOD_CARDS):
build_cards from a GET_SYSTEM_PROFILES reply, the console's pusher and its REFRESH / ACTION control lines.
Nothing here talks to the real ports 10198 / 10199: send, clock and IPC are injected."""

import json
import unittest
from unittest import mock

import cards
import i18n
import profiles_console as pc
import proxy_groups


def _reply(error=None):
    """Shaped like gui._ipc_sp_apply GET_SYSTEM_PROFILES: stored profile fields + "node" (or None)."""
    node = {"name": "SystemProxy1", "running": True, "healthy": True, "ip": "2.26.149.90", "country": "Finland",
            "system_proxy": True, "sid": "Proxy-3", "ip_shown": "2.26.149.90", "ip_at": 1762400000,
            "ip_confirmed": True, "on_bridge": False}
    profiles = [
        {"id": 1, "logical": 2, "name": "", "pinned_port": 1015, "pinned_sid": "Proxy-3", "email": "a@b.c",
         "email_manual": "", "manual_ip": "1.2.3.4", "created_at": 1, "updated_at": 1, "dnd_pos": 0.0,
         "node": node},
        {"id": 5, "logical": 1, "name": "Work", "pinned_port": None, "email": "", "email_manual": "",
         "manual_ip": "", "created_at": 1, "updated_at": 1, "dnd_pos": 1.0, "node": None},
        {"id": 7, "logical": 3, "name": "", "pinned_port": 1307, "email": "x@y.z", "email_manual": "me@m.m",
         "manual_ip": "", "created_at": 1, "updated_at": 1, "node": None},
    ]
    return {"ok": True, "profiles": profiles, "error": error}


INSTALLED = {1: {"cli": True, "gui": False, "wslcli": True}, 5: {}, 7: {"cli": False, "gui": True, "wslcli": False}}


def _build(data=None, lang="ru", rev=3, default=False):
    return cards.build_cards(data or _reply(), lang, rev, sort_default=default,
                             installed=lambda p: INSTALLED.get(p["id"], {}))


def _ru(key, **kw):
    return cards.tr(key, "ru", **kw)


class BuildCardsTest(unittest.TestCase):
    def test_header(self):
        d = _build()
        self.assertEqual((d["api"], d["mod"], d["rev"], d["lang"]), (1, "profiles", 3, "ru"))
        s = d["section"]
        cat = proxy_groups.system_category(proxy_groups.PROFILE_CATEGORY_ID)
        self.assertEqual((s["key"], s["icon"], s["name"], s["count_text"]),
                         (proxy_groups.PROFILE_CATEGORY_ID, cat["icon"], cat["name"], "(3)"))
        self.assertEqual(s["button"]["text"], i18n.TRANSLATIONS["ru"]["sp_btn_create"])
        self.assertEqual(s["button"]["action"], {"kind": "host", "cmd": "sp.create", "args": []})
        self.assertEqual(s["button"]["style"], "accent")
        self.assertIsNone(s["hint"])

    def test_order_drag_and_default_same_as_gui(self):
        self.assertEqual([c["key"] for c in _build(default=False)["section"]["cards"]], ["1", "5", "7"])  # dnd_pos
        self.assertEqual([c["key"] for c in _build(default=True)["section"]["cards"]], ["5", "1", "7"])   # by {L}

    def test_order_follows_the_sort_setting_when_not_given(self):
        with mock.patch.object(cards.settings_manager, "get_setting",
                               side_effect=lambda k, d=None: True if k == "sort_default" else d):
            d = cards.build_cards(_reply(), "ru", 1, installed=lambda p: {})
        self.assertEqual([c["key"] for c in d["section"]["cards"]], ["5", "1", "7"])

    def test_card_profile_part(self):
        by = {c["key"]: c for c in _build()["section"]["cards"]}
        c = by["1"]
        self.assertEqual(c["order_text"], "{2}")
        self.assertEqual(c["order_action"], {"kind": "host", "cmd": "sp.logical", "args": [1]})
        self.assertEqual(c["name"], "Profile-1")                      # no user name -> service name
        self.assertEqual(by["5"]["name"], "Work")
        self.assertEqual(c["rename_action"]["cmd"], "sp.rename")
        self.assertEqual((c["node_port"], c["node_label"]), (1015, "SystemProxy"))
        self.assertEqual(c["select"], "1")
        self.assertEqual(c["context_action"], {"kind": "host", "cmd": "sp.context_menu", "args": [1]})
        self.assertIsNone(by["5"]["node_port"])
        self.assertEqual(by["5"]["no_node_text"], _ru("sp_not_pinned"))
        self.assertEqual(by["7"]["no_node_text"], f"{_ru('sp_node_missing')} :1307")

    def test_badges(self):
        by = {c["key"]: c for c in _build()["section"]["cards"]}
        b = by["1"]["badges"]
        self.assertEqual([x["text"] for x in b], [" 👤 a@b.c ", " 📍 1.2.3.4 ", " WSL-CLI ✓ ", " CLI ✓ ", " GUI – "])
        self.assertEqual([x["color"] for x in b], ["peach", "text", "green", "green", "muted"])
        self.assertEqual(b[0]["edit"], {"value": "a@b.c", "action": {"kind": "host", "cmd": "sp.set_email", "args": [1]}})
        self.assertEqual(b[1]["edit"]["action"]["cmd"], "sp.set_manual_ip")
        self.assertEqual(b[2]["action"], {"kind": "host", "cmd": "sp.open_component", "args": [1, "wslcli"]})
        self.assertEqual(b[3]["action"]["args"], [1, "cli"])
        self.assertIsNone(b[4]["action"])                             # not installed: no click
        e = by["5"]["badges"]
        self.assertEqual(e[0]["text"], f" 👤 {_ru('sp_not_signed_in')} ")
        self.assertEqual(e[1]["text"], f" 📍 {_ru('sp_manual_ip_none')} ")
        self.assertEqual([x["color"] for x in e], ["muted"] * 5)
        self.assertEqual(by["7"]["badges"][0]["text"], " 👤 me@m.m ")  # manual email wins (shown_email)

    def test_buttons(self):
        by = {c["key"]: c for c in _build()["section"]["cards"]}
        names = [(b["name"], b["text"], b["short"], b["enabled"], b["action"]["cmd"]) for b in by["1"]["buttons"]]
        self.assertEqual(names, [("sp_sid", "…", None, True, "sp.service_names"),
                                 ("sp_chrome", _ru("btn_chrome"), "◎", True, "sp.chrome"),
                                 ("sp_node", _ru("sp_btn_node"), None, True, "sp.repin")])
        self.assertFalse(by["5"]["buttons"][1]["enabled"])            # not pinned: no Chrome

    def test_empty_and_error_hints_and_english(self):
        d = cards.build_cards({"ok": True, "profiles": [], "error": None}, "en", 1, sort_default=False)
        self.assertEqual(d["section"]["hint"], i18n.TRANSLATIONS["en"]["sp_empty_hint"])
        self.assertEqual(d["section"]["count_text"], "(0)")
        self.assertEqual(d["section"]["button"]["text"], "+ Profile")
        e = _build(_reply(error="bad json"))
        self.assertEqual(e["section"]["hint"], _ru("sp_store_error", error="bad json"))
        self.assertEqual(cards.build_cards({}, "de", 1, sort_default=False)["lang"], "en")

    def test_input_not_mutated_and_json_fits(self):
        data = _reply()
        before = json.dumps(data, sort_keys=True)
        line = json.dumps(_build(data), ensure_ascii=False)
        self.assertEqual(json.dumps(data, sort_keys=True), before)
        self.assertNotIn("\n", line)
        self.assertLess(len(line.encode("utf-8")), 256 * 1024)

    def test_settings_language(self):
        self.assertEqual(cards.settings_language(lambda k, d: "ru"), "ru")
        self.assertEqual(cards.settings_language(lambda k, d: "xx"), "en")


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class PusherTest(unittest.TestCase):
    def setUp(self):
        self.sent, self.ok = [], True
        self.clock = Clock()
        self.p = pc.CardsPusher(send=self._send, clock=self.clock, lang=lambda: "ru",
                                build=lambda data, lang, rev: _build(data, lang, rev))

    def _send(self, line):
        self.sent.append(json.loads(line))
        return self.ok

    def test_nothing_before_data_and_bad_replies_ignored(self):
        self.assertFalse(self.p.step())
        self.assertFalse(self.p.feed(None))
        self.assertFalse(self.p.feed("not json"))
        self.assertFalse(self.p.feed({"ok": False}))
        self.assertFalse(self.p.step())
        self.assertEqual(self.sent, [])

    def test_push_on_change_then_heartbeat(self):
        self.assertTrue(self.p.feed(json.dumps(_reply())))
        self.assertTrue(self.p.step())
        self.assertEqual(self.sent[-1]["rev"], 1)
        self.p.feed(_reply())                                   # same data: no push before the heartbeat
        self.clock.t += 5
        self.assertFalse(self.p.step())
        self.clock.t += pc.CARDS_HEARTBEAT
        self.assertTrue(self.p.step())                          # heartbeat: same JSON, same rev
        self.assertEqual([m["rev"] for m in self.sent], [1, 1])
        changed = _reply()
        changed["profiles"][0]["email"] = "new@b.c"
        self.p.feed(changed)
        self.clock.t += 1
        self.assertTrue(self.p.step())                          # change: at once, rev + 1
        self.assertEqual(self.sent[-1]["rev"], 2)
        self.assertEqual(self.sent[-1]["section"]["cards"][0]["badges"][0]["text"], " 👤 new@b.c ")

    def test_failed_send_retried_later(self):
        self.ok = False
        self.p.feed(_reply())
        self.assertFalse(self.p.step())
        self.clock.t += 1
        self.assertFalse(self.p.step())
        self.assertEqual(len(self.sent), 1)                     # waits CARDS_RETRY
        self.ok = True
        self.clock.t += pc.CARDS_RETRY
        self.assertTrue(self.p.step())
        self.assertEqual(self.sent[-1]["rev"], 1)

    def test_send_exception_does_not_escape(self):
        p = pc.CardsPusher(send=mock.Mock(side_effect=OSError("down")), clock=self.clock, lang=lambda: "ru",
                           build=lambda data, lang, rev: _build(data, lang, rev))
        p.feed(_reply())
        self.assertFalse(p.step())

    def test_thread_pushes_soon_after_feed(self):
        import threading
        got = threading.Event()
        p = pc.CardsPusher(send=lambda line: got.set() or True, lang=lambda: "ru",
                           build=lambda data, lang, rev: _build(data, lang, rev)).start()
        self.addCleanup(p.stop)
        p.feed(_reply())
        self.assertTrue(got.wait(2.0))

    def test_fetch_and_feed_uses_one_ipc_call(self):
        calls = []
        rows, live, err = pc.fetch_and_feed(self.p, ipc=lambda cmd: calls.append(cmd) or json.dumps(_reply()),
                                            load=lambda: {"profiles": []})
        self.assertEqual(calls, ["GET_SYSTEM_PROFILES"])
        self.assertTrue(live)
        self.assertEqual(len(rows), 3)
        self.assertTrue(self.p.step())

    def test_default_send_builds_the_mod_cards_line(self):
        with mock.patch.object(pc, "send_ipc_request", return_value='{"ok": true}') as req:
            self.assertTrue(pc.send_cards('{"a":1}'))
        self.assertEqual(req.call_args[0][0], 'MOD_CARDS profiles {"a":1}')
        with mock.patch.object(pc, "send_ipc_request", return_value=None):
            self.assertFalse(pc.send_cards("{}"))


class ControlTest(unittest.TestCase):
    """control_reply on a bare object: no window, no socket."""

    def setUp(self):
        self.app = pc.ProfilesConsole.__new__(pc.ProfilesConsole)
        self.app.root = mock.Mock()
        self.app.refresh_once = mock.Mock()

    def test_old_commands(self):
        self.assertEqual(self.app.control_reply("ping\n"), "OK")
        self.assertEqual(self.app.control_reply("VERSION"), pc.CODE_STAMP)
        self.assertEqual(self.app.control_reply("SHOW"), "OK")
        self.assertEqual(self.app.control_reply("bogus"), "UNKNOWN")

    def test_refresh_fetches_in_background(self):
        self.assertEqual(self.app.control_reply("REFRESH\n"), "OK")
        self.app.refresh_once.assert_called_once()

    def test_action_logged(self):
        n = len(pc.LOG)
        line = 'ACTION {"card": "6", "id": "x", "args": [1]}'
        self.assertEqual(self.app.control_reply(line), "OK")
        self.assertIn('"6"', pc.LOG[-1] if len(pc.LOG) > n else "")
        self.assertEqual(self.app.control_reply("ACTION not-json"), "OK")


if __name__ == "__main__":
    unittest.main()
