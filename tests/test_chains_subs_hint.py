"""The hint of failover sub-chains in the window of mod "chains" (SYSTEM_PROFILE_SPEC.md 15.8 C, C2-а, decision of
the user 10.11.2026): hops 2..N are fixed in the sub-chain mode - a gray line under the units, and the auto / fast /
reserve switches that do not act now ("не действует при сабцепочках"). The window is built withdrawn (never shown,
no focus) as in tests/test_chains_failover.py ConsoleSubsTest."""

import unittest

import tests.test_chains_failover as tf  # noqa: F401  (sys.path of the mod, a free mod port, NODES, fakes)

import apps_model  # noqa: E402
import chains_failover as cf  # noqa: E402
import chains_model  # noqa: E402
import chains_subs_ui  # noqa: E402


class SubsHintTextTest(unittest.TestCase):
    def setUp(self):
        import settings_manager
        settings_manager.set_setting("language", "ru")
        self.d = tf.plain_chains()
        self.c = self.d["chains"][0]

    def test_no_subs_no_hint(self):
        self.c["hops"][1].update({"fast": True})
        self.assertEqual(chains_subs_ui.subs_hint(self.c), "")
        self.assertEqual(chains_subs_ui.inert_hops(self.c), [])

    def test_hint_and_inert_switches(self):
        cf.add_sub(self.c, tf.NODES, None, self.d)
        text = chains_subs_ui.subs_hint(self.c)
        self.assertIn("звенья 2..N фиксированы", text)
        self.assertIn("killswitch", text)
        self.assertNotIn("Не действует", text)                    # nothing on: one line
        self.c["hops"][0]["fast"] = True                           # fast of hop 1
        self.c["hops"][1].update({"auto": True, "pool": ["Proxy-77", "Proxy-3"], "fast": True})
        self.assertEqual(chains_subs_ui.inert_hops(self.c), [(1, ["fast"]), (2, ["авто", "fast"])])
        self.assertIn("\nНе действует при сабцепочках: звено 1 (fast), звено 2 (авто, fast)",
                      chains_subs_ui.subs_hint(self.c))


class ConsoleSubsHintTest(unittest.TestCase):
    def setUp(self):
        import tests.test_chains_mod as tm
        tm._tk_patches(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        apps_model.save(apps_model.empty())
        chains_model.save(tf.plain_chains())
        self.cid = chains_model.load()["chains"][0]["id"]
        self.watcher = tm.FakeWatcher()
        import chains_console
        self.app = chains_console.ChainsConsole(background=True, host=tf.FakeHost(), watcher=self.watcher)
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app.nodes = tf.NODES
        self.app.render()

    def test_hint_under_the_units(self):
        self.assertIsNotNone(self.app.add_sub(self.cid))
        panel = self.app.widgets[f"units:{self.cid}"]
        text = panel.hint.cget("text")
        self.assertIn("звенья 2..N фиксированы", text)
        self.assertNotIn("Не действует", text)
        self.assertEqual(panel.hint.cget("fg"), self.app.tk.Label(self.app.root, fg="#6c7086").cget("fg"))
        # fast of hop 1 on: the same line says it does not act, redrawn in place by the Watcher's write
        chains_model.find(self.app.data, self.cid)["hops"][0]["fast"] = True
        self.app.update_states()
        self.assertIs(self.app.widgets[f"units:{self.cid}"], panel)
        self.assertIn("Не действует при сабцепочках: звено 1 (fast)", panel.hint.cget("text"))
        self.assertTrue(self.app.remove_sub(self.cid, "unit-2", ask=lambda text: True))
        self.assertNotIn(f"units:{self.cid}", self.app.widgets)


if __name__ == "__main__":
    unittest.main()
