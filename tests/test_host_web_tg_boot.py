"""Unit tests for TelegramProxy boot starvation fix and background wakeup in gui.py.

Isolated: temp settings.json / state.json, no live IPC, no live vless2socks, no Tk windows.
"""

from __future__ import annotations

import inspect
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chains_model
import gui
import settings_manager
from vless2socks import telegram_proxy


class _FakeBootHost:
    """Minimal host borrowing VlessApp's real TelegramProxy / maintenance methods (no Tk window)."""

    def __init__(self):
        self.instances = []
        self.logs = []
        self.watcher_enabled = False
        self._hidden = True

    def _log(self, msg: str):
        self.logs.append(msg)

    def watcher_allows(self, inst) -> bool:
        return bool(self.watcher_enabled)


for _m in (
    "_schedule_telegram_self_check",
    "_schedule_telegram_sync",
    "_telegram_maintenance_tick",
    "_telegram_self_check",
    "_telegram_chain_entries",
    "_update_telegram_dispatcher_pool",
    "_sync_telegram_dispatcher",
    "_report_telegram_health",
):
    setattr(_FakeBootHost, _m, inspect.getattr_static(gui.VlessApp, _m))


class _FakeProxy:
    def __init__(self, port: int, *, tg: bool = True, running: bool = True, healthy: bool = True, name: str = ""):
        self._port = port
        self._tg = tg
        self.running = running
        self.healthy = healthy
        self.cfg = {"name": name or f"Proxy-{port}", "listen": f"127.0.0.1:{port}", "telegram_proxy": tg}

    def is_telegram_proxy(self) -> bool:
        return self._tg

    def get_listen(self):
        return ("127.0.0.1", str(self._port))

    def get_display_name(self) -> str:
        return self.cfg["name"]


class TelegramBootPoolsAndWakeupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_tg_boot_"))
        self.settings_file = self.tmp / "settings.json"
        self.state_file = self.tmp / "state.json"
        self.patches = [
            mock.patch.object(settings_manager, "SETTINGS_FILE", self.settings_file),
            mock.patch.object(chains_model, "state_path", return_value=self.state_file),
        ]
        for p in self.patches:
            p.start()
        chains_model._LOAD_CACHE.update(ver=None, data=None)
        self.host = _FakeBootHost()

    def tearDown(self):
        chains_model._LOAD_CACHE.update(ver=None, data=None)
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_pools_are_separate_and_verify_killswitch_uses_killswitch_pool(self):
        f_bg = gui.submit_background(lambda: threading.current_thread().name)
        f_ks = gui.submit_killswitch(lambda: threading.current_thread().name)
        f_tg = gui.submit_telegram(lambda: threading.current_thread().name)

        bg_name = f_bg.result(timeout=3.0)
        ks_name = f_ks.result(timeout=3.0)
        tg_name = f_tg.result(timeout=3.0)

        self.assertTrue(bg_name.startswith("bg"), bg_name)
        self.assertTrue(ks_name.startswith("killswitch"), ks_name)
        self.assertTrue(tg_name.startswith("tg"), tg_name)
        self.assertIsNot(gui._KILLSWITCH_POOL, gui._BACKGROUND_POOL)
        self.assertIsNot(gui._TELEGRAM_POOL, gui._BACKGROUND_POOL)
        self.assertIsNot(gui._TELEGRAM_POOL, gui._KILLSWITCH_POOL)
        self.assertEqual(gui._KILLSWITCH_POOL._max_workers, 3)
        self.assertEqual(gui._TELEGRAM_POOL._max_workers, 2)

        # verify_killswitch submits to submit_killswitch, NOT submit_background
        fake_inst = mock.Mock(running=True, frame=None, app=mock.Mock())
        fake_inst.get_listen.return_value = ("127.0.0.1", "1081")
        with mock.patch.object(gui, "submit_killswitch", return_value="ks-future") as ks_sub, \
                mock.patch.object(gui, "submit_background") as bg_sub:
            res = gui.ProxyInstance.verify_killswitch(fake_inst, manual=False, sync=False)
        self.assertEqual(res, "ks-future")
        ks_sub.assert_called_once()
        bg_sub.assert_not_called()

    def test_saturated_background_and_killswitch_pools_do_not_block_telegram_self_check(self):
        # Ensure pools exist so we know exact max_workers
        gui.submit_background(lambda: None).result(timeout=3.0)
        gui.submit_killswitch(lambda: None).result(timeout=3.0)
        bg_n = gui._BACKGROUND_POOL._max_workers
        ks_n = gui._KILLSWITCH_POOL._max_workers

        release = threading.Event()
        entered_bg = [threading.Event() for _ in range(bg_n)]
        entered_ks = [threading.Event() for _ in range(ks_n)]

        def hold(ev):
            ev.set()
            release.wait(timeout=10.0)

        blockers = []
        try:
            for ev in entered_bg:
                blockers.append(gui.submit_background(hold, ev))
            for ev in entered_ks:
                blockers.append(gui.submit_killswitch(hold, ev))
            for ev in entered_bg + entered_ks:
                self.assertTrue(ev.wait(timeout=3.0), "worker failed to enter hold")

            ran = threading.Event()
            ran_thread = []

            def fake_self_check():
                ran_thread.append(threading.current_thread().name)
                ran.set()
                return True

            self.host._telegram_self_check = fake_self_check
            t0 = time.monotonic()
            fut = self.host._schedule_telegram_self_check(force=True)
            self.assertIsNotNone(fut)
            self.assertTrue(ran.wait(timeout=2.0), "Telegram self-check starved behind jammed pools")
            self.assertTrue(fut.result(timeout=2.0))
            self.assertLess(time.monotonic() - t0, 2.0)
            self.assertTrue(ran_thread[0].startswith("tg"), ran_thread)
        finally:
            release.set()
            for f in blockers:
                f.result(timeout=5.0)

    def test_in_flight_guard_drops_duplicate_self_check_and_sync(self):
        sc_started = threading.Event()
        sc_release = threading.Event()
        sc_calls = []

        def slow_self_check():
            sc_calls.append(1)
            sc_started.set()
            sc_release.wait(timeout=5.0)
            return True

        sync_started = threading.Event()
        sync_release = threading.Event()
        sync_calls = []

        def slow_sync():
            sync_calls.append(1)
            sync_started.set()
            sync_release.wait(timeout=5.0)
            return {"host": "127.0.0.1", "port": 1081}

        self.host._telegram_self_check = slow_self_check
        self.host._sync_telegram_dispatcher = slow_sync

        try:
            f1 = self.host._schedule_telegram_self_check(force=True)
            self.assertIsNotNone(f1)
            self.assertTrue(sc_started.wait(timeout=2.0))
            # Duplicate calls while in flight are dropped even with force=True
            self.assertIsNone(self.host._schedule_telegram_self_check(force=True))
            self.assertIsNone(self.host._schedule_telegram_self_check(force=False))

            s1 = self.host._schedule_telegram_sync()
            self.assertIsNotNone(s1)
            self.assertTrue(sync_started.wait(timeout=2.0))
            self.assertIsNone(self.host._schedule_telegram_sync())
            self.assertIsNone(self.host._schedule_telegram_sync())
        finally:
            sc_release.set()
            sync_release.set()

        self.assertTrue(f1.result(timeout=3.0))
        self.assertEqual(s1.result(timeout=3.0)["port"], 1081)
        self.assertEqual(len(sc_calls), 1)
        self.assertEqual(len(sync_calls), 1)
        self.assertFalse(self.host._tg_self_check_busy)
        self.assertFalse(self.host._tg_sync_busy)

        # Once finished, a new sync can be scheduled again
        s2 = self.host._schedule_telegram_sync()
        self.assertIsNotNone(s2)
        s2.result(timeout=3.0)
        self.assertEqual(len(sync_calls), 2)

    def test_maintenance_tick_runs_when_watcher_disabled_and_hidden(self):
        self.host.watcher_enabled = False
        self.host._hidden = True
        self.host.instances = [_FakeProxy(1081, tg=True, running=True)]

        disp = mock.Mock()
        disp.is_running.return_value = True

        with mock.patch.object(telegram_proxy, "get_tg_dispatcher", return_value=disp), \
                mock.patch.object(self.host, "_schedule_telegram_self_check", return_value="sc-fut") as sched_sc, \
                mock.patch.object(self.host, "_schedule_telegram_sync", return_value="sync-fut") as sched_sync:
            res = self.host._telegram_maintenance_tick()
            self.assertEqual(res, "sc-fut")
            sched_sc.assert_called_once_with()
            sched_sync.assert_not_called()

            # When dispatcher is not yet running, schedules sync even with watcher_enabled=False & _hidden=True
            disp.is_running.return_value = False
            res2 = self.host._telegram_maintenance_tick()
            self.assertEqual(res2, "sync-fut")
            sched_sync.assert_called_once_with()

    def test_update_dispatcher_pool_schedules_quick_pick_immediately_at_boot(self):
        self.host.instances = [_FakeProxy(1081, tg=True, running=True)]
        disp = telegram_proxy.TelegramProxyDispatcher()
        started = []
        disp.is_running = lambda: bool(started)
        disp.start = lambda: started.append(True)
        disp.stop = lambda: started.clear()

        with mock.patch.object(telegram_proxy, "get_tg_dispatcher", return_value=disp), \
                mock.patch.object(telegram_proxy, "enable_file_log"), \
                mock.patch.object(gui.threading, "Thread", side_effect=lambda target, daemon=True: mock.Mock(start=target)), \
                mock.patch.object(self.host, "_schedule_telegram_self_check") as sched_sc:
            self.host._update_telegram_dispatcher_pool()
            self.assertEqual(len(started), 1)
            sched_sc.assert_called_once_with(force=True)

            # Subsequent pool update while _tg_self_check_ok is still False still schedules (non-forced)
            sched_sc.reset_mock()
            self.host._update_telegram_dispatcher_pool()
            sched_sc.assert_called_once_with(force=False)

            # Once self-check succeeded and dispatcher is already running, no extra schedule needed
            sched_sc.reset_mock()
            self.host._tg_self_check_ok = True
            self.host._update_telegram_dispatcher_pool()
            sched_sc.assert_not_called()

    def test_self_check_probes_chains_and_picks_working_chain_without_stale_state(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", 0))
            sock.listen(5)
            open_port = sock.getsockname()[1]

            data = chains_model.empty()
            c = chains_model.new_chain(data, hops=[{"kind": "proxy", "ref": "Proxy-1"}], name="Boot Chain")
            c["port"] = 1888
            chains_model.set_telegram_proxy(data, c["id"], True)
            chains_model.save(data)
            # Stale state.json claiming chain is NOT running
            chains_model.save_state({c["id"]: {"running": False, "ok": False}})

            patched_data = chains_model.load()
            patched_data["chains"][0]["port"] = open_port

            disp = telegram_proxy.TelegramProxyDispatcher()
            probe_calls = []
            orig_entries = self.host._telegram_chain_entries

            def spy_entries(probe=False):
                probe_calls.append(probe)
                return orig_entries(probe=probe)

            self.host._telegram_chain_entries = spy_entries

            with mock.patch.object(chains_model, "load_cached", return_value=patched_data), \
                    mock.patch.object(telegram_proxy, "get_tg_dispatcher", return_value=disp), \
                    mock.patch.object(telegram_proxy, "probe_mtproto",
                                      side_effect=lambda h, p, timeout=0: (p == open_port, "resPQ")):
                ok = self.host._telegram_self_check()
                self.assertTrue(ok)
                self.assertTrue(self.host._tg_self_check_ok)
                self.assertEqual(probe_calls, [True])
                self.assertEqual([p["port"] for p in disp.get_pool()], [open_port])
                self.assertEqual(disp.peek_active()["port"], open_port)
                self.assertTrue(disp._health[("127.0.0.1", open_port)])
        finally:
            sock.close()

    def test_report_telegram_health_uses_probe_false_on_caller_thread_and_offloads_probe_true(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", 0))
            sock.listen(5)
            open_port = sock.getsockname()[1]

            data = chains_model.empty()
            c = chains_model.new_chain(data, hops=[{"kind": "proxy", "ref": "Proxy-1"}], name="NonBlocking Chain")
            c["port"] = 1889
            chains_model.set_telegram_proxy(data, c["id"], True)
            chains_model.save(data)
            patched_data = chains_model.load()
            patched_data["chains"][0]["port"] = open_port

            caller_tid = threading.get_ident()
            calls = []
            orig_entries = self.host._telegram_chain_entries

            def spy_entries(probe=False):
                calls.append((probe, threading.get_ident()))
                return orig_entries(probe=probe)

            self.host._telegram_chain_entries = spy_entries
            disp = telegram_proxy.TelegramProxyDispatcher()

            with mock.patch.object(chains_model, "load_cached", return_value=patched_data), \
                    mock.patch.object(telegram_proxy, "get_tg_dispatcher", return_value=disp):
                fut = self.host._report_telegram_health()
                # Caller thread MUST have used probe=False only (no sync TCP probe on GUI thread)
                caller_calls = [probe for probe, tid in calls if tid == caller_tid]
                self.assertEqual(caller_calls, [False])
                self.assertIsNotNone(fut)
                fut.result(timeout=5.0)
                worker_calls = [probe for probe, tid in calls if tid != caller_tid]
                self.assertEqual(worker_calls, [True])
                self.assertTrue(disp._health[("127.0.0.1", open_port)])
                self.assertFalse(self.host._tg_chain_health_busy)
        finally:
            sock.close()

    def test_shutdown_aux_pools_resets_cleanly(self):
        gui.submit_killswitch(lambda: 1).result(timeout=3.0)
        gui.submit_telegram(lambda: 2).result(timeout=3.0)
        self.assertIsNotNone(gui._KILLSWITCH_POOL)
        self.assertIsNotNone(gui._TELEGRAM_POOL)
        gui.shutdown_aux_pools()
        self.assertIsNone(gui._KILLSWITCH_POOL)
        self.assertIsNone(gui._TELEGRAM_POOL)
        # Lazy re-creation works if submitted again
        self.assertEqual(gui.submit_telegram(lambda: 42).result(timeout=3.0), 42)


if __name__ == "__main__":
    unittest.main()
