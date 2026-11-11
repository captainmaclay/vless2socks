"""WorkSpace (workspaces.py, SYSTEM_PROFILE_SPEC.md 17), "SystemProfile - pin on top" (Options -> View)
and the TelegramProxy fixes of 02.11.2026 (always watched, MTProto health probe)."""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
import proxy_groups
import proxy_watcher as pw
import settings_manager
import system_profiles as sp
import workspaces
from tests.test_proxy_groups import _texts
from tests import helpers
from tests.gui_base import _Base


class _WsBase(_Base):
    def setUp(self):
        super().setUp()
        self.fin = proxy_groups.create_group("Finland")
        self.ger = proxy_groups.create_group("Germany")
        self.f1 = self.add_proxy(1155, "FINLAND 1", system=False)
        self.f2 = self.add_proxy(1156, "FINLAND 2", system=False)
        self.g1 = self.add_proxy(1250, "GERMANY 1", system=False)
        self.lone = self.add_proxy(1300, "LONE", system=False)
        for inst in (self.f1, self.f2):
            inst.set_group_membership(self.fin["id"], True)
        self.g1.set_group_membership(self.ger["id"], True)

    def _menu_index(self, menu, label):
        return next(i for i in range(menu.index("end") + 1)
                    if menu.type(i) != "separator" and menu.entrycget(i, "label") == label)


class ModuleTest(_WsBase):
    def test_numbers_membership_and_delete(self):
        w1, w2 = workspaces.create(), workspaces.create()
        self.assertEqual((w1["name"], w2["name"]), ("WorkSpace1", "WorkSpace2"))
        workspaces.set_group(w1["id"], self.fin["id"], True)
        workspaces.set_proxy(self.g1.cfg, w1["id"], True)
        ws = workspaces.get(w1["id"])
        self.assertEqual(workspaces.members(ws, self.app.instances), [self.f1, self.f2, self.g1])
        # nothing is owned: the group and the proxy keep their memberships
        self.assertEqual(proxy_groups.group_ids_of(self.g1.cfg), [self.ger["id"]])
        self.assertTrue(workspaces.set_group(w2["id"], self.fin["id"], True))      # one group, two WorkSpaces
        workspaces.drop_group(self.fin["id"])
        self.assertEqual(workspaces.get(w1["id"])["groups"], [])
        self.assertTrue(workspaces.delete(w1["id"]))
        self.assertEqual(workspaces.create()["name"], "WorkSpace3")                 # after the highest one

    def test_settings_defaults_are_in_settings_json(self):
        self.assertTrue(settings_manager.DEFAULT_SETTINGS["sp_pin_top"])
        self.assertEqual(settings_manager.DEFAULT_SETTINGS["workspaces"], [])


class ViewTest(_WsBase):
    def setUp(self):
        super().setUp()
        self.ws = workspaces.create()
        workspaces.set_group(self.ws["id"], self.fin["id"], True)
        workspaces.set_proxy(self.lone.cfg, self.ws["id"], True)
        d = sp.empty()
        sp.create(d, pid=1)
        helpers.push_cards(self.app, d)

    def test_workspace_view_shows_only_its_proxies_by_group(self):
        self.app.set_current_workspace(self.ws["id"])                  # header selector (17)
        self.app.set_overview_view_mode(proxy_groups.VIEW_GROUPS)      # the WorkSpace narrows any view
        self.app.update_idletasks()
        texts = _texts(self.app)
        for name in ("FINLAND 1", "FINLAND 2", "LONE", "Finland"):
            self.assertIn(name, texts)
        self.assertNotIn("GERMANY 1", texts)
        self.assertNotIn("Germany", texts)                                     # its only proxy is not in it
        self.assertIn(gui.t("ws_view_title", name="WorkSpace1", n=3), texts)
        self.assertIn("Profile-1", texts)                                      # SystemProfile pinned on top

    def test_unpinned_systemprofiles_only_in_their_own_tab(self):
        self.app.sp_pin_top_var = gui.tk.BooleanVar(master=self.app, value=False)
        self.app._on_pin_top_toggled()
        self.assertFalse(settings_manager.get_setting(gui.SP_PIN_TOP_KEY))
        for mode in (proxy_groups.VIEW_LIST, proxy_groups.VIEW_GROUPS, workspaces.view_mode(self.ws["id"])):
            self.app.set_overview_view_mode(mode)
            self.app.update_idletasks()
            self.assertNotIn("Profile-1", _texts(self.app), mode)
        self.app.set_overview_view_mode(proxy_groups.group_view_mode(proxy_groups.PROFILE_CATEGORY_ID))
        self.app.update_idletasks()
        self.assertIn("Profile-1", _texts(self.app))

    def test_deleted_workspace_falls_back_to_the_list(self):
        self.app.set_current_workspace(self.ws["id"])                  # header selector (17)
        with mock.patch.object(gui.messagebox, "askyesno", return_value=True):
            self.assertTrue(self.app._ws_delete(self.ws["id"]))
        self.assertEqual(pw.get_scope(), "")                           # back to all proxies
        self.assertNotIn("workspaces", self.lone.cfg)


class WorkSpaceScopeTest(_WsBase):
    """02.11.2026: delete in a WorkSpace view only takes proxies out of it; header counts and "Refresh all
    geo" follow the open WorkSpace; filter "Updated today" in selection mode."""

    def setUp(self):
        super().setUp()
        self.ws = workspaces.create()
        workspaces.set_group(self.ws["id"], self.fin["id"], True)       # FINLAND 1, FINLAND 2
        workspaces.set_proxy(self.lone.cfg, self.ws["id"], True)        # LONE by itself
        self.app.set_current_workspace(self.ws["id"])                  # header selector (17)

    def test_delete_completely_from_workspace_view(self):
        """11.11.2026: "Удалить полностью" in the WorkSpace question erases the proxies from the app (no 2nd ask)."""
        with mock.patch.object(type(self.app), "_ask_ws_remove", return_value="delete", create=True), \
                mock.patch.object(gui.messagebox, "askyesno") as ask, \
                mock.patch.object(gui.ProxyInstance, "destroy"):
            self.assertTrue(self.app.delete_proxies_flow([self.lone]))
        ask.assert_not_called()
        self.assertNotIn(self.lone, self.app.instances)
        self.assertIn(self.f1, self.app.instances)

    def test_workspace_question_cancelled(self):
        with mock.patch.object(type(self.app), "_ask_ws_remove", return_value="", create=True):
            self.assertFalse(self.app.delete_proxies_flow([self.f1]))
        self.assertIn(self.f1, workspaces.members(workspaces.get(self.ws["id"]), self.app.instances))

    def test_ask_ws_remove_buttons(self):
        """The dialog itself: three buttons, the click picks the answer (withdrawn root, no focus taken)."""
        import tkinter as tk
        seen = {}

        def click_after(label_text, value):
            def run():
                for w in self.app.winfo_children():
                    buttons = getattr(w, "v2s_buttons", None)
                    if isinstance(w, tk.Toplevel) and buttons:
                        if buttons[value].cget("text") == label_text:
                            seen[value] = True
                        w.v2s_done(value)             # a withdrawn window gets no mouse events
                        return
            self.app.after(50, run)
        with mock.patch.object(tk.Toplevel, "grab_set"), mock.patch.object(tk.Toplevel, "focus_set"), \
                mock.patch.object(tk.Toplevel, "deiconify"):
            click_after(gui.t("ws_remove_btn_delete"), "delete")
            self.assertEqual(gui.VlessApp._ask_ws_remove(self.app, self.app, "t", "text"), "delete")
            click_after(gui.t("ws_remove_btn_ws"), "ws")
            self.assertEqual(gui.VlessApp._ask_ws_remove(self.app, self.app, "t", "text"), "ws")
        self.assertEqual(set(seen), {"delete", "ws"})

    def test_delete_in_workspace_view_keeps_the_proxies(self):
        with mock.patch.object(type(self.app), "_ask_ws_remove", return_value="ws", create=True):
            self.assertTrue(self.app.delete_proxies_flow([self.f1, self.lone]))
        self.assertIn(self.f1, self.app.instances)                      # nothing erased
        self.assertIn(self.lone, self.app.instances)
        ws = workspaces.get(self.ws["id"])
        self.assertEqual(workspaces.members(ws, self.app.instances), [self.f2])
        self.assertEqual(proxy_groups.group_ids_of(self.f1.cfg), [self.fin["id"]])   # still in its group
        self.assertEqual(ws["groups"], [self.fin["id"]])                              # group still in the WS
        # sent back by itself: the exclusion goes
        workspaces.set_proxy(self.f1.cfg, self.ws["id"], True)
        self.assertIn(self.f1, workspaces.members(workspaces.get(self.ws["id"]), self.app.instances))

    def test_delete_in_the_general_list_erases(self):
        self.app.set_current_workspace("")                              # the general list
        with mock.patch.object(gui.messagebox, "askyesno", return_value=True),              mock.patch.object(gui.ProxyInstance, "destroy"):
            self.assertTrue(self.app.delete_proxies_flow([self.g1]))
        self.assertNotIn(self.g1, self.app.instances)

    def test_header_counts_and_geo_follow_the_workspace(self):
        self.f1.running = True
        self.g1.running = True                                          # outside the WorkSpace
        self.assertEqual(self.app._count_variants()[0], gui.t("count_summary", total=3, running=1))
        with mock.patch.object(gui.ProxyInstance, "check_geo_now") as geo:
            self.app.refresh_all_geo()
        self.assertEqual(geo.call_count, 3)
        self.app.set_current_workspace("")                              # the general list
        self.assertEqual(self.app._count_variants()[0], gui.t("count_summary", total=4, running=2))

    def test_select_all_and_filter_updated_today(self):
        import ip_history
        with mock.patch.object(ip_history, "STORE_FILE", self.tmp / "ip_history.json"):
            ip_history.reload()
            ip_history.record(1155, True, "1.1.1.1")                    # FINLAND 1 confirmed today
            ip_history.record(1156, True, "2.2.2.2", now=1_000_000_000.0)   # FINLAND 2 long ago
            self.app.select_all_proxies()
            self.assertEqual(self.app._selected, {self.f1, self.f2, self.lone})   # only the WorkSpace
            self.assertEqual(self.app.select_by_updated_today(True), 1)
            self.assertEqual(self.app._selected, {self.f1})
            self.assertEqual(self.app.select_by_updated_today(False), 2)
            self.assertEqual(self.app._selected, {self.f2, self.lone})
            ip_history.reload()


    def test_new_proxy_joins_the_shown_workspace(self):
        """03.11.2026: proxies made by "+ Новая вкладка" (:1307, :1308) while WorkSpace1 was shown were in
        no Overview view (neither "Списком" nor their group). A new proxy now joins the shown WorkSpace."""
        join = gui.VlessApp._join_shown_workspace
        new = self.add_proxy(1308, "SystemProxy_PaidGermany", system=True)
        self.assertNotIn(new, workspaces.members(workspaces.get(self.ws["id"]), self.app.instances))
        join(self.app, [new.cfg])
        self.assertIn(new, workspaces.members(workspaces.get(self.ws["id"]), self.app.instances))
        self.assertEqual(workspaces.ids_of(new.cfg), [self.ws["id"]])
        self.app.set_current_workspace("")                              # all proxies: nothing added
        other = self.add_proxy(1309, "Proxy 233", system=False)
        join(self.app, [other.cfg])
        self.assertEqual(workspaces.ids_of(other.cfg), [])
        # both ways of making proxies go through it
        import inspect
        for name in ("add_new_instance", "add_subscription_proxies"):
            self.assertIn("_join_shown_workspace", inspect.getsource(getattr(gui.VlessApp, name)))


class MenuTest(_WsBase):
    def test_proxy_card_menu_sends_a_proxy_and_creates_a_workspace(self):
        ws = workspaces.create()
        with mock.patch.object(gui.tk.Menu, "tk_popup", lambda *a, **k: None):
            self.app._open_card_context_menu(self.lone, 0, 0)
        menu = self.app._card_context_menu
        self.assertIn(gui.t("ctx_workspace"), [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
                                               if menu.type(i) != "separator"])
        sub = self.app._ws_submenu_for_proxies(menu, [self.lone])
        sub.invoke(self._menu_index(sub, f"🗂 {ws['name']}"))
        self.assertEqual(workspaces.ids_of(self.lone.cfg), [ws["id"]])
        sub = self.app._ws_submenu_for_proxies(menu, [self.f1, self.g1])
        sub.invoke(self._menu_index(sub, gui.t("ws_new_and_add")))
        new = workspaces.load()[-1]
        self.assertEqual(new["name"], "WorkSpace2")
        self.assertEqual(workspaces.members(new, self.app.instances), [self.f1, self.g1])

    def test_group_menu_sends_the_group(self):
        ws = workspaces.create()
        with mock.patch.object(gui.tk.Menu, "tk_popup", lambda *a, **k: None):
            self.app._open_group_context_menu(self.ger["id"], 0, 0)
        sub = self.app._ws_submenu_for_group(self.app._group_context_menu, self.ger["id"])
        sub.invoke(self._menu_index(sub, f"🗂 {ws['name']}"))
        self.assertEqual(workspaces.get(ws["id"])["groups"], [self.ger["id"]])
        sub = self.app._ws_submenu_for_group(self.app._group_context_menu, self.ger["id"])
        sub.invoke(self._menu_index(sub, f"🗂 {ws['name']}"))                    # unticked again
        self.assertEqual(workspaces.get(ws["id"])["groups"], [])


class WatcherTest(_WsBase):
    def test_workspace_is_a_watcher_target_with_a_pill(self):
        ws = workspaces.create()
        workspaces.set_group(ws["id"], self.ger["id"], True)
        key = pw.workspace_key(ws["id"])
        self.assertEqual(pw.normalize([key]), [key])
        self.assertEqual(pw.normalize([pw.workspace_key("ws_gone")]), [pw.ALL])
        self.assertTrue(pw.is_watched(self.g1, [key]))
        self.assertFalse(pw.is_watched(self.f1, [key]))
        for inst in self.app.instances:
            inst.cfg["url"] = "vless://11111111-2222-3333-4444-555555555555@a.example:443#x"
        pill = [p for p in pw.pills(self.app.instances, [key], []) if p.key == key][0]
        self.assertEqual((pill.label, pill.total), ("WorkSpace1", 1))

    def test_telegram_proxies_are_always_watched(self):
        self.f2.cfg["telegram_proxy"] = True
        self.assertTrue(pw.is_watched(self.f2, [pw.group_key(self.ger["id"])]))


class TelegramProbeTest(_Base):
    def test_telegram_proxy_health_uses_the_mtproto_probe(self):
        tg = self.add_proxy(1373, "TG", system=False)
        tg.cfg["telegram_proxy"] = True
        tg.running, tg._start_time = True, 0.0
        with mock.patch.object(gui, "is_port_alive", return_value=True), \
             mock.patch("vless2socks.telegram_proxy.probe_mtproto", return_value=(False, "timeout")) as mt, \
             mock.patch.object(gui, "probe_socks5_tunnel") as http:
            for _ in range(gui.SELF_RECOVERY_FAIL_THRESHOLD):
                tg._last_tunnel_probe = 0.0
                alive = tg.check_health_sync()
        self.assertFalse(alive)
        self.assertEqual(mt.call_count, gui.SELF_RECOVERY_FAIL_THRESHOLD)
        http.assert_not_called()



class HeaderSelectorTest(_WsBase):
    """Header selector (where "МУЛЬТИ-SOCKS5" was) and the "+" dialog (17)."""

    def test_selector_text_follows_the_shown_workspace_and_watcher_counts(self):
        ws = workspaces.create()
        workspaces.set_group(ws["id"], self.fin["id"], True)
        self.assertEqual(self.app._ws_badge_variants()[0], f"🗂 {gui.t('ws_all_proxies')} ▾")
        self.app.set_current_workspace(ws["id"])
        self.assertEqual(self.app._ws_badge_variants()[0], f"🗂 {ws['name']} ▾")
        self.assertEqual(pw.get_scope(), ws["id"])                     # the Watcher scope too
        self.assertEqual(self.app._visible_instances(), [self.f1, self.f2])
        self.assertFalse(pw.is_watched(self.g1, [pw.ALL]))            # outside the WorkSpace
        self.assertTrue(pw.is_watched(self.f1, [pw.ALL]))

    def test_plus_dialog_creates_from_a_source_with_mass_selection(self):
        src = workspaces.create()
        workspaces.set_group(src["id"], self.fin["id"], True)
        dlg = self.app.open_workspace_create_dialog(show=False)
        try:
            self.assertEqual(dlg.name_var.get(), "WorkSpace2")
            self.assertEqual(len(dlg.proxy_vars), 4)                   # Display: all proxies
            dlg.source_var.set(src["name"])
            dlg._fill()
            self.assertEqual(set(dlg.proxy_vars), {self.f1, self.f2})  # Display: that WorkSpace
            self.assertEqual(list(dlg.group_vars), [self.fin["id"]])
            dlg.select_all()
            dlg.proxy_vars[self.f2].set(False)
            dlg.group_vars[self.fin["id"]].set(False)
            dlg.name_var.set("Fin only")
            ws = dlg.create()
        finally:
            try:
                dlg.destroy()
            except Exception:
                pass
        self.assertEqual(ws["name"], "Fin only")
        self.assertEqual(workspaces.members(ws, self.app.instances), [self.f1])
        self.assertEqual(pw.get_scope(), ws["id"])                     # shown right away

if __name__ == "__main__":
    unittest.main()
