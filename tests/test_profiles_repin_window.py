"""The "Change SystemProxy" window of mod "profiles" with real nodes (SYSTEM_PROFILE_SPEC.md 8.4): the personal
prompt, the "Install the set" prompt, the picker. Ported from the pre-stage-4 test_system_profile_gui.py; the window
is built hidden (dialogs.open_repin), nothing is copied anywhere but the test root's clipboard."""

import unittest

import dialogs as dg
import gui
import system_profiles as sp
from tests.gui_base import _Base


class RepinWindow(_Base):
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
        self.n19.geo_info["ip"] = "185.13.159.159"
        self.n22.cfg["sid"] = "Proxy-22"
        self.n22.geo_info.update(ip="5.83.150.97", country="Germany")
        self.n22.running = True
        self.d = self.dialogs()

    def window(self, pid=5):
        win = self.d.open_repin(pid, self.node_list())
        self.assertFalse(win.winfo_ismapped())
        return win

    def test_personal_prompt(self):
        win = self.window()
        for part in ("SystemProfile 1 · Profile-5 (служебный номер 5)", "\"SystemProxy5\" (порт 1019, IP 185.13.159.159)",
                     str(sp.REPIN_SPEC), sp.TARGET_PLACEHOLDER, str(sp.USER_HOME / ".claude-5")):
            self.assertIn(part, win.sp_prompt)
        self.assertNotIn("{{", win.sp_prompt)
        self.assertTrue(win.sp_text.tag_ranges("todo"))
        self.assertEqual(str(win.sp_copy_button.cget("state")), "disabled")
        self.assertEqual(int(win.sp_text.cget("height")), 12)            # smaller text, scrolls (03.11.2026)
        self.assertEqual(win.sp_copy_hint.cget("text"), gui.t("sp_repin_copy_hint"))   # nothing picked yet

    def test_install_prompt_of_a_pinned_profile(self):
        win = self.window()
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
        win.sp_install_button.invoke()
        self.assertEqual(self.app.clipboard_get(), inst)
        self.assertEqual(win.sp_install_button.cget("text"), gui.t("sp_install_copied"))

    def test_install_prompt_needs_a_pinned_node(self):
        win = self.window(6)                                             # Profile-6 is not pinned (I2)
        self.assertEqual(win.sp_install_prompt, "")
        self.assertEqual(str(win.sp_install_button.cget("state")), "disabled")
        self.assertEqual(win.sp_install_hint.cget("text"), gui.t("sp_install_copy_hint"))
        self.assertEqual(win.sp_install_text.get("1.0", "end-1c"), gui.t("sp_install_unpinned"))

    def test_each_copy_button_sits_under_its_own_prompt(self):
        win = self.window()
        order = win.pack_slaves()
        self.assertEqual(order.index(win.sp_copy_button.master), order.index(win.sp_text.frame) + 1)
        self.assertEqual(order.index(win.sp_install_button.master), order.index(win.sp_install_text.frame) + 1)
        self.assertIn("SystemProxy", win.sp_copy_button.cget("text"))
        self.assertIn(gui.t("sp_install_copy"), win.sp_install_button.cget("text"))

    def test_picked_node_goes_into_the_prompt_and_can_be_copied(self):
        win = self.window()
        nodes = self.node_list()
        cands = dg.repin_candidates(nodes, self.d.store.read()[0])
        self.assertEqual([n["port"] for n in cands], [1022])             # the free SystemProxy only
        dlg = self.d.open_picker(win, cands, win.sp_set_target)
        self.assertFalse(dlg.winfo_ismapped())
        self.assertEqual(dlg.sp_nav.winfo_manager(), "")                 # one page: no page switch
        texts = [w.cget("text") for w in dlg.sp_body.winfo_children()]
        self.assertIn(" Proxy-22 · SystemProxy6", texts)
        self.assertTrue(any(":1022" in x and "5.83.150.97" in x and "Germany" in x for x in texts))
        dlg.sp_var.set(next(iter(dlg.sp_rows)))
        dlg.sp_on_select()
        self.assertEqual(str(dlg.sp_ok.cget("state")), "normal")
        dlg.sp_choose()
        self.assertIn('Новый SystemProxy: Proxy-22 "SystemProxy6" (порт 1022, IP 5.83.150.97, Germany)', win.sp_prompt)
        self.assertIn("Proxy-22", win.sp_choice_label.cget("text"))
        self.assertNotIn(sp.TARGET_PLACEHOLDER, win.sp_prompt)
        self.assertEqual(str(win.sp_copy_button.cget("state")), "normal")
        self.assertEqual(win.sp_copy_hint.cget("text"), "")
        win.sp_copy_button.invoke()
        self.assertEqual(self.app.clipboard_get(), win.sp_prompt)
        self.assertEqual(win.sp_copy_button.cget("text"), gui.t("sp_repin_copied"))


if __name__ == "__main__":
    unittest.main()
