"""Self-heal after a network change and for silent TelegramProxies (02.11.2026, SYSTEM_PROFILE_SPEC.md 17.4):
a live xray bound (sendThrough) to an old adapter IP is restarted; a TelegramProxy through which Telegram
gets no answer several times in a row is restarted by the Watcher."""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
from vless2socks import telegram_proxy
from tests.test_system_profile_gui import _Base


class NetworkRouteTest(_Base):
    def setUp(self):
        super().setUp()
        (self.tmp / "runtime").mkdir()
        self.root = mock.patch.object(gui, "ROOT_DIR", self.tmp)
        self.root.start()

    def tearDown(self):
        self.root.stop()
        super().tearDown()

    def xray(self, port, send_through=None, dialer=False):
        out = {"tag": "proxy", "protocol": "vless", "settings": {}}
        if send_through:
            out["sendThrough"] = send_through
        if dialer:
            out["streamSettings"] = {"sockopt": {"dialerProxy": "bridge-hop"}}
        (self.tmp / "runtime" / f"xray-config-{port}.json").write_text(json.dumps({"outbounds": [out]}), "utf-8")

    def test_only_proxies_bound_to_an_old_ip_are_stale(self):
        old = self.add_proxy(1081, "old", system=False)
        new = self.add_proxy(1082, "new", system=False)
        bridged = self.add_proxy(1083, "bridged", system=False)
        explicit = self.add_proxy(1084, "explicit", system=False)
        explicit.cfg["sendThrough"] = "192.168.1.44"
        self.xray(1081, "192.168.1.44")
        self.xray(1082, "192.168.1.199")
        self.xray(1083, dialer=True)
        self.xray(1084, "192.168.1.44")
        phys = "192.168.1.199"
        self.assertEqual([i for i in (old, new, bridged, explicit) if self.app._bound_to_other_ip(i, phys)], [old])

    def test_check_restarts_stale_running_proxies(self):
        old = self.add_proxy(1081, "old", system=False)
        old.running = True
        self.xray(1081, "192.168.1.44")
        routes = "          0.0.0.0          0.0.0.0      192.168.1.1    192.168.1.199     30\n"
        ran = {}

        class NowThread:
            def __init__(self, target, **kw):
                ran["t"] = target

            def start(self):
                ran["t"]()

        with mock.patch("vless2socks.winroute.route_print_default", return_value=routes), \
             mock.patch.object(gui.threading, "Thread", NowThread), \
             mock.patch.object(self.app, "after", side_effect=lambda ms, fn=None: fn and fn()), \
             mock.patch.object(self.app, "restart_proxies_throttled") as restart:
            self.app._check_network_route()
        restart.assert_called_once_with([old])
        self.assertEqual(self.app._phys_ip, "192.168.1.199")


class TelegramHealTest(_Base):
    def test_silent_telegram_proxy_is_restarted_once_per_cooldown(self):
        tg = self.add_proxy(1081, "FINLAND 3", system=False)
        tg.cfg["telegram_proxy"] = True
        tg.running = True
        self.app.watcher_enabled = True
        disp = telegram_proxy.TelegramProxyDispatcher()
        proxy = {"host": "127.0.0.1", "port": 1081, "name": "FINLAND 3"}
        for _ in range(gui.TG_RESTART_FAILS):
            disp.report_result(proxy, False)
        with mock.patch.object(telegram_proxy, "get_tg_dispatcher", return_value=disp), \
             mock.patch.object(gui.ProxyInstance, "restart") as restart:
            self.assertEqual(self.app._restart_failing_telegram(), [tg])
            self.assertEqual(disp.failing(1), [])                       # its streak starts over
            for _ in range(gui.TG_RESTART_FAILS):
                disp.report_result(proxy, False)
            self.assertEqual(self.app._restart_failing_telegram(), [])  # cooldown
        restart.assert_called_once_with(blocking=False)

    def test_watcher_off_leaves_it_alone(self):
        tg = self.add_proxy(1081, "FINLAND 3", system=False)
        tg.cfg["telegram_proxy"] = True
        tg.running = True
        self.app.watcher_enabled = False
        self.assertEqual(self.app._restart_failing_telegram(), [])



class QuickPickTest(unittest.TestCase):
    """02.11.2026 13:34: at start the dispatcher took FINLAND 3, then FINLAND 4 (servers that do not reach
    Telegram), one step per 60 s self-check - Telegram came back only after ~1.5 min. Now a failed self-check
    probes every upstream at once and takes the first that answers."""

    def setUp(self):
        self.disp = telegram_proxy.TelegramProxyDispatcher()
        self.pool = [{"host": "127.0.0.1", "port": p, "name": n, "telegram_proxy": True}
                     for p, n in ((1081, "FINLAND 3"), (1082, "FINLAND 4"), (1099, "FINLAND 7"), (1104, "X"))]
        self.disp.set_pool(self.pool)

    def test_pick_working_takes_the_first_answering_upstream(self):
        answers = {1081: False, 1082: False, 1099: True, 1104: True}
        with mock.patch.object(telegram_proxy, "probe_mtproto",
                               side_effect=lambda h, p, timeout=0: (answers[p], "")) as probe:
            picked = self.disp.pick_working()
        self.assertEqual(picked["port"], 1099)
        self.assertEqual(probe.call_count, 4)                           # all of them, at once
        self.assertEqual(self.disp.peek_active()["port"], 1099)

    def test_none_answering_keeps_the_current_one(self):
        with mock.patch.object(telegram_proxy, "probe_mtproto", return_value=(False, "timeout")):
            self.assertIsNone(self.disp.pick_working())

    def test_failed_self_check_uses_the_quick_pick(self):
        self.disp._running = True
        answers = {9910: False, 1081: False, 1082: False, 1099: True, 1104: False}
        with mock.patch.object(telegram_proxy, "probe_mtproto",
                               side_effect=lambda h, p, timeout=0: (answers.get(p, False), "x")),              mock.patch.object(self.disp, "drop_relays", return_value=0):
            self.disp.listen_port = 9910
            self.assertFalse(self.disp.self_check())
        self.assertEqual(self.disp.peek_active()["port"], 1099)


class SelfCheckPaceTest(_Base):
    def test_fast_until_telegram_answers(self):
        self.assertEqual((gui.TELEGRAM_SELF_CHECK_FAST_S, gui.TELEGRAM_SELF_CHECK_S), (5.0, 60.0))
        good = {"host": "127.0.0.1", "port": 1099, "name": "FINLAND 7"}
        disp = mock.Mock(peek_active=mock.Mock(return_value={"host": "127.0.0.1", "port": 1081}),
                         pick_working=mock.Mock(return_value=None), self_check=mock.Mock(return_value=True),
                         last_self_check=(0, False, "t"))
        with mock.patch.object(telegram_proxy, "get_tg_dispatcher", return_value=disp):
            self.assertFalse(self.app._telegram_self_check())          # start: quick pick, nobody answers yet
            disp.self_check.assert_not_called()
            disp.pick_working.return_value = good
            self.assertTrue(self.app._telegram_self_check())           # quick pick found one: switch now
            disp.drop_relays.assert_called_once()
            self.app._telegram_self_check()                             # answered: the normal 60 s self-check
            disp.self_check.assert_called_once()
        self.assertTrue(self.app._tg_self_check_ok)

    def test_startup_starts_system_telegram_and_bridges_first(self):
        plain = self.add_proxy(1300, "plain", system=False)
        tg = self.add_proxy(1081, "tg", system=False)
        tg.cfg["telegram_proxy"] = True
        sysn = self.add_proxy(1018, "sys")
        for i in (plain, tg, sysn):
            i.cfg["url"] = "vless://11111111-2222-3333-4444-555555555555@a.example:443#x"
        self.app.watcher_enabled, self.app.watcher_targets = True, ["all"]
        with mock.patch.object(self.app, "start_proxies_throttled", return_value=3, create=True) as start,              mock.patch.object(self.app, "_update_telegram_dispatcher_pool", create=True),              mock.patch.object(self.app, "watcher_refresh", create=True):
            gui.VlessApp.watcher_initial_start(self.app)
        self.assertEqual(start.call_args[0][0][:2], [sysn, tg])

if __name__ == "__main__":
    unittest.main()
