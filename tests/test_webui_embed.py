"""Web UI of the chains tab embedded in the app (webui_proto step 6, MODS_CONTRACT.md "Web UI of the tab"):
the header button "🌐 Новый интерфейс" of the chains window (built withdrawn, never shown) and the command line it
starts (dev / frozen, subprocess.Popen mocked - nothing starts), the `--webui <tab>` dispatch of main.py / gui.py
(app_window.run mocked - no server, no window), the packaging bits (spec, build.bat, requirements)."""

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import tests.test_chains_mod as tcm         # a module alias: its TestCases are not collected here

chains_console = tcm.chains_console
chains_texts = tcm.chains_texts
ROOT = Path(__file__).resolve().parent.parent


def _fake_tree(root: Path, venv="webui_proto", dist=True, script=True) -> Path:
    """A project tree with what webui_command looks for."""
    if venv:
        base = root / "webui_proto" / ".venv" if venv == "webui_proto" else root / ".venv"
        (base / "Scripts").mkdir(parents=True, exist_ok=True)
        (base / "Scripts" / "pythonw.exe").write_bytes(b"")
    if script:
        (root / "webui_proto" / "backend").mkdir(parents=True, exist_ok=True)
        (root / "webui_proto" / "backend" / "app_window.py").write_text("", encoding="utf-8")
    if dist:
        (root / "webui_proto" / "frontend" / "dist").mkdir(parents=True, exist_ok=True)
        (root / "webui_proto" / "frontend" / "dist" / "index.html").write_text("<html>", encoding="utf-8")
    return root


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_webui_"))
        p = mock.patch.object(chains_console, "log")
        p.start()
        self.addCleanup(p.stop)

    def test_dev_uses_webui_venv_pythonw_and_live_mode(self):
        root = _fake_tree(self.tmp)
        cmd, err = chains_console.webui_command(frozen=False, root=root)
        self.assertIsNone(err)
        self.assertEqual(cmd, [str(root / "webui_proto" / ".venv" / "Scripts" / "pythonw.exe"),
                               str(root / "webui_proto" / "backend" / "app_window.py"), "--mode", "live"])

    def test_dev_falls_back_to_project_venv(self):
        root = _fake_tree(self.tmp, venv="project")
        cmd, _ = chains_console.webui_command(frozen=False, root=root)
        self.assertEqual(cmd[0], str(root / ".venv" / "Scripts" / "pythonw.exe"))

    def test_dev_missing_venv_or_dist_says_how_to_build(self):
        cmd, err = chains_console.webui_command(frozen=False, root=_fake_tree(self.tmp, venv=None))
        self.assertIsNone(cmd)
        self.assertEqual(err[0], "webui_no_python")
        root2 = _fake_tree(Path(tempfile.mkdtemp(prefix="v2s_webui_")), dist=False)
        popen = mock.Mock()
        ok, text = chains_console.open_webui(popen=popen, frozen=False, root=root2)
        self.assertFalse(ok)
        popen.assert_not_called()
        self.assertIn("npm run build", text)

    def test_frozen_is_exe_dash_dash_webui_chains(self):
        exe = self.tmp / "vless2socks.exe"
        (self.tmp / "webui" / "dist").mkdir(parents=True)
        (self.tmp / "webui" / "dist" / "index.html").write_text("<html>", encoding="utf-8")
        with mock.patch.object(sys, "executable", str(exe)):
            cmd, err = chains_console.webui_command(frozen=True)
            self.assertIsNone(err)
            self.assertEqual(cmd, [str(exe), "--webui", "chains"])
            popen = mock.Mock()
            ok, _ = chains_console.open_webui(popen=popen, frozen=True)
        self.assertTrue(ok)
        self.assertEqual(popen.call_args.args[0], [str(exe), "--webui", "chains"])

    def test_frozen_meipass_dist_is_enough(self):
        exe = self.tmp / "vless2socks.exe"
        mei = self.tmp / "mei"
        (mei / "webui" / "dist").mkdir(parents=True)
        (mei / "webui" / "dist" / "index.html").write_text("<html>", encoding="utf-8")
        with mock.patch.object(sys, "executable", str(exe)), mock.patch.object(sys, "_MEIPASS", str(mei), create=True):
            cmd, err = chains_console.webui_command(frozen=True)
        self.assertEqual(cmd[1:], ["--webui", "chains"])
        with mock.patch.object(sys, "executable", str(exe)):
            cmd, err = chains_console.webui_command(frozen=True)
        self.assertIsNone(cmd)
        self.assertEqual(err[0], "webui_no_dist")

    def test_popen_is_detached_and_never_waited(self):
        root = _fake_tree(self.tmp)
        popen = mock.Mock()
        ok, text = chains_console.open_webui(popen=popen, frozen=False, root=root)
        self.assertTrue(ok)
        kw = popen.call_args.kwargs
        self.assertEqual(kw["cwd"], str(root))
        if sys.platform == "win32":
            self.assertTrue(kw["creationflags"] & 0x08000000)          # CREATE_NO_WINDOW
        popen.return_value.wait.assert_not_called()
        popen.return_value.communicate.assert_not_called()
        self.assertEqual(text, chains_texts.t("webui_started"))

    def test_popen_error_goes_to_the_status(self):
        root = _fake_tree(self.tmp)
        ok, text = chains_console.open_webui(popen=mock.Mock(side_effect=OSError("boom")), frozen=False, root=root)
        self.assertFalse(ok)
        self.assertIn("boom", text)

    def test_texts_ru_en(self):
        for key in ("webui_btn", "webui_tip", "webui_started", "webui_no_python", "webui_no_dist", "webui_failed"):
            for lang in ("ru", "en"):
                self.assertIn(key, chains_texts.TEXTS[lang], (key, lang))
        self.assertEqual(chains_texts.tr("webui_btn", "ru"), "🌐 Новый интерфейс")


class DefaultViewTest(unittest.TestCase):
    """settings.json "chains_ui": the web window is the default view; SHOW / SHOW_TK of the control port; main()."""

    def setUp(self):
        p = mock.patch.object(chains_console, "log")
        p.start()
        self.addCleanup(p.stop)

    def test_webui_default_web_tk_and_errors(self):
        wd = chains_console.webui_default
        self.assertTrue(wd(get=lambda k, d: d))                          # not set -> "web"
        self.assertTrue(wd(get=lambda k, d: "web"))
        self.assertTrue(wd(get=lambda k, d: None))
        self.assertTrue(wd(get=lambda k, d: ""))
        self.assertFalse(wd(get=lambda k, d: "tk"))
        self.assertFalse(wd(get=lambda k, d: " TK "))
        self.assertTrue(wd(get=lambda k, d: "something"))                # unknown -> web
        seen = []
        wd(get=lambda k, d: seen.append((k, d)) or "web")
        self.assertEqual(seen, [("chains_ui", "web")])

        def boom(k, d):
            raise OSError("settings.json unreadable")
        self.assertTrue(wd(get=boom))                                    # broken settings -> web

    def _fake_console(self):
        fake = mock.Mock()
        fake._ui = lambda fn: fn()
        return fake

    def test_show_goes_to_show_default_and_show_tk_to_show(self):
        reply = chains_console.ChainsConsole.control_reply
        fake = self._fake_console()
        self.assertEqual(reply(fake, "SHOW"), "OK")
        fake.show_default.assert_called_once_with()
        fake.show.assert_not_called()
        fake = self._fake_console()
        self.assertEqual(reply(fake, "show_tk"), "OK")
        fake.show.assert_called_once_with()
        fake.show_default.assert_not_called()

    def test_show_default_web_tk_and_fallback(self):
        sd = chains_console.ChainsConsole.show_default
        fake = mock.Mock()
        with mock.patch.object(chains_console, "webui_default", return_value=True), \
                mock.patch.object(chains_console, "open_webui", return_value=(True, "ok")) as ow:
            sd(fake)
        ow.assert_called_once_with()
        fake.show.assert_not_called()                                    # web started: Tk stays hidden
        fake = mock.Mock()
        with mock.patch.object(chains_console, "webui_default", return_value=True), \
                mock.patch.object(chains_console, "open_webui", return_value=(False, "no dist")):
            sd(fake)
        fake.show.assert_called_once_with()                              # cannot start: the Tk window instead
        fake = mock.Mock()
        with mock.patch.object(chains_console, "webui_default", return_value=False), \
                mock.patch.object(chains_console, "open_webui") as ow:
            sd(fake)
        ow.assert_not_called()
        fake.show.assert_called_once_with()

    def _main(self, args, web, running=""):
        cls = mock.Mock()
        with mock.patch.object(chains_console, "send_console", return_value=running) as send, \
                mock.patch.object(chains_console, "webui_default", return_value=web), \
                mock.patch.object(chains_console, "ChainsConsole", cls):
            rc = chains_console.main(args)
        self.assertEqual(rc, 0)
        return cls, send

    def test_main_web_keeps_tk_hidden_and_opens_default(self):
        cls, send = self._main([], web=True)
        send.assert_called_once_with("SHOW")
        cls.assert_called_once_with(background=True)
        app = cls.return_value
        app.root.after.assert_called_once_with(0, app.show_default)
        app.root.mainloop.assert_called_once_with()
        app.show.assert_not_called()

    def test_main_tk_shows_tk(self):
        cls, _ = self._main([], web=False)
        cls.assert_called_once_with(background=False)
        cls.return_value.root.after.assert_not_called()

    def test_main_background_never_shows(self):
        cls, send = self._main(["--background"], web=True)
        send.assert_called_once_with("PING")
        cls.assert_called_once_with(background=True)
        cls.return_value.root.after.assert_not_called()

    def test_main_already_running_only_sends_show(self):
        cls, send = self._main([], web=True, running="OK")
        send.assert_called_once_with("SHOW")
        cls.assert_not_called()


class ButtonTest(unittest.TestCase):
    """The header button in the real (withdrawn) window."""

    def setUp(self):
        tcm._tk_patches(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        tcm.apps_model.save(tcm.demo_apps())
        tcm.chains_model.save(tcm.demo_chains())
        self.app = chains_console.ChainsConsole(background=True, host=tcm.FakeHost(), watcher=tcm.FakeWatcher())
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))

    def test_button_in_header_and_click_starts_without_waiting(self):
        a = self.app
        self.assertEqual(a.btn_webui.cget("text"), "🌐 Новый интерфейс")
        self.assertIs(a.btn_webui.master, a.btn_settings.master)          # in the header
        with mock.patch.object(chains_console, "webui_command",
                               return_value=(["no_such_pythonw_v2s.exe", "app_window.py", "--mode", "live"], None)), \
                mock.patch.object(chains_console.subprocess, "Popen") as popen, \
                mock.patch.object(chains_console, "log"):
            a.btn_webui.event_generate("<Button-1>")
            a.root.update_idletasks()
            if not popen.called:                                         # withdrawn: call the bound command
                a.open_webui()
        self.assertEqual(popen.call_args.args[0], ["no_such_pythonw_v2s.exe", "app_window.py", "--mode", "live"])
        self.assertEqual(a.lbl_status.cget("text"), chains_texts.t("webui_started"))

    def test_click_without_build_shows_how_to_build(self):
        with mock.patch.object(chains_console, "webui_command", return_value=(None, ("webui_no_dist", "X:/dist"))), \
                mock.patch.object(chains_console.subprocess, "Popen") as popen:
            self.app.open_webui()
        popen.assert_not_called()
        self.assertIn("npm ci && npm run build", self.app.lbl_status.cget("text"))


class DispatchTest(unittest.TestCase):
    """`--webui <tab>`: app_window.run in this process; never the proxy, the GUI or the tray."""

    def setUp(self):
        self.fake = types.ModuleType("app_window")
        self.fake.run = mock.Mock(return_value=0)
        p = mock.patch.dict(sys.modules, {"app_window": self.fake})
        p.start()
        self.addCleanup(p.stop)
        import main
        self.main = main

    def test_main_webui_chains_calls_run_live(self):
        with mock.patch.object(self.main, "load_config") as load, mock.patch.object(self.main, "run_server") as srv:
            rc = self.main.main(["--webui", "chains"])
        self.assertEqual(rc, 0)
        self.fake.run.assert_called_once_with(mode="live", port=8765, server_only=False, app="chains")
        load.assert_not_called()
        srv.assert_not_called()

    def test_options_pass_through(self):
        self.main.main(["--webui", "chains", "--server-only", "--port", "8771", "--mode", "sandbox"])
        self.fake.run.assert_called_once_with(mode="sandbox", port=8771, server_only=True, app="chains")

    def test_unknown_tab(self):
        with mock.patch("sys.stderr"):
            self.assertEqual(self.main.run_webui(["--webui", "apps"]), 2)
            self.assertEqual(self.main.run_webui(["--webui", "overview"]), 2)
            self.assertEqual(self.main.run_webui(["--webui"]), 2)
        self.fake.run.assert_not_called()

    def test_main_window_is_app_main(self):
        self.main.main(["--webui", "main"])
        self.fake.run.assert_called_once_with(mode="live", port=8765, server_only=False, app="main")

    def test_dev_adds_backend_to_path(self):
        backend = str(ROOT / "webui_proto" / "backend")
        with mock.patch.object(sys, "path", [p for p in sys.path if p != backend]):
            self.main.run_webui(["--webui", "chains"])
            self.assertIn(backend, sys.path)

    def test_windowed_exe_gets_streams_before_uvicorn(self):
        """console=False: sys.stdout/stderr are None and uvicorn's dictConfig calls .isatty() on them."""
        tmp = Path(tempfile.mkdtemp(prefix="v2s_webui_"))
        seen = {}
        self.fake.run.side_effect = lambda **kw: seen.update(out=sys.stdout, err=sys.stderr) or 0
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None), \
                mock.patch.object(sys, "executable", str(tmp / "vless2socks.exe")):
            self.main.run_webui(["--webui", "chains"])
        self.assertIsNotNone(seen["out"])
        self.assertIsNotNone(seen["err"])
        seen["out"].close()
        self.assertTrue((tmp / "logs" / "webui.log").is_file())

    def test_gui_main_dispatches_before_anything_else(self):
        src = (ROOT / "gui.py").read_text(encoding="utf-8")
        body = src[src.index("\ndef main():"):]
        self.assertLess(body.index('"--webui" in argv'), body.index('"--mod-restart" in argv'))
        self.assertIn("cli_module.run_webui(argv)", body)


class PackagingTest(unittest.TestCase):
    def test_spec_bundles_backend_dist_and_pywebview(self):
        spec = (ROOT / "vless2socks.spec").read_text(encoding="utf-8")
        for bit in ("WEBUI_PATHS", "WEBUI_DATAS", "WEBUI_IMPORTS", "'webui', 'dist'",
                    "webview.platforms.edgechromium", "webview.platforms.winforms", "'clr'", "sse_starlette"):
            self.assertIn(bit, spec)
        self.assertNotIn("backend', 'data'", spec)                       # sandbox copies of user data: never

    def test_spec_compiles(self):
        compile((ROOT / "vless2socks.spec").read_text(encoding="utf-8"), "vless2socks.spec", "exec")

    def test_build_bat_builds_frontend_before_pyinstaller(self):
        bat = (ROOT / "build.bat").read_text(encoding="utf-8")
        self.assertLess(bat.index("npm run build"), bat.index("-m PyInstaller vless2socks.spec"))
        self.assertIn("npm ci", bat)

    def test_requirements_pinned(self):
        req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        for name in ("fastapi==", "uvicorn==", "sse-starlette==", "pywebview=="):
            self.assertIn(name, req)


if __name__ == "__main__":
    unittest.main()
