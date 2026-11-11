"""Program start (11.11.2026): the nodes the chains wait for start first (hop 1 candidates / bridges, other hops,
exit nodes), reserved nodes stay out, and two "⏱ [Autostart]" timing lines go to the host log and logs/startup.log."""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
import settings_manager
from tests.gui_base import _Base

URL = "vless://11111111-2222-3333-4444-555555555555@a.example:443#x"


def _chains():
    return {"version": 1, "counter": 3, "set_counter": 1,
            "sets": [{"id": "set-1", "name": "Fav", "type": "vless", "proxies": ["s-fav"]}],
            "chains": [
                {"id": "chain-1", "name": "Auto", "auto": True, "port": 1901,
                 "hops": [{"kind": "proxy", "ref": "s-hop1", "auto": True, "pool": ["s-pool"], "sets": ["set-1"]},
                          {"kind": "proxy", "ref": "s-hop2"}]},
                {"id": "chain-2", "name": "Manual", "auto": False, "port": 1902,
                 "hops": [{"kind": "proxy", "ref": "s-manual"}, {"kind": "proxy", "ref": "s-manual2"}]},
                {"id": "chain-3", "name": "All", "auto": True, "port": 1903,
                 "hops": [{"kind": "proxy", "ref": "s-hop1", "sets": ["all:vless"]},
                          {"kind": "proxy", "ref": "s-hop2"}]},
            ]}


class AutostartOrderTest(_Base):
    def setUp(self):
        super().setUp()
        settings_manager.set_setting("chains", _chains())
        self.logged = []
        self.app._log = self.logged.append

    def proxy(self, port, sid, system=False):
        inst = self.add_proxy(port, sid, system=system)
        inst.cfg["sid"] = sid
        inst.cfg["url"] = URL
        return inst

    def test_tiers_of_auto_chains_only(self):
        exit_ = self.proxy(1310, "s-exit")
        exit_.cfg["chain_bridge"] = {"chain": "chain-1", "port": 2001}
        other_exit = self.proxy(1311, "s-exit2")
        other_exit.cfg["chain_bridge"] = {"chain": "chain-2", "port": 2002}
        tiers = gui.chain_start_tiers(self.app.instances)
        self.assertEqual(tiers, {"s-hop1": 0, "s-pool": 0, "s-fav": 0, "s-hop2": 1, "s-exit": 2})

    def test_bad_chains_data_gives_no_tiers(self):
        settings_manager.set_setting("chains", "garbage")
        self.assertEqual(gui.chain_start_tiers(self.app.instances), {})

    def test_chain_nodes_first_then_usual_order(self):
        plain = self.proxy(1300, "s-plain")
        sysn = self.proxy(1018, "s-sys", system=True)
        exit_ = self.proxy(1310, "s-exit")
        exit_.cfg["chain_bridge"] = {"chain": "chain-1", "port": 2001}
        hop2 = self.proxy(1302, "s-hop2")
        manual = self.proxy(1303, "s-manual")
        hop1 = self.proxy(1301, "s-hop1")
        fav = self.proxy(1304, "s-fav")
        self.app.watcher_enabled, self.app.watcher_targets = True, ["all"]
        with mock.patch.object(self.app, "start_proxies_throttled", return_value=7, create=True) as start, \
             mock.patch.object(self.app, "_update_telegram_dispatcher_pool", create=True), \
             mock.patch.object(self.app, "watcher_refresh", create=True), \
             mock.patch.object(self.app, "update_tray_icon", create=True), \
             mock.patch.object(self.app, "_update_header_stats", create=True):
            gui.VlessApp.watcher_initial_start(self.app)
        order = start.call_args[0][0]
        self.assertEqual(order[:4], [hop1, fav, hop2, exit_])      # tier 0 (own order), tier 1, exits
        self.assertEqual(order[4], sysn)                            # then the usual priority
        self.assertEqual(set(order[5:]), {plain, manual})

    def _run_wave(self, insts):
        """The real throttled start with start_async faked: the order of starts and the timing lines."""
        started = []

        def fake_start(inst, callback=None):
            if inst._refuse_reserved(callback):
                return
            started.append(inst)
            inst.running = True
            callback(True)
        self.app.watcher_enabled, self.app.watcher_targets = True, ["all"]
        self.app.start_proxies_throttled = gui.VlessApp.start_proxies_throttled.__get__(self.app)
        with mock.patch.object(gui.ProxyInstance, "start_async", fake_start), \
             mock.patch.object(gui, "START_SPACING_MS", 1), \
             mock.patch.object(gui, "submit_background", lambda fn, *a: fn(*a)), \
             mock.patch.object(self.app, "_update_telegram_dispatcher_pool", create=True), \
             mock.patch.object(self.app, "watcher_refresh", create=True), \
             mock.patch.object(self.app, "update_tray_icon", create=True), \
             mock.patch.object(self.app, "_update_header_stats", create=True):
            gui.VlessApp.watcher_initial_start(self.app)
            for _ in range(200):
                if len(started) >= len(insts):
                    break
                self.app.update()
                self.app.after(5)
            self.app.update()
        return started

    def test_reserved_stays_out_and_timing_lines_are_written(self):
        plain = self.proxy(1300, "s-plain")
        hop1 = self.proxy(1301, "s-hop1")
        pool = self.proxy(1305, "s-pool")
        pool.cfg["chain_reserve"] = {"chain": "chain-9", "name": "R"}       # reserved: never started
        started = self._run_wave([plain, hop1])
        self.assertEqual(started, [hop1, plain])
        self.assertNotIn(pool, started)
        timing = [m for m in self.logged if m.startswith("⏱ [Autostart]")]
        self.assertEqual(len(timing), 2, self.logged)
        self.assertRegex(timing[0], r"^⏱ \[Autostart\] chain nodes: 1 started in \d+\.\d s \(since autostart; ")
        self.assertRegex(timing[1], r"^⏱ \[Autostart\] all: 2 proxies in \d+\.\d s \(since autostart; ")
        log = Path(settings_manager.SETTINGS_FILE).parent / "logs" / "startup.log"
        text = log.read_text("utf-8")
        self.assertIn("chain nodes: 1 started", text)
        self.assertIn("all: 2 proxies", text)

    def test_no_chain_nodes_still_logs_both_lines(self):
        settings_manager.set_setting("chains", {"version": 1, "counter": 0, "chains": []})
        a = self.proxy(1300, "s-a")
        b = self.proxy(1306, "s-b")
        self.assertEqual(self._run_wave([a, b]), [a, b])
        timing = [m for m in self.logged if m.startswith("⏱ [Autostart]")]
        self.assertTrue(timing[0].startswith("⏱ [Autostart] chain nodes: 0 started in "))
        self.assertTrue(timing[1].startswith("⏱ [Autostart] all: 2 proxies in "))

    def test_start_limits(self):
        self.assertGreaterEqual(gui.START_CONCURRENCY, 12)
        self.assertLessEqual(gui.START_CONCURRENCY, 16)
        self.assertLess(gui.START_SPACING_MS, 400)


class TrayIconTest(unittest.TestCase):
    def test_tray_image_is_cached_and_log_is_not(self):
        self.assertIs(gui.make_tray_icon("green"), gui.make_tray_icon("green"))
        self.assertFalse(hasattr(gui._log_via_ref, "cache_info"))     # the same line twice is logged twice


if __name__ == "__main__":
    unittest.main()
