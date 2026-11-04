"""SystemProfile in the Overview (SYSTEM_PROFILE_SPEC.md 8.1, 8.2, 7.4, 7.5, 7.8): section above the
proxies, cards, inline edits, the system category tab, delete rules, read-only store."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
import proxy_groups
import settings_manager
import system_profiles as sp
from tests.test_proxy_groups import _GroupsTestApp, _buttons, _release_tk, _texts


class _Base(unittest.TestCase):
    """Temp store, shortcut and set folders; the real overview methods on a withdrawn Tk root."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vless_sp_gui_"))
        self.patches = [
            mock.patch.object(settings_manager, "SETTINGS_FILE", self.tmp / "settings.json"),
            mock.patch.object(sp, "STORE_FILE", self.tmp / "system_profiles.json"),
            mock.patch.object(sp, "SHORTCUT_DIRS", (self.tmp / "Desktop", self.tmp / "ink")),
            mock.patch.object(sp, "CLI_BAT_DIR", self.tmp / "Proxy"),
            mock.patch.object(sp, "GUI_VBS_DIR", self.tmp / "herdrCenter"),
            mock.patch.object(gui.messagebox, "showerror"),
        ]
        for p in self.patches:
            p.start()
        for d in sp.SHORTCUT_DIRS:
            d.mkdir()
        self.app = _GroupsTestApp()

    def tearDown(self):
        try:
            self.app.destroy()
        except Exception:
            pass
        _release_tk(self)
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add_proxy(self, port, name, system=True):
        cfg = {"name": name, "url": "", "listen": f"127.0.0.1:{port}", "order": port, "system_proxy": system}
        inst = gui.ProxyInstance(self.app, cfg, len(self.app.instances))
        self.app.instances.append(inst)
        return inst

    def nodes(self):
        return [i.cfg for i in self.app.instances]

    def card_y(self, key):
        self.app.update_idletasks()
        return self.app.overview_view.card_slots[key][0][0]


class SystemProfileGui(_Base):
    # ── section and cards ──
    def test_create_button_adds_a_saved_profile_card(self):
        self.app.refresh_overview()
        self.assertIn("Профили (SystemProfile)", _texts(self.app))   # SystemProfile group, user-facing name
        self.app.overview_view.invoke(_buttons(self.app, "sp_create")[0])
        texts = _texts(self.app)
        for text in ("Profile-1", "{1}", f" 👤 {gui.t('sp_not_signed_in')} ", "SystemProxy: " + gui.t("sp_not_pinned")):
            self.assertIn(text, texts)
        self.assertNotIn(" № 1 ", texts)          # the number is shown once, as {1} (no badge)
        self.assertEqual([p["id"] for p in sp.load()["profiles"]], [1])

    def test_profiles_are_above_every_proxy_in_list_and_group_views(self):
        self.add_proxy(1081, "plain", system=False)
        d = sp.empty()
        sp.create(d)
        self.app.system_profiles_data = d
        for mode in (proxy_groups.VIEW_LIST, proxy_groups.VIEW_GROUPS):
            self.app.overview_view_mode = mode
            self.app.refresh_overview()
            self.assertLess(self.card_y(("system_profile", 1)), self.card_y(self.app.instances[0]), mode)

    def test_pinned_node_shown_and_button_opens_change_window(self):
        self.add_proxy(1019, "SystemProxy5")
        d = sp.empty()
        sp.create(d, pid=5, logical=1)
        sp.pin(d, 5, 1019, self.nodes())
        self.app.system_profiles_data = d
        self.app.refresh_overview()
        self.assertIn("SystemProxy: SystemProxy5 :1019", _texts(self.app))
        button = _buttons(self.app, "sp_node", ("system_profile", 5))
        self.assertEqual(len(button), 1)
        with mock.patch.object(self.app, "_open_repin_modal") as modal:
            self.app.overview_view.invoke(button[0])
        modal.assert_called_once_with(5)

    def test_node_state_change_redraws_its_profile_card_on_the_profile_tab(self):
        node = self.add_proxy(1019, "SystemProxy5")
        d = sp.empty()
        sp.create(d, pid=5)
        sp.pin(d, 5, 1019, self.nodes())
        self.app.system_profiles_data = d
        self.app.overview_view_mode = proxy_groups.group_view_mode(proxy_groups.PROFILE_CATEGORY_ID)
        self.app.refresh_overview()
        self.app.update_idletasks()
        self.assertNotIn(node, self.app.overview_view.card_slots)
        with mock.patch.object(self.app.overview_view, "update_card") as upd:
            self.app.update_overview_card(node)
            self.app.update_idletasks()
        self.assertEqual([c.args[0].key for c in upd.call_args_list], [("system_profile", 5)])

    def test_profile_tab_shows_only_profiles(self):
        self.add_proxy(1081, "plain", system=False)
        self.app.overview_view_mode = proxy_groups.group_view_mode(proxy_groups.PROFILE_CATEGORY_ID)
        self.app.refresh_overview()
        texts = _texts(self.app)
        self.assertIn(gui.t("sp_empty_hint"), texts)
        self.assertNotIn("plain", texts)

    # ── inline edits ──
    def test_logical_number_swap_renames_shortcuts_and_reorders(self):
        d = sp.empty()
        sp.create(d, pid=1, logical=1)
        sp.create(d, pid=5, logical=3)
        sp.save(d)
        self.app.system_profiles_data = sp.load()
        for folder in sp.SHORTCUT_DIRS:
            (folder / "3_CLI.lnk").write_text("p5")              # profile 5 (L 3)
            (folder / "1_GUI.lnk").write_text("p1")              # profile 1 (L 1)
        self.assertTrue(self.app._sp_set_logical(5, "1", False))
        self.assertEqual([(p["id"], p["logical"]) for p in sp.ordered(sp.load())], [(5, 1), (1, 3)])
        for folder in sp.SHORTCUT_DIRS:
            self.assertEqual(sorted(f.name for f in folder.iterdir()), ["1_CLI.lnk", "3_GUI.lnk"])
            self.assertEqual((folder / "1_CLI.lnk").read_text(), "p5")

    def test_bad_logical_number(self):
        sp.save(sp.empty())
        d = sp.load()
        sp.create(d)
        self.app.system_profiles_data = d
        with mock.patch.object(self.app, "bell"):
            self.assertFalse(self.app._sp_set_logical(1, "x", False))     # Enter: keep editing
        self.assertTrue(self.app._sp_set_logical(1, "0", True))           # click away: cancel
        self.assertEqual(sp.get(self.app.system_profiles_data, 1)["logical"], 1)

    def test_email_and_manual_ip(self):
        d = sp.empty()
        sp.create(d)
        sp.set_email(d, 1, "auto@example.com")
        self.app.system_profiles_data = d
        self.assertTrue(self.app._sp_set_email(1, "label", False))
        self.assertEqual(sp.shown_email(sp.load()["profiles"][0]), "label")
        self.assertTrue(self.app._sp_set_email(1, "auto@example.com", False))   # the detected one = back to auto
        self.assertEqual(sp.load()["profiles"][0]["email_manual"], "")
        self.assertFalse(self.app._sp_set_manual_ip(1, "nope", False))
        self.assertTrue(self.app._sp_set_manual_ip(1, "nope", True))
        self.assertTrue(self.app._sp_set_manual_ip(1, "185.13.159.159", False))
        self.assertEqual(sp.load()["profiles"][0]["manual_ip"], "185.13.159.159")

    # ── delete, context menu, read-only ──
    def test_delete_rules(self):
        self.add_proxy(1019, "SystemProxy5")
        d = sp.empty()
        sp.create(d)
        sp.create(d)
        sp.pin(d, 1, 1019, self.nodes())
        sp.save(d)
        self.app.system_profiles_data = sp.load()
        with mock.patch.object(gui.messagebox, "askyesno", return_value=True), \
                mock.patch.object(sp, "running_set_processes", return_value=[]), \
                mock.patch.object(gui.threading, "Thread") as thread, \
                mock.patch.object(self.app, "_sp_tails_check") as tails:
            self.app._sp_delete(1)                       # pinned: refused before any check
            thread.assert_not_called()
            self.app._sp_delete(2)
            thread.call_args.kwargs["target"]()          # the process check (off the Tk thread)
            self.app.update()
        self.assertEqual([p["id"] for p in sp.load()["profiles"]], [1])
        self.assertEqual(sp.locked_ids(sp.load()), {2})  # locked until its tails are gone (SPEC 23)
        tails.assert_called_once_with(2, clean=True, reason="удаление профиля")

    def test_installed_set_blocks_delete_and_shows_on_card(self):
        d = sp.empty()
        sp.create(d)
        sp.save(d)
        self.app.system_profiles_data = sp.load()
        sp.GUI_VBS_DIR.mkdir()
        (sp.GUI_VBS_DIR / "run_claude_gui_1.vbs").write_text("x")
        self.app.refresh_overview()
        texts = _texts(self.app)
        self.assertIn(" GUI ✓ ", texts)
        self.assertIn(" CLI – ", texts)
        # 03.11.2026 (SPEC 23): an installed set no longer blocks delete - its tails are removed in the background

    def test_right_click_on_profile_card_opens_profile_menu(self):
        d = sp.empty()
        sp.create(d)
        self.app.system_profiles_data = d
        with mock.patch.object(self.app, "_open_sp_context_menu") as menu:
            self.app._open_card_context_menu(("system_profile", 1), 10, 10)
        menu.assert_called_once_with(1, 10, 10)

    def test_broken_store_is_read_only_and_not_overwritten(self):
        store = sp.STORE_FILE
        store.write_text("{broken", encoding="utf-8")
        self.app._load_system_profiles = gui.VlessApp._load_system_profiles.__get__(self.app)
        self.app._load_system_profiles()
        self.assertTrue(self.app.system_profiles_error)
        self.app.refresh_overview()
        self.assertTrue(any(t.startswith(gui.t("sp_store_error", error="")[:20]) for t in _texts(self.app)))
        self.app._sp_create()
        self.assertEqual(store.read_text(encoding="utf-8"), "{broken")


class _SyncThread:
    """threading.Thread stand-in that runs the target at start() (the unpin check), on this thread."""

    def __init__(self, target=None, **_):
        self.target = target

    def start(self):
        self.target()


def _labels(menu):
    end = menu.index("end")
    return [menu.entrycget(i, "label") for i in range(end + 1) if menu.type(i) not in ("separator", "tearoff")] if end is not None else []


class SystemProxyNodes(_Base):
    """Block 5: node menu, pinning, locks of a pinned node (I4), unpin, the change window and its prompt."""

    def setUp(self):
        super().setUp()
        self.n19 = self.add_proxy(1019, "SystemProxy5")
        self.n22 = self.add_proxy(1022, "SystemProxy6")
        self.plain = self.add_proxy(1081, "plain", system=False)
        d = sp.empty()
        sp.create(d, pid=5, logical=1)
        sp.create(d, pid=6, logical=2)
        sp.pin(d, 5, 1019, self.nodes())
        sp.save(d)
        self.app.system_profiles_data = sp.load()
        p = mock.patch.object(gui.tk.Menu, "tk_popup")
        p.start()
        self.addCleanup(p.stop)

    def card_menu(self, inst):
        self.app._open_card_context_menu(inst, 0, 0)
        return self.app._card_context_menu

    def test_menu_of_pinned_and_free_nodes(self):
        labels = _labels(self.card_menu(self.n19))
        self.assertIn(gui.t("sp_ctx_open_profile", title="SystemProfile {1} · Profile-5"), labels)
        self.assertIn(gui.t("sp_ctx_unpin"), labels)
        self.assertNotIn(gui.t("sp_ctx_attach"), labels)

        menu = self.card_menu(self.n22)
        self.assertIn(gui.t("sp_ctx_attach"), _labels(menu))
        sub = menu._sp_submenu
        self.assertEqual(_labels(sub), [gui.t("sp_attach_taken", title="{1} · Profile-5", port=1019), "{2} · Profile-6",
                                        gui.t("sp_ctx_attach_new")])
        self.assertEqual(sub.entrycget(0, "state"), "disabled")       # pinned profile: permanent
        self.assertNotIn(gui.t("sp_ctx_attach"), _labels(self.card_menu(self.plain)))

    def test_pin_from_node_menu(self):
        sub = self.card_menu(self.n22)._sp_submenu
        sub.invoke(1)                                                   # {2} · Profile-6
        self.assertEqual(sp.get(sp.load(), 6)["pinned_port"], 1022)
        self.assertIn("SystemProfile {2} · Profile-6", self.app._card_model(self.n22, 1, None).ports)

    def test_create_and_pin_from_node_menu(self):
        sub = self.card_menu(self.n22)._sp_submenu
        sub.invoke(sub.index("end"))
        self.assertEqual(sp.get(sp.load(), 1)["pinned_port"], 1022)    # the smallest free number (SPEC 23)

    def test_pinned_node_keeps_flag_port_and_is_not_deleted(self):
        self.n19.set_system_proxy(False)
        self.assertTrue(self.n19.is_system_proxy())
        with mock.patch.object(gui.messagebox, "askyesno", return_value=True) as ask:
            self.assertFalse(self.app.delete_proxies_flow([self.n19]))
        ask.assert_not_called()
        self.assertIn(self.n19, self.app.instances)
        # typed port of a pinned node is ignored and the fields go read-only
        self.n19.host_entry, self.n19.port_entry = gui.tk.Entry(self.app), gui.tk.Entry(self.app)
        self.n19.port_entry.insert(0, "2019")
        self.assertEqual(self.n19.get_config()["listen"], "127.0.0.1:1019")
        self.n19.refresh_sp_lock()
        self.assertEqual((self.n19.port_entry.get(), str(self.n19.port_entry.cget("state"))), ("1019", "disabled"))
        # a free node changes as before
        self.n22.port_entry, self.n22.host_entry = gui.tk.Entry(self.app), gui.tk.Entry(self.app)
        self.n22.port_entry.insert(0, "2022")
        self.assertEqual(self.n22.get_config()["listen"], "127.0.0.1:2022")

    def test_unpin_only_with_the_set_stopped(self):
        with mock.patch.object(gui.threading, "Thread", _SyncThread), \
             mock.patch.object(gui.messagebox, "askyesno", return_value=True) as ask:
            with mock.patch.object(sp, "running_set_processes", return_value=["Windows: CLI uses .claude-5"]):
                self.app._sp_unpin_flow(5)
                self.app.update()
            ask.assert_not_called()
            self.assertEqual(sp.get(sp.load(), 5)["pinned_port"], 1019)
            with mock.patch.object(sp, "running_set_processes", return_value=[]):
                self.app._sp_unpin_flow(5)
                self.app.update()
        self.assertIsNone(sp.get(sp.load(), 5)["pinned_port"])
        self.n19.set_system_proxy(False)                                 # free again
        self.assertFalse(self.n19.is_system_proxy())

    def test_change_window_builds_personal_prompt(self):
        self.n19.geo_info["ip"] = "185.13.159.159"
        win = self.app._open_repin_modal(5, show=False)
        try:
            self._check_window(win)
        finally:
            win.destroy()

    def _check_window(self, win):
        self.assertFalse(win.winfo_ismapped())
        prompt = win.sp_prompt
        for part in ("SystemProfile 1 · Profile-5 (служебный номер 5)", "\"SystemProxy5\" (порт 1019, IP 185.13.159.159)",
                     str(sp.REPIN_SPEC), sp.TARGET_PLACEHOLDER, str(sp.USER_HOME / ".claude-5")):
            self.assertIn(part, prompt)
        self.assertNotIn("{{", prompt)
        self.assertTrue(win.sp_text.tag_ranges("todo"))
        self.assertEqual(str(win.sp_copy_button.cget("state")), "disabled")
        self.assertEqual(int(win.sp_text.cget("height")), 12)            # smaller text, scrolls (03.11.2026)

        # second prompt "Install the set" (03.11.2026): pinned profile -> built, copied by its own button
        inst = win.sp_install_prompt
        self.assertTrue(inst.startswith("Установи набор Vendor C"))
        for part in ("SystemProfile 1 · Profile-5 (служебный номер 5)", "через порт 1019", "--profile 5",
                     str(sp.INSTALL_GUIDE), "1_CLI.lnk, 1_GUI.lnk, 1_WSL_CLI.lnk", str(sp.USER_HOME / ".claude-5")):
            self.assertIn(part, inst)
        self.assertNotIn("{{", inst)
        self.assertEqual(int(win.sp_install_text.cget("height")), 6)
        self.assertEqual(win.sp_install_text.get("1.0", "end-1c").strip(), inst.strip())
        self.assertEqual(str(win.sp_install_button.cget("state")), "normal")
        self.assertEqual(win.sp_install_hint.cget("text"), "")
        # each copy button sits right under its own prompt and says what it copies (03.11.2026)
        order = win.pack_slaves()
        self.assertEqual(order.index(win.sp_copy_button.master), order.index(win.sp_text.frame) + 1)
        self.assertEqual(order.index(win.sp_install_button.master), order.index(win.sp_install_text.frame) + 1)
        self.assertIn("SystemProxy", win.sp_copy_button.cget("text"))
        self.assertIn(gui.t("sp_install_copy"), win.sp_install_button.cget("text"))
        self.assertEqual(win.sp_copy_hint.cget("text"), gui.t("sp_repin_copy_hint"))   # nothing picked yet
        win.sp_install_button.invoke()
        self.assertEqual(self.app.clipboard_get(), inst)
        self.assertEqual(win.sp_install_button.cget("text"), gui.t("sp_install_copied"))

        # "Выбрать прокси" -> the picker lists only the free SystemProxy6; a stopped node cannot be picked
        self.n22.cfg["sid"] = "Proxy-22"
        self.n22.geo_info.update(ip="5.83.150.97", country="Germany")
        win.sp_pick_button.invoke()
        dlg = win.sp_picker
        try:
            self.assertFalse(dlg.winfo_ismapped())
            rows = dlg.sp_rows
            self.assertEqual([r.get_display_name() for r in rows.values()], ["SystemProxy6"])
            self.assertEqual(dlg.sp_nav.winfo_manager(), "")             # one page: no page switch
            self.assertEqual(dlg.sp_page_label.cget("text"), "")
            texts = [w.cget("text") for w in dlg.sp_body.winfo_children()]
            self.assertIn(" Proxy-22 · SystemProxy6", texts)
            self.assertTrue(any(":1022" in x and "5.83.150.97" in x and "Germany" in x for x in texts))
            key = next(iter(rows))
            self.n22.running = False
            dlg.sp_var.set(key)
            dlg.sp_on_select()
            self.assertEqual(str(dlg.sp_ok.cget("state")), "disabled")
            dlg.sp_choose()
            self.assertIn(sp.TARGET_PLACEHOLDER, win.sp_prompt)          # nothing picked
            self.n22.running = True
            dlg.sp_on_select()
            self.assertEqual(str(dlg.sp_ok.cget("state")), "normal")
            dlg.sp_choose()                                              # what "Выбрать" / double click do
        finally:
            if dlg.winfo_exists():
                dlg.destroy()
        want = 'Новый SystemProxy: Proxy-22 "SystemProxy6" (порт 1022, IP 5.83.150.97, Germany)'
        self.assertIn(want, win.sp_prompt)
        self.assertIn("Proxy-22", win.sp_choice_label.cget("text"))
        self.assertNotIn(sp.TARGET_PLACEHOLDER, win.sp_prompt)
        self.assertEqual(str(win.sp_copy_button.cget("state")), "normal")
        self.assertEqual(win.sp_copy_hint.cget("text"), "")
        win.sp_copy_button.invoke()
        self.assertEqual(self.app.clipboard_get(), win.sp_prompt)
        self.assertEqual(win.sp_copy_button.cget("text"), gui.t("sp_repin_copied"))


    def test_install_prompt_needs_a_pinned_node(self):
        win = self.app._open_repin_modal(6, show=False)                 # Profile-6 is not pinned (I2)
        try:
            self.assertEqual(win.sp_install_prompt, "")
            self.assertEqual(str(win.sp_install_button.cget("state")), "disabled")
            self.assertEqual(win.sp_install_hint.cget("text"), gui.t("sp_install_copy_hint"))
            self.assertEqual(win.sp_install_text.get("1.0", "end-1c"), gui.t("sp_install_unpinned"))
        finally:
            win.destroy()

    def test_picker_pages_only_when_more_than_one(self):
        extra = [self.add_proxy(1100 + k, f"Free{k}") for k in range(gui.SP_PICK_PAGE + 1)]
        for inst in extra:
            inst.running = True
        win = self.app._open_repin_modal(5, show=False)
        try:
            dlg = self.app._open_sp_picker(win, lambda inst: None, show=False)
            self.assertEqual(dlg.sp_nav.winfo_manager(), "pack")         # 8 free nodes: two pages
            self.assertIn("1 / 2", dlg.sp_page_label.cget("text"))
            radios = lambda: [w for w in dlg.sp_body.winfo_children() if isinstance(w, gui.tk.Radiobutton)]
            self.assertEqual(len(radios()), gui.SP_PICK_PAGE)
            dlg.sp_go(1)
            self.assertIn("2 / 2", dlg.sp_page_label.cget("text"))
            self.assertEqual(len(radios()), len(extra) + 1 - gui.SP_PICK_PAGE)
            dlg.destroy()
        finally:
            win.destroy()


class RepinPrompt(unittest.TestCase):
    def test_every_placeholder_of_the_real_template_is_filled(self):
        p = {"id": 5, "logical": 1, "name": "", "pinned_port": 1019, "email": "", "email_manual": "", "manual_ip": ""}
        text = sp.render_repin_prompt(sp.repin_values(p, "SystemProxy5 (порт 1019)"))
        self.assertNotIn("{{", text)
        self.assertNotIn("<!--", text)                                   # the template's comment stays out
        self.assertTrue(text.startswith("Смени закреплённый SystemProxy"))

    def test_every_placeholder_of_the_install_template_is_filled(self):
        p = {"id": 5, "logical": 1, "name": "", "pinned_port": 1019, "email": "", "email_manual": "", "manual_ip": ""}
        text = sp.render_install_prompt(sp.install_values(p, 'Proxy-19 "SystemProxy5" (порт 1019)'))
        self.assertNotIn("{{", text)
        self.assertNotIn("<!--", text)
        self.assertTrue(text.startswith("Установи набор Vendor C"))
        self.assertIn("Закреплённый SystemProxy: Proxy-19", text)
        self.assertLess(len(text.splitlines()), 25)                      # compact

    def test_install_values_need_a_pinned_profile(self):
        p = {"id": 6, "logical": 2, "name": "", "pinned_port": None, "email": "", "email_manual": "", "manual_ip": ""}
        with self.assertRaises(sp.SystemProfileError):
            sp.install_values(p, "")

    def test_unknown_placeholder_is_an_error(self):
        with self.assertRaises(sp.SystemProfileError):
            sp.render_repin_prompt({}, "x {{NOPE}}")


if __name__ == "__main__":
    unittest.main()
