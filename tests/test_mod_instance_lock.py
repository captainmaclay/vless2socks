"""17.11.2026: the instance lock of a mod (mod_host.InstanceLock) - a new copy of a mod starts its traffic work
(Watcher: kill_orphans, the chains / the TUN) only after the previous copy, which got QUIT and freed its control port
at once, is gone; at most PREVIOUS_WAIT_S, then only that process (same pid AND creation time) is killed.

Everything in temp folders and on fakes; the only real processes are short python children of this test.

    .venv\\Scripts\\python.exe -m unittest tests.test_mod_instance_lock -v
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for _var in ("V2S_MOD_PORT_CHAINS", "V2S_MOD_PORT_APPS", "V2S_MOD_PORT_PROFILES"):
    if not os.environ.get(_var):                          # never the running app's 10196..10198
        with socket.socket() as _s:
            _s.bind(("127.0.0.1", 0))
            os.environ[_var] = str(_s.getsockname()[1])
for _d in ("chains", "apps"):
    _p = str(ROOT / "mods" / _d)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import apps_console  # noqa: E402
import chains_console  # noqa: E402
import chains_texts  # noqa: E402
import mod_host  # noqa: E402


class FakeProcs:
    """pid -> (name, created) of the "live" processes; kill removes one (when killable)."""

    def __init__(self, procs=None, killable=True):
        self.procs = dict(procs or {})
        self.killable = killable
        self.killed = []

    def info(self, pid):
        return self.procs.get(int(pid))

    def kill(self, pid):
        self.killed.append(pid)
        if self.killable:
            self.procs.pop(int(pid), None)
        return self.killable


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_lock_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = self.tmp / "chains" / "instance.lock"

    def write(self, rec):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(rec), encoding="utf-8")

    def read(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def lock(self, procs, pid=200, clock=None, log=None):
        clock = clock or FakeClock()
        return mod_host.InstanceLock("chains", path=self.path, pid=pid, info=procs.info, kill=procs.kill,
                                     clock=clock, sleep=clock.sleep, log=log)


class SameProcessTest(unittest.TestCase):
    def test_identity(self):
        p = FakeProcs({100: ("pythonw.exe", 1000.0)})
        self.assertTrue(mod_host.same_process({"pid": 100, "created": 1000.4, "name": "pythonw.exe"}, p.info))
        self.assertTrue(mod_host.same_process({"pid": 100, "created": 1000.0}, p.info))         # name unknown
        self.assertFalse(mod_host.same_process({"pid": 100, "created": 1500.0}, p.info))        # a reused pid
        self.assertFalse(mod_host.same_process({"pid": 100, "created": 1000.0, "name": "xray.exe"}, p.info))
        self.assertFalse(mod_host.same_process({"pid": 101, "created": 1000.0}, p.info))        # gone
        self.assertFalse(mod_host.same_process({"pid": 100, "created": None}, p.info))          # unverifiable
        self.assertFalse(mod_host.same_process(None, p.info))


class TakeTest(_Tmp):
    def test_no_lock_writes_own(self):
        p = FakeProcs({200: ("pythonw.exe", 2000.0)})
        lk = self.lock(p)
        self.assertIsNone(lk.take())
        self.assertEqual(self.read(), {"pid": 200, "created": 2000.0, "name": "pythonw.exe"})
        self.assertEqual(lk.wait_previous(), "none")

    def test_dead_or_reused_previous_is_ignored(self):
        p = FakeProcs({200: ("pythonw.exe", 2000.0), 100: ("chrome.exe", 1900.0)})
        self.write({"pid": 100, "created": 1000.0, "name": "pythonw.exe"})        # pid 100 now someone else's
        self.assertIsNone(self.lock(p).take())
        self.write({"pid": 150, "created": 1000.0, "name": "pythonw.exe"})        # gone
        self.assertIsNone(self.lock(p).take())
        self.assertEqual(p.killed, [])

    def test_own_pid_is_not_previous(self):
        p = FakeProcs({200: ("pythonw.exe", 2000.0)})
        self.write({"pid": 200, "created": 2000.0, "name": "pythonw.exe"})
        self.assertIsNone(self.lock(p).take())

    def test_live_previous(self):
        p = FakeProcs({200: ("pythonw.exe", 2000.0), 100: ("pythonw.exe", 1000.0)})
        self.write({"pid": 100, "created": 1000.0, "name": "pythonw.exe"})
        logs = []
        lk = self.lock(p, log=logs.append)
        self.assertEqual(lk.take()["pid"], 100)
        self.assertEqual(self.read()["pid"], 200)                                  # ours now
        self.assertTrue(any("pid 100" in x for x in logs))

    def test_bad_lock_file(self):
        p = FakeProcs({200: ("pythonw.exe", 2000.0)})
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{oops", encoding="utf-8")
        self.assertIsNone(self.lock(p).take())
        self.assertEqual(self.read()["pid"], 200)


class WaitPreviousTest(_Tmp):
    def setUp(self):
        super().setUp()
        self.write({"pid": 100, "created": 1000.0, "name": "pythonw.exe"})

    def test_waits_until_gone(self):
        p = FakeProcs({200: ("pythonw.exe", 2000.0), 100: ("pythonw.exe", 1000.0)})
        clock = FakeClock()
        lk = self.lock(p, clock=clock)
        lk.take()
        orig = clock.sleep

        def sleep(s):
            orig(s)
            if clock.t >= 5.0:
                p.procs.pop(100, None)                     # the old copy exits after ~5 s
        lk.sleep = sleep
        self.assertEqual(lk.wait_previous(limit=30.0), "gone")
        self.assertGreaterEqual(clock.t, 5.0)
        self.assertLess(clock.t, 6.0)
        self.assertEqual(p.killed, [])
        self.assertIsNone(lk.previous)

    def test_killed_after_limit_only_that_pid(self):
        p = FakeProcs({200: ("pythonw.exe", 2000.0), 100: ("pythonw.exe", 1000.0), 300: ("xray.exe", 1.0)})
        clock = FakeClock()
        logs = []
        lk = self.lock(p, clock=clock, log=logs.append)
        lk.take()
        self.assertEqual(lk.wait_previous(limit=30.0), "killed")
        self.assertEqual(p.killed, [100])
        self.assertGreaterEqual(clock.t, 30.0)
        self.assertIn(300, p.procs)
        self.assertTrue(any("killing" in x for x in logs))

    def test_stuck(self):
        p = FakeProcs({200: ("pythonw.exe", 2000.0), 100: ("pythonw.exe", 1000.0)}, killable=False)
        lk = self.lock(p)
        lk.take()
        self.assertEqual(lk.wait_previous(limit=3.0), "stuck")
        self.assertEqual(p.killed, [100])

    def test_lock_rewritten_after_old_release_race(self):
        """The old copy's release raced our first write (it removed our lock): written again after the wait."""
        p = FakeProcs({200: ("pythonw.exe", 2000.0), 100: ("pythonw.exe", 1000.0)})
        lk = self.lock(p)
        lk.take()
        self.path.unlink()
        p.procs.pop(100)
        self.assertEqual(lk.wait_previous(), "gone")
        self.assertEqual(self.read()["pid"], 200)


class ReleaseTest(_Tmp):
    def test_removes_own_only(self):
        p = FakeProcs({200: ("pythonw.exe", 2000.0)})
        lk = self.lock(p)
        lk.take()
        lk.release()
        self.assertFalse(self.path.exists())
        lk.release()                                       # idempotent

    def test_newer_copy_lock_is_kept(self):
        p = FakeProcs({200: ("pythonw.exe", 2000.0)})
        lk = self.lock(p)
        lk.take()
        self.write({"pid": 300, "created": 3000.0, "name": "pythonw.exe"})
        lk.release()
        self.assertEqual(self.read()["pid"], 300)

    def test_reused_own_pid_with_other_creation_is_kept(self):
        p = FakeProcs({200: ("pythonw.exe", 2000.0)})
        lk = self.lock(p)
        lk.take()
        self.write({"pid": 200, "created": 9000.0, "name": "pythonw.exe"})
        lk.release()
        self.assertTrue(self.path.exists())


class RealProcessTest(_Tmp):
    """The real _proc_info / _kill on a python child of this test (never any other process)."""

    def spawn(self, seconds):
        proc = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"],
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait(5)))
        return proc

    def test_record_and_identity(self):
        proc = self.spawn(30)
        rec = mod_host.process_record(proc.pid)
        self.assertIsNotNone(rec)
        self.assertTrue(mod_host.same_process(rec))
        self.assertFalse(mod_host.same_process(dict(rec, created=rec["created"] - 100)))   # "reused" pid
        proc.kill()
        proc.wait(5)
        self.assertFalse(mod_host.same_process(rec))

    def test_wait_for_a_real_exit(self):
        proc = self.spawn(1.5)
        self.write(mod_host.process_record(proc.pid))
        lk = mod_host.InstanceLock("chains", path=self.path)
        self.assertEqual(lk.take()["pid"], proc.pid)
        t0 = time.monotonic()
        self.assertEqual(lk.wait_previous(limit=20.0), "gone")
        self.assertLess(time.monotonic() - t0, 15.0)
        self.assertEqual(self.read()["pid"], os.getpid())
        lk.release()
        self.assertFalse(self.path.exists())

    def test_real_kill_after_limit(self):
        proc = self.spawn(60)
        self.write(mod_host.process_record(proc.pid))
        lk = mod_host.InstanceLock("chains", path=self.path)
        lk.take()
        self.assertEqual(lk.wait_previous(limit=0.5), "killed")
        self.assertIsNotNone(proc.wait(5))


class AdoptRunningTest(_Tmp):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(mod_host, "RUNTIME_ROOT", self.tmp)
        p.start()
        self.addCleanup(p.stop)
        self.m = mock.MagicMock(id="chains", control_port=40999)

    def test_old_copy_without_lock_is_adopted(self):
        p = FakeProcs({4321: ("pythonw.exe", 1234.0)})
        listener = mock.MagicMock(return_value=4321)
        self.assertEqual(mod_host.adopt_running(self.m, listener=listener, info=p.info), 4321)
        listener.assert_called_once_with(40999)
        self.assertEqual(self.read(), {"pid": 4321, "created": 1234.0, "name": "pythonw.exe"})

    def test_valid_lock_is_kept(self):
        p = FakeProcs({100: ("pythonw.exe", 1000.0)})
        self.write({"pid": 100, "created": 1000.0, "name": "pythonw.exe"})
        listener = mock.MagicMock(return_value=4321)
        self.assertEqual(mod_host.adopt_running(self.m, listener=listener, info=p.info), 100)
        listener.assert_not_called()

    def test_nothing_listening(self):
        self.assertIsNone(mod_host.adopt_running(self.m, listener=lambda port: None, info=FakeProcs().info))
        self.assertFalse(self.path.exists())

    def test_listener_pid_parses_netstat(self):
        out = ("\r\nActive Connections\r\n\r\n  Proto  Local Address          Foreign Address        State           PID\r\n"
               "  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1180\r\n"
               "  TCP    127.0.0.1:10196        0.0.0.0:0              LISTENING       19616\r\n"
               "  TCP    127.0.0.1:10196        127.0.0.1:50000        ESTABLISHED     19616\r\n"
               "  TCP    127.0.0.1:101960       0.0.0.0:0              LISTENING       7\r\n")
        run = mock.MagicMock(return_value=mock.MagicMock(stdout=out))
        self.assertEqual(mod_host.listener_pid(10196, run=run), 19616)
        self.assertIsNone(mod_host.listener_pid(10197, run=run))
        self.assertIsNone(mod_host.listener_pid(1, run=mock.MagicMock(side_effect=OSError)))


class ChainsStartWatcherTest(unittest.TestCase):
    """chains_console._start_watcher: the Watcher starts only after the previous copy is gone."""

    def make(self):
        app = object.__new__(chains_console.ChainsConsole)
        app._quitting = False
        app.watcher = mock.MagicMock()
        return app

    def test_no_lock_starts_at_once(self):
        app = self.make()
        with mock.patch.object(chains_console, "_INSTANCE", None):
            app._start_watcher()
        app.watcher.start.assert_called_once()

    def test_no_previous_starts_at_once(self):
        app = self.make()
        lock = mock.MagicMock(previous=None)
        with mock.patch.object(chains_console, "_INSTANCE", lock):
            app._start_watcher()
        lock.take.assert_called_once()
        app.watcher.start.assert_called_once()
        lock.wait_previous.assert_not_called()

    def test_waits_for_previous(self):
        app = self.make()
        gate = threading.Event()
        started = threading.Event()
        lock = mock.MagicMock(previous={"pid": 1})
        lock.wait_previous.side_effect = lambda: gate.wait(10)
        app.watcher.start.side_effect = lambda: started.set()
        with mock.patch.object(chains_console, "_INSTANCE", lock):
            app._start_watcher()                           # returns at once: the control port answers meanwhile
        self.assertFalse(started.wait(0.3), "the Watcher must not start while the previous copy lives")
        gate.set()
        self.assertTrue(started.wait(5))

    def test_quit_while_waiting_never_starts(self):
        app = self.make()
        done = threading.Event()
        lock = mock.MagicMock(previous={"pid": 1})

        def wait():
            app._quitting = True
            done.set()
        lock.wait_previous.side_effect = wait
        with mock.patch.object(chains_console, "_INSTANCE", lock):
            app._start_watcher()
        self.assertTrue(done.wait(5))
        time.sleep(0.2)
        app.watcher.start.assert_not_called()

    def test_exit_soon_releases_the_lock(self):
        lock = mock.MagicMock()
        exited = threading.Event()
        with mock.patch.object(chains_console.os, "_exit", side_effect=lambda code: exited.set()):
            chains_console._exit_soon(0.05, lock)
            self.assertTrue(exited.wait(5))
        lock.release.assert_called_once()


class AppsStartUpTest(unittest.TestCase):
    """apps_console._start_workers: the TUN watcher (start_up) only after the previous copy is gone."""

    def run_start_up(self, lock, quitting_after_wait=False):
        app = object.__new__(apps_console.AppsConsole)
        app._quitting = False
        app.watcher = mock.MagicMock(tun=None)
        app._check_task = mock.MagicMock(return_value="ok")
        order = []
        app._check_task.side_effect = lambda: order.append("check") or "ok"
        app.watcher.start.side_effect = lambda: order.append("start")
        if lock is not None:
            def wait():
                order.append("wait")
                app._quitting = quitting_after_wait
            lock.wait_previous.side_effect = wait
        threads = []
        fake_thread = lambda target=None, **kw: threads.append(target) or mock.MagicMock()   # noqa: E731
        with mock.patch.object(apps_console, "_INSTANCE", lock), \
                mock.patch.object(apps_console.threading, "Thread", side_effect=fake_thread), \
                mock.patch.object(apps_console.apps_watcher, "make_tun", return_value="tun"):
            app._start_workers()
            threads[0]()                                   # start_up (the watch loop is never run here)
        return order

    def test_waits_before_the_tun(self):
        lock = mock.MagicMock(previous={"pid": 1})
        self.assertEqual(self.run_start_up(lock), ["wait", "check", "start"])
        lock.take.assert_called_once()

    def test_no_previous(self):
        lock = mock.MagicMock(previous=None)
        self.assertEqual(self.run_start_up(lock), ["check", "start"])

    def test_no_lock(self):
        self.assertEqual(self.run_start_up(None), ["check", "start"])

    def test_quit_while_waiting(self):
        lock = mock.MagicMock(previous={"pid": 1})
        self.assertEqual(self.run_start_up(lock, quitting_after_wait=True), ["wait"])


class ViewsLanguageTest(unittest.TestCase):
    """chains VIEWS cache: a change of the app's language is not served from the cache."""

    def test_language_invalidates(self):
        app = object.__new__(chains_console.ChainsConsole)
        app._tk_thread = object()
        app.data = {"chains": [{"id": "chain-1", "name": "A", "hops": []}]}
        app.apps = None
        app._data_json = chains_console._dump(app.data)
        app._apps_json = chains_console._dump(app.apps)
        app.nodes = []
        app.state = lambda: {}
        app.view_dict = mock.MagicMock(side_effect=lambda c, data, apps, nodes, state: {"id": c["id"]})
        with mock.patch.object(chains_texts, "settings_language", return_value="ru"):
            app._views_reply()
            app._views_reply()
        self.assertEqual(app.view_dict.call_count, 1)
        with mock.patch.object(chains_texts, "settings_language", return_value="en"):
            app._views_reply()
        self.assertEqual(app.view_dict.call_count, 2)


if __name__ == "__main__":
    unittest.main()
