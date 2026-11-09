"""🗑 Удалить профиль целиком со всеми наборами (SYSTEM_PROFILE_SPEC.md 7.10): the prompt, the shared window,
the card menu and the 🗑 of the selection (Overview and Пульт), IPC SP_DELETE, profile_tails --inventory;
and the Proxies page keeping the open proxy tab when its settings are saved (04.11.2026)."""

import io
import json
import sys
import tkinter as tk
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tkinter import ttk
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cards
import entry_clipboard
import gui
import profile_delete
import profile_tails
import store as store_mod
import system_profiles as sp
from tests import helpers
from tests.gui_base import _Base


def _data(*pinned_ports):
    """Profiles 1..k; profile i pinned to pinned_ports[i-1] (None = not pinned)."""
    data = sp.empty()
    for port in pinned_ports:
        p = sp.create(data)
        if port is not None:
            p["pinned_port"] = port
            p["pinned_sid"] = f"Proxy-{port - 1014}"
    return data


class PromptTest(unittest.TestCase):
    def test_one_profile(self):
        text = profile_delete.render_prompt([1], _data(1015), now="04.11.2026 23:30")
        self.assertIn("SystemProfile Profile-1", text)
        self.assertIn("- Profile-1 {1}", text)
        self.assertIn("SystemProxy Proxy-1 порт 1015", text)
        for must in ("profile_tails.py --inventory N", "SP_UNPIN N", "SP_DELETE N", "--scan N", "Жди моего \"да\"",
                     ".claude-1", "SYSTEM_PROFILE_SPEC.md"):
            self.assertIn(must, text)
        self.assertNotIn("{{", text)
        self.assertNotIn("---8<---", text)

    def test_several_profiles_one_prompt(self):
        text = profile_delete.render_prompt([1, 3], _data(1015, None, 1017), now="04.11.2026 23:30")
        self.assertIn("2 SystemProfile (Profile-1, Profile-3)", text)
        self.assertIn("- Profile-1 {1}", text)
        self.assertIn("- Profile-3 {3}", text)
        self.assertNotIn("- Profile-2 {2}", text)
        self.assertIn("(1, 3)", text)

    def test_unpinned_and_node_text_from_the_gui(self):
        text = profile_delete.render_prompt([1, 2], _data(None, 1016),
                                            node_text=lambda p: f"Proxy-2 \"NL\" (порт {p['pinned_port']})")
        self.assertIn("SystemProxy не закреплён", text)
        self.assertIn("SystemProxy Proxy-2 \"NL\" (порт 1016)", text)

    def test_unknown_profile_is_an_error(self):
        with self.assertRaises(sp.SystemProfileError):
            profile_delete.render_prompt([9], _data(1015))


class WindowTest(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)

    def test_window_shows_the_prompt_and_copies_it(self):
        win = profile_delete.open_window(self.root, [1, 2], data=_data(1015, 1016), show=False)
        self.assertEqual(win.pd_pids, [1, 2])
        self.assertIn("Profile-2", win.pd_text.get("1.0", "end"))
        self.assertEqual(str(win.pd_text.cget("state")), "disabled")        # read-only
        # the real clipboard is the user's: it is never written here, only what the button hands to it is checked
        with mock.patch.object(win, "clipboard_clear") as clear, mock.patch.object(win, "clipboard_append") as append:
            win.pd_copy.invoke()
        clear.assert_called_once_with()
        append.assert_called_once_with(win.pd_prompt)
        self.assertIn("скопирован", win.pd_copy.cget("text"))

    def test_no_profiles_or_bad_profile_opens_nothing(self):
        with mock.patch("tkinter.messagebox.showinfo") as info:
            self.assertIsNone(profile_delete.open_window(self.root, [], data=_data(1015), show=False))
            info.assert_called_once()
        with mock.patch("tkinter.messagebox.showerror") as err:
            self.assertIsNone(profile_delete.open_window(self.root, [5], data=_data(1015), show=False))
            err.assert_called_once()


class ClipboardReadTest(unittest.TestCase):
    """Long text this process itself copied: Tk's `clipboard get` decodes it in 4000-byte portions and a letter cut by a
    portion border comes out as two Latin-1 ones, so the program reads through `selection get` (entry_clipboard)."""

    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        for name in ("clipboard_clear", "clipboard_append", "clipboard_get"):
            p = mock.patch.object(tk.Misc, name, side_effect=AssertionError(f"{name}: not the user's clipboard"))
            p.start()
            self.addCleanup(p.stop)

    def test_clipboard_text_reads_the_selection(self):
        widget = mock.Mock()
        widget.selection_get.return_value = "способы"
        self.assertEqual(entry_clipboard.clipboard_text(widget), "способы")
        widget.selection_get.assert_called_once_with(selection="CLIPBOARD")
        widget.clipboard_get.assert_not_called()

    def test_entry_menu_pastes_through_it(self):
        entry = tk.Entry(self.root)
        entry_clipboard.attach_clipboard_and_context_menu(entry)
        menu = next(c for c in entry.winfo_children() if isinstance(c, tk.Menu))
        with mock.patch.object(entry, "selection_get", return_value="способы") as read:
            menu.invoke(0)
        read.assert_called_once_with(selection="CLIPBOARD")
        self.assertEqual(entry.get(), "способы")


class ModActionsTest(_Base):
    """The delete actions of mod "profiles": its card menu, the 🗑 of the selection, relayed IPC SP_DELETE."""

    def _profiles(self, *ports):
        sp.save(_data(*ports))

    def store(self, running=()):
        return store_mod.Store(None, running=lambda pid: list(running), spawn=lambda fn, name="": None)

    def test_card_menu_opens_the_delete_window(self):
        self._profiles(None)
        dlg = self.dialogs()
        menu = dlg._context_menu(1, [], 0, 0)
        labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) != "separator"]
        self.assertEqual(labels[-1], gui.t("sp_ctx_delete_full"))
        with mock.patch.object(profile_delete, "open_window") as open_window:
            menu.invoke(menu.index("end"))
        self.assertEqual(open_window.call_args.args[1], [1])

    def test_trash_only_when_more_than_one_profile_is_checked(self):
        section = cards.build_cards({"profiles": _data(None, None, None)["profiles"]}, "ru", 1, sort_default=True,
                                    installed=lambda p: {})["section"]
        trash = next(b for b in section["bulk_actions"] if b["action"]["id"] == "bulk_delete")
        self.assertEqual(trash["min_selected"], 2)
        self._profiles(None, None, None)
        with mock.patch.object(profile_delete, "open_window") as open_window:
            self.assertTrue(self.dialogs().dispatch({"card": None, "id": "bulk_delete", "args": ["1", "2", "3"]}))
        self.assertEqual(open_window.call_args.args[1], [1, 2, 3])

    def test_ipc_sp_delete(self):
        self._profiles(1015, None)
        st = self.store()
        with mock.patch.object(st, "tails_check") as tails:
            pinned = json.loads(st.handle_ipc("SP_DELETE 1"))
            self.assertFalse(pinned["ok"])
            self.assertEqual(pinned["error"], "pinned")
            done = json.loads(st.handle_ipc("SP_DELETE 2"))
        self.assertTrue(done["ok"], done)
        self.assertEqual(done["state"], "cleaning")
        tails.assert_called_once_with(2, clean=True, reason="удаление профиля (промпт)")
        stored = sp.load()
        self.assertEqual([p["id"] for p in stored["profiles"]], [1])
        self.assertIn(2, sp.locked_ids(stored))

    def test_ipc_sp_delete_refuses_a_running_set(self):
        self._profiles(None)
        r = json.loads(self.store(["Windows: CLI uses .claude-1"]).handle_ipc("SP_DELETE 1"))
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "set is running")
        self.assertEqual([p["id"] for p in sp.load()["profiles"]], [1])

    def test_the_mod_lists_the_command_and_the_host_does_not_own_it(self):
        from vless2socks import ipc_server
        manifest = json.loads((ROOT / "mods" / "profiles" / "manifest.json").read_text("utf-8"))
        self.assertIn("SP_DELETE", manifest["ipc_commands"])
        self.assertIn("SP_DELETE", store_mod.IPC_COMMANDS)
        self.assertNotIn("SP_DELETE", ipc_server.COMMANDS_WITH_ARGS)


class InventoryTest(unittest.TestCase):
    def test_inventory_of_an_existing_profile_changes_nothing(self):
        data = _data(None)
        with mock.patch.object(sp, "load", return_value=data), \
                mock.patch.object(profile_tails, "scan", return_value=[profile_tails._tail("win_profile", r"C:\x\.claude-1")]) as scan, \
                mock.patch.object(profile_tails, "run") as run, \
                mock.patch.object(sys, "argv", ["profile_tails.py", "--inventory", "1"]):
            out = io.StringIO()
            with redirect_stdout(out):
                profile_tails.main()
        scan.assert_called_once_with(1)
        run.assert_not_called()
        self.assertIn("[win_profile]", out.getvalue())
        self.assertIn("Profile-1 (exists): 1 part(s)", out.getvalue())

    def test_inventory_of_a_missing_profile_stops(self):
        with mock.patch.object(sp, "load", return_value=_data(None)), \
                mock.patch.object(sys, "argv", ["profile_tails.py", "--inventory", "4"]):
            with self.assertRaises(SystemExit):
                profile_tails.main()


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        import profiles_console as pc
        self.pc = pc
        for p in helpers.console_patches(pc):
            p.start()
            self.addCleanup(p.stop)
        self.app = pc.ProfilesConsole(background=True)
        self.addCleanup(self.app.root.destroy)
        rows = [pc.row_of({"id": i, "logical": i, "name": ""}, live=False) for i in (1, 2, 3)]
        self.app._apply(rows, False, "")

    def _labels(self, menu):
        return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) != "separator"]

    def test_card_menu_has_delete_and_bulk_delete_when_several_are_checked(self):
        with mock.patch.object(tk.Menu, "tk_popup", lambda *a, **k: None):
            menu = self.app.show_card_menu(1, 0, 0)
            self.assertIn("🗑 Удалить профиль…", self._labels(menu))
            self.assertFalse(any("Удалить выбранные" in x for x in self._labels(menu)))
            self.app.toggle_selecting()
            self.app.selected = {1, 3}
            menu = self.app.show_card_menu(1, 0, 0)
        self.assertIn("🗑 Удалить выбранные (2)…", self._labels(menu))

    def test_trash_button_only_for_more_than_one(self):
        self.app.toggle_selecting()
        for chosen, shown in (({1}, False), ({1, 2}, True), (set(), False)):
            self.app.selected = set(chosen)
            self.app._sync_sel()
            self.assertEqual(bool(self.app.btn_bulk_delete.winfo_manager()), shown, chosen)

    def test_delete_opens_the_shared_window(self):
        with mock.patch.object(profile_delete, "open_window", return_value="win") as open_window:
            self.assertEqual(self.app.delete_profiles([2, 3]), "win")
        self.assertEqual(open_window.call_args.args[1], [2, 3])


class _Inst:
    def __init__(self, n):
        self.n, self.geo_info = n, {}

    def build_tab_ui(self, nb):
        return ttk.Frame(nb)

    def get_listen(self):
        return "127.0.0.1", str(1000 + self.n)

    def get_display_name(self):
        return f"p{self.n}"

    def get_order(self):
        return self.n


class ProxyTabsKeepTest(unittest.TestCase):
    """04.11.2026: saving a proxy's settings rebuilt the page's tabs and threw the user back to tab 1."""

    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        app = mock.Mock()
        app.instances = [_Inst(i) for i in range(25)]
        app.current_page = 0
        app.sub_notebook = ttk.Notebook(self.root)
        app._page_tab_instances = []
        app._open_tab_instance = lambda: gui.VlessApp._open_tab_instance(app)
        self.app = app

    def refresh(self, follow=None):
        gui.VlessApp.refresh_current_page_tabs(self.app, follow=follow)

    def open_index(self):
        return self.app.sub_notebook.index("current")

    def test_save_keeps_the_open_tab(self):
        self.app.current_page = 1
        self.refresh()
        self.app.sub_notebook.select(6)                        # proxy #16 open
        self.refresh()                                          # what every save does
        self.assertEqual(self.app.current_page, 1)
        self.assertEqual(self.open_index(), 6)
        self.assertIs(self.app._open_tab_instance(), self.app.instances[16])

    def test_changing_page_starts_at_its_first_tab(self):
        self.refresh()
        self.app.sub_notebook.select(4)
        self.app.current_page = 2                               # "next page" button
        self.refresh()
        self.assertEqual(self.open_index(), 0)

    def test_follow_a_proxy_moved_to_another_page(self):
        self.refresh()
        moved = self.app.instances[3]
        self.app.sub_notebook.select(3)
        self.app.instances.remove(moved)
        self.app.instances.insert(21, moved)                   # new order # moved it to page 3
        self.refresh(follow=moved)
        self.assertEqual(self.app.current_page, 2)
        self.assertIs(self.app._open_tab_instance(), moved)


if __name__ == "__main__":
    unittest.main()
