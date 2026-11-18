"""17.11.2026: the QUIT / PING race of the service mods (CHECKPOINT_chains_diag_20261117_0315.xml, finding 1, H3).

A mod got QUIT, set _quitting, but kept its control port open until its chains / TUN stopped (up to 8 s and more) and
answered PING "OK" meanwhile: a new host took the dying copy for a live one and never started the mod. Now:
- PING of a copy that is closing -> "QUITTING" (every client treats a reply other than "OK" as not alive);
- the control port is closed at once on QUIT (before the chains / TUN stop): a new copy can bind it right away;
- mod_host.ensure_running waits for a copy that answers "QUITTING" to go, then starts (and once more if needed).

    .venv\\Scripts\\python.exe -m unittest tests.test_mod_quit_race -v
"""

import os
import queue
import socket
import sys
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
for _d in ("chains", "apps", "profiles"):
    _p = str(ROOT / "mods" / _d)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import apps_console  # noqa: E402
import chains_console  # noqa: E402
import mod_host  # noqa: E402
import profiles_console  # noqa: E402


def _listening_socket() -> socket.socket:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    return srv


def _can_bind(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        s.listen(1)
        return True
    except OSError:
        return False
    finally:
        s.close()


class _SlowStop:
    """watcher.stop that blocks until released (the chains / the TUN going down)."""

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()

    def stop(self):
        self.entered.set()
        self.release.wait(10)


def _bare(cls, **attrs):
    """An instance without __init__ (no Tk, no watcher threads): only what quit / control_reply touch."""
    obj = object.__new__(cls)
    obj._quitting = False
    obj._jobs = queue.SimpleQueue()
    obj._tray = None
    obj.root = mock.MagicMock()
    for k, v in attrs.items():
        setattr(obj, k, v)
    return obj


class _QuitRaceMixin:
    cls = None

    def make(self, **attrs):
        return _bare(self.cls, **attrs)

    def test_ping_ok_then_quitting(self):
        app = self.make(_srv=_listening_socket())
        self.addCleanup(app._srv.close)
        self.assertEqual(app.control_reply("PING"), "OK")
        app._quitting = True
        self.assertEqual(app.control_reply("PING\n"), "QUITTING")

    def test_quit_verb_frees_the_port_before_the_tk_job(self):
        srv = _listening_socket()
        port = srv.getsockname()[1]
        app = self.make(_srv=srv)
        with mock.patch.object(app, "_ui") as ui:
            self.assertEqual(app.control_reply("QUIT"), "OK")
        ui.assert_called_once()                            # quit() itself still runs on the Tk thread
        self.assertTrue(app._quitting)
        self.assertEqual(app.control_reply("PING"), "QUITTING")
        self.assertTrue(_can_bind(port), "the control port must be free right after QUIT")


class ChainsQuitRaceTest(_QuitRaceMixin, unittest.TestCase):
    cls = chains_console.ChainsConsole

    def test_port_is_free_before_the_chains_stopped(self):
        """quit(): the port is free while watcher.stop (stopper.join up to 8 s) is still running."""
        srv = _listening_socket()
        port = srv.getsockname()[1]
        slow = _SlowStop()
        app = self.make(_srv=srv, watcher=slow)
        t = threading.Thread(target=app.quit, daemon=True)
        t.start()
        try:
            self.assertTrue(slow.entered.wait(5))
            self.assertTrue(t.is_alive(), "quit() must still be waiting for the chains")
            self.assertTrue(app._quitting)
            self.assertEqual(app.control_reply("PING"), "QUITTING")
            self.assertTrue(_can_bind(port), "the control port must be free before stopper.join ends")
        finally:
            slow.release.set()
            t.join(10)
        self.assertFalse(t.is_alive())
        app.root.after.assert_called()                     # the window goes after the chains


class AppsQuitRaceTest(_QuitRaceMixin, unittest.TestCase):
    cls = apps_console.AppsConsole if hasattr(apps_console, "AppsConsole") else None

    def setUp(self):
        if self.cls is None:
            self.cls = next(v for v in vars(apps_console).values()
                            if isinstance(v, type) and hasattr(v, "control_reply") and hasattr(v, "_begin_quit"))

    def test_port_is_free_before_the_tun_stopped(self):
        srv = _listening_socket()
        port = srv.getsockname()[1]
        slow = _SlowStop()
        app = self.make(_srv=srv, watcher=slow)
        t = threading.Thread(target=app.quit, daemon=True)
        t.start()
        try:
            self.assertTrue(slow.entered.wait(5))
            self.assertEqual(app.control_reply("PING"), "QUITTING")
            self.assertTrue(_can_bind(port), "the control port must be free before the TUN stopped")
        finally:
            slow.release.set()
            t.join(10)


class ProfilesQuitRaceTest(_QuitRaceMixin, unittest.TestCase):
    cls = None

    def setUp(self):
        self.cls = next(v for v in vars(profiles_console).values()
                        if isinstance(v, type) and hasattr(v, "control_reply") and hasattr(v, "_begin_quit"))

    def make(self, **attrs):                                # pushers: a property over pusher / tags_pusher
        return _bare(self.cls, **attrs)


class ConfirmStartedTest(unittest.TestCase):
    """mod_host.restart_cli -> confirm_started: the new copy must answer (an old copy answering is not it)."""

    def setUp(self):
        self.m = mock.MagicMock(control_port=40999, id="demo")
        self.popen = mock.MagicMock()
        for p in (mock.patch.object(mod_host, "launch_command", return_value=["x"]),
                  mock.patch.object(mod_host, "code_stamp", return_value="new"),
                  mock.patch.object(mod_host, "_inside_bundle", return_value=False)):
            p.start()
            self.addCleanup(p.stop)

    def test_new_copy_answers(self):
        replies = {"PING": iter([None, "OK"]), "VERSION": iter(["new"])}
        with mock.patch.object(mod_host, "send_control", lambda m, line, timeout=1.0: next(replies[line])):
            self.assertTrue(mod_host.confirm_started(self.m, popen=self.popen, wait=lambda s: None))
        self.popen.assert_not_called()

    def test_old_copy_answering_is_not_enough_one_more_start(self):
        """The old copy still says OK with its old VERSION; halfway - one more start; the new one comes up."""
        def send(m, line, timeout=1.0):
            if line == "PING":
                return "OK"
            return "new" if self.popen.call_count else "old"
        with mock.patch.object(mod_host, "send_control", send):
            self.assertTrue(mod_host.confirm_started(self.m, popen=self.popen, wait=lambda s: None, timeout=4.0))
        self.assertEqual(self.popen.call_count, 1)

    def test_never_up(self):
        with mock.patch.object(mod_host, "send_control", return_value=None):
            self.assertFalse(mod_host.confirm_started(self.m, popen=self.popen, wait=lambda s: None, timeout=2.0))
        self.assertEqual(self.popen.call_count, 1)


class EnsureRunningQuittingTest(unittest.TestCase):
    """mod_host.ensure_running and a copy that answers QUITTING."""

    def setUp(self):
        self.m = mock.MagicMock(control_port=40999, id="demo")
        self.popen = mock.MagicMock()
        p = mock.patch.object(mod_host, "launch_command", return_value=["x"])
        p.start()
        self.addCleanup(p.stop)

    def test_waits_for_the_closing_copy_then_starts(self):
        replies = iter(["QUITTING", "QUITTING", "QUITTING", None, None, "OK"])
        sent = []

        def send(m, line, timeout=1.0):
            r = next(replies)
            sent.append((r, self.popen.call_count))
            return r
        with mock.patch.object(mod_host, "send_control", send):
            self.assertTrue(mod_host.ensure_running(self.m, popen=self.popen, wait=lambda s: None))
        self.assertEqual(self.popen.call_count, 1)
        self.assertEqual([c for r, c in sent if r == "QUITTING"], [0, 0, 0])   # not started while it was closing

    def test_quitting_then_lost_start_is_retried_once(self):
        """The first start lost the port to the closing copy (exited): one more start halfway through timeout."""
        state = {"n": 0}

        def send(m, line, timeout=1.0):
            state["n"] += 1
            if state["n"] == 1:
                return "QUITTING"
            return "OK" if self.popen.call_count >= 2 else None
        with mock.patch.object(mod_host, "send_control", send):
            self.assertTrue(mod_host.ensure_running(self.m, popen=self.popen, wait=lambda s: None, timeout=3.0))
        self.assertEqual(self.popen.call_count, 2)

    def test_silent_port_is_started_once(self):
        with mock.patch.object(mod_host, "send_control", return_value=None):
            self.assertFalse(mod_host.ensure_running(self.m, popen=self.popen, wait=lambda s: None, timeout=1.0))
        self.assertEqual(self.popen.call_count, 1)

    def test_watch_counts_quitting_as_a_miss(self):
        w = mod_host.ServiceWatch([self.m], ensure=lambda m: True, send=lambda m, line: "QUITTING",
                                  settings_get=lambda k, d=None: d)
        with mock.patch.object(mod_host, "kept_services", return_value=[self.m]):
            self.assertEqual(w.check(), [])                 # 1st miss
            self.assertEqual(w.check(), ["demo"])           # WATCH_MISSES -> started


class ViewsCacheTest(unittest.TestCase):
    """chains VIEWS from the control thread: parsed snapshot + reply cached by the revision / nodes / state."""

    def make(self):
        app = _bare(chains_console.ChainsConsole)
        app._tk_thread = object()                          # never the current thread: the control-thread path
        app.data = {"chains": [{"id": "chain-1", "name": "A", "hops": []}]}
        app.apps = None
        app._data_json = chains_console._dump(app.data)
        app._apps_json = chains_console._dump(app.apps)
        app.nodes = []
        app.state = lambda: {"chain-1": {"ok": True}}
        app.view_dict = mock.MagicMock(side_effect=lambda c, data, apps, nodes, state: {"id": c["id"]})
        return app

    def test_same_revision_is_parsed_and_viewed_once(self):
        app = self.make()
        with mock.patch.object(chains_console.json, "loads", wraps=chains_console.json.loads) as loads:
            a = app.control_reply("VIEWS")
            b = app.control_reply("VIEWS")
        self.assertEqual(a, b)
        self.assertEqual(loads.call_count, 2)               # data + apps once, not on every poll
        self.assertEqual(app.view_dict.call_count, 1)

    def test_commit_state_and_nodes_invalidate(self):
        app = self.make()
        app.control_reply("VIEWS")
        app.state = lambda: {"chain-1": {"ok": False}}       # a probe result
        app.control_reply("VIEWS")
        self.assertEqual(app.view_dict.call_count, 2)
        app.nodes = [{"sid": "P-1"}]                          # a new NODE_LIST (replaced whole)
        app.control_reply("VIEWS")
        self.assertEqual(app.view_dict.call_count, 3)
        app.data["chains"].append({"id": "chain-2", "name": "B", "hops": []})
        app._data_json = chains_console._dump(app.data)       # a commit
        reply = app.control_reply("VIEWS")
        self.assertIn("chain-2", reply)

    def test_cache_expires(self):
        app = self.make()
        app.control_reply("VIEWS")
        with mock.patch.object(chains_console.time, "monotonic", return_value=time.monotonic() + 3600):
            app.control_reply("VIEWS")
        self.assertEqual(app.view_dict.call_count, 2)


if __name__ == "__main__":
    unittest.main()
