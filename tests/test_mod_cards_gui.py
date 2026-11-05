"""Host side of MOD_CARDS (MODS_CONTRACT.md Stage 3) in a real sandboxed VlessApp: a push of the profiles mod
replaces the built-in SystemProfile cards (names, badges from the mod; node part drawn by the same host code),
host changes send REFRESH to the mod, and a stale push falls back to the built-in rows.

Nothing is sent to a real port: mod_host.send_control / open_mod are recorders."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mod_cards  # noqa: E402
import system_profiles as sp  # noqa: E402
from tests.ui_sandbox import Sandbox, sample_instances  # noqa: E402

NODE_PORT = 31080          # sample instance 0 ("System Proxy", system_proxy flag)


def _payload(rev: int = 1) -> str:
    def card(pid, logical, name, port, email):
        return {
            "key": str(pid), "order_text": f"{{{logical}}}",
            "order_action": {"kind": "host", "cmd": "sp.logical", "args": [pid]},
            "name": name, "rename_action": {"kind": "host", "cmd": "sp.rename", "args": [pid]},
            "node_port": port, "node_label": "SystemProxy", "no_node_text": "не закреплён",
            "badges": [
                {"text": f" 👤 {email} ", "color": "peach", "action": None,
                 "edit": {"value": email, "action": {"kind": "host", "cmd": "sp.set_email", "args": [pid]}}},
                {"text": " CLI – ", "color": "muted", "action": None, "edit": None},
            ],
            "buttons": [{"text": "Модное", "short": None, "name": "mod_btn", "enabled": True, "style": "control",
                         "action": {"kind": "mod", "id": "hello", "args": [pid]}}],
            "select": str(pid),
            "context_action": {"kind": "host", "cmd": "sp.context_menu", "args": [pid]},
        }
    return json.dumps({
        "api": 1, "mod": "profiles", "rev": rev, "lang": "ru",
        "section": {
            "key": "system_profile_category", "icon": "🧩", "name": "Профили из мода", "count_text": "(2)",
            "button": {"text": "+ Профиль", "short": None, "name": "sp_create", "enabled": True, "style": "accent",
                       "action": {"kind": "host", "cmd": "sp.create", "args": []}},
            "hint": None,
            "cards": [card(5, 1, "ModFive", NODE_PORT, "five@mod.test"),
                      card(6, 2, "ModSix", None, "six@mod.test")],
        },
    }, ensure_ascii=False)


class ModCardsGui(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="v2s_modcards_"))
        cls.patches = [
            mock.patch.object(sp, "STORE_FILE", cls.tmp / "system_profiles.json"),
            mock.patch.object(sp, "SHORTCUT_DIRS", (cls.tmp / "Desktop", cls.tmp / "ink")),
            mock.patch.object(sp, "CLI_BAT_DIR", cls.tmp / "Proxy"),
            mock.patch.object(sp, "GUI_VBS_DIR", cls.tmp / "herdrCenter"),
        ]
        for p in cls.patches:
            p.start()
        d = sp.empty()
        sp.create(d, pid=5, logical=1)
        sp.create(d, pid=6, logical=2)
        sp.pin(d, 5, NODE_PORT, sample_instances(3))
        sp.save(d)
        import gui
        cls.sent: list = []
        cls.gui_patches = [
            mock.patch.object(gui.mod_host, "send_control", lambda m, cmd, timeout=1.0: cls.sent.append(cmd) or "OK"),
            mock.patch.object(gui.mod_host, "open_mod", lambda m, *a, **k: "recorded"),
        ]
        for p in cls.gui_patches:
            p.start()
        cls.sb = Sandbox(language="ru", count=3, settings={"profiles_console_autostart": False})
        cls.app = cls.sb.app
        cls.app.attributes("-alpha", 0.0)
        cls.app.geometry("1100x800-3000-3000")          # off-screen, never over the user's windows
        cls.sb.settle()

    @classmethod
    def tearDownClass(cls):
        cls.sb.close()
        for p in reversed(cls.gui_patches + cls.patches):
            p.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.app.nav_notebook.select(self.app.overview_frame)
        self.app.set_overview_view_mode("list")
        self.app._mod_cards_store().forget("profiles")
        self.app.refresh_overview()
        self.sb.settle()
        self.sent.clear()

    def push(self, rev=1):
        reply = json.loads(self.app._ipc_on_command("MOD_CARDS", ["profiles", _payload(rev)]))
        self.assertEqual(reply, {"ok": True})
        self.sb.settle()

    def texts(self):
        self.app.update_idletasks()
        return self.app.overview_view.texts()

    def test_mod_cards_replace_builtin_rows_with_the_same_node_part(self):
        self.assertIn("Profile-5", self.texts())               # built-in rows before any push
        self.push()
        texts = self.texts()
        for text in ("ModFive", "ModSix", " 👤 five@mod.test ", "Профили из мода", "(2)",
                     "SystemProxy: не закреплён"):
            self.assertIn(text, texts)
        self.assertNotIn("Profile-5", texts)
        view = self.app.overview_view
        self.assertIn(("system_profile", 5), view.card_slots)  # built-in keys kept
        card = self.app._mod_cards_live("profiles")["section"]["cards"][0]
        mod_model = self.app._mod_card_model("profiles", card)
        legacy = self.app._sp_card_model(sp.get(self.app.system_profiles_data, 5))
        for field in ("key", "dot", "ports", "geo", "geo_fg", "globe", "bridge", "bridge_text"):
            self.assertEqual(getattr(mod_model, field), getattr(legacy, field), field)
        self.assertEqual(mod_model.on_geo_click is None, legacy.on_geo_click is None)
        self.assertEqual(mod_model.badges[0][1], self.gui_c("peach"))
        self.assertEqual(mod_model.badges[1][1], self.gui_c("muted"))
        self.assertIn(0, mod_model.badge_edits)

    def gui_c(self, name):
        return self.sb.gui.C[name]

    def test_host_and_mod_actions(self):
        self.push()
        card = self.app._mod_cards_live("profiles")["section"]["cards"][0]
        model = self.app._mod_card_model("profiles", card)
        with mock.patch.object(self.app, "_sp_set_email", return_value=False) as setter:
            self.assertFalse(model.badge_edits[0][1]("new@mod.test", False))
        setter.assert_called_once_with(5, "new@mod.test", False)
        with mock.patch.object(self.app, "_open_sp_context_menu") as menu:
            self.app._open_card_context_menu(("system_profile", 5), 11, 22)
        menu.assert_called_once_with(5, 11, 22)
        model.buttons[0].command()                                # kind "mod": ACTION in the background
        for _ in range(100):
            if self.sent:
                break
            time.sleep(0.01)
        self.assertEqual(len(self.sent), 1)
        verb, body = self.sent[0].split(" ", 1)
        self.assertEqual((verb, json.loads(body)), ("ACTION", {"card": "5", "id": "hello", "args": [5]}))
        # not whitelisted: logged, never raised
        self.assertTrue(self.app._mod_card_action("profiles", "5", {"kind": "host", "cmd": "os.system", "args": []}))

    def test_host_change_sends_refresh_debounced(self):
        self.push()
        for _ in range(3):
            self.app._sp_refresh_views()
        deadline = time.time() + 2
        while time.time() < deadline and "REFRESH" not in self.sent:
            self.sb.settle(2)
        time.sleep(0.1)
        self.assertEqual(self.sent.count("REFRESH"), 1)

    def test_no_refresh_while_mod_not_live(self):
        self.app._sp_refresh_views()
        time.sleep(0.4)
        self.sb.settle()
        self.assertNotIn("REFRESH", self.sent)

    def test_stale_push_falls_back_to_builtin_rows(self):
        self.push()
        self.assertIn("ModFive", self.texts())
        store = self.app._mod_cards_store()
        base = time.monotonic()
        with mock.patch.object(store, "_clock", lambda: base + mod_cards.LIVE_SECONDS + 1):
            self.assertIsNone(self.app._mod_cards_live("profiles"))
            self.app._mod_cards_watch()
            self.sb.settle()
            texts = self.texts()
        self.assertIn("Profile-5", texts)
        self.assertNotIn("ModFive", texts)

    def test_bad_push_is_refused(self):
        reply = json.loads(self.app._ipc_on_command("MOD_CARDS", ["profiles", "{not json"]))
        self.assertFalse(reply["ok"])
        reply = json.loads(self.app._ipc_on_command("MOD_CARDS", ["other", _payload()]))
        self.assertFalse(reply["ok"])                             # "mod" must equal the sender's id
        self.assertIsNone(self.app._mod_cards_live("profiles"))


class IpcLongLine(unittest.TestCase):
    """The IPC server reads a whole MOD_CARDS line (spaces kept, up to 256 KB) on a free test port."""

    def test_mod_cards_line_reaches_on_command_whole(self):
        import socket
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
