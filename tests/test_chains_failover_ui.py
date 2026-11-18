"""The window of mod "chains" and failover sub-chains, decisions of the user 10.11.2026 (SYSTEM_PROFILE_SPEC.md 15.8,
MODS_CONTRACT.md "Failover sub-chains (10.11.2026)"):

- every sub-chain is a mini strip of its own hops under the strip of the chain (chain_strip.ChainStrip bare /
  compact); a click on its hop 1 edits hop 1 of THAT unit (chains_failover.set_unit_hop), on hops 2..N - the shared
  hop of the chain ("общее звено всех единиц");
- ⚙ in the head -> "Настройки цепочек", "Bridge отказоустойчивости" -> chains_model.set_failover_sets;
- "Стандартная отказоустойчивость (3 цепи)" on a card -> apply_standard / clear_standard;
- "Выбор" in the head: checks on the cards, "Выделить цепочки SystemProfile", "Включить Стандарт. отказоустойчивость".

The window is built withdrawn (background=True: never shown, no focus, no grab); modal dialogs are never shown -
the pickers are fakes, the settings dialog is built with show=False (gui-background-tests)."""

import unittest
from unittest import mock

import tests.test_chains_failover as tf  # noqa: F401  (sys.path of the mod, a free mod port, NODES, fakes)

import apps_model  # noqa: E402
import chains_failover  # noqa: E402
import chains_model  # noqa: E402
import chains_picker  # noqa: E402
import chains_subs_ui  # noqa: E402


def chains_with_subs(n_subs=2):
    """The chain of tf.plain_chains with `n_subs` sub-chains (bridges Proxy-2, Proxy-3) and a second plain chain."""
    d = tf.plain_chains()
    c = d["chains"][0]
    c["unit"] = {"id": "unit-1", "port": 0, "bridge_port": 0}
    c["subs"] = [{"id": f"unit-{k + 2}", "ref": f"Proxy-{k + 2}", "port": 0, "bridge_port": 0}
                 for k in range(n_subs)]
    chains_model.new_chain(d, hops=[chains_model.hop("proxy", "Proxy-3"), chains_model.hop("proxy", "Proxy-77")],
                           nodes=tf.NODES)
    return chains_model.normalize(d)


def fake_apply(data, chain, nodes=(), apps=None, busy=()):
    """apply_standard as the model does it: the flag and STANDARD_UNITS units (bridges Proxy-2, Proxy-3)."""
    chain["failover"] = "standard"
    chain["unit"] = {"id": "unit-1", "port": 0, "bridge_port": 0}
    chain["subs"] = [{"id": "unit-2", "ref": "Proxy-2", "port": 0, "bridge_port": 0},
                     {"id": "unit-3", "ref": "Proxy-3", "port": 0, "bridge_port": 0}]
    return list(chain["subs"])


class _Console(unittest.TestCase):
    N_SUBS = 2

    def setUp(self):
        import tests.test_chains_mod as tm
        tm._tk_patches(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        apps_model.save(apps_model.empty())
        chains_model.save(chains_with_subs(self.N_SUBS))
        self.cid, self.cid2 = [c["id"] for c in chains_model.load()["chains"]]
        self.watcher = tm.FakeWatcher()
        import chains_console
        self.app = chains_console.ChainsConsole(background=True, host=tf.FakeHost(), watcher=self.watcher)
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app.nodes = tf.NODES
        self.app.render()
        self.fire = tm.fire

    def chain(self, cid=None):
        return chains_model.find(self.app.data, cid or self.cid)

    def stored(self, cid=None):
        return chains_model.find(chains_model.load(), cid or self.cid)

    def status(self):
        return self.app.lbl_status.cget("text")


class MiniStripsTest(_Console):
    def test_window_stays_hidden(self):
        self.assertEqual(self.app.root.state(), "withdrawn")

    def test_a_mini_strip_per_sub_chain(self):
        panel = self.app.widgets[f"units:{self.cid}"]
        strip = self.app.strips[self.cid]
        main_hops = len(self.chain()["hops"])
        minis = {uid: w["strip"] for uid, w in panel.rows.items() if w["strip"] is not None}
        self.assertEqual(sorted(minis), ["unit-2", "unit-3"])
        for k, (uid, mini) in enumerate(sorted(minis.items())):
            self.assertTrue(mini.bare and mini.compact)                       # the chain scaled down
            self.assertEqual(len(mini.view.hops), main_hops)                  # the same hops
            self.assertEqual(mini.view.hops[0].ref, f"Proxy-{k + 2}")         # hop 1 - the unit's own bridge
            self.assertEqual(mini.view.hops[1].ref, "Proxy-77")               # hops 2..N - the chain's
            self.assertEqual(mini.view.hops[0].role, "bridge1")
            self.assertEqual(mini.view.hops[-1].role, "выход")
            self.assertEqual(mini.head.winfo_manager(), "")                   # no head, no total, no "( + )"
            self.assertEqual(mini.total.winfo_manager(), "")
            self.assertEqual(mini.plus_left.winfo_manager(), "")
            self.assertLess(mini.fonts["hop"][1], strip.fonts["hop"][1])      # smaller font
            self.assertEqual(panel.rows[uid]["role"].cget("text"), f"сабцепочка {k + 1}")
            self.assertIsNotNone(panel.rows[uid]["remove"])
        # the main unit: a small badge on the total line of the big strip, no mini strip, no ✕
        main = panel.rows["unit-1"]
        self.assertIsNone(main["strip"])
        self.assertIsNone(main["remove"])
        self.assertEqual(main["role"].cget("text"), "★ основная")
        self.assertIs(main["line"].master, strip.total)
        self.assertIn("звенья 2..N фиксированы", panel.hint.cget("text"))   # the hint stays under the minis

    def test_the_probe_redraws_in_place(self):
        panel = self.app.widgets[f"units:{self.cid}"]
        mini = panel.rows["unit-2"]["strip"]
        self.watcher.state = {self.cid: {"ok": True, "running": True, "units": [
            {"id": "unit-1", "ok": True, "ms": 50, "active": True},
            {"id": "unit-2", "ok": True, "ms": 61},
            {"id": "unit-3", "ok": False, "kill": True}]}}
        self.app.update_states()
        self.assertIs(panel.rows["unit-2"]["strip"], mini)                    # no rebuild
        self.assertEqual(panel.rows["unit-2"]["status"].cget("text"), "● работает")
        self.assertEqual(panel.rows["unit-2"]["ping"].cget("text"), "61 мс")
        self.assertTrue(mini.view.hops[0].ok)
        self.assertEqual(panel.rows["unit-3"]["status"].cget("text"), "⛔ killswitch - подбирает мост")
        self.assertIsNone(panel.rows["unit-3"]["strip"].view.hops[0].ok)
        self.assertEqual(panel.rows["unit-1"]["ping"].cget("text"), "50 мс")

    def test_click_on_hop_1_of_a_sub_edits_that_unit(self):
        mini = self.app.widgets[f"units:{self.cid}"].rows["unit-3"]["strip"]
        calls = []

        def pick(parent, hops, index, mode, nodes, apps, **kw):
            calls.append((index, mode, hops[0].get("ref"), kw.get("title")))
            return chains_model.hop("proxy", "Proxy-1")
        real = chains_failover.set_unit_hop
        with mock.patch.object(chains_picker, "pick", pick), \
                mock.patch.object(chains_failover, "set_unit_hop", side_effect=real) as set_hop:
            self.fire(mini.widgets["hop:0"], "<Button-1>")
        self.assertEqual(len(calls), 1)
        index, mode, ref, title = calls[0]
        self.assertEqual((index, mode, ref), (0, "replace", "Proxy-3"))      # the picker sees the unit's hop 1
        self.assertIn("звено 1 сабцепочки 2", title)
        set_hop.assert_called_once()
        chain, uid, hop = set_hop.call_args[0]
        self.assertEqual((chain["id"], uid, hop["ref"]), (self.cid, "unit-3", "Proxy-1"))
        stored = self.stored()
        self.assertEqual(stored["hops"][0]["ref"], "Proxy-1")                 # the main unit's hop 1 as it was
        self.assertEqual(chains_failover.unit_hop(stored, "unit-3")["ref"], "Proxy-1")
        self.assertFalse(any(c.get("__unit__") for c in chains_model.load()["chains"]))
        self.assertFalse(any(c.get("__unit__") for c in self.app.data["chains"]))

    def test_the_unit_edit_refused(self):
        before = chains_model.load()
        with mock.patch.object(chains_picker, "pick", lambda *a, **kw: chains_model.hop("proxy", "Proxy-1")), \
                mock.patch.object(chains_failover, "set_unit_hop", side_effect=ValueError("нельзя так")):
            self.assertFalse(self.app.unit_hop_click(self.cid, "unit-2", 0))
        self.assertIn("Звено 1 сабцепочки: нельзя так", self.status())
        self.assertEqual(self.chain()["hops"], chains_model.find(before, self.cid)["hops"])
        self.assertEqual(self.chain()["subs"], chains_model.find(before, self.cid)["subs"])
        self.assertFalse(any(c.get("__unit__") for c in self.app.data["chains"]))

    def test_a_cancelled_editor_changes_nothing(self):
        with mock.patch.object(chains_picker, "pick", lambda *a, **kw: None), \
                mock.patch.object(chains_failover, "set_unit_hop") as set_hop:
            self.assertFalse(self.app.unit_hop_click(self.cid, "unit-2", 0))
        set_hop.assert_not_called()
        self.assertIs(self.app.chain(self.cid).get("__unit__"), None)
        self.assertIn("subs", self.chain())

    def test_click_on_hop_2_opens_the_shared_hop(self):
        mini = self.app.widgets[f"units:{self.cid}"].rows["unit-2"]["strip"]
        calls = []

        def pick(parent, hops, index, mode, nodes, apps, **kw):
            calls.append((index, hops[0].get("ref"), kw.get("title")))
            return None
        with mock.patch.object(chains_picker, "pick", pick), \
                mock.patch.object(chains_failover, "set_unit_hop") as set_hop:
            self.fire(mini.widgets["hop:1"], "<Button-1>")
        self.assertEqual(len(calls), 1)
        index, ref, title = calls[0]
        self.assertEqual((index, ref), (1, "Proxy-1"))                        # the chain's own hops
        self.assertIn("общее звено всех единиц", title)
        set_hop.assert_not_called()
        self.assertEqual(self.app._title_note, "")

    def test_the_menu_of_hop_1_of_a_unit(self):
        real = chains_failover.set_unit_hop
        with mock.patch.object(chains_failover, "set_unit_hop", side_effect=real) as set_hop:
            menu = self.app.unit_hop_menu(self.cid, "unit-2", 0, popup=False)
            self.assertEqual(menu.entrycget(0, "label"), "звено 1 сабцепочки 1")
            for key in ("menu_left", "menu_right", "menu_remove"):
                k = self._find(menu, key)
                self.assertEqual(str(menu.entrycget(k, "state")), "disabled", key)
            menu.invoke(self._find(menu, "menu_lock"))                        # runs on the unit
        set_hop.assert_called_once()
        chain, uid, hop = set_hop.call_args[0]
        self.assertEqual(uid, "unit-2")
        self.assertTrue(hop.get("lock"))
        self.assertFalse(self.stored()["hops"][0].get("lock"))                # the main unit's hop 1 untouched
        self.assertTrue(chains_failover.unit_hop(self.stored(), "unit-2").get("lock"))

    def test_the_menu_of_a_shared_hop(self):
        menu = self.app.unit_hop_menu(self.cid, "unit-2", 1, popup=False)
        self.assertEqual(menu.entrycget(0, "label"), "общее звено всех единиц")

    def _find(self, menu, key):
        from chains_texts import t
        import chains_console
        k = chains_console._menu_find(menu, t(key))
        self.assertIsNotNone(k, key)
        return k


class SettingsTest(_Console):
    def test_the_gear_opens_the_settings(self):
        with mock.patch.object(chains_picker.ChainsSettings, "show", return_value=None) as show:
            self.fire(self.app.btn_settings, "<Button-1>")
        show.assert_called_once()
        dlg = self.app.settings_dialog
        self.addCleanup(dlg.win.destroy)
        self.assertEqual(dlg.win.state(), "withdrawn")                        # built only, never shown here
        self.assertEqual(dlg.win.title(), "Настройки цепочек")
        names = " + ".join(chains_model.find_set(self.app.data, x)["name"]
                           for x in chains_model.failover_sets(self.app.data))
        self.assertEqual(dlg.lbl_sets.cget("text"), f"Наборы: {names}")
        self.assertIn("SystemProfile", dlg.lbl_hint.cget("text"))
        self.assertIn("России и Беларуси", dlg.lbl_hint.cget("text"))

    def test_the_default_is_all_amneziawg(self):
        self.app.data.pop(chains_model.FAILOVER_KEY, None)
        dlg = self.app.open_settings(show=False)
        self.addCleanup(dlg.win.destroy)
        self.assertIn("Все AmneziaWG", dlg.lbl_sets.cget("text"))

    def test_the_choice_is_saved(self):
        seen = {}

        def choose(parent, groups, **kw):
            seen.update(kw)
            seen["parent"] = parent
            return ["all:amneziawg", "all:wireguard"]
        real = chains_model.set_failover_sets
        with mock.patch.object(chains_model, "set_failover_sets", side_effect=real) as save:
            dlg = self.app.open_settings(show=False, choose=choose)
            self.addCleanup(dlg.win.destroy)
            self.assertTrue(dlg.choose())
        save.assert_called_once()
        self.assertEqual(save.call_args[0][1], ["all:amneziawg", "all:wireguard"])
        self.assertEqual(seen["selected"], chains_model.failover_sets(tf.plain_chains()))   # the active ones
        self.assertIs(seen["parent"], dlg.win)                                 # the chooser over the dialog
        self.assertEqual(chains_model.failover_sets(chains_model.load()), ["all:amneziawg", "all:wireguard"])
        self.assertIn("Все AmneziaWG", dlg.lbl_sets.cget("text"))
        self.assertEqual(dlg.lbl_error.cget("text"), "")

    def test_a_refusal_is_shown_in_the_dialog(self):
        before = chains_model.failover_sets(self.app.data)
        with mock.patch.object(chains_model, "set_failover_sets", side_effect=ValueError("не тот набор")):
            dlg = self.app.open_settings(show=False, choose=lambda *a, **kw: ["all:vless"])
            self.addCleanup(dlg.win.destroy)
            self.assertFalse(dlg.choose())
        self.assertIn("не тот набор", dlg.lbl_error.cget("text"))
        self.assertEqual(chains_model.failover_sets(chains_model.load()), before)

    def test_cancelled_chooser_saves_nothing(self):
        with mock.patch.object(chains_model, "set_failover_sets") as save:
            dlg = self.app.open_settings(show=False, choose=lambda *a, **kw: None)
            self.addCleanup(dlg.win.destroy)
            self.assertFalse(dlg.choose())
        save.assert_not_called()


class StandardToggleTest(_Console):
    N_SUBS = 0

    def setUp(self):
        super().setUp()
        p = mock.patch.object(chains_failover, "standard_problem", return_value="")
        p.start()
        self.addCleanup(p.stop)
        self.app.render()

    def std(self, cid=None):
        return self.app.widgets[f"std:{cid or self.cid}"]

    def test_on(self):
        apply = fake_apply
        self.assertEqual(self.std().cget("text"), "Стандартная отказоустойчивость (3 цепи)")
        self.assertFalse(self.std().var.get())
        with mock.patch.object(chains_failover, "apply_standard", side_effect=apply) as ap:
            self.std().invoke()
        ap.assert_called_once()
        self.assertEqual(ap.call_args[0][1]["id"], self.cid)
        self.assertIn("включена", self.status())
        self.assertIn("сабцепочек 2", self.status())
        self.assertTrue(chains_failover.is_standard(self.stored()))
        self.assertTrue(self.std().var.get())                                  # redrawn on
        self.assertEqual(len(self.app.widgets[f"units:{self.cid}"].rows), 3)

    def test_on_refused(self):
        with mock.patch.object(chains_failover, "apply_standard", side_effect=ValueError("нет мостов")):
            self.std().invoke()
        self.assertIn("нет мостов", self.status())
        self.assertFalse(self.std().var.get())
        self.assertNotIn("subs", self.stored())

    def test_gray_with_the_reason(self):
        with mock.patch.object(chains_failover, "standard_problem", return_value="bridge1 закреплён 🔒"), \
                mock.patch.object(chains_failover, "apply_standard") as ap:
            self.app.render()
            gray = self.app.tk.Label(self.app.root, fg=self.app.widgets["std:" + self.cid].cget("fg"))
            self.assertEqual(gray.cget("fg"), self.app.tk.Label(self.app.root, fg="#6c7086").cget("fg"))
            self.assertFalse(self.app.toggle_standard(self.cid, True))
        ap.assert_not_called()
        self.assertIn("нельзя: bridge1 закреплён 🔒", self.status())

    def test_off_asks_and_clears(self):
        c = self.chain()
        fake_apply(self.app.data, c)
        self.app.commit()
        self.assertTrue(self.std().var.get())
        real = chains_failover.clear_standard
        with mock.patch.object(chains_failover, "clear_standard", side_effect=real) as clear:
            self.assertFalse(self.app.toggle_standard(self.cid, False, ask=lambda text: False))
            clear.assert_not_called()
            asked = []
            self.assertTrue(self.app.toggle_standard(self.cid, False, ask=lambda text: asked.append(text) or True))
        clear.assert_called_once()
        self.assertIn("Удалить все сабцепочки", asked[0])
        self.assertNotIn("subs", self.stored())
        self.assertFalse(chains_failover.is_standard(self.stored()))
        self.assertIn("выключена", self.status())


class SelectModeTest(_Console):
    N_SUBS = 0

    def test_buttons_only_in_the_mode(self):
        app = self.app
        self.assertEqual(app.cb_select.cget("text"), "Выбор")
        self.assertEqual(app.btn_select_sp.winfo_manager(), "")
        self.assertEqual(app.btn_select_std.winfo_manager(), "")
        self.assertNotIn(f"select:{self.cid}", app.widgets)
        app.cb_select.invoke()
        self.assertTrue(app.select_mode)
        self.assertEqual(app.btn_select_sp.winfo_manager(), "pack")
        self.assertEqual(app.btn_select_std.winfo_manager(), "pack")
        self.assertEqual(app.btn_select_sp.cget("text"), "Выделить цепочки SystemProfile")
        self.assertEqual(app.btn_select_std.cget("text"), "Включить Стандарт. отказоустойчивость")
        self.assertIn(f"select:{self.cid}", app.widgets)
        self.assertIn(f"select:{self.cid2}", app.widgets)
        app.widgets[f"select:{self.cid2}"].invoke()
        self.assertEqual(app.selected, [self.cid2])
        app.cb_select.invoke()                                                  # off: all gone
        self.assertFalse(app.select_mode)
        self.assertEqual(app.selected, [])
        self.assertEqual(app.btn_select_sp.winfo_manager(), "")
        self.assertNotIn(f"select:{self.cid2}", app.widgets)

    def test_select_system_profile_and_turn_on(self):
        app = self.app
        app.set_select_mode(True)
        with mock.patch.object(chains_model, "system_profile_chains", return_value=[self.cid2]) as sp:
            self.fire(app.btn_select_sp, "<Button-1>")
        sp.assert_called_once()
        self.assertEqual(app.selected, [self.cid2])
        self.assertTrue(app.widgets[f"select:{self.cid2}"].var.get())
        self.assertFalse(app.widgets[f"select:{self.cid}"].var.get())
        self.assertIn("SystemProfile: 1", self.status())

        with mock.patch.object(chains_failover, "apply_standard", side_effect=fake_apply) as ap, \
                mock.patch.object(chains_failover, "standard_problem", return_value=""):
            self.fire(app.btn_select_std, "<Button-1>")
        self.assertEqual([c[0][1]["id"] for c in ap.call_args_list], [self.cid2])
        self.assertIn("включена: 1 из 1", self.status())
        self.assertTrue(chains_failover.is_standard(self.stored(self.cid2)))
        self.assertFalse(chains_failover.is_standard(self.stored(self.cid)))

    def test_turn_on_reports_where_not(self):
        app = self.app
        app.set_select_mode(True)
        app.select_chain(self.cid, True)
        app.select_chain(self.cid2, True)

        def apply(data, chain, nodes=(), apps=None, busy=()):
            if chain["id"] == self.cid:
                raise ValueError("нет мостов")
            return fake_apply(data, chain)
        with mock.patch.object(chains_failover, "apply_standard", side_effect=apply) as ap, \
                mock.patch.object(chains_failover, "standard_problem", return_value=""):
            res = app.standard_selected()
        self.assertEqual(ap.call_count, 2)
        self.assertEqual(res["ok"], [self.cid2])
        self.assertEqual([x for x, _ in res["fail"]], [self.cid])
        text = self.status()
        self.assertIn("1 из 2", text)
        self.assertIn("нет мостов", text)
        self.assertIn(self.stored(self.cid2)["name"], text)

    def test_nothing_selected(self):
        self.app.set_select_mode(True)
        with mock.patch.object(chains_failover, "apply_standard") as ap:
            self.fire(self.app.btn_select_std, "<Button-1>")
        ap.assert_not_called()
        self.assertEqual(self.status(), "Ничего не выбрано")


class WrappersTest(unittest.TestCase):
    def test_unit_view_of_a_sub(self):
        d = chains_with_subs(1)
        c = d["chains"][0]
        view = chains_subs_ui.unit_view(c, "unit-2", {"units": [{"id": "unit-2", "ok": True, "ms": 70}]}, tf.NODES,
                                        None, d)
        self.assertEqual([h.ref for h in view.hops], ["Proxy-2", "Proxy-77"])
        self.assertTrue(all(h.ok for h in view.hops))
        self.assertEqual(view.can_left, (False, ""))


if __name__ == "__main__":
    unittest.main()
