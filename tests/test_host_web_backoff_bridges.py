"""19.11.2026: the Watcher back-off pauses dead bridges / Telegram nodes too (only the last one of the flag still tried
stays exempt; SystemProxy / WorkProxy never pause), and the self-recovery counter is not zeroed inside the
self-recovery restart cycle; the status sweep's health pool is one per process; is_port_alive closes with SO_LINGER 0.

Fake nodes and fake ProxyInstance objects only: no Tk window, no proxy process, a temp settings folder (temp
runtime/watcher_backoff.json and logs/watcher.log)."""

import shutil
import socket
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
import node_backoff as nb
import settings_manager


class FakeNode:
    def __init__(self, sid, port, running=False, healthy=False, system=False, work=False, bridge=False,
                 telegram=False):
        self.cfg = {"sid": sid, "name": f"N{port}", "listen": f"127.0.0.1:{port}"}
        self.running, self.healthy, self.is_transitioning = running, healthy, False
        self._f = (system, work, bridge, telegram)

    def get_display_name(self):
        return self.cfg["name"]

    def get_listen(self):
        return "127.0.0.1", self.cfg["listen"].rpartition(":")[2]

    def is_system_proxy(self):
        return self._f[0]

    def is_work_proxy(self):
        return self._f[1]

    def is_bridge_node(self):
        return self._f[2]

    def is_telegram_proxy(self):
        return self._f[3]


class _TmpState(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_backoff_br_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(settings_manager, "SETTINGS_FILE", self.tmp / "settings.json")
        p.start()
        self.addCleanup(p.stop)
        nb.reset_cache()
        self.addCleanup(nb.reset_cache)
        nb.set_logger(None)
        self.ok = FakeNode("Proxy-1", 1081, running=True, healthy=True)     # the network works

    def fail_round(self, nodes, t, others=()):
        """One failed start of every node in `nodes` (down again after the grace), one sweep over all."""
        for n in nodes:
            nb.note_start(n, True, now=t)
            n.running = n.healthy = False
        t += nb.START_GRACE_S + 1
        nb.sweep([self.ok, *others, *nodes], now=t)
        return t

    def fail_rounds(self, nodes, k, t, others=()):
        for _ in range(k):
            t = self.fail_round(nodes, t, others)
        return t


class BridgeTelegramBackoffTest(_TmpState):
    def _dead_flag_nodes_pause_but_one(self, **flag):
        dead = [FakeNode(f"Proxy-{100 + i}", 1100 + i, **flag) for i in range(9)]
        t = self.fail_rounds(dead, nb.FAIL_LIMIT, 1000.0)
        paused = [n for n in dead if nb.is_paused(n, now=t)]
        tried = [n for n in dead if not nb.is_paused(n, now=t)]
        self.assertEqual(len(paused), 8, "dead nodes of the flag go on the pause like any node")
        self.assertEqual(len(tried), 1, "at least one node of the flag is always tried")
        # the one left keeps failing: it is the last of its flag still tried - never paused
        t = self.fail_rounds(tried, nb.FAIL_LIMIT * 3, t, others=paused)
        self.assertFalse(nb.is_paused(tried[0], now=t))
        return dead, tried[0], t

    def test_nine_dead_bridges_pause_one_kept(self):
        self._dead_flag_nodes_pause_but_one(bridge=True)

    def test_dead_telegram_nodes_pause_one_kept(self):
        self._dead_flag_nodes_pause_but_one(telegram=True)

    def test_dead_bridges_pause_while_a_live_bridge_runs(self):
        live = FakeNode("Proxy-50", 1050, running=True, healthy=True, bridge=True)
        dead = [FakeNode(f"Proxy-{60 + i}", 1060 + i, bridge=True) for i in range(3)]
        t = self.fail_rounds(dead, nb.FAIL_LIMIT, 1000.0, others=[live])
        self.assertTrue(all(nb.is_paused(n, now=t) for n in dead), "a live bridge exists: every dead one pauses")
        self.assertFalse(nb.is_paused(live, now=t), "the live bridge is not paused")
        self.assertTrue(nb._exempt(live, [live, *dead], nb.state(), t), "the last bridge still tried is exempt")

    def test_single_dead_bridge_is_never_paused(self):
        br = FakeNode("Proxy-70", 1070, bridge=True)
        t = self.fail_rounds([br], nb.FAIL_LIMIT * 3, 1000.0)
        self.assertFalse(nb.is_paused(br, now=t), "the only bridge is always tried")

    def test_stoplisted_bridge_does_not_count_as_tried(self):
        stop = FakeNode("Proxy-80", 1080, bridge=True)
        nb.set_stoplisted("Proxy-80", True)
        br = FakeNode("Proxy-81", 1181, bridge=True)
        t = self.fail_rounds([br], nb.FAIL_LIMIT * 2, 1000.0, others=[stop])
        self.assertFalse(nb.is_paused(br, now=t))

    def test_returning_bridge_takes_the_last_role_over(self):
        dead, kept, t = self._dead_flag_nodes_pause_but_one(bridge=True)
        # the pauses end: those 8 are tried again, and the kept one (still failing) pauses now - not the last any more
        t = max(nb.paused_until(n, now=0) for n in dead) + 1
        nb.sweep([self.ok, *dead], now=t)
        self.assertTrue(nb.is_paused(kept, now=t))
        self.assertEqual([n for n in dead if nb.is_paused(n, now=t)], [kept])
        # the 8 fail again: 7 pause, one is kept
        t = self.fail_rounds([n for n in dead if n is not kept], nb.FAIL_LIMIT, t, others=[kept])
        self.assertEqual(sum(not nb.is_paused(n, now=t) for n in dead), 1)

    def test_system_and_work_always_exempt(self):
        live = FakeNode("Proxy-2", 1082, running=True, healthy=True, system=True)
        sysn = FakeNode("Proxy-5", 1085, system=True)
        work = FakeNode("Proxy-6", 1086, work=True)
        work2 = FakeNode("Proxy-7", 1087, work=True)
        t = self.fail_rounds([sysn, work, work2], nb.FAIL_LIMIT * 3, 1000.0, others=[live])
        for n in (sysn, work, work2):
            self.assertFalse(nb.is_paused(n, now=t), n.cfg["sid"])

    def test_ordinary_node_not_exempt(self):
        n = FakeNode("Proxy-9", 1089)
        self.assertFalse(nb._exempt(n, [n], nb.state(), 0.0))
        t = self.fail_rounds([n], nb.FAIL_LIMIT, 1000.0)
        self.assertTrue(nb.is_paused(n, now=t))

    def test_manual_start_clears_a_bridge_pause(self):
        dead = [FakeNode(f"Proxy-{100 + i}", 1100 + i, bridge=True) for i in range(2)]
        t = self.fail_rounds(dead, nb.FAIL_LIMIT, 1000.0)
        p = next(n for n in dead if nb.is_paused(n, now=t))
        self.assertTrue(nb.manual_start(p))
        self.assertFalse(nb.is_paused(p))

    def test_no_pause_while_the_network_is_down(self):
        self.ok.running = self.ok.healthy = False
        dead = [FakeNode(f"Proxy-{100 + i}", 1100 + i, bridge=True) for i in range(3)]
        t = self.fail_rounds(dead, nb.FAIL_LIMIT, 1000.0)
        self.assertFalse(any(nb.is_paused(n, now=t) for n in dead))


class _App:
    def __getattr__(self, name):
        return lambda *a, **k: None


def fake_proxy(**kw):
    """A ProxyInstance without __init__ (no Tk): the attributes the recovery path reads."""
    p = object.__new__(gui.ProxyInstance)
    d = dict(cfg={"sid": "Proxy-3", "url": "vless://x@192.0.2.1:443", "listen": "127.0.0.1:1083"},
             app=_App(), running=True, healthy=True, is_transitioning=False, process=None, frame=None,
             geo_card_label=None, geo_info={"verified": True, "ip": "1.2.3.4"}, _start_time=0.0,
             _consecutive_unhealthy=0, _upstream_failures=0, _recovery_restart_count=0,
             _in_recovery_restart=False, _last_recovery_restart=0.0, _manual_stop=False,
             _ip_confirmed_at=0.0, _bridge_ip_confirmed=None)
    d.update(kw)
    p.__dict__.update(d)
    p._set_state = lambda *a: None
    p._log = lambda *a: None
    p._dispatch_ui = lambda fn: None
    return p


class RecoveryCounterTest(unittest.TestCase):
    def test_pure_rules(self):
        self.assertEqual(gui.recovery_count_on_stop(2, True), 2)
        self.assertEqual(gui.recovery_count_on_stop(2, False), 0)
        self.assertFalse(gui.recovery_stable(gui.STARTUP_GRACE_PERIOD_S - 1, 0), "start grace is no stable run")
        self.assertFalse(gui.recovery_stable(gui.RECOVERY_STABLE_S + 5, 1), "a failed probe pending")
        self.assertTrue(gui.recovery_stable(gui.RECOVERY_STABLE_S, 0))

    def test_stop_inside_recovery_restart_keeps_the_count(self):
        p = fake_proxy(_recovery_restart_count=2, _in_recovery_restart=True)
        started = []
        gui.ProxyInstance._on_stop_success(p, "127.0.0.1", 1083, callback=lambda: started.append(1))
        self.assertEqual(p._recovery_restart_count, 2)
        self.assertFalse(p._in_recovery_restart, "the flag is used up by its stop")
        self.assertEqual(started, [1])
        # the next (ordinary) stop zeroes it
        p.running = True
        gui.ProxyInstance._on_stop_success(p, "127.0.0.1", 1083)
        self.assertEqual(p._recovery_restart_count, 0)

    def test_manual_start_zeroes_the_count(self):
        p = fake_proxy(_recovery_restart_count=3, _in_recovery_restart=True)
        with mock.patch.object(gui.node_backoff, "manual_start", return_value=False):
            gui.ProxyInstance._user_start(p)
        self.assertEqual(p._recovery_restart_count, 0)
        self.assertFalse(p._in_recovery_restart)

    def _recovery_cycle(self, p, now):
        """apply_health_status with a dead upstream (live process past the grace) until the restart is due."""
        p.process = types.SimpleNamespace(poll=lambda: None)
        p.healthy = True
        restarts = []

        def restart(blocking=True):
            # restart_async -> stop_async(callback=start_async) -> _on_stop_success -> start_async
            restarts.append(now)
            p._manual_stop = True
            gui.ProxyInstance._on_stop_success(p, "127.0.0.1", 1083, callback=lambda: None)
            p._manual_stop = False
            p.running, p._start_time = True, now
        p.restart = restart
        with mock.patch.object(gui.time, "time", return_value=now):
            for _ in range(gui.SELF_RECOVERY_FAIL_THRESHOLD):
                gui.ProxyInstance.apply_health_status(p, False)
        return restarts

    def test_counter_reaches_the_max_in_a_recovery_loop(self):
        p = fake_proxy(_start_time=0.0)
        p.is_auto_reconnect_enabled = lambda: True
        p._backoff_blocked = lambda: False
        p.is_bridge_node = lambda: False
        p._bridge_route_active = lambda: False
        now, done = 1000.0, 0
        for cycle in range(gui.MAX_CONSECUTIVE_RECOVERIES + 2):
            # after the restart the start grace / the polls between probes say "alive": no reset any more
            with mock.patch.object(gui.time, "time", return_value=now + 5):
                gui.ProxyInstance.apply_health_status(p, True)
            now += gui.SELF_RECOVERY_COOLDOWN_S + 30
            done += len(self._recovery_cycle(p, now))
        self.assertEqual(done, gui.MAX_CONSECUTIVE_RECOVERIES, "self-recovery stops after the max")
        self.assertEqual(p._recovery_restart_count, gui.MAX_CONSECUTIVE_RECOVERIES)
        # a stable run clears it
        with mock.patch.object(gui.time, "time", return_value=p._start_time + gui.RECOVERY_STABLE_S + 1):
            gui.ProxyInstance.apply_health_status(p, True)
        self.assertEqual(p._recovery_restart_count, 0)


class SweepPoolAndPortTest(unittest.TestCase):
    def test_health_pool_is_one_per_process(self):
        with mock.patch.object(gui, "_HEALTH_POOL", None), mock.patch.object(gui, "_HEALTH_POOL_CLOSED", False):
            a = gui.health_pool()
            self.assertIs(a, gui.health_pool())
            self.assertEqual(a._max_workers, gui.HEALTH_CHECK_WORKERS)
            self.assertEqual(list(a.map(lambda x: x * 2, [1, 2, 3])), [2, 4, 6])
            gui.shutdown_health_pool()
            self.assertIsNone(gui._HEALTH_POOL)
            with self.assertRaises(RuntimeError):
                gui.health_pool()

    def test_is_port_alive_sets_linger_zero(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        self.addCleanup(srv.close)

        def accept():
            try:
                c, _ = srv.accept()
                c.sendall(b"\x05\x00")
                c.recv(16)
                c.close()
            except OSError:
                pass
        th = threading.Thread(target=accept, daemon=True)
        th.start()
        seen = []
        real = gui._no_time_wait

        def spy(sock):
            real(sock)
            seen.append(sock.getsockopt(socket.SOL_SOCKET, socket.SO_LINGER, 8))
        with mock.patch.object(gui, "_no_time_wait", spy):
            self.assertTrue(gui.is_port_alive("127.0.0.1", port, timeout=0.8))
        th.join(2)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][:2], b"\x01\x00", "l_onoff = 1")
        self.assertEqual(seen[0][2:4], b"\x00\x00", "l_linger = 0")
        srv2 = socket.socket()
        srv2.bind(("127.0.0.1", 0))
        free = srv2.getsockname()[1]
        srv2.close()
        self.assertFalse(gui.is_port_alive("127.0.0.1", free, timeout=0.3))


if __name__ == "__main__":
    unittest.main()
