"""app_window self-healing (webui_proto/backend/app_window.py, 16.11.2026 "иногда при открытии пульт профилей черный
экран"): an attached window takes the server over when the window process that owned it goes, a lost bind race
attaches, the page check (error page / empty #root / blank native surface), the page to reload, single instance
finds our pywebview form and not the Tk console's hidden root of the same title, index.html is never cached.
No window, no server, no network: sockets / HTTP / the server start are fakes."""

from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1] / "webui_proto" / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import app_window as aw  # noqa: E402


class PageUrlTest(unittest.TestCase):
    def test_keeps_route_and_switches_port(self):
        self.assertEqual(aw.page_url("http://127.0.0.1:8765/main#/mods/apps", 8766, "/main#/overview"),
                         "http://127.0.0.1:8766/main#/mods/apps")
        self.assertEqual(aw.page_url("http://127.0.0.1:8765/profiles", 8765, "/profiles"),
                         "http://127.0.0.1:8765/profiles")
        self.assertEqual(aw.page_url("http://127.0.0.1:8765/?app=profiles", 8770, "/"),
                         "http://127.0.0.1:8770/?app=profiles")

    def test_error_page_or_nothing_goes_to_start(self):
        self.assertEqual(aw.page_url("chrome-error://chromewebdata/", 8765, "/profiles"),
                         "http://127.0.0.1:8765/profiles")
        self.assertEqual(aw.page_url(None, 8767, "/"), "http://127.0.0.1:8767/")
        self.assertEqual(aw.page_url("https://example.com/x", 8765, "/profiles"), "http://127.0.0.1:8765/profiles")


class PageVerdictTest(unittest.TestCase):
    def test_verdicts(self):
        v = aw.page_verdict
        self.assertEqual(v("chrome-error://chromewebdata/", -1, 120, 0.0), "error")
        self.assertEqual(v("http://127.0.0.1:8765/profiles", 0, 0, 1.0), "empty")
        self.assertEqual(v("http://127.0.0.1:8765/profiles", -1, 0, None), "empty")
        self.assertEqual(v(None, None, 0, None), "unknown")
        self.assertEqual(v("http://127.0.0.1:8765/profiles", 2, 400, 0.55), "ok")
        self.assertEqual(v("http://127.0.0.1:8765/profiles", 2, 400, None), "ok")      # no capture: no verdict
        self.assertEqual(v("http://127.0.0.1:8765/profiles", 2, 400, 1.0), "blank")
        # "Загрузка..." on the dark page is almost all background - not a blank surface
        self.assertEqual(v("http://127.0.0.1:8765/profiles", 1, len("Загрузка..."), 1.0), "ok")
        self.assertEqual(v("http://127.0.0.1:8765/profiles", 2, 400, 0.9993), "ok")
        self.assertEqual(v("http://127.0.0.1:8765/profiles", 1, 0, 1.0), "loading")   # mounted, no text yet

    def test_page_ready(self):
        self.assertTrue(aw.page_ready(2, 10))
        self.assertTrue(aw.page_ready(-1, 0))           # the browser's own page: show it, the check reloads
        self.assertFalse(aw.page_ready(0, 0))
        self.assertFalse(aw.page_ready(1, 0))           # Suspense fallback null / nothing painted yet
        self.assertFalse(aw.page_ready(None, 0))


class BgRatioTest(unittest.TestCase):
    BGRA = bytes((0x18, 0x13, 0x11, 0xFF))

    def test_all_background(self):
        self.assertEqual(aw.bg_ratio(self.BGRA * 100), 1.0)
        self.assertEqual(aw.bg_ratio(bytes((0x18, 0x13, 0x11, 0x00)) * 10), 1.0)   # alpha 0 in a GDI capture

    def test_mixed(self):
        raw = self.BGRA * 3 + bytes((0xFF, 0xFF, 0xFF, 0xFF))
        self.assertAlmostEqual(aw.bg_ratio(raw), 0.75)
        self.assertEqual(aw.bg_ratio(bytes((0x11, 0x13, 0x18, 0xFF)) * 4), 0.0)   # RGB order is not BGR

    def test_empty(self):
        self.assertIsNone(aw.bg_ratio(b""))

    def test_crop_drops_the_frame_line(self):
        """pywebview's 1 px DWM frame inside the client area (sandbox capture: 5962 px of (49,51,56) on the edges
        of a hidden WebView2) must not hide a blank surface."""
        w, h, edge = 10, 8, bytes((0x38, 0x33, 0x31, 0xFF))
        raw = b"".join((edge if x in (0, w - 1) or y in (0, h - 1) else self.BGRA) for y in range(h) for x in range(w))
        self.assertLess(aw.bg_ratio(raw), 0.9)
        inner = aw.crop(raw, w, h, 1)
        self.assertEqual(len(inner), (w - 2) * (h - 2) * 4)
        self.assertEqual(aw.bg_ratio(inner), 1.0)
        self.assertEqual(aw.crop(raw, w, h, 5), b"")


class PickFormTest(unittest.TestCase):
    def test_tk_root_with_the_same_title_is_skipped(self):
        cands = [(11, "TkTopLevel", False), (22, "WindowsForms10.Window.8.app.0.aec740_r16_ad1", True)]
        self.assertEqual(aw.pick_form(cands), 22)
        self.assertEqual(aw.pick_form([(11, "TkTopLevel", False)]), 0)
        self.assertEqual(aw.pick_form([]), 0)

    def test_visible_form_first(self):
        cands = [(5, "WindowsForms10.Window.8.app.0.x", False), (6, "WindowsForms10.Window.8.app.0.y", True)]
        self.assertEqual(aw.pick_form(cands), 6)
        self.assertEqual(aw.pick_form(cands[:1]), 5)

    def test_focus_existing_uses_the_form(self):
        import inspect
        src = inspect.getsource(aw._focus_existing)
        self.assertIn("_find_form(TITLE)", src)
        self.assertNotIn("FindWindowW", src)


class TakeoverTest(unittest.TestCase):
    def test_free_port_own_server(self):
        started = []
        r = aw.takeover(8765, start=lambda p: started.append(p) or object(), taken=lambda p: False,
                        is_ours=lambda p: None, alive=lambda p: False)
        self.assertEqual(r, (8765, True))
        self.assertEqual(started, [8765])

    def test_lost_the_race_uses_the_winner(self):
        r = aw.takeover(8765, start=lambda p: None, taken=lambda p: False, is_ours=lambda p: {"up": 1},
                        alive=lambda p: True)
        self.assertEqual(r, (8765, False))

    def test_lost_the_race_nothing_there_retries_later(self):
        r = aw.takeover(8765, start=lambda p: None, taken=lambda p: False, is_ours=lambda p: None,
                        alive=lambda p: False)
        self.assertEqual(r, (None, False))

    def test_another_window_already_took_it(self):
        start = mock.Mock()
        r = aw.takeover(8765, start=start, taken=lambda p: True, is_ours=lambda p: {"mode": "live"},
                        alive=lambda p: True)
        self.assertEqual(r, (8765, False))
        start.assert_not_called()

    def test_stranger_on_the_port_next_free_one(self):
        started = []
        r = aw.takeover(8765, start=lambda p: started.append(p) or object(), taken=lambda p: p in (8765, 8766),
                        is_ours=lambda p: None, alive=lambda p: True)
        self.assertEqual(r, (8767, True))
        self.assertEqual(started, [8767])


class _Stop:
    """threading.Event stand-in: wait() -> False `n` times (a tick), then True (stop)."""

    def __init__(self, n):
        self.n = n

    def wait(self, _t):
        self.n -= 1
        return self.n < 0


class ServerWatchTest(unittest.TestCase):
    def test_alive_server_no_switch(self):
        sw, take = mock.Mock(), mock.Mock()
        aw.server_watch(8765, _Stop(5), sw, alive=lambda p: True, take=take)
        sw.assert_not_called()
        take.assert_not_called()

    def test_one_miss_is_not_enough(self):
        seq = iter([True, False, True, False, True])
        take = mock.Mock()
        aw.server_watch(8765, _Stop(5), mock.Mock(), alive=lambda p: next(seq), take=take)
        take.assert_not_called()

    def test_owner_gone_takes_over_and_stops_watching(self):
        sw = mock.Mock()
        take = mock.Mock(return_value=(8765, True))
        aw.server_watch(8765, _Stop(10), sw, alive=lambda p: False, take=take)
        take.assert_called_once_with(8765)
        sw.assert_called_once_with(8765, True)

    def test_other_window_took_over_keeps_watching_new_port(self):
        calls = []
        alive = {8765: False, 8770: True}
        take = mock.Mock(return_value=(8770, False))
        aw.server_watch(8765, _Stop(8), lambda p, own: calls.append((p, own)),
                        alive=lambda p: alive[p], take=take)
        self.assertEqual(calls, [(8770, False)])
        take.assert_called_once()

    def test_nothing_to_take_retries(self):
        take = mock.Mock(return_value=(None, False))
        sw = mock.Mock()
        aw.server_watch(8765, _Stop(6), sw, alive=lambda p: False, take=take)
        self.assertGreaterEqual(take.call_count, 2)
        sw.assert_not_called()

    def test_switch_error_does_not_kill_the_watchdog(self):
        take = mock.Mock(side_effect=[(8770, False), (None, False)])
        with mock.patch.object(aw, "_logger"):
            aw.server_watch(8765, _Stop(4), mock.Mock(side_effect=RuntimeError("closing")),
                            alive=lambda p: False, take=take)
        self.assertEqual(take.call_count, 2)

    def test_real_event_stops(self):
        stop = threading.Event()
        stop.set()
        aw.server_watch(8765, stop, mock.Mock(), alive=lambda p: False, take=mock.Mock())


class RunServerRaceTest(unittest.TestCase):
    """run(): two windows started at the same moment, both saw the port free - the loser attaches."""

    def setUp(self):
        self.p = [mock.patch.object(aw, "_ensure_streams"), mock.patch.object(aw, "_logger"),
                  mock.patch.object(aw, "_single_window", return_value=True),
                  mock.patch.object(aw, "pick_port", return_value=(8765, False))]
        for p in self.p:
            p.start()
        self.saved = (aw.TITLE, aw.START_PATH, aw.MUTEX_NAME, aw.SIZE, aw.APP)

    def tearDown(self):
        for p in reversed(self.p):
            p.stop()
        aw.TITLE, aw.START_PATH, aw.MUTEX_NAME, aw.SIZE, aw.APP = self.saved
        aw._RUN["server"] = None

    def test_lost_bind_attaches(self):
        with mock.patch.object(aw, "_start_server", return_value=None), \
                mock.patch.object(aw, "port_alive", return_value=True), \
                mock.patch.object(aw, "ours", return_value={"up": 1, "mode": "live"}), \
                mock.patch.object(aw, "open_window") as ow:
            self.assertEqual(aw.run(app="profiles"), 0)
        ow.assert_called_once_with(8765)
        self.assertIsNone(aw._RUN["server"])          # attached: the window watches the port

    def test_bind_failed_nothing_there(self):
        with mock.patch.object(aw, "_start_server", return_value=None), \
                mock.patch.object(aw, "port_alive", return_value=False), \
                mock.patch.object(aw, "open_window") as ow, mock.patch("sys.stderr"):
            self.assertEqual(aw.run(app="profiles"), 1)
        ow.assert_not_called()

    def test_own_server(self):
        srv = mock.Mock()
        with mock.patch.object(aw, "_start_server", return_value=srv), \
                mock.patch.object(aw, "open_window") as ow:
            self.assertEqual(aw.run(app="profiles"), 0)
        ow.assert_called_once_with(8765)
        self.assertTrue(srv.should_exit)

    def test_set_app_remembers_app(self):
        aw.set_app("profiles")
        self.assertEqual(aw.APP, "profiles")


class NavigateTest(unittest.TestCase):
    def test_same_url_reload_does_not_use_source(self):
        """WebView2.Source = the current URL is a no-op (no navigation, pywebview's `loaded` stays cleared): the
        reloads go through CoreWebView2.Navigate; pywebview's load_url only where there is no WinForms."""
        import inspect
        src = inspect.getsource(aw._navigate)
        self.assertIn("CoreWebView2.Navigate(url)", src)
        for fn in (aw._reload, aw.open_window):
            self.assertNotIn("win.load_url(", inspect.getsource(fn))

    def test_fallback_without_winforms(self):
        win = mock.Mock()
        win.native.Invoke.side_effect = RuntimeError("no WinForms")
        with mock.patch.dict(sys.modules, {"System": mock.Mock()}):
            aw._navigate(win, "http://127.0.0.1:8765/profiles")
        win.load_url.assert_called_once_with("http://127.0.0.1:8765/profiles")


class TrayTest(unittest.TestCase):
    """16.11.2026 "крестик сворачивает в трей": X hides the window, the show event brings it back, quit exits."""

    def setUp(self):
        self.saved = (aw.TITLE, aw.START_PATH, aw.MUTEX_NAME, aw.SIZE, aw.APP)

    def tearDown(self):
        aw.TITLE, aw.START_PATH, aw.MUTEX_NAME, aw.SIZE, aw.APP = self.saved

    def test_event_names(self):
        self.assertEqual(aw.event_name("main", "show"), "Local\\vless2socks-webui-main-show")
        self.assertEqual(aw.event_name("profiles", "quit"), "Local\\vless2socks-webui-profiles-quit")
        self.assertEqual(aw.event_name("chains", "show", "t1"), "Local\\vless2socks-webui-chains-t1-show")
        with self.assertRaises(ValueError):
            aw.event_name("main", "close")

    def test_instance_tag_separates_a_test_window(self):
        with mock.patch.dict("os.environ", {aw.INSTANCE_ENV: "t9"}):
            aw.set_app("profiles")
        self.assertEqual(aw.MUTEX_NAME, "Local\\vless2socks-webui-profiles-t9")
        self.assertTrue(aw.TITLE.endswith(" [t9]"))
        with mock.patch.dict("os.environ", {aw.INSTANCE_ENV: ""}):
            aw.set_app("main")
        self.assertEqual((aw.MUTEX_NAME, aw.TITLE), ("Local\\vless2socks-webui-main", "vless2socks"))

    def test_close_action(self):
        self.assertEqual(aw.close_action("UserClosing", False), "hide")
        self.assertEqual(aw.close_action(3, False), "hide")
        self.assertEqual(aw.close_action("UserClosing", True), "close")       # the host's "Выход"
        for reason in ("WindowsShutDown", "TaskManagerClosing", "ApplicationExitCall", "", None):
            self.assertEqual(aw.close_action(reason, False), "close", reason)

    def test_show_request_action(self):
        self.assertEqual(aw.show_request_action({"shown": True, "quit": False}), "show")
        self.assertEqual(aw.show_request_action({"shown": False}), "ignore")        # still loading
        self.assertEqual(aw.show_request_action({"shown": True, "quit": True}), "ignore")

    def test_form_closing_hides(self):
        win, args, state = mock.Mock(), mock.Mock(CloseReason="UserClosing", Cancel=False), {"quit": False}
        with mock.patch.object(aw, "_logger"):
            aw._on_form_closing(win, state, args)
        self.assertTrue(args.Cancel)
        win.native.Hide.assert_called_once_with()

    def test_form_closing_on_quit_closes(self):
        win, args = mock.Mock(), mock.Mock(CloseReason="UserClosing", Cancel=False)
        with mock.patch.object(aw, "_logger"):
            aw._on_form_closing(win, {"quit": True}, args)
            aw._on_form_closing(win, {"quit": False}, mock.Mock(CloseReason="WindowsShutDown", Cancel=False))
        self.assertFalse(args.Cancel)
        win.native.Hide.assert_not_called()

    def test_signal_event(self):
        k32, u32 = mock.Mock(), mock.Mock()
        k32.OpenEventW.return_value = 77
        k32.SetEvent.return_value = 1
        self.assertTrue(aw.signal_event("Local\\x", k32, u32))
        k32.OpenEventW.assert_called_once_with(0x0002, False, "Local\\x")
        u32.AllowSetForegroundWindow.assert_called_once_with(0xFFFFFFFF)
        k32.CloseHandle.assert_called_once_with(77)
        k32.OpenEventW.return_value = 0                                    # no window process
        self.assertFalse(aw.signal_event("Local\\y", k32, u32))

    @unittest.skipUnless(sys.platform == "win32", "Win32 events")
    def test_signal_event_real_kernel_object(self):
        import ctypes
        import os
        k32 = ctypes.windll.kernel32
        k32.CreateEventW.restype = ctypes.c_void_p
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.WaitForSingleObject.restype = ctypes.c_uint32
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        name = aw.event_name("unittest", "show", "p%d" % os.getpid())
        self.assertFalse(aw.signal_event(name))
        h = k32.CreateEventW(None, False, False, name)
        try:
            self.assertTrue(aw.signal_event(name))
            self.assertEqual(k32.WaitForSingleObject(h, 0), 0)              # signalled
            self.assertEqual(k32.WaitForSingleObject(h, 0), 0x102)          # auto-reset
        finally:
            k32.CloseHandle(h)

    @unittest.skipUnless(sys.platform == "win32", "Win32 windows")
    def test_focus_existing_hidden_sends_show_event(self):
        aw.set_app("profiles")
        with mock.patch.object(aw, "_find_form", return_value=0), mock.patch.object(aw, "_logger"), \
                mock.patch.object(aw, "signal_event", return_value=True) as sig:
            self.assertTrue(aw._focus_existing())
        sig.assert_called_once_with(aw.event_name("profiles", "show"))
        with mock.patch.object(aw, "_find_form", return_value=0), mock.patch.object(aw, "_logger"), \
                mock.patch.object(aw, "signal_event", return_value=False):
            self.assertFalse(aw._focus_existing())                           # closing: no events left

    def test_second_start_hidden_does_not_wait(self):
        with mock.patch.object(aw, "_ensure_streams"), mock.patch.object(aw, "_logger"), \
                mock.patch.object(aw, "_single_window", return_value=False), \
                mock.patch.object(aw, "_focus_existing", return_value=True), \
                mock.patch.object(aw, "_wait_single_window") as wait, mock.patch.object(aw, "open_window") as ow:
            self.assertEqual(aw.run(app="profiles"), 0)
        wait.assert_not_called()
        ow.assert_not_called()

    def test_open_window_wires_close_to_tray(self):
        import inspect
        src = inspect.getsource(aw.open_window)
        self.assertIn("win.native.FormClosing += lambda _s, a: _on_form_closing(win, state, a)", src)
        self.assertIn("target=_tray_events", src)
        tray = inspect.getsource(aw._tray_events)
        self.assertIn('state["quit"] = True', tray)
        self.assertLess(tray.index("close_all()            # a second start"), tray.index("win.destroy()"))


class IndexNoCacheTest(unittest.TestCase):
    def test_index_html_not_cached(self):
        src = (BACKEND / "server.py").read_text(encoding="utf-8")
        self.assertIn('INDEX_HEADERS = {"Cache-Control": "no-cache, no-store, must-revalidate"}', src)
        self.assertIn('FileResponse(DIST / "index.html", headers=INDEX_HEADERS)', src)


class ReloadBackoffTest(unittest.TestCase):
    """16.11.2026: the page reload is never given up - after AUTO_RELOADS quick ones it waits longer and longer."""

    def test_delays(self):
        n = aw.AUTO_RELOADS
        self.assertEqual([aw.reload_delay(i) for i in range(1, n + 1)], [0.0] * n)
        self.assertEqual([aw.reload_delay(n + i) for i in range(1, 6)], [5.0, 10.0, 20.0, 40.0, 60.0])
        self.assertEqual(aw.reload_delay(n + 50), aw.RELOAD_BACKOFF_MAX)


class BlankLadderTest(unittest.TestCase):
    def test_actions(self):
        self.assertEqual([aw.blank_action(s, 0) for s in range(6)],
                         ["resize", "nudge", "reload", "recreate", "resize", "resize"])
        self.assertEqual(aw.blank_action(3, aw.MAX_RECREATE), "resize")    # recreate capped per window

    def test_delays_grow_and_cap(self):
        d = [aw.blank_delay(s) for s in range(10)]
        self.assertEqual(d[:4], [1.0, 1.5, 5.0, 6.0])
        self.assertTrue(all(a <= b for a, b in zip(d[3:], d[4:])))
        self.assertEqual(aw.blank_delay(100), 30.0)


class SurfaceWatchTest(unittest.TestCase):
    """16.11.2026 11:58: windows restored from minimized stayed blank (page loaded, visible, idle): the watch looks
    at the surface after a restore and repairs it until it paints."""

    def run_watch(self, ratios, page=("http://127.0.0.1:8765/main", 2, 400), ok=True, kicks=0):
        state = {"ok_logged": ok}
        stop = threading.Event()
        seq = list(ratios)
        fixes = []

        def capture():
            if not ok:
                raise AssertionError("captured while still loading")
            if not seq:
                stop.set()
                return None
            return seq.pop(0)

        log = mock.Mock()
        with mock.patch.object(aw, "SURFACE_AFTER_SHOW", 0.0), mock.patch.object(aw, "blank_delay", lambda s: 0.0):
            if kicks:
                state["kick"] = threading.Event()
                state["kick"].set()
            if not ok:                              # capture is never called: stop by time
                threading.Timer(0.2, stop.set).start()
            aw.surface_watch(state, stop, capture, lambda: page, fixes.append, log=log, interval=0.001)
        return fixes, log

    def test_blank_is_fixed_step_by_step_then_reset(self):
        fixes, log = self.run_watch([1.0, 1.0, 0.4, 1.0])
        self.assertEqual(fixes, [0, 1, 0])          # resize, nudge; painted -> a new episode starts at resize
        self.assertTrue(any("painted again" in str(c) for c in log.info.call_args_list))

    def test_painted_window_untouched(self):
        fixes, _ = self.run_watch([0.3, None, 0.99, 0.2])
        self.assertEqual(fixes, [])

    def test_not_blank_verdicts_untouched(self):
        self.assertEqual(self.run_watch([1.0, 1.0], page=("http://127.0.0.1:8765/main", 1, 5))[0], [])  # little text
        self.assertEqual(self.run_watch([1.0], page=(None, None, 0))[0], [])                            # no answer
        self.assertEqual(self.run_watch([1.0], page=("chrome-error://chromewebdata/", -1, 300))[0], [])

    def test_still_loading_left_to_the_load_check(self):
        self.assertEqual(self.run_watch([1.0, 1.0], ok=False)[0], [])

    def test_kick_after_restore(self):
        self.assertEqual(self.run_watch([1.0], kicks=1)[0], [0])

    def test_capture_error_survives(self):
        state = {"ok_logged": True}
        stop = threading.Event()
        calls = []

        def capture():
            calls.append(1)
            if len(calls) > 2:
                stop.set()
            raise OSError("no dc")

        aw.surface_watch(state, stop, capture, lambda: (None, None, 0), lambda s: None, log=mock.Mock(),
                         interval=0.001)
        self.assertGreaterEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
