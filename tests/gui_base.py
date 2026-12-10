"""Shared base of the headless host_web tests: temp store, shortcut and set folders, and the real
VlessApp methods without background services or tkinter."""

from __future__ import annotations

import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import gui
import mod_cards
import mod_nodes
import proxy_groups
import settings_manager
from tests import helpers

try:
    import dialogs as profile_dialogs
except ImportError:
    profile_dialogs = None  # optional in headless builds
try:
    import store as profile_store
except ImportError:
    profile_store = None  # optional in headless builds
try:
    import system_profiles as sp
except ImportError:
    sp = None  # optional in headless builds


class _HeadlessTestApp(gui.VlessApp):
    """Lightweight headless VlessApp with real host methods and no background services / tray / IPC."""

    def __init__(self):
        self._ensure_loop_state()
        self._app_log_lock = threading.Lock()
        self.instances = []
        self.current_page = 0
        self.saved = 0
        self.from_threads = []
        self.overview_view_mode = proxy_groups.VIEW_LIST
        self._selection_mode = False
        self._selected = set()
        self._selected_mod = {}
        self._all_mods = []
        self._mods = []
        self._mod_relay = None
        self._restart_services_busy = False
        self._update_downloading = False
        self._latest_release = None
        self._update_status = ""
        self._hidden = False
        self._tray_icon = None
        self._tray_thread = None
        self.wsl_watchdog = None
        # mod "profiles" is live with no profiles; no caches on disk: nothing carries over between tests
        self._node_tags = mod_nodes.NodeTagsStore(None)
        self._mod_cards = mod_cards.CardsStore(cache_root=None)
        helpers.push_cards(self, {"profiles": []})

    def after(self, ms, func=None, *args):
        if func is not None and threading.current_thread() is not threading.main_thread():
            self.from_threads.append((func, args))
            return None
        return super().after(ms, func, *args)

    def save_all(self):
        self.saved += 1

    def refresh_current_page_tabs(self, follow=None):
        pass

    def _update_header_stats(self):
        pass

    def update_tray_icon(self):
        pass

    def _update_telegram_dispatcher_pool(self):
        pass

    def _log(self, msg):
        pass


class _Base(unittest.TestCase):
    """Temp store, shortcut and set folders; real headless VlessApp methods."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vless_sp_gui_"))
        self.patches = [
            mock.patch.object(settings_manager, "SETTINGS_FILE", self.tmp / "settings.json"),
        ]
        if sp is not None:
            self.patches.extend([
                mock.patch.object(sp, "STORE_FILE", self.tmp / "system_profiles.json"),
                mock.patch.object(sp, "SHORTCUT_DIRS", (self.tmp / "Desktop", self.tmp / "ink")),
                mock.patch.object(sp, "CLI_BAT_DIR", self.tmp / "Proxy"),
                mock.patch.object(sp, "GUI_VBS_DIR", self.tmp / "herdrCenter"),
            ])
        for p in self.patches:
            p.start()
        if sp is not None:
            for d in sp.SHORTCUT_DIRS:
                d.mkdir()
        self.app = _HeadlessTestApp()

    def tearDown(self):
        try:
            self.app.destroy()
        except Exception:
            pass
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

    def fake_host(self):
        """host_api.HostAPI stand-in of the mod: NODE_LIST from the real proxies, the rest answers ok."""
        host = mock.MagicMock()
        host.node_list.side_effect = self.node_list
        for name in ("node_check_ip", "node_set_on_bridge", "node_show", "node_bridge_setup"):
            getattr(host, name).return_value = {"ok": True}
        return host

    def dialogs(self, host=None, store=None):
        """The mod's Dialogs: nothing shown, background work runs inline."""
        host = host or self.fake_host()
        store = store or profile_store.Store(host, spawn=lambda fn, name="": None)
        return profile_dialogs.Dialogs(self.app, store, host, show=False, offscreen=True,
                                       bg=lambda fn: fn(), ui=lambda fn: fn())
