"""Shared base of the GUI tests: temp store, shortcut and set folders, the real overview methods on a withdrawn
Tk root; since stage 4 of the mods the SystemProfile side is mod "profiles" (mods/profiles/dialogs.py, store.py),
so dialogs() gives a mod Dialogs on the same Tk root with a fake host."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import dialogs as profile_dialogs
import gui
import settings_manager
import store as profile_store
import system_profiles as sp
from tests.test_proxy_groups import _GroupsTestApp, _release_tk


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

    def node_list(self):
        """What the host answers to NODE_LIST for these proxies."""
        return [self.app._node_dict(i) for i in self.app.instances]

    def card_y(self, key):
        self.app.update_idletasks()
        return self.app.overview_view.card_slots[key][0][0]

    def fake_host(self):
        """host_api.HostAPI stand-in of the mod: NODE_LIST from the real proxies, the rest answers ok."""
        host = mock.MagicMock()
        host.node_list.side_effect = self.node_list
        for name in ("node_check_ip", "node_set_on_bridge", "node_show", "node_bridge_setup"):
            getattr(host, name).return_value = {"ok": True}
        return host

    def dialogs(self, host=None, store=None):
        """The mod's Dialogs on this Tk root: nothing shown, background work and Tk calls run inline."""
        host = host or self.fake_host()
        store = store or profile_store.Store(host, spawn=lambda fn, name="": None)
        return profile_dialogs.Dialogs(self.app, store, host, show=False, offscreen=True,
                                       bg=lambda fn: fn(), ui=lambda fn: fn())
