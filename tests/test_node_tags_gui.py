"""Node tags in a real sandboxed VlessApp (MODS_STAGE4_PLAN.md 5.0, risk 5.E.1): a protected node keeps its flag and
port and cannot be deleted, its label, badges, "…" links and menu items come from the mod, and the cached tags keep
protecting it after a restart without the mod. Nothing is sent to a real port."""

from __future__ import annotations

import json
import shutil
import sys
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mod_host  # noqa: E402
import mod_nodes  # noqa: E402
from tests.ui_sandbox import Sandbox  # noqa: E402

PINNED = 31080          # sample instance 0 (system_proxy)
FREE = 31082            # sample instance 2 (no flags)
REASON = "Узел закреплён за SystemProfile {6} · Profile-6"


def _tags(nodes=None, **over) -> str:
    entry = {"label": "SystemProfile {6} · Profile-6: a@b.c", "label_color": "peach",
             "badges": [{"text": " 🧩 SystemProfile {6} ", "color": "yellow"}, {"text": " 👤 a@b.c ", "color": "peach"}],
             "links": [["Профиль", "Profile-6"]], "protected": REASON, "keep_fresh": True,
             "menu": [{"text": "Открыть профиль", "action": {"kind": "host", "cmd": "view.section", "args": ["sys:profile"]}},
                      {"text": "Открепить профиль", "action": {"kind": "mod", "id": "unpin", "args": [6]}}]}
    data = {"api": 2, "mod": "profiles", "rev": 1, "complete": True,
            "nodes": {str(PINNED): entry} if nodes is None else nodes,
            "default": {"when": "system_proxy", "label": "SystemProxy · не привязан", "label_color": "muted",
                        "menu": [{"text": "Привязать…", "action": {"kind": "mod", "id": "node_menu", "args": []}}]}}
    data.update(over)
    return json.dumps(data, ensure_ascii=False)


class NodeTagsGui(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(mod_host.runtime_root(), ignore_errors=True)
        import gui
        cls.sent: list = []
        cls.patches = [mock.patch.object(gui.mod_host, "send_control",
                                         lambda m, cmd, timeout=1.0: cls.sent.append(cmd) or "OK")]
        for p in cls.patches:
            p.start()
        cls.sb = Sandbox(language="ru", count=3, settings={"profiles_console_autostart": False})
        cls.app = cls.sb.app
        cls.app.attributes("-alpha", 0.0)
        cls.app.geometry("1100x800-3000-3000")          # off-screen, never over the user's windows
        cls.sb.settle()

    @classmethod
    def tearDownClass(cls):
        cls.sb.close()
        for p in reversed(cls.patches):
            p.stop()
        shutil.rmtree(mod_host.runtime_root(), ignore_errors=True)

    def setUp(self):
        self.app._node_tags_store().forget("profiles")
        self.app.nav_notebook.select(self.app.overview_frame)
        self.app.set_overview_view_mode("list")
        self.sent.clear()
        self.node = self.app._node_by_port(PINNED)
        self.free = self.app._node_by_port(FREE)

    def push(self, raw=None):
        reply = json.loads(self.app._ipc_on_command("MOD_NODE_TAGS", ["profiles", raw or _tags()]))
        self.assertEqual(reply, {"ok": True})
        self.sb.settle()

    def restart_without_the_mod(self):
        self.app.__dict__.pop("_node_tags")

    def test_node_without_tags_is_free(self):
        self.assertEqual(self.app._node_lock_reason(self.node), "")
        self.assertEqual(self.app._node_tag_label(self.node)[0], "")

    def test_protected_node_keeps_its_flag(self):
        self.push()
        self.assertEqual(self.app._node_lock_reason(self.node), REASON)
        with mock.patch.object(self.sb.gui.messagebox, "showerror") as err:
            self.node.set_system_proxy(False)
        err.assert_called_once()
        self.assertEqual(err.call_args[0][1], REASON)
        self.assertTrue(self.node.is_system_proxy())

    def test_protected_node_cannot_be_deleted(self):
        self.push()
        count = len(self.app.instances)
        with mock.patch.object(self.sb.gui.messagebox, "showerror") as err:
            self.assertFalse(self.app.delete_proxies_flow([self.node]))
        self.assertIn(REASON, err.call_args[0][1])
        self.assertEqual(len(self.app.instances), count)

    def test_new_link_of_a_protected_node_is_asked_about(self):
        self.push()
        self.node.cfg["url"] = "vless://old"
        self.addCleanup(self.node.cfg.__setitem__, "url", "")
        with mock.patch.object(self.sb.gui.messagebox, "askyesno", return_value=False) as ask:
            self.assertFalse(self.node._confirm_pinned_url_change("vless://new"))
        self.assertIn(REASON, ask.call_args[0][1])
        self.assertEqual(ask.call_args[0][0], "Защищённый узел")

    def test_route_lock_disables_the_tab_fields(self):
        self.node.host_entry, self.node.port_entry = tk.Entry(self.app), tk.Entry(self.app)
        self.addCleanup(setattr, self.node, "host_entry", None)
        self.addCleanup(setattr, self.node, "port_entry", None)
        self.node.port_entry.insert(0, "9999")
        self.push()
        self.node.refresh_route_lock()
        self.assertEqual(str(self.node.port_entry["state"]), tk.DISABLED)
        self.assertEqual(self.node.port_entry.get(), str(PINNED))

    def test_label_on_the_tab_and_card_and_the_badges(self):
        self.push()
        text, color = self.app._node_tag_label(self.node)
        self.assertEqual(text, "SystemProfile {6} · Profile-6: a@b.c")
        self.assertEqual(color, self.sb.gui.C["peach"])
        model = self.app._card_model(self.node, 0, None)
        self.assertIn(text, model.ports)
        badges = [b[0] for b in model.badges]
        self.assertIn(" 🧩 SystemProfile {6} ", badges)
        self.assertIn(" 👤 a@b.c ", badges)

    def test_default_entry_for_a_flagged_node_without_its_own(self):
        self.push(_tags(nodes={}))
        self.assertEqual(self.app._node_tag_label(self.node)[0], "SystemProxy · не привязан")
        self.assertEqual(self.app._node_lock_reason(self.node), "")
        self.assertEqual(self.app._node_tag_label(self.free)[0], "")

    def test_links_in_the_service_names_menu(self):
        self.push()
        self.assertIn(("Профиль", "Profile-6"), self.app.service_name_lines(self.node))

    def test_menu_items_get_port_and_pointer(self):
        self.push()
        menu = tk.Menu(self.app, tearoff=0)
        self.addCleanup(menu.destroy)
        self.app._add_node_tag_menu(menu, self.node, 11, 22)
        self.assertEqual(menu.type(0), "separator")
        self.assertEqual(menu.entrycget(2, "label"), "Открепить профиль")
        menu.invoke(2)
        for _ in range(300):
            if len(self.sent) >= 2:                     # PING first, then the action
                break
            time.sleep(0.01)
        verb, body = self.sent[1].split(" ", 1)
        self.assertEqual((verb, json.loads(body)),
                         ("ACTION", {"card": None, "id": "unpin", "args": [6, PINNED, 11, 22]}))
        with mock.patch.object(self.app, "set_overview_view_mode") as view:
            menu.invoke(1)
        view.assert_called_once()

    def test_node_without_menu_items_adds_nothing(self):
        self.push()
        menu = tk.Menu(self.app, tearoff=0)
        self.addCleanup(menu.destroy)
        self.app._add_node_tag_menu(menu, self.free, 0, 0)
        self.assertIsNone(menu.index("end"))

    def test_cached_tags_protect_after_a_restart_without_the_mod(self):
        self.push()
        self.restart_without_the_mod()
        self.assertEqual(self.app._node_lock_reason(self.node), REASON)
        self.assertFalse(self.app._node_tags_store().live("profiles"))
        with mock.patch.object(self.sb.gui.messagebox, "showerror"):
            self.assertFalse(self.app.delete_proxies_flow([self.node]))

    def test_mod_not_installed_ignores_the_cache(self):
        self.push()
        self.restart_without_the_mod()
        with mock.patch.dict(self.app.__dict__, {"_all_mods": []}):
            self.assertEqual(self.app._node_lock_reason(self.node), "")
            reply = json.loads(self.app._ipc_on_command("MOD_NODE_TAGS", ["profiles", _tags()]))
            self.app.__dict__.pop("_node_tags")
        self.assertEqual(reply["error"], "mod not installed")

    def test_disabled_mod_keeps_protecting(self):
        self.push()
        self.restart_without_the_mod()
        with mock.patch.object(self.sb.gui.mod_host, "is_enabled", lambda m, *a: False):
            self.assertEqual(self.app._node_lock_reason(self.node), REASON)

    def test_push_without_complete_is_refused_and_tags_stay(self):
        self.push()
        reply = json.loads(self.app._ipc_on_command("MOD_NODE_TAGS", ["profiles", _tags(nodes={}, complete=False)]))
        self.assertFalse(reply["ok"])
        self.assertEqual(self.app._node_lock_reason(self.node), REASON)

    def test_new_complete_set_unpins(self):
        self.push()
        self.push(_tags(nodes={}))
        self.assertEqual(self.app._node_lock_reason(self.node), "")

    def test_keep_fresh_nodes_are_the_running_ones_of_a_live_mod(self):
        self.push()
        self.assertEqual(self.app._tagged_upkeep_nodes(), [])       # stopped
        self.node.running = True
        self.addCleanup(setattr, self.node, "running", False)
        self.assertEqual(self.app._tagged_upkeep_nodes(), [self.node])
        store = self.app._node_tags_store()
        now = time.time()
        with mock.patch.object(store, "_clock", lambda: now + mod_nodes.LIVE_SECONDS + 1):
            self.assertEqual(self.app._tagged_upkeep_nodes(), [])   # upkeep pauses while the mod is down


if __name__ == "__main__":
    unittest.main()
