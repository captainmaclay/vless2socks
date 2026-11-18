"""Host side of MOD_CARDS (MODS_CONTRACT.md Stage 3-4) in a real sandboxed VlessApp: a push of a mod is drawn (names,
badges from the mod, node part by host code), a stale section stays as cached with a hint and "▶", actions go to the
mod as ACTION (started when down), selection / bulk / reorder are per mod, events and refreshes reach live mods only.

Nothing is sent to a real port: mod_host.send_control / open_mod / ensure_running are recorders."""

from __future__ import annotations

import json
import shutil
import socket
import sys
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mod_cards  # noqa: E402
import mod_host  # noqa: E402
import proxy_groups  # noqa: E402
import settings_manager  # noqa: E402
from tests.ui_sandbox import Sandbox  # noqa: E402

NODE_PORT = 31080          # sample instance 0 ("System Proxy", system_proxy flag)
KEY = proxy_groups.PROFILE_CATEGORY_ID


def _act(action_id, *args):
    return {"kind": "mod", "id": action_id, "args": list(args)}


def _section(**over):
    def card(pid, logical, name, port, email):
        return {
            "key": str(pid), "order_text": f"{{{logical}}}", "order_action": _act("logical", pid),
            "name": name, "rename_action": _act("rename", pid),
            "node_port": port, "node_label": "SystemProxy", "no_node_text": "не закреплён",
            "badges": [
                {"text": f" 👤 {email} ", "color": "peach", "action": None,
                 "edit": {"value": email, "action": _act("set_email", pid)}},
                {"text": " IP ", "color": "muted", "action": None,
                 "edit": {"value": "", "action": _act("set_manual_ip", pid), "validate": "ip"}},
            ],
            "buttons": [{"text": "Модное", "short": None, "name": "mod_btn", "enabled": True, "style": "control",
                         "action": _act("hello", pid)},
                        {"text": "IP", "short": None, "name": "copy", "enabled": True, "style": "control",
                         "action": {"kind": "host", "cmd": "node.copy_ip", "args": [NODE_PORT]}}],
            "select": str(pid),
            "context_action": _act("context_menu", pid),
        }
    sec = {
        "key": KEY, "icon": "🧩", "name": "Профили из мода", "count_text": "(2)",
        "button": {"text": "+ Профиль", "short": None, "name": "create", "enabled": True, "style": "accent",
                   "action": _act("create")},
        "hint": None,
        "cards": [card(5, 1, "ModFive", NODE_PORT, "five@mod.test"), card(6, 2, "ModSix", None, "six@mod.test")],
        "topology": {"label": "Vendor C"},
        "reorder_action": _act("reorder"),
        "bulk_actions": [
            {"text": "⬆ GUI", "short": None, "name": "bulk_gui", "enabled": True, "style": "control",
             "action": _act("bulk_update_wsl_gui"), "min_selected": 1},
            {"text": "🗑", "short": None, "name": "bulk_del", "enabled": True, "style": "control",
             "action": _act("bulk_delete"), "min_selected": 2}],
    }
    sec.update(over)
    return sec


def _payload(rev: int = 1, **over) -> str:
    return json.dumps({"api": 2, "mod": "profiles", "rev": rev, "lang": "ru", "section": _section(**over)},
                      ensure_ascii=False)


class ModCardsGui(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(mod_host.runtime_root(), ignore_errors=True)
        import gui
        cls.gui = gui
        cls.sent: list = []
        cls.reply = "OK"
        cls.ensure = mock.Mock(return_value=False)
        cls.gui_patches = [
            mock.patch.object(gui.mod_host, "send_control",
                              lambda m, cmd, timeout=1.0: cls.sent.append(cmd) or cls.answer(cmd)),
            mock.patch.object(gui.mod_host, "open_mod", lambda m, *a, **k: "recorded"),
            mock.patch.object(gui.mod_host, "ensure_running", cls.ensure),
        ]
        for p in cls.gui_patches:
            p.start()
        # the start-up call of ensure_running (MOD_SERVICE_START_MS later) must not land inside a test
        with mock.patch.object(gui.VlessApp, "_start_mods", lambda self: None):
            cls.sb = Sandbox(language="ru", count=3, settings={"profiles_console_autostart": False})
        cls.app = cls.sb.app
        cls.app.attributes("-alpha", 0.0)
        cls.app.geometry("1100x800-3000-3000")          # off-screen, never over the user's windows
        cls.sb.settle()

    @classmethod
    def answer(cls, cmd):
        return cls.reply

    @classmethod
    def tearDownClass(cls):
        cls.sb.close()
        for p in reversed(cls.gui_patches):
            p.stop()
        shutil.rmtree(mod_host.runtime_root(), ignore_errors=True)

    def setUp(self):
        type(self).reply = "OK"
        self.ensure.reset_mock()
        self.ensure.side_effect = None
        self.ensure.return_value = False
        self.app.nav_notebook.select(self.app.overview_frame)
        self.app.set_overview_view_mode("list")
        self.app._mod_cards_store().forget("profiles")
        self.app._selected_mod = {}
        self.app.refresh_overview()
        self.sb.settle()
        self.sent.clear()

    def push(self, rev=1, **over):
        reply = json.loads(self.app._ipc_on_command("MOD_CARDS", ["profiles", _payload(rev, **over)]))
        self.assertEqual(reply, {"ok": True})
        self.sb.settle()

    def texts(self):
        self.app.update_idletasks()
        return self.app.overview_view.texts()

    def card(self, index=0):
        return self.app._mod_cards_store().live("profiles")["section"]["cards"][index]

    def wait_sent(self, count=1):
        for _ in range(300):
            if len(self.sent) >= count:
                return
            time.sleep(0.01)

    def action(self, line):
        verb, body = line.split(" ", 1)
        self.assertEqual(verb, "ACTION")
        return json.loads(body)

    def stale(self, store):
        base = time.monotonic()
        return mock.patch.object(store, "_clock", lambda: base + mod_cards.LIVE_SECONDS + 1)

    def test_no_section_without_a_push_or_cache(self):
        self.assertNotIn("Профили из мода", self.texts())
        self.assertFalse(any(k[:1] == ("mod",) for k in self.app.overview_view.card_slots if isinstance(k, tuple)))

    def test_section_is_drawn_with_the_node_part_of_the_host(self):
        self.push()
        texts = self.texts()
        for text in ("ModFive", "ModSix", " 👤 five@mod.test ", "Профили из мода", "(2)", "SystemProxy: не закреплён"):
            self.assertIn(text, texts)
        self.assertIn(("mod", "profiles", "5"), self.app.overview_view.card_slots)
        model = self.app._mod_card_model("profiles", self.card())
        part = self.app._node_card_part(NODE_PORT, "SystemProxy", "не закреплён")
        for field in ("dot", "ports", "geo", "geo_fg", "globe", "bridge", "bridge_text"):
            self.assertEqual(getattr(model, field), part[field], field)
        self.assertEqual(model.badges[0][1], self.sb.gui.C["peach"])
        self.assertIn(0, model.badge_edits)
        self.assertEqual(self.app._mod_section_count(KEY), 2)

    def test_mod_actions_are_sent_with_what_the_host_appends(self):
        self.push()
        model = self.app._mod_card_model("profiles", self.card())
        model.buttons[0].command()
        self.wait_sent(2)
        self.assertEqual(self.action(self.sent[1]), {"card": "5", "id": "hello", "args": [5]})
        self.sent.clear()
        self.assertTrue(model.badge_edits[0][1]("new@mod.test", False))
        self.wait_sent(2)
        self.assertEqual(self.action(self.sent[1])["args"], [5, "new@mod.test"])
        self.sent.clear()
        self.app._open_card_context_menu(("mod", "profiles", "5"), 11, 22)
        self.wait_sent(2)
        self.assertEqual(self.action(self.sent[1]), {"card": "5", "id": "context_menu", "args": [5, 11, 22]})

    def test_host_actions_run_here(self):
        self.push()
        model = self.app._mod_card_model("profiles", self.card())
        with mock.patch.object(self.app, "copy_proxy_ip") as copy:
            model.buttons[1].command()
        self.assertIs(copy.call_args[0][0], self.app._node_by_port(NODE_PORT))
        with mock.patch.object(self.app, "set_overview_view_mode") as view:
            self.app._mod_host_action("view.section", [KEY])
        view.assert_called_once_with(proxy_groups.group_view_mode(KEY))
        with mock.patch.object(self.app, "_jump_to_instance") as jump:
            self.app._mod_host_action("node.show", [NODE_PORT])
        jump.assert_called_once()
        self.assertEqual(self.sent, [])

    def test_refused_actions_never_raise_into_tk(self):
        self.assertTrue(self.app._mod_card_action("profiles", "5", {"kind": "host", "cmd": "os.system", "args": []}))
        self.assertTrue(self.app._mod_card_action("profiles", "5", {"kind": "host", "cmd": "sp.chrome", "args": [5]}))
        self.assertEqual(self.sent, [])

    def test_push_with_an_sp_command_is_refused(self):
        bad = {"text": "x", "short": None, "name": "x", "enabled": True, "style": "control",
               "action": {"kind": "host", "cmd": "sp.create", "args": []}}
        reply = json.loads(self.app._ipc_on_command("MOD_CARDS", ["profiles", _payload(button=bad)]))
        self.assertFalse(reply["ok"])

    def test_validate_ip(self):
        self.push()
        edit = self.card()["badges"][1]["edit"]
        with mock.patch.object(self.sb.gui.messagebox, "showerror") as err:
            self.assertFalse(self.app._mod_badge_edit("profiles", "5", edit, "not an ip", False))
            err.assert_called_once()
            self.assertTrue(self.app._mod_badge_edit("profiles", "5", edit, "not an ip", True))       # blur: cancelled
            err.assert_called_once()
        time.sleep(0.05)
        self.assertEqual(self.sent, [])
        self.assertTrue(self.app._mod_badge_edit("profiles", "5", edit, "1.2.3.4", False))
        self.wait_sent(2)
        self.assertEqual(self.action(self.sent[1])["args"], [5, "1.2.3.4"])

    def test_stale_section_stays_with_a_hint_and_the_start_button(self):
        self.push()
        store = self.app._mod_cards_store()
        with self.stale(store):
            self.assertIsNone(store.live("profiles"))
            self.app._mod_watch()
            self.sb.settle()
            texts = self.texts()
            rows = self.app._mod_section_rows(first=True, standalone=False)
        self.assertIn("ModFive", texts)
        self.assertTrue(any("не запущен" in x for x in texts), texts)
        header = rows[0]
        self.assertEqual([b.name for b in header.actions], ["mod_start"])

    def test_cached_section_after_a_restart_without_the_mod(self):
        self.push()
        self.app.__dict__.pop("_mod_cards")
        self.addCleanup(self.app.__dict__.pop, "_mod_cards", None)
        self.app.refresh_overview()
        self.sb.settle()
        self.assertIsNone(self.app._mod_cards_store().live("profiles"))
        self.assertIn("ModFive", self.texts())

    def test_disabled_mod_shows_its_cache_and_no_start_button(self):
        self.push()
        store = self.app._mod_cards_store()
        with self.stale(store), mock.patch.object(self.gui.mod_host, "is_enabled", lambda m, *a: False):
            rows = self.app._mod_section_rows(first=True, standalone=False)
        self.assertEqual(rows[0].actions, [])

    def test_mod_not_installed_has_no_section(self):
        self.push()
        with mock.patch.dict(self.app.__dict__, {"_all_mods": []}):
            self.assertEqual(self.app._mod_section_rows(first=True, standalone=False), [])
            reply = json.loads(self.app._ipc_on_command("MOD_CARDS", ["profiles", _payload()]))
        self.assertEqual(reply["error"], "mod not installed")

    def test_topology_stage_from_the_section(self):
        self.push()
        with mock.patch.object(self.app, "_topology_cache", {}, create=True):
            self.app.refresh_overview()
            self.sb.settle()
        self.assertTrue(any("Vendor C" in x for x in self.texts()))

    def test_selection_and_bulk_actions(self):
        self.push()
        self.assertEqual(self.app._mod_bulk_buttons(), [])
        self.app._on_mod_selected("profiles", "6", True)
        buttons = self.app._mod_bulk_buttons()
        self.assertEqual([(m, b["name"], n) for m, b, n in buttons],
                         [("profiles", "bulk_gui", 1), ("profiles", "bulk_del", 1)])
        self.app._on_mod_selected("profiles", "5", True)
        self.assertEqual(self.app.selected_mod_keys("profiles"), ["5", "6"])     # display order
        self.app._mod_section_action("profiles", self.app._mod_bulk_buttons()[1][1]["action"],
                                     self.app.selected_mod_keys("profiles"))
        self.wait_sent(2)
        self.assertEqual(self.action(self.sent[1]), {"card": None, "id": "bulk_delete", "args": ["5", "6"]})

    def test_bulk_button_is_enabled_from_min_selected(self):
        self.push()
        self.app._on_mod_selected("profiles", "6", True)
        self.app._sync_mod_bulk_buttons()
        btns = self.app.mod_bulk_btns
        self.assertEqual(str(btns[("profiles", "bulk_del")]["state"]), tk.DISABLED)
        self.assertEqual(str(btns[("profiles", "bulk_gui")]["state"]), tk.NORMAL)
        self.app._on_mod_selected("profiles", "5", True)
        self.app._sync_mod_bulk_buttons()
        self.assertEqual(str(self.app.mod_bulk_btns[("profiles", "bulk_del")]["state"]), tk.NORMAL)

    def test_reorder_goes_to_the_mod_and_turns_sort_default_off(self):
        self.push()
        settings_manager.set_setting("sort_default", True)
        self.app.on_card_reorder([("mod", "profiles", "6"), ("mod", "profiles", "5")])
        self.wait_sent(2)
        self.assertEqual(self.action(self.sent[1]), {"card": None, "id": "reorder", "args": ["6", "5"]})
        self.assertFalse(self.app._sort_default())

    def test_host_change_sends_refresh_debounced(self):
        self.push()
        for _ in range(3):
            self.app._refresh_views()
        deadline = time.time() + 2
        while time.time() < deadline and "REFRESH" not in self.sent:
            self.sb.settle(2)
        time.sleep(0.1)
        self.assertEqual(self.sent.count("REFRESH"), 1)

    def test_no_refresh_nor_event_while_mod_not_live(self):
        self.app._refresh_views()
        self.app._mod_event("backup_restored", {})
        time.sleep(0.4)
        self.sb.settle()
        self.assertEqual(self.sent, [])

    def test_event_reaches_a_live_mod(self):
        self.push()
        self.app._mod_event("backup_restored", {})
        self.wait_sent()
        self.assertEqual(self.sent, ["EVENT backup_restored {}"])

    def test_action_starts_a_mod_that_is_down(self):
        self.push()
        type(self).reply = None

        def started(m, *a, **k):
            type(self).reply = "OK"
            return True
        self.ensure.side_effect = started
        self.app._mod_card_action("profiles", "5", _act("hello", 5))
        self.wait_sent(2)
        self.assertEqual([c.split(" ")[0] for c in self.sent], ["PING", "ACTION"])
        self.ensure.assert_called_once()

    def join_delivery(self):
        for th in threading.enumerate():
            if th.name == "ModControl-profiles":
                th.join(5)

    def test_action_to_a_busy_mod_is_not_sent_twice(self):
        self.push()
        with mock.patch.object(type(self), "answer", classmethod(lambda c, cmd: "OK" if cmd == "PING" else None)):
            self.app._mod_card_action("profiles", "5", _act("hello", 5))
            self.wait_sent(2)
            self.join_delivery()
        self.assertEqual([c.split(" ")[0] for c in self.sent], ["PING", "ACTION"])
        self.ensure.assert_not_called()

    def test_action_is_sent_once_when_the_mod_only_answers_after_a_ping_timeout(self):
        self.push()
        type(self).reply = None                         # PING and ACTION time out, ensure_running then sees it alive
        self.ensure.return_value = True
        self.app._mod_card_action("profiles", "5", _act("hello", 5))
        self.wait_sent(2)
        self.join_delivery()
        self.assertEqual([c.split(" ")[0] for c in self.sent], ["PING", "ACTION"])
        self.ensure.assert_called_once()

    def test_mod_that_cannot_be_started_is_reported(self):
        self.push()
        type(self).reply = None
        with mock.patch.object(self.app, "_tray_notify") as notify:
            self.app._mod_card_action("profiles", "5", _act("hello", 5))
            for _ in range(300):
                if notify.called:
                    break
                time.sleep(0.01)
        self.assertIn("не отвечает", notify.call_args[0][0])

    def test_disabled_mod_gets_no_action(self):
        self.push()
        with mock.patch.object(self.gui.mod_host, "is_enabled", lambda m, *a: False), \
                mock.patch.object(self.app, "_tray_notify") as notify:
            self.app._mod_card_action("profiles", "5", _act("hello", 5))
        time.sleep(0.05)
        self.assertEqual(self.sent, [])
        notify.assert_called_once()

    def test_bad_push_is_refused(self):
        reply = json.loads(self.app._ipc_on_command("MOD_CARDS", ["profiles", "{not json"]))
        self.assertFalse(reply["ok"])
        reply = json.loads(self.app._ipc_on_command("MOD_CARDS", ["other", _payload()]))
        self.assertFalse(reply["ok"])                             # "mod" must equal the sender's id
        self.assertIsNone(self.app._mod_cards_store().live("profiles"))

    # ── start of the mods, tray, page, events of the host ──
    def fake_mod(self, **over):
        data = dict(id="demo", api=2, version="1", name={"en": "Demo"}, description={}, icon="x", entry="main.py",
                    control_port=None, autostart_setting=None, dir=Path("."))
        data.update(over)
        return mod_host.ModManifest(**data)

    def test_start_mods(self):
        shown = self.fake_mod(id="shown", autostart_setting="auto_on", service=True)
        off = self.fake_mod(id="off", autostart_setting="auto_off")
        service = self.fake_mod(id="svc", autostart_setting="auto_off", service=True)
        settings_manager.set_setting("auto_on", True)
        settings_manager.set_setting("auto_off", False)
        later = []
        with mock.patch.dict(self.app.__dict__, {"_mods": [shown, off, service]}), \
                mock.patch("host_web.launch.wants_web", return_value=False), \
                mock.patch.object(self.app, "after", lambda ms, fn: later.append((ms, fn))), \
                mock.patch.object(self.app, "open_mod") as opened, \
                mock.patch.object(self.app, "_start_service_mod") as started:
            self.app._start_mods()
            self.assertEqual([ms for ms, _fn in later], [self.app.MOD_SERVICE_START_MS] * 2)
            for _ms, fn in later:
                fn()
        opened.assert_called_once_with("shown")
        started.assert_called_once_with(service)

    def test_service_mod_is_started_off_the_tk_thread(self):
        thread = []
        self.ensure.side_effect = lambda m, *a, **k: thread.append(threading.current_thread()) or True
        self.app._start_service_mod(self.fake_mod(service=True))
        for _ in range(300):
            if thread:
                break
            self.app.update()
            time.sleep(0.01)
        self.assertTrue(thread)
        self.assertIsNot(thread[0], threading.main_thread())

    def test_tray_submenu_has_an_item_per_enabled_mod(self):
        if not self.gui.HAS_TRAY and "pystray" not in sys.modules:
            self.skipTest("no pystray")
        with mock.patch.dict(self.app.__dict__, {"_mods": [self.fake_mod(id="one"), self.fake_mod(id="two")]}):
            items = self.app._tray_mod_items()
        self.assertEqual(len(items), 2)
        self.assertEqual(self.app._tray_open_mod("x").__code__.co_argcount, 2)      # what pystray accepts

    def test_open_profiles_console_is_an_alias(self):
        with mock.patch.object(self.app, "open_mod") as opened:
            self.app.open_profiles_console()
        opened.assert_called_once_with("profiles")

    def test_autostart_checkbox_on_the_mod_page(self):
        frame = tk.Frame(self.app)
        self.addCleanup(frame.destroy)
        m = self.fake_mod(autostart_setting="demo_auto")
        settings_manager.set_setting("demo_auto", True)
        self.app._build_mod_page(frame, m, "ru")

        def walk(w):
            for c in w.winfo_children():
                yield c
                yield from walk(c)
        box = next(w for w in walk(frame) if isinstance(w, tk.Checkbutton))
        self.assertIn("Открывать", box["text"])
        box.invoke()
        self.assertFalse(settings_manager.get_setting("demo_auto", True))

    def test_mod_page_without_the_setting_has_no_checkbox(self):
        frame = tk.Frame(self.app)
        self.addCleanup(frame.destroy)
        self.app._build_mod_page(frame, self.fake_mod(), "ru")
        self.assertFalse(any(isinstance(w, tk.Checkbutton) for b in frame.winfo_children() for w in b.winfo_children()))

    def test_restart_services_is_busy_then_tells_the_live_mods(self):
        self.push()
        release = threading.Event()
        self.addCleanup(release.set)
        with mock.patch.object(self.sb.gui, "RestartHUDWindow"), \
                mock.patch.object(self.sb.gui, "restart_wsl", lambda: (release.wait(5), "ok")):
            self.app.execute_restart_services(only="wsl")
            self.assertTrue(self.app._restart_services_busy)
            release.set()
            deadline = time.time() + 5
            while time.time() < deadline and not any(c.startswith("EVENT") for c in self.sent):
                self.sb.settle(2)
        self.assertFalse(self.app._restart_services_busy)
        self.assertIn('EVENT services_restarted {"which": ["wsl"]}', self.sent)


class IpcLongLine(unittest.TestCase):
    """The IPC server reads a whole MOD_CARDS line (spaces kept, up to 256 KB) on a free test port."""

    def test_mod_cards_line_reaches_on_command_whole(self):
        from vless2socks import ipc_server
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        got = {}
        server = ipc_server.SingleInstanceIpcServer(port=port, on_command=lambda n, a: got.update(n=n, a=a) or '{"ok": true}')
        self.assertTrue(server.start())
        try:
            payload = json.dumps({"x": "a b " * 50000})               # ~200 KB with spaces
            reply = ipc_server.send_ipc_request(f"MOD_CARDS profiles {payload}", port=port, timeout=5)
        finally:
            server.stop()
        self.assertEqual(reply, '{"ok": true}')
        self.assertEqual(got["n"], "MOD_CARDS")
        self.assertEqual(got["a"], ["profiles", payload])


if __name__ == "__main__":
    unittest.main()
