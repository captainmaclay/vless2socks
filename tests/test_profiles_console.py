"""Пульт профилей (profiles_console.py, SYSTEM_PROFILE_SPEC.md 20): data, actions, how it is started,
and the window itself built off screen (withdrawn, no tray, no IPC port)."""

import json
import unittest
from pathlib import Path
from unittest import mock

import profiles_console as pc
import system_profiles as sp


def _profiles():
    d = sp.empty()
    sp.create(d, pid=1, logical=2)
    sp.create(d, pid=5, logical=1)
    d["profiles"][0]["pinned_port"] = 1015
    return d


class DataTest(unittest.TestCase):
    def test_rows_from_running_gui_carry_node_state(self):
        d = _profiles()
        reply = {"ok": True, "profiles": [
            {**sp.ordered(d)[0], "node": None},
            {**sp.ordered(d)[1], "node": {"name": "SystemProxy1", "running": True, "healthy": True,
                                         "ip": "2.26.149.90", "country": "Finland"}}]}
        rows, live, err = pc.fetch_rows(ipc=lambda cmd: json.dumps(reply), load=lambda: d)
        self.assertTrue(live)
        by_id = {r["id"]: r for r in rows}
        self.assertEqual(by_id[1]["ip"], "2.26.149.90")
        self.assertEqual(by_id[1]["dot"], pc.C["green"])
        self.assertTrue(by_id[1]["installed"]["chrome"])            # pinned -> Chrome possible
        self.assertFalse(by_id[5]["installed"]["chrome"])           # not pinned -> no Chrome
        self.assertEqual(by_id[5]["dot"], pc.C["red"])

    def test_without_gui_reads_the_file_and_says_so(self):
        d = _profiles()
        rows, live, err = pc.fetch_rows(ipc=lambda cmd: None, load=lambda: d)
        self.assertFalse(live)
        self.assertEqual([r["logical"] for r in rows], [1, 2])     # ordered by logical number
        self.assertEqual(rows[1]["dot"], pc.C["muted"])             # pinned but state unknown

    def test_unreadable_file_gives_the_reason(self):
        def boom():
            raise sp.SystemProfileError("bad_json")
        rows, live, err = pc.fetch_rows(ipc=lambda cmd: None, load=boom)
        self.assertEqual(rows, [])
        self.assertTrue(err)


class ActionsTest(unittest.TestCase):
    def test_component_starts_its_shortcut(self):
        row = {"logical": 3}
        with mock.patch.object(sp, "find_shortcut", return_value="C:/x/3_GUI.lnk") as find, \
             mock.patch("os.startfile", create=True) as start:
            self.assertEqual(pc.open_component(row, "gui"), "3_GUI.lnk")
            find.assert_called_once_with("gui", 3)
            start.assert_called_once_with("C:/x/3_GUI.lnk")

    def test_missing_shortcut_is_reported(self):
        with mock.patch.object(sp, "find_shortcut", return_value=None):
            with self.assertRaises(FileNotFoundError):
                pc.open_component({"logical": 1}, "wslcli")

    def test_chrome_uses_the_port_pinned_now(self):
        with mock.patch.object(pc.chrome_launch, "port_of_profile", return_value=1017) as port, \
             mock.patch.object(pc.chrome_launch, "ensure_instance") as ensure, \
             mock.patch.object(pc.chrome_launch, "launch", return_value="ok") as launch:
            pc.open_chrome(3)
            port.assert_called_once_with(3)
            ensure.assert_called_once_with(1017)
            self.assertEqual(launch.call_args[0][:2], (1017, 3))

    def test_main_gui_shown_or_started(self):
        popen = mock.Mock()
        self.assertEqual(pc.show_main_gui(show=lambda: True, popen=popen), "shown")
        popen.assert_not_called()
        self.assertEqual(pc.show_main_gui(show=lambda: False, popen=popen), "started")
        self.assertTrue(popen.call_args[0][0][-1].endswith("gui.py"))

    def test_console_start_command(self):
        cmd = pc.console_command()
        self.assertEqual(Path(cmd[-1]), pc.MOD_DIR / "main.py")
        self.assertEqual(Path(cmd[-1]).parent.parent.parent, pc.HERE)   # mods/profiles/main.py under the app root
        with mock.patch.object(pc.sys, "frozen", True, create=True):
            self.assertEqual(pc.console_command()[1:], ["--mod", "profiles"])

    def test_here_is_the_app_root(self):
        self.assertTrue((pc.HERE / "gui.py").exists())
        self.assertEqual(pc.MOD_DIR.name, "profiles")
        self.assertEqual(pc.MOD_DIR.parent.name, "mods")

    def test_code_stamp_is_newest_py_of_the_mod(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            self.assertEqual(pc.code_stamp(d), "0")                    # no *.py: "0"
            (d / "a.py").write_text("")
            (d / "b.py").write_text("")
            (d / "c.txt").write_text("")
            os.utime(d / "a.py", (1000, 1000))
            os.utime(d / "b.py", (2000.7, 2000.7))
            os.utime(d / "c.txt", (9000, 9000))                       # not *.py: ignored
            self.assertEqual(pc.code_stamp(d), "2000")
        newest = max(int(f.stat().st_mtime) for f in pc.MOD_DIR.glob("*.py"))
        self.assertEqual(pc.code_stamp(), str(newest))

    def _open(self, answers):
        """open_console against a fake running console: answers maps command -> reply (None: no console)."""
        sent = []

        def send(cmd, timeout=1.0):
            sent.append(cmd)
            a = answers.get(cmd)
            return a() if callable(a) else a
        popen = mock.Mock()
        with mock.patch.object(pc, "send_console", side_effect=send):
            how = pc._real_open_console(popen=popen, wait=lambda s: None)
        return how, sent, popen

    def test_console_not_running_is_started(self):
        how, sent, popen = self._open({})
        self.assertEqual(how, "started")
        popen.assert_called_once()

    def test_same_code_is_only_shown(self):
        how, sent, popen = self._open({"PING": "OK", "VERSION": pc.code_stamp(), "SHOW": "OK"})
        self.assertEqual(how, "shown")
        self.assertIn("SHOW", sent)
        popen.assert_not_called()

    def test_older_code_is_replaced(self):
        state = {"up": True}

        def quit_():
            state["up"] = False
            return "OK"
        how, sent, popen = self._open({"PING": lambda: "OK" if state["up"] else None, "VERSION": "1", "QUIT": quit_})
        self.assertTrue(how.startswith("restarted"))
        popen.assert_called_once()

    def test_console_without_quit_is_shown_with_a_hint(self):
        how, sent, popen = self._open({"PING": "OK", "VERSION": "UNKNOWN", "QUIT": "UNKNOWN", "SHOW": "OK"})
        self.assertIn("Закрыть пульт", how)
        popen.assert_not_called()

    def test_button_order_normalized(self):
        self.assertEqual(pc.normalize_order(None), ["wslcli", "cli", "gui"])
        self.assertEqual(pc.normalize_order(["gui", "chrome", "gui", "x"]), ["gui", "wslcli", "cli"])
        self.assertEqual(pc.button_order(lambda k, d: ["cli", "gui", "wslcli"]), ["cli", "gui", "wslcli"])

    def test_chrome_stays_after_the_reordered(self):
        self.assertEqual([c[0] for c in pc.components(["gui", "cli", "wslcli"])], ["gui", "cli", "wslcli", "chrome"])

    def test_moved(self):
        self.assertEqual(pc.moved(["wslcli", "cli", "gui"], "wslcli", 2), ["cli", "gui", "wslcli"])
        self.assertEqual(pc.moved(["wslcli", "cli", "gui"], "gui", 0), ["gui", "wslcli", "cli"])
        self.assertEqual(pc.moved(["wslcli", "cli", "gui"], "cli", 9), ["wslcli", "gui", "cli"])

    def test_sizes_are_vertical_and_distinct(self):
        widths = [s["width"] for s in pc.SIZES.values()]
        self.assertEqual(widths, sorted(set(widths)))
        self.assertIn(pc.DEFAULT_SIZE, pc.SIZES)


def _listing(state):
    return f"  NAME            STATE           VERSION\n* Ubuntu-24.04    {state}         2\n".encode("utf-16le")


class WslRestartTest(unittest.TestCase):
    """The main GUI's sequence (vless2socks/wsl_restart.py): terminate -> shutdown (--force on a timeout)
    -> wait until stopped -> wake-up the distro that ran."""

    def _fake(self, hang_shutdown=False, never_stops=False):
        calls, state = [], {"s": "Running"}

        def run(cmd, timeout=None, **kw):
            calls.append(cmd[1:])
            if cmd[1:] == ["--shutdown"]:
                if hang_shutdown:
                    raise pc.subprocess.TimeoutExpired(cmd, timeout)
                state["s"] = "Stopped"
            if cmd[1:] == ["--shutdown", "--force"] and not never_stops:
                state["s"] = "Stopped"
            return mock.Mock(returncode=0, stdout=_listing(state["s"]))
        return run, calls

    def _restart(self, run):
        with mock.patch("vless2socks.wsl_restart.sys.platform", "win32"):
            return pc.restart_wsl(run=run, sleep=lambda s: None)

    def test_same_steps_as_the_main_gui(self):
        run, calls = self._fake()
        ok, msg = self._restart(run)
        self.assertTrue(ok, msg)
        self.assertTrue(msg.startswith("WSL перезапущен"))
        self.assertEqual(calls, [["--list", "--verbose"], ["--terminate", "Ubuntu-24.04"], ["--shutdown"],
                                 ["--list", "--verbose"], ["-d", "Ubuntu-24.04", "-e", "/bin/true"]])

    def test_hung_shutdown_is_forced_and_wsl_still_comes_back(self):
        """04.11.2026: wsl --shutdown hung on a broken WSLg -> 'timed out', and WSL was left stopped."""
        run, calls = self._fake(hang_shutdown=True)
        ok, msg = self._restart(run)
        self.assertTrue(ok, msg)
        self.assertIn(["--shutdown", "--force"], calls)
        self.assertEqual(calls[-1], ["-d", "Ubuntu-24.04", "-e", "/bin/true"])   # woken up

    def test_not_stopped_is_an_error_in_russian(self):
        run, calls = self._fake(hang_shutdown=True, never_stops=True)
        ok, msg = self._restart(run)
        self.assertFalse(ok)
        self.assertTrue(msg.startswith("WSL не перезапущен"))
        self.assertNotIn(["-e", "/bin/true"], [c[-2:] for c in calls])            # no wake-up into a live VM


class WindowTest(unittest.TestCase):
    """The real window, withdrawn: cards per size, buttons enabled only for installed components."""

    def setUp(self):
        patches = [mock.patch.object(pc.ProfilesConsole, "_start_server"),
                   mock.patch.object(pc.ProfilesConsole, "_start_tray"),
                   mock.patch.object(pc.ProfilesConsole, "refresh"),
                   mock.patch.object(pc.CardsPusher, "start"),          # no MOD_CARDS to the live host
                   mock.patch.object(pc, "_set_app_id")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.app = pc.ProfilesConsole()
        self.app.root.withdraw()
        self.addCleanup(self.app.root.destroy)

    def _labels(self):
        out = []

        def walk(w):
            for c in w.winfo_children():
                try:
                    out.append((c.cget("text"), c.cget("fg")))
                except Exception:
                    pass
                walk(c)
        walk(self.app.list)
        return out

    def test_wsl_cli_button_comes_first(self):
        self.assertEqual([c[0] for c in pc.COMPONENTS], ["wslcli", "cli", "gui", "chrome"])

    def test_every_size_draws_cards(self):
        row = {"id": 1, "logical": 1, "name": "Profile-1", "email": "a@b.c", "port": 1015, "node": "SystemProxy1",
               "ip": "2.26.149.90", "country": "Finland", "dot": pc.C["green"],
               "installed": {"cli": True, "gui": True, "wslcli": False, "chrome": True}}
        for key in pc.SIZES:
            with self.subTest(size=key):
                self.app.size = key
                self.app._apply([row], True, "")
                self.app._sig = None
                self.app.render()
                labels = dict(self._labels())
                self.assertIn("Profile-1", labels)
                wsl = "WSL-CLI" if pc.SIZES[key]["texts"] else "WSL"
                self.assertEqual(labels[wsl], pc.C["muted"])        # not installed: muted, not clickable
                cli = "CLI"
                self.assertEqual(labels[cli], pc.C["blue"])
                if pc.SIZES[key]["lines"] >= 3:
                    self.assertIn("SystemProxy: SystemProxy1 :1015", labels)

    def _bar_kinds(self):
        """Reorderable buttons of the first card, left to right (by pack order)."""
        out = []

        def walk(w):
            for c in w.winfo_children():
                if getattr(c, "kind", None):
                    out.append(c)
                walk(c)
        walk(self.app.list)
        return out

    def _row(self):
        return {"id": 1, "logical": 1, "name": "Profile-1", "email": "", "port": 1015, "node": "", "ip": "",
                "country": "", "dot": pc.C["green"],
                "installed": {"cli": True, "gui": True, "wslcli": True, "chrome": True}}

    def test_button_order_is_saved_and_redraws_every_card(self):
        self.app.size = "compact"
        with mock.patch.object(pc, "button_order", return_value=list(pc.REORDERABLE)):
            self.app._apply([self._row(), {**self._row(), "id": 2, "logical": 2}], True, "")
            saved = {}
            self.app.set_button_order(["gui", "wslcli", "cli"], saver=lambda k, v: saved.update({k: v}))
        self.assertEqual(saved, {pc.BUTTONS_ORDER_KEY: ["gui", "wslcli", "cli"]})
        btns = self._bar_kinds()
        self.assertEqual([b.kind for b in btns], ["gui", "wslcli", "cli"] * 2)   # both cards

    def test_click_without_moving_runs_the_component(self):
        self.app.size = "compact"
        with mock.patch.object(pc, "button_order", return_value=list(pc.REORDERABLE)):
            self.app._apply([self._row()], True, "")
        b = self._bar_kinds()[1]                                       # CLI
        with mock.patch.object(self.app, "run") as run:
            self.app._btn_press(mock.Mock(x_root=100), b, self.app.rows[0])
            self.app._btn_release(saver=lambda k, v: self.fail("a click must not save an order"))
            run.assert_called_once_with(self.app.rows[0], "cli")

    def test_drop_moves_the_button(self):
        self.app.size = "compact"
        with mock.patch.object(pc, "button_order", return_value=list(pc.REORDERABLE)):
            self.app._apply([self._row()], True, "")
        b = self._bar_kinds()[0]                                       # WSL-CLI
        self.app._btn_press(mock.Mock(x_root=0), b, self.app.rows[0])
        self.app._btn_drag.update(active=True, index=2)                # dropped after CLI and GUI
        saved = {}
        with mock.patch.object(self.app, "run") as run:
            self.app._btn_release(saver=lambda k, v: saved.update({k: v}))
            run.assert_not_called()
        self.assertEqual(saved[pc.BUTTONS_ORDER_KEY], ["cli", "gui", "wslcli"])
        self.assertEqual([x.kind for x in self._bar_kinds()], ["cli", "gui", "wslcli"])

    def test_select_is_compact_and_wsl_restart_is_grey_left_of_it(self):
        for key in pc.SIZES:
            self.app.set_size(key)
            self.assertEqual(self.app.btn_select.cget("text"), "☑")
            self.assertEqual(self.app.btn_wsl.cget("text"), "WSL ⟳" if key == "mini" else "WSL-Restart")
        self.app.set_size("compact")
        self.assertEqual(self.app.btn_wsl.cget("fg"), pc.C["muted"])
        self.assertEqual(self.app.btn_wsl.cget("bg"), pc.C["control"])
        # side=RIGHT: packed later = drawn further left; order ⌂ vless2socks, ☑, WSL-Restart -> right to left
        right = [w for w in self.app.btn_select.master.pack_slaves() if w.pack_info().get("side") == "right"]
        self.assertEqual(right, [self.app.btn_main, self.app.btn_select, self.app.btn_wsl])

    def test_wsl_restart_needs_confirmation(self):
        restart = mock.Mock(return_value=(True, "ok"))
        self.app.restart_wsl(ask=lambda: False, restart=restart)
        restart.assert_not_called()
        self.assertFalse(self.app.wsl_busy)

    def test_wsl_restart_runs_in_background_and_reports(self):
        restart = mock.Mock(return_value=(True, "WSL перезапущен"))
        started = []

        class Inline:                                   # no mainloop in tests: run the worker right here
            def __init__(self, target, **kw):
                self.target = target

            def start(self):
                started.append(self.app_busy())
                self.target()

        Inline.app_busy = lambda _s: (self.app.wsl_busy, self.app.btn_wsl.cget("text"))
        with mock.patch.object(pc.threading, "Thread", Inline):
            self.app.restart_wsl(ask=lambda: True, restart=restart)
        self.assertEqual(started, [(True, "WSL-Restart…")])     # busy while the worker runs
        self.app.root.update()
        restart.assert_called_once()
        self.assertFalse(self.app.wsl_busy)
        self.assertEqual(self.app.btn_wsl.cget("text"), "WSL-Restart")
        self.assertEqual(self.app.lbl_status.cget("text"), "WSL перезапущен")

    def test_cross_hides_to_tray(self):
        self.app._tray = mock.Mock()
        self.app.root.deiconify()
        self.app.hide_to_tray()
        self.assertEqual(self.app.root.state(), "withdrawn")


if __name__ == "__main__":
    unittest.main()
