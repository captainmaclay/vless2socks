"""host_web/launch.py: "🌐 Новый интерфейс" - the command line of the main window web UI and its start (no real
process: Popen is a recorder, the dev tree is a temp folder)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from host_web import launch


def _tree(root: Path, python=True, script=True, dist=True) -> None:
    if python:
        (root / "webui_proto" / ".venv" / "Scripts").mkdir(parents=True)
        (root / "webui_proto" / ".venv" / "Scripts" / "pythonw.exe").write_text("")
    if script:
        (root / "webui_proto" / "backend").mkdir(parents=True, exist_ok=True)
        (root / "webui_proto" / "backend" / "app_window.py").write_text("")
    if dist:
        (root / "webui_proto" / "frontend" / "dist").mkdir(parents=True, exist_ok=True)
        (root / "webui_proto" / "frontend" / "dist" / "index.html").write_text("")


class LaunchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_dev_command_opens_main_app_live(self):
        _tree(self.root)
        cmd, err = launch.command(frozen=False, root=self.root)
        self.assertIsNone(err)
        self.assertTrue(cmd[0].endswith("pythonw.exe"))
        self.assertEqual(cmd[2:], ["--app", "main", "--mode", "live"])

    def test_dev_missing_parts_give_text(self):
        for kw in ({"python": False}, {"dist": False}, {"script": False}):
            with tempfile.TemporaryDirectory() as d:
                _tree(Path(d), **kw)
                cmd, err = launch.command(frozen=False, root=Path(d))
                self.assertIsNone(cmd)
                self.assertTrue(err)

    def test_frozen_command(self):
        dist = self.root / "webui" / "dist"
        dist.mkdir(parents=True)
        (dist / "index.html").write_text("")
        with mock.patch.object(sys, "executable", str(self.root / "vless2socks.exe")):
            cmd, err = launch.command(frozen=True)
        self.assertIsNone(err)
        self.assertEqual(cmd[1:], ["--webui", "main"])

    def test_open_starts_detached_and_tells_app(self):
        _tree(self.root)
        popen = mock.Mock()
        app = mock.Mock(spec=["_log"])
        ok, msg = launch.open_main_webui(app, popen=popen, frozen=False, root=self.root)
        self.assertTrue(ok)
        popen.assert_called_once()
        self.assertEqual(popen.call_args.kwargs["cwd"], str(self.root))
        app._log.assert_called_once_with(msg)

    def test_open_oserror(self):
        _tree(self.root)
        ok, msg = launch.open_main_webui(None, popen=mock.Mock(side_effect=OSError("x")), frozen=False,
                                         root=self.root)
        self.assertFalse(ok)
        self.assertIn("x", msg)

    def test_texts_both_languages(self):
        self.assertEqual(set(launch.TEXTS["ru"]), set(launch.TEXTS["en"]))


class ProfilesWindowTests(unittest.TestCase):
    """15.11.2026 "меню профилей в отдельном окне": app_window --app profiles (frozen --webui profiles)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_dev_command_app_profiles(self):
        _tree(self.root)
        cmd, err = launch.command(frozen=False, root=self.root, app="profiles")
        self.assertIsNone(err)
        self.assertEqual(cmd[2:], ["--app", "profiles", "--mode", "live"])

    def test_profiles_ignores_route(self):
        _tree(self.root)
        cmd, _ = launch.command(frozen=False, root=self.root, app="profiles", route="mods/profiles")
        self.assertNotIn("--route", cmd)

    def test_frozen_command_app_profiles(self):
        dist = self.root / "webui" / "dist"
        dist.mkdir(parents=True)
        (dist / "index.html").write_text("")
        with mock.patch.object(sys, "executable", str(self.root / "vless2socks.exe")):
            cmd, err = launch.command(frozen=True, app="profiles")
        self.assertIsNone(err)
        self.assertEqual(cmd[1:], ["--webui", "profiles"])

    def test_unknown_app_refused(self):
        with self.assertRaises(ValueError):
            launch.command(frozen=False, root=self.root, app="nope")

    def test_open_chains_webui(self):
        """The chains pop-out (16.11.2026): app_window --app chains, no --route."""
        _tree(self.root)
        popen = mock.Mock()
        ok, _ = launch.open_chains_webui(None, popen=popen, frozen=False, root=self.root)
        self.assertTrue(ok)
        self.assertEqual(popen.call_args.args[0][2:], ["--app", "chains", "--mode", "live"])
        (self.root / "webui" / "dist").mkdir(parents=True)
        (self.root / "webui" / "dist" / "index.html").write_text("")
        with mock.patch.object(sys, "executable", str(self.root / "vless2socks.exe")):
            cmd, err = launch.command(frozen=True, app="chains")
        self.assertIsNone(err)
        self.assertEqual(cmd[1:], ["--webui", "chains"])

    def test_open_profiles_webui(self):
        _tree(self.root)
        popen = mock.Mock()
        ok, _ = launch.open_profiles_webui(None, popen=popen, frozen=False, root=self.root)
        self.assertTrue(ok)
        self.assertEqual(popen.call_args.args[0][2:], ["--app", "profiles", "--mode", "live"])

    def test_open_profiles_webui_uses_test_hook(self):
        """tests/__init__.py: launch.POPEN is a recorder - no real window from a test run."""
        _tree(self.root)
        rec = mock.Mock()
        with mock.patch.object(launch, "POPEN", rec):
            ok, _ = launch.open_profiles_webui(None, frozen=False, root=self.root)
        self.assertTrue(ok)
        rec.assert_called_once()

    def test_window_app(self):
        self.assertEqual(launch.window_app("profiles"), "profiles")
        self.assertIsNone(launch.window_app("apps"))
        self.assertIsNone(launch.window_app("chains"))

    def test_open_mod_view(self):
        opener, show_tk = mock.Mock(), mock.Mock()
        on, off = (lambda k, d=None: True), (lambda k, d=None: False)
        self.assertEqual(launch.open_mod_view("app", "profiles", show_tk=show_tk, get=on, opener=opener), "web")
        opener.assert_called_once_with("app")                 # the profiles window, no route
        opener.reset_mock()
        self.assertEqual(launch.open_mod_view("app", "apps", show_tk=show_tk, get=on, opener=opener), "web")
        opener.assert_called_once_with("app", "mods/apps")    # other mods: the main shell
        opener.reset_mock()
        self.assertEqual(launch.open_mod_view("app", "profiles", show_tk=show_tk, get=off, opener=opener), "tk")
        opener.assert_not_called()
        show_tk.assert_called_once_with()

    def test_main_py_knows_the_profiles_tab(self):
        import main
        self.assertIn("profiles", main.WEBUI_TABS)

    def test_profiles_console_show_default_opens_the_window(self):
        src = (launch.ROOT / "mods" / "profiles" / "profiles_console.py").read_text(encoding="utf-8")
        body = src.split("def show_default(self)", 1)[1].split("\n    def ", 1)[0]
        self.assertIn("open_profiles_webui(", body)
        self.assertNotIn("open_main_webui(", body)


class RouteAndDefaultTests(unittest.TestCase):
    """SPEC main 15 (15.11.2026): --route in argv, settings "webui_default" (no key = True), open_view."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_dev_route_appended(self):
        _tree(self.root)
        cmd, err = launch.command(frozen=False, root=self.root, route="mods/apps/chrome.exe")
        self.assertIsNone(err)
        self.assertEqual(cmd[2:], ["--app", "main", "--mode", "live", "--route", "mods/apps/chrome.exe"])

    def test_frozen_route_appended(self):
        dist = self.root / "webui" / "dist"
        dist.mkdir(parents=True)
        (dist / "index.html").write_text("")
        with mock.patch.object(sys, "executable", str(self.root / "vless2socks.exe")):
            cmd, _ = launch.command(frozen=True, route="mods/profiles")
        self.assertEqual(cmd[1:], ["--webui", "main", "--route", "mods/profiles"])

    def test_bad_routes_dropped(self):
        _tree(self.root)
        for bad in ("", None, "  ", "a b", "x\ny", "m" * (launch.ROUTE_MAX + 1)):
            cmd, _ = launch.command(frozen=False, root=self.root, route=bad)
            self.assertNotIn("--route", cmd, bad)
        self.assertEqual(launch.clean_route("/overview/"), "overview")

    def test_mod_route(self):
        self.assertEqual(launch.mod_route("profiles"), "mods/profiles")
        self.assertEqual(launch.mod_route("apps", "chrome.exe"), "mods/apps/chrome.exe")
        self.assertEqual(launch.mod_route("chains", "chain-3"), "mods/chains/chain-3")
        self.assertEqual(launch.mod_route("apps", "a b/c"), "mods/apps/a%20b%2Fc")

    def test_open_passes_route(self):
        _tree(self.root)
        popen = mock.Mock()
        ok, _ = launch.open_main_webui(None, "mods/chains/c1", popen=popen, frozen=False, root=self.root)
        self.assertTrue(ok)
        self.assertEqual(popen.call_args.args[0][-2:], ["--route", "mods/chains/c1"])

    def test_wants_web(self):
        wants = getattr(launch, "_real_wants_web", launch.wants_web)     # tests/__init__ wraps it (GUI tests: Tk)
        self.assertTrue(wants(lambda k, d=None: d))                       # no key / no default -> True
        self.assertTrue(wants(lambda k, d=None: True))
        self.assertFalse(wants(lambda k, d=None: False))
        with mock.patch.dict("settings_manager.DEFAULT_SETTINGS", {launch.SETTING: True}),                 mock.patch("settings_manager._snapshot", return_value={}):
            self.assertTrue(wants())                                       # the real default: True
        self.assertTrue(wants(mock.Mock(side_effect=OSError("x"))))
        import settings_manager
        import inspect
        self.assertIn('"webui_default": True', inspect.getsource(settings_manager))

    def test_open_view_branches(self):
        opener, show_tk = mock.Mock(), mock.Mock()
        self.assertEqual(launch.open_view("app", "overview", show_tk=show_tk, get=lambda k, d=None: True,
                                          opener=opener), "web")
        opener.assert_called_once_with("app", "overview")
        show_tk.assert_not_called()
        opener.reset_mock()
        self.assertEqual(launch.open_view("app", "overview", show_tk=show_tk, get=lambda k, d=None: False,
                                          opener=opener), "tk")
        opener.assert_not_called()
        show_tk.assert_called_once_with()

    def test_texts_have_the_new_keys(self):
        for lang in ("ru", "en"):
            for key in ("old_view", "opt_title", "opt_desc"):
                self.assertTrue(launch.TEXTS[lang][key])


class _App:
    """The bits of gui.VlessApp the user paths touch; the real methods are bound to it."""
    APPS_MOD_ID, CHAINS_MOD_ID = "apps", "chains"
    APPS_FOCUS_TRIES, APPS_FOCUS_PAUSE_S = 1, 0
    MOD_SERVICE_START_MS = 1500

    def __init__(self, gui, mods):
        self.calls, self._mods = [], mods
        for name in ("open_mod", "open_mod_window", "show_mod_tk", "_open_mod_web", "open_apps_mod",
                     "open_chains_mod", "open_profiles_console",
                     "_show_from_tray", "_show_tk_from_tray", "_show_main_view", "_ipc_on_show", "_start_mods"):
            setattr(self, name, getattr(gui.VlessApp, name).__get__(self))

    def _mod(self, mod_id):
        return next((m for m in self._mods if m.id == mod_id), None)

    _installed_mod = _mod

    def _start_mod_watch(self):              # the service watch thread (mod_host.ServiceWatch): not here
        pass

    def _log(self, msg):
        self.calls.append(("log", msg))

    def after(self, ms, fn=None):
        self.calls.append(("after", ms))
        if fn is not None:
            fn()

    def _do_show(self):
        self.calls.append(("tk_show",))

    def _run_bg(self, name, work):
        work(lambda msg: self.calls.append(("say", msg)))

    def _start_service_mod(self, m):
        self.calls.append(("bg_start", m.id))


class GuiBranchTests(unittest.TestCase):
    """gui.py user paths with "webui_default" on / off - no windows, no processes (all mocked)."""

    @classmethod
    def setUpClass(cls):
        import gui
        cls.gui = gui

    def setUp(self):
        from types import SimpleNamespace

        def mk(i, auto=None):
            return SimpleNamespace(id=i, icon="*", service=True, autostart_setting=auto, control_port=1)
        self.mods = [mk("profiles", auto="profiles_console_autostart"), mk("apps"), mk("chains")]
        self.app = _App(self.gui, self.mods)
        self.opened = []

        self.windows = []

        def fake_open(app=None, route=None, **kw):
            if kw.get("window", "main") == "main":
                self.opened.append(route)
            else:
                self.windows.append(kw["window"])
            return True, ""

        def fake_mod_open(m, show="SHOW", **kw):
            self.app.calls.append(("mod_open", m.id, show))
            return "shown"
        self.patches = [
            mock.patch.object(launch, "open_main_webui", side_effect=fake_open),
            mock.patch.object(self.gui.mod_host, "open_mod", side_effect=fake_mod_open),
            mock.patch.object(self.gui.mod_host, "send_control", return_value="OK"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def web(self, on: bool):
        return mock.patch.object(launch, "wants_web", return_value=on)

    def tk_mod_opens(self):
        return [c for c in self.app.calls if c[0] == "mod_open"]

    def test_tray_show_and_ipc_show_open_web(self):
        with self.web(True):
            self.app._show_from_tray()
            self.app._ipc_on_show()
        self.assertEqual(self.opened, [None, None])
        self.assertNotIn(("tk_show",), self.app.calls)

    def test_tray_show_and_ipc_show_tk_when_off(self):
        with self.web(False):
            self.app._show_from_tray()
            self.app._ipc_on_show()
        self.assertEqual(self.opened, [])
        self.assertEqual(self.app.calls.count(("tk_show",)), 2)

    def test_old_view_tray_item_always_tk(self):
        with self.web(True):
            self.app._show_tk_from_tray()
        self.assertEqual(self.opened, [])
        self.assertIn(("tk_show",), self.app.calls)

    def test_open_mod_web_starts_in_background(self):
        """Mod "profiles": its OWN web window (app_window --app profiles), not the main shell; mod in background."""
        with self.web(True):
            self.app.open_mod("profiles")
        self.assertEqual(self.opened, [])
        self.assertEqual(self.windows, ["profiles"])
        self.assertIn(("bg_start", "profiles"), self.app.calls)
        self.assertEqual(self.tk_mod_opens(), [])

    def test_open_mod_other_mods_go_to_the_shell(self):
        with self.web(True):
            self.app.open_mod("apps")
            self.app.open_mod("chains")
        self.assertEqual(self.opened, ["mods/apps", "mods/chains"])
        self.assertEqual(self.windows, [])

    def test_open_profiles_console_alias_opens_the_window(self):
        with self.web(True):
            self.app.open_profiles_console()
        self.assertEqual(self.windows, ["profiles"])
        self.assertEqual(self.opened, [])

    def test_open_mod_window(self):
        self.assertTrue(self.app.open_mod_window("profiles"))
        self.assertFalse(self.app.open_mod_window("apps"))
        self.assertFalse(self.app.open_mod_window("nope"))
        self.assertEqual(self.windows, ["profiles"])
        self.assertEqual([c for c in self.app.calls if c[0] == "bg_start"], [("bg_start", "profiles")])

    def test_open_mod_tk_when_off(self):
        with self.web(False):
            self.app.open_mod("profiles")
        self.assertEqual(self.opened, [])
        self.assertEqual(self.tk_mod_opens(), [("mod_open", "profiles", "SHOW_TK")])

    def test_focus_openers_web(self):
        with self.web(True):
            self.assertTrue(self.app.open_apps_mod("chrome.exe"))
            self.assertTrue(self.app.open_chains_mod("chain-3"))
        self.assertEqual(self.opened, ["mods/apps/chrome.exe", "mods/chains/chain-3"])
        self.assertEqual(self.tk_mod_opens(), [])
        self.assertIn(("bg_start", "apps"), self.app.calls)
        self.assertIn(("bg_start", "chains"), self.app.calls)

    def test_focus_openers_tk_when_off(self):
        with self.web(False):
            self.app.open_apps_mod("chrome.exe")
            self.app.open_chains_mod("chain-3")
        self.assertEqual(self.opened, [])
        self.assertEqual(self.tk_mod_opens(), [("mod_open", "apps", "SHOW_TK"), ("mod_open", "chains", "SHOW")])

    def test_show_mod_tk_always_tk(self):
        """Web "Открыть окно мода (Tk)": Tk whatever the setting; chains gets SHOW_TK (its SHOW = web)."""
        with self.web(True):
            self.app.show_mod_tk("profiles")
            self.app.show_mod_tk("chains")
            self.app.show_mod_tk("apps", "chrome.exe")
            self.app.show_mod_tk("chains", "chain-3")
        self.assertEqual(self.opened, [])
        self.assertEqual(self.tk_mod_opens(), [("mod_open", "profiles", "SHOW_TK"), ("mod_open", "chains", "SHOW_TK"),
                                               ("mod_open", "apps", "SHOW_TK"), ("mod_open", "chains", "SHOW_TK")])

    def test_autostart_profiles_in_background_when_web(self):
        """Autostart + web default: profiles started in the background AND its own window opened (no Tk)."""
        with self.web(True), mock.patch.object(self.gui.settings_manager, "get_setting", return_value=True):
            self.app._start_mods()
        self.assertEqual(self.tk_mod_opens(), [])
        self.assertEqual(self.windows, ["profiles"])
        self.assertEqual(self.opened, [])
        self.assertEqual([c for c in self.app.calls if c[0] == "bg_start"],
                         [("bg_start", "profiles"), ("bg_start", "apps"), ("bg_start", "chains")])

    def test_autostart_off_no_window(self):
        with self.web(True), mock.patch.object(self.gui.settings_manager, "get_setting", return_value=False):
            self.app._start_mods()
        self.assertEqual(self.windows, [])

    def test_autostart_profiles_opens_window_when_off(self):
        with self.web(False), mock.patch.object(self.gui.settings_manager, "get_setting", return_value=True):
            self.app._start_mods()
        self.assertEqual(self.tk_mod_opens(), [("mod_open", "profiles", "SHOW_TK")])

    def test_mod_not_installed(self):
        with self.web(True):
            self.app.open_mod("nope")
        self.assertEqual(self.opened, [])
        self.assertTrue(any(c[0] == "log" for c in self.app.calls))

    def test_startup_branch_in_source(self):
        """The host start: Tk hidden when web is the default, the web view opened unless the start goes to tray."""
        import inspect
        src = inspect.getsource(self.gui.VlessApp.__init__)
        self.assertIn("if HAS_TRAY and (start_tray or web_default):", src)
        self.assertIn("if web_default and not start_tray:", src)


class QuitWebuiTests(unittest.TestCase):
    """16.11.2026: the X of a web window hides it - the host's "Выход" tells every web window to exit."""

    def test_quit_signals_every_app(self):
        seen = []
        got = launch.quit_webui(signal=lambda n: seen.append(n) or n.endswith("profiles-quit"))
        self.assertEqual(seen, [launch.quit_event_name(a) for a in ("main", "profiles", "chains")])
        self.assertEqual(got, ["profiles"])

    def test_signal_error_does_not_stop_exit(self):
        def boom(_n):
            raise OSError("x")
        self.assertEqual(launch.quit_webui(signal=boom), [])

    def test_names_match_app_window(self):
        backend = Path(__file__).resolve().parents[1] / "webui_proto" / "backend"
        if str(backend) not in sys.path:
            sys.path.insert(0, str(backend))
        import app_window
        for a in launch.QUIT_APPS:
            self.assertEqual(launch.quit_event_name(a), app_window.event_name(a, "quit"))
            self.assertIn(a, app_window.APPS)

    def test_gui_exit_quits_web_windows(self):
        src = (Path(__file__).resolve().parents[1] / "gui.py").read_text(encoding="utf-8")
        i = src.index("    def _exit(self):")
        self.assertIn("_web_launch.quit_webui()", src[i:i + 400])


if __name__ == "__main__":
    unittest.main()
