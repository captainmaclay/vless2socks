"""Mod "profiles" overview cards (mods/profiles/cards.py, MODS_CONTRACT.md Stage 3 - MOD_CARDS):
build_cards from a GET_SYSTEM_PROFILES reply, the console's pusher and its control port (REFRESH, ACTION, IPC, EVENT).
Nothing here talks to the real ports 10198 / 10199: send, clock and IPC are injected."""

import json
import queue
import socket
import threading
import unittest
from unittest import mock

import cards
import i18n
import mod_cards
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
        self.assertEqual((d["api"], d["mod"], d["rev"], d["lang"]), (2, "profiles", 3, "ru"))
        s = d["section"]
        cat = proxy_groups.system_category(proxy_groups.PROFILE_CATEGORY_ID)
        self.assertEqual((s["key"], s["icon"], s["name"], s["count_text"]),
                         (proxy_groups.PROFILE_CATEGORY_ID, cat["icon"], cat["name"], "(3)"))
        self.assertEqual(s["button"]["text"], i18n.TRANSLATIONS["ru"]["sp_btn_create"])
        self.assertEqual(s["button"]["action"], {"kind": "mod", "id": "create", "args": []})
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
        self.assertEqual(c["order_action"], {"kind": "mod", "id": "logical", "args": [1]})
        self.assertEqual(c["name"], "Profile-1")                      # no user name -> service name
        self.assertEqual(by["5"]["name"], "Work")
        self.assertEqual(c["rename_action"]["id"], "rename")
        self.assertEqual((c["node_port"], c["node_label"]), (1015, "SystemProxy"))
        self.assertEqual(c["select"], "1")
        self.assertEqual(c["context_action"], {"kind": "mod", "id": "context_menu", "args": [1]})
        self.assertIsNone(by["5"]["node_port"])
        self.assertEqual(by["5"]["no_node_text"], _ru("sp_not_pinned"))
        self.assertEqual(by["7"]["no_node_text"], f"{_ru('sp_node_missing')} :1307")

    def test_badges(self):
        by = {c["key"]: c for c in _build()["section"]["cards"]}
        b = by["1"]["badges"]
        self.assertEqual([x["text"] for x in b], [" 👤 a@b.c ", " 📍 1.2.3.4 ", " WSL-CLI ✓ ", " CLI ✓ ", " GUI – "])
        self.assertEqual([x["color"] for x in b], ["peach", "text", "green", "green", "muted"])
        self.assertEqual(b[0]["edit"], {"value": "a@b.c", "validate": None,
                                        "action": {"kind": "mod", "id": "set_email", "args": [1]}})
        self.assertEqual((b[1]["edit"]["action"]["id"], b[1]["edit"]["validate"]), ("set_manual_ip", "ip"))
        self.assertEqual(b[2]["action"], {"kind": "mod", "id": "open_component", "args": [1, "wslcli"]})
        self.assertEqual(b[3]["action"]["args"], [1, "cli"])
        self.assertIsNone(b[4]["action"])                             # not installed: no click
        e = by["5"]["badges"]
        self.assertEqual(e[0]["text"], f" 👤 {_ru('sp_not_signed_in')} ")
        self.assertEqual(e[1]["text"], f" 📍 {_ru('sp_manual_ip_none')} ")
        self.assertEqual([x["color"] for x in e], ["muted"] * 5)
        self.assertEqual(by["7"]["badges"][0]["text"], " 👤 me@m.m ")  # manual email wins (shown_email)

    def test_buttons(self):
        by = {c["key"]: c for c in _build()["section"]["cards"]}
        names = [(b["name"], b["text"], b["short"], b["enabled"], b["action"]["id"]) for b in by["1"]["buttons"]]
        self.assertEqual(names, [("sp_sid", "…", None, True, "service_names"),
                                 ("sp_chrome", _ru("btn_chrome"), "◎", True, "chrome"),
                                 ("sp_node", _ru("sp_btn_node"), None, True, "repin")])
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

    def test_section_stage_4_fields(self):
        s = _build()["section"]
        self.assertEqual(s["topology"], {"label": "Vendor C"})
        self.assertEqual(s["reorder_action"], {"kind": "mod", "id": "reorder", "args": []})
        self.assertEqual([(b["action"]["id"], b["min_selected"]) for b in s["bulk_actions"]],
                         [("bulk_update_wsl_gui", 1), ("bulk_delete", 2)])

    def test_no_sp_host_command_left_and_the_host_accepts_the_push(self):
        line = json.dumps(_build(), ensure_ascii=False)
        self.assertNotIn('"sp.', line)
        parsed = mod_cards.parse(line, "profiles")                 # the host's own validator
        self.assertEqual(len(parsed["section"]["cards"]), 3)
        self.assertEqual(parsed["section"]["topology"], {"label": "Vendor C"})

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

    def test_fetch_and_feed_reads_the_store_once_and_asks_the_host_once(self):
        calls = []
        d = {"version": 1, "next_id": 8, "retired": [],
             "profiles": [{k: v for k, v in p.items() if k != "node"} for p in _reply()["profiles"]]}
        rows, live, err = pc.fetch_and_feed(self.p, nodes=lambda: calls.append("NODE_LIST") or [],
                                            load=lambda: calls.append("load") or d)
        self.assertEqual(calls, ["load", "NODE_LIST"])
        self.assertTrue(live)
        self.assertEqual(len(rows), 3)
        self.assertTrue(self.p.step())

    def test_default_send_builds_the_mod_cards_line(self):
        with mock.patch.object(pc, "send_ipc_request", return_value='{"ok": true}') as req:
            self.assertTrue(pc.send_cards('{"a":1}'))
        self.assertEqual(req.call_args[0][0], 'MOD_CARDS profiles {"a":1}')
        with mock.patch.object(pc, "send_ipc_request", return_value=None):
            self.assertFalse(pc.send_cards("{}"))


def _bare_app():
    """control_reply on a bare object: no window."""
    app = pc.ProfilesConsole.__new__(pc.ProfilesConsole)
    app._jobs = queue.SimpleQueue()
    app._quitting = False
    app.refresh_once = mock.Mock()
    app.store = mock.Mock()
    app.dialogs = mock.Mock()
    app.lbl_status = mock.Mock()
    return app


def _run_jobs(app):
    while not app._jobs.empty():
        app._jobs.get()()


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.app = _bare_app()

    def test_old_commands(self):
        self.assertEqual(self.app.control_reply("ping\n"), "OK")
        self.assertEqual(self.app.control_reply("VERSION"), pc.CODE_STAMP)
        self.assertEqual(self.app.control_reply("bogus"), "UNKNOWN")

    def test_show_and_quit_wait_for_the_tk_thread(self):
        self.app.show, self.app.quit = mock.Mock(), mock.Mock()
        self.assertEqual(self.app.control_reply("SHOW"), "OK")
        self.assertEqual(self.app.control_reply("QUIT"), "OK")
        self.app.show.assert_not_called()                       # this is the connection's thread
        _run_jobs(self.app)
        self.app.show.assert_called_once()
        self.app.quit.assert_called_once()

    def test_refresh_fetches_in_background(self):
        self.assertEqual(self.app.control_reply("REFRESH\n"), "OK")
        self.app.refresh_once.assert_called_once()

    def test_action_reaches_the_dialogs_on_the_tk_thread(self):
        line = 'ACTION {"card": "6", "id": "chrome", "args": [6]}'
        self.assertEqual(self.app.control_reply(line), "OK")
        self.app.dialogs.dispatch.assert_not_called()
        _run_jobs(self.app)
        self.app.dialogs.dispatch.assert_called_once_with({"card": "6", "id": "chrome", "args": [6]})

    def test_bad_action_is_logged_only(self):
        self.assertEqual(self.app.control_reply("ACTION not-json"), "OK")
        self.assertEqual(self.app.control_reply("ACTION [1]"), "OK")
        self.assertTrue(self.app._jobs.empty())

    def test_ipc_is_answered_by_the_store_with_the_line_as_it_came(self):
        self.app.store.handle_ipc.return_value = '{"ok": true}'
        self.assertEqual(self.app.control_reply("IPC SP_SET_NAME 3 My%20name\n"), '{"ok": true}')
        self.app.store.handle_ipc.assert_called_once_with("SP_SET_NAME 3 My%20name")

    def test_events(self):
        self.assertEqual(self.app.control_reply("EVENT backup_restored {}"), "OK")
        self.app.refresh_once.assert_called_once()
        self.assertEqual(self.app.control_reply('EVENT services_restarted {"which": ["wsl", "work"]}'), "OK")
        _run_jobs(self.app)
        self.assertIn("wsl, work", self.app.lbl_status.configure.call_args[1]["text"])

    def test_unknown_event_and_bad_json_still_ok(self):
        self.assertEqual(self.app.control_reply("EVENT nobody_knows {}"), "OK")
        self.assertEqual(self.app.control_reply("EVENT backup_restored not-json"), "OK")
        self.assertEqual(self.app.control_reply("EVENT"), "OK")


class ControlServerTest(unittest.TestCase):
    """The real server loop on a free port (never 10198)."""

    def setUp(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        patcher = mock.patch.object(pc, "CONSOLE_PORT", self.port)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = _bare_app()
        self.app._start_server()
        self.addCleanup(self._stop)

    def _stop(self):
        self.app._quitting = True
        self.app._srv.close()

    def _ask(self, line, timeout=5.0):
        with socket.create_connection(("127.0.0.1", self.port), timeout=timeout) as c:
            c.settimeout(timeout)
            c.sendall(f"{line}\n".encode("utf-8"))
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = c.recv(65536)
                if not chunk:
                    break
                buf += chunk
        return buf.decode("utf-8").strip()

    def test_ping_answers_while_a_relayed_line_is_busy(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow(line):
            started.set()
            release.wait(10)
            return '{"ok": true}'
        self.app.store.handle_ipc.side_effect = slow
        got = []
        t = threading.Thread(target=lambda: got.append(self._ask("IPC SP_UNPIN 1", timeout=15)), daemon=True)
        t.start()
        self.assertTrue(started.wait(5))
        self.assertEqual(self._ask("PING", timeout=2), "OK")     # not behind the long line
        release.set()
        t.join(5)
        self.assertEqual(got, ['{"ok": true}'])

    def test_a_reply_bigger_than_a_socket_buffer_arrives_whole(self):
        big = json.dumps({"ok": True, "profiles": ["x" * 1000] * 2000})
        self.app.store.handle_ipc.return_value = big
        self.assertEqual(self._ask("IPC GET_SYSTEM_PROFILES"), big)

    def test_a_crash_in_a_line_answers_unknown_and_the_server_lives(self):
        self.app.store.handle_ipc.side_effect = RuntimeError("boom")
        self.assertEqual(self._ask("IPC GET_SYSTEM_PROFILES"), "UNKNOWN")
        self.assertEqual(self._ask("PING"), "OK")


if __name__ == "__main__":
    unittest.main()
