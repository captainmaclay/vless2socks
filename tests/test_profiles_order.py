"""Profile side of service names and order (SYSTEM_PROFILE_SPEC.md 21, 22), all in mod "profiles": Profile-N, pins
linked by the node's service name, the launch gate, relayed SP_SET_NAME / SP_SET_ORDER, the Пульт профилей window."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ordering
import profiles_console as pc
import service_names
import settings_manager
import store as store_mod
import system_profiles as sp
from tests import helpers
from tests.gui_base import _Base


def node(port, sid="", system=True):
    return {"listen": f"127.0.0.1:{port}", "port": port, "system_proxy": system, "name": f"n{port}", "sid": sid}


class ProfileSid(unittest.TestCase):
    def test_profile_sid(self):
        self.assertEqual(sp.profile_sid({"id": 3}), "Profile-3")
        self.assertEqual(sp.PROFILE_PREFIX, "Profile-")


class IpcNameOrder(unittest.TestCase):
    """Commands the host relays to the mod (store.handle_ipc)."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="vless_ipc_order_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        p = mock.patch.object(sp, "STORE_FILE", tmp / "system_profiles.json")
        p.start()
        self.addCleanup(p.stop)
        d = sp.empty()
        sp.create(d, pid=5, logical=1)
        sp.pin(d, 5, 1019, [node(1019)])
        sp.create(d, pid=6, logical=2)
        sp.save(d)
        self.host = mock.MagicMock()
        self.host.node_list.return_value = [node(1019, "Proxy-5")]
        self.store = store_mod.Store(self.host, running=lambda pid: [])

    def command(self, *parts):
        return json.loads(self.store.handle_ipc(" ".join(parts)))

    def test_set_name_keeps_the_service_name(self):
        import urllib.parse
        r = self.command("SP_SET_NAME", "5", urllib.parse.quote("Рабочий профиль"))
        self.assertTrue(r["ok"])
        self.assertEqual(sp.get(sp.load(), 5)["name"], "Рабочий профиль")
        self.assertEqual(r["profile"]["id"], 5)
        self.assertTrue(self.command("SP_SET_NAME", "5")["ok"])             # empty: Profile-5 is shown again
        self.assertEqual(sp.get(sp.load(), 5)["name"], "")

    def test_set_order(self):
        self.assertTrue(self.command("SP_SET_ORDER", "6,5")["ok"])
        self.assertEqual([p["id"] for p in sp.display_ordered(sp.load(), False)], [6, 5])
        self.assertFalse(self.command("SP_SET_ORDER", "6,x")["ok"])

    def test_profiles_carry_the_node_service_name(self):
        r = self.command("GET_SYSTEM_PROFILES")
        self.assertEqual(r["profiles"][0]["node"]["sid"], "Proxy-5")


class ProfileLinks(unittest.TestCase):
    def setUp(self):
        self.d = sp.empty()
        sp.create(self.d, pid=1, logical=2)
        sp.create(self.d, pid=2, logical=1)

    def test_pin_records_the_nodes_service_name(self):
        sp.pin(self.d, 1, 1019, [node(1019, "Proxy-4")])
        self.assertEqual(sp.get(self.d, 1)["pinned_sid"], "Proxy-4")
        sp.unpin(self.d, 1)
        self.assertEqual(sp.get(self.d, 1)["pinned_sid"], "")

    def test_old_pins_are_linked_once(self):
        sp.get(self.d, 1)["pinned_port"] = 1019
        self.assertTrue(sp.link_node_sids(self.d, [node(1019, "Proxy-4")]))
        self.assertEqual(sp.get(self.d, 1)["pinned_sid"], "Proxy-4")
        self.assertFalse(sp.link_node_sids(self.d, [node(1019, "Proxy-9")]))     # never relinked to another
        self.assertEqual(sp.get(self.d, 1)["pinned_sid"], "Proxy-4")

    def test_mismatch_when_another_node_took_the_port(self):
        sp.pin(self.d, 1, 1019, [node(1019, "Proxy-4")])
        p = sp.get(self.d, 1)
        self.assertEqual(sp.sid_mismatch(p, node(1019, "Proxy-4")), "")
        self.assertIn("Proxy-9", sp.sid_mismatch(p, node(1019, "Proxy-9")))
        self.assertIn("Proxy-4", sp.sid_mismatch(p, node(1019, "")))
        self.assertEqual(sp.sid_mismatch(sp.get(self.d, 2), node(1019, "x")), "")   # no sid recorded: no check

    def test_display_order_default_and_dragged(self):
        sp.create(self.d, pid=3, logical=3)
        self.assertEqual([p["id"] for p in sp.display_ordered(self.d, True)], [2, 1, 3])     # by {L}
        sp.set_positions(self.d, {3: 0, 1: 1, 2: 2})
        self.assertEqual([p["id"] for p in sp.display_ordered(self.d, False)], [3, 1, 2])
        self.assertEqual([p["id"] for p in sp.display_ordered(self.d, True)], [2, 1, 3])     # drag kept, not shown
        self.assertEqual(sp.get(self.d, 3)["dnd_pos"], 0.0)


class Gate(unittest.TestCase):
    """verify_and_notify.system_profile_gate: a launch is refused when another node is on the pinned port."""

    def setUp(self):
        sys.path.insert(0, str(ROOT / "new_claude"))
        import verify_and_notify as van
        self.van = van
        self.tmp = Path(tempfile.mkdtemp(prefix="vless_gate_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.patches = [mock.patch.object(van, "VLESS2SOCKS_DIR", str(self.tmp)),
                        mock.patch.object(sp, "STORE_FILE", self.tmp / "system_profiles.json")]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        d = sp.empty()
        sp.create(d, pid=4, logical=4)
        sp.pin(d, 4, 1018, [node(1018, "Proxy-4")])
        sp.save(d)

    def nodes(self, *nodes):
        (self.tmp / "instances.json").write_text(json.dumps(list(nodes)), encoding="utf-8")

    def test_the_pinned_node_passes(self):
        self.nodes(node(1018, "Proxy-4"))
        self.assertEqual(self.van.system_profile_gate(1018, 4), (True, "Profile-4"))

    def test_a_substituted_node_is_blocked(self):
        self.nodes(node(1018, "Proxy-9"))            # same port, another proxy (moved / recreated)
        ok, text = self.van.system_profile_gate(1018, 4)
        self.assertFalse(ok)
        self.assertIn("Proxy-9", text)
        self.assertIn("Proxy-4", text)


class ConsoleData(unittest.TestCase):
    def test_rows_carry_service_and_user_names(self):
        p = {"id": 3, "logical": 1, "name": "", "pinned_port": 1017, "pinned_sid": "Proxy-3", "dnd_pos": 2.0}
        row = pc.row_of(p, live=False)
        self.assertEqual((row["sid"], row["name"], row["user_name"], row["node_sid"], row["dnd_pos"]),
                         ("Profile-3", "Profile-3", "", "Proxy-3", 2.0))
        self.assertEqual(pc.row_of({**p, "name": "Work"}, live=False)["name"], "Work")
        lines = dict(pc.service_lines(row))
        self.assertEqual(lines["Служебное название"], "Profile-3")
        self.assertIn("Proxy-3", lines["Закреплённый узел"])

    def test_sorted_rows(self):
        rows = [{"id": 1, "logical": 2, "dnd_pos": 0.0}, {"id": 2, "logical": 1, "dnd_pos": 1.0}]
        self.assertEqual([r["id"] for r in pc.sorted_rows(rows, False)], [1, 2])
        self.assertEqual([r["id"] for r in pc.sorted_rows(rows, True)], [2, 1])

    def test_name_and_order_go_through_the_store(self):
        store = mock.MagicMock()
        self.assertEqual(pc.set_name(5, "Рабочий профиль", store=store), "")
        self.assertEqual(pc.set_order([6, 5], store=store), "")
        store.set_name.assert_called_once_with(5, "Рабочий профиль")
        store.set_positions.assert_called_once_with([6, 5])
        store.set_name.side_effect = sp.SystemProfileError("no_profile", "5")
        self.assertIn("no_profile", pc.set_name(5, "x", store=store))

    def test_geometry_is_kept_in_logical_px(self):
        self.assertEqual(pc.to_logical("820x1536+10+20", 2.0), "410x768+10+20")
        self.assertEqual(pc.to_screen("410x768+10+20", 2.0), "820x1536+10+20")
        self.assertEqual(pc.to_screen("", 1.5, "compact"), "615x1152")             # default: M 410x768
        self.assertEqual(pc.to_screen(None, 1.0, "standard"), "500x768")
        self.assertEqual(pc.to_logical("junk", 2.0), "")


class ConsoleWindow(unittest.TestCase):
    """The console window built withdrawn (no server, tray or IPC): header, rename, drag order, ⇅."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vless_console_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patches = helpers.console_patches(pc) + [
            mock.patch.object(settings_manager, "SETTINGS_FILE", self.tmp / "settings.json"),
            mock.patch.object(pc.ProfilesConsole, "_tell_gui")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.app = pc.ProfilesConsole(background=True)
        self.addCleanup(self.app.root.destroy)
        rows = [pc.row_of({"id": i, "logical": i, "name": ""}, live=False) for i in (1, 2, 3)]
        self.app._apply(rows, False, "")
        self.app.root.update_idletasks()

    def ids(self):
        return [r["id"] for r in self.app.rows]

    def test_header_has_two_lines_that_fit_every_size(self):
        line1, line2 = self.app.head_lines
        self.assertIs(self.app.btn_sort.master, line2)
        self.assertIs(self.app.btn_main.master, line2)
        self.assertIs(self.app.lbl_title.master, line1)
        for key, spec in pc.SIZES.items():              # each size against its own window width
            with self.subTest(size=key):
                self.app.set_size(key)
                self.app.root.update_idletasks()
                self.assertLessEqual(max(line1.winfo_reqwidth(), line2.winfo_reqwidth()), pc.px(spec["width"]))

    def test_sort_toggle_is_shared_and_has_a_tooltip_by_state(self):
        self.assertFalse(self.app.sort_default)
        self.assertIn("ваш порядок", self.app.sort_tip.current_text())
        self.app.toggle_sort_default()
        self.assertTrue(settings_manager.get_setting(ordering.SORT_DEFAULT_KEY, False))
        self.assertIn("по номеру", self.app.sort_tip.current_text())
        self.app._tell_gui.assert_called()
        settings_manager.set_setting(ordering.SORT_DEFAULT_KEY, False)      # switched in the GUI
        self.app._apply(list(self.app.rows), False, "")
        self.assertFalse(self.app.sort_default)

    def test_rename_from_the_entry(self):
        calls = []
        with mock.patch.object(pc, "set_name", side_effect=lambda pid, name, store=None: calls.append((pid, name)) or ""):
            self.app.start_rename(2)
            self.assertIsNotNone(self.app.editor)
            self.app.editor.delete(0, "end")
            self.app.editor.insert(0, "Работа")
            self.app.finish_edit(True)
        self.assertEqual(calls, [(2, "Работа")])
        row = next(r for r in self.app.rows if r["id"] == 2)
        self.assertEqual((row["name"], row["sid"]), ("Работа", "Profile-2"))
        self.assertEqual(self.app.cards[2].name_label.cget("text"), "Работа")

    def test_escape_keeps_the_name(self):
        with mock.patch.object(pc, "set_name") as setter:
            self.app.start_rename(1)
            self.app.editor.insert(0, "x")
            self.app.finish_edit(False)
        setter.assert_not_called()

    def test_service_names_menu(self):
        menu = self.app.show_service_names(self.app.rows[0], popup=False)
        labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) == "command"]
        self.assertIn("Служебное название: Profile-1", labels)
        menu.invoke(0)
        self.assertEqual(self.app.root.clipboard_get(), "Profile-1")
        menu.destroy()

    def test_drop_saves_the_order_and_turns_default_off(self):
        settings_manager.set_setting(ordering.SORT_DEFAULT_KEY, True)
        self.app.sort_default = True
        saved = []
        self.assertEqual(self.app.drop_order([3, 1, 2], saver=lambda ids: saved.append(ids) or ""), "")
        self.app._sig = None
        self.app.render()
        self.assertEqual(saved, [[3, 1, 2]])
        self.assertEqual(self.ids(), [3, 1, 2])
        self.assertFalse(self.app.sort_default)
        self.assertFalse(settings_manager.get_setting(ordering.SORT_DEFAULT_KEY, True))

    def test_drag_events_move_a_card(self):
        app = self.app
        app.root.geometry("400x600")
        app.root.update()                      # geometry of the withdrawn window (nothing is shown)
        card = app.cards[1]
        y0 = card.winfo_rooty() + 5
        last = app.cards[3]
        ty = last.winfo_rooty() + last.winfo_height() - 2
        saved = []
        with mock.patch.object(pc, "set_order", side_effect=lambda ids, store=None: saved.append(ids) or ""):
            app._drag_press(SimpleNamespace(y_root=y0), card)
            app._drag_motion(SimpleNamespace(y_root=y0 + 2))
            self.assertFalse(app._drag["active"])                          # under the threshold
            app._drag_motion(SimpleNamespace(y_root=ty))
            self.assertTrue(app._drag["active"])
            app._drag_release()
        self.assertEqual(saved, [[2, 3, 1]])
        self.assertEqual(self.ids(), [2, 3, 1])


class NameIsOnlyALabel(_Base):
    """03.11.2026 (SPEC 21.5, 21.6): SystemProfile and SystemProxy are linked by the service name only; the
    user's name is a label - renaming never breaks a link; double LMB on a card name renames."""

    def setUp(self):
        super().setUp()
        self.paid = self.add_proxy(1308, "SystemProxy_PaidGermany")
        self.other = self.add_proxy(1309, "Twin")
        self.twin = self.add_proxy(1310, "Twin")
        service_names.ensure_proxy_sids(self.nodes())

    def test_rename_keeps_the_sid_and_the_pin(self):
        d = sp.empty()
        sp.create(d, pid=7, logical=7)
        sp.pin(d, 7, 1308, self.nodes())
        sid = self.paid.cfg["sid"]
        self.assertEqual(d["profiles"][0]["pinned_sid"], sid)
        self.paid.cfg["name"] = "Germany paid (renamed)"            # what ProxyInstance.set_name changes
        self.assertEqual(self.paid.cfg["sid"], sid)
        node = sp.find_node(self.nodes(), 1308)
        self.assertEqual(sp.sid_mismatch(d["profiles"][0], node), "")  # the link still holds

    def test_set_name_touches_only_the_name(self):
        sid = self.paid.cfg["sid"]
        with mock.patch.object(self.app, "save_all", create=True), \
                mock.patch.object(self.app, "update_overview_card", create=True), \
                mock.patch.object(self.app, "refresh_current_page_tabs", create=True):
            self.paid.set_name("New label")
        self.assertEqual((self.paid.cfg["name"], self.paid.cfg["sid"]), ("New label", sid))

    def test_repin_script_takes_the_service_name(self):
        sys.path.insert(0, str(ROOT / "new_claude"))
        import repin_system_profile as rp
        nodes = self.nodes()
        self.assertEqual(rp.resolve_node(self.paid.cfg["sid"], nodes), (1308, self.paid.cfg["sid"]))
        self.assertEqual(rp.resolve_node("1308", nodes), (1308, self.paid.cfg["sid"]))
        with self.assertRaises(SystemExit):
            rp.resolve_node("SystemProxy_PaidGermany", nodes)        # the user's name is never a key

    def test_double_click_on_the_card_name_renames(self):
        self.app.refresh_overview()
        self.app.update_idletasks()
        cv = self.app.overview_view.canvas
        tags = [tg for i in cv.find_all() if cv.type(i) == "text" and cv.itemcget(i, "text") == "SystemProxy_PaidGermany"
                for tg in cv.gettags(i) if tg.endswith("name")]
        self.assertTrue(tags, "card name not drawn with its name tag")
        self.assertIn("<Double-Button-1>", cv.tag_bind(tags[0]))


if __name__ == "__main__":
    unittest.main()
