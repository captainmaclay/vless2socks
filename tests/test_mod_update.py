"""Newer code of a mod that carries traffic is never applied by itself (13.11.2026: opening "Цепочки" restarted the
mod and rebuilt all 8 working chains): the stale check, the notice line, "Обновить сейчас" in both mod windows."""

import tkinter as tk
import unittest
from unittest import mock

import mod_update
from tests.test_apps_mod import (FakeHost as AppsFakeHost, FakeTun, NODES as APPS_NODES, _tk_patches as apps_tk,
                                 apps_console, apps_model, apps_watcher, demo_data)
from tests.test_chains_mod import (FakeHost as ChainsFakeHost, FakeWatcher, NODES as CHAIN_NODES,
                                   _tk_patches as chains_tk, chains_console, chains_model, demo_apps, demo_chains)


class StaleTest(unittest.TestCase):
    def test_is_stale(self):
        self.assertFalse(mod_update.is_stale("100", lambda: "100"))
        self.assertTrue(mod_update.is_stale("100", lambda: "200"))
        self.assertFalse(mod_update.is_stale("0", lambda: "200"))         # unknown stamp: never
        self.assertFalse(mod_update.is_stale("100", lambda: "0"))
        self.assertFalse(mod_update.is_stale("100", lambda: (_ for _ in ()).throw(OSError())))

    def test_ask_and_restart(self):
        spawned = []
        spawn = lambda mod_id, background: spawned.append((mod_id, background)) or True
        root = None
        self.assertIsNone(mod_update.ask_and_restart("chains", root, "t", "q", False, ask=lambda: False, spawn=spawn))
        self.assertEqual(spawned, [])
        self.assertTrue(mod_update.ask_and_restart("chains", root, "t", "q", True, ask=lambda: True, spawn=spawn))
        self.assertEqual(spawned, [("chains", True)])
        self.assertFalse(mod_update.ask_and_restart("chains", root, "t", "q", False, ask=lambda: True,
                                                    spawn=lambda *a, **k: False))

    def test_spawn_restart_is_detached_and_hidden(self):
        popen = mock.MagicMock()
        self.assertTrue(mod_update.spawn_restart("chains", background=True, popen=popen))
        args, kw = popen.call_args
        self.assertEqual(args[0][-3:], ["--mod-restart", "chains", "--background"])
        import subprocess
        if hasattr(subprocess, "DETACHED_PROCESS"):
            self.assertTrue(kw["creationflags"] & subprocess.DETACHED_PROCESS)
        self.assertFalse(mod_update.spawn_restart("chains", popen=mock.MagicMock(side_effect=OSError())))


class NoticeTest(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.head = tk.Frame(self.root)
        self.head.pack(fill=tk.X)
        self.body = tk.Frame(self.root)
        self.body.pack(fill=tk.BOTH, expand=True)
        C = dict(chains_console.C)
        self.n = mod_update.UpdateNotice(self.root, self.body, C, lambda v: v, "note", "Обновить сейчас",
                                         lambda: None, button=lambda p, text, color, cmd: tk.Label(p, text=text))

    def test_shown_before_the_body_only_while_stale(self):
        self.assertFalse(self.n.shown)
        self.n.set(True)
        self.assertEqual(self.root.pack_slaves(), [self.head, self.n.frame, self.body])
        self.n.set(False)
        self.assertEqual(self.root.pack_slaves(), [self.head, self.body])

    def test_waits_while_the_body_is_hidden(self):
        self.body.pack_forget()                      # a page covers the window
        self.n.set(True)
        self.assertFalse(self.n.shown)
        self.body.pack(fill=tk.BOTH, expand=True)
        self.n.refresh()
        self.assertTrue(self.n.shown)


class ChainsWindowTest(unittest.TestCase):
    def setUp(self):
        chains_tk(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        apps_model.save(demo_apps())
        chains_model.save(demo_chains())
        self.app = chains_console.ChainsConsole(background=True, host=ChainsFakeHost(), watcher=FakeWatcher())
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app.nodes = CHAIN_NODES
        self.app.render()

    def test_notice_and_update_now(self):
        n = self.app.update_notice
        n.set(True)
        self.assertTrue(n.shown)
        self.assertEqual(n.button.cget("text"), "Обновить сейчас")
        spawned = []
        self.assertIsNone(self.app.update_now(ask=lambda: False, spawn=lambda *a, **k: spawned.append(a)))
        self.assertEqual(spawned, [])                                   # "no": nothing restarts
        self.assertTrue(self.app.update_now(ask=lambda: True,
                                            spawn=lambda mod_id, background: spawned.append((mod_id, background))
                                            or True))
        self.assertEqual(spawned, [("chains", True)])                   # withdrawn: comes back in the background
        self.assertEqual(self.app.lbl_status.cget("text"), chains_console.t("update_started"))

    def test_notice_comes_back_after_the_apps_page(self):
        cid = chains_model.load()["chains"][0]["id"]
        self.app.open_chain_apps(cid)
        self.app.update_notice.set(True)
        self.assertFalse(self.app.update_notice.shown)
        self.app.close_chain_apps()
        self.assertTrue(self.app.update_notice.shown)


class AppsWindowTest(unittest.TestCase):
    def setUp(self):
        apps_tk(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        apps_model.save(demo_data(watcher=False))
        host = AppsFakeHost(APPS_NODES)
        self.app = apps_console.AppsConsole(background=True, host=host,
                                            watcher=apps_watcher.Watcher(FakeTun(), host, spawn=lambda fn: fn()))
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))

    def test_update_now(self):
        self.app.update_notice.set(True)
        self.assertTrue(self.app.update_notice.shown)
        got = []
        self.assertFalse(self.app.update_now(ask=lambda: True, spawn=lambda *a, **k: got.append(a) or False))
        self.assertEqual(self.app.lbl_status.cget("text"), apps_console.t("update_failed"))


if __name__ == "__main__":
    unittest.main()
